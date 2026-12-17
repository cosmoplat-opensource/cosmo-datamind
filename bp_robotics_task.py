"""Task, completion and optional OWL import HTTP composition — DR-145 / DR-148."""
import io
import logging
import sqlite3
import threading

from flask import Blueprint, jsonify, request, send_file

import bp_robotics_common as common
from domain_runs.robotics_task_service import TaskError, TaskService
from domain_runs.robotics_task_history import TaskHistory
from domains.robotics.task_model import ModelClient, ModelError

# 同步构建演示示例时，进程内同时只允许一次。
_DEMO_SLOTS = threading.BoundedSemaphore(1)
_LOG = logging.getLogger(__name__)
TASK_STATUS = {'not_found': 404, 'session_conflict': 409, 'request_conflict': 409, 'task_busy': 409,
    'stale_result': 409, 'no_candidate': 409, 'artifact_integrity': 409, 'save_failed': 503,
    'invalid_answer': 422, 'invalid_ontology': 422, 'ontology_deleted': 409, 'stale_lifecycle': 409,
    'demo_busy': 409, 'ontology_too_large': 413}


def init_app(app, runtime):
    bp = Blueprint('robotics_task', __name__)
    if runtime.enabled:
        try:
            # 服务启动时对账:上次进程留下的 running 任务与悬空生成运行标为中断。
            TaskService(runtime.root).recover_interrupted()
        except (TaskError, OSError, sqlite3.Error):
            _LOG.exception('机器人任务启动对账失败，将在下一次写操作或删除本体前修复')

        def reconcile_tasks():
            # 读任务不写库:无人处理的 running 由这里(删除/恢复本体前)和下一次写操作收尾,不挡删除。
            if (runtime.root / 'domain.sqlite3').is_file():
                TaskService(runtime.root).recover_interrupted()
        import asset_lifecycle
        asset_lifecycle.RECONCILERS[:] = [f for f in asset_lifecycle.RECONCILERS
                                          if getattr(f, '__name__', '') != 'reconcile_tasks'] + [reconcile_tasks]

    def service(*, write=True):
        if write:
            runtime.writer()
        if not (runtime.root / 'domain.sqlite3').is_file():
            raise TaskError('not_found', '尚无任务记录。')
        guards = getattr(runtime, 'guards', None) or {}
        options = {'max_triples': guards['max_triples']} if 'max_triples' in guards else {}
        return TaskService(runtime.root, generation_policy='offline', **options)

    body = common.json_object
    common.install(bp, domain_errors=((TaskError, TASK_STATUS, 400), (ModelError, TASK_STATUS, 400)),
                   too_large_message='文件超过大小限制。', malformed_message='请求格式不正确。')

    @bp.get('/api/robotics/task-capabilities')
    def capabilities():
        return jsonify(enabled=runtime.enabled, model=ModelClient.from_datamind().status())

    @bp.get('/api/robotics/tasks')
    def history():
        # DR-151: read-only even when robotics is disabled or no database exists.
        if set(request.args) - {'limit', 'offset', 'q'} or any(len(request.args.getlist(k)) != 1 for k in request.args):
            raise TaskError('invalid_request', '不支持的历史查询参数。')
        try:
            limit, offset = int(request.args.get('limit', '30')), int(request.args.get('offset', '0'))
        except ValueError:
            raise TaskError('invalid_request', '分页参数不正确。') from None
        return jsonify(TaskHistory(runtime.root).list(limit=limit, offset=offset, q=request.args.get('q', '')))

    @bp.get('/api/robotics/tasks/<session_id>/generations/<run_id>')
    def generation(session_id, run_id):
        return jsonify(TaskHistory(runtime.root).get(session_id, run_id))

    @bp.get('/api/robotics/tasks/<session_id>/generations/<run_id>/candidate')
    def generation_download(session_id, run_id):
        raw = TaskHistory(runtime.root).candidate(session_id, run_id)
        return send_file(io.BytesIO(raw), mimetype='application/xml', as_attachment=True,
                         download_name='behavior-tree.xml', max_age=0)

    @bp.post('/api/robotics/tasks')
    def start():
        store = service()
        return jsonify(store.start(**body(('ontology_id', 'version_id', 'mode', 'request_id')))), 201

    @bp.get('/api/robotics/tasks/<session_id>')
    def get(session_id):
        return jsonify(service(write=False).get(session_id))

    @bp.post('/api/robotics/tasks/<session_id>/messages')
    def message(session_id):
        return jsonify(service().message(session_id, **body(('text', 'expected_revision', 'request_id'))))

    @bp.post('/api/robotics/tasks/<session_id>/completion')
    def complete(session_id):
        return jsonify(service().complete(session_id, **body(('answers', 'expected_revision', 'request_id'))))

    @bp.post('/api/robotics/tasks/<session_id>/generate')
    def generate(session_id):
        return jsonify(service().generate(session_id, **body(('expected_revision', 'request_id'))))

    @bp.post('/api/robotics/tasks/<session_id>/notes')
    def notes(session_id):
        return jsonify(service().save_notes(session_id, **body(('notes', 'expected_revision', 'request_id'))))

    @bp.post('/api/robotics/tasks/<session_id>/choices')
    def choose(session_id):
        return jsonify(service().choose(session_id, **body(('field', 'expected_revision', 'request_id'), ('target', 'create'))))

    @bp.post('/api/robotics/tasks/<session_id>/configurations')
    def configure(session_id):
        return jsonify(service().configure(session_id,
            **body(('field', 'expected_revision', 'request_id'), ('target', 'create'))))

    @bp.get('/api/robotics/tasks/<session_id>/candidate')
    def download(session_id):
        raw = request.args.get('revision', '')
        # “²”之类字符能通过 isdigit 却不能转成整数:只接受 ASCII 十进制。
        if (set(request.args) != {'revision'} or len(request.args.getlist('revision')) != 1
                or not raw.isascii() or not raw.isdigit() or len(raw) > 10):
            raise TaskError('invalid_request', '需要当前任务修订号。')
        content = service(write=False).read_candidate(session_id, expected_revision=int(raw))
        return send_file(io.BytesIO(content), mimetype='application/xml', as_attachment=True,
                         download_name='behavior-tree.xml', max_age=0)

    @bp.post('/api/robotics/imports')
    def import_owl():
        store = service()
        if set(request.files) != {'file'} or len(request.files.getlist('file')) != 1 or set(request.form) != {'name', 'mode', 'request_id'}:
            raise TaskError('invalid_request', '请选择一个 OWL 文件并填写名称。')
        if any(len(request.form.getlist(k)) != 1 for k in request.form):
            raise TaskError('invalid_request', '重复的表单字段。')
        content = request.files['file'].stream.read(runtime.limits['file_bytes'] + 1)
        if len(content) > runtime.limits['file_bytes']:
            return common.failure('file_too_large', '文件超过大小限制。', 413)
        return jsonify(store.import_owl(content=content, **dict(request.form))), 201

    @bp.post('/api/robotics/task-demo')
    def demo():
        store = service()
        args = body(('request_id',))
        from domain_runs.robotics_task_demo import start_demo
        # 不接受用户资产：先查重放，再复用或构建内容寻址的打包示例。
        return jsonify(start_demo(store, request_id=args['request_id'], slots=_DEMO_SLOTS)), 201

    app.register_blueprint(bp)
