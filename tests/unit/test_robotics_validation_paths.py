"""Negative cases for the offline XML validator. No runtime or hardware access."""

from copy import deepcopy
import xml.etree.ElementTree as ET

import pytest
from domains.robotics import validator
from tests.robotics_support import prepared, sequence


@pytest.fixture(scope="module")
def template():
    return prepared()


def check(template, edit):
    baseline, models, paths = template
    root = deepcopy(baseline)
    edit(root)
    report = validator.simulate(root, models, baseline=baseline, config_paths=paths)
    assert not report["valid"] and report["observed_physical_facts"] == []
    return {e["code"] for e in report["errors"]}


def test_format_subtrees_and_leaf_structure(template):
    def edit(root):
        root.set("BTCPP_format", "0")
        sequence(root, "main").find("SubTree").set("ID", "other")
        ET.SubElement(sequence(root, "Perception")[0], "unexpected")
        root.find("BehaviorTree[@ID='Place']").clear()

    assert {"root_contract", "tree_set", "fixed_structure", "leaf_children"} <= check(template, edit)
    root, models, _ = template
    assert validator.validate_tree(None, models)[0]["code"] == "root_contract"
    assert validator.validate_tree(root, models)[0]["code"] == "missing_ontology_template"


def test_port_and_model_contracts(template):
    def edit(root):
        action = sequence(root, "Perception")[1]
        action.attrib.pop("type")
        action.set("unknown", "x")
        action.set("topic_name", "unbound")
        built_in = root.find(".//SetBlackboard")
        built_in.attrib.pop("output_key")
        built_in.set("value", "{unknown}")
        root.append(deepcopy(template[1].find("TreeNodesModel")))
        root.find(".//Action[@ID='MoveJ']")[0].set("type", "conflicting")
        ET.SubElement(root.find("TreeNodesModel"), "Action", ID="extra")
        root.find("TreeNodesModel").text = "altered"

    assert {"unknown_port", "output_binding", "builtin_contract", "blackboard_key", "model_conflict"} <= check(
        template, edit
    )
    root, models, paths = template
    isolated = deepcopy(root)
    codes = {
        e["code"] for e in validator.validate_tree(isolated, ET.Element("root"), baseline=root, config_paths=paths)
    }
    assert "unknown_node" in codes


@pytest.mark.parametrize(
    "tag,port,value,error",
    [
        ("PoseEstimate", "color_image_frame_id", "{depth_id}", "capture_pair"),
        ("PoseEstimate", "intrinsic", "{rgb_id}", "semantic_type"),
        ("PoseEstimate", "threshold", "{rgb_id}", "semantic_type"),
        ("PoseEstimate", "intrinsic", "__UNRESOLVED_CALIBRATION", "unresolved_parameter"),
    ],
)
def test_channel_and_kind_compatibility(template, tag, port, value, error):
    assert error in check(template, lambda root: sequence(root, "Perception").find(tag).set(port, value))


def test_baseline_text_and_structure_errors_are_distinct(template):
    root, _, paths = template
    candidate = deepcopy(root)
    candidate[0].text = "changed"
    candidate[1].tag = "UnknownTree"
    codes = {item["code"] for item in validator._baseline_errors(candidate, root, paths)}
    assert {"unapproved_structure", "unapproved_change"} <= codes


def test_source_models_require_one_complete_named_catalog():
    from domains.robotics.source_validation import validate_sources, SourceValidationError
    from tests.robotics_support import source_root, MODELS

    def validate(edit):
        root = source_root()
        models = ET.parse(MODELS).getroot()
        edit(root, models)
        with pytest.raises(SourceValidationError) as caught:
            validate_sources(root, models)
        return caught.value.issues[0]["code"]

    for edit in [
        lambda r, m: m.set("BTCPP_format", "3"),
        lambda r, m: ET.SubElement(m, "extra"),
        lambda r, m: m.remove(m.find("TreeNodesModel")),
        lambda r, m: ET.SubElement(m.find("TreeNodesModel"), "Action"),
        lambda r, m: r.find("BehaviorTree").set("unexpected", "yes"),
    ]:
        assert validate(edit) == "unsupported_template"
    assert validate(lambda r, m: r.find(".//SubTree").set("ID", "unknown")) == "unknown_node"
    assert validate(lambda r, m: ET.SubElement(r.find("TreeNodesModel"), "Action", ID="Extra")) == "unknown_node"
    assert validate(lambda r, m: ET.SubElement(r.find("TreeNodesModel"), "SubTree", ID="Place")) in {
        "invalid_port",
        "unsupported_template",
    }


def test_reject_invalid_rdf_documents_and_modes():
    from domains.robotics import consumer
    from rdflib import Graph, Literal
    from tests.robotics_support import S

    for invalid in (None, b"", b"\xff", b"<xml"):
        with pytest.raises(ValueError):
            consumer.load_ontology_bytes(invalid)
    g = Graph()
    with pytest.raises(ValueError):
        consumer.check_mode(g, "unknown")
    g.add((consumer.ONTOLOGY, S.datasetKind, Literal("unknown")))
    with pytest.raises(ValueError):
        consumer.check_mode(g, "real")


