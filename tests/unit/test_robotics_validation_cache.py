"""Content-addressed caching of application bundle and ontology validation results."""
import json
import threading

import pytest
from rdflib import Graph, Literal

from domains.robotics import _application_bundle, artifact_contract, consumer
from domains.robotics._validation_cache import ContentCache
from domains.robotics.graph import S
from tests.robotics_governance_support import TASK
from tests.storage_pipeline_support import fresh_payload


@pytest.fixture
def shacl_calls(monkeypatch):
    calls, real = [], artifact_contract.validate

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)
    monkeypatch.setattr(artifact_contract, 'validate', counted)
    return calls


def test_content_cache_is_bounded_by_entries_and_bytes_and_evicts_least_recently_used():
    cache = ContentCache(max_entries=2, max_bytes=10)
    assert cache.get('a') is None and cache.misses == 1
    cache.put('a', 'A', 4); cache.put('b', 'B', 4)
    assert cache.get('a') == 'A' and cache.hits == 1
    cache.put('c', 'C', 4)  # over the byte bound: the least recently used entry (b) goes
    assert cache.get('b') is None and cache.get('a') == 'A' and cache.get('c') == 'C' and len(cache) == 2
    cache.put('d', 'D', 1)  # over the entry bound
    assert cache.get('a') is None and len(cache) == 2
    cache.put('c', 'C2', 2)  # replacing an entry accounts its size once
    assert cache.get('c') == 'C2' and cache._bytes == 3
    cache.put('huge', 'H', 11)  # larger than the whole budget: not cached, nothing evicted
    assert cache.get('huge') is None and len(cache) == 2
    cache.clear()
    assert len(cache) == 0 and cache._bytes == 0


def test_content_cache_is_safe_under_concurrent_use():
    cache = ContentCache(max_entries=8, max_bytes=1 << 20)

    def work(seed):
        for index in range(500):
            cache.put((seed, index % 16), index, 8)
            cache.get((seed, (index + 1) % 16))
    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for thread in threads: thread.start()
    for thread in threads: thread.join()
    assert len(cache) <= 8 and cache._bytes == 8 * len(cache)


def test_ontology_validation_runs_once_per_content_mode_and_task(shacl_calls):
    content = fresh_payload('real')
    consumer._VALIDATED.clear(); del shacl_calls[:]
    first = consumer.load_ontology_bytes(content, mode='real')
    second = consumer.load_ontology_bytes(content, mode='real')
    assert len(shacl_calls) == 1
    assert first['validation'] == second['validation'] and first['graph_digest'] == second['graph_digest']
    assert first['shacl_report'] == second['shacl_report']
    # Callers get private copies: mutating one result cannot leak into the next.
    first['validation']['shacl_conforms'] = 'tampered'
    first['graph'].add((S.Tampered, S.rawValue, Literal('x')))
    third = consumer.load_ontology_bytes(content, mode='real')
    assert third['validation']['shacl_conforms'] is True and (S.Tampered, S.rawValue, Literal('x')) not in third['graph']
    assert first['graph'] is not third['graph'] and len(shacl_calls) == 1
    # A different task scope is a different question; different bytes are a different answer.
    scoped = consumer.load_ontology_bytes(content, mode='real', task=dict(TASK))
    again = consumer.load_ontology_bytes(content, mode='real', task=dict(TASK))
    assert len(shacl_calls) == 2 and again['validation'] == scoped['validation']
    assert again.get('task_scope') == scoped.get('task_scope')
    graph = Graph().parse(data=content, format='xml')
    graph.add((S.Extra, S.alias, Literal('别名')))
    consumer.load_ontology_bytes(graph.serialize(format='xml', encoding='utf-8'), mode='real')
    assert len(shacl_calls) == 3


def test_failures_are_never_cached_and_invalid_arguments_keep_their_errors(shacl_calls):
    content = fresh_payload('real')
    consumer._VALIDATED.clear(); del shacl_calls[:]
    with pytest.raises(ValueError):
        consumer.load_ontology_bytes(content, mode='demo')  # a real graph is not a demo graph
    with pytest.raises(ValueError):
        consumer.load_ontology_bytes(content, mode='demo')
    with pytest.raises(ValueError) as caught:
        consumer.load_ontology_bytes(content, mode=['real'])  # unhashable: validated as before
    assert 'mode' in str(caught.value) and len(consumer._VALIDATED) == 0
    graph = Graph().parse(data=content, format='xml')
    graph.remove((None, S.confirmationStatus, None))
    broken = graph.serialize(format='xml', encoding='utf-8')
    for _ in range(2):
        with pytest.raises(consumer.GraphValidationError):
            consumer.load_ontology_bytes(broken, mode='real')
    assert len(shacl_calls) == 2 and len(consumer._VALIDATED) == 0


