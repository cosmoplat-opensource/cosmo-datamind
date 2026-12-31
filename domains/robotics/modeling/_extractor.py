"""Deterministic XML rules adapted from the robotics source project; no model or persistence — DR-152."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .evidence import model_summary
from ._schema import matches_domain


MAPPING_FILE = Path(__file__).resolve().parent / 'data' / 'xml_mapping.json'
VARIABLE = re.compile(r'\{([A-Za-z_][A-Za-z0-9_]*)\}\Z')
IGNORED_NODES = {'comment()', 'processing-instruction()', ET.Comment, ET.ProcessingInstruction}
OPTIONAL_ROLES = {
    'classes': {'perception_profile', 'part_type'},
    'object_properties': {'perception_profile'},
    'data_properties': {'declared_default', 'default_present', 'raw_value', 'node_kind', 'source_model_xml',
                        'object_name', 'model_name', 'threshold', 'exposure_time'},
}
PERCEPTION_FIELDS = {'object_name': 'object_name', 'model_name': 'model_name',
                     'threshold': 'threshold', 'exposure_time': 'exposure_time'}


def _identifier(prefix, *parts):
    raw = '_'.join([prefix, *map(str, parts)])
    safe = re.sub(r'[^A-Za-z0-9_]', '_', raw)
    if safe != raw or len(safe) > 140:
        safe = safe[:140]+'_'+hashlib.sha256(raw.encode()).hexdigest()[:12]
    return safe


def _xml_roots(evidence):
    summary = model_summary(evidence)
    facts = {row['id']: row['facts'] for row in summary['facts']}
    roots, sources = [], {}
    for document in summary['trees']:
        nodes = []
        for ref, parent in document['nodes']:
            fact = facts[ref]
            tag = {'comment()': ET.Comment, 'processing-instruction()': ET.ProcessingInstruction}.get(fact['tag'], fact['tag'])
            # DR-152: JSON object ordering is not XML semantics; canonicalize after any restart.
            node = ET.Element(tag, dict(sorted(fact['attributes'].items())))
            node.text = fact.get('text')
            node.tail = fact.get('tail')
            nodes.append(node)
            sources[node] = ref
            if parent < 0:
                roots.append(node)
            else:
                nodes[parent].append(node)
    return roots, sources


class ExtractionError(ValueError):
    def __init__(self, message, source_refs):
        super().__init__(message)
        self.source_refs = list(dict.fromkeys(source_refs))


def _ports(model, source):
    ports = {}
    for port in model:
        if port.tag in IGNORED_NODES:
            continue
        name = port.get('name')
        if port.tag not in ('input_port', 'output_port') or not name or name in ports:
            raise ExtractionError(f'接口 {model.get("ID")} 含不支持、缺名或重复端口。', [source[port]])
        ports[name] = (port.tag.removesuffix('_port'), port)
    return ports


def _model_xml(model):
    snapshot = ET.Element(model.tag, model.attrib)
    snapshot.text = model.text
    snapshot.extend(model)
    return ET.tostring(snapshot, encoding='unicode')


def _load_mapping():
    """读取角色到术语标识的映射,返回 (映射, 文件摘要)。"""
    raw = MAPPING_FILE.read_bytes()
    mapping = json.loads(raw.decode('utf-8'))
    if not isinstance(mapping, dict) or set(mapping) != {'classes', 'object_properties', 'data_properties'}:
        raise ValueError('XML 映射须且仅须包含 classes、object_properties、data_properties 三组。')
    for roles in mapping.values():
        if not isinstance(roles, dict):
            raise ValueError('XML 映射只接受类型、关系、属性的角色到标识映射。')
        if any(not isinstance(value, str) for value in roles.values()):
            raise ValueError('XML 映射目标必须是术语标识字符串。')
    return mapping, hashlib.sha256(raw).hexdigest()


def _parameters(node):
    return [(key, raw) for key, raw in node.attrib.items() if key not in ('ID', 'name')]


def _call_tag(node):
    return node.get('ID') if node.tag == 'SubTree' else node.tag


class _Flow:
    """从 XML 读出的流程结构:流程、调用、接口声明,以及每个接口参数的读写方向。"""

    def __init__(self, evidence, include_unused):
        self.roots, self.source = _xml_roots(evidence)
        self.trees = {}
        self.models, self.ports = {}, {}
        self.callers = defaultdict(list)          # 子树 → 调用它的节点
        self.directions = {}                      # 名称 → {参数: input / output}
        self.inferred_interfaces = []
        model_groups = self._read_documents()
        self.calls = [(name, index, node) for name, tree in self.trees.items()
                      for index, node in enumerate((n for n in tree.find('Sequence') if n.tag not in IGNORED_NODES), 1)]
        self._link_subtrees()
        self._merge_declarations(model_groups)
        self.active = {node.tag for _, _, node in self.calls if node.tag != 'SubTree'}
        self.builtin_nodes = [node for _, _, node in self.calls
                              if node.tag == 'SetBlackboard' and node.tag not in self.models]
        unused = {name for name in self.models if self.models[name].tag != 'SubTree'} if include_unused else set()
        self.atomic_names = self.active | unused
        self._declare_atomic_directions()
        self._visiting = set()
        for name in self.trees:
            self._infer_interface(name)

    def fail(self, message, *nodes):
        raise ExtractionError(message, [self.source[node] for node in nodes])

    def refs(self, nodes):
        return sorted({self.source[node] for node in nodes})

    def _read_documents(self):
        model_groups = defaultdict(list)
        for root in self.roots:
            for tree in root.findall('BehaviorTree'):
                self._read_tree(tree)
            priority = int(not root.findall('BehaviorTree'))
            for model in root.findall('TreeNodesModel/*'):
                if model.tag in IGNORED_NODES:
                    continue
                if model.tag not in ('Action', 'Condition', 'SubTree') or not model.get('ID'):
                    self.fail('仅支持具名 Action、Condition、SubTree 接口。', model)
                model_groups[model.get('ID')].append((priority, model))
        if not self.trees:
            self.fail('XML 中未找到 BehaviorTree 流程，无法构建实例图谱。', *self.roots)
        return model_groups

    def _read_tree(self, tree):
        name = tree.get('ID')
        if not name or name in self.trees:
            self.fail('BehaviorTree 标识缺失或重复，无法确定调用身份。', tree)
        children = [node for node in tree if node.tag not in IGNORED_NODES]
        if len(children) != 1 or children[0].tag != 'Sequence':
            self.fail(f'流程 {name} 仅支持单层 Sequence，其他控制结构尚未实现。', tree)
        for node in children[0]:
            if node.tag not in IGNORED_NODES and len(node):
                self.fail(f'流程 {name} 不支持嵌套控制或带子节点的调用。', node)
        self.trees[name] = tree

    def _link_subtrees(self):
        for _tree_id, _index, node in self.calls:
            if node.tag == 'SubTree':
                target = node.get('ID')
                if target not in self.trees:
                    self.fail(f'SubTree 引用了不存在的流程 {target}。', node)
                self.callers[target].append(node)

    def _merge_declarations(self, model_groups):
        """同名接口可在多个文件里声明;独立的模型文件优先,其余声明须与它一致。"""
        for name, declarations in model_groups.items():
            declarations.sort(key=lambda item: item[0], reverse=True)
            model = declarations[0][1]
            contract = _ports(model, self.source)
            for _, other in declarations[1:]:
                self._check_same_contract(name, model, contract, other)
            self.models[name], self.ports[name] = model, contract

    def _check_same_contract(self, name, model, contract, other):
        alternative = _ports(other, self.source)
        if model.tag != other.tag or set(contract) != set(alternative):
            self.fail(f'节点 {name} 的接口声明互相冲突。', model, other)
        for key, (direction, port) in contract.items():
            other_direction, other_port = alternative[key]
            if (direction != other_direction or port.get('type') and other_port.get('type')
                    and port.get('type') != other_port.get('type')):
                self.fail(f'节点 {name}.{key} 的方向或类型声明冲突。', port, other_port)

    def _declare_atomic_directions(self):
        for name in sorted(self.atomic_names):
            if name == 'SetBlackboard' and name not in self.models:
                self.directions[name] = {'value': 'input', 'output_key': 'input'}
            elif name not in self.models:
                self.fail(f'节点 {name} 缺少接口声明，不能猜测参数方向。',
                          *[n for _, _, n in self.calls if n.tag == name])
            elif self.models[name].tag == 'SubTree':
                self.fail(f'节点 {name} 的调用种类与 SubTree 接口不一致。', self.models[name])
            else:
                self.directions[name] = {key: value[0] for key, value in self.ports[name].items()}

    def _infer_interface(self, tree_id):
        """按内部的先读后写顺序确定子树每个公开参数的方向;有声明时须与声明一致。"""
        if tree_id in self.directions:
            return self.directions[tree_id]
        if tree_id in self._visiting:
            self.fail('SubTree 调用存在循环，无法静态确定接口。', *self.callers[tree_id])
        self._visiting.add(tree_id)
        events = self._variable_events(tree_id)
        public = set().union(*(set(node.attrib)-{'ID', 'name'} for node in self.callers.get(tree_id, [])))
        is_declared = tree_id in self.models and self.models[tree_id].tag == 'SubTree'
        declared = self.ports.get(tree_id, {}) if is_declared else {}
        if declared and not public <= set(declared):
            self.fail(f'子树 {tree_id} 的调用包含未声明的公开参数。', *self.callers[tree_id])
        interface = {key: self._direction(tree_id, key, events[key], declared)
                     for key in (list(declared) if declared else sorted(public))}
        self.directions[tree_id] = interface
        self._visiting.remove(tree_id)
        if tree_id in self.callers:
            self.inferred_interfaces.append({'tree_id': tree_id, 'declared': bool(declared),
                                             'parameters': dict(interface)})
        return interface

    def _variable_events(self, tree_id):
        """流程内各变量被读、被写的位置:变量 → [(步骤, 方向, 节点)]。"""
        events = defaultdict(list)
        for name, index, node in self.calls:
            if name != tree_id:
                continue
            tag = _call_tag(node)
            current = self._infer_interface(tag) if node.tag == 'SubTree' else self.directions[tag]
            for key, raw in _parameters(node):
                if key not in current:
                    self.fail(f'{tree_id}/{index}.{key} 没有已声明或可推导的参数方向。', node)
                match = VARIABLE.fullmatch(raw)
                if match:
                    events[match.group(1)].append((index, current[key], node))
            if tag == 'SetBlackboard':
                key = node.get('output_key')
                if not key or VARIABLE.fullmatch(key):
                    self.fail('SetBlackboard 的动态或空目标键暂不支持静态抽取。', node)
                events[key].append((index, 'output', node))
        return events

    def _direction(self, tree_id, key, events, declared):
        tree = self.trees[tree_id]
        writes = [index for index, direction, _ in events if direction == 'output']
        reads = [index for index, direction, _ in events if direction == 'input']
        read_first = bool(reads and (not writes or min(reads) <= min(writes)))
        if read_first and writes:
            self.fail(f'子树 {tree_id}.{key} 需要双向读写接口，当前规则尚不支持。', tree)
        inferred = 'input' if read_first else 'output' if writes else None
        if declared:
            direction = declared[key][0]
            if inferred and direction != inferred:
                self.fail(f'子树 {tree_id}.{key} 的声明方向与内部读写冲突。', declared[key][1], tree)
            return direction
        if not inferred:
            self.fail(f'子树 {tree_id}.{key} 缺少内部读写依据，不能猜测方向。', tree)
        return inferred


class _Builder:
    """按映射把流程结构写成实例、对象关系和属性值;映射里没有选入的角色只记入报告,不补造。"""

    def __init__(self, tbox, evidence, include_unused):
        self.tbox, self.evidence, self.include_unused = tbox, evidence, include_unused
        self.mapping, digest = _load_mapping()
        self.selected = {kind: {row['id'] for row in tbox[kind]} for kind in self.mapping}
        self.data_terms = {row['id']: row for row in tbox['data_properties']}
        self.missing = [{'kind': kind, 'role': role, 'term_id': term}
                        for kind, roles in self.mapping.items() for role, term in roles.items()
                        if term not in self.selected[kind] and role not in OPTIONAL_ROLES.get(kind, set())]
        self.missing_roles = {(row['kind'], row['role']) for row in self.missing}
        self.flow = _Flow(evidence, include_unused)
        self.report = {
            'method': 'xml_rules', 'include_unused': include_unused, 'missing_terms': self.missing,
            'mapping_sha256': digest,
            'selected_unmapped_terms': {kind: sorted(self.selected[kind]-set(self.mapping[kind].values()))
                                        for kind in self.mapping},
            'omitted_information': [], 'skipped_instances': [], 'skipped_assertions': [],
            'inferred_interfaces': self.flow.inferred_interfaces, 'source_coverage': {}}
        self.result = {'reply': '', 'individuals': [], 'object_assertions': [], 'data_assertions': [],
                       'clarifications': []}
        self.made, self.role_counts = {}, Counter()
        self.seen_objects, self.seen_values = {}, {}
        self.origins, self.collided = {}, set()
        self.sites, self.bindings = [], []

    def build(self):
        self._add_atomic_skills()
        for name, tree in self.flow.trees.items():
            self._add_tree(name, tree)
        for name, index, node in self.flow.calls:
            self._add_call(name, index, node)
        self._report_coverage()
        self._report_properties()
        self._explain()
        return self.result, self.report

    # ── 标识与术语 ──────────────────────────────────────────────────
    def make_id(self, prefix, *parts):
        """拼接可能让不同原始名得到同一标识；记录原始组成以发现冲突，不静默合并。"""
        value = _identifier(prefix, *parts)
        raw = (prefix, *map(str, parts))
        if self.origins.setdefault(value, raw) != raw:
            self.collided.add(value)
        return value

    def skill(self, name):
        return self.make_id('skill', name)

    def owner(self, name):
        return self.skill(name) if name in self.flow.callers else self.make_id('procedure', name)

    def parameter(self, name, key):
        return self.make_id('parameter', self.skill(name), key)

    def reference(self, name, key):
        return self.make_id('data', name, key)

    def _term(self, kind, role):
        identifier = self.mapping[kind].get(role)
        if identifier is None and (kind, role) not in self.missing_roles:
            self.missing_roles.add((kind, role))
            self.missing.append({'kind': kind, 'role': role, 'term_id': None})
        return identifier if identifier in self.selected[kind] else None

    def _selected(self, kind, role):
        return self.mapping[kind].get(role) in self.selected[kind]

    # ── 写入 ────────────────────────────────────────────────────────
    def add(self, identifier, role, label, *nodes):
        refs = self.flow.refs
        if identifier in self.collided:
            self.flow.fail(f'XML 名称拼接后的实例标识 {identifier} 与其他对象冲突，请重命名节点或端口。', *nodes)
        cls = self._term('classes', role)
        if cls is None:
            self.report['skipped_instances'].append({'id': identifier, 'role': role, 'source_refs': refs(nodes)})
        elif identifier in self.made:
            row = self.made[identifier]
            if row['class_ids'] != [cls]:
                self.flow.fail('XML 节点身份冲突，无法复用同一实例标识。', *nodes)
            row['source_refs'] = sorted(set(row['source_refs']) | set(refs(nodes)))
        else:
            row = {'id': identifier, 'label': label, 'class_ids': [cls], 'source_refs': refs(nodes)}
            self.result['individuals'].append(row)
            self.made[identifier] = row
            self.role_counts[role] += 1
        return identifier

    def link(self, subject, role, obj, *nodes):
        kind = 'object_properties'
        prop = self._term(kind, role)
        if prop is None or subject not in self.made or obj not in self.made:
            self._skip(subject, role, kind, obj, nodes, '未选入映射术语或关联实例未创建。')
            return
        self._assert('object_assertions', self.seen_objects, subject, prop, 'object', obj, nodes)

    def literal(self, subject, role, value, *nodes):
        kind = 'data_properties'
        prop = self._term(kind, role)
        if prop is None or subject not in self.made:
            self._skip(subject, role, kind, value, nodes, '未选入映射术语或关联实例未创建。')
            return
        term = self.data_terms[prop]
        if not matches_domain(self.tbox, self.made[subject]['class_ids'],
                              term['domain_ids'] or term.get('class_ids', [])):
            self._skip(subject, role, kind, value, nodes,
                       '主体类型不属于所选属性的适用类别（domain_ids/class_ids）；未越界挂载。')
            return
        self._assert('data_assertions', self.seen_values, subject, prop, 'value', value, nodes)

    def optional_literal(self, subject, role, value, *nodes):
        if self._selected('data_properties', role):
            self.literal(subject, role, value, *nodes)

    def _skip(self, subject, role, kind, value, nodes, reason):
        self.report['skipped_assertions'].append({
            'subject': subject, 'role': role, 'kind': kind, 'value': value,
            'source_refs': self.flow.refs(nodes), 'reason': reason})

    def _assert(self, group, seen, subject, prop, field, value, nodes):
        identity = (subject, prop, type(value), value)
        refs = self.flow.refs(nodes)
        if identity in seen:
            seen[identity]['source_refs'] = sorted(set(seen[identity]['source_refs']) | set(refs))
            return
        seen[identity] = {'subject': subject, 'property': prop, field: value, 'source_refs': refs}
        self.result[group].append(seen[identity])

    def _omit(self, node, field, value, reason):
        self.report['omitted_information'].append({'source_ref': self.flow.source[node], 'field': field,
                                                   'value': value, 'reason': reason})

    # ── 技能、接口与流程 ────────────────────────────────────────────
    def _add_atomic_skills(self):
        flow = self.flow
        for name in sorted(flow.atomic_names):
            model = flow.models.get(name)
            nodes = flow.builtin_nodes if model is None else [model]
            self.add(self.skill(name), 'atomic_skill', name, *nodes)
            implementation = self.make_id('implementation', name)
            if model is not None:
                self.add(implementation, 'implementation', name+' 节点实现', model)
                self.link(self.skill(name), 'implementation', implementation, model)
                self.optional_literal(implementation, 'node_kind', model.tag, model)
                self.optional_literal(implementation, 'source_model_xml', _model_xml(model), *model.iter())
            for key, direction in flow.directions[name].items():
                sources = flow.builtin_nodes if model is None else [flow.ports[name][key][1]]
                self._add_parameter(name, implementation, key, direction, sources)

    def _add_parameter(self, name, implementation, key, direction, nodes):
        param = self.add(self.parameter(name, key), 'parameter', name+'.'+key, *nodes)
        self.link(self.skill(name), 'input_parameter' if direction == 'input' else 'output_parameter', param, *nodes)
        self.literal(param, 'parameter_name', key, *nodes)
        self.literal(param, 'parameter_direction', direction, *nodes)
        if key in self.flow.ports.get(name, {}):
            self._add_port(name, implementation, key, direction, param, self.flow.ports[name][key][1])

    def _add_port(self, name, implementation, key, direction, param, port):
        contract = self.add(self.make_id('port', name, key), 'port', name+'.'+key+' 端口', port)
        self.link(implementation, 'port_contract', contract, port)
        self.link(param, 'parameter_port', contract, port)
        self.literal(contract, 'parameter_name', key, port)
        self.literal(contract, 'parameter_direction', direction, port)
        if port.get('type') is not None:
            self.literal(contract, 'cpp_type', port.get('type'), port)
            self.literal(param, 'cpp_type', port.get('type'), port)
        for target in (contract, param):
            self.optional_literal(target, 'default_present', 'default' in port.attrib, port)
            if 'default' in port.attrib:
                self.optional_literal(target, 'declared_default', port.get('default'), port)
        written = {'name', 'type'}
        if self._selected('data_properties', 'declared_default'):
            written.add('default')
        extra = [(field, value) for field, value in port.attrib.items() if field not in written]
        if port.text and port.text.strip():
            extra.append(('text', port.text))
        for field, value in extra:
            self._omit(port, field, value, '映射未声明该接口元数据属性；原始证据保留。')

    def _parameter_sources(self, name, key):
        """子树参数的来源:有声明时取声明的端口,否则取传入该参数的调用。"""
        if key in self.flow.ports.get(name, {}):
            return [self.flow.ports[name][key][1]]
        return [node for node in self.flow.callers[name] if key in node.attrib]

    def _add_tree(self, name, tree):
        flow, is_subtree = self.flow, name in self.flow.callers
        self.add(self.owner(name), 'composite_skill' if is_subtree else 'procedure', name, tree)
        if is_subtree:
            implementation = self.add(self.make_id('subtree_implementation', name), 'implementation',
                                      name+' 子树实现', tree)
            self.link(self.owner(name), 'implementation', implementation, tree)
            self.optional_literal(implementation, 'node_kind', 'SubTree', *flow.callers[name])
            if name in flow.models and flow.models[name].tag == 'SubTree':
                model = flow.models[name]
                self.optional_literal(implementation, 'source_model_xml', _model_xml(model), *model.iter())
            for key, direction in flow.directions[name].items():
                self._add_parameter(name, implementation, key, direction, self._parameter_sources(name, key))
        keys = self._variables(name)
        if is_subtree:
            for key in flow.directions[name]:
                if not keys[key]:
                    keys[key].extend(self._parameter_sources(name, key))
        for key, nodes in sorted(keys.items()):
            data = self.add(self.reference(name, key), 'data_reference', name+'.'+key, *nodes)
            self.literal(data, 'data_scope', name, tree)
            self.literal(data, 'data_key', key, *nodes)
        if is_subtree:
            for key in flow.directions[name]:
                self.link(self.parameter(name, key), 'parameter_data', self.reference(name, key), *keys[key])

    def _variables(self, name):
        """流程内用到的变量及出现的位置。"""
        keys = defaultdict(list)
        for tree_id, _, node in self.flow.calls:
            if tree_id != name:
                continue
            for raw in node.attrib.values():
                match = VARIABLE.fullmatch(raw)
                if match:
                    keys[match.group(1)].append(node)
            if node.tag == 'SetBlackboard':
                keys[node.get('output_key')].append(node)
        return keys

    # ── 调用与参数绑定 ──────────────────────────────────────────────
    def _add_call(self, name, index, node):
        tag, model = _call_tag(node), self.flow.models.get(_call_tag(node))
        call = self.add(self.make_id('call', name, index), 'invocation',
                        f'{name}/{index} '+(node.get('name') or tag), node)
        self.link(self.owner(name), 'contains_step', call, node)
        self.link(call, 'invokes_skill', self.skill(tag), node)
        self.literal(call, 'step_index', index, node)
        if model is None:
            self.optional_literal(call, 'node_kind', node.tag, node)
        else:
            self.optional_literal(call, 'node_kind', model.tag, node, model)
        self.sites.append({'tree_id': name, 'step_index': index, 'source_ref': self.flow.source[node], 'id': call,
                           'emitted': call in self.made})
        if node.tag == 'SubTree' and set(PERCEPTION_FIELDS) <= set(node.attrib):
            self._add_perception_profile(name, index, node, tag)
        for key, raw in _parameters(node):
            self._add_binding(name, index, node, call, key, raw, self.flow.directions[tag][key])

    def _add_perception_profile(self, name, index, node, tag):
        if not self._selected('classes', 'perception_profile') or not any(
                self._selected('data_properties', role) for role in PERCEPTION_FIELDS.values()):
            return
        profile = self.add(self.make_id('perception_profile', name, index), 'perception_profile',
                           f'{name}/{index} '+tag+' 感知配置', node)
        object_name = node.get('object_name')
        if object_name and not VARIABLE.fullmatch(object_name) and self._selected('classes', 'part_type'):
            part = self.add(self.make_id('part_type', object_name), 'part_type', '识别对象类型 '+object_name, node)
            self.optional_literal(part, 'object_name', object_name, node)
            if self._selected('object_properties', 'perception_profile'):
                self.link(part, 'perception_profile', profile, node)
        for field, role in PERCEPTION_FIELDS.items():
            raw = node.get(field)
            if VARIABLE.fullmatch(raw):
                self._omit(node, field, raw, '感知配置参数引用变量，未将变量名猜作实际属性值。')
            else:
                self.optional_literal(profile, role, raw, node)

    def _add_binding(self, name, index, node, call, key, raw, direction):
        flow = self.flow
        binding = self.add(self.make_id('binding', name, index, key), 'binding', f'{name}/{index}.{key}', node)
        self.link(call, 'binding', binding, node)
        self.link(binding, 'parameter', self.parameter(_call_tag(node), key), node)
        self.literal(binding, 'binding_direction', direction, node)
        self.optional_literal(binding, 'raw_value', raw, node)
        match = VARIABLE.fullmatch(raw)
        if direction == 'output':
            if match is None:
                flow.fail(f'{name}/{index}.{key} 的输出不是静态数据引用。', node)
            self.link(binding, 'output_data_target', self.reference(name, match.group(1)), node)
        elif match:
            variable = match.group(1)
            if name in flow.callers and flow.directions[name].get(variable) == 'input':
                self.link(binding, 'input_parameter_source', self.parameter(name, variable), node)
            else:
                self.link(binding, 'input_data_source', self.reference(name, variable), node)
        else:
            self.literal(binding, 'literal_value', raw, node)
            if name in flow.callers:
                config = self.add(self.make_id('fixed', name), 'fixed_configuration', name+' 固定实现配置', node)
                self.link(self.make_id('subtree_implementation', name), 'fixed_configuration', config, node)
                self.link(config, 'fixed_binding', binding, node)
        self.bindings.append({'tree_id': name, 'step_index': index, 'parameter': key, 'direction': direction,
                              'raw_value': raw, 'source_ref': flow.source[node], 'id': binding,
                              'emitted': binding in self.made})

    # ── 报告 ────────────────────────────────────────────────────────
    def _report_coverage(self):
        flow, result, report = self.flow, self.result, self.report
        groups = ('individuals', 'object_assertions', 'data_assertions')
        used = {ref for group in groups for row in result[group] for ref in row['source_refs']}
        report['counts'] = {**{group: len(result[group]) for group in groups}, 'roles': dict(self.role_counts)}
        report['source_coverage'] = {
            'trees_total': len(flow.trees), 'calls_total': len(flow.calls),
            'calls_emitted': sum(row['emitted'] for row in self.sites), 'bindings_total': len(self.bindings),
            'bindings_emitted': sum(row['emitted'] for row in self.bindings),
            'call_sites': self.sites, 'binding_sites': self.bindings,
            'evidence_total': len(self.evidence), 'evidence_used': len(used),
            'unrepresented_evidence_refs': [row['id'] for row in self.evidence if row['id'] not in used],
            'declared_ports_total': sum(len(flow.ports.get(name, {})) for name in flow.atomic_names | set(flow.callers)),
            'declared_ports_emitted': self.role_counts['port']}
        report['excluded_model_ids'] = ([] if self.include_unused
                                        else sorted(set(flow.models)-flow.active-set(flow.callers)))

    def _report_properties(self):
        counts = Counter(row['property'] for row in self.result['data_assertions'])
        self.report['property_coverage'] = [
            {'id': row['id'], 'label': row['label'], 'assertions': counts[row['id']], 'domain_ids': row['domain_ids'],
             'class_ids': row.get('class_ids', []), 'reason': '' if counts[row['id']] else self._gap_reason(row)}
            for row in self.tbox['data_properties']]
        undeclared = [row['id'] for row in self.tbox['data_properties'] if not row['domain_ids']]
        self.report['tbox_warnings'] = [{
            'code': 'undeclared_data_property_domains', 'property_ids': undeclared,
            'message': f'{len(undeclared)} 个已选数据属性未声明 domain_ids；仅按 class_ids 筛选抽取主体，'
                       '保留上传骨架，不补写 OWL 定义域。'}] if undeclared else []

    def _gap_reason(self, row):
        domains = row['domain_ids'] or row.get('class_ids', [])
        if not any(matches_domain(self.tbox, item['class_ids'], domains) for item in self.made.values()):
            return '当前 XML 规则结果中没有该属性所属类别的实例；未据其他类别的值补造。'
        if row['id'] not in self.mapping['data_properties'].values():
            return '该已选属性尚未配置对应的 XML 语义抽取规则。'
        return '当前对应主体没有可按已配置规则抽取的声明值，未猜测或补造。'

    def _explain(self):
        """把省略、推导和未覆盖的内容写成给用户看的说明。"""
        result, report, notes = self.result, self.report, self.result['clarifications']
        skipped = len(report['skipped_instances']), len(report['skipped_assertions'])
        inferred = [row['tree_id'] for row in report['inferred_interfaces'] if not row['declared']]
        if self.flow.builtin_nodes:
            notes.append('SetBlackboard 按内建语义读取 value/output_key 两个输入参数；XML 未声明其端口、C++类型或实现，未补造。')
        if inferred:
            notes.append('以下子树公开接口由调用实参和内部读写确定：'+'、'.join(inferred)+'；未猜测未声明的数据类型。')
        if self.missing or any(skipped):
            notes.append(f'部分角色未选入或属性归属不匹配；略过 {skipped[0]} 项实例、{skipped[1]} 项断言，详见构建报告。')
        if report['omitted_information']:
            notes.append('未选入、未配置映射的元数据及未解析的变量值未补写为属性；原始内容和逐项省略原因保留在来源及构建报告。')
        notes.extend(warning['message'] for warning in report['tbox_warnings'])
        notes.append('本次规则覆盖流程、接口、调用、参数、绑定、作用域变量、固定配置和有明确字面量来源的感知配置；逐属性输出数量与缺口见构建报告。')
        result['reply'] = (f'已按 XML 规则构建 {len(result["individuals"])} 个实例、'
                           f'{len(result["object_assertions"])} 项对象关系和 {len(result["data_assertions"])} 项属性值；未调用模型抽取。')


def build_result(tbox, evidence, include_unused=False):
    """按固定规则把行为树 XML 转成实例图谱,返回 (结果, 构建报告)。"""
    if type(include_unused) is not bool:
        raise ValueError('include_unused 须为布尔值。')
    return _Builder(tbox, evidence, include_unused).build()
