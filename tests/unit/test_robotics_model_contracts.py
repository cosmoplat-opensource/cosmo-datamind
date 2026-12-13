"""Boundary checks for term libraries, fixed schemas and XML model extraction."""

import json

import pytest

from domains.robotics.modeling import _extractor, _schema, _tbox_validation as validate, vocabulary as vocab
from tests.robotics_modeling_support import NS, bundle, classes, properties, schema, ur_schema, vocabulary


@pytest.mark.parametrize(
    "doc",
    [
        None,
        {},
        {"terms": [False]},
        {"terms": []},
        {"terms": [], "metadata": 1},
        {"terms": [], "metadata": {"version": " "}},
        {"terms": [], "metadata": {"term_changes": []}},
        {"terms": [], "metadata": {"term_changes": {"x": "\ud800"}}},
    ],
)
def test_vocabulary_requires_valid_metadata_and_classes(tmp_path, monkeypatch, doc):
    path = tmp_path / "terms.json"
    monkeypatch.setattr(vocab, "VOCABULARY_PATH", path)
    if doc is not None:
        path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        vocab.load_vocabulary()


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "1invalid"),
        ("zh_name", ""),
        ("iri", "bad uri"),
        ("iri", "http://[invalid"),
        ("alignment_role", "default"),
    ],
)
def test_single_invalid_term_rejects_library(tmp_path, monkeypatch, field, value):
    data = json.loads(vocab.VOCABULARY_PATH.read_bytes())
    data["terms"][0][field] = value
    path = tmp_path / "vocab.json"
    path.write_text(json.dumps(data))
    monkeypatch.setattr(vocab, "VOCABULARY_PATH", path)
    with pytest.raises(ValueError):
        vocab.load_vocabulary()


def test_vocabulary_rejects_duplicate_terms_and_invalid_ranges(tmp_path, monkeypatch):
    data = json.loads(vocab.VOCABULARY_PATH.read_bytes())
    entries = {t["kind"]: t for t in data["terms"]}
    path = tmp_path / "vocab.json"
    monkeypatch.setattr(vocab, "VOCABULARY_PATH", path)
    for change in (
        entries["class"],
        dict(entries["object_property"], ranges=[]),
        dict(entries["data_property"], ranges=["invalid"]),
    ):
        path.write_text(json.dumps({"terms": [t for t in data["terms"] if t["kind"] == "class"] + [change]}))
        with pytest.raises(ValueError):
            vocab.load_vocabulary()
    for expr in ([NS + "a", NS + "b"], [{"unionOf": []}], [NS + "unknown"]):
        with pytest.raises(ValueError):
            vocab._class_expression(expr, {}, "p")


@pytest.mark.parametrize("raw", [None, b"", b"bad", b"{}", b'{"result":{},"namespace":1}'])
def test_bad_schema_document(raw):
    with pytest.raises(ValueError):
        _schema.load_tbox(raw)


@pytest.mark.parametrize(
    "key,update",
    [
        ("classes", None),
        ("classes", {"extra": 1}),
        ("classes", {"label": " "}),
        ("classes", {"id": " bad"}),
        ("classes", {"parent_ids": ["Atomic"]}),
        ("classes", {"parent_ids": ["unknown"]}),
        ("classes", {"parent_ids": ["Parameter", "Parameter"]}),
        ("object_properties", {"id": "Skill"}),
        ("object_properties", {"range_ids": []}),
        ("data_properties", {"datatype": "bytes"}),
    ],
)
def test_tbox_hierarchy_requires_unique_terms_and_valid_endpoints(key, update):
    data = schema()
    if update is None:
        data[key] = []
    else:
        data[key][0].update(update)
    with pytest.raises(ValueError):
        _schema.load_tbox(json.dumps({"namespace": NS, "result": data}).encode())


def test_empty_or_inconsistent_class_proposals():
    terms = vocabulary()
    assert validate.response_schema({"classes": []})["properties"]["classes"]["maxItems"] == 0
    with pytest.raises(ValueError):
        validate.response_schema(terms, stage="bad")
    for patch in ({"reply": " "}, {"classes": []}):
        with pytest.raises(ValueError):
            validate.validate_result({**classes(), **patch}, ["E00001"], ["M0001"], terms)
    for patch in ({"id": "?bad"}, {"label": "Atomic"}, {"label": " "}):
        proposed = classes()
        proposed["classes"][0].update(patch)
        with pytest.raises(ValueError):
            validate.validate_result(proposed, ["E00001"], ["M0001"], terms)
    assert validate.validate_result(classes(), ["E00001"], ["M0001"])["classes"]


