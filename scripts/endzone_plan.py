"""Choose the end zone camera and crop for every play of a SnapStudio game.

    python scripts/endzone_plan.py <project.snapstudio.json> <wide angle id> <zoom angle id> <plan.json>

Reads the project and its cut clips, writes only the plan. See docs/endzone.md.
"""

import json
import logging
import sys

from pyfootball.endzone import plan_game


def main():
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    project, wide, zoom, out = sys.argv[1:]
    plan = plan_game(project, wide, zoom)
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(plan, f, indent=1)
    n = sum(p['camera'] == 'zoom' for p in plan['plays'])
    print(f"{len(plan['plays'])} plays: {n} zoom, {len(plan['plays']) - n} wide -> {out}")
    for play, why in plan['suspects'].items():
        print(f'  check the tags on play {play}: {why}')


if __name__ == '__main__':
    main()
