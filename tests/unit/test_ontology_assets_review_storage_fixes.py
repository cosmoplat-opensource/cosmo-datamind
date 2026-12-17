"""Review rules that could be bypassed, SQLite locking behaviour and lifecycle storage self-healing."""
import json
import sqlite3
import threading
import time

import pytest

from ontology_assets import AssetStore
from ontology_assets.governance import GovernanceError, GovernanceService
from ontology_assets.lifecycle import LifecycleError, LifecycleService, base_path
from ontology_assets.storage import NotFound, SCHEMA_VERSION, Storage
from tests.robotics_governance_support import field, publish_args, save_args, setup


def review(service, oid, version, actor, *, decision='accepted', request_id):
    return service.review(oid, version['version_id'], payload_sha256=version['payload_sha256'], decision=decision,
                          actor=actor, reason='结构评审；任务证据仍缺失', request_id=request_id)


def save(service, oid, base, head, actor, *, revision, request_id, value):
    args = save_args(base, request_id=request_id, revision=revision, head=head['version_id'],
                     operations=[field(value=value)])
    return service.save(oid, **{**args, 'actor': actor})


def test_author_cannot_review_or_publish_own_work_behind_another_editors_trivial_edit(tmp_path):
    root, _, oid, base = setup(tmp_path)
    service = GovernanceService(root)
    v2 = save(service, oid, base, base, 'alice', revision=0, request_id='alice-save', value='甲的修改')
    v3 = save(service, oid, v2, v2, 'bob', revision=1, request_id='bob-save', value='乙的小修改')
    for actor in ('alice', ' Alice ', 'bob'):
        with pytest.raises(GovernanceError) as caught:
            review(service, oid, v3, actor, request_id='self-' + actor.strip())
        assert caught.value.code == 'self_review'
    accepted = review(service, oid, v3, 'carol', request_id='carol-review')
    published = service.publish(oid, **{**publish_args(v3, accepted, revision=2), 'actor': 'carol'})
    assert published['publication_state'] == 'published'
    # After a publication the chain starts again: alice may review bob's later, separate change.
    v4 = save(service, oid, v3, v3, 'bob', revision=2, request_id='bob-next', value='乙的下一次修改')
    assert review(service, oid, v4, 'alice', request_id='alice-reviews-bob')['decision'] == 'accepted'
    with pytest.raises(GovernanceError) as caught:
        review(service, oid, v4, 'bob', request_id='bob-self')
    assert caught.value.code == 'self_review'


def test_a_review_made_by_an_earlier_author_cannot_be_used_to_publish(tmp_path):
    root, _, oid, base = setup(tmp_path)
    service = GovernanceService(root)
    v2 = save(service, oid, base, base, 'alice', revision=0, request_id='alice-save', value='甲的修改')
    v3 = save(service, oid, v2, v2, 'bob', revision=1, request_id='bob-save', value='乙的小修改')
    # A review record written before the rule existed (or forged in storage) names an upstream author.
    genuine = review(service, oid, v3, 'carol', request_id='carol-review')
    forged = {**genuine, 'review_id': 'review_forged', 'actor': 'alice', 'reviewer': 'alice'}
    with sqlite3.connect(root / 'domain.sqlite3') as conn:
        conn.execute('INSERT INTO governance_reviews VALUES (?,?,?,?)',
                     ('review_forged', oid, v3['version_id'], json.dumps(forged, ensure_ascii=False)))
        conn.execute('DELETE FROM governance_reviews WHERE review_id=?', (genuine['review_id'],))
    with pytest.raises(GovernanceError) as caught:
        service.publish(oid, **publish_args(v3, forged, revision=2))
    assert caught.value.code == 'self_review'


def test_the_most_recent_review_decision_wins(tmp_path):
    root, assets, oid, base = setup(tmp_path)
    service = GovernanceService(root)
    version = save(service, oid, base, base, 'alice', revision=0, request_id='alice-save', value='甲的修改')
    accepted = review(service, oid, version, 'carol', request_id='carol-accepts')
    review(service, oid, version, 'dave', decision='rejected', request_id='dave-rejects')
    with pytest.raises(GovernanceError) as caught:
        service.publish(oid, **publish_args(version, accepted))
    assert caught.value.code == 'review_conflict'
    assert assets.get_version(oid, version['version_id'])['publication_state'] == 'candidate'
    # A fresh acceptance after the rejection allows publication again, with either accepted review.
    renewed = review(service, oid, version, 'erin', request_id='erin-accepts')
    published = service.publish(oid, **publish_args(version, renewed, request_id='publish-after-renewal'))
    assert published['publication_state'] == 'published'
    # A later rejection does not unpublish; repeating the publish stays idempotent.
    review(service, oid, version, 'frank', decision='rejected', request_id='frank-rejects')
    assert service.publish(oid, **publish_args(version, renewed, request_id='publish-again')) == published