def test_property_proposals_cannot_expand_the_term_library():
    def check(proposed, terms):
        design = classes()
        return validate.validate_properties(
            proposed, ["E00001"], ["M0001"], terms, design["classes"], design["competency_questions"]
        )

    terms = vocabulary()
    for patch in ({"reply": " "}, {"data_properties": [], "object_properties": []}):
        with pytest.raises(ValueError):
            check({**properties(), **patch}, terms)
    terms["object_properties"].append(dict(terms["object_properties"][0], id="other", label="other"))
    for patch in (
        {"id": "missing"},
        {"label": "other"},
        {"domain_ids": ["missing"]},
        {"range_ids": ["unknown"]},
        {"range_ids": ["Skill"]},
    ):
        proposed = properties()
        proposed["object_properties"][0].update(patch)
        with pytest.raises(ValueError):
            check(proposed, terms)
    terms["object_properties"][0]["scope"] = "scope_review"
    with pytest.raises(ValueError):
        check(properties(), terms)
    terms["object_properties"][0]["scope"] = "conditional"
    assert check(properties(), terms)["clarifications"]


@pytest.mark.parametrize(
    "mapping",
    [
        {},
        {"classes": None, "data_properties": {}, "object_properties": {}},
        {"classes": {"id": None}, "data_properties": {}, "object_properties": {}},
    ],
)
def test_incomplete_role_mapping_is_reported(tmp_path, monkeypatch, mapping):
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps(mapping))
    monkeypatch.setattr(_extractor, "MAPPING_FILE", path)
    with pytest.raises(ValueError):
        _extractor.build_result(ur_schema(), {})


def test_extractor_requires_boolean_flag():
    with pytest.raises(ValueError, match="include_unused"):
        _extractor.build_result(ur_schema(), [], include_unused="true")


def test_sanitized_identifiers_remain_distinct():
    assert _extractor._identifier("a", "x y") != _extractor._identifier("a", "x/y")
    assert _extractor._identifier("a", "r" * 150) != _extractor._identifier("a", "r" * 151)


@pytest.mark.parametrize(
    "body,models",
    [
        ('<BehaviorTree ID="A"><Sequence/></BehaviorTree>' * 2, ""),
        ('<BehaviorTree ID="A"><Sequence><Read><Nested/></Read></Sequence></BehaviorTree>', ""),
        ('<BehaviorTree ID="A"><Sequence><SubTree ID="B"/></Sequence></BehaviorTree>', ""),
        ('<BehaviorTree ID="A"><Sequence><SetBlackboard value="a" output_key="{x}"/></Sequence></BehaviorTree>', ""),
        ('<BehaviorTree ID="A"><Sequence><Read/></Sequence></BehaviorTree>', "<Action/>"),
        ('<BehaviorTree ID="A"><Sequence><Read/></Sequence></BehaviorTree>', '<SubTree ID="Read"/>'),
    ],
)
def test_unresolvable_tree_references_are_not_imported(body, models):
    documents = bundle(
        {
            "behavior_tree": f"<root>{body}</root>".encode(),
            "node_models": f"<root><TreeNodesModel>{models}</TreeNodesModel></root>".encode(),
        }
    )
    with pytest.raises(_extractor.ExtractionError):
        _extractor.build_result(ur_schema(), documents["evidence"])


def test_xml_source_identity_and_structure(monkeypatch):
    from domains.robotics.modeling import evidence

    raw = {
        "behavior_tree": b'<root><?pi id?><BehaviorTree ID="A"><Sequence/></BehaviorTree></root>',
        "node_models": b"<root><TreeNodesModel/></root>",
    }
    docs = bundle(raw)
    assert any(row["facts"]["tag"] == "processing-instruction()" for row in docs["evidence"])
    for sources in ([], {"behavior_tree": b""}, {**raw, "node_models": b""}):
        with pytest.raises(ValueError):
            bundle(sources)
    for document in (None, {"documents": []}, {"documents": [None, None]}):
        with pytest.raises(ValueError):
            evidence.source_digests(document)
    for field in ("sha256", "id"):
        changed = bundle(raw)
        changed["documents"][0][field] = "bad"
        with pytest.raises(ValueError):
            evidence.source_digests(changed)
    monkeypatch.setattr(evidence, "MAX_NODES", 2)
    with pytest.raises(ValueError):
        bundle(raw)


