"""One error contract for the four robotics blueprints: same exception → same status and body shape."""
import json
import logging
import sqlite3

import pytest
from flask import Blueprint, Flask, abort, jsonify, request

import bp_robotics
import bp_robotics_common as common
from domain_runs.build_service import BuildRequestError
from ontology_assets.storage import NotFound


class Coded(ValueError):
    def __init__(self, code, message, issues=None):
        super().__init__(message)
        self.code, self.issues = code, issues


class HostSpecific(ValueError):
    code = 'host_rule'


class HostFailure(Exception):
    pass


class HostDisk(OSError):
    pass


CASES = {
    'request': lambda: BuildRequestError('queue_full', '队列已满。', 429, issues=[{'code': 'x'}]),
    'coded': lambda: Coded('task_busy', '正在处理。'),
    'coded-default': lambda: Coded('other', '其他。', issues=[{'code': 'y'}]),
    'missing': lambda: NotFound('指定记录'),
    'bare-key': lambda: KeyError('/srv/private/internal-key'),
    'os': lambda: OSError('/srv/private/disk'),
    'sqlite': lambda: sqlite3.OperationalError('database is locked'),
    'binding': lambda: sqlite3.ProgrammingError('Error binding parameter 1: type dict is not supported'),
    'interface': lambda: sqlite3.InterfaceError('bad parameter'),
    'value': lambda: ValueError('/srv/private/payload digest mismatch'),
    'type': lambda: TypeError("list indices must be integers, not 'str' /srv/private"),
    'runtime': lambda: RuntimeError('/srv/private/unexpected'),
    'host-value': lambda: HostSpecific('host'),
    'host-failure': lambda: HostFailure('host'),
    'host-disk': lambda: HostDisk('host'),
}


@pytest.fixture
def client():
    app = Flask('robotics-error-contract')
    app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=False, MAX_CONTENT_LENGTH=64)
    app.register_error_handler(HostSpecific, lambda exc: (jsonify(error={'code': exc.code, 'message': 'host'}), 418))
    app.register_error_handler(HostFailure, lambda exc: (jsonify(error='host failure'), 502))
    app.register_error_handler(HostDisk, lambda exc: (jsonify(error='host disk'), 507))
    bp = Blueprint('probe', __name__)
    assert callable(common.install(bp, domain_errors=((Coded, {'task_busy': 409}, 400),),
                                   not_found_message='没有这条记录。', integrity_message='内容无效。'))

    @bp.get('/raise/<name>')
    def fail(name):
        raise CASES[name]()

    @bp.get('/abort/<int:status>')
    def stop(status):
        abort(status)

    @bp.post('/json')
    def read():
        return jsonify(common.json_object(('request_id',), ('expected_revision', 'asset_ref')))

    @bp.post('/upload')
    def upload():
        return jsonify(size=len(request.get_data()))

    @bp.get('/query')
    def query():
        common.query_fields({'limit', 'revision'})
        return jsonify(limit=common.integer_arg('limit', 20, 1, 100), revision=common.digits(request.args.get('revision', '0')))
    app.register_blueprint(bp)
    return app.test_client()


@pytest.mark.parametrize('name,status,code', [
    ('request', 429, 'queue_full'), ('coded', 409, 'task_busy'), ('coded-default', 400, 'other'),
    ('missing', 404, 'not_found'), ('bare-key', 500, 'internal_error'), ('os', 503, 'storage_unavailable'),
    ('sqlite', 503, 'storage_unavailable'), ('binding', 500, 'internal_error'), ('interface', 500, 'internal_error'),
    ('value', 409, 'artifact_integrity'), ('type', 500, 'internal_error'), ('runtime', 500, 'internal_error'),
    ('host-value', 418, 'host_rule')])
def test_every_exception_maps_to_one_status_with_the_shared_error_shape(client, caplog, name, status, code):
    with caplog.at_level(logging.WARNING):
        response = client.get('/raise/' + name)
    body = response.get_json()
    assert response.status_code == status and body['error']['code'] == code, body
    assert set(body) == {'error'} and set(body['error']) <= {'code', 'message', 'issues'}
    assert '/srv/private' not in json.dumps(body, ensure_ascii=False), 'exception text must not reach the client'
    if code == 'internal_error':
        assert body['error']['message'] == common.INTERNAL_MESSAGE
        assert any(record.exc_info for record in caplog.records), 'details stay in the server log'


