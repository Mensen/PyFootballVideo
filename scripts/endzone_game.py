"""One end zone clip per play, and a new SnapStudio game made from them.

    python scripts/endzone_game.py plan    <settings.json>
    python scripts/endzone_game.py review  <settings.json>
    python scripts/endzone_game.py build   <settings.json>

`plan` can be run again: plays you approved or changed keep your choice. Close the
review window first. `build` can run before or after a review, and run again it
cuts only what changed.
Settings (paths are relative to the settings file):

    {"project": "...\\project.snapstudio.json", "wide": "ez1", "zoom": "ez2", "sideline": "sideline",
     "plan": "endzone_plan.json", "out": ".", "name": "Demo Q3", "first": 64, "last": 102, "soften": true}

See docs/endzone.md.
"""

import json
import logging
import os
import sys

from pyfootball.endzone import load_plays, plan_game
from pyfootball.endzone_cut import build_game
from pyfootball.endzone_review import merge_plans, run_review, save_plan


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ('plan', 'review', 'build'):
        sys.exit(__doc__)
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    step, settings_path = sys.argv[1:]
    with open(settings_path, encoding='utf-8') as f:
        s = json.load(f)
    here = os.path.dirname(os.path.abspath(settings_path))
    project, plan_path, out = (os.path.join(here, s[k]) for k in ('project', 'plan', 'out'))

    if step == 'plan':
        plan = plan_game(project, s['wide'], s['zoom'])
        if os.path.exists(plan_path):
            with open(plan_path, encoding='utf-8') as f:
                plan, kept = merge_plans(json.load(f), plan)
            print(f'Kept your review of plays {kept}' if kept else 'No reviewed plays to keep')
        save_plan(plan, plan_path)
        for play, why in plan['suspects'].items():
            print(f'check the tags on play {play}: {why}')
        print(f"{len(plan['plays'])} plays planned -> {plan_path}")
        return
    with open(plan_path, encoding='utf-8') as f:
        plan = json.load(f)
    if step == 'review':
        plays = {p.number: p for p in load_plays(project, s['wide'], s['zoom'])[0]}
        left = run_review(plan, plan_path, plays, s.get('first'), s.get('last'))
        print(f'{left} plays still to check.' if left else 'All plays approved. Now run: build')
        return
    r = build_game(project, plan, out, s['name'], {'wide': s['wide'], 'zoom': s['zoom']}, s['sideline'],
                   s['first'], s['last'], soften=s.get('soften', True))
    print(f"{r['cut']} clips cut, {r['kept']} already up to date -> {r['project']}")


if __name__ == '__main__':
    main()