def test_ontology_port_and_binding_cardinality():
    from domains.robotics import semantics
    from rdflib import Literal, RDF
    from tests.robotics_support import build, S

    g = build()
    skill = next(g.subjects(RDF.type, S.AtomicSkill))
    impl = g.value(skill, S.implementedBy)
    port = next(g.objects(impl, S.hasPortContract))
    for subject, predicate in [(impl, S.nodeKind), (port, S.direction)]:
        copy = deepcopy(g)
        copy.remove((subject, predicate, None))
        with pytest.raises(ValueError):
            semantics.node_models_from_graph(copy)
    copy = deepcopy(g)
    copy.set((port, S.defaultPresent, Literal(True)))
    copy.remove((port, S.declaredDefault, None))
    with pytest.raises(ValueError, match="默认值"):
        semantics.node_models_from_graph(copy)
    g.remove((None, S.sourceParameter, None))
    with pytest.raises(ValueError):
        semantics.node_models_from_graph(g)
    with pytest.raises(ValueError):
        semantics.xml_from_graph(g)
    g.remove((None, S.hasBinding, None))
    with pytest.raises(ValueError):
        semantics.configuration_paths(g)


def test_xml_parameters_reject_non_numeric_and_out_of_domain_literals(template):
    from domains.robotics.xml_contract import _literal_problem, _config_locations

    with pytest.raises(ValueError):
        _config_locations(template[0], None)
    for port, value, typ in [
        ("target", "[]", "vector"),
        ("target", "[true]", "vector"),
        ("target", "[0,0,0,0,0,0,0]", "PoseQuat"),
        ("vel", "[-0.1]", "vector"),
    ]:
        assert _literal_problem("MoveJ", port, value, typ)
    assert _literal_problem("CaptureFrame", "type", "unsupported", "string")


def test_views_enforce_node_edge_and_entry_tree_contracts(monkeypatch):
    from rdflib import Graph, OWL, RDF, URIRef
    from domains.robotics import views

    graph = Graph()
    for item in (views.S.A, views.S.B):
        graph.add((item, RDF.type, OWL.NamedIndividual))
    graph.add((views.S.A, views.S.link, views.S.B))
    with pytest.raises(ValueError, match="关系规模"):
        views.relations(graph, max_edges=0)
    root = ET.Element("root")
    monkeypatch.setattr(views, "xml_from_graph", lambda _: root)
    with pytest.raises(ValueError, match="标识"):
        views.behavior_tree(graph)
    tree = ET.SubElement(root, "BehaviorTree", ID="main")
    with pytest.raises(ValueError, match="入口"):
        views.behavior_tree(graph)
    root.set("main_tree_to_execute", "main")
    for _ in range(3000):
        ET.SubElement(tree, "Sequence")
    with pytest.raises(ValueError, match="规模"):
        views.behavior_tree(graph)
    for i in range(3001):
        graph.add((URIRef(f"urn:skill:{i}"), RDF.type, views.S.SkillInvocation))
    monkeypatch.setattr(views, "xml_from_graph", lambda _: None)
    with pytest.raises(ValueError, match="规模"):
        views.behavior_tree(graph)


@pytest.mark.parametrize(
    "tag,port,value,code",
    [
        ("FrameTransform", "source", "different", "coordinate_frame"),
        ("FrameTransform", "source", "__UNRESOLVED_FRAME", "unresolved_parameter"),
        ("FrameTransform", "source", "left_robot", "coordinate_frame"),
        ("CaptureFrame", "type", "__UNRESOLVED_CHANNEL", "unresolved_parameter"),
        ("MoveL", "target", "{gripper_pos}", "pose_role"),
    ],
)
def test_invalid_pose_and_channel_reports_are_located(template, tag, port, value, code):
    def edit(root):
        node = sequence(root, "grasp").find(tag) if tag == "MoveL" else root.find(".//" + tag)
        node.set(port, value)

    assert code in check(template, edit)


def test_required_input_and_remapped_literal_type(template):
    def missing(root):
        root.find(".//FrameTransform").attrib.pop("pos_source")

    assert "missing_input" in check(template, missing)

    def bad_literal(root):
        root.find(".//SubTree[@ID='Perception']").set("threshold", "invalid")

    assert "literal" in check(template, bad_literal)


def test_consumer_handles_incomplete_task_context_and_only_ignores_unset_parameters(monkeypatch):
    from rdflib import Graph
    from domains.robotics import consumer, task_completion
    from tests.robotics_generation_support import task

    monkeypatch.setattr(task_completion, "inspect_gaps", lambda *a, **kw: {"configurations": []})
    monkeypatch.setattr(consumer, "graph_validation", lambda graph: (True, None, None))
    monkeypatch.setattr(consumer, "xml_from_graph", lambda graph: {}["missing"])
    with pytest.raises(ValueError, match="执行结构不完整"):
        consumer.validate_graph(Graph(), task=task())
    for name in ("xml_from_graph", "node_models_from_graph", "configuration_paths"):
        monkeypatch.setattr(consumer, name, lambda graph: None)
    monkeypatch.setattr(
        consumer, "validate_tree", lambda *a, **kw: [{"code": "unresolved_parameter"}, {"code": "missing_model"}]
    )
    with pytest.raises(ValueError, match="missing_model") as caught:
        consumer.validate_graph(Graph())
    assert "unresolved_parameter" not in str(caught.value)