def test_issues_are_kept_and_messages_are_fixed(client):
    assert client.get('/raise/request').get_json()['error']['issues'] == [{'code': 'x'}]
    assert client.get('/raise/coded-default').get_json()['error']['issues'] == [{'code': 'y'}]
    assert 'issues' not in client.get('/raise/coded').get_json()['error']
    assert client.get('/raise/missing').get_json()['error']['message'] == '没有这条记录。'
    assert client.get('/raise/value').get_json()['error']['message'] == '内容无效。'
    # Handlers the host registered for more specific errors are not shadowed by the catch-all.
    assert client.get('/raise/host-failure').status_code == 502
    assert client.get('/raise/host-disk').status_code == 507
    assert client.get('/abort/403').status_code == 403  # framework errors keep their own status


def test_request_validation_helpers_reject_wrong_types_before_any_service_runs(client):
    assert client.post('/json', json={'request_id': 'r', 'expected_revision': 3}).status_code == 200
    for payload in ([1], {'other': 1}, {'request_id': 'r', 'extra': 1}, {'request_id': 'r', 'expected_revision': '3'},
                    {'request_id': 'r', 'expected_revision': True}, {'request_id': 'r', 'expected_revision': -1}):
        response = client.post('/json', json=payload)
        assert response.status_code == 400 and response.get_json()['error']['code'] == 'invalid_request', payload
    assert client.post('/json', data='x', content_type='text/plain').status_code == 400
    assert client.post('/json', data='{bad', content_type='application/json').get_json()['error']['code'] == 'invalid_request'
    too_large = client.post('/upload', data=b'x' * 4096, content_type='application/octet-stream')
    assert too_large.status_code == 413 and too_large.get_json()['error']['code'] == 'file_too_large'
    assert client.get('/query?limit=5&revision=12').get_json() == {'limit': 5, 'revision': 12}
    for bad in ('limit=0', 'limit=101', 'limit=5&limit=6', 'other=1', 'revision=%C2%B2', 'revision=-1', 'revision=12345678901',
                'revision=%D9%A3'):
        assert client.get('/query?' + bad).status_code == 400, bad
    for value in ({'id': 'x'}, ['x'], 7, None, '', ' ', 'x' * 300, 'a\0b'):
        with pytest.raises(BuildRequestError):
            common.identifier(value)
    assert common.identifier('run_1') == 'run_1' and common.revision(0) == 0
    ref = {'ontology_id': 'ont_1', 'version_id': 'ver_1'}
    assert common.reference(ref) is ref
    for value in (['ontology_id', 'version_id'], 7, {'ontology_id': 'o'}, {'ontology_id': 'o', 'version_id': ['v']},
                  {**ref, 'extra': 1}):
        with pytest.raises(BuildRequestError):
            common.reference(value)
    with pytest.raises(BuildRequestError):
        common.digits(12)


@pytest.fixture
def robotics(tmp_path):
    app = Flask('robotics-http-contract')
    root, work = tmp_path / 'assets', tmp_path / 'work'
    work.mkdir()
    app.config.update(TESTING=True, PROPAGATE_EXCEPTIONS=False, DATAMIND_ROBOTICS_ENABLED=True,
                      DATAMIND_DOMAIN_STORAGE_ROOT=str(root))
    runtime = bp_robotics.init_app(app, workdir=work, legacy_catalog=lambda: [], start_executor=False)
    try:
        yield app.test_client(), runtime, root
    finally:
        runtime.close()


def failed(response, status, code):
    body = response.get_json()
    assert response.status_code == status and body['error']['code'] == code, (response.status_code, body)
    return body['error']


