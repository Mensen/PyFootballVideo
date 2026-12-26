"""
Cut the clips an end zone plan describes, and assemble a SnapStudio game from
part of a bigger one (the plan's single End Zone camera beside the sideline).

Clips are cut from the original recordings, not from the already compressed
play clips, and start at the same instant as the play clip they replace, so the
snap marks still fit. See docs/endzone.md.
"""

import json
import logging
import os
import shutil
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

logger = logging.getLogger('pyfootball.endzone')

MAX_WIDTH = 1920
QP = 26
# What the cut is recorded as. SnapStudio then uploads the file as it is
# instead of encoding it a second time.
CUT_MODE = 'stream1440'
# SnapStudio's own name for a camera picked per play (its ANGLE_ALIASES).
EZ, EZ_FOLDER = 'ezauto', 'End Zone Auto'

# Turf found by hue at half size, kept clear of players, feathered; that area is
# steadied over time and blurred slightly. Players are never touched.
_SOFTEN = (
    "split=3[keep][soft][find];"
    "[find]scale={hw}:{hh},format=yuv444p,"
    "geq=lum='if(lt(cb(X,Y),118)*lt(cr(X,Y),130)*gt(lum(X,Y),50),255,0)':cb=128:cr=128,"
    "erosion,erosion,gblur=sigma=1.5,scale={w}:{h},format=gray,format=yuv420p[turf];"
    "[soft]hqdn3d=0:0:15:15,gblur=sigma=2[calm];"
    "[keep][calm][turf]maskedmerge=planes=1"
)


def even(v):
    return max(2, int(v) // 2 * 2)


def video_filter(crop, src_w, src_h, soften=True, max_width=MAX_WIDTH):
    """Filter chain for a crop given as fractions of the frame. Never enlarges."""
    fx, fy, fw, fh = crop
    cw, ch = even(fw * src_w), even(fh * src_h)
    x, y = min(int(fx * src_w) // 2 * 2, src_w - cw), min(int(fy * src_h) // 2 * 2, src_h - ch)
    w = even(min(max_width, cw))
    h = even(ch * w / cw)
    chain = f'crop={cw}:{ch}:{x}:{y},scale={w}:{h}:flags=lanczos,format=yuv420p'
    if soften:
        chain += ',' + _SOFTEN.format(w=w, h=h, hw=even(w / 2), hh=even(h / 2))
    return chain


def _probe(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                          'stream=width,height', '-of', 'csv=p=0', path],
                         capture_output=True, text=True, check=True).stdout
    w, h = out.strip().split(',')[:2]
    return int(w), int(h)


def pick_encoder():
    """NVIDIA's encoder if this machine can run it, else x264. Constant quality, 1 s keyframes."""
    test = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=320x240:d=0.2', '-c:v',
                           'h264_nvenc', '-f', 'null', '-'], capture_output=True)
    common = ['-bf', '0', '-force_key_frames', 'expr:gte(t,n_forced)', '-pix_fmt', 'yuv420p']
    if test.returncode == 0:
        return ['-c:v', 'h264_nvenc', '-rc', 'constqp', '-qp', str(QP), *common]
    return ['-c:v', 'libx264', '-preset', 'medium', '-qp', str(QP), *common]


# Phones write where the film was shot (GPS), when and on what into the file, and
# ffmpeg copies it. None of it belongs in a clip made to be shared.
CLEAN = ['-map_metadata', '-1', '-map_chapters', '-1', '-write_tmcd', '0']


def cut_command(recording, start, duration, chain, encoder, out):
    return ['ffmpeg', '-y', '-v', 'error', '-ss', f'{start:.3f}', '-t', f'{duration:.3f}', '-i', recording,
            '-filter_complex', f'[0:v]{chain}[v]', '-map', '[v]', '-an', *encoder, *CLEAN,
            '-movflags', '+faststart', '-f', 'mp4', out]


