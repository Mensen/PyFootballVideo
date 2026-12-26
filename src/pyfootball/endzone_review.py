"""
Look through an end zone plan as moving film, and correct it.

    Left / Right    previous / next play        Enter   approve, next to check
    W / Z           wide / zoom camera          R       back to the planned choice
    drag            move the crop               wheel or + / -   zoom
    Space           pause                       Esc     close

Every change is saved to the plan file at once. PlanReview holds the rules and
has no window; run_review is the OpenCV viewer around it.
"""

import json
import os

import cv2
import numpy as np

from pyfootball.endzone import ASPECT, PLANE_H, PLANE_W

VIEW_W, VIEW_H = 1120, 630
SIDE_W, SIDE_H = 400, 225
BAR = 64
MIN_CROP = 0.12


class PlanReview:
    def __init__(self, plan, first=None, last=None):
        self.plan = plan
        self.H = np.array(plan['link']['H'], float)
        self.names = plan.get('cameras') or {'wide': 'Wide', 'zoom': 'Zoom'}
        self.plays = [p for p in plan['plays'] if (first or 0) <= p['play'] <= (last or 10 ** 6)]
        for p in self.plays:
            p.setdefault('planned', {'camera': p['camera'], 'crop': list(p['crop'])})
        self.i = 0

    @property
    def current(self):
        return self.plays[self.i]

    @property
    def left(self):
        return sum(not p.get('approved') for p in self.plays)

    def go(self, step):
        self.i = (self.i + step) % len(self.plays)

    def approve(self):
        """Mark this play done and go to the next one still to check."""
        self.current['approved'] = True
        for k in range(1, len(self.plays) + 1):
            j = (self.i + k) % len(self.plays)
            if not self.plays[j].get('approved'):
                self.i = j
                return

    def _set(self, crop, camera=None):
        x, y, w, h = crop
        w = h = min(1.0, max(MIN_CROP, w, h))      # equal fractions of a 16:9 frame stay 16:9
        x, y = min(max(0, x), 1 - w), min(max(0, y), 1 - h)
        self.current['crop'] = [round(float(v), 4) for v in (x, y, w, h)]
        if camera:
            self.current['camera'] = camera
        self.current['approved'] = False

    def switch(self, camera):
        """The same ground in the other lens, through the fixed link between them."""
        p = self.current
        if p['camera'] == camera:
            return
        if p['planned']['camera'] == camera:
            return self._set(p['planned']['crop'], camera)
        M = self.H if camera == 'zoom' else np.linalg.inv(self.H)
        x, y, w, h = np.array(p['crop']) * [PLANE_W, PLANE_H, PLANE_W, PLANE_H]
        c = cv2.perspectiveTransform(np.float32([[[x, y]], [[x + w, y]], [[x + w, y + h]], [[x, y + h]]]), M)[:, 0]
        (x0, y0), (x1, y1) = c.min(0), c.max(0)
        size = min(1.0, max((x1 - x0) / PLANE_W, (y1 - y0) / PLANE_H))
        cx, cy = (x0 + x1) / 2 / PLANE_W, (y0 + y1) / 2 / PLANE_H
        self._set((cx - size / 2, cy - size / 2, size, size), camera)

    def pan(self, dx, dy):
        x, y, w, h = self.current['crop']
        self._set((x + dx, y + dy, w, h))

    def zoom(self, factor):
        x, y, w, h = self.current['crop']
        n = min(1.0, max(MIN_CROP, w * factor))
        self._set((x + (w - n) / 2, y + (h - n) / 2, n, n))

    def reset(self):
        self._set(self.current['planned']['crop'], self.current['planned']['camera'])


def merge_plans(old, new):
    """A new plan that keeps every play the coach approved or changed. Returns (plan, kept)."""
    kept = {}
    for p in old['plays']:
        planned = p.get('planned')
        if p.get('approved') or planned and (planned['camera'] != p['camera'] or planned['crop'] != p['crop']):
            kept[p['play']] = p
    return {**new, 'plays': [kept.get(p['play'], p) for p in new['plays']]}, sorted(kept)


