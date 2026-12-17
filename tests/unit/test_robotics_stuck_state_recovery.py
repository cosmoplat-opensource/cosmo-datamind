"""Stuck `running` states must always end: task sessions, generation runs, design and adaptation runs."""
import fcntl
import json
import os
import sqlite3
import threading
import time

import pytest

from domain_runs import RunStore
from domain_runs.robotics_task_service import (INTERNAL_MESSAGE, INTERRUPTED_MESSAGE, TaskError, TaskService)
from domain_runs.verification import verify_storage
from tests.robotics_task_support import fixture, model, start, message, assert_generated


def stored(root, session):
    with sqlite3.connect(root / 'domain.sqlite3') as conn:
        row = conn.execute('SELECT record FROM robotics_task_sessions WHERE session_id=?', (session['session_id'],)).fetchone()
    return json.loads(row[0])


def force_running(root, session, *, since=None):
    """Reproduce a process that died after committing `running` (no owner lock remains)."""
    record = stored(root, session)
    record.update(status='running', revision=record['revision'] + 1)
    if since is not None:
        record['running_since'] = since
    with sqlite3.connect(root / 'domain.sqlite3') as conn:
        conn.execute('UPDATE robotics_task_sessions SET record=? WHERE session_id=?',
                     (json.dumps(record, ensure_ascii=False), session['session_id']))
    return record


def ready(root):
    _, version, _ = fixture(root, ready=True)
    client, transport = model()
    return TaskService(root, model_client=client, generation_policy='offline'), version, transport


@pytest.mark.parametrize('error', [KeyError('internal /srv/secret/path'), TypeError('boom'), StopIteration(),
                                  sqlite3.OperationalError('database is locked')])
def test_unexpected_error_during_message_ends_as_sanitized_error_not_running(tmp_path, monkeypatch, error):
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)

    def explode(*args, **kwargs):
        raise error
    monkeypatch.setattr(tasks.model, 'parse', explode)
    state = message(tasks, session)
    assert state['status'] == 'error' and 'running_since' not in state
    assert state['error'] == {'code': 'generation_error', 'message': INTERNAL_MESSAGE}
    assert 'secret' not in json.dumps(state, ensure_ascii=False)
    assert stored(tmp_path, session)['status'] == 'error'
    # The session is usable again: the next write is admitted instead of task_busy.
    monkeypatch.undo()
    again = message(tasks, state, request_id='again')
    assert again['status'] != 'running' and again['revision'] == state['revision'] + 1, again.get('error')
    assert not list(tmp_path.glob('.task-*.lock'))


def test_unexpected_error_after_edit_keeps_saved_information_and_ends(tmp_path, monkeypatch):
    tasks, version, _ = ready(tmp_path)
    state = message(tasks, start(tasks, version))
    monkeypatch.setattr(tasks, '_evaluate', lambda state: (_ for _ in ()).throw(RuntimeError('private detail')))
    failed = tasks.generate(state['session_id'], expected_revision=state['revision'], request_id='explode')
    assert failed['status'] == 'error' and failed['error']['message'] == INTERNAL_MESSAGE
    assert failed['candidate'] is None and failed['tree'] is None
    monkeypatch.undo()
    again = tasks.generate(failed['session_id'], expected_revision=failed['revision'], request_id='retry')
    assert_generated(tmp_path, again)


def test_failing_result_save_falls_back_to_a_recorded_error(tmp_path, monkeypatch):
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)
    real, calls = tasks._finish, []

    def broken(state, request_id):
        calls.append(request_id)
        raise sqlite3.OperationalError('disk I/O error')
    monkeypatch.setattr(tasks, '_finish', broken)
    state = message(tasks, session)
    assert calls == ['message'] and state['status'] == 'error'
    assert state['error'] == {'code': 'generation_error', 'message': INTERNAL_MESSAGE}
    assert stored(tmp_path, session)['status'] == 'error'
    # The same request id replays the recorded outcome instead of reporting "still processing".
    monkeypatch.setattr(tasks, '_finish', real)
    assert message(tasks, session) == state
    # A generation run left unfinished by the failed save does not stay busy.
    assert all(run['status'] != 'running' for run in RunStore(tmp_path).list_runs())


