# End zone planner

`pyfootball.endzone` picks one end zone camera and one crop per play, for a game
filmed with a wide and a zoom lens on the same tripod and tagged in SnapStudio.

```
python scripts/endzone_game.py plan   <settings.json>   # choose cameras and crops (no video written)
python scripts/endzone_game.py review <settings.json>   # watch and correct them
python scripts/endzone_game.py build  <settings.json>   # cut, and assemble a new SnapStudio game
```

The script's docstring shows the settings file. `build` works before or after a
review; run again, it cuts only the clips whose camera or crop changed. `plan`
can be run again too: plays you approved or changed keep your choice.

`autocrop.py` finds the action from motion alone. That fails on film where the
turf shimmers (phone sharpening), a shadow crosses the field, or wind moves the
tripod. Here the tags say where the play goes, and the picture only has to show
where the ball is at the snap.

| Known from | Used for |
|---|---|
| Snap mark | the one frame to search, with the formation set |
| Yard line, all plays together | the curve from picture row to yards, and which way each team drives in each quarter |
| Gain, touchdown, next snap's spot | how far the crop must reach |
| Possession | whether the play comes at the camera or goes away from it |
| Play type, run direction | extra room for passes, kicks and wide runs |
| Same tripod | one homography from wide to zoom for the whole game |

- **Snaps start between the hash marks**, so the ball is searched for only in a
  lane 13 yards either side of the middle, measured from the plays themselves.
- **Crowds are weighed in square yards.** In pixels, one official near the
  camera outweighs a formation at the far end.
- **Finding the play and framing it are separate.** The lane above only finds the
  ball. The crop then holds the ground the play covers and the players connected
  to it; someone more than 6 yards from everyone nearer the ball (a split
  receiver, an official) doesn't widen it.
- **Loose rather than tight.** A viewer can zoom in on a clip but never out, so
  every crop gets 20% more width than the play needs, and keeps at least 1920
  recorded pixels in the zoom lens and 1280 in the wide one before that.
- **The zoom lens wins** when it holds 90% of the formation and 75% of the play.
  The bar is below 100% because the zoom has about three times the pixels on the
  same ground. A deep pass doesn't count against it: the sideline shows the catch.
- **Kickoffs stay wide**: the wide lens, at just over half its width.

These defaults were set against one coach's review of a quarter (39 plays, 23
changed): the lens agreed on all 23, and the crops held 9/10 of what was kept.
- **Crops are fractions of the frame**, so they apply to the cut clips and to
  the original recordings.
- **Suspect tags** are reported: a yard line more than 7 yards from where the
  film shows the ball, or a loss of more than 20.

Limits: grass is recognised by colour (green turf in daylight, tried on one
game); a team in green would vanish into it. Both cameras must stay put for the
whole game, apart from sway.

## Review (`endzone_review.py`)

Plays each clip through its crop, beside both full pictures. Keys are listed in
the window. Every change is saved to the plan at once, and a changed play goes
back to "to check". Switching camera keeps the same ground in view, through the
link between the lenses.

## Build (`endzone_cut.py`)

- Clips are cut from the **original recordings**, starting at the same instant
  as the play clip they replace, so snap marks still fit.
- **Softened turf** (`"soften": true`): grass is found by hue, steadied over time
  and slightly blurred; players are left alone. Phone sharpening makes turf
  shimmer, and at constant quality that shimmer was most of the file.
- Never enlarged, at most 1920 wide, QP 26, one keyframe a second, no sound, and
  none of the phone's own data (GPS location, device, time of day).
- The new game has its own id and no filing, plays numbered from 1, and the
  first play's score as a fix point (`scoreAnchor`); otherwise SnapStudio counts
  the score from 0-0.
- An existing project file is updated, never replaced: tags and drawings made in
  SnapStudio since the last build are kept. Close the game there first, or its
  autosave can overwrite the update.