def test_replaced_validation_logic_does_not_reuse_an_older_verdict(monkeypatch, shacl_calls):
    content = fresh_payload('real')
    consumer._VALIDATED.clear()
    consumer.load_ontology_bytes(content, mode='real')

    def strict(graph, **kwargs):
        raise ValueError('stricter rules')
    monkeypatch.setattr(consumer, 'validate_graph', strict)
    with pytest.raises(ValueError):
        consumer.load_ontology_bytes(content, mode='real')


def test_shape_graph_is_parsed_once_and_each_validation_gets_a_private_copy(monkeypatch):
    graph = Graph().parse(data=fresh_payload('real'), format='xml')
    artifact_contract._SHAPE_TRIPLES.clear()
    parsed, real = [], artifact_contract._build_shapes

    def counted(snapshot):
        parsed.append(1)
        return real(snapshot)
    monkeypatch.setattr(artifact_contract, '_build_shapes', counted)
    snapshot = str(graph.value(artifact_contract.ONTOLOGY, S.validationShapes))
    first, second = artifact_contract._shapes(snapshot), artifact_contract._shapes(snapshot)
    assert parsed == [1] and first is not second and set(first) == set(second) and len(first) > 0
    first.remove((None, None, None))
    assert len(artifact_contract._shapes(snapshot)) == len(second)
    # Task-scoped and whole-graph validation agree with a fresh parse of the same rules.
    assert artifact_contract.graph_validation(graph)[0] is True
    assert artifact_contract.graph_validation(graph, configuration_focus={})[0] is True
    assert parsed == [1]


def application_bundle(tmp_path):
    from tests.robotics_application_integration_support import adapted, reader_api, service
    service(tmp_path)
    _, _, completed = adapted(tmp_path)
    ref = completed['output_asset_ref']
    return reader_api().ApplicationAssets(tmp_path, read_only=True), ref


def test_application_version_reads_validate_once_and_tampering_is_still_detected(tmp_path, shacl_calls):
    reader, ref = application_bundle(tmp_path)
    _application_bundle._RESTORED.clear()
    del shacl_calls[:]
    raw = reader.payload(**ref)
    encoded = reader.export_json(**ref)
    detail = reader.detail(**ref)
    assert len(shacl_calls) == 1, 'three reads of one fixed version share one validation'
    assert _application_bundle.restore_bundle(encoded) == raw and len(shacl_calls) == 1
    # The decoded document is rebuilt for every caller; mutating it cannot poison later reads.
    detail['current']['abox'].clear(); detail['payload_sha256'] = 'tampered'
    assert reader.detail(**ref)['payload_sha256'] != 'tampered' and reader.detail(**ref)['current']['abox']
    # Any changed byte is a different key and is validated (and rejected) on its own.
    document = json.loads(encoded)
    document['validation']['mode'] = 'demo'
    with pytest.raises(_application_bundle.AdaptationError):
        _application_bundle.restore_bundle(json.dumps(document).encode())
    with pytest.raises(_application_bundle.AdaptationError):
        _application_bundle.restore_bundle(encoded[:-2])
    with pytest.raises(_application_bundle.AdaptationError):
        _application_bundle.restore_bundle('not bytes')
    # Stored bytes are still compared on every read: damage on disk is reported despite the cache.
    from ontology_assets import AssetStore
    version = AssetStore(tmp_path, read_only=True).get_version(**ref)
    path = tmp_path / version['path']
    original = path.read_bytes()
    path.chmod(0o644); path.write_bytes(original + b' ')
    with pytest.raises(ValueError):
        reader.payload(**ref)
    path.write_bytes(original)
    assert reader.payload(**ref) == raw


def test_replaced_bundle_validation_does_not_reuse_an_older_verdict(tmp_path, monkeypatch):
    reader, ref = application_bundle(tmp_path)
    encoded = reader.export_json(**ref)
    assert _application_bundle.restore_bundle(encoded)

    def strict(graph, mode):
        raise ValueError('stricter structure rules')
    monkeypatch.setattr(_application_bundle, 'inspect_structure', strict)
    with pytest.raises(_application_bundle.AdaptationError):
        _application_bundle.restore_bundle(encoded)
