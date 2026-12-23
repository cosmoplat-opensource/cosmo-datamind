"""Persistent task dialogue and atomic, scoped knowledge completion — DR-143 / DR-146 / DR-148 / DR-174 / DR-175.

Model calls run outside database/RDF locks. Public state is a fixed session snapshot;
requests are idempotent, and immutable versions/runs remain the source of truth.
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import time
import uuid
import xml.etree.ElementTree as ET
from file_lock import fcntl
from xml.sax import SAXException

from rdflib import RDF, RDFS, Graph, URIRef, Namespace
from rdflib.exceptions import Error as RDFError

from domains.robotics import consumer, evidence, task_knowledge
from domains.robotics.graph import S
from domains.robotics.task_completion import inspect_gaps, LABELS
from domains.robotics.task_dialogue import catalog_from_graph, grounded_mentions, ENTITY_FIELDS
from domains.robotics.task_model import ModelClient, ModelError
from ontology_assets import AssetStore
from ontology_assets.governance import MAX_TRIPLES, GovernanceService
from ontology_assets.payloads import json_text
from ontology_assets.storage import digest
from ontology_assets.lifecycle import LifecycleError
from srv_context import _RDF_LOCK

from . import RunStore
from .store import _now
from .robotics import generate_application

_LOG = logging.getLogger(__name__)
# 持锁者活着时,只有远超任何合法处理时长才判为卡死:模型解析最多 2 次 × 300 秒,生成前还可能排队等
# 全局 RDF 锁(其他会话的 SHACL/生成)。900 秒会在正常但较慢的生成中途把运行标成中断,故放宽到 45 分钟。
# 处理者进程退出(锁无人持有)仍会立即判为中断,不受此值影响。
RUNNING_LEASE_SECONDS = 2700
INTERNAL_MESSAGE = '处理任务时出现内部错误，本次未完成。请稍后重试。'
INTERRUPTED_MESSAGE = '上次处理被中断，没有生成结果。请重新发送任务或重试生成。'

SCHEMA = (
    'CREATE TABLE IF NOT EXISTS robotics_task_sessions (session_id TEXT PRIMARY KEY, record TEXT NOT NULL)',
    '''CREATE TABLE IF NOT EXISTS robotics_task_requests (
        scope TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, response TEXT,
        PRIMARY KEY(scope,request_id))''',
)


class TaskError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _text(value, name, limit=4096):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or '\0' in value:
        raise TaskError('invalid_request', f'{name} 需要长度合理的非空文字。')
    return value


def _tree(node):
    return {'tag': node.tag, 'attributes': dict(node.attrib), 'children': [_tree(c) for c in node]}


def _clear(state):
    state.update(candidate=None, tree=None, run_id=None, error=None, result=None, gaps=[], issues=[], configurations=[])
    state.update(optional_gaps=[], task_readiness='not_verified')


def _validation_feedback(exc):
    """Project trusted constraint results into business fields, without raw IRIs."""
    sh = Namespace('http://www.w3.org/ns/shacl#')
    groups = {}
    for result in exc.report.subjects(RDF.type, sh.ValidationResult):
        subject, path = exc.report.value(result, sh.focusNode), exc.report.value(result, sh.resultPath)
        field = str(path).removeprefix(str(S)) if path is not None else ''
        label = LABELS.get(field, {'rawValue': '参数值'}.get(field, '必要定义或配置'))
        entity = str(exc.graph.value(subject, RDFS.label) or '未命名配置')
        missing = exc.report.value(result, sh.sourceConstraintComponent) == sh.MinCountConstraintComponent
        fields = groups.setdefault((entity, missing), [])
        if label not in fields:
            fields.append(label)
    return [{'code': 'ontology_invalid_configuration',
             'message': f'“{entity}”' + ('缺少' if missing else '需要调整') + '、'.join(fields) + '。'}
            for (entity, missing), fields in groups.items()]


def _validation_failure(state, exc, *, saved):
    problems = _validation_feedback(exc)
    state.update(status='error', issues=problems, error={'code': 'ontology_validation_failed',
        'message': ('信息已保存，但' if saved else '') + '暂时无法生成行为树：'
            + ''.join(p['message'] for p in problems)
            + '请核对当前任务配置后重试；若问题涉及本体定义，请重新进行应用检查。'})


def checked_owl_bytes(graph):
    """把本体序列化成 RDF/XML,再解析一次确认能读回;读不回(如含 XML 不允许的控制字符)时不写版本。"""
    data = graph.serialize(format='xml', encoding='utf-8')
    try:
        Graph().parse(data=data, format='xml')
    except (SAXException, RDFError, ValueError) as exc:
        raise TaskError('invalid_answer', '填写的内容含有无法保存的字符,请删除控制字符后重试。') from exc
    return data


def lease_path(root, sid):
    return Path(root) / ('.task-' + digest(sid.encode())[:32] + '.lock')


def lock_owned(root, sid):
    """是否有进程正持有该任务的处理锁(flock 随进程退出自动释放)。"""
    try:
        fd = os.open(lease_path(root, sid), os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def orphaned(root, state, lease_seconds=RUNNING_LEASE_SECONDS):
    """running 的会话已无人处理:没有人持锁,或处理时长超过租约。详情页与历史列表共用此判断。"""
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(state.get('running_since'))).total_seconds()
    except (TypeError, ValueError):
        age = None  # 旧记录没有起始时间,只看是否有人持锁。
    return (age is not None and age > lease_seconds) or not lock_owned(root, state['session_id'])


class TaskService:
    def __init__(self, root, model_client=None, *, generation_policy='strict', max_triples=MAX_TRIPLES):
        if generation_policy not in ('strict', 'offline'):
            raise ValueError('未知的生成策略。')
        self.generation_policy = generation_policy
        self.max_triples = max_triples
        self.assets = AssetStore(root)
        self.storage = self.assets.storage
        self.root = self.storage.root
        self.governance = GovernanceService(root, max_triples=max_triples)
        self.model = model_client if model_client is not None else ModelClient.from_datamind()
        self.lease_seconds = RUNNING_LEASE_SECONDS
        self.runs = RunStore(root)
        # DR-146: additive application tables; the shared asset schema/version stays compatible.
        # 每个请求都会构造本服务:表已存在时只读核对,不为建表语句去排写锁。
        with self.storage.transaction() as conn:
            present = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN "
                                   "('robotics_task_sessions','robotics_task_requests')").fetchone()[0]
        if present < 2:
            with self.storage.transaction(write=True) as conn:
                for statement in SCHEMA:
                    conn.execute(statement)

    @contextmanager
    def _atomic(self):
        try:
            with _RDF_LOCK, self.storage.transaction(write=True) as conn:
                yield conn
        except TaskError:
            raise
        except LifecycleError as exc:
            raise TaskError(exc.code,str(exc)) from None
        except KeyError as exc:
            raise TaskError('not_found', '指定的本体、版本或任务不存在。') from exc
        except OSError as exc:
            raise TaskError('save_failed', '保存失败，原版本和输入保持不变，请重试。') from exc
        except (ValueError, TypeError) as exc:
            raise TaskError('invalid_answer', str(exc)) from exc

    # ---- 处理权与中断恢复 ----
    # 任务在 running 期间由一个线程持有文件锁;锁随线程收尾或进程退出而释放。
    # 因此“DB 里是 running 但锁没人拿着”就是无人处理,可以安全地标为中断。
    def _lease_path(self, sid):
        return lease_path(self.root, sid)

    def _hold(self, sid, holder):
        path, deadline = self._lease_path(sid), time.monotonic() + 1
        while True:
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                # 上一位持有者收尾时会删除文件:确认锁住的仍是当前路径上的文件。
                if os.fstat(fd).st_ino == os.stat(path).st_ino:
                    holder.append((fd, path))
                    return
            except (BlockingIOError, FileNotFoundError):
                pass
            os.close(fd)
            if time.monotonic() >= deadline:
                raise TaskError('task_busy', '此任务正在处理，可等待或新建任务。')
            time.sleep(.02)

    def _release(self, holder):
        while holder:
            fd, path = holder.pop()
            try:
                path.unlink(missing_ok=True)
            finally:
                os.close(fd)

    def _owned(self, sid):
        return lock_owned(self.root, sid)

    def _orphaned(self, state):
        return orphaned(self.root, state, self.lease_seconds)

    def _close_runs(self, conn, sid):
        """本任务名下未结束的生成运行已无人接手:标为中断,不留在排队/运行中。"""
        ref = json_text({'namespace': 'robotics_task', 'id': sid})
        for row in conn.execute("SELECT run_id FROM runs WHERE operation='generate_bt' AND session_ref=? "
                                "AND status IN ('queued','running') ORDER BY rowid", (ref,)).fetchall():
            self.runs._abandon(conn, row[0])

    def _store(self, conn, state):
        conn.execute('INSERT INTO robotics_task_sessions VALUES (?,?) ON CONFLICT(session_id) '
                     'DO UPDATE SET record=excluded.record', (state['session_id'], json_text(state)))

    @staticmethod
    def _mark_interrupted(state, message=INTERRUPTED_MESSAGE):
        """中断后的会话内容。写入(_interrupt)与只读展示(get)共用,两处看到的结果一致。"""
        state.pop('running_since', None)
        state.update(status='error', candidate=None, tree=None, updated_at=_now(),
                     error={'code': 'generation_error', 'message': message})
        state['messages'].append({'role': 'assistant', 'content': '本次任务未完成，请查看错误提示。'})

    def _interrupt(self, conn, state, message=INTERRUPTED_MESSAGE):
        """只修复状态,不做新的准入检查;修订号不变,迟到的真实结果仍可覆盖。"""
        self._mark_interrupted(state, message)
        self._close_runs(conn, state['session_id'])
        self._store(conn, state)
        # 同一请求编号的重放应看到结果,而不是一直提示“正在处理”。
        conn.execute('UPDATE robotics_task_requests SET response=? WHERE scope=? AND response IS NULL',
                     (json_text(state), state['session_id']))
        _LOG.warning('机器人任务处理中断，已标记为未完成 session=%s', state['session_id'])

    def recover_interrupted(self):
        """服务启动时、删除或恢复本体前调用:无人处理的 running 任务与悬空的生成运行标为中断。
        只修复没有人持锁的会话:仍在处理中的(哪怕超过租约时长)不在这里打断,否则删除前的对账会把
        正在生成的任务标成中断、放行删除,生成结果回来时本体已不在。"""
        with self._atomic() as conn:
            healed = []
            for row in conn.execute('SELECT record FROM robotics_task_sessions ORDER BY rowid').fetchall():
                state = json.loads(row[0])
                if state.get('status') == 'running' and not self._owned(state['session_id']):
                    self._interrupt(conn, state)
                    healed.append(state['session_id'])
            for row in conn.execute("SELECT run_id,session_ref FROM runs WHERE operation='generate_bt' "
                                    "AND status IN ('queued','running') ORDER BY rowid").fetchall():
                ref = json.loads(row['session_ref'])
                if ref.get('namespace') == 'robotics_task' and not self._owned(ref['id']):
                    self.runs._abandon(conn, row['run_id'])
            return healed

    def _get(self, conn, sid, *, heal=True):
        _text(sid, 'session_id', 128)
        row = conn.execute('SELECT record FROM robotics_task_sessions WHERE session_id=?', (sid,)).fetchone()
        if row is None:
            raise TaskError('not_found', '指定任务不存在。')
        state = json.loads(row[0])
        from ontology_assets.lifecycle_guard import session_get
        session_get(conn,state)
        if heal and getattr(conn, 'write_intent', False) and state['status'] == 'running' and self._orphaned(state):
            self._interrupt(conn, state)
        state.setdefault('generation_policy', self.generation_policy)
        state.setdefault('adaptation_notes', [])
        state['version_number'] = self.assets._version_number(conn, state['ontology_id'], state['version_id'])
        return state

    def _put(self, conn, state):
        from ontology_assets.lifecycle_guard import session_put
        session_put(conn,'robotics_task_sessions','session_id',state)
        # DR-151: timestamps live in the existing session JSON, with no schema upgrade.
        now = _now()
        state.setdefault('created_at', now)
        state['updated_at'] = now
        self._store(conn, state)

    def _begin(self, state, holder):
        self._hold(state['session_id'], holder)
        state.update(status='running', running_since=_now())

    def get(self, session_id):
        """只读:不写库。无人处理的 running 按中断后的样子展示(修订号不变);
        真正落库由下一次写操作(_get 在写事务里修复)或宿主启动时的 recover_interrupted 完成。"""
        with _RDF_LOCK, self.storage.transaction() as conn:
            state = self._get(conn, session_id)
            if state['status'] == 'running' and self._orphaned(state):
                self._mark_interrupted(state)
            return self._read(conn, state)

    def _read(self, conn, state):
        if state['generation_policy'] == 'offline' and state.get('task'):
            validation_issues = state['issues'] if (state.get('error') or {}).get('code') == 'ontology_validation_failed' else None
            self._project(state, self._graph(state, conn, inspect_structure=False),
                          self.governance._revocations(conn, state['ontology_id']))
            if validation_issues is not None:
                state['issues'] = validation_issues
        if 'configurations' not in state:
            state['configurations'] = (inspect_gaps(self._graph(state, conn, inspect_structure=False),
                state['task'], mode=state['mode'])['configurations'] if state.get('task') else [])
        from ontology_assets.lifecycle_guard import project
        return project(conn,state)

    def _request(self, conn, scope, request_id, operation, args):
        from ontology_assets.lifecycle_guard import guard_record
        guard_record(conn,args)
        _text(request_id, 'request_id', 128)
        fingerprint = digest(json_text({'operation': operation, **args}).encode())
        row = conn.execute('SELECT * FROM robotics_task_requests WHERE scope=? AND request_id=?',
                           (scope, request_id)).fetchone()
        if row:
            if row['fingerprint'] != fingerprint:
                raise TaskError('request_conflict', '此请求编号已用于不同输入。')
            if row['response'] is None:
                raise TaskError('task_busy', '此请求正在处理，请稍后回看任务。')
            result=json.loads(row['response']);guard_record(conn,result);return result
        conn.execute('INSERT INTO robotics_task_requests VALUES (?,?,?,NULL)', (scope, request_id, fingerprint))
        return None

    def _reply(self, conn, scope, request_id, state):
        conn.execute('UPDATE robotics_task_requests SET response=? WHERE scope=? AND request_id=?',
                     (json_text(state), scope, request_id))
        return state

    def _revision(self, state, expected):
        if type(expected) is not int or expected < 0:
            raise TaskError('invalid_request', '任务修订号格式错误。')
        if expected != state['revision']:
            raise TaskError('session_conflict', '任务已经变化，请刷新当前任务后重试。')
        if state['status'] == 'running':
            raise TaskError('task_busy', '此任务正在处理，可等待或新建任务。')

    def _graph(self, state, conn=None, *, inspect_structure=True):
        try:
            if conn is None:
                with self.storage.transaction() as reader:
                    return self._graph(state, reader, inspect_structure=inspect_structure)
            version = self.governance._version(conn, state['ontology_id'], state['version_id'])
            from ontology_assets.robotics_application import is_application
            if is_application(version):state['application_contract']=version['metadata']['application_contract']
            graph = self.governance._graph(conn, version)
            consumer.check_mode(graph,state['mode'])
            if inspect_structure and not is_application(version):
                task_knowledge.inspect_structure(graph, state['mode'])
            return graph
        except (ValueError, OSError, KeyError) as exc:
            raise TaskError('invalid_ontology', '本体执行结构、来源或固定版本字节不兼容，请检查本体。') from exc

    def start(self, *, ontology_id, version_id, mode, request_id):
        _text(ontology_id, 'ontology_id', 128)
        _text(version_id, 'version_id', 128)
        if mode not in ('real', 'demo'):
            raise TaskError('invalid_request', '模式必须是 real 或 demo。')
        with self._atomic() as conn:
            replay = self._request(conn, 'start', request_id, 'start',
                {'ontology_id': ontology_id, 'version_id': version_id, 'mode': mode})
            if replay is not None:
                return replay
            state = {'session_id': 'task_' + uuid.uuid4().hex, 'ontology_id': ontology_id,
                'asset_name': self.governance._asset(conn, ontology_id)['name'],
                'version_id': version_id, 'mode': mode, 'revision': 0, 'status': 'idle', 'messages': [],
                'task': None, 'model_status': self.model.status(), 'execution_readiness': 'not_verified'}
            state.update(generation_policy=self.generation_policy, adaptation_notes=[],
                         version_number=self.assets._version_number(conn, ontology_id, version_id))
            _clear(state)
            self._graph(state, conn)
            self._put(conn, state)
            return self._reply(conn, 'start', request_id, state)

    def message(self, session_id, *, text, expected_revision, request_id):
        _text(text, '任务描述')
        holder = []
        try:
            return self._message(session_id, text, expected_revision, request_id, holder)
        finally:
            self._release(holder)

    def _message(self, session_id, text, expected_revision, request_id, holder):
        with self._atomic() as conn:
            state = self._get(conn, session_id)
            replay = self._request(conn, session_id, request_id, 'message',
                {'text': text, 'revision': expected_revision})
            if replay is not None:
                return replay
            self._revision(state, expected_revision)
            graph = self._graph(state, conn)
            if len(state['messages']) >= 100:
                raise TaskError('invalid_request', '该任务对话已达到上限，请开始新任务。')
            _clear(state)
            state['revision'] += 1
            state['task_description'] = text
            state['messages'].append({'role': 'user', 'content': text})
            state['model_status'] = self.model.status()
            self._begin(state, holder)
            self._put(conn, state)
        try:
            catalog = catalog_from_graph(graph)
            extracted = self.model.parse(state['messages'], catalog)
            selected, issues = grounded_mentions(extracted, state['messages'], catalog)
            state['task'] = {**extracted, **selected}
            if issues:
                state.update(status='needs_clarification', issues=issues)
            else:
                self._evaluate(state)
        except ModelError as exc:
            state.update(status='error', error={'code': exc.code, 'message': str(exc)})
        except consumer.GraphValidationError as exc:
            _validation_failure(state, exc, saved=False)
        except (TaskError, ValueError, OSError) as exc:
            state.update(status='error', error={'code': getattr(exc, 'code', 'generation_error'),
                'message': '无法完成本次任务，请检查本体和连接后重试。'})
        except Exception:
            self._unexpected(state)
        return self._conclude(state, request_id)

    def _unexpected(self, state):
        """任何未预期的异常都落成可见的错误状态;细节只写服务端日志。"""
        _LOG.exception('机器人任务处理出现未预期的错误 session=%s', state['session_id'])
        state.update(status='error', candidate=None, tree=None,
                     error={'code': 'generation_error', 'message': INTERNAL_MESSAGE})

    def _conclude(self, state, request_id):
        try:
            return self._finish(state, request_id)
        except TaskError as exc:
            if exc.code == 'session_conflict':
                raise
            _LOG.exception('机器人任务结果保存失败 session=%s', state['session_id'])
        except Exception:
            _LOG.exception('机器人任务结果保存失败 session=%s', state['session_id'])
        # 完整结果写不进去:退而只把已保存的记录标为未完成,不让任务停在 running。
        with self._atomic() as conn:
            current = self._get(conn, state['session_id'], heal=False)
            if current['revision'] != state['revision'] or current['status'] != 'running':
                raise TaskError('session_conflict', '任务已变化，本次迟到结果不再生效。')
            self._interrupt(conn, current, INTERNAL_MESSAGE)
            return current

    def _project(self, state, graph, revocations):
        """DR-149: split optional applicability from required knowledge, without writes."""
        projection = inspect_gaps(graph, state['task'], mode=state['mode'], revocations=revocations)
        items = projection['items']
        optional = [g for g in items if g['kind'] == 'applicability'] if state['generation_policy'] == 'offline' else []
        required = [g for g in items if g not in optional]
        # DR-154: confirm current business/configuration facts before reviewing their applicability.
        if state.get('application_contract') and any(g['kind']!='applicability' for g in required):
            required = [g for g in required if g['kind']!='applicability']
        status = projection['status']
        if status == 'needs_information' and not required:
            status = 'ready'
        state.update(gaps=required, optional_gaps=optional, issues=projection['issues'],
                     configurations=projection['configurations'],
                     task_readiness='evidence_confirmed' if projection['status'] == 'ready' else 'not_verified')
        for item in state['gaps'] + state['optional_gaps']:
            subject = URIRef(item['entity_iri'])
            item['entity_label'] = str(graph.value(subject, RDFS.label) or subject)
            if item['kind'] == 'mapping':
                item['target_kind'] = task_knowledge.authoring.RELATIONS[item['field']][1]
            if item['kind'] == 'confirmation':
                item['values'] = {name: str(value) for name in ('objectName', 'modelName', 'threshold', 'exposureTime', 'rawValue')
                                 if (value := graph.value(subject, S[name])) is not None}
            if item['kind'] == 'applicability':
                item['scope_labels'] = [str(graph.value(URIRef(item['scope'][key]), RDFS.label)
                    or item['scope'][key].rsplit('#', 1)[-1])
                    for key in ('part_type', 'slot', 'implementation') if item['scope'].get(key)]
                item['saved_answer'] = task_knowledge.pending_answer(graph, item, revocations=revocations)
        return status

    def _evaluate(self, state):
        with _RDF_LOCK:
            # The admitted snapshot was inspected before extraction or controlled edits.
            # Re-read/check actual bytes here; ready candidates still pass full SHACL
            # in generate_application and again in the existing compiler pipeline.
            graph = self._graph(state, inspect_structure=False)
            revocations = self.governance.revocations(state['ontology_id'])
            state['status'] = self._project(state, graph, revocations)
            if state['status'] != 'ready':
                if state['status'] == 'error':
                    state['error'] = {'code': 'invalid_ontology', 'message': '本体知识格式不兼容。'}
                return
            # Keep admission busy while persisting the facts read by the guard (DR-153).
            with self._atomic() as conn:
                self._put(conn, {**state, 'status': 'running'})
            from application_contracts.adapters import service as application_service
            application_service(self.root).require_ready(entrypoint='robotics.generate_behavior_tree',
                asset_refs=[{'ontology_id': state['ontology_id'], 'version_id': state['version_id']}],
                context={'mode': state['mode'], 'task_ref': {'session_id': state['session_id']}})
            run = generate_application(self.root, ontology_id=state['ontology_id'], version_id=state['version_id'],
                task=state['task'], mode=state['mode'], session_ref={'namespace': 'robotics_task', 'id': state['session_id']},
                purpose=state['generation_policy'], model_info={'invoked': True, 'provider': 'openai-compatible',
                            'model': state['model_status'].get('model') or 'unconfigured'})
            state.setdefault('generation_titles', {})[run['run_id']] = state.get('task_description') or next(
                (m['content'] for m in state['messages'] if m['role'] == 'user'), '行为树任务')
            state.update(run_id=run['run_id'], result=run['result'], status=run['result']['status'])
            state['task_readiness'] = run['result'].get('task_readiness', state['task_readiness'])
            if state['status'] == 'generated':
                runs = RunStore(self.root)
                artifact = next(a for a in runs.artifacts(run['run_id']) if a['kind'] == 'candidate')
                raw = runs.read_artifact(run['run_id'], artifact['artifact_id'])
                state.update(candidate={'run_id': run['run_id'], 'artifact_id': artifact['artifact_id']},
                             tree=_tree(ET.fromstring(raw)))
            else:
                state['issues'] = run['result'].get('issues', [])

    def _finish(self, state, request_id):
        texts = {'generated': '行为树已生成，可以查看和下载。', 'needs_information': '请补齐下方当前任务所需的信息。',
                 'unsupported': '该任务超出当前固定抓移放模板的能力。', 'error': '本次任务未完成，请查看错误提示。'}
        text = texts.get(state['status']) or '；'.join(i['message'] for i in state['issues']) or '请明确当前任务的对象和目标。'
        state['messages'].append({'role': 'assistant', 'content': text})
        state.pop('running_since', None)
        with self._atomic() as conn:
            current = self._get(conn, state['session_id'], heal=False)
            if current['revision'] != state['revision']:
                raise TaskError('session_conflict', '任务已变化，本次迟到结果不再生效。')
            self._close_runs(conn, state['session_id'])
            self._put(conn, state)
            return self._reply(conn, state['session_id'], request_id, state)

    def _save_version(self, conn, state, graph, sources=()):
        base = self.governance._version(conn, state['ontology_id'], state['version_id'])
        self.governance._sources(conn, sources)
        metadata = deepcopy(base['metadata'])
        build_id = metadata.pop('build_run_id', None)
        if build_id:
            metadata['origin_build_run_id'] = build_id
        metadata.update(evidence_policy=evidence.POLICY, mode=state['mode'], task_completion={
            'session_id': state['session_id'], 'origin': 'local_session', 'authenticated_actor': False})
        evidence.mark_governed(graph)
        version = self.assets._add_version(conn, state['ontology_id'], checked_owl_bytes(graph),
            payload_kind='robotics_rdf', parent_version_id=base['version_id'],
            source_asset_ids=list(dict.fromkeys(base['source_asset_ids'] + list(sources))), metadata=metadata)
        # Keep advanced maintenance's head coherent without overwriting another branch's head.
        head = self.governance._head(conn, state['ontology_id'])
        if head['version_id'] in (base['version_id'], version['version_id']):
            conn.execute('INSERT INTO governance_heads VALUES (?,?,?) ON CONFLICT(ontology_id) '
                'DO UPDATE SET version_id=excluded.version_id,revision=excluded.revision',
                (state['ontology_id'], version['version_id'], head['revision'] + 1))
        state['version_id'] = version['version_id']
        state['version_number'] = self.assets._version_number(conn, state['ontology_id'], version['version_id'])

    def generate(self, session_id, *, expected_revision, request_id):
        return self._edit(session_id, 'generate', {}, expected_revision, request_id)

    def save_notes(self, session_id, *, notes, expected_revision, request_id):
        """Store optional, version-scoped notes; never manufacture RDF evidence."""
        with self._atomic() as conn:
            state = self._get(conn, session_id)
            replay = self._request(conn, session_id, request_id, 'notes', {'notes': notes, 'revision': expected_revision})
            if replay is not None:
                return replay
            self._revision(state, expected_revision)
            if state['task'] is None or not isinstance(notes, list) or not 1 <= len(notes) <= 2:
                raise TaskError('invalid_answer', '请先明确任务，并填写抓取或放置备注。')
            projection = inspect_gaps(self._graph(state, conn, inspect_structure=False), state['task'], mode=state['mode'])
            if state['generation_policy'] == 'offline':
                self._project(state, self._graph(state, conn, inspect_structure=False),
                              self.governance._revocations(conn, state['ontology_id']))
            available = {c['field'] for c in projection['configurations']}
            seen = set()
            relations = {'grasp_compatibility': 'hasPerceptionProfile', 'placement_compatibility': 'hasPlacementProfile'}
            for note in notes:
                if not isinstance(note, dict) or set(note) != {'kind', 'text'} or not isinstance(note['kind'], str):
                    raise TaskError('invalid_answer', '记录只接受类型和备注文字。')
                kind = note['kind']
                if kind not in relations or kind in seen or relations[kind] not in available:
                    raise TaskError('invalid_answer', '只能记录当前任务已明确的抓取或放置配置。')
                if not isinstance(note['text'], str) or not note['text'].strip() or len(note['text']) > 4096:
                    raise TaskError('invalid_answer', '备注必须为 1～4096 字符的非空文字。')
                seen.add(kind)
            state['adaptation_notes'] = [n for n in state['adaptation_notes']
                if n['version_id'] != state['version_id'] or n.get('task') != state['task'] or n['kind'] not in seen]
            state['adaptation_notes'].extend({**note, 'version_id': state['version_id'], 'task': deepcopy(state['task'])} for note in notes)
            state['revision'] += 1
            self._put(conn, state)
            return self._reply(conn, session_id, request_id, state)

    def complete(self, session_id, *, answers, expected_revision, request_id):
        return self._edit(session_id, 'complete', {'answers': answers}, expected_revision, request_id)

    def configure(self, session_id, *, field, expected_revision, request_id, target=None, create=None):
        return self._edit(session_id, 'configure', {'field': field, 'target': target, 'create': create},
                          expected_revision, request_id)

    def choose(self, session_id, *, field, expected_revision, request_id, target=None, create=None):
        return self._edit(session_id, 'choose', {'field': field, 'target': target, 'create': create},
                          expected_revision, request_id)

    def _edit(self, sid, operation, args, revision, request_id):
        holder = []
        try:
            return self._edit_held(sid, operation, args, revision, request_id, holder)
        finally:
            self._release(holder)

    def _edit_held(self, sid, operation, args, revision, request_id, holder):
        with self._atomic() as conn:
            state = self._get(conn, sid)
            replay = self._request(conn, sid, request_id, operation, {**args, 'revision': revision})
            if replay is not None:
                return replay
            self._revision(state, revision)
            if state['task'] is None:
                raise TaskError('invalid_answer', '请先描述当前任务。')
            # start/message admitted this exact immutable version. Recheck stored
            # bytes/sources here, then permit only scoped authoring operations.
            # The saved result still passes full consumer/compiler validation;
            # repeating the baseline SHACL before every answer adds no new gate.
            graph = self._graph(state, conn, inspect_structure=False)
            sources = []
            if operation == 'complete':
                revocations = self.governance._revocations(conn, state['ontology_id'])
                graph, state['task'], sources = task_knowledge.apply_answers(graph, state['task'], args['answers'],
                    mode=state['mode'], revocations=revocations)
                self._save_version(conn, state, graph, sources)
            elif operation == 'generate':
                pass  # Explicit continuation: reuse the selected task; no LLM or version edit.
            elif operation == 'configure':
                graph = task_knowledge.replace_configuration(graph, state['task'], mode=state['mode'],
                    revocations=self.governance._revocations(conn, state['ontology_id']), **args)
                self._save_version(conn, state, graph)
                state['messages'].append({'role': 'user', 'content': '更换' +
                    ('感知配置' if args['field'] == 'hasPerceptionProfile' else '放置配置') + '，保存为新的本体版本。'})
            else:
                field, target, spec = args['field'], args['target'], args['create']
                if field not in ENTITY_FIELDS or not any(i.get('field') == field for i in state['issues']):
                    raise TaskError('invalid_answer', '这不是当前需要澄清的对象。')
                kind = ENTITY_FIELDS[field][0]
                if (target is None) == (spec is None):
                    raise TaskError('invalid_answer', '请选择已有对象或明确新建对象。')
                if spec is not None:
                    graph, selected = task_knowledge.create_entity(graph, spec, kind)
                    self._save_version(conn, state, graph)
                else:
                    selected = task_knowledge.authoring.iri(target)
                    if (selected, RDF.type, S[kind]) not in graph:
                        raise TaskError('invalid_answer', '对象类型不匹配。')
                state['task'][field] = str(selected)
                state['messages'].append({'role': 'user', 'content': '明确选择' + ENTITY_FIELDS[field][1] + '：' + str(selected)})
            _clear(state)
            state['revision'] += 1
            self._begin(state, holder)
            self._put(conn, state)
        try:
            self._evaluate(state)
        except consumer.GraphValidationError as exc:
            _validation_failure(state, exc, saved=True)
        except OSError:
            state.update(status='error', error={'code': 'generation_error',
                'message': '信息已保存，但行为树结果暂时无法保存。请稍后重试生成。'})
        except ValueError as exc:
            code = getattr(exc, 'code', 'generation_error')
            state.update(status='error', error={'code': code,
                'message': '信息已保存，但当前本体尚未满足行为树应用要求，请重新检查后继续。'
                    if code == 'application_not_ready' else
                    '信息已保存，但暂时无法生成行为树。请检查本体内容后重试。'})
        except Exception:
            self._unexpected(state)
        return self._conclude(state, request_id)

    def read_candidate(self, session_id, *, expected_revision, run_id=None, artifact_id=None):
        state = self.get(session_id)
        if expected_revision != state['revision'] or (run_id is not None and state['candidate'] != {
            'run_id': run_id, 'artifact_id': artifact_id}):
            raise TaskError('stale_result', '任务已变化，旧下载已失效。')
        if state['status'] != 'generated' or not state['candidate']:
            raise TaskError('no_candidate', '当前任务尚无可下载的行为树。')
        try:
            return RunStore(self.root, read_only=True).read_artifact(**state['candidate'])
        except (ValueError, OSError, KeyError) as exc:
            raise TaskError('artifact_integrity', '登记的 XML 文件缺失或已损坏。') from exc

    def _check_size(self, content):
        """推理与 SHACL 之前先解析计数，超过三元组上限即拒绝。"""
        try:
            text = content.decode('utf-8-sig')
            if '<!DOCTYPE' in text or '<!ENTITY' in text:
                raise ValueError('RDF/XML 不允许 DTD 或实体声明。')
            size = len(Graph().parse(data=text, format='xml'))
        except (ValueError, TypeError, SAXException, RDFError) as exc:
            raise TaskError('invalid_ontology', 'OWL 文件损坏、模式不匹配或不符合平台契约。') from exc
        if size > self.max_triples:
            raise TaskError('ontology_too_large', f'本体三元组超过上限 {self.max_triples}。')

    def _imported(self, conn, *, name, mode, sha):
        """同名、同模式、同字节的有效导入直接复用。"""
        from ontology_assets.lifecycle import state_in
        rows = conn.execute("""SELECT v.ontology_id, v.version_id, v.path, v.byte_size,
            s.path AS source_path, s.byte_size AS source_size
            FROM versions v JOIN assets a ON a.ontology_id=v.ontology_id
            JOIN sources s ON s.source_asset_id=json_extract(v.source_asset_ids,'$[0]')
                AND s.role='imported_ontology' AND s.sha256=v.payload_sha256
            WHERE a.domain='robotics' AND a.name=? AND v.payload_sha256=? AND v.parent_version_id IS NULL
            AND json_extract(v.metadata,'$.build_recipe')='owl_import' AND json_extract(v.metadata,'$.mode')=?
            ORDER BY v.rowid""", (name, sha, mode)).fetchall()
        for row in rows:
            if state_in(conn, row['ontology_id'])['state'] != 'active':
                continue
            try:
                self.storage.verify_file(row['path'], sha, row['byte_size'])
                self.storage.verify_file(row['source_path'], sha, row['source_size'])
            except (ValueError, OSError):
                continue
            return {'ontology_id': row['ontology_id'], 'version_id': row['version_id'], 'mode': mode}
        return None

    def _import_source(self, conn, content, sha):
        for row in conn.execute("SELECT * FROM sources WHERE role='imported_ontology' AND sha256=? AND byte_size=? "
                                'ORDER BY rowid', (sha, len(content))).fetchall():
            try:
                self.storage.verify_file(row['path'], sha, row['byte_size'])
                return dict(row)
            except (ValueError, OSError):
                continue
        return self.assets._put_source(conn, content, role='imported_ontology', media_type='application/rdf+xml')

    def import_owl(self, *, content, name, mode, request_id):
        _text(name, '本体名称', 256)
        self._check_size(content)
        try:
            consumer.load_ontology_bytes(content, mode=mode)
        except (ValueError, TypeError) as exc:
            raise TaskError('invalid_ontology', 'OWL 文件损坏、模式不匹配或不符合平台契约。') from exc
        sha = digest(content)
        with self._atomic() as conn:
            replay = self._request(conn, 'import', request_id, 'import',
                {'name': name, 'mode': mode, 'sha256': sha})
            if replay is not None:
                return replay
            existing = self._imported(conn, name=name, mode=mode, sha=sha)
            if existing is not None:
                return self._reply(conn, 'import', request_id, existing)
            asset = self.assets._create_asset(conn, name, 'robotics')
            source = self._import_source(conn, content, sha)
            version = self.assets._add_version(conn, asset['ontology_id'], content, payload_kind='robotics_rdf',
                source_asset_ids=[source['source_asset_id']], metadata={'mode': mode, 'profile_id': 'ur_pick_place',
                'build_recipe': 'owl_import'})
            result = {'ontology_id': asset['ontology_id'], 'version_id': version['version_id'], 'mode': mode}
            return self._reply(conn, 'import', request_id, result)