def _index(project, root, angle):
    """Play key -> (clip record, recording path) for one angle of the source game."""
    folders = {s['name']: s.get('folderName') or '' for s in project['sources'] if s['kind'] == 'continuous'}
    src = next(s for s in project['sources'] if s['kind'] == 'perPlay' and s['angleId'] == angle)
    out = {}
    for c in src['clips']:
        cut = c.get('cutFrom')
        path = cut and os.path.join(root, folders.get(cut['sourceName'], ''), cut['sourceName'])
        out[str(c['key'])] = (c, path if path and os.path.exists(path) else None)
    return out


def assemble_project(project, plays, name, folder_name, sideline, clip_ids=None, now=None):
    """
    The new game's project: `plays` is [(source play, 'End Zone' PlayClip source, clip lengths)].

    Pure, so the rules can be tested:
      * plays are renumbered from 1, with files named to match;
      * the first play keeps its score as a fix point, or SnapStudio counts the
        game from 0-0;
      * marks pointing at plays left behind, and who edited what, are dropped;
      * filing is dropped: the original game already holds that fixture.
    """
    ids = {p['id'] for p, _, _ in plays}
    out_plays, side_clips, ez_clips = [], [], []
    for i, (p, ez, side) in enumerate(plays, 1):
        key = str(i)
        n = {k: v for k, v in p.items() if k not in ('edited', 'clips', 'scoreAnchor')}
        for k in ('cascadeForward', 'cascadeBackward'):
            if k in n and n[k].get('from') not in ids:
                del n[k]
        if n.get('cascadeQuarterFrom') not in ids:
            n.pop('cascadeQuarterFrom', None)
        if i == 1 or p.get('scoreAnchor'):
            n['scoreAnchor'] = True
        s = {**p['clips'][sideline], 'sourceId': 'src-sideline', 'clipKey': key}
        n.update(order=i, label=f'Play {i:03d}', clips={
            'sideline': s,
            EZ: {'sourceId': 'src-endzone', 'clipKey': key, 'startTime': 0, 'endTime': 0, 'snap': ez['snap']},
        })
        out_plays.append(n)
        file = f'Play_{i:03d}.mp4'
        side_clips.append({**side, 'id': str(uuid.uuid4()), 'key': key, 'name': file})
        ez_clips.append({'id': str(uuid.uuid4()), 'key': key, 'name': file, 'duration': ez['duration'], 'fps': 0,
                         'cutFrom': ez['cutFrom']})
    game = {k: v for k, v in project['game'].items() if k not in ('classification', 'kind')}
    game.update(id=str(uuid.uuid4()), name=name, createdAt=now or datetime.now(timezone.utc).isoformat())
    return {
        'version': project['version'], 'game': game,
        'angles': [{'id': 'sideline', 'label': 'Sideline', 'folderName': 'Sideline'},
                   {'id': EZ, 'label': 'End Zone', 'folderName': EZ_FOLDER}],
        'sources': [{'id': 'src-sideline', 'angleId': 'sideline', 'kind': 'perPlay', 'clips': side_clips},
                    {'id': 'src-endzone', 'angleId': EZ, 'kind': 'perPlay', 'clips': ez_clips}],
        'plays': out_plays, 'annotations': [], '_folderName': folder_name,
    }