def test_missing_records_are_not_found_but_programming_errors_are_not_hidden(tmp_path, monkeypatch):
    root, assets, oid, base = setup(tmp_path)
    service = GovernanceService(root)
    assert issubclass(NotFound, KeyError)
    with pytest.raises(NotFound):
        assets.get_version(oid, 'ver_missing')
    with pytest.raises(GovernanceError) as caught:
        service.inspect(oid, 'ver_missing')
    assert caught.value.code == 'not_found'
    from domain_runs import RunStore
    with pytest.raises(NotFound):
        RunStore(root).get_run('run_missing')
    monkeypatch.setattr(service, '_graph', lambda conn, record: {}['internal-bug'])
    with pytest.raises(KeyError) as bug:
        service.inspect(oid, base['version_id'])
    assert not isinstance(bug.value, (NotFound, GovernanceError))


# ---- SQLite: construction without the write lock ----

def test_constructing_storage_does_not_wait_for_another_writer(tmp_path):
    root = tmp_path / 'store'
    storage = Storage(root)
    entered, release = threading.Event(), threading.Event()

    def hold():
        with storage.transaction(write=True) as conn:
            conn.execute("INSERT INTO assets VALUES ('ont_held','占位','robotics','2030-01-01T00:00:00+00:00')")
            entered.set()
            release.wait(timeout=20)
    writer = threading.Thread(target=hold)
    writer.start()
    try:
        assert entered.wait(timeout=10)
        started = time.monotonic()
        Storage(root); AssetStore(root); Storage(root, read_only=True)
        # A reader sees the last committed state while the writer is still open.
        with storage.transaction() as conn:
            assert conn.execute('SELECT COUNT(*) FROM assets').fetchone()[0] == 0
        assert time.monotonic() - started < 1.0, 'construction and reads must not queue behind the write lock'
    finally:
        release.set(); writer.join()
    with storage.transaction() as conn:
        assert conn.execute('SELECT COUNT(*) FROM assets').fetchone()[0] == 1


def test_current_schema_is_opened_without_a_migration_transaction_and_journal_mode_is_unchanged(tmp_path, monkeypatch):
    root = tmp_path / 'store'
    Storage(root)
    asset = AssetStore(root).create_asset(name='已有资产', domain='robotics')
    monkeypatch.setattr(Storage, '_migrate', lambda self: pytest.fail('a current schema must not take the write lock'))
    assert AssetStore(root).get_asset(asset['ontology_id'])['name'] == '已有资产'
    monkeypatch.undo()
    with sqlite3.connect(root / 'domain.sqlite3') as conn:
        # WAL is deliberately not enabled (see Storage._schema_version); nothing may switch it implicitly.
        assert conn.execute('PRAGMA journal_mode').fetchone()[0] == 'delete'
        assert conn.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        conn.execute('PRAGMA user_version=999')
    # Unknown schema versions are still refused, in both modes.
    for read_only in (False, True):
        with pytest.raises(ValueError):
            Storage(root, read_only=read_only)
    # A file that is not a database is reported as a database error, as before.
    (root / 'domain.sqlite3').write_bytes(b'not a database, just some bytes long enough to fail the header check')
    with pytest.raises(sqlite3.DatabaseError):
        Storage(root)


# ---- lifecycle ----

DATA = b'{"objects":[{"id":"part","table":"parts"}],"links":[]}'


def deleted_asset(root):
    assets = AssetStore(root)
    asset = assets.create_asset(name='待恢复', domain='data')
    version = assets.add_version(asset['ontology_id'], DATA, payload_kind='datamind_ir')
    service = LifecycleService(root)
    oid = asset['ontology_id']
    preview = service.preview(oid, 'delete')
    service.delete(oid, expected_revision=preview['revision'], impact_sha256=preview['impact_sha256'],
                   request_id='delete-1', confirmed=True)
    return service, oid, version


