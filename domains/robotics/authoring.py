"""Typed edits over the authoritative RDF graph — DR-141 / DR-142 / DR-143.

Projection is for display only. Writes use a bounded allowlist and preserve all
unrelated RDF statements, including unknown vocabulary and blank nodes.
"""
from copy import deepcopy
import json
import math
import re
from urllib.parse import urlsplit
import uuid

from rdflib import Literal, OWL, RDF, RDFS, URIRef, XSD

from .graph import S, individual
from .xml_text import invalid_xml_text

EDITABLE = {'Workpiece', 'PartType', 'Workstation', 'Carrier', 'PlacementSlot',
            'PerceptionProfile', 'PlacementProfile', 'JointConfiguration', 'CartesianPose'}
FIELDS = {'label', 'alias'}
TYPE_FIELDS = {'PerceptionProfile': {'objectName', 'modelName', 'threshold', 'exposureTime'},
               'JointConfiguration': {'rawValue', 'angleUnit'},
               'CartesianPose': {'rawValue', 'lengthUnit', 'angleUnit'}}
RELATIONS = {
    'hasPartType': ('Workpiece', 'PartType', 1), 'hasCarrier': ('Workstation', 'Carrier', None),
    'hasSlot': ('Carrier', 'PlacementSlot', None), 'hasPerceptionProfile': ('PartType', 'PerceptionProfile', 1),
    'hasPlacementProfile': ('PlacementSlot', 'PlacementProfile', 1),
    'hasCaptureJoints': ('PerceptionProfile', 'JointConfiguration', 1),
    'hasTargetPose': ('PlacementProfile', 'CartesianPose', 1),
    'expressedInFrame': ('CartesianPose', 'CoordinateFrame', 1),
}


# RFC 3986 的保留/非保留字符、百分号，以及 U+00A0 以上的非 ASCII 字符（中文名等）。
_IRI_CHARS = re.compile("[A-Za-z0-9\\-._~:/?#\\[\\]@!$&'()*+,;=%\u00a0-\ud7ff\uf900-\ufdcf\ufdf0-\uffef\U00010000-\U000effff]+")


REVIEWED = ('confirmed', 'simulated')


def text(value, name, limit=4096):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f'{name} 必须为非空且长度合理的文字。')
    if invalid_xml_text(value):
        raise ValueError(f'{name} 含无法写入 XML 的控制字符。')
    return value


def iri(value):
    text(value, 'IRI', 2048)
    parsed = urlsplit(value)
    if parsed.scheme not in ('http', 'https', 'urn') or not parsed.path and not parsed.netloc or any(c.isspace() for c in value):
        raise ValueError('需要完整、合法的 http/https/urn IRI。')
    # rdflib 无法序列化含 <>"{}|\^` 或控制字符的 IRI;在录入时就拒绝,避免之后比较/导出/发布时才失败。
    if not _IRI_CHARS.fullmatch(value):
        raise ValueError('IRI 含有不允许的字符（如空格、引号、花括号或尖括号），请改用字母、数字和常见符号。')
    return URIRef(value)


def kind(graph, entity):
    kinds = [name for name in EDITABLE if (entity, RDF.type, S[name]) in graph]
    protected = ('AtomicSkill','CompositeSkill','TaskProcedure','SkillInvocation','SkillParameter',
                 'ParameterBinding','PortContract','DataReference','SkillCondition','SkillImplementation',
                 'ImplementationConfiguration','SourceDocument')
    if len(kinds) != 1 or (entity, RDF.type, OWL.Class) in graph or any((entity,RDF.type,S[t]) in graph for t in protected):
        raise ValueError('对象不存在、类型不明确或不属于可编辑业务对象。')
    return kinds[0]


def field_predicate(name):
    return RDFS.label if name == 'label' else S[name]


