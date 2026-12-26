"""Tests for the end zone planner's logic (synthetic data, no video)."""

import pytest

np = pytest.importorskip('numpy')
pytest.importorskip('cv2')

from pyfootball import endzone as ez  # noqa: E402

GROUND = ez.Ground(camera=113, horizon=60, k=20700, height=7.7, vanish_x=440)


def play(number=1, nxt=None, **meta):
    base = dict(possession='Home', playType='Run', yardLine=-40, quarter=1, driveNumber=1)
    return ez.Play(number, {**base, **meta}, {}, nxt or {})


def test_yards_to_goal_on_a_short_field():
    assert ez.yards_to_goal(-25, 90) == 65
    assert ez.yards_to_goal(33, 90) == 33


def test_gain_prefers_tag_then_touchdown_then_next_snap():
    assert ez.tagged_gain(play(yardsGained=6), 90) == 6
    assert ez.tagged_gain(play(yardLine=42, result='Touchdown', yardsGained=3), 90) == 42
    nxt = dict(possession='Home', driveNumber=1, yardLine=42, playType='Run')
    assert ez.tagged_gain(play(yardLine=-37, nxt=nxt), 90) == 11


def test_gain_ignores_what_cannot_be_the_play():
    assert ez.tagged_gain(play(yardsGained=-42), 90) is None
    assert ez.tagged_gain(play(nxt=dict(possession='Away', yardLine=-20)), 90) is None
    assert ez.tagged_gain(play(result='Penalty', nxt=dict(possession='Home', driveNumber=1, yardLine=-30)), 90) is None


def test_ground_round_trip():
    for d in (0, 30, 85):
        assert GROUND.dist(float(GROUND.row(d))) == pytest.approx(d)


def test_fit_finds_curve_and_directions_despite_wrong_tags():
    rng = np.random.default_rng(1)
    samples = []
    for q, home_far in ((1, False), (2, True), (3, True)):
        for i in range(25):
            to_go, poss = int(rng.integers(3, 87)), ('Home', 'Away')[i % 2]
            d = to_go if (poss == 'Home') == home_far else 90 - to_go
            samples.append((q, 90 - to_go if i < 2 else to_go, poss, float(GROUND.row(d)) + rng.normal(0, 4)))
    g, home_far = ez.fit_ground(samples, 90)
    assert home_far == {1: False, 2: True, 3: True}
    for d in (10, 45, 80):
        assert g.dist(float(GROUND.row(d))) == pytest.approx(d, abs=2)


def test_official_near_the_camera_does_not_outweigh_a_formation():
    mask = np.zeros((900, 1600), np.uint8)
    for x in range(700, 900, 20):
        mask[290:320, x:x + 10] = 1
    mask[560:760, 300:360] = 1
    weight = 1 / np.maximum(GROUND.scale(np.arange(900.0)), 5) ** 2
    assert abs(ez.densest_group(mask, 260, weight)[0] - 800) < 60
    assert ez.densest_group(mask, 260)[0] < 500


def test_long_gain_toward_the_camera_needs_the_wide_lens():
    ball = (1000, float(GROUND.row(30)))
    short, long = play(yardsGained=2), play(yardsGained=45)
    assert ez.choose_camera(short, ez.play_region(short, GROUND, ball, False, 90))[0] == 'zoom'
    assert ez.choose_camera(long, ez.play_region(long, GROUND, ball, False, 90))[0] == 'wide'
    # The same gain going away stays inside the zoom view.
    assert ez.choose_camera(long, ez.play_region(long, GROUND, ball, True, 90))[0] == 'zoom'


def test_deep_pass_keeps_the_sharper_lens_a_long_run_does_not():
    ball = (1000, float(GROUND.row(30)))
    for kind, lens in (('Pass', 'zoom'), ('Run', 'wide')):
        p = play(playType=kind, yardsGained=45)
        assert ez.choose_camera(p, ez.play_region(p, GROUND, ball, False, 90))[0] == lens


def test_room_is_added_round_the_play_up_to_the_whole_frame():
    assert ez.frame_play((400, 300, 1200, 400), [], 0.1, room=1.2)[2] == pytest.approx(960, abs=1)
    assert ez.frame_play((100, 300, 1500, 400), [], 0.1, room=1.5)[2] == 1600


def test_crop_is_never_tighter_than_the_floor():
    assert ez.frame_play((700, 300, 900, 400), [], 0.5)[2] == pytest.approx(800, abs=1)


def test_players_near_the_play_widen_the_crop_a_lone_receiver_does_not():
    must = (700, 300, 900, 400)
    slot, lone = (950, 330, 980, 390), (1450, 330, 1480, 390)
    near = ez.near_the_play(must, [lone, slot], GROUND)
    assert near == [slot]
    x, _, w, _ = ez.frame_play(must, near, 0.1)
    assert x + w >= 980 and x + w < 1450


def test_the_play_itself_is_always_whole():
    x, y, w, h = ez.frame_play((100, 100, 1400, 800), [], 0.5)
    assert x <= 100 and x + w >= 1400 and y <= 100 and y + h >= 800


@pytest.mark.parametrize('box', [(100, 200, 500, 300), (-50, 100, 1700, 950), (1500, 10, 1590, 400)])
def test_crop_is_16_9_and_inside_the_picture(box):
    x, y, w, h = ez.fit_crop(box, margin=10)
    assert w / h == pytest.approx(16 / 9, rel=0.01)
    assert x >= 0 and y >= 0 and x + w <= 1600.2 and y + h <= 900.2
