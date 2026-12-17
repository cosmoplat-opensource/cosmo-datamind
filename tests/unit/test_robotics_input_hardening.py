"""Edits, IRIs and literals that used to slip through validation and fail (or pass) later."""
import pytest
from rdflib import Literal, RDF, URIRef, XSD

from domains.robotics import authoring, evidence, grounding, task_knowledge, views
from domains.robotics.graph import S
from domains.robotics.task_completion import inspect_gaps
from domains.robotics.xml_contract import _literal_problem
from tests.robotics_governance_support import TASK, NOW
from tests.robotics_support import config
from tests.unit.test_robotics_task_completion import ready_graph

REQUEST = {k: TASK[k] for k in ('part', 'station', 'carrier', 'slot')}
BASIS = '合成测试的人工修改说明'


def status(graph, entity):
    return str(graph.value(entity, S.confirmationStatus))


def edit(graph, entity, field, value):
    return authoring.apply_operations(graph, [{'op': 'set_field', 'iri': str(entity), 'field': field,
                                               'value': value, 'basis': BASIS}])


def codes(graph, **kwargs):
    return [(i['code'], i.get('entity')) for i in grounding.resolve_request(graph, REQUEST, **kwargs)['issues']]


def unreviewed(graph):
    # Evidence bound to the previous configuration is a separate, pre-existing gate.
    return [row for row in codes(graph) if row[0] == 'unconfirmed_profile']


@pytest.mark.parametrize('value', ['[1' + '0' * 400 + ',0,0,0,0,0]', '[1e400,0,0,0,0,0]', '[0,0,0,0,0]'])
def test_huge_or_malformed_numeric_literal_is_a_normal_validation_problem(value):
    assert _literal_problem('SetBlackboard', 'value', value, '') == 'Invalid finite numeric array for SetBlackboard.value'
    huge = '[0,0,0,' + '1' + '0' * 400 + ',0,0,0]'
    assert 'Invalid finite numeric array' in _literal_problem('MoveL', 'target', huge, 'PoseQuat')
    assert _literal_problem('SetBlackboard', 'value', '[0,0,0,0,0,0]', '') is None


@pytest.mark.parametrize('value', ['http://x/a{b}', 'http://x/a"b', 'http://x/a|b', 'http://x/a<b>', 'http://x/a\\b',
                                   'http://x/a^b', 'http://x/a`b', 'http://x/a\x7fb'])
def test_iri_with_characters_that_cannot_be_serialized_is_rejected_when_authored(value):
    with pytest.raises(ValueError) as caught:
        authoring.iri(value)
    assert 'IRI' in str(caught.value)
    with pytest.raises(ValueError):
        authoring.apply_operations(ready_graph(), [{'op': 'create_entity', 'iri': value, 'entity_type': 'Workpiece',
                                                    'label': '新零件', 'basis': BASIS}])


@pytest.mark.parametrize('value', ['urn:datamind:robotics:abc', 'https://example.org/ur-skill#零件_A',
                                   'http://x/a%20b?q=1&r=[2]#frag', "https://x.org/a(b)'c;d=e,f+g~h!$*@"])
def test_ordinary_iris_including_non_ascii_names_still_serialize(value):
    graph = ready_graph()
    graph.add((authoring.iri(value), RDF.type, S.Workpiece))
    assert graph.serialize(format='xml') and graph.serialize(format='turtle')


@pytest.mark.parametrize('mode,reviewed', [('real', 'confirmed'), ('demo', 'simulated')])
def test_pose_edit_resets_every_reviewed_state_on_every_edit_path(mode, reviewed):
    graph = ready_graph()
    for entity in (S.PlacePose_Current, S.Placement_Current, S.CaptureJoints_Current, S.Perception_Current):
        graph.set((entity, S.confirmationStatus, Literal(reviewed, datatype=XSD.string)))
    pose = config()['Place']['place_pose'].replace('0', '1', 1)
    changed = edit(graph, S.PlacePose_Current, 'rawValue', pose)
    assert status(changed, S.PlacePose_Current) == 'needs_review'
    assert status(changed, S.Placement_Current) == 'needs_review'
    assert status(changed, S.Perception_Current) == reviewed and status(changed, S.CaptureJoints_Current) == reviewed
    assert status(graph, S.Placement_Current) == reviewed  # the input graph is untouched
    # Renaming a pose changes no executed value: the pose is re-reviewed, its profile is not.
    renamed = edit(graph, S.CaptureJoints_Current, 'label', '新的名称')
    assert status(renamed, S.CaptureJoints_Current) == 'needs_review' and status(renamed, S.Perception_Current) == reviewed
    # A profile edit resets the profile itself in demo mode as well.
    assert status(edit(graph, S.Perception_Current, 'threshold', '0.5'), S.Perception_Current) == 'needs_review'


