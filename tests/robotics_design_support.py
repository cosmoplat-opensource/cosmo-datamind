"""Real storage/core with synthetic runtime for IR-024 T06 RED — DR-152."""
from copy import deepcopy
import importlib
import json
from pathlib import Path

import pytest

from domain_runs import RunStore
from domain_runs.robotics_build_routing import resolve_route
from tests.build_pipeline_support import restore_snapshot
from tests.robotics_dual_build_support import ScriptedRuntime, RuntimeRegistry, model_config
from tests.robotics_modeling_support import bundle, sources, ur_schema, no_network

__all__ = ['no_network']
SNAPSHOT5 = Path(__file__).parent / 'fixtures/domain_storage/schema5_snapshot.json'


def service_api():
    # Fail missing implementation at execution, not collection; no skip/xfail.
    return importlib.import_module('domain_runs.robotics_design_service')


def assets_api():
    return importlib.import_module('ontology_assets.robotics_design')


def proposals():
    selected = ur_schema()
    eid = bundle()['evidence'][0]['id']
    for group in ('classes', 'object_properties', 'data_properties'):
        for row in selected[group]:
            row.update(source_refs=[eid], cq_refs=['CQ1'])
    return ({'reply': '合成类别提议', 'classes': selected['classes'], 'clarifications': [],
        'competency_questions': [{'id': 'CQ1', 'question': '技能调用与参数是什么？', 'source_refs': ['M0001']}]},
        {'reply': '合成属性提议', 'clarifications': [],
         **{k: selected[k] for k in ('object_properties', 'data_properties')}})


def reply(value):
    return True, json.dumps(value, ensure_ascii=False)


def inputs(**changes):
    return {'name': '设计测试', 'recipe': 'bt_xml', 'profile_id': 'ur_pick_place',
        'request_id': 'submit', 'description': '',
        'sources': {role: {'filename': role + '.xml', 'content': raw} for role, raw in sources().items()},
        **changes}


class Harness:
    def __init__(self, root, *, max_pending=4):
        self.root = root
        self.runtime = ScriptedRuntime()
        self.config = model_config()
        self.service = service_api().DesignService(root, route_resolver=self.resolve, max_pending=max_pending)

    def resolve(self):
        return resolve_route(config=deepcopy(self.config), environ={}, registry=RuntimeRegistry(openai=self.runtime))

    def submit(self, **changes):
        return self.service.submit(**inputs(**changes))

    def run(self):
        claimed = self.service.claim_next()
        assert claimed is not None
        assert claimed['status'] == 'running'
        return self.service.execute(claimed['run_id'])

    def get(self, state):
        return self.service.get(state['session_id'])

    def message(self, state, **changes):
        return self.service.message(state['session_id'], text='设计关系与参数',
            expected_revision=state['revision'], expected_stage=state['stage'],
            request_id=f"message-{state['revision']}", **changes)

    def classes(self, plan=None, **changes):
        self.runtime.responses.append(reply(proposals()[0] if plan is None else plan))
        changes.setdefault('description', '整理技能及调用参数')
        state = self.submit(**changes)
        self.run()
        return self.get(state)

    def properties(self, plans=None, **changes):
        classes, properties = proposals() if plans is None else plans
        state = self.classes(classes, **changes)
        state = self.service.confirm_classes(state['session_id'], request_id='confirm-classes',
            expected_revision=state['revision'], snapshot_sha256=state['snapshot_sha256'])
        self.runtime.responses.append(reply(properties))
        self.message(state)
        self.run()
        return self.get(state)

    def candidate(self, **changes):
        state = self.properties(**changes)
        state = self.service.confirm_schema(state['session_id'], request_id='confirm-schema',
            expected_revision=state['revision'], snapshot_sha256=state['snapshot_sha256'])
        self.run()
        return self.get(state)

    def candidate_without_role(self, role, **changes):
        classes, properties = proposals()
        classes['classes'] = [row for row in classes['classes'] if row['id'] != role]
        for kind in ('object_properties', 'data_properties'):
            properties[kind] = [row for row in properties[kind] if not any(
                role in row.get(field, []) for field in ('domain_ids', 'range_ids', 'class_ids'))]
        return self.candidate(plans=(classes, properties), **changes)


def expect_error(code, call, status=None):
    with pytest.raises(ValueError) as caught:
        call()
    assert getattr(caught.value, 'code', None) == code, str(caught.value)
    if status is not None:
        assert caught.value.status_code == status
    return caught.value


def revisions(h, state):
    return h.service.list_revisions(state['session_id'])


def history_bytes(h, state):
    return {row['revision']: h.service.export_revision(state['session_id'], row['revision'], format='json')
            for row in revisions(h, state)}


def restore_v5(root):
    """Restore actual captured schema/rows/bytes without today's initializer."""
    fixture = json.loads(SNAPSHOT5.read_text())
    assert fixture['schema_version'] == 5
    return restore_snapshot(root, fixture)


def assert_no_candidate(h):
    with RunStore(h.root).storage.transaction() as conn:
        assert conn.execute('SELECT COUNT(*) FROM assets').fetchone()[0] == 0
        assert conn.execute('SELECT COUNT(*) FROM versions').fetchone()[0] == 0