def test_result_save_conflict_and_validation_failures_keep_their_meaning(tmp_path, monkeypatch):
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)

    def conflict(state, request_id):
        raise TaskError('session_conflict', '任务已变化，本次迟到结果不再生效。')
    monkeypatch.setattr(tasks, '_finish', conflict)
    with pytest.raises(TaskError) as caught:
        message(tasks, session)
    assert caught.value.code == 'session_conflict'
    # The fallback itself refuses a session that already moved on.
    current = stored(tmp_path, session)

    def other(state, request_id):
        raise TaskError('save_failed', '保存失败')
    monkeypatch.setattr(tasks, '_finish', other)
    with sqlite3.connect(tmp_path / 'domain.sqlite3') as conn:
        current.update(status='idle')
        conn.execute('UPDATE robotics_task_sessions SET record=?', (json.dumps(current, ensure_ascii=False),))
    with pytest.raises(TaskError) as caught:
        tasks._conclude({**current, 'status': 'error', 'issues': [], 'messages': []}, 'late')
    assert caught.value.code == 'session_conflict'


def test_startup_reconcile_marks_orphaned_sessions_and_generation_runs_interrupted(tmp_path):
    tasks, version, _ = ready(tmp_path)
    done = message(tasks, start(tasks, version))
    orphan = start(tasks, version, request_id='second')
    force_running(tmp_path, orphan)
    runs = RunStore(tmp_path)
    run = runs.create_run(ontology_id=version['ontology_id'], version_id=version['version_id'], operation='generate_bt',
        task={}, mode='real', session_ref={'namespace': 'robotics_task', 'id': orphan['session_id']},
        components=runs.get_run(done['run_id'])['components'])
    runs.start(run['run_id'])
    foreign = runs.create_run(ontology_id=version['ontology_id'], version_id=version['version_id'], operation='generate_bt',
        task={}, mode='real', session_ref={'namespace': 'cli', 'id': 'manual'},
        components=runs.get_run(done['run_id'])['components'])
    fresh = TaskService(tmp_path, model_client=tasks.model, generation_policy='offline')
    assert fresh.recover_interrupted() == [orphan['session_id']]
    healed = fresh.get(orphan['session_id'])
    assert healed['status'] == 'error' and healed['error'] == {'code': 'generation_error', 'message': INTERRUPTED_MESSAGE}
    assert 'running_since' not in healed
    assert runs.get_run(run['run_id'])['status'] == 'interrupted'
    assert runs.get_run(foreign['run_id'])['status'] == 'queued'  # not a task-owned run: left alone
    assert fresh.get(done['session_id'])['status'] == 'generated'
    assert fresh.recover_interrupted() == []
    # Lifecycle no longer sees the asset as busy because of the dead session/run.
    runs.abandon(foreign['run_id'])
    from ontology_assets.lifecycle import LifecycleService
    assert not LifecycleService(tmp_path).preview(version['ontology_id'])['blockers']
    verify_storage(tmp_path)
    assert runs.abandon(run['run_id']) is False


def test_polling_and_next_write_heal_an_orphan_while_a_live_owner_is_left_alone(tmp_path):
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)
    record = force_running(tmp_path, session)
    holder = []
    tasks._hold(session['session_id'], holder)  # a live worker still owns the session
    try:
        assert tasks.get(session['session_id'])['status'] == 'running'
        assert tasks.recover_interrupted() == []
        with pytest.raises(TaskError) as caught:
            tasks.message(session['session_id'], text='再来一次', expected_revision=record['revision'], request_id='busy')
        assert caught.value.code == 'task_busy'
    finally:
        tasks._release(holder)
    polled = tasks.get(session['session_id'])
    assert polled['status'] == 'error' and polled['revision'] == record['revision']
    # A late honest result may still land because the revision did not move.
    force_running(tmp_path, {**session})
    state = tasks.message(session['session_id'], text='生成把零部件A放到工位B载具B01放置位B01的行为树',
                          expected_revision=stored(tmp_path, session)['revision'], request_id='after-heal')
    assert_generated(tmp_path, state)


