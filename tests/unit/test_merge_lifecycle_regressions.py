"""DR-158: lifecycle snapshots coexist with master editing and replay semantics."""
import pytest
import server
import srv_graph_edits
import srv_graph_store
from tests.unit.test_deepqa_application_http import qa_http
from tests.unit.test_asset_lifecycle_http import activate

__all__ = ['qa_http']


def alias(client, value='客户别称'):
    response = client.post('/api/ont/apply', json={'graph':'built_scope',
        'op':{'op':'set_alias','target':'obj:customer','params':{'aliases':value}}})
    assert response.status_code == 200, response.json


def test_undo_keeps_later_base_maturity(qa_http):
    activate(qa_http); client = qa_http[0]
    alias(client)
    response = client.post('/api/ont/maturity',json={'graph':'built_scope','object':'customer','maturity':'Released'})
    assert response.status_code == 200, response.json
    response = client.post('/api/ont/undo',json={'graph':'built_scope'})
    assert response.status_code == 200, response.json
    obj = srv_graph_edits.load_ir_edited('built_scope')['objects'][0]
    assert obj['maturity'] == 'Released'
    assert not obj.get('aliases')


def test_rebuild_reverts_edits_and_next_edit_is_not_lost(qa_http):
    activate(qa_http); client = qa_http[0]
    alias(client)
    response = client.post('/api/ont/rebuild',json={'graph':'built_scope','confirm':True})
    assert response.status_code == 200, response.json
    assert not srv_graph_edits.load_ir_edited('built_scope')['objects'][0].get('aliases')
    alias(client,'新别称')
    assert srv_graph_edits.load_ir_edited('built_scope')['objects'][0]['aliases'] == ['新别称']


@pytest.mark.parametrize('count,expected',[(0,[]),(1,['第一版']),(2,['第二版'])])
def test_paired_feedback_replay_uses_requested_edit_prefix(qa_http,count,expected):
    activate(qa_http); client = qa_http[0]
    alias(client,'第一版'); alias(client,'第二版')
    token = srv_graph_store._IR_PIN.set({'built_scope':count})
    try:
        assert srv_graph_edits.load_ir_edited('built_scope')['objects'][0].get('aliases',[]) == expected
    finally:
        srv_graph_store._IR_PIN.reset(token)
    assert srv_graph_edits.load_ir_edited('built_scope')['objects'][0]['aliases'] == ['第二版']


def test_deleted_legacy_asset_is_removed_from_source_defaults(qa_http):
    from tests.unit.test_asset_lifecycle_http import request
    service, oid = activate(qa_http)
    assert 'built_scope' in server._source_graph_keys(str(qa_http[2]))
    assert request(qa_http[0], oid).status_code == 200
    assert 'built_scope' not in server._source_graph_keys(str(qa_http[2]))
    assert service.get(oid)['state'] == 'deleted'


def test_edit_after_restore_keeps_frozen_baseline_for_later_undo(qa_http):
    import json
    from tests.unit.test_asset_lifecycle_http import request
    _,oid=activate(qa_http);client,work,*_=qa_http
    alias(client,'原别称')
    assert request(client,oid).status_code==200
    (work/'built_scope.json').write_text(json.dumps({'objects':[{'id':'changed','table':'outsiders'}]}))
    assert request(client,oid,'restore').status_code==200
    alias(client,'新别称')
    assert client.post('/api/ont/undo',json={'graph':'built_scope'}).status_code==200
    obj=srv_graph_edits.load_ir_edited('built_scope')['objects'][0]
    assert obj['id']=='customer' and obj['aliases']==['原别称']


def test_master_decision_write_updates_lifecycle_snapshot(qa_http):
    activate(qa_http);client=qa_http[0]
    result=client.post('/api/ont/constraints/built_scope',json={'constraint':{
        'id':'limit_amount','on':'customer','cn':'金额上限','kind':'capacity','rule':'金额不超过100'}})
    assert result.status_code==200,result.json
    saved=client.get('/api/ont/constraints/built_scope').json
    assert [row['id'] for row in saved['constraints']]==['limit_amount']
    assert client.post('/api/ont/constraints/built_scope/delete',json={'id':'limit_amount'}).status_code==200
    assert client.get('/api/ont/constraints/built_scope').json['constraints']==[]


def test_unreadable_legacy_files_never_replace_bound_snapshot(qa_http, monkeypatch):
    import asset_lifecycle as legacy

    service, oid = activate(qa_http)
    host = server._QA_HOST
    found = service.resolve_legacy("built_scope")

    def unavailable(*args):
        raise OSError("unavailable")

    monkeypatch.setattr(legacy, "_hashes", unavailable)
    assert not legacy._drifted(host, "built_scope", found)
    legacy._accept(host, oid)
    assert service.resolve_legacy("built_scope") == found
    assert not legacy._drifted(host, "built_scope", {**found, "version_id": None})
    legacy.invalidate(object())


def test_unreadable_registry_is_distinct_from_missing_binding(qa_http, monkeypatch):
    import asset_lifecycle as legacy
    from ontology_assets.lifecycle import LifecycleError, LifecycleService

    activate(qa_http)
    host = server._QA_HOST

    def unavailable(*args):
        raise LifecycleError("storage_unavailable")

    monkeypatch.setattr(LifecycleService, "resolve_legacy", unavailable)
    for lookup in (lambda: legacy.binding(host, "built_scope"), lambda: legacy.initialize(host)):
        with pytest.raises(LifecycleError) as caught:
            lookup()
        assert caught.value.code == "storage_unavailable"


def test_snapshot_corruption_blocks_restore(qa_http):
    from tests.unit.test_asset_lifecycle import apply
    from ontology_assets.lifecycle import LifecycleError
    from ontology_assets import AssetStore

    service, oid = activate(qa_http)
    assets = AssetStore(qa_http[1] / "domain_assets")
    apply(service, oid)
    version = assets.list_versions(oid)[0]
    (assets.storage.root / version["path"]).write_bytes(b"damaged")
    with pytest.raises(LifecycleError) as caught:
        apply(service, oid, "restore", "restore-1")
    assert caught.value.code == "legacy_snapshot_unavailable"
    assert service.resolve_legacy("built_scope")["lifecycle"]["state"] == "deleted"


def test_concurrent_tombstone_survives_legacy_registration(tmp_path):
    from ontology_assets.lifecycle import LifecycleError, LifecycleService
    from tests.asset_support import data_bytes
    import json

    service = LifecycleService(tmp_path)

    def unavailable(key):
        raise FileNotFoundError(key)

    def read(key):
        service.bind_legacy(key, name="deleted", load_effective=unavailable, provenance=lambda k: {}, deleted=True)
        return json.loads(data_bytes())

    result = service.bind_legacy("built_old", name="old", load_effective=read, provenance=lambda k: {})
    assert result["lifecycle"]["state"] == "deleted" and not result["restore_available"]
    with pytest.raises(LifecycleError):
        service.bind_legacy("built_other", name="old", load_effective=unavailable, provenance=lambda k: {})