def test_malformed_identifiers_and_revisions_are_client_errors_on_real_routes(robotics):
    client, _, root = robotics
    from tests.robotics_design_support import Harness
    state = Harness(root).submit(description='整理技能及调用参数')
    sid = state['session_id']
    retry = lambda run: client.post(f'/api/robotics/design-sessions/{sid}/retry',
                                    json={'request_id': 'r1', 'expected_revision': 0, 'failed_run_id': run})
    for bad in ({'run_id': 'x'}, ['x'], 7, None):
        failed(retry(bad), 400, 'invalid_request')
    failed(retry('run_missing'), 409, 'retry_conflict')
    failed(client.post(f'/api/robotics/design-sessions/{sid}/messages', json={
        'text': ['x'], 'request_id': 'm1', 'expected_revision': 0, 'expected_stage': 'classes'}), 400, 'invalid_request')
    failed(client.get(f'/api/robotics/design-sessions/{sid}/revisions/%C2%B2'), 400, 'invalid_request')
    failed(client.post('/api/domain-runs/run_x/retry', json={'request_id': {'a': 1}}), 400, 'invalid_request')
    failed(client.get('/api/domain-runs/run_missing'), 404, 'not_found')
    failed(client.get('/api/domain-runs?limit=%C2%B2'), 400, 'invalid_request')
    # Task download: "²" passes str.isdigit() but is not a number.
    for query in ('revision=%C2%B2', 'revision=%D9%A3', 'revision=1&revision=2', 'revision=12345678901', ''):
        failed(client.get('/api/robotics/tasks/task_x/candidate?' + query), 400, 'invalid_request')
    failed(client.get('/api/robotics/tasks/task_missing/candidate?revision=0'), 404, 'not_found')
    failed(client.post('/api/robotics/tasks/task_x/messages', json={'text': 't', 'expected_revision': '1', 'request_id': 'r'}),
           400, 'invalid_request')
    failed(client.post('/api/robotics/tasks/task_x/messages', data='x', content_type='text/plain'), 400, 'invalid_request')
    # Adaptation: asset references and ids must be objects/strings of the documented shape.
    prefix = '/api/robotics/application-adaptations'
    for ref in (['ontology_id', 'version_id'], 7, 'x', {'ontology_id': ['o'], 'version_id': 'v'}):
        failed(client.post(prefix + '/adapt_x/rebase', json={'asset_ref': ref, 'expected_revision': 0, 'request_id': 'r'}),
               400, 'invalid_request')
    failed(client.post(prefix + '/adapt_x/rebase', json={'asset_ref': {'ontology_id': 'o', 'version_id': 'v'},
                                                        'expected_revision': 0, 'request_id': 'r'}), 404, 'not_found')
    failed(client.post(prefix, json={'ontology_id': ['o'], 'version_id': 'v', 'mode': 'real', 'task_ref': None,
                                     'request_id': 'r'}), 400, 'invalid_request')
    failed(client.post(prefix, json={'ontology_id': 'o', 'version_id': 'v', 'mode': 'real', 'task_ref': 'task',
                                     'request_id': 'r'}), 400, 'invalid_request')
    failed(client.post(prefix + '/adapt_x/submit', json={'expected_revision': 0, 'request_id': 'r', 'bindings': 'x'}),
           400, 'invalid_request')
    failed(client.get(prefix + '/adapt_missing'), 404, 'not_found')
    # Governance routes share the same mapping.
    failed(client.get('/api/ontology-assets/ont_missing/versions/ver_x/knowledge'), 404, 'not_found')


@pytest.mark.parametrize('error,status,code', [
    (KeyError('/srv/private/bug'), 500, 'internal_error'), (TypeError('/srv/private/bug'), 500, 'internal_error'),
    (ValueError('/srv/private/digest'), 409, 'artifact_integrity'), (OSError('/srv/private/disk'), 503, 'storage_unavailable'),
    (sqlite3.OperationalError('locked'), 503, 'storage_unavailable'),
    (sqlite3.ProgrammingError('binding'), 500, 'internal_error'), (NotFound('x'), 404, 'not_found')])
def test_the_four_blueprints_answer_the_same_failure_the_same_way(robotics, monkeypatch, error, status, code):
    client, runtime, root = robotics
    from tests.robotics_design_support import Harness
    Harness(root).submit(description='整理技能及调用参数')  # the storage exists; services are reachable
    import bp_robotics_review
    from domain_runs.robotics_application_service import ApplicationService
    from domain_runs.robotics_task_service import TaskService

    def explode(*args, **kwargs):
        raise error
    monkeypatch.setattr(runtime, 'runs', explode)
    monkeypatch.setattr(TaskService, 'get', explode)
    monkeypatch.setattr(ApplicationService, 'get', explode)
    monkeypatch.setattr(bp_robotics_review, 'require_robotics', explode)
    seen = set()
    for path in ('/api/domain-runs/run_x', '/api/robotics/tasks/task_x', '/api/robotics/application-adaptations/adapt_x',
                 '/api/ontology-assets/ont_x/versions/ver_x/knowledge'):
        body = failed(client.get(path), status, code)
        assert '/srv/private' not in json.dumps(body, ensure_ascii=False)
        seen.add((status, code))
    assert seen == {(status, code)}


