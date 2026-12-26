"""
Plan one end zone clip per play from two fixed cameras on the same tripod.

autocrop.py asks the pixels alone where the action is, and shimmering turf,
shadows and a swaying tripod all look like action. This module starts from what
is already known about the play and uses the picture only to find the ball at
the snap:

  * the breakdown   yard line, possession, gain, play type, run direction
  * the snap mark   the one frame where the formation is standing still
  * the tripod      both lenses share a position, so ONE homography links the
                    two pictures for the whole game, and they sway together
  * the ground      picture row <-> yards is one curve, fitted on every tagged
                    snap; plays far off it are reported as suspect tags

Coordinates: "plane" = the zoom camera's picture scaled to PLANE_W wide, and
extended past its edges, so a ball only the wide camera sees still has a place.
Distances are yards from the FAR goal line. Pure library code: no dialogs.
"""

import json
import logging
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import cv2
import numpy as np

logger = logging.getLogger('pyfootball.endzone')

PLANE_W, PLANE_H = 1600, 900
ASPECT = 16 / 9
PLAYER_YD = 1.95          # helmeted player, crouch ignored (upright blobs only)
END_ZONE_YD = 10
SNAP_LANE_YD = 13         # hash marks (6.7 either side) plus half a formation
WORST_LOSS_YD = -20       # a bigger loss is a flag or a wrong tag, not where the play went
TAG_SUSPECT_YD = 7        # further off the fitted curve than this = check the tag


# -- Breakdown -----------------------------------------------------------------

@dataclass
class Play:
    number: int
    meta: dict
    clips: dict                       # 'wide'/'zoom' -> {'path', 'snap'}
    next_meta: dict = field(default_factory=dict)


def load_plays(project_path, wide_angle, zoom_angle):
    """Plays that have a clip on both cameras. Returns (plays, field_length)."""
    with open(project_path, encoding='utf-8') as f:
        project = json.load(f)
    root = os.path.dirname(project_path)
    folders = {a['id']: a.get('folderName') or a['label'] for a in project['angles']}
    names = {(s['angleId'], c['key']): c['name'] for s in project['sources']
             if s['kind'] == 'perPlay' for c in s.get('clips', [])}
    ordered = sorted(project['plays'], key=lambda p: p['order'])
    plays = []
    for i, p in enumerate(ordered):
        clips = {}
        for role, angle in (('wide', wide_angle), ('zoom', zoom_angle)):
            c = p['clips'].get(angle)
            name = c and names.get((angle, c.get('clipKey')))
            if name:
                clips[role] = {'path': os.path.join(root, folders[angle], name),
                               'snap': c.get('snap') or 0.0}
        if len(clips) == 2:
            nxt = ordered[i + 1]['metadata'] if i + 1 < len(ordered) else {}
            plays.append(Play(p['order'], p['metadata'], clips, nxt))
    return plays, project['game'].get('fieldLength') or 100


def yards_to_goal(yard_line, field_length):
    """SnapStudio yard line (negative = own side) -> yards to the goal attacked."""
    return field_length + yard_line if yard_line < 0 else yard_line


def tagged_gain(play, field_length):
    """Gain in yards, falling back to the next snap's spot. None if unknown."""
    m, n = play.meta, play.next_meta
    if m.get('yardLine') is None:
        return None
    to_go = yards_to_goal(m['yardLine'], field_length)
    if m.get('result') == 'Touchdown':
        return to_go
    if m.get('yardsGained') is not None and m['yardsGained'] >= WORST_LOSS_YD:
        return m['yardsGained']
    same_series = (n.get('possession') == m.get('possession') and n.get('yardLine') is not None
                   and n.get('driveNumber') == m.get('driveNumber') and n.get('playType') != 'Kick')
    if same_series and m.get('playType') != 'Kick' and m.get('result') != 'Penalty':
        gain = to_go - yards_to_goal(n['yardLine'], field_length)
        # A big loss read off the next snap is a flag or a wrong tag, not a play.
        return gain if gain >= WORST_LOSS_YD else None
    return None


# -- Seeing players ------------------------------------------------------------

