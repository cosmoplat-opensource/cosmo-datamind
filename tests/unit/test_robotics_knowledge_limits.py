"""Integrity checks on edited task knowledge and reviewed evidence."""

from copy import deepcopy

import pytest
from rdflib import BNode, Graph, Literal, RDF, RDFS, SH, XSD

from domains.robotics import authoring, evidence, grounding, task_knowledge, version_diff
from tests.robotics_governance_support import graph, evidence_spec, NOW, TASK, LATER
from tests.robotics_support import S


def test_merge_deletion_does_not_silently_discard_local_changes():
    base = Graph()
    base.add((S.Part, RDF.type, S.PartType))
    current = deepcopy(base)
    current.add((S.Part, RDFS.label, Literal("更新后的部件")))

    def merge(decisions=None):
        return version_diff.merge_graphs(base, current, Graph(), decisions=decisions)

    (conflict,) = merge()["conflicts"]
    key = conflict["id"]
    for invalid in ([], {"extra": {"choice": "current"}}, {key: 1}, {key: {"choice": "manual"}}):
        with pytest.raises(ValueError):
            merge(invalid)
    assert set(merge({key: {"choice": "current"}})["graph"]) == set(current)
    assert not merge({key: {"choice": "incoming"}})["graph"]


def test_merge_requires_removal_of_dangling_references():
    base = Graph()
    base.add((S.Part, RDF.type, S.Workpiece))
    base.add((S.Part, S.hasPartType, S.Kind))
    base.add((S.Kind, RDF.type, S.PartType))
    incoming = deepcopy(base)
    incoming.remove((S.Kind, None, None))

    def merge(decisions=None):
        return version_diff.merge_graphs(base, base, incoming, decisions=decisions)

    key = merge()["conflicts"][0]["id"]
    with pytest.raises(ValueError):
        merge({key: {"choice": "current"}})
    assert not merge({key: {"choice": "incoming"}})["graph"].value(S.Part, S.hasPartType)


def test_merge_rejects_unrecognized_edits():
    for node in (S.Unknown, BNode()):
        current = Graph()
        current.add((node, S.extension, Literal("extra")))
        with pytest.raises(ValueError):
            version_diff.merge_graphs(Graph(), current, Graph())


def test_task_precheck_distinguishes_editable_fields_from_broken_structure(monkeypatch):
    source = graph()
    report = Graph()
    monkeypatch.setattr(task_knowledge, "graph_validation", lambda *a, **kw: (False, report, ""))
    with pytest.raises(ValueError, match="结构不完整"):
        task_knowledge.inspect_structure(source, "real")
    report.add((S.Issue, RDF.type, SH.ValidationResult))
    report.add((S.Issue, SH.focusNode, S.Perception_Current))
    report.add((S.Issue, SH.resultPath, S.stepIndex))
    with pytest.raises(ValueError, match="不能通过补参数"):
        task_knowledge.inspect_structure(source, "real")
    report.set((S.Issue, SH.resultPath, S.threshold))
    assert task_knowledge.inspect_structure(source, "real") is source
    monkeypatch.setattr(task_knowledge, "validate_tree", lambda *a, **kw: [{"code": "invalid_step"}])
    with pytest.raises(ValueError, match="数据流"):
        task_knowledge.inspect_structure(source, "real")


def test_confirmation_is_boolean_and_applies_to_current_scope(monkeypatch):
    item = {"id": "c", "field": "confirmationStatus", "kind": "confirmation", "entity_iri": str(S.Part_A_001)}
    monkeypatch.setattr(task_knowledge, "inspect_gaps", lambda *_a, **_kw: {"items": [item]})

    def apply(answers):
        return task_knowledge.apply_answers(Graph(), TASK, answers, mode="real")

    for invalid in (None, [None], [{"gap_id": "c", "confirmed": "yes"}]):
        with pytest.raises(ValueError):
            apply(invalid)
    assert not apply([{"gap_id": "c", "confirmed": False}])[0].value(S.Part_A_001, S.confirmationStatus)
    projections = iter([{"items": [item]}, {"items": []}])
    monkeypatch.setattr(task_knowledge, "inspect_gaps", lambda *_a, **_kw: next(projections))
    assert not apply([{"gap_id": "c", "confirmed": True}])[0].value(S.Part_A_001, S.confirmationStatus)


def test_task_resolution_requires_one_type_and_confirmed_profiles():
    g = graph()
    request = {k: TASK[k] for k in ("part", "station", "slot")}

    def issues(**kwargs):
        return {i["code"] for i in grounding.resolve_request(g, request, **kwargs)["issues"]}

    assert "mode_mismatch" in issues(mode="demo")
    for bad in ({"part": 3}, {"unknown": "x"}):
        assert grounding.resolve_request(g, bad)["issues"][0]["code"] == "invalid_request"
    assert not grounding.compatibility_confirmed(
        g, "grasp_compatibility", S.grasp_Subtree_Impl, S.PartType_A, None, mode="demo"
    )
    g.set((S.PartType_A, S.hasPerceptionProfile, S.Perception_Current))
    g.set((S.Slot_B_01, S.hasPlacementProfile, S.Placement_Current))
    g.set((S.Perception_Current, S.confirmationStatus, Literal("pending")))
    assert "unconfirmed_profile" in issues()
    g.remove((S.Part_A_001, S.hasPartType, None))
    assert "part_type_mapping" in issues()
    g.set((S.Perception_Current, S.threshold, Literal(1)))
    with pytest.raises(ValueError):
        grounding.profile_parameters(g, S.Perception_Current, "Perception")
    g.set((S.Perception_Current, S.profileValues, Literal("{}")))
    with pytest.raises(ValueError, match="profileValues"):
        grounding.profile_parameters(g, S.Perception_Current, "Perception")


