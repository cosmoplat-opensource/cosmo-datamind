"""Application history retains distinct task runs and immutable downloads — DR-151."""
import json

from tests.build_pipeline_support import db_rows
from tests.build_runtime_support import BASE_URL, http_app
from tests.robotics_task_support import fixture, model, start, message, TEXT
from domain_runs.robotics_task_service import TaskService
from domain_runs import RunStore


def get(client, path):
    return client.get('/api/robotics/tasks' + path, base_url=BASE_URL)


def test_history_keeps_multiple_runs_and_sessions_with_fixed_results(tmp_path):
    with http_app(tmp_path) as (_, client, _, root):
        assets, version, _ = fixture(root, ready=True)
        model_client, transport = model()
        service = TaskService(root, model_client, generation_policy='offline')
        first = message(service, start(service, version))
        assert first['status'] == 'generated'
        second = service.generate(first['session_id'], expected_revision=first['revision'], request_id='again')
        assert second['status'] == 'generated' and first['run_id'] != second['run_id']
        draft = start(service, version, request_id='second-task')
        before = db_rows(root)
        response = get(client, '?limit=2')
        assert response.status_code == 200
        listing = response.get_json()
        assert listing['total'] == 3 and len(listing['items']) == 2
        rest = get(client, '?limit=2&offset=2').get_json()['items']
        items = listing['items'] + rest
        assert {r['run_id'] for r in items if r['kind'] == 'generation'} == {first['run_id'], second['run_id']}
        assert any(r['session_id'] == draft['session_id'] and r['kind'] == 'task' for r in items)
        assert all(r['asset_name'] == first['asset_name'] and r['version_number'] == first['version_number'] for r in items)
        assert len(get(client, '?q=' + first['asset_name']).get_json()['items']) == 3
        assert get(client, '?q=不存在的任务').get_json()['items'] == []
        for saved in [first, second]:
            path = f"/{saved['session_id']}/generations/{saved['run_id']}"
            result = get(client, path)
            assert result.status_code == 200
            body = result.get_json()
            assert body['tree'] == saved['tree'] and body['version_id'] == saved['version_id']
            assert body['title'] == TEXT and body['read_only'] is True
            raw = get(client, path + '/candidate')
            assert raw.status_code == 200
            assert raw.data == RunStore(root, read_only=True).read_artifact(**saved['candidate'])
        assert get(client, f"/{draft['session_id']}/generations/{first['run_id']}").status_code == 404
        assert db_rows(root) == before
        # No list/read operation repeats extraction; one original parse only.
        assert len(transport.calls) == 1


def test_history_empty_validation_and_legacy_records_are_read_only(tmp_path):
    with http_app(tmp_path, enabled=False) as (_, client, _, root):
        assert get(client, '').get_json() == {'items': [], 'total': 0, 'limit': 30, 'offset': 0}
        assert not (root / 'domain.sqlite3').exists()
    with http_app(tmp_path / 'existing') as (_, client, _, root):
        _, version, build = fixture(root)
        service = TaskService(root, model()[0])
        state = start(service, version)
        with service.storage.transaction(write=True) as conn:
            record = json.loads(conn.execute('SELECT record FROM robotics_task_sessions').fetchone()[0])
            record.pop('created_at', None); record.pop('updated_at', None)
            conn.execute('UPDATE robotics_task_sessions SET record=?', (json.dumps(record),))
        before = db_rows(root)
        item = get(client, '').get_json()['items'][0]
        assert item['updated_at'] is None and item['status'] == 'idle'
        for query in ['?limit=0', '?limit=101', '?offset=-1', '?limit=a', '?q=a&q=b', '?extra=x']:
            assert get(client, query).status_code == 400
        assert get(client, f"/{state['session_id']}/generations/{build['run_id']}").status_code == 404
        assert db_rows(root) == before