def test_edited_pose_cannot_reach_the_behavior_tree_until_reconfirmed(monkeypatch):
    monkeypatch.setattr(evidence, 'utc_now', lambda: NOW)
    graph = ready_graph()
    assert codes(graph) == []
    pose = config()['Place']['place_pose'].replace('0', '1', 1)
    changed = edit(graph, S.PlacePose_Current, 'rawValue', pose)
    found = codes(changed)
    assert ('unconfirmed_profile', 'Placement_Current') in found and ('unconfirmed_profile', 'PlacePose_Current') in found
    assert grounding.resolve_request(changed, REQUEST)['config'] is None
    # Even with the profile re-confirmed by other means, the pose's own state still blocks.
    changed.set((S.Placement_Current, S.confirmationStatus, Literal('confirmed', datatype=XSD.string)))
    assert unreviewed(changed) == [('unconfirmed_profile', 'PlacePose_Current')]
    changed.set((S.PlacePose_Current, S.confirmationStatus, Literal('rejected', datatype=XSD.string)))
    assert unreviewed(changed) == [('unconfirmed_profile', 'PlacePose_Current')]


def test_task_confirmation_of_the_profile_clears_the_edited_pose_and_generation_proceeds(monkeypatch):
    monkeypatch.setattr(evidence, 'utc_now', lambda: NOW)
    pose = config()['Place']['place_pose'].replace('0', '1', 1)
    changed = edit(ready_graph(), S.PlacePose_Current, 'rawValue', pose)
    gaps = inspect_gaps(changed, dict(TASK), mode='real', now=NOW)
    pending = [g for g in gaps['items'] if g['kind'] == 'confirmation']
    assert [g['entity_iri'] for g in pending] == [str(S.Placement_Current)] and gaps['status'] == 'needs_information'
    confirmed, _, _ = task_knowledge.apply_answers(changed, dict(TASK), [{'gap_id': pending[0]['id'], 'confirmed': True}],
                                                   mode='real')
    assert status(confirmed, S.Placement_Current) == 'confirmed' and status(confirmed, S.PlacePose_Current) == 'confirmed'
    assert unreviewed(confirmed) == []
    offline = grounding.resolve_request(confirmed, REQUEST, require_applicability=False)
    assert offline['issues'] == [] and offline['config']['Place']['place_pose'] == pose


def test_renaming_a_confirmed_pose_offers_a_confirmation_that_unblocks_generation(monkeypatch):
    # 只改位姿名称也会让位姿待复核;任务页须给出确认项,而不是显示“可以生成”后在生成闸门失败。
    monkeypatch.setattr(evidence, 'utc_now', lambda: NOW)
    changed = edit(ready_graph(), S.CaptureJoints_Current, 'label', '新的名称')
    gaps = inspect_gaps(changed, dict(TASK), mode='real', now=NOW)
    pending = [g for g in gaps['items'] if g['kind'] == 'confirmation']
    assert gaps['status'] == 'needs_information' and [g['entity_iri'] for g in pending] == [str(S.Perception_Current)]
    confirmed, _, _ = task_knowledge.apply_answers(changed, dict(TASK), [{'gap_id': pending[0]['id'], 'confirmed': True}],
                                                   mode='real')
    assert status(confirmed, S.CaptureJoints_Current) == 'confirmed'
    assert grounding.resolve_request(confirmed, REQUEST, require_applicability=False)['issues'] == []


def test_parameter_answer_on_a_pose_still_resets_its_profile():
    graph = ready_graph()
    graph.remove((S.PlacePose_Current, S.rawValue, None))
    gaps = inspect_gaps(graph, dict(TASK), mode='real', now=NOW)
    gap = next(g for g in gaps['items'] if g['kind'] == 'parameter')
    changed, _, _ = task_knowledge.apply_answers(graph, dict(TASK), [{'gap_id': gap['id'], 'value': config()['Place']['place_pose']}],
                                                 mode='real')
    assert status(changed, S.Placement_Current) == 'needs_review' and status(changed, S.PlacePose_Current) == 'needs_review'


def test_unknown_slot_is_not_treated_as_a_wildcard_when_inferring_the_carrier():
    graph = ready_graph()
    task = {**TASK, 'carrier': None, 'slot': '不存在的放置位'}
    result = inspect_gaps(graph, task, mode='real', now=NOW)
    assert result['status'] == 'needs_clarification'
    # Only the slot needs clarifying; no carrier is guessed from "any carrier that has some slot".
    assert [(i['code'], i['field']) for i in result['issues']] == [('unknown_entity', 'slot')]
    known = inspect_gaps(graph, {**TASK, 'carrier': None}, mode='real', now=NOW)
    assert known['status'] == 'ready' and known['issues'] == []
    # A slot that belongs to no carrier of the station asks for the carrier explicitly.
    orphan = URIRef(str(S) + 'Slot_Orphan')
    authoring.individual(graph, orphan, 'PlacementSlot', '孤立放置位', 'confirmed')
    lonely = inspect_gaps(graph, {**TASK, 'carrier': None, 'slot': '孤立放置位'}, mode='real', now=NOW)
    assert ('missing_entity', 'carrier') in [(i['code'], i['field']) for i in lonely['issues']]


def test_behavior_tree_view_reports_duplicate_bindings_as_an_unavailable_view():
    graph = ready_graph()
    assert views.behavior_tree(graph)
    from rdflib.exceptions import UniquenessError

    def duplicate(graph):
        raise UniquenessError(['a', 'b'])
    import pytest as _pytest
    with _pytest.MonkeyPatch.context() as patch:
        patch.setattr(views, 'xml_from_graph', duplicate)
        with pytest.raises(ValueError) as caught:
            views.behavior_tree(graph)
    assert '无法显示行为树' in str(caught.value)