def test_model_summary_rejects_missing_and_duplicate_occurrences():
    from domains.robotics.modeling.evidence import model_summary

    root = {"id": "r", "locations": [{"document_id": "d", "path": "/r[1]"}], "facts": {"tag": "r", "children": []}}
    child = {
        "id": "n",
        "locations": [{"document_id": "d", "path": "/r[1]/n[1]"}],
        "facts": {"tag": "n", "children": []},
    }
    for rows in (
        [root, root],
        [root, {**root, "id": "n"}],
        [child],
        [root, child],
        [{**root, "facts": {"tag": "r", "children": ["absent"]}}],
    ):
        with pytest.raises(ValueError):
            model_summary(rows)


def test_abox_values_match_declared_type_and_identity():
    box = schema()
    refs = {"source_refs": ["E00001"]}
    node = {"id": "a", "class_ids": ["Atomic"], "label": "调用", **refs}
    row = {"subject": "a", "property": "stepIndex", "value": 1, **refs}

    def check(nodes, rows):
        return _schema.validate_result(
            {
                "reply": "抽取完成",
                "individuals": nodes,
                "data_assertions": rows,
                "object_assertions": [],
                "clarifications": [],
            },
            box,
            [{"id": "E00001"}],
            [],
        )

    assert check([node], [row])["data_assertions"] == [row]
    for nodes, rows in [
        ([], []),
        ([node, node], []),
        ([{**node, "id": "invalid-id"}], []),
        ([node], [row, row]),
        ([node], [{**row, "value": 1.0}]),
    ]:
        with pytest.raises(ValueError):
            check(nodes, rows)
    box["data_properties"][0]["datatype"] = "xsd:string"
    with pytest.raises(ValueError):
        check([node], [{**row, "value": "\x00"}])
    box.update(data_properties=[], object_properties=[])
    assert _schema.response_schema(box)["properties"]["data_assertions"]["maxItems"] == 0
    assert _schema.matches_domain(box, ["Atomic"], ["owl:Thing"])


def test_design_requires_stable_sources_and_model_identity():
    from domains.robotics.modeling import tbox
    from tests.robotics_modeling_support import draft, property_draft

    state, route = draft()

    def revise(saved, text="继续修订"):
        return tbox.revise(saved, text, route, session_id="draft", timeout=4)

    for patch, code in [
        ({"stage": "unknown"}, "invalid_stage"),
        ({"_evidence_digest": ""}, "source_changed"),
        ({"stage": "properties"}, "confirmation_required"),
        ({"model": {}}, "configuration_changed"),
    ]:
        with pytest.raises(tbox.ModelingError) as caught:
            revise({**state, **patch})
        assert caught.value.code == code
    with pytest.raises(tbox.ModelingError):
        tbox.edit_classes(state)
    with pytest.raises(tbox.ModelingError):
        revise(state, " ")
    prop = property_draft()
    sealed = tbox.confirm_schema(prop, snapshot_sha256=prop["snapshot_sha256"])
    with pytest.raises(tbox.ModelingError):
        revise(sealed)
    for public in ({}, {"method": "llm_tbox_abox", "model": {}}):
        route.public = lambda public=public: public
        with pytest.raises(tbox.ModelingError):
            revise(state)
    assert len(route.calls) == 1


def test_design_retries_format_once_and_preserves_original():
    from domains.robotics.modeling import tbox
    from tests.robotics_modeling_support import ScriptedRoute

    state = tbox.new_design(bundle(), vocabulary())
    route = ScriptedRoute('{"key":1,"key":2}', {})
    with pytest.raises(tbox.ModelingError, match="缺少字段") as caught:
        tbox.revise(state, "整理流程", route, session_id="s", timeout=5)
    assert caught.value.code == "model_format"
    assert len(route.calls) == 2
    assert state["messages"] == []


