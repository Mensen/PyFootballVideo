"""Tests for reviewing an end zone plan and assembling the new game (no video)."""

import copy

import pytest

np = pytest.importorskip('numpy')
pytest.importorskip('cv2')

from pyfootball import endzone_cut as cut  # noqa: E402
from pyfootball.endzone_review import PlanReview, compose, merge_plans, wheel_delta  # noqa: E402

# Zoom sees x 450-850, y 90-315 of the wide picture, four times as large.
H = [[4, 0, -1800], [0, 4, -360], [0, 0, 1]]


def plan():
    return {'link': {'H': H}, 'plays': [
        {'play': n, 'camera': 'zoom', 'crop': [0.25, 0.25, 0.5, 0.5], 'reason': ''} for n in (64, 65, 66)]}


def test_switching_camera_keeps_the_same_ground_and_comes_back():
    r = PlanReview(plan())
    r.switch('wide')
    x, y, w, h = r.current['crop']
    assert r.current['camera'] == 'wide'
    assert w == h == pytest.approx(0.125, abs=0.001)
    assert (x + w / 2) * 1600 == pytest.approx(650, abs=2)
    r.switch('zoom')
    assert r.current['crop'] == [0.25, 0.25, 0.5, 0.5]


def test_crop_stays_16_9_and_inside_the_frame():
    r = PlanReview(plan())
    r.pan(5, -5)
    assert r.current['crop'] == [0.5, 0, 0.5, 0.5]
    for _ in range(100):
        r.zoom(1.1)
    assert r.current['crop'] == [0, 0, 1, 1]


def test_approve_moves_to_the_next_unchecked_play_and_a_change_reopens_it():
    r = PlanReview(plan(), first=65)
    assert [p['play'] for p in r.plays] == [65, 66]
    r.approve()
    assert r.current['play'] == 66 and r.left == 1
    r.approve()
    assert r.left == 0
    r.zoom(0.9)
    assert r.left == 1
    r.reset()
    assert r.current['crop'] == [0.25, 0.25, 0.5, 0.5]


def test_planning_again_keeps_what_was_reviewed():
    old = plan()
    r = PlanReview(old)
    r.approve()
    r.switch('wide')
    new = {**plan(), 'cameras': {}}
    for p in new['plays']:
        p['crop'] = [0, 0, 1, 1]
    merged, kept = merge_plans(old, new)
    assert kept == [64, 65]
    assert merged['plays'][1]['camera'] == 'wide' and merged['plays'][2]['crop'] == [0, 0, 1, 1]


def test_wheel_direction():
    assert wheel_delta(120 << 16) == 120
    assert wheel_delta(-120 << 16) == -120                      # signed, as Windows sends it
    assert wheel_delta((-120 << 16) & 0xFFFFFFFF | 1) == -120   # unsigned, a button held


def test_window_draws():
    r = PlanReview(plan())
    f = np.zeros((1440, 2560, 3), np.uint8)
    assert compose(r, f, {'wide': f, 'zoom': f}, 'Q3').shape == (694, 1520, 3)


def test_filter_never_enlarges_and_uses_even_sizes():
    assert 'scale=998:562' in cut.video_filter([0.1, 0.1, 0.2497, 0.2497], 4000, 2252, soften=False)
    assert 'scale=1920:' in cut.video_filter([0, 0, 1, 1], 3840, 2160, soften=False)
    assert 'maskedmerge' in cut.video_filter([0, 0, 1, 1], 3840, 2160)


def test_cut_drops_location_and_other_phone_data():
    cmd = cut.cut_command('in.mp4', 1, 2, 'null', [], 'out.mp4')
    assert cmd[cmd.index('-map_metadata') + 1] == '-1' and cmd[cmd.index('-write_tmcd') + 1] == '0'


def _source():
    def p(i, **kw):
        return {'id': f'p{i}', 'order': i, 'label': 'x', 'source': 'manual',
                'metadata': {'homeScore': 7, 'awayScore': 7, 'quarter': 3}, 'edited': {'by': 'someone'},
                'clips': {'sl': {'sourceId': 'a', 'clipKey': str(i), 'startTime': 0, 'endTime': 0, 'snap': 1.5,
                                 'view': {'zoom': 2}}}, **kw}
    project = {'version': '2.3', 'game': {'id': 'old', 'name': 'Final', 'fieldLength': 90,
                                          'classification': {'fixtureId': 'f'}}}
    plays = [p(64, cascadeForward={'from': 'p63', 'fields': []}), p(65, cascadeForward={'from': 'p64', 'fields': []})]
    ez = {'snap': 1.4, 'duration': 8, 'cutFrom': {'mode': 'stream1440'}}
    side = {'id': 's', 'key': '64', 'name': 'Play_064.mp4', 'duration': 9, 'fps': 0}
    return project, [(q, ez, side) for q in plays]


def test_new_game_is_its_own_game_and_starts_at_the_right_score():
    project, plays = _source()
    before = copy.deepcopy(plays)
    g = cut.assemble_project(project, plays, 'Demo', 'Demo', 'sl')
    assert plays == before
    assert g['game']['id'] != 'old' and 'classification' not in g['game'] and g['game']['fieldLength'] == 90
    a, b = g['plays']
    assert (a['order'], a['label'], a['clips']['sideline']['clipKey']) == (1, 'Play 001', '1')
    assert a['scoreAnchor'] is True and 'scoreAnchor' not in b
    assert 'cascadeForward' not in a and b['cascadeForward']['from'] == 'p64'
    assert 'edited' not in a and a['clips']['sideline']['view'] == {'zoom': 2}
    assert g['sources'][1]['clips'][1]['name'] == 'Play_002.mp4'


def test_running_again_keeps_work_done_in_snapstudio():
    project, plays = _source()
    old = cut.assemble_project(project, plays, 'Demo', 'Demo', 'sl')
    old['plays'][0]['metadata']['hash'] = 'L'
    old['annotations'] = [{'id': 'drawing'}]
    plays[0][1]['snap'] = 1.7
    new = cut.refresh_end_zone(old, cut.assemble_project(project, plays, 'Demo', 'Demo', 'sl'))
    assert new['plays'][0]['metadata']['hash'] == 'L' and new['annotations'] == [{'id': 'drawing'}]
    assert new['plays'][0]['clips']['ezauto']['snap'] == 1.7