def test_history_rejects_corrupted_candidate(tmp_path):
    with http_app(tmp_path) as (_, client, _, root):
        _, version, _ = fixture(root, ready=True)
        service = TaskService(root, model()[0], generation_policy='offline')
        saved = message(service, start(service, version))
        runs = RunStore(root)
        artifact = next(a for a in runs.artifacts(saved['run_id']) if a['kind'] == 'candidate')
        (root / artifact['path']).write_bytes(b'broken')
        path = f"/{saved['session_id']}/generations/{saved['run_id']}"
        for suffix in ['', '/candidate']:
            response = get(client, path + suffix)
            assert response.status_code == 409
            assert response.get_json()['error']['code'] == 'artifact_integrity'


def test_legacy_generated_title_comes_from_saved_response_without_migration(tmp_path):
    with http_app(tmp_path) as (_, client, _, root):
        _, version, _ = fixture(root, ready=True)
        service = TaskService(root, model()[0], generation_policy='offline')
        saved = message(service, start(service, version))
        with service.storage.transaction(write=True) as conn:
            record = json.loads(conn.execute('SELECT record FROM robotics_task_sessions').fetchone()[0])
            record.pop('generation_titles'); record.pop('task_description')
            conn.execute('UPDATE robotics_task_sessions SET record=?', (json.dumps(record),))
            for row in conn.execute('SELECT rowid,response FROM robotics_task_requests WHERE response IS NOT NULL').fetchall():
                response = json.loads(row['response'])
                response.pop('task_description', None); response.pop('generation_titles', None)
                conn.execute('UPDATE robotics_task_requests SET response=? WHERE rowid=?', (json.dumps(response), row['rowid']))
        before = db_rows(root)
        assert get(client, '').get_json()['items'][0]['title'] == TEXT
        path = f"/{saved['session_id']}/generations/{saved['run_id']}"
        assert get(client, path).get_json()['title'] == TEXT
        assert db_rows(root) == before


def test_read_only_history_before_first_task(tmp_path):
    import sqlite3
    import pytest
    from domain_runs.robotics_task_history import TaskHistory, TaskError, _legacy_titles, _title
    from ontology_assets import AssetStore

    history = TaskHistory(tmp_path)
    with pytest.raises(TaskError) as caught:
        history.list(q="工" * 201)
    assert caught.value.code == "invalid_request"
    for initialize in [False, True]:
        if initialize:
            AssetStore(tmp_path)
        assert history.list()["total"] == 0
        with pytest.raises(TaskError) as caught:
            history.get("missing", "missing")
        assert caught.value.code == "not_found"
    assert _title({}, {"run_id": "old", "task": {"part": "urn:part#零件", "station": "工位"}}) == "将零件放到工位"
    with sqlite3.connect(":memory:") as conn:
        state = {"s": {}}
        _legacy_titles(conn, state)
        conn.execute("CREATE TABLE robotics_task_requests(response text)")
        conn.execute("INSERT INTO robotics_task_requests VALUES (?)", (json.dumps({"run_id": "r", "session_id": "s"}),))
        _legacy_titles(conn, state)
        assert state == {"s": {}}


def test_missing_candidate_and_session_have_distinct_errors(tmp_path, monkeypatch):
    import pytest
    from domain_runs.robotics_task_history import TaskHistory, TaskError

    _, version, _ = fixture(tmp_path, ready=True)
    service = TaskService(tmp_path, model()[0], generation_policy="offline")
    result = message(service, start(service, version))
    history = TaskHistory(tmp_path)
    with pytest.raises(TaskError) as caught:
        history.get("unknown", result["run_id"])
    assert caught.value.code == "not_found"
    import domain_runs.robotics_task_history as history_api

    for invalid in ({"session_ref": None}, {"ontology_id": "missing"}):
        with monkeypatch.context() as patch:
            decode = history_api._decode
            patch.setattr(
                history_api, "_decode", lambda row, decode=decode, invalid=invalid: dict(decode(row), **invalid)
            )
            assert all(x["kind"] != "generation" for x in history.list()["items"])
    monkeypatch.setattr(RunStore, "manifest", lambda *_: {"artifacts": []})
    with pytest.raises(TaskError) as caught:
        history.get(result["session_id"], result["run_id"])
    assert caught.value.code == "artifact_integrity"