def save_plan(plan, path):
    with open(path + '.part', 'w', encoding='utf-8') as f:
        json.dump(plan, f, indent=1)
    os.replace(path + '.part', path)


def wheel_delta(flags):
    """Wheel movement, positive away from the user: the signed top half of flags.

    cv2.getMouseWheelDelta does this, but not every OpenCV build has it.
    """
    d = (flags >> 16) & 0xFFFF
    return d - 0x10000 if d & 0x8000 else d


def _crop(frame, crop, size):
    H, W = frame.shape[:2]
    x, y, w, h = crop
    part = frame[int(y * H):max(int(y * H) + 2, int((y + h) * H)), int(x * W):max(int(x * W) + 2, int((x + w) * W))]
    return cv2.resize(part, size, interpolation=cv2.INTER_AREA if part.shape[1] > size[0] else cv2.INTER_CUBIC)


def _text(img, s, at, color=(230, 230, 230), scale=0.55):
    cv2.putText(img, s, at, cv2.FONT_HERSHEY_SIMPLEX, scale, color, 1, cv2.LINE_AA)


def compose(review, frame, stills, describe=''):
    """One picture of the whole window. frame = the playing camera's full frame."""
    p = review.current
    out = np.full((VIEW_H + BAR, VIEW_W + SIDE_W, 3), 32, np.uint8)
    out[:VIEW_H, :VIEW_W] = _crop(frame, p['crop'], (VIEW_W, VIEW_H))
    for k, role in enumerate(('wide', 'zoom')):
        y0 = 30 + k * (SIDE_H + 40)
        on = role == p['camera']
        src = frame if on else stills.get(role)
        _text(out, f"{review.names[role]} ({role}){'  - selected' if on else '  - press ' + role[0].upper()}", (VIEW_W + 10, y0 - 8),
              (90, 220, 90) if on else (170, 170, 170))
        if src is None:
            continue
        small = cv2.resize(src, (SIDE_W, SIDE_H), interpolation=cv2.INTER_LINEAR)
        if on:
            x, y, w, h = p['crop']
            cv2.rectangle(small, (int(x * SIDE_W), int(y * SIDE_H)),
                          (int((x + w) * SIDE_W) - 1, int((y + h) * SIDE_H) - 1), (0, 220, 255), 2)
        out[y0:y0 + SIDE_H, VIEW_W:VIEW_W + SIDE_W] = small
    changed = p['camera'] != p['planned']['camera'] or p['crop'] != p['planned']['crop']
    state = 'APPROVED' if p.get('approved') else 'to check'
    _text(out, f"Play {p['play']}   {describe}", (12, VIEW_H + 24), scale=0.65)
    _text(out, f"{state}{' (changed)' if changed else ''}   {review.left} left", (VIEW_W + 10, VIEW_H + 24),
          (90, 220, 90) if p.get('approved') else (0, 200, 255), 0.6)
    _text(out, 'Enter approve   Left/Right play   W wide   Z zoom   drag move   wheel zoom   R reset   Space pause   Esc close',
          (12, VIEW_H + 50), (160, 160, 160))
    _text(out, str(p.get('reason', '')), (VIEW_W + 10, 30 + 2 * (SIDE_H + 40) + 10), (160, 160, 160), 0.45)
    return out


def describe_play(meta):
    kind = meta.get('kickType') or meta.get('playType') or 'untagged'
    down = f"{meta['down']} & {meta.get('distance', '?')}" if meta.get('down') else ''
    gain = f"gain {meta['yardsGained']}" if meta.get('yardsGained') is not None else ''
    return '   '.join(s for s in (f"Q{meta.get('quarter', '?')}", str(meta.get('possession') or ''), down, kind, gain,
                                  str(meta.get('result') or '')) if s)