def test_stale_lease_is_interrupted_even_if_a_hung_owner_still_holds_the_lock(tmp_path):
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)
    holder = []
    tasks._hold(session['session_id'], holder)
    try:
        force_running(tmp_path, session, since='2000-01-01T00:00:00+00:00')
        assert tasks.get(session['session_id'])['status'] == 'error'
        force_running(tmp_path, session, since='not-a-timestamp')
        assert tasks.get(session['session_id'])['status'] == 'running'  # unreadable lease: only the lock decides
    finally:
        tasks._release(holder)


def test_owner_lock_is_exclusive_and_survives_a_predecessor_unlinking_its_file(tmp_path):
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)
    first, second = [], []
    tasks._hold(session['session_id'], first)
    started = time.monotonic()
    with pytest.raises(TaskError) as caught:
        tasks._hold(session['session_id'], second)
    assert caught.value.code == 'task_busy' and time.monotonic() - started < 5 and second == []
    # The predecessor finishes while the successor is retrying: the successor locks the new file.
    timer = threading.Timer(.2, tasks._release, args=(first,))
    timer.start()
    try:
        tasks._hold(session['session_id'], second)
    finally:
        timer.join()
    assert tasks._owned(session['session_id'])
    tasks._release(second)
    assert not tasks._owned(session['session_id']) and not list(tmp_path.glob('.task-*.lock'))
    # A leftover file from a crashed owner (unlocked) does not count as ownership.
    path = tasks._lease_path(session['session_id'])
    path.write_bytes(b'')
    assert not tasks._owned(session['session_id'])
    fd = os.open(path, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert tasks._owned(session['session_id'])
    finally:
        os.close(fd)


def test_owner_lock_retries_when_it_locked_a_file_its_predecessor_already_removed(tmp_path, monkeypatch):
    from domain_runs import robotics_task_service as module
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)
    real, seen = os.stat, []

    class Other:
        st_ino = -1

    def stat(path, *args, **kwargs):
        if str(path).endswith('.lock') and not seen:
            seen.append(path)
            return Other()  # the locked descriptor no longer is the file at this path
        return real(path, *args, **kwargs)
    monkeypatch.setattr(module.os, 'stat', stat)
    holder = []
    tasks._hold(session['session_id'], holder)
    assert len(seen) == 1 and len(holder) == 1 and tasks._owned(session['session_id'])
    tasks._release(holder)


def test_reading_an_orphaned_session_shows_the_interruption_without_writing(tmp_path, monkeypatch):
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)
    record = force_running(tmp_path, session)

    def no_write():
        raise AssertionError('GET must not open a write transaction')
    monkeypatch.setattr(tasks, '_atomic', no_write)
    shown = tasks.get(session['session_id'])
    # 展示与写入后一致(同一份中断内容、修订号不变),但库里的记录原样不动
    assert shown['status'] == 'error' and shown['error']['message'] == INTERRUPTED_MESSAGE
    assert shown['revision'] == record['revision'] and 'running_since' not in shown
    assert stored(tmp_path, session) == record
    monkeypatch.undo()
    assert tasks.recover_interrupted() == [session['session_id']]
    assert tasks.get(session['session_id'])['error'] == shown['error']


def test_deleting_an_ontology_first_closes_its_orphaned_task_sessions(tmp_path):
    import asset_lifecycle
    from domain_runs.robotics_task_service import TaskService
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)
    force_running(tmp_path, session)
    saved = list(asset_lifecycle.RECONCILERS)
    asset_lifecycle.RECONCILERS[:] = [lambda: TaskService(tmp_path).recover_interrupted(),
                                      lambda: (_ for _ in ()).throw(OSError('other domain down'))]
    try:
        asset_lifecycle.reconcile()          # 一个领域对账失败不影响其余
    finally:
        asset_lifecycle.RECONCILERS[:] = saved
    assert stored(tmp_path, session)['status'] == 'error'