def test_domain_errors_keep_their_codes_statuses_and_issues(robotics, monkeypatch):
    client, runtime, root = robotics
    from tests.robotics_design_support import Harness
    Harness(root).submit(description='整理技能及调用参数')
    import bp_robotics_review
    from domain_runs.robotics_application_service import ApplicationError, ApplicationService
    from domain_runs.robotics_task_service import TaskError, TaskService
    from domains.robotics.task_model import ModelError
    from ontology_assets.governance import GovernanceError
    from ontology_assets.lifecycle import LifecycleError
    issues = [{'code': 'schema.role_conflict', 'message': '角色冲突'}]

    def raising(error):
        def explode(*args, **kwargs):
            raise error
        return explode
    task, adaptation = '/api/robotics/tasks/task_x', '/api/robotics/application-adaptations/adapt_x'
    for error, status in ((TaskError('task_busy', '忙'), 409), (TaskError('invalid_answer', '错'), 422),
                          (TaskError('save_failed', '存'), 503), (TaskError('ontology_too_large', '大'), 413),
                          (TaskError('unknown_code', '其他'), 400), (ModelError('model_timeout', '超时'), 400),
                          (BuildRequestError('feature_disabled', '未启用', 503, issues=issues), 503),
                          (LifecycleError('ontology_deleted'), 409)):
        monkeypatch.setattr(TaskService, 'get', raising(error))
        body = failed(client.get(task), status, error.code)
        assert body['message'] == str(error) and body.get('issues') == getattr(error, 'issues', None)
    for error, status in ((ApplicationError('role_conflict', '冲突', issues=issues), 409),
                          (ApplicationError('storage_unavailable', '存储'), 503), (ApplicationError('other', '其他'), 400),
                          (BuildRequestError('queue_full', '满', 429, issues=issues), 429),
                          (LifecycleError('ontology_deleted'), 409)):
        monkeypatch.setattr(ApplicationService, 'get', raising(error))
        body = failed(client.get(adaptation), status, error.code)
        assert body.get('issues') == getattr(error, 'issues', None)
    knowledge = '/api/ontology-assets/ont_x/versions/ver_x/knowledge'
    for error, status, code in ((GovernanceError('not_found', 'x'), 404, 'not_found'),
                                (GovernanceError('self_review', 'x'), 409, 'self_review'),
                                (GovernanceError('reviewer_invalid', 'x'), 422, 'reviewer_invalid'),
                                (GovernanceError('quota_exceeded', 'x'), 413, 'quota_exceeded'),
                                (GovernanceError('view_unavailable', 'x'), 422, 'view_unavailable'),
                                (GovernanceError('invalid_request', 'x'), 422, 'domain_validation'),
                                (BuildRequestError('artifact_integrity', '损坏', 409, issues=issues), 409, 'artifact_integrity')):
        monkeypatch.setattr(bp_robotics_review, 'require_robotics', raising(error))
        body = failed(client.get(knowledge), status, code)
        if isinstance(error, BuildRequestError):
            assert body['issues'] == issues, 'issues were dropped by this blueprint before'


def test_capabilities_report_a_dead_executor_and_startup_reconciles_tasks(robotics, monkeypatch):
    client, runtime, root = robotics
    ready = client.get('/api/robotics/capabilities').get_json()
    assert 'executor_unavailable' not in json.dumps(ready)

    class Dead:
        alive = False

        def ensure(self):
            pass

        def stop(self):
            pass
    runtime.executor = Dead()
    body = client.get('/api/robotics/capabilities').get_json()
    assert body['build_ready'] is False and body['configuration_issue']['code'] == 'executor_unavailable'
    runtime.executor = None
    # A failing startup reconciliation is logged and never prevents the application from starting.
    from domain_runs.robotics_task_service import TaskService
    import bp_robotics_task
    monkeypatch.setattr(TaskService, 'recover_interrupted', lambda self: (_ for _ in ()).throw(sqlite3.OperationalError('locked')))
    app = Flask('second-host')
    bp_robotics_task.init_app(app, runtime)
    assert 'robotics_task' in app.blueprints
