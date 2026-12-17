"""Load and revalidate a self-contained OWL snapshot — DR-142 / DR-147 / DR-174 / DR-175.

Publication validity does not confirm business mappings or execution readiness.
"""
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from xml.sax import SAXException

from rdflib import Graph, RDF
from rdflib.compare import to_isomorphic
from rdflib.exceptions import Error as RDFError

from . import artifact_contract
from .artifact_contract import ARTIFACT_CONTRACT, VALIDATION_SHAPES_SHA256, CONDITIONS, graph_validation
from ._validation_cache import ContentCache
from .graph import S, ONTOLOGY, value
from .semantics import xml_from_graph, node_models_from_graph, configuration_paths
from .validator import validate_tree


_VALIDATED = ContentCache(max_entries=128, max_bytes=64 * 1024 * 1024)


def check_mode(graph, mode):
    from .evidence import policy
    policy(graph)  # DR-143: an unknown policy cannot silently use the legacy gate.
    if mode not in ("real", "demo"):
        raise ValueError("mode 必须为 real 或 demo。")
    kinds = list(graph.objects(ONTOLOGY, S.datasetKind))
    if len(kinds) > 1 or (kinds and str(kinds[0]) not in ("real", "demo")):
        raise ValueError("datasetKind 必须为唯一的 real 或 demo 标记。")
    demo = bool(kinds and str(kinds[0]) == "demo")
    simulated = any(str(item) == "simulated" for item in graph.objects(None, S.confirmationStatus))
    if mode == "real" and (demo or simulated):
        raise ValueError("真实模式不能使用演示图谱或模拟状态。")
    if mode == "demo" and not demo:
        raise ValueError("演示模式只能使用明确标记 datasetKind=demo 的独立图谱。")


class GraphValidationError(ValueError):
    """Keep the original diagnostic and structured evidence for trusted callers."""
    def __init__(self, detail, graph, report):
        super().__init__(str(detail))
        self.graph = graph
        self.report = report


def _configuration_focus(graph, task, mode):
    from .task_completion import inspect_gaps
    from .task_model import validate_task
    task = validate_task(task)
    rows = inspect_gaps(graph, task, mode=mode)['configurations']
    if len(rows) != 2:
        return None
    from rdflib import URIRef
    focus = {kind: set() for kind in ('PerceptionProfile', 'PlacementProfile', 'JointConfiguration', 'CartesianPose')}
    for row in rows:
        focus[row['target_kind']].add(URIRef(row['profile_iri']))
    for profile in focus['PerceptionProfile']:
        focus['JointConfiguration'].update(graph.objects(profile, S.hasCaptureJoints))
    for profile in focus['PlacementProfile']:
        focus['CartesianPose'].update(graph.objects(profile, S.hasTargetPose))
    return focus


def validate_graph(graph, *, mode="real", task=None):
    """Validate graph semantics before it becomes a consumable artifact."""
    check_mode(graph, mode)
    focus = _configuration_focus(graph, task, mode) if task is not None else None
    conforms, report, detail = (graph_validation(graph, configuration_focus=focus)
                               if focus is not None else graph_validation(graph))
    if not conforms:
        raise GraphValidationError(detail, graph, report)
    try:
        template = xml_from_graph(graph)
        models = node_models_from_graph(graph)
        paths = configuration_paths(graph)
        errors = validate_tree(template, models, baseline=template, config_paths=paths)
    except (RDFError, KeyError, TypeError, IndexError) as exc:
        raise ValueError(f"本体执行结构不完整：{exc}") from exc
    # An unresolved authoring value is not permission to generate a strict candidate.
    errors = [error for error in errors if error["code"] != "unresolved_parameter"]
    if errors:
        raise ValueError(f"本体执行结构或数据流不兼容：{errors}")
    counts = {cls: len(set(graph.subjects(RDF.type, S[cls]))) for cls in
              ("AtomicSkill", "CompositeSkill", "SkillInvocation", "SkillParameter",
               "DataReference", "ParameterBinding", "ImplementationConfiguration")}
    validation = {
        "source_sha256": value(graph, S.BehaviorTree_Source, "sha256"),
        "models_sha256": value(graph, S.NodeModels_Source, "sha256"),
        "ontology_counts": counts, "shacl_conforms": True,
        "source_xml_required": False, "external_artifacts_required": False,
        "artifact_contract": ARTIFACT_CONTRACT,
        "validation_shapes_sha256": VALIDATION_SHAPES_SHA256,
        "condition_contracts_checked": len(CONDITIONS),
        "execution_readiness": "not_verified",
        "reasoner": {"status": "not_verified_for_current_ontology",
                     "message": "未执行 OWL 推理，不读取相邻的推理报告。"},
    }
    if focus is not None:
        validation['validation_scope'] = {'kind': 'task_configuration',
            'configuration_nodes': {kind: sorted(map(str, nodes)) for kind, nodes in focus.items()}}
    return validation, report


def load_ontology(path, *, mode="real", task=None):
    """Read one immutable byte snapshot; never resolve source XML or sidecars."""
    path = Path(path)
    if path.suffix.lower() != ".owl":
        raise ValueError("本体输入只接受自包含的 .owl 文件（UTF-8 RDF/XML）。")
    return load_ontology_bytes(path.read_bytes(), mode=mode, task=task)


def load_ontology_bytes(content, *, mode="real", task=None):
    """Validate explicit bytes without requiring a published asset or mutable path (DR-142)."""
    if not isinstance(content, bytes) or not content:
        raise ValueError("本体输入必须为非空 bytes。")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("本体必须使用 UTF-8 编码。") from exc
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("本体 RDF/XML 不能包含 DTD 或实体声明。")
    try:
        graph = Graph().parse(data=text, format="xml")
    except (SAXException, RDFError) as exc:
        raise ValueError(f"无法解析本体 RDF/XML：{exc}") from exc
    sha = hashlib.sha256(content).hexdigest()
    # 同样的字节、模式和任务范围得到同样的校验结论:只缓存通过的结果,图每次重新解析(调用方可能修改它)。
    key = (sha, mode, json.dumps(task, sort_keys=True, ensure_ascii=False, default=repr), VALIDATION_SHAPES_SHA256,
           validate_graph, graph_validation, artifact_contract.validate, validate_tree)
    try:
        cached = _VALIDATED.get(key)
    except TypeError:
        key = cached = None  # 非法的 mode 等不可哈希输入:交给下面的校验按原样报错。
    if cached is None:
        validation, report = validate_graph(graph, mode=mode, task=task)
        validation["ontology_sha256"] = sha
        cached = (validation, to_isomorphic(graph).graph_digest(), report.serialize(format="turtle"))
        if key is not None:
            _VALIDATED.put(key, cached, len(content) + len(cached[2]))
    context = {"graph": graph, "graph_digest": cached[1],
            "validation": deepcopy(cached[0]), "shacl_report": cached[2]}
    if 'validation_scope' in context["validation"]:
        context['task_scope'] = deepcopy(task)
    return context
