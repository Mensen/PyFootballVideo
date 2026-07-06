"""Tests for SnapStudio (.snapstudio.json) project parsing."""

import os
import json
import tempfile

from pyfootball.splitter import VideoSplitter


def _write_project(tmpdir, project, name="game.snapstudio.json"):
    path = os.path.join(tmpdir, name)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(project, f)
    return path


def _single_angle_project():
    return {
        "version": "2.2",
        "game": {"name": "vsPirates_SL_1H"},
        "angles": [{"id": "sideline", "label": "Sideline"}],
        "sources": [{
            "id": "src-1", "angleId": "sideline",
            "kind": "continuous", "name": "vsPirates_SL_1H.MP4",
        }],
        "plays": [
            {
                "id": "p2", "order": 2, "label": "Play 2",
                "metadata": {"down": 1, "distance": 10, "playType": "Run",
                             "possession": "Away", "result": "Short"},
                "clips": {"sideline": {"sourceId": "src-1",
                                       "startTime": 75.92, "endTime": 83.6}},
            },
            {
                "id": "p1", "order": 1, "label": "Play 1",
                "metadata": {"down": 1, "distance": 10, "playType": "Kick",
                             "kickType": "Kickoff", "possession": "Home"},
                "clips": {"sideline": {"sourceId": "src-1",
                                       "startTime": 22.64, "endTime": 31.28}},
            },
        ],
        "annotations": [],
    }


class TestParseSnapstudio:
    def test_basic_structure(self):
        vs = VideoSplitter()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            result = vs.parse_snapstudio(path)

            assert result['game_name'] == 'vsPirates_SL_1H'
            assert len(result['angles']) == 1
            angle = result['angles'][0]
            assert angle['angle_id'] == 'sideline'
            assert angle['label'] == 'Sideline'
            assert angle['video_path'] == os.path.join(tmpdir, "vsPirates_SL_1H.MP4")
            assert len(angle['events']) == 2

    def test_plays_sorted_by_order(self):
        vs = VideoSplitter()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            events = vs.parse_snapstudio(path)['angles'][0]['events']
            # Play 1 comes first even though it is second in the file.
            assert events[0]['Name'] == 'Play 1'
            assert events[1]['Name'] == 'Play 2'

    def test_name_uses_order_not_stale_label(self):
        # Labels can go stale/duplicate when plays are reordered; numbering
        # must follow the canonical `order` field instead.
        vs = VideoSplitter()
        project = _single_angle_project()
        for play in project['plays']:
            play['label'] = "Play 99"  # both plays carry a wrong, duplicate label
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, project)
            events = vs.parse_snapstudio(path)['angles'][0]['events']
            assert events[0]['Name'] == 'Play 1'   # order 1
            assert events[1]['Name'] == 'Play 2'   # order 2

    def test_seconds_to_milliseconds(self):
        vs = VideoSplitter()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            events = vs.parse_snapstudio(path)['angles'][0]['events']
            # Play 1: start 22.64s, end 31.28s
            assert events[0]['Position'] == '22640'
            assert events[0]['Duration'] == '8640'

    def test_odk_mapping_default_home(self):
        vs = VideoSplitter()  # team_side defaults to Home
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            events = vs.parse_snapstudio(path)['angles'][0]['events']
            # Play 1 is a Kick -> K; Play 2 is Away possession -> D (we are Home)
            assert events[0]['ODK'] == 'K'
            assert events[1]['ODK'] == 'D'

    def test_odk_mapping_team_away(self):
        vs = VideoSplitter({'team_side': 'Away'})
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            events = vs.parse_snapstudio(path)['angles'][0]['events']
            # Now Away possession -> O (offense)
            assert events[0]['ODK'] == 'K'      # Kick is always K
            assert events[1]['ODK'] == 'O'

    def test_metadata_fields_mapped(self):
        vs = VideoSplitter()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            play2 = vs.parse_snapstudio(path)['angles'][0]['events'][1]
            assert play2['Down'] == '1'
            assert play2['DIST'] == '10'
            assert play2['Play Type'] == 'Run'
            assert play2['RESULT'] == 'Short'
            # Carried-over field stays available for dartclip categories.
            assert play2['possession'] == 'Away'

    def test_missing_clip_for_angle_skipped(self):
        vs = VideoSplitter()
        project = _single_angle_project()
        # Strip the clip from Play 2 so only Play 1 survives.
        for play in project['plays']:
            if play['order'] == 2:
                play['clips'] = {}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, project)
            events = vs.parse_snapstudio(path)['angles'][0]['events']
            assert len(events) == 1
            assert events[0]['Name'] == 'Play 1'

    def test_non_positive_duration_skipped(self):
        vs = VideoSplitter()
        project = _single_angle_project()
        for play in project['plays']:
            if play['order'] == 2:
                play['clips']['sideline']['endTime'] = \
                    play['clips']['sideline']['startTime']
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, project)
            events = vs.parse_snapstudio(path)['angles'][0]['events']
            assert len(events) == 1

    def test_multi_angle(self):
        vs = VideoSplitter()
        project = _single_angle_project()
        project['angles'].append({"id": "endzone", "label": "Endzone"})
        project['sources'].append({
            "id": "src-2", "angleId": "endzone",
            "kind": "continuous", "name": "vsPirates_EZ_1H.MP4",
        })
        # Give both plays an endzone clip with different timings.
        for play in project['plays']:
            play['clips']['endzone'] = {
                "sourceId": "src-2", "startTime": 100.0, "endTime": 110.0,
            }
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, project)
            result = vs.parse_snapstudio(path)
            assert len(result['angles']) == 2
            ez = next(a for a in result['angles'] if a['angle_id'] == 'endzone')
            assert ez['video_path'] == os.path.join(tmpdir, "vsPirates_EZ_1H.MP4")
            assert ez['events'][0]['Position'] == '100000'
            assert ez['events'][0]['Duration'] == '10000'

    def test_file_not_found_raises(self):
        vs = VideoSplitter()
        try:
            vs.parse_snapstudio("/nonexistent/project.snapstudio.json")
            assert False, "Should have raised FileNotFoundError"
        except FileNotFoundError:
            pass

    def test_game_name_fallback_to_filename(self):
        vs = VideoSplitter()
        project = _single_angle_project()
        del project['game']
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, project, name="myproject.snapstudio.json")
            result = vs.parse_snapstudio(path)
            assert result['game_name'] == 'myproject.snapstudio'