def test_generation_failure_report_is_sanitized_and_failed_commit_does_not_leave_run_running(tmp_path, monkeypatch):
    from domain_runs import robotics
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)

    def leak(*args, **kwargs):
        raise RuntimeError('/srv/private/model-cache secret-token')
    monkeypatch.setattr(robotics.generation, 'generate_task', leak)
    state = message(tasks, session)
    run = RunStore(tmp_path).get_run(state['run_id'])
    assert run['status'] == 'failed'
    text = json.dumps([run['result'], state], ensure_ascii=False)
    assert 'secret-token' not in text and '/srv/private' not in text and 'RuntimeError' not in text
    assert run['result']['issues'] == [{'code': 'generation_error', 'message': '生成或校验失败，未产生行为树候选。'}]
    monkeypatch.undo()
    # A commit that cannot be saved still propagates, but the run is closed instead of staying running.
    monkeypatch.setattr(robotics, '_finish_governed', lambda *a, **k: (_ for _ in ()).throw(OSError('disk')))
    monkeypatch.setattr(RunStore, 'finish', lambda *a, **k: (_ for _ in ()).throw(OSError('disk')))
    failed = tasks.generate(state['session_id'], expected_revision=state['revision'], request_id='commit-fails')
    assert failed['status'] == 'error'
    generated = lambda: [run['status'] for run in RunStore(tmp_path).list_runs() if run['operation'] == 'generate_bt']
    assert generated() == ['failed', 'interrupted']
    # When even closing the run fails, the original error is still what the caller sees,
    # and the session's own completion closes the run it left behind.
    monkeypatch.setattr(RunStore, 'abandon', lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError('locked')))
    last = tasks.generate(failed['session_id'], expected_revision=failed['revision'], request_id='commit-fails-twice')
    assert last['status'] == 'error' and last['error']['code'] == 'generation_error'
    monkeypatch.undo()
    assert generated() == ['failed', 'interrupted', 'interrupted']


# ---- design / adaptation runs and their executors ----

def design_harness(root):
    from tests.robotics_design_support import Harness
    return Harness(root)


def test_design_run_with_transient_storage_error_ends_failed_with_manifest_and_can_retry(tmp_path, monkeypatch):
    from tests.robotics_design_support import proposals, reply
    h = design_harness(tmp_path / 'store')
    state = h.classes()
    h.runtime.responses.append(reply(proposals()[0]))
    receipt = h.message(state)
    claimed = h.service.claim_next()
    failures = []

    def broken(conn, record, *, run=None):
        failures.append(run['run_id'])
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(h.service, '_save_revision', broken)
    run = h.service.execute(claimed['run_id'])
    assert failures == [receipt['run_id']]
    runs = RunStore(h.root)
    assert runs.get_run(receipt['run_id'])['status'] == 'failed'
    assert runs.manifest(receipt['run_id'])['status'] == 'failed'
    current = h.get(state)
    assert current['status'] == 'failed' and current['error']['code'] == 'storage_error'
    assert 'locked' not in json.dumps(current, ensure_ascii=False) and current['revision'] == state['revision']
    monkeypatch.undo()
    # Neither the session nor the retry is blocked by the earlier execution claim.
    h.runtime.responses.append(reply(proposals()[0]))
    retried = h.service.retry(state['session_id'], request_id='retry-after-storage', expected_revision=current['revision'],
                              failed_run_id=receipt['run_id'])
    assert retried['status'] == 'queued' and h.run()['status'] in ('running', 'completed', 'queued')
    assert h.get(state)['status'] == 'awaiting_confirmation'
    assert run['run_id'] == receipt['run_id']


def test_design_run_unexpected_error_and_persistent_storage_outage(tmp_path, monkeypatch):
    from domain_runs import robotics_design_service as module
    from tests.robotics_design_support import proposals, reply
    h = design_harness(tmp_path / 'store')
    state = h.classes()
    h.runtime.responses.append(reply(proposals()[0]))
    receipt = h.message(state)
    claimed = h.service.claim_next()
    monkeypatch.setattr(module.tbox, 'revise', lambda *a, **k: (_ for _ in ()).throw(TypeError('private model detail')))
    h.service.execute(claimed['run_id'])
    current = h.get(state)
    assert current['status'] == 'failed' and current['error']['code'] == 'internal_error'
    assert 'private' not in json.dumps(current, ensure_ascii=False)
    monkeypatch.undo()
    # When the failure itself cannot be written, the bounded retry gives up and the error propagates.
    h.runtime.responses.append(reply(proposals()[0]))
    h.service.retry(state['session_id'], request_id='retry-1', expected_revision=current['revision'], failed_run_id=receipt['run_id'])
    second = h.service.claim_next()
    attempts = []
    monkeypatch.setattr(h.service, '_save_revision', lambda *a, **k: (_ for _ in ()).throw(OSError('disk')))
    monkeypatch.setattr(h.service, '_fail', lambda initial, exc: attempts.append(exc.code) or (_ for _ in ()).throw(OSError('disk')))
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    with pytest.raises(OSError):
        h.service.execute(second['run_id'])
    assert attempts == ['storage_error'] * 3
    monkeypatch.undo()
    # The executor's reconciliation then releases the run and the session.
    assert h.service.recover_interrupted() == [second['run_id']]
    assert h.get(state)['status'] == 'interrupted'
    from domain_runs.build_service import BuildRequestError
    with pytest.raises(BuildRequestError) as caught:
        h.service.retry(state['session_id'], request_id='retry-bad-id', expected_revision=current['revision'],
                        failed_run_id={'run_id': second['run_id']})
    assert caught.value.code == 'invalid_request'