def not_grass(bgr):
    """Everything that isn't turf, by colour. Shimmer changes brightness, not hue."""
    y, cr, cb = cv2.split(cv2.cvtColor(bgr, cv2.COLOR_BGR2YCrCb))
    m = (~((cb < 118) & (cr < 130) & (y > 40))).astype(np.uint8)
    return cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))


def read_frame(path, seconds):
    cap = cv2.VideoCapture(path)
    cap.set(cv2.CAP_PROP_POS_MSEC, max(0, seconds) * 1000)
    ok, frame = cap.read()
    cap.release()
    return frame if ok else None


def _snap_frames(args):
    cv2.setNumThreads(2)
    number, clips = args
    out = {}
    for role, c in clips.items():
        f = read_frame(c['path'], c['snap'])
        out[role] = None if f is None else cv2.resize(f, (PLANE_W, PLANE_H), interpolation=cv2.INTER_AREA)
    return number, out


def fixed_marks(masks, share=0.35):
    """Pixels that aren't grass on many different plays: paint, posts, benches."""
    m = (np.mean(np.stack(masks), 0) >= share).astype(np.uint8)
    return cv2.dilate(m, np.ones((7, 7), np.uint8)) > 0


# -- The tripod: sway and the link between the lenses ----------------------------

def sway(ref_gray, gray, rows):
    """How far a picture has moved from the reference, (dx, dy), from the background."""
    orb = cv2.ORB_create(3000)
    ka, da = orb.detectAndCompute(ref_gray[:rows], None)
    kb, db = orb.detectAndCompute(gray[:rows], None)
    if da is None or db is None:
        return 0.0, 0.0
    m = cv2.BFMatcher(cv2.NORM_HAMMING, True).match(da, db)
    if len(m) < 20:
        return 0.0, 0.0
    A, _ = cv2.estimateAffinePartial2D(np.float32([ka[i.queryIdx].pt for i in m]),
                                       np.float32([kb[i.trainIdx].pt for i in m]),
                                       ransacReprojThreshold=2)
    if A is None:
        return 0.0, 0.0
    c = np.array([PLANE_W / 2, rows / 2, 1])
    dx, dy = A @ c - c[:2]
    return float(dx), float(dy)