def run_review(plan, plan_path, plays, first=None, last=None):
    """Open the viewer. `plays` = {number: endzone.Play}, for the clip files and tags."""
    review = PlanReview(plan, first, last)
    if not review.plays:
        raise ValueError('No planned plays in that range.')
    win = 'End zone review'
    cv2.namedWindow(win, cv2.WINDOW_AUTOSIZE)
    drag = {'at': None}
    dirty = [False]

    def mouse(event, x, y, flags, _):
        w, h = review.current['crop'][2:]
        if event == cv2.EVENT_LBUTTONDOWN and x < VIEW_W and y < VIEW_H:
            drag['at'] = (x, y)
        elif event == cv2.EVENT_MOUSEMOVE and drag['at']:
            review.pan((drag['at'][0] - x) / VIEW_W * w, (drag['at'][1] - y) / VIEW_H * h)
            drag['at'], dirty[0] = (x, y), True
        elif event == cv2.EVENT_LBUTTONUP:
            drag['at'] = None
        elif event == cv2.EVENT_MOUSEWHEEL:
            review.zoom(0.94 if wheel_delta(flags) > 0 else 1 / 0.94)
            dirty[0] = True

    cv2.setMouseCallback(win, mouse)
    loaded, cap, frame, stills, paused = None, None, None, {}, False
    delay, due = 40, 0.0
    while True:
        p = review.current
        if loaded != (p['play'], p['camera']):
            if loaded is None or loaded[0] != p['play']:
                stills = {}
                for role, c in plays[p['play']].clips.items():
                    s = cv2.VideoCapture(c['path'])
                    s.set(cv2.CAP_PROP_POS_MSEC, c['snap'] * 1000)
                    ok, stills[role] = s.read()
                    s.release()
                    if not ok:
                        stills[role] = None
            if cap:
                cap.release()
            cap = cv2.VideoCapture(plays[p['play']].clips[p['camera']]['path'])
            delay = int(1000 / (cap.get(cv2.CAP_PROP_FPS) or 25))
            loaded, frame = (p['play'], p['camera']), None
        now = cv2.getTickCount() / cv2.getTickFrequency() * 1000
        if now - due > 500:        # a new clip, or a pause: start the clock again
            due = now
        if not paused or frame is None:
            ok, f = cap.read()
            if ok:
                frame = f
            else:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, f = cap.read()
                if not ok and frame is None:
                    frame = np.zeros((PLANE_H, PLANE_W, 3), np.uint8)
        cv2.imshow(win, compose(review, frame, stills, describe_play(plays[p['play']].meta)))
        due += delay
        now = cv2.getTickCount() / cv2.getTickFrequency() * 1000
        while not paused and now - due > delay:     # stay at real speed on a busy machine
            cap.grab()
            due += delay
        key = cv2.waitKeyEx(max(1, int(due - now)))
        if cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
            break
        low = key & 0xFF if key >= 0 else -1
        if key == 2424832:
            review.go(-1)
        elif key == 2555904:
            review.go(1)
        elif low == 13:
            review.approve()
            dirty[0] = True
        elif low in (ord('w'), ord('z')):
            review.switch('wide' if low == ord('w') else 'zoom')
            dirty[0] = True
        elif low == ord('r'):
            review.reset()
            dirty[0] = True
        elif low in (ord('+'), ord('=')):
            review.zoom(0.94)
            dirty[0] = True
        elif low == ord('-'):
            review.zoom(1 / 0.94)
            dirty[0] = True
        elif low == ord(' '):
            paused = not paused
        elif low == 27:
            break
        if dirty[0] and not drag['at']:
            save_plan(plan, plan_path)
            dirty[0] = False
    if dirty[0]:
        save_plan(plan, plan_path)
    if cap:
        cap.release()
    cv2.destroyAllWindows()
    return review.left