def queued_adaptation(root):
    from tests.robotics_application_integration_support import begin, candidate, confirm, service, submit
    service(root)
    _, _, ref = candidate(root)
    return submit(root, confirm(root, begin(root, ref))), ref


@pytest.mark.parametrize('error,code', [(ValueError('bad source'), 'execution.source_integrity'),
                                       (RuntimeError('private detail'), 'system.internal_error'),
                                       (OSError('disk'), 'system.save_failed')])
def test_adaptation_failure_goes_through_completion_with_a_manifest(tmp_path, monkeypatch, error, code):
    from domain_runs import robotics_application_service as module
    from tests.robotics_application_integration_support import service
    queued, _ = queued_adaptation(tmp_path)
    monkeypatch.setattr(module, 'adapt', lambda **k: (_ for _ in ()).throw(error))
    run = service(tmp_path).execute(queued['run_id'])
    assert run['status'] == 'failed' and run['result']['issues'][0]['code'] == code
    assert 'private' not in json.dumps(run['result'], ensure_ascii=False)
    runs = RunStore(tmp_path)
    manifest = runs.manifest(queued['run_id'])
    assert manifest['status'] == 'failed' and [a['name'] for a in manifest['artifacts']] == ['failure.json']
    verify_storage(tmp_path)
    state = service(tmp_path).get(queued['adaptation_id'])
    assert state['status'] == 'failed' and state['issues'] == run['result']['issues']
    # Executing again is a no-op on the terminal run; resubmitting is allowed.
    assert service(tmp_path).execute(queued['run_id'])['status'] == 'failed'
    monkeypatch.undo()
    again = service(tmp_path).submit(state['adaptation_id'], expected_revision=state['revision'], request_id='resubmit')
    assert service(tmp_path).execute(again['run_id'])['status'] == 'completed'


def test_adaptation_failure_record_retries_transient_storage_and_gives_up_on_a_long_outage(tmp_path, monkeypatch):
    from domain_runs import robotics_application_service as module
    from tests.robotics_application_integration_support import service
    queued, _ = queued_adaptation(tmp_path)
    monkeypatch.setattr(module, 'adapt', lambda **k: (_ for _ in ()).throw(ValueError('bad')))
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    real, calls = RunStore._complete, []

    def flaky(self, conn, run, outcome, artifacts):
        calls.append(run['run_id'])
        if len(calls) < 3:
            raise sqlite3.OperationalError('database is locked')
        return real(self, conn, run, outcome, artifacts)
    monkeypatch.setattr(RunStore, '_complete', flaky)
    assert service(tmp_path).execute(queued['run_id'])['status'] == 'failed' and len(calls) == 3
    monkeypatch.undo()
    state = service(tmp_path).get(queued['adaptation_id'])
    again = service(tmp_path).submit(state['adaptation_id'], expected_revision=state['revision'], request_id='resubmit')
    monkeypatch.setattr(module, 'adapt', lambda **k: (_ for _ in ()).throw(ValueError('bad')))
    monkeypatch.setattr(module.time, 'sleep', lambda seconds: None)
    worker = service(tmp_path)
    worker.claim_next()
    monkeypatch.setattr(RunStore, '_complete', lambda *a, **k: (_ for _ in ()).throw(module.ApplicationError('storage_unavailable', 'x')))
    with pytest.raises(module.ApplicationError):
        worker.execute(again['run_id'])
    monkeypatch.setattr(RunStore, '_complete', lambda *a, **k: (_ for _ in ()).throw(module.ApplicationError('role_conflict', 'x')))
    with pytest.raises(module.ApplicationError) as caught:
        worker.execute(again['run_id'])
    assert caught.value.code == 'role_conflict'
    monkeypatch.undo()
    # One reconciliation transaction releases both the run and its adaptation record.
    assert service(tmp_path).recover_interrupted() == [again['run_id']]
    assert RunStore(tmp_path).get_run(again['run_id'])['status'] == 'interrupted'
    healed = service(tmp_path).get(again['adaptation_id'])
    assert healed['status'] == 'interrupted' and healed['revision'] == again['revision'] + 1
    final = service(tmp_path).submit(healed['adaptation_id'], expected_revision=healed['revision'], request_id='third')
    assert service(tmp_path).execute(final['run_id'])['status'] == 'completed'


