# End zone planner

`pyfootball.endzone` picks one end zone camera and one crop per play, for a game
filmed with a wide and a zoom lens on the same tripod and tagged in SnapStudio.
Run it with `scripts/endzone_plan.py`; it writes a plan and no video.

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
- **The zoom lens wins** when it holds 97% of the formation and 80% of the play.
  Kickoffs always use the wide lens.
- **Crops are fractions of the frame**, so they apply to the cut clips and to
  the original recordings.
- **Suspect tags** are reported: a yard line more than 7 yards from where the
  film shows the ball, or a loss of more than 20.

Limits: grass is recognised by colour (green turf in daylight, tried on one
game); a team in green would vanish into it. Both cameras must stay put for the
whole game, apart from sway.