def _match_pair(args):
    cv2.setNumThreads(2)
    wide, zoom, window = args
    x0, y0, x1, y1 = window
    up = cv2.resize(wide[y0:y1, x0:x1], None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    sift = cv2.SIFT_create(6000, contrastThreshold=0.02)
    ka, da = sift.detectAndCompute(cv2.cvtColor(up, cv2.COLOR_BGR2GRAY), None)
    kb, db = sift.detectAndCompute(cv2.cvtColor(zoom, cv2.COLOR_BGR2GRAY), None)
    if da is None or db is None:
        return np.empty((0, 4), np.float32)
    good = [p[0] for p in cv2.FlannBasedMatcher(dict(algorithm=1, trees=4), dict(checks=64)).knnMatch(da, db, k=2)
            if len(p) == 2 and p[0].distance < 0.75 * p[1].distance]
    return np.float32([[ka[i.queryIdx].pt[0] / 3 + x0, ka[i.queryIdx].pt[1] / 3 + y0, *kb[i.trainIdx].pt]
                       for i in good]).reshape(-1, 4)


def link_cameras(frame_pairs, window=(0, 0, PLANE_W, 500), executor=None):
    """One homography wide -> plane, pooled over several moments. Returns (H, median error px)."""
    run = executor.map if executor else map
    pts = np.vstack(list(run(_match_pair, [(w, z, window) for w, z in frame_pairs])))
    if len(pts) < 60:
        raise ValueError("The two cameras don't share enough picture to be linked.")
    H, ok = cv2.findHomography(pts[:, :2], pts[:, 2:], cv2.USAC_MAGSAC, 4.0)
    ok = ok.ravel() > 0
    err = np.linalg.norm(cv2.perspectiveTransform(pts[ok][:, None, :2], H)[:, 0] - pts[ok][:, 2:], axis=1)
    return H, float(np.median(err)), int(ok.sum())


# -- The ground: picture row <-> yards -------------------------------------------

@dataclass
class Ground:
    """row = horizon + k / (camera - d), d in yards from the far goal line."""
    camera: float
    horizon: float
    k: float
    height: float = 6.0       # camera height above the grass, yards
    vanish_x: float = PLANE_W / 2

    def row(self, d):
        return self.horizon + self.k / (self.camera - np.asarray(d, float))

    def dist(self, row):
        return self.camera - self.k / max(1e-6, row - self.horizon)

    def scale(self, row):
        """Pixels per yard across the field at a row."""
        return (row - self.horizon) / self.height

    def across(self, x, row):
        """Yards sideways from the line that runs straight up the picture."""
        return (x - self.vanish_x) / self.scale(row)

    def along(self, x, row, new_row):
        """Follow a line running the length of the field from one row to another."""
        return self.vanish_x + (x - self.vanish_x) * (new_row - self.horizon) / (row - self.horizon)


def fit_ground(samples, field_length):
    """
    Fit the row/yards curve and each quarter's direction of play together.

    samples: [(quarter, to_go, possession, row)]. The home side attacks the far
    goal in some quarters and the near one in others; both are tried and the
    film decides. The camera is held to 3-30 yards behind the near end line,
    without which the curve has a family of near-equal, impossible answers.
    Returns (Ground, {quarter: True if Home attacks the far goal}).
    """
    quarters = sorted({s[0] for s in samples})
    rows = np.array([s[3] for s in samples], float)
    q_index = np.array([quarters.index(s[0]) for s in samples])
    to_go = np.array([s[1] for s in samples], float)
    home = np.array([s[2] == 'Home' for s in samples])
    best = None
    for bits in range(2 ** len(quarters)):
        home_far = np.array([(bits >> i) & 1 for i in range(len(quarters))], bool)[q_index]
        d = np.where(home == home_far, to_go, field_length - to_go)
        for cam in np.arange(field_length + END_ZONE_YD + 3, field_length + END_ZONE_YD + 31, 2.0):
            X = np.c_[np.ones_like(d), 1 / (cam - d)]
            w = np.ones_like(rows)
            for _ in range(15):
                c = np.linalg.lstsq(X * np.sqrt(w)[:, None], rows * np.sqrt(w), rcond=None)[0]
                e = np.abs(rows - X @ c)
                w = 1 / np.maximum(e, 3)
            cost = np.minimum(e, 60).mean()
            if c[1] > 0 and (best is None or cost < best[0]):
                best = (cost, cam, c, bits)
    if best is None:
        raise ValueError('No usable relation between yard lines and the picture.')
    _, cam, c, bits = best
    return (Ground(float(cam), float(c[0]), float(c[1])),
            {q: bool((bits >> i) & 1) for i, q in enumerate(quarters)})


def fit_height(ground, blobs):
    """Camera height from upright players: a person's pixels / PLAYER_YD = scale."""
    est = [(foot - ground.horizon) * PLAYER_YD / h for foot, h in blobs if h > 0 and foot > ground.horizon]
    return float(np.median(est)) if len(est) >= 8 else ground.height


def fit_vanish_x(ground, marks, far_row):
    """Where the field's long lines meet the horizon, from painted lines."""
    lines = cv2.HoughLinesP(marks.astype(np.uint8) * 255, 1, np.pi / 360, 80, minLineLength=250, maxLineGap=40)
    best = None
    for x0, y0, x1, y1 in (lines[:, 0] if lines is not None else []):
        if min(y0, y1) < far_row - 10 or abs(y1 - y0) < abs(x1 - x0):
            continue
        length = np.hypot(x1 - x0, y1 - y0)
        if best is None or length > best[0]:
            best = (length, x0 + (ground.horizon - y0) * (x1 - x0) / (y1 - y0))
    return ground.vanish_x if best is None else float(best[1])


# -- Finding the ball ------------------------------------------------------------

def densest_group(mask, width, row_weight=None):
    """
    Centre x and row of the tightest crowd: the two lines at the snap.

    row_weight turns pixels into square yards. Without it one official standing
    near the camera outweighs a whole formation at the far end.
    """
    if mask.sum() < 200:
        return None
    m = mask.astype(np.float32)
    if row_weight is not None:
        m *= np.asarray(row_weight, np.float32)[:, None]
    cols = np.convolve(m.sum(0), np.ones(max(3, int(width))), 'same')
    x = int(cols.argmax())
    band = m[:, max(0, x - int(width) // 2):x + int(width) // 2]
    rows = np.cumsum(band.sum(1))
    return x, int(np.searchsorted(rows, 0.6 * rows[-1]))


# -- What the camera has to keep -------------------------------------------------

@dataclass
class Region:
    start: tuple              # the formation, plane x0,y0,x1,y1
    whole: tuple              # formation and where the play goes


def play_region(play, ground, ball, away_from_camera, field_length, band=10.0):
    """The ground a play uses, from the ball at the snap plus the tags."""
    x, row = ball
    m = play.meta
    d = ground.dist(row)
    gain = tagged_gain(play, field_length)
    kick = m.get('kickType') if m.get('playType') == 'Kick' else None
    if kick in ('Extra-point', 'Field Goal'):
        ahead, behind = 6, 10
    elif kick == 'Punt':
        ahead, behind = 12, 16
    elif m.get('playType') == 'Pass':
        ahead, behind = max((gain or 0) + 5, 14), 9
    else:
        ahead, behind = max((gain or 0) + 5, 8), max(8, -(gain or 0) + 4)
    side = 0
    if not kick and str(m.get('runDirection') or '').startswith('Wide'):
        # Left and right are the offence's; coming at the camera they're mirrored.
        side = 5 * (-1 if 'Left' in m['runDirection'] else 1) * (1 if away_from_camera else -1)

    def box(dist, shift, half):
        r = float(ground.row(np.clip(dist, -END_ZONE_YD + 2, field_length + END_ZONE_YD - 2)))
        s = float(ground.scale(r))
        cx = ground.along(x, row, r) + shift * s
        return cx - half * s, r - 2.4 * s, cx + half * s, r + 0.6 * s

    sign = -1 if away_from_camera else 1
    core = _union([box(d + sign * -3, 0, 7), box(d + sign * 1, 0, 7)])
    parts = [core, box(d - sign * behind, 0, band * 0.8), box(d, 0, band), box(d + sign * ahead, side, band)]
    return Region(core, _union(parts))


def _union(boxes):
    b = np.array(boxes, float)
    return float(b[:, 0].min()), float(b[:, 1].min()), float(b[:, 2].max()), float(b[:, 3].max())


def visible_share(box, w=PLANE_W, h=PLANE_H):
    x0, y0, x1, y1 = box
    seen = max(0, min(w, x1) - max(0, x0)) * max(0, min(h, y1) - max(0, y0))
    return seen / max(1e-6, (x1 - x0) * (y1 - y0))


def choose_camera(play, region, core_min=0.97, whole_min=0.8):
    """The zoom lens whenever it holds the formation and most of the play."""
    if play.meta.get('kickType') == 'Kickoff' and play.meta.get('playType') == 'Kick':
        return 'wide', 'kickoff'
    core, whole = visible_share(region.start), visible_share(region.whole)
    if core < core_min:
        return 'wide', f'formation leaves the zoom view ({core:.0%} in)'
    if whole < whole_min:
        return 'wide', f'play leaves the zoom view ({whole:.0%} in)'
    return 'zoom', f'{whole:.0%} in the zoom view'


def fit_crop(box, margin=0.0, w=PLANE_W, h=PLANE_H):
    """Smallest 16:9 window holding a box, kept inside the picture."""
    x0, y0, x1, y1 = box
    x0, y0, x1, y1 = max(0, x0 - margin), max(0, y0 - margin), min(w, x1 + margin), min(h, y1 + margin)
    bw, bh = x1 - x0, y1 - y0
    if bw / bh < ASPECT:
        x0, bw = x0 - (bh * ASPECT - bw) / 2, bh * ASPECT
    else:
        y0, bh = y0 - (bw / ASPECT - bh) * 0.45, bw / ASPECT
    f = min(1, w / bw, h / bh)
    bw, bh = bw * f, bh * f
    return (round(float(min(max(0, x0), w - bw)), 1), round(float(min(max(0, y0), h - bh)), 1),
            round(float(bw), 1), round(float(bh), 1))


# -- The whole game --------------------------------------------------------------

def plan_game(project_path, wide_angle, zoom_angle, workers=10):
    """
    Choose a camera and a crop for every play both cameras filmed.

    Returns {'plays': [...], 'ground': {...}, 'link': {...}, 'suspects': {play: why}}.
    Crops are x, y, w, h as fractions of the chosen camera's frame, so they
    apply to the cut clips and to the original recordings alike.
    """
    plays, L = load_plays(project_path, wide_angle, zoom_angle)
    if len(plays) < 10:
        raise ValueError('Too few plays with both end zone cameras.')
    with ProcessPoolExecutor(workers) as ex:
        frames = dict(ex.map(_snap_frames, [(p.number, p.clips) for p in plays]))
        plays = [p for p in plays if all(f is not None for f in frames[p.number].values())]
        step = max(1, len(plays) // 12)
        H, err, n = link_cameras([(frames[p.number]['wide'], frames[p.number]['zoom']) for p in plays[::step]],
                                 executor=ex)
    logger.info(f'Cameras linked: {n} matches, median error {err:.1f}px')

    gray = {p.number: cv2.cvtColor(frames[p.number]['zoom'], cv2.COLOR_BGR2GRAY) for p in plays}
    ref = gray[plays[len(plays) // 2].number]
    shift = {p.number: sway(ref, gray[p.number], PLANE_H // 2) for p in plays}
    masks = {}
    # The wide view drawn on the plane, padded, so one search covers both lenses.
    pad = PLANE_W // 2
    T = np.array([[1, 0, pad], [0, 1, 0], [0, 0, 1.0]])
    size = (PLANE_W + 2 * pad, PLANE_H)
    for p in plays:
        dx, dy = shift[p.number]
        z = cv2.warpAffine(not_grass(frames[p.number]['zoom']), np.float32([[1, 0, pad - dx], [0, 1, -dy]]), size,
                           flags=cv2.INTER_NEAREST)
        w = cv2.warpPerspective(not_grass(frames[p.number]['wide']), T @ H, size, flags=cv2.INTER_NEAREST)
        z[:, :pad], z[:, pad + PLANE_W:] = w[:, :pad], w[:, pad + PLANE_W:]
        masks[p.number] = z
    marks = fixed_marks(list(masks.values()))
    far_row = _far_edge(marks[:, pad:pad + PLANE_W])

    found = {}
    for p in plays:
        m = (masks[p.number] > 0) & ~marks
        m[:max(0, far_row - 25)] = False
        m = cv2.morphologyEx(m.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        g = densest_group(m, 260)
        if g:
            found[p.number] = (g[0] - pad, g[1], m)
    usable = [p for p in plays if p.number in found and p.meta.get('yardLine') is not None
              and p.meta.get('kickType') != 'Kickoff']

    def fit():
        g, direction = fit_ground([(p.meta.get('quarter'), yards_to_goal(p.meta['yardLine'], L),
                                    p.meta.get('possession'), found[p.number][1]) for p in usable], L)
        g.height = fit_height(g, _upright(found))
        g.vanish_x = fit_vanish_x(g, marks[:, pad:pad + PLANE_W], far_row)
        return g, direction

    # Every snap starts between the hash marks. Where that band runs in the
    # picture comes from the plays themselves, and searching only inside it
    # drops benches, officials and a shadow creeping in from the stand.
    ground, home_far = fit()
    for _ in range(3):
        mid = float(np.median([ground.across(found[p.number][0], found[p.number][1]) for p in usable]))
        lane = _lane(ground, mid, size, pad)
        per_yard = 1 / np.maximum(ground.scale(np.arange(PLANE_H, dtype=float)), 5) ** 2
        for p in plays:
            if p.number in found:
                m = found[p.number][2]
                g = densest_group(m * lane, 9 * ground.scale(found[p.number][1]), per_yard)
                if g:
                    found[p.number] = (g[0] - pad, g[1], m)
        ground, home_far = fit()

    out, suspects = [], {}
    for p in plays:
        if (p.meta.get('yardsGained') or 0) < WORST_LOSS_YD:
            suspects[p.number] = f"gain of {p.meta['yardsGained']}"
        away = (p.meta.get('possession') == 'Home') == home_far.get(p.meta.get('quarter'), True)
        row = dict(play=p.number, away_from_camera=away, gain=tagged_gain(p, L))
        if p.meta.get('kickType') == 'Kickoff' and p.meta.get('playType') == 'Kick' or p.number not in found:
            crop = _kickoff_crop(ground, H, L)
            row.update(camera='wide', reason='kickoff' if p.number in found else 'ball not found: check', crop=crop)
            out.append(row)
            continue
        x, y, _ = found[p.number]
        seen = ground.dist(y)
        if p.meta.get('yardLine') is not None:
            t = yards_to_goal(p.meta['yardLine'], L)
            tag = t if away else L - t
            row.update(tag_yd=round(tag, 1), film_yd=round(seen, 1))
            if abs(tag - seen) > TAG_SUSPECT_YD:
                suspects[p.number] = f'yard line says {tag:.0f} yd from the far goal, film shows about {seen:.0f}'
        region = play_region(p, ground, (x, y), away, L)
        camera, reason = choose_camera(p, region)
        dx, dy = shift[p.number]
        if camera == 'zoom':
            box = tuple(np.array(region.whole) + [dx, dy, dx, dy])
        else:
            x0, y0, x1, y1 = region.whole
            c = cv2.perspectiveTransform(np.float32([[[x0, y0]], [[x1, y0]], [[x1, y1]], [[x0, y1]]]),
                                         np.linalg.inv(H))[:, 0]
            box = (*c.min(0), *c.max(0))
        crop = fit_crop(box, margin=12 if camera == 'zoom' else 6)
        row.update(camera=camera, reason=reason, crop=_fraction(crop), ball=[int(x), int(y)])
        out.append(row)
    return {'plays': out, 'suspects': suspects, 'link': {'H': H.tolist(), 'median_error_px': err, 'matches': n},
            'ground': vars(ground), 'home_attacks_far_goal': home_far}


def _fraction(crop):
    x, y, w, h = crop
    return [round(x / PLANE_W, 4), round(y / PLANE_H, 4), round(w / PLANE_W, 4), round(h / PLANE_H, 4)]


def _far_edge(marks):
    """First row below the banners and track that is mostly grass."""
    share = marks.mean(1)
    solid = np.where(share[:PLANE_H // 2] > 0.6)[0]
    return int(solid.max()) if len(solid) else 0


def _lane(ground, mid, size, pad, half=SNAP_LANE_YD):
    """Mask of the ground within `half` yards of the middle of the field."""
    w, h = size
    rows = np.arange(h, dtype=float)[:, None]
    scale = np.maximum(ground.scale(rows), 1e-6)
    yards = (np.arange(w)[None, :] - pad - ground.vanish_x) / scale
    return ((np.abs(yards - mid) <= half) & (rows > ground.horizon + 5)).astype(np.uint8)


def _upright(found):
    blobs = []
    for _, _, m in found.values():
        n, _, st, _ = cv2.connectedComponentsWithStats(m)
        blobs += [(y + h, h) for x, y, w, h, a in st[1:n] if a > 300 and 2.0 < h / w < 3.6]
    return blobs


def _kickoff_crop(ground, H, field_length):
    """The whole width from the kicker to the return, in the wide camera."""
    rows = [float(ground.row(d)) for d in (0, field_length * 0.45)]
    s = [float(ground.scale(r)) for r in rows]
    mid = [ground.along(PLANE_W / 2, rows[0], r) for r in rows]
    x0, x1 = min(m - 22 * k for m, k in zip(mid, s)), max(m + 22 * k for m, k in zip(mid, s))
    c = cv2.perspectiveTransform(np.float32([[[x0, rows[0] - 2.4 * s[0]]], [[x1, rows[1]]]]), np.linalg.inv(H))[:, 0]
    return _fraction(fit_crop((*c.min(0), *c.max(0)), margin=6))