def test_adaptation_reconcile_repairs_records_left_queued_by_an_older_crash(tmp_path):
    from tests.robotics_application_integration_support import service
    queued, ref = queued_adaptation(tmp_path)
    runs = RunStore(tmp_path)
    # Legacy shape 1: the run was interrupted but the record was never updated (two transactions).
    runs.abandon(queued['run_id'])
    assert service(tmp_path).recover_interrupted() == []
    state = service(tmp_path).get(queued['adaptation_id'])
    assert state['status'] == 'interrupted'
    # Legacy shape 2: a failure written by a direct UPDATE, without a result or manifest.
    again = service(tmp_path).submit(state['adaptation_id'], expected_revision=state['revision'], request_id='again')
    with sqlite3.connect(tmp_path / 'domain.sqlite3') as conn:
        conn.execute("UPDATE runs SET status='failed' WHERE run_id=?", (again['run_id'],))
    service(tmp_path).recover_interrupted()
    state = service(tmp_path).get(again['adaptation_id'])
    assert state['status'] == 'failed' and state['issues'][0]['code'] == 'execution.source_integrity'
    # Records whose run is still live, already finished, or absent are handled without error.
    third = service(tmp_path).submit(state['adaptation_id'], expected_revision=state['revision'], request_id='third')
    assert service(tmp_path).recover_interrupted() == []
    assert service(tmp_path).get(third['adaptation_id'])['status'] == 'queued'
    rebased = service(tmp_path).execute(third['run_id'])
    assert rebased['status'] == 'completed' and service(tmp_path).recover_interrupted() == []
    # The service also refuses a non-object asset reference instead of failing on its type.
    done = service(tmp_path).get(third['adaptation_id'])
    from domain_runs.robotics_application_service import ApplicationError
    for bad in (['ontology_id', 'version_id'], 7, {'ontology_id': ref['ontology_id'], 'version_id': ['x']}):
        with pytest.raises(ApplicationError) as caught:
            service(tmp_path).rebase(done['adaptation_id'], asset_ref=bad, expected_revision=done['revision'], request_id='bad-ref')
        assert caught.value.code == 'invalid_request'