def build_game(project_path, plan, out_dir, name, angles, sideline, first, last, soften=True, workers=5):
    """
    Write a new game folder holding plays first..last. `angles` = {'wide': id, 'zoom': id}.

    Safe to run again after a review: a clip is cut only if its camera, crop or
    treatment changed (recorded in endzone_cuts.json), and an existing project
    file is never replaced, since it may hold work done in SnapStudio by then;
    only the End Zone snap marks and clip records are brought up to date.
    """
    root = os.path.dirname(os.path.abspath(project_path))
    out_dir = os.path.abspath(out_dir)
    if os.path.normcase(out_dir) == os.path.normcase(root):
        raise ValueError('The new game needs its own folder.')
    with open(project_path, encoding='utf-8') as f:
        project = json.load(f)
    planned = {p['play']: p for p in plan['plays']}
    chosen = [p for p in sorted(project['plays'], key=lambda p: p['order']) if first <= p['order'] <= last]
    missing = [p['order'] for p in chosen if p['order'] not in planned]
    if missing or not chosen:
        raise ValueError(f'No end zone plan for plays {missing or f"{first}-{last}"}.')

    index = {r: _index(project, root, a) for r, a in angles.items()}
    side_index = _index(project, root, sideline)
    side_folder = next(a.get('folderName') or a['label'] for a in project['angles'] if a['id'] == sideline)
    for d in ('Sideline', EZ_FOLDER):
        os.makedirs(os.path.join(out_dir, d), exist_ok=True)
    log_path = os.path.join(out_dir, 'endzone_cuts.json')
    done = {}
    if os.path.exists(log_path):
        with open(log_path, encoding='utf-8') as f:
            done = json.load(f)

    size, encoder = {}, pick_encoder()
    jobs, entries = [], []
    for i, p in enumerate(chosen, 1):
        pl = planned[p['order']]
        ref = p['clips'][angles[pl['camera']]]
        clip, recording = index[pl['camera']][str(ref['clipKey'])]
        if not recording:
            raise FileNotFoundError(f"Play {p['order']}: its recording is not in the game folder.")
        if recording not in size:
            size[recording] = _probe(recording)
        file = f'Play_{i:03d}.mp4'
        ez = {'snap': ref.get('snap'), 'duration': clip['duration'],
              'cutFrom': {**clip['cutFrom'], 'mode': CUT_MODE}}
        side = side_index[str(p['clips'][sideline]['clipKey'])][0]
        entries.append((p, ez, side))
        want = {'source_play': p['order'], 'camera': pl['camera'], 'crop': pl['crop'], 'soften': soften}
        out = os.path.join(out_dir, EZ_FOLDER, file)
        if done.get(file) != want or not os.path.exists(out):
            chain = video_filter(pl['crop'], *size[recording], soften=soften)
            jobs.append((file, want, out, cut_command(recording, clip['cutFrom']['actualStartTime'],
                                                      clip['duration'], chain, encoder, out + '.part')))
        target = os.path.join(out_dir, 'Sideline', file)
        source = os.path.join(root, side_folder, side['name'])
        if not os.path.exists(target) or os.path.getsize(target) != os.path.getsize(source):
            shutil.copy2(source, target)

    def run(job):
        file, want, out, cmd = job
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f'{file}: {r.stderr.strip()[-300:]}')
        os.replace(out + '.part', out)
        return file, want

    with ThreadPoolExecutor(workers) as ex:
        for file, want in ex.map(run, jobs):
            done[file] = want
            with open(log_path, 'w', encoding='utf-8') as f:
                json.dump(done, f, indent=1)
            logger.info(f"{file} <- play {want['source_play']} {want['camera']}")

    target = os.path.join(out_dir, 'project.snapstudio.json')
    fresh = assemble_project(project, entries, name, os.path.basename(out_dir), sideline)
    if os.path.exists(target):
        with open(target, encoding='utf-8') as f:
            fresh = refresh_end_zone(json.load(f), fresh)
    with open(target + '.part', 'w', encoding='utf-8') as f:
        json.dump(fresh, f, indent=2, ensure_ascii=False)
    os.replace(target + '.part', target)
    return {'cut': len(jobs), 'kept': len(entries) - len(jobs), 'project': target}


def refresh_end_zone(existing, fresh):
    """An existing demo project with the End Zone snap marks and cut records of a new run."""
    snaps = {p['clips'][EZ]['clipKey']: p['clips'][EZ]['snap'] for p in fresh['plays']}
    cuts = {c['key']: c for s in fresh['sources'] if s['angleId'] == EZ for c in s['clips']}
    for p in existing['plays']:
        c = p['clips'].get(EZ)
        if c and str(c.get('clipKey')) in snaps:
            c['snap'] = snaps[str(c['clipKey'])]
    for s in existing['sources']:
        for c in s.get('clips', []) if s['angleId'] == EZ else []:
            new = cuts.get(str(c['key']))
            if new:
                c.update(duration=new['duration'], cutFrom=new['cutFrom'])
    return existing
