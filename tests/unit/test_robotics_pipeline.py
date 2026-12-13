"""T08 RED: fresh source through explicit demo supplementation to candidate — DR-142 / DR-147."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest
from rdflib import RDF
from rdflib.compare import isomorphic

from tests.robotics_support import FIXTURES, SOURCE, MODELS, S, api, trees

SUPPLEMENT = FIXTURES / "demo_supplement.json"


def test_fresh_build_with_explicit_demo_supplement_generates_candidate(tmp_path, monkeypatch):
    demo = api("demo")
    source, models = tmp_path / "source.xml", tmp_path / "models.xml"
    source.write_bytes(SOURCE.read_bytes())
    models.write_bytes(MODELS.read_bytes())
    original_open = Path.open

    def forbid_legacy_owl(path, *args, **kwargs):
        assert not path.is_relative_to(FIXTURES / "owl"), "Fresh pipeline read a prebuilt OWL"
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", forbid_legacy_owl)
    graph = api("importer").build_graph(source, models)
    before = deepcopy(graph)
    augmented = demo.apply_demo_supplement(graph, SUPPLEMENT)
    assert isomorphic(graph, before), "Demo supplement mutated the real input graph"
    assert augmented["changes"]
    assert augmented["supplement_sha256"] == hashlib.sha256(SUPPLEMENT.read_bytes()).hexdigest()
    enriched = augmented["graph"]
    # No source, condition, skill, invocation, binding or port definitions may be replaced.
    protected = {S.BehaviorTree_Source, S.NodeModels_Source}
    for cls in ("AtomicSkill", "CompositeSkill", "TaskProcedure", "SkillInvocation", "SkillParameter",
                "ParameterBinding", "PortContract", "DataReference", "SkillCondition", "SkillImplementation"):
        protected.update(graph.subjects(RDF.type, S[cls]))
    for subject in protected:
        assert set(graph.predicate_objects(subject)) == set(enriched.predicate_objects(subject))
    assert trees(api("semantics").xml_from_graph(enriched)) == trees(api("semantics").xml_from_graph(graph))
    published = tmp_path / "published.owl"
    api("publisher").publish_ontology(enriched, published, mode="demo")
    loaded = api("consumer").load_ontology(published, mode="demo")
    source.rename(tmp_path / "source.removed")
    models.rename(tmp_path / "models.removed")
    supplement = json.loads(SUPPLEMENT.read_text())
    result = api("generation").generate_task(loaded, supplement["task"], mode="demo", output_dir=tmp_path / "run")
    assert result["status"] == "generated" and result["execution_readiness"] == "not_verified"
    template = api("semantics").xml_from_graph(graph)
    expected = api("compiler").instantiate(template, supplement["config"], baseline=template,
        models_root=api("semantics").node_models_from_graph(graph),
        config_paths=api("semantics").configuration_paths(graph))
    assert trees(ET.parse(result["candidate_path"]).getroot()) == trees(expected)
    assert result["validation"]["source_sha256"] == hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    assert result["validation"]["models_sha256"] == hashlib.sha256(MODELS.read_bytes()).hexdigest()
    assert result["validation"]["ontology_sha256"] == hashlib.sha256(published.read_bytes()).hexdigest()
    assert len(result["parameter_sources"]) == 6


@pytest.mark.parametrize("change", ["source_hash", "real_mode", "fixed_parameter"])
def test_demo_supplement_cannot_rewrite_template_or_claim_real_evidence(tmp_path, change):
    demo = api("demo")
    data = json.loads(SUPPLEMENT.read_text())
    if change == "source_hash":
        data["source_sha256"] = "0" * 64
    elif change == "real_mode":
        data["mode"] = "real"
    else:
        data["config"]["grasp"]["robot_ref"] = "unapproved"
    path = tmp_path / "invalid-supplement.json"
    path.write_text(json.dumps(data))
    graph = api("importer").build_graph(SOURCE, MODELS)
    before = deepcopy(graph)
    with pytest.raises(ValueError):
        demo.apply_demo_supplement(graph, path)
    assert isomorphic(graph, before)


def test_source_and_archive_files_remain_unchanged(tmp_path):
    demo = api("demo")
    inputs = [p for p in FIXTURES.rglob("*") if p.is_file()]
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
    graph = api("importer").build_graph(SOURCE, MODELS)
    result = demo.apply_demo_supplement(graph, SUPPLEMENT)
    api("publisher").publish_ontology(result["graph"], tmp_path / "published.owl", mode="demo")
    assert before == {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}


def test_demo_rejects_invalid_references_and_preserves_original_graph(tmp_path):
    from tests.robotics_support import build

    demo = api("demo")
    g = build()
    before = set(g)
    data = json.loads(SUPPLEMENT.read_text())
    path = tmp_path / "supplement.json"
    for changes in (
        {"unexpected": None},
        {"evidence_reference": "demo-only:"},
        {"valid_until": "1999-01-01T00:00:00Z"},
        {"entities": {}},
        {"perception_profile": "invalid name"},
        {"perception_profile": "Unknown"},
    ):
        path.write_text(json.dumps({**data, **changes}))
        with pytest.raises(ValueError):
            demo.apply_demo_supplement(g, path)
    assert set(g) == before
    for delete, triple in [
        (True, (S.Part_A_001, S.hasPartType, None)),
        (True, (S.Perception_Current, S.hasCaptureJoints, None)),
        (False, (S.Part_A_001, RDF.type, S.AtomicSkill)),
        (False, (S.Demo_Grasp_Compatibility, RDF.type, S.ReadinessEvidence)),
    ]:
        copy = deepcopy(g)
        if delete:
            copy.remove(triple)
        else:
            copy.add(triple)
        with pytest.raises(ValueError):
            demo.apply_demo_supplement(copy, SUPPLEMENT)


def test_candidate_requires_matching_structure_status_and_provenance(tmp_path):
    from tests.robotics_support import build

    offline = api("offline_demo")
    path = tmp_path / "candidate.xml"
    report = {"candidate_path": str(path), "candidate_written": True}
    g = build()
    config = json.loads(SUPPLEMENT.read_text())["config"]
    with pytest.raises(ValueError):
        offline._verify_candidate({}, tmp_path, g, config)
    for content in ("<root/>", "<root><!--DEMO--></root>"):
        path.write_text(content)
        with pytest.raises(ValueError):
            offline._verify_candidate(report, tmp_path, g, config)
    template = offline.semantics.xml_from_graph(g)
    candidate = offline.compiler.instantiate(
        template,
        config,
        baseline=template,
        models_root=offline.semantics.node_models_from_graph(g),
        config_paths=offline.semantics.configuration_paths(g),
    )
    path.write_bytes(b"<!--DEMO-->" + ET.tostring(candidate))
    with pytest.raises(ValueError, match="来源"):
        offline._verify_candidate(report, tmp_path, g, config)


def test_draft_validation_cannot_write_partial_candidates(tmp_path):
    from rdflib.compare import to_isomorphic
    from tests.robotics_support import build

    g = build()
    context = {"graph": g, "graph_digest": to_isomorphic(g).graph_digest()}
    gen = api("generation")
    for source, data in ((None, {}), (context, {"missing": {}}), (context, {"Perception": {"missing": True}})):
        result = gen.create_authoring_draft(source, data, output_dir=tmp_path)
        assert result["issues"][0]["code"] == "validation_error" and not result["draft_path"]
    file = tmp_path / "file"
    file.touch()
    failed = gen.create_authoring_draft(context, {}, output_dir=file)
    assert failed["issues"][0]["code"] == "artifact_write" and not failed["draft_path"]


def test_demo_entrypoints_refuse_unknown_cases(tmp_path):
    from domain_runs import offline_demo, robotics_task_demo

    for module in [offline_demo, api("offline_demo")]:
        with pytest.raises(ValueError):
            module.run_demo("unknown", tmp_path, source=SOURCE, models=MODELS, supplement=SUPPLEMENT)
    with pytest.raises(ValueError):
        robotics_task_demo.run_demo(case="unknown", output=tmp_path)