def validate_value(entity_kind, name, value):
    if name not in FIELDS | TYPE_FIELDS.get(entity_kind, set()):
        raise ValueError('此字段只读或不适用于该对象。')
    if value is None:
        if name == 'label': raise ValueError('名称不能清空。')
        return
    text(value, name)
    if name in ('threshold', 'exposureTime'):
        try: number = float(value)
        except ValueError as exc: raise ValueError('参数必须为有限数字。') from exc
        if not math.isfinite(number) or (name == 'threshold' and not 0 <= number <= 1) or (name == 'exposureTime' and number <= 0):
            raise ValueError('阈值或曝光时间超出允许范围。')
    if name == 'rawValue':
        try: vector = json.loads(value)
        except ValueError as exc: raise ValueError('位姿/关节配置必须为数值数组。') from exc
        size = 6 if entity_kind == 'JointConfiguration' else 7
        try:
            valid = isinstance(vector,list) and len(vector) == size and all(
                type(x) in (int,float) and math.isfinite(x) for x in vector)
        except OverflowError:
            valid = False
        if not valid: raise ValueError('位姿/关节配置维数或数值不合法。')
    if name == 'lengthUnit' and value not in ('m', 'mm') or name == 'angleUnit' and value not in ('rad', 'deg'):
        raise ValueError('不支持的单位；未知单位请留空。')


def provenance(graph, entity, field, basis):
    record = URIRef('urn:datamind:knowledge-change:' + uuid.uuid4().hex)
    graph.add((record, RDF.type, S.KnowledgeChange))
    # Literal identity preserves history even when an unreferenced object is removed.
    for prop, value in [('entityIRI', str(entity)), ('field', field), ('basis', basis)]:
        graph.add((record, S[prop], Literal(value, datatype=XSD.string)))


def _apply(graph, operation):
    if not isinstance(operation, dict): raise ValueError('操作必须为对象。')
    verb = operation.get('op')
    fields = {'create_entity': {'entity_type', 'label'}, 'set_field': {'field', 'value'},
              'set_relation': {'relation', 'targets'}, 'delete_entity': set()}
    if verb not in fields or set(operation) != {'op', 'iri', 'basis'} | fields[verb]:
        raise ValueError('未知操作或字段；不能提交任意 RDF。')
    subject = iri(operation['iri'])
    basis = text(operation['basis'], 'basis')
    if verb == 'create_entity':
        entity_kind = operation['entity_type']
        if not isinstance(entity_kind, str) or entity_kind not in EDITABLE:
            raise ValueError('该类型不能由知识表单创建。')
        if any(graph.triples((subject, None, None))) or any(graph.triples((None, None, subject))):
            raise ValueError('IRI 已存在，不能覆盖或猜测身份。')
        individual(graph, subject, entity_kind, text(operation['label'], 'label'), 'user_declared')
        provenance(graph, subject, 'create', basis)
        return
    entity_kind = kind(graph, subject)
    if verb == 'set_field':
        name, value = operation['field'], operation['value']
        if not isinstance(name, str): raise ValueError('字段名必须为文字。')
        validate_value(entity_kind, name, value)
        predicate = field_predicate(name)
        graph.remove((subject, predicate, None))
        if value is not None:
            graph.add((subject, predicate, Literal(value, lang='zh') if name == 'label' else Literal(value, datatype=XSD.string)))
    elif verb == 'set_relation':
        name, targets = operation['relation'], operation['targets']
        if not isinstance(name, str) or name not in RELATIONS: raise ValueError('关系只读或未知。')
        source_kind, target_kind, maximum = RELATIONS[name]
        if entity_kind != source_kind or not isinstance(targets, list) or len(targets) > 128:
            raise ValueError('关系来源类型或目标集合不合法。')
        resolved = [iri(target) for target in targets]
        if len(set(resolved)) != len(resolved) or maximum is not None and len(resolved) > maximum:
            raise ValueError('关系目标重复或超过允许数量。')
        if any((target, RDF.type, S[target_kind]) not in graph for target in resolved):
            raise ValueError('关系目标不存在或类型错误。')
        graph.remove((subject, S[name], None))
        for target in resolved: graph.add((subject, S[name], target))
    else:
        name = 'delete'
        if any(graph.triples((None, None, subject))): raise ValueError('请先显式处理引用关系。')
        graph.remove((subject, None, None))
    # Confirmation does not survive an edit of that object's declared knowledge.
    # 演示模式的 simulated 与真实模式的 confirmed 同样作废。
    if verb != 'delete_entity':
        review = Literal('needs_review', datatype=XSD.string)
        if str(graph.value(subject, S.confirmationStatus)) in REVIEWED:
            graph.set((subject, S.confirmationStatus, review))
        if entity_kind in ('JointConfiguration', 'CartesianPose') and name not in FIELDS:
            # 位姿/关节值变了,引用它的上层配置也要重新确认;放在这里让每条编辑路径都生效。
            graph.set((subject, S.confirmationStatus, review))
            for relation in ('hasCaptureJoints', 'hasTargetPose'):
                for parent in list(graph.subjects(S[relation], subject)):
                    graph.set((parent, S.confirmationStatus, review))
    provenance(graph, subject, name, basis)