class TestBuildPerplayProject:
    def test_sources_become_perplay(self):
        vs = VideoSplitter({'clip_naming': 'metadata', 'buffer': 0})
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            project = vs.build_perplay_project(path)

            assert len(project['sources']) == 1
            src = project['sources'][0]
            assert src['kind'] == 'perPlay'
            assert 'name' not in src        # continuous file name dropped
            assert len(src['clips']) == 2
            # Ordered by play order, keyed by order, named like the cut files.
            assert src['clips'][0]['key'] == '1'
            assert src['clips'][0]['name'] == 'Play_001_K_Kick.mp4'
            assert src['clips'][1]['name'] == 'Play_002_D_Run.mp4'
            assert src['clips'][0]['fps'] == 0

    def test_durations_computed_from_times(self):
        vs = VideoSplitter({'clip_naming': 'metadata', 'buffer': 0})
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            clips = vs.build_perplay_project(path)['sources'][0]['clips']
            # Play 1: 22.64 -> 31.28 = 8.64; Play 2: 75.92 -> 83.6 = 7.68
            assert clips[0]['duration'] == 8.64
            assert clips[1]['duration'] == 7.68

    def test_buffer_added_to_duration(self):
        vs = VideoSplitter({'clip_naming': 'metadata', 'buffer': 0.5})
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            clips = vs.build_perplay_project(path)['sources'][0]['clips']
            assert clips[0]['duration'] == 9.14   # 8.64 + 0.5

    def test_play_clips_zeroed_with_clipkey(self):
        vs = VideoSplitter()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            plays = {p['id']: p for p in vs.build_perplay_project(path)['plays']}
            clip = plays['play-1']['clips']['sideline']  # id reassigned
            assert clip['startTime'] == 0
            assert clip['endTime'] == 0
            assert clip['clipKey'] == '1'        # = filename number
            assert clip['sourceId'] == 'src-1'   # preserved

    def test_play_ids_reassigned_to_play_number(self):
        # Reconcile links play.id's numeric part -> source clip key, so ids must
        # be play-<clipNumber>, not the original timestamp-style ids.
        vs = VideoSplitter()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            project = vs.build_perplay_project(path)
            ids = sorted(p['id'] for p in project['plays'])
            assert ids == ['play-1', 'play-2']
            keys = {c['key'] for c in project['sources'][0]['clips']}
            # every play's number resolves to a source clip key
            assert all(p['id'].split('-')[1] in keys for p in project['plays'])

    def test_cascade_and_annotation_refs_remapped(self):
        vs = VideoSplitter()
        project = _single_angle_project()
        for play in project['plays']:
            if play['order'] == 2:  # id 'p2' cascades from order-1 play 'p1'
                play['cascadeForward'] = {'from': 'p1', 'fields': ['down'], 'before': {}}
                play['cascadeQuarterFrom'] = 'p1'
        project['annotations'] = [{'id': 'a1', 'playId': 'p1', 'drawing': {}}]
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, project)
            out = vs.build_perplay_project(path)
            p2 = next(p for p in out['plays'] if p['id'] == 'play-2')
            assert p2['cascadeForward']['from'] == 'play-1'
            assert p2['cascadeQuarterFrom'] == 'play-1'
            assert out['annotations'][0]['playId'] == 'play-1'

    def test_angles_get_folder_name(self):
        vs = VideoSplitter()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            project = vs.build_perplay_project(path)
            assert project['angles'][0]['folderName'] == 'vsPirates_SL_1H Sideline Clips'
            assert project['_folderName'] == 'vsPirates_SL_1H'

    def test_offset_names_match_cut_files(self):
        # 2nd-half style: offset shifts the on-disk names but key stays order.
        vs = VideoSplitter({'clip_naming': 'metadata', 'play_number_offset': 69})
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            clips = vs.build_perplay_project(path)['sources'][0]['clips']
            assert clips[0]['key'] == '70'   # matches the filename number
            assert clips[0]['name'] == 'Play_070_K_Kick.mp4'

    def test_write_refuses_to_clobber_source(self):
        vs = VideoSplitter()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project(),
                                  name="vsPirates_SL_1H_clips.snapstudio.json")
            # output dir defaults to json dir; same name -> must refuse
            try:
                vs.write_perplay_project(path, project_name="vsPirates_SL_1H_clips.snapstudio.json")
                assert False, "Should have refused to overwrite source"
            except ValueError:
                pass

    def test_write_produces_loadable_json(self):
        vs = VideoSplitter()
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_project(tmpdir, _single_angle_project())
            out = vs.write_perplay_project(path, output_folder=tmpdir)
            assert out.endswith('project.snapstudio.json')  # app requires this name
            with open(out, encoding='utf-8') as f:
                reloaded = json.load(f)
            assert reloaded['sources'][0]['kind'] == 'perPlay'