@pytest.mark.parametrize(
    "extra",
    [
        '<Condition ID="Read"/>',
        '<Action ID="Read"><output_port name="a"/></Action>',
        '<Action ID="Read"><input_port name="a" type="float"/></Action>',
    ],
)
def test_interface_conflicts_across_documents(extra):
    xml = '<BehaviorTree ID="A"><Sequence><Read/></Sequence></BehaviorTree>'
    base = '<Action ID="Read"><!--说明--><input_port name="a" type="int"/></Action>'
    docs = bundle(
        {
            "behavior_tree": f"<root>{xml}<TreeNodesModel>{extra}</TreeNodesModel></root>".encode(),
            "node_models": f"<root><TreeNodesModel><?meta ok?>{base}</TreeNodesModel></root>".encode(),
        }
    )
    with pytest.raises(_extractor.ExtractionError) as caught:
        _extractor.build_result(ur_schema(), docs["evidence"])
    assert len(caught.value.source_refs) == 2


@pytest.mark.parametrize(
    "declaration,inner,problem",
    [
        ('<input_port name="b"/>', '<Read value="{a}"/>', "未声明"),
        ('<output_port name="a"/>', '<Read value="{a}"/>', "声明方向"),
        ("", '<Read value="{a}"/><Write value="{a}"/>', "双向读写"),
        ("", "<Read/>", "缺少内部读写依据"),
    ],
)
def test_subtree_ports_must_match_internal_data_flow(declaration, inner, problem):
    trees = f"""<root>
        <BehaviorTree ID="A"><Sequence><SubTree ID="B" a="{{v}}"/></Sequence></BehaviorTree>
        <BehaviorTree ID="B"><Sequence>{inner}</Sequence></BehaviorTree></root>"""
    models = f"""<root><TreeNodesModel><SubTree ID="B">{declaration}</SubTree>
        <Action ID="Read"><input_port name="value"/></Action>
        <Action ID="Write"><output_port name="value"/></Action></TreeNodesModel></root>"""
    docs = bundle({"behavior_tree": trees.encode(), "node_models": models.encode()})
    with pytest.raises(_extractor.ExtractionError, match=problem):
        _extractor.build_result(ur_schema(), docs["evidence"])


def test_missing_custom_role_and_variable_profile_are_reported(tmp_path, monkeypatch):
    from tests.robotics_modeling_support import sources

    mapping = json.loads(_extractor.MAPPING_FILE.read_text())
    del mapping["classes"]["invocation"]
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps(mapping))
    monkeypatch.setattr(_extractor, "MAPPING_FILE", path)
    files = sources()
    import re

    files["behavior_tree"] = re.sub(rb'object_name="[^"{]+"', b'object_name="{part_name}"', files["behavior_tree"])
    _, report = _extractor.build_result(ur_schema(), bundle(files)["evidence"])
    assert sum(r["role"] == "invocation" for r in report["missing_terms"]) == 1
    assert any(item["field"] == "object_name" for item in report["omitted_information"])


def test_models_alone_cannot_describe_a_tree():
    evidence = [row for row in bundle()["evidence"] if any(loc["document_id"] == "D002" for loc in row["locations"])]
    for row in evidence:
        row["locations"] = [loc for loc in row["locations"] if loc["document_id"] == "D002"]
    with pytest.raises(_extractor.ExtractionError, match="BehaviorTree"):
        _extractor.build_result(ur_schema(), evidence)


@pytest.mark.parametrize("stage", ["classes", "properties"])
def test_design_confirmation_detects_local_semantic_changes(stage, monkeypatch):
    from domains.robotics.modeling import tbox
    from tests.robotics_modeling_support import draft, property_draft

    state = draft()[0] if stage == "classes" else property_draft()
    confirm = tbox.confirm_classes if stage == "classes" else tbox.confirm_schema
    name = "validate_result" if stage == "classes" else "validate_properties"
    verify = getattr(tbox, name)

    def normalized(*args):
        return dict(verify(*args), reply="修订版本")

    monkeypatch.setattr(tbox, name, normalized)
    with pytest.raises(tbox.ModelingError) as caught:
        confirm(state, snapshot_sha256=state["snapshot_sha256"])
    assert caught.value.code == "snapshot_conflict"


def test_legacy_revision_keeps_template_during_format_correction():
    from domains.robotics.modeling import tbox
    from tests.robotics_modeling_support import ScriptedRoute

    evidence = bundle()
    state = tbox.new_design(evidence, vocabulary(), namespace=NS)
    state["prompt_version"] = "legacy"
    route = ScriptedRoute("bad", classes(evidence["evidence"][0]["id"]))
    revised = tbox.revise(state, "整理工序", route, session_id="legacy", timeout=3)
    assert revised["prompt_version"] == "legacy" and len(route.calls) == 2