def apply_operations(graph, operations):
    if not isinstance(operations, list) or not 1 <= len(operations) <= 256:
        raise ValueError('一次提交需要 1～256 项受控操作。')
    result = deepcopy(graph)
    for operation in operations: _apply(result, operation)
    return result


def inspect_knowledge(graph):
    entities, issues, names = [], [], {}
    for entity in sorted({s for name in EDITABLE for s in graph.subjects(RDF.type, S[name])}, key=str):
        entity_kind = kind(graph, entity)
        label = str(graph.value(entity, RDFS.label) or '')
        names.setdefault(label, []).append(str(entity))
        fields = {name: [str(x) for x in graph.objects(entity, field_predicate(name))]
                  for name in sorted(FIELDS | TYPE_FIELDS.get(entity_kind, set()))}
        relations = {name: [str(x) for x in graph.objects(entity, S[name])]
                     for name, (source_kind, _, _) in RELATIONS.items() if source_kind == entity_kind}
        entities.append({'iri': str(entity), 'entity_type': entity_kind, 'label': label, 'fields': fields,
                         'relations': relations, 'confirmation_status': str(graph.value(entity, S.confirmationStatus) or 'unknown')})
        required = TYPE_FIELDS.get(entity_kind, set()) | set(relations)
        for name in sorted(required):
            if not list(graph.objects(entity, S[name])):
                issues.append({'code': 'unknown_value', 'iri': str(entity), 'field': name, 'message': '尚未登记，请补充有依据的信息。'})
    for label, identities in names.items():
        if label and len(identities) > 1: issues.append({'code': 'ambiguous_label', 'label': label, 'entities': identities})
    changes = [{'iri': str(graph.value(item, S.entityIRI)), 'field': str(graph.value(item, S.field)),
                'basis': str(graph.value(item, S.basis))} for item in sorted(graph.subjects(RDF.type, S.KnowledgeChange), key=str)]
    # DR-145: selectors need immutable reference identities, not editable skill templates.
    references = [{'iri': str(entity), 'entity_type': name,
                   'label': str(graph.value(entity, RDFS.label) or entity)}
                  for name in ('SkillImplementation', 'CoordinateFrame')
                  for entity in sorted(set(graph.subjects(RDF.type, S[name])), key=str)]
    return {'entities': entities, 'references': references, 'provenance': changes, 'issues': issues, 'execution_readiness': 'not_verified',
            'schema': {'editable_types': sorted(EDITABLE), 'fields': {k: sorted(v | FIELDS) for k, v in TYPE_FIELDS.items()},
                       'relations': {k: {'source_type': a, 'target_type': b, 'max_count': n} for k, (a,b,n) in RELATIONS.items()}}}