def wait_for(predicate, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(.02)
    return False


def test_design_executor_survives_recovery_and_step_failures_and_reports_liveness(tmp_path, monkeypatch):
    from domain_runs.design_executor import DesignExecutor
    h = design_harness(tmp_path / 'store')
    executor = DesignExecutor(h.root)
    assert executor.alive is False
    executor.ensure()  # never started: nothing to restart
    assert executor.thread is None
    failures, steps = [], []
    real_recover = executor.recover

    def flaky_recover():
        failures.append('recover')
        if len(failures) == 1:
            raise sqlite3.OperationalError('database is locked')
        return real_recover()

    def flaky_step():
        steps.append(1)
        if len(steps) == 2:
            raise RuntimeError('unexpected')
        return False
    monkeypatch.setattr(executor, 'recover', flaky_recover)
    monkeypatch.setattr(executor, '_step', flaky_step)
    executor.start()
    try:
        # Recovery failed once, was retried, and reconciliation ran again after the failing step.
        assert wait_for(lambda: len(failures) >= 3 and len(steps) >= 4)
        assert executor.alive
    finally:
        executor.stop()
    assert executor.alive is False
    executor.ensure()  # stopped on purpose: must not come back
    assert executor.alive is False
    # A thread that died without being asked to stop is restarted on demand.
    crashed = DesignExecutor(h.root)
    monkeypatch.setattr(crashed, 'serve', lambda: None)
    crashed.start()
    crashed.thread.join(timeout=5)
    assert crashed.alive is False
    monkeypatch.undo()
    crashed.ensure()
    try:
        assert crashed.alive
    finally:
        crashed.stop()


def test_design_executor_waits_for_ownership_and_runs_queued_work(tmp_path):
    from domain_runs.design_executor import DesignExecutor
    from tests.robotics_design_support import proposals, reply
    h = design_harness(tmp_path / 'store')
    h.runtime.responses.append(reply(proposals()[0]))
    state = h.submit(description='整理技能及调用参数')
    executor = DesignExecutor(h.root)
    executor.service = h.service
    held = os.open(h.root / '.design-executor.lock', os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    executor.start()
    try:
        time.sleep(.3)
        assert executor.alive and h.get(state)['status'] == 'queued'  # another host owns execution
        os.close(held)
        assert wait_for(lambda: h.get(state)['status'] == 'awaiting_confirmation', 30)
    finally:
        executor.stop()


def test_build_executor_survives_startup_and_claim_failures(tmp_path, monkeypatch):
    from domain_runs.executor import BuildExecutor
    root = tmp_path / 'store'
    executor = BuildExecutor(root, poll_interval=.02)
    assert executor.alive is False
    executor.ensure()
    assert executor._thread is None
    calls = {'recover': 0, 'claim': 0, 'interrupt': []}
    real_recover, real_claim = executor.runs.recover_interrupted, executor.runs.claim_build

    def recover(**kwargs):
        calls['recover'] += 1
        if calls['recover'] == 1:
            raise sqlite3.OperationalError('database is locked')
        return real_recover(**kwargs)

    def claim():
        calls['claim'] += 1
        if calls['claim'] == 1:
            return {'run_id': 'run_lost'}
        return real_claim()

    def interrupt(run_id):
        calls['interrupt'].append(run_id)
        if len(calls['interrupt']) == 1:
            raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(executor.runs, 'recover_interrupted', recover)
    monkeypatch.setattr(executor.runs, 'claim_build', claim)
    monkeypatch.setattr(executor.runs, 'interrupt_build', interrupt)
    monkeypatch.setattr(executor, '_compute', lambda run_id: (_ for _ in ()).throw(RuntimeError('unexpected')))
    executor.start()
    try:
        # Startup recovery failed once and was retried; the failed run was closed on a later round
        # even though the first attempt to close it failed as well.
        assert wait_for(lambda: executor.is_owner and calls['claim'] >= 3 and len(calls['interrupt']) >= 2)
        assert executor.alive and calls['interrupt'][:2] == ['run_lost', 'run_lost'] and calls['recover'] >= 3
    finally:
        executor.stop()
    assert executor.alive is False and not executor.is_owner
    # A thread that exited on its own is restarted by ensure(); a stopped one is not.
    monkeypatch.setattr(executor, '_serve', lambda: None)
    executor.start()
    executor._thread.join(timeout=5)
    assert executor.alive is False
    monkeypatch.undo()
    executor.ensure()
    try:
        assert wait_for(lambda: executor.is_owner)
    finally:
        executor.stop()


def test_build_executor_gives_up_closing_a_run_that_keeps_failing_and_claims_new_work(tmp_path, monkeypatch):
    from domain_runs.executor import BuildExecutor
    executor = BuildExecutor(tmp_path / 'store', poll_interval=.01)
    claims, closes = [], []

    def claim():
        claims.append(1)
        return {'run_id': 'run_gone'} if len(claims) == 1 else None

    def interrupt(run_id):
        closes.append(run_id)
        raise KeyError(run_id)              # 运行记录已不存在,收尾永远失败
    monkeypatch.setattr(executor.runs, 'claim_build', claim)
    monkeypatch.setattr(executor.runs, 'interrupt_build', interrupt)
    monkeypatch.setattr(executor, '_compute', lambda run_id: (_ for _ in ()).throw(RuntimeError('unexpected')))
    monkeypatch.setattr(executor._stop, 'wait', lambda timeout=None: time.sleep(.01) or executor._stop.is_set())
    executor.start()
    try:
        # 收尾失败有限次后放弃,继续领取新任务
        assert wait_for(lambda: len(claims) >= 3)
        assert 2 <= len(closes) <= 6
    finally:
        executor.stop()


def test_build_executor_closes_a_pending_run_when_asked_to_stop(tmp_path, monkeypatch):
    from domain_runs.executor import BuildExecutor
    executor = BuildExecutor(tmp_path / 'store', poll_interval=.02)
    closed = []
    monkeypatch.setattr(executor.runs, 'claim_build', lambda: {'run_id': 'run_pending'})

    def compute(run_id):
        executor._stop.set()
        raise RuntimeError('unexpected while stopping')
    monkeypatch.setattr(executor, '_compute', compute)
    monkeypatch.setattr(executor.runs, 'interrupt_build', closed.append)
    executor.start()
    executor._thread.join(timeout=5)
    assert closed == ['run_pending'] and not executor.is_owner
    # A failure while opening the lock file is retried instead of ending the thread.
    blocked = BuildExecutor(tmp_path / 'store', poll_interval=.02)
    from domain_runs import executor as module
    real, attempts = module.confine, []

    def confine(root, name):
        attempts.append(name)
        if len(attempts) == 1:
            raise OSError('transient')
        return real(root, name)
    monkeypatch.setattr(module, 'confine', confine)
    blocked.start()
    try:
        assert wait_for(lambda: blocked.is_owner) and len(attempts) >= 2
    finally:
        blocked.stop()


def test_runtime_reports_and_restarts_a_dead_executor(tmp_path):
    import bp_robotics
    runtime = bp_robotics.Runtime(tmp_path / 'assets', True, {'pending': 4, 'file_bytes': 1024, 'timeout_seconds': 30},
                                  start_executor=False)
    assert runtime.executor_issue() is None  # background execution not hosted here: not a failure

    class Dead:
        alive = False
        ensured = 0

        def ensure(self):
            self.ensured += 1

        def stop(self):
            pass
    runtime.executor, runtime.design_executor = Dead(), Dead()
    assert runtime.executor_issue()['code'] == 'executor_unavailable'
    runtime.writer()
    assert runtime.executor.ensured == 1 and runtime.design_executor.ensured == 1
    runtime.executor.alive = runtime.design_executor.alive = True
    assert runtime.executor_issue() is None
    runtime.close()


def test_the_history_list_shows_an_orphaned_session_the_same_way_as_its_detail(tmp_path):
    from domain_runs.robotics_task_history import TaskHistory
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)
    record = force_running(tmp_path, session)
    listed = [item['status'] for item in TaskHistory(tmp_path).list()['items'] if item['session_id'] == session['session_id']]
    assert listed == [tasks.get(session['session_id'])['status']] == ['error']
    assert stored(tmp_path, session) == record                 # 列表同样只读


def test_cleanup_before_a_delete_leaves_a_session_that_is_still_being_processed(tmp_path):
    tasks, version, _ = ready(tmp_path)
    session = start(tasks, version)
    # 处理已超过租约时长,但处理线程仍持有锁:删除前的对账不能把它标成中断
    force_running(tmp_path, session, since='2000-01-01T00:00:00+00:00')
    holder = []
    tasks._hold(session['session_id'], holder)
    try:
        assert tasks.recover_interrupted() == []
        assert stored(tmp_path, session)['status'] == 'running'
    finally:
        tasks._release(holder)
    assert tasks.recover_interrupted() == [session['session_id']]  # 锁释放后照常修复


def test_a_design_executor_whose_recovery_keeps_failing_is_reported_as_stalled(tmp_path, monkeypatch):
    from domain_runs.design_executor import DesignExecutor
    h = design_harness(tmp_path / 'store')
    executor = DesignExecutor(h.root)
    executor.retry_seconds = .01
    attempts = []

    def broken():
        attempts.append(1)
        raise sqlite3.OperationalError('guard keeps failing')
    monkeypatch.setattr(executor, 'recover', broken)
    executor.start()
    try:
        assert wait_for(lambda: executor.stalled)
        assert executor.alive and len(attempts) >= 5
        monkeypatch.setattr(executor, 'recover', lambda: None)    # 恢复正常后停滞标记随之清除
        monkeypatch.setattr(executor, '_step', lambda: False)
        assert wait_for(lambda: not executor.stalled)
    finally:
        executor.stop()