def restore_args(service, oid, request_id='restore-1'):
    preview = service.preview(oid, 'restore')
    return {'expected_revision': preview['revision'], 'impact_sha256': preview['impact_sha256'],
            'request_id': request_id, 'confirmed': True}


def test_restore_verifies_payloads_without_holding_the_write_lock(tmp_path, monkeypatch):
    root = tmp_path / 'assets'
    service, oid, version = deleted_asset(root)
    args = restore_args(service, oid)
    real, observed = service.storage.read_bytes, []

    def checking(relative, expected):
        # While payloads are being read another writer must be able to commit.
        with sqlite3.connect(root / 'domain.sqlite3', timeout=.2, isolation_level=None) as conn:
            conn.execute('BEGIN IMMEDIATE'); conn.execute('ROLLBACK')
        observed.append(relative)
        return real(relative, expected)
    monkeypatch.setattr(service.storage, 'read_bytes', checking)
    restored = service.restore(oid, **args)
    assert observed == [version['path']] and restored['lifecycle']['state'] == 'active' and not restored['replayed']
    # A replay neither re-reads the files nor changes anything.
    del observed[:]
    assert service.restore(oid, **args)['replayed'] is True and observed == []


def test_restore_reports_damage_and_rechecks_state_inside_the_transaction(tmp_path, monkeypatch):
    root = tmp_path / 'assets'
    service, oid, version = deleted_asset(root)
    args = restore_args(service, oid)
    path = root / version['path']
    original = path.read_bytes()
    path.chmod(0o644); path.write_bytes(b'damaged')
    with pytest.raises(LifecycleError) as caught:
        service.restore(oid, **args)
    assert caught.value.code == 'legacy_snapshot_unavailable' and service.get(oid)['state'] == 'deleted'
    path.write_bytes(original)
    # Stale revision is still reported before any file is read.
    with pytest.raises(LifecycleError) as caught:
        service.restore(oid, **{**args, 'expected_revision': args['expected_revision'] + 5, 'request_id': 'stale'})
    assert caught.value.code == 'revision_conflict'
    # The set of versions changing between verification and commit asks for a fresh preview.
    real = service.storage.read_bytes

    def racing(relative, expected):
        content = real(relative, expected)
        with sqlite3.connect(root / 'domain.sqlite3') as conn:
            conn.execute('UPDATE versions SET payload_sha256=? WHERE ontology_id=?', ('0' * 64, oid))
        return content
    monkeypatch.setattr(service.storage, 'read_bytes', racing)
    with pytest.raises(LifecycleError) as caught:
        service.restore(oid, **{**args, 'request_id': 'raced'})
    assert caught.value.code == 'impact_changed' and service.get(oid)['state'] == 'deleted'


def test_corrupt_content_addressed_base_is_quarantined_and_rewritten(tmp_path, monkeypatch):
    root = tmp_path / 'assets'
    AssetStore(root)
    service = LifecycleService(root)
    value = json.loads(DATA)
    sha = service._put_base(value)
    path = root / base_path(sha)
    assert service._put_base(value) == sha  # already present and intact: untouched
    path.chmod(0o644); path.write_bytes(b'{"corrupt":')
    assert service._put_base(value) == sha
    assert service.load_base(sha) == value
    quarantined = [p for p in path.parent.iterdir() if '.corrupt-' in p.name]
    assert len(quarantined) == 1 and quarantined[0].read_bytes() == b'{"corrupt":'
    # A store that can neither read nor rewrite the file reports the storage error type, not a bare ValueError.
    path.write_bytes(b'again corrupt')
    monkeypatch.setattr(service.storage, 'write_bytes', lambda relative, raw: (_ for _ in ()).throw(OSError('read-only disk')))
    with pytest.raises(LifecycleError) as caught:
        service._put_base(value)
    assert caught.value.code == 'storage_unavailable'
    monkeypatch.setattr(service.storage, 'read_bytes', lambda relative, expected: (_ for _ in ()).throw(PermissionError('denied')))
    with pytest.raises(LifecycleError) as caught:
        service._put_base(value)
    assert caught.value.code == 'storage_unavailable'