def test_registration_requires_consistent_source_and_evidence_identity():
    g = graph()
    for change in (
        {"source_asset_ids": ["invalid"]},
        {"source_asset_ids": [1]},
        {"iri": str(S.PartType_A)},
        {"slot": str(S.Station_B)},
    ):
        with pytest.raises(ValueError):
            evidence.register_evidence(g, evidence_spec(**change), mode="real", now=NOW)
    g.set((S.BehaviorTree_Source, S.sha256, Literal("invalid")))
    with pytest.raises(ValueError, match="摘要"):
        evidence.register_evidence(g, evidence_spec(), mode="real", now=NOW)
    assert evidence.evaluate_evidence(g, str(S.TestEvidence))["issues"][0]["code"] == "missing_evidence"


def test_reviewer_cannot_accept_evidence_without_scope():
    g = graph()

    def review(source):
        return evidence.review_evidence(
            source, str(S.TestEvidence), decision="accepted", actor="审核员", reason="复核", now=NOW
        )

    with pytest.raises(ValueError):
        review(g)
    draft = evidence.register_evidence(g, evidence_spec(), mode="real", now=NOW)
    draft.remove((S.TestEvidence, S.forPartType, None))
    issues = evidence.evaluate_evidence(draft, str(S.TestEvidence), now=NOW)["issues"]
    assert "scope_mismatch" in {i["code"] for i in issues}
    with pytest.raises(ValueError):
        review(draft)
    assert task_knowledge.pending_answer(draft, {"scope": {}}) is None


@pytest.mark.parametrize(
    "name,value",
    [("label", None), ("threshold", "bad"), ("lengthUnit", "foot"), ("rawValue", "[" + "9" * 400 + ",0,0,0,0,0]")],
)
def test_invalid_configuration_values(name, value):
    kind = {"lengthUnit": "CartesianPose", "rawValue": "JointConfiguration"}.get(name, "PerceptionProfile")
    with pytest.raises(ValueError):
        authoring.validate_value(kind, name, value)


def test_scope_and_expiry_prevent_reusing_unreviewed_evidence(monkeypatch):
    draft = evidence.register_evidence(graph(), evidence_spec(), mode="real", now=NOW)
    monkeypatch.setattr(evidence, "utc_now", lambda: LATER)
    assert task_knowledge.pending_answer(draft, {"scope": {}}) is None
    draft.set((S.TestEvidence, S.validUntil, Literal("bad", datatype=XSD.string)))
    assert task_knowledge.pending_answer(draft, {"scope": {}}) is None
    draft.remove((S.PartType_A, RDF.type, S.PartType))
    assert "scope_changed" in {
        i["code"] for i in evidence.evaluate_evidence(draft, str(S.TestEvidence), now=NOW)["issues"]
    }


def test_bad_knowledge_operations_are_rejected_before_mutation():
    g = Graph()
    g.add((S.PartType_A, RDF.type, S.PartType))
    before = set(g)
    base = {"iri": str(S.PartType_A), "basis": "复核"}
    for changes in (
        [],
        [1],
        [dict(base, op="set_field", field=None, value=1)],
        [dict(base, op="set_relation", relation="bad", targets=[])],
        [dict(base, op="set_relation", relation="hasSlot", targets=[])],
    ):
        with pytest.raises(ValueError):
            authoring.apply_operations(g, changes)
        assert set(g) == before


def test_legacy_evidence_rejects_incorrect_digest_and_malformed_expiry():
    from domains.robotics.graph import value

    original = graph()
    with pytest.raises(ValueError):
        evidence.register_evidence(original, evidence_spec(), mode="demo", now=NOW)
    g = evidence.register_evidence(original, evidence_spec(), mode="real", now=NOW)
    subject = S.TestEvidence
    g.set((subject, S.confirmationStatus, Literal("confirmed")))

    def valid():
        return evidence.legacy_evidence_valid(
            g,
            subject,
            kind=value(g, subject, "evidenceKind"),
            implementation=g.value(subject, S.forImplementation),
            part_type=g.value(subject, S.forPartType),
            slot=g.value(subject, S.forSlot),
            mode="real",
            now=NOW,
        )

    assert valid()
    g.set((subject, S.validUntil, Literal("invalid")))
    assert not valid()
    g.set((S.BehaviorTree_Source, S.sha256, Literal("invalid")))
    assert not valid()
