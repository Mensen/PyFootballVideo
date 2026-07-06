# SnapStudio projects (`.snapstudio.json`)

SnapStudio is a JSON play-marking format produced by a separate app. One project
file describes one or more **continuous** source videos (one per camera angle)
plus a list of plays carrying football metadata. The splitter cuts individual
play clips directly from the continuous source.

## File shape

```jsonc
{
  "version": "2.2",
  "game":    { "name": "vsPirates_SL_1H", "level": "college", ... },
  "angles":  [ { "id": "sideline", "label": "Sideline" } ],
  "sources": [ { "id": "src-...", "angleId": "sideline",
                 "kind": "continuous", "name": "vsPirates_SL_1H.MP4" } ],
  "plays":   [ {
      "order": 1, "label": "Play 1",
      "metadata": { "down": 1, "distance": 10, "yardLine": -22, "quarter": 1,
                    "playType": "Kick", "possession": "Home", ... },
      "clips": { "sideline": { "sourceId": "src-...",
                               "startTime": 22.64, "endTime": 31.28,
                               "view": { "zoom": ..., "cx": ..., "cy": ... } } }
  } ],
  "annotations": []
}
```

Editing-only fields (`cascadeForward`, `cascadeBackward`, `cascadeQuarterFrom`,
`scoreEffect`, `view`) are ignored for cutting.

## How the splitter consumes it

- `parse_snapstudio(json_path)` → `{game_name, angles:[{angle_id, label, video_path, events}]}`.
  Each angle's source video is resolved against the **project file's own
  directory** (`name` is a bare filename).
- `split_snapstudio(json_path, output_folder=None)` cuts each angle into its own
  `"<game> <Angle> Clips"` folder via the shared `_process_clips` loop, so
  interrupted-clip protection, `reencode`, and `encoding_preset` all apply.
  Output defaults to the project's directory. Returns a **list** of folders.
- `process_video(snapstudio_path=...)` dispatches to `split_snapstudio`.
- CLI: splitter menu option 6.

## Time units

Clip times are **seconds** (float). Converted to the event-dict millisecond
strings the rest of the pipeline expects:

```
Position = round(startTime * 1000)
Duration = round((endTime - startTime) * 1000)
```

Because `endTime` is explicit, set `buffer = 0` (the CSV default of 0.5 adds an
unwanted tail). Plays with non-positive duration are skipped.

## Metadata mapping

`_map_snapstudio_metadata` maps `metadata` onto the event-dict keys used for clip
naming and `.dartclip` categories:

| event key | source | notes |
|---|---|---|
| `Name` | `order` | **not `label`** — see gotcha below |
| `Down` | `down` | |
| `DIST` | `distance` | |
| `Play Type` | `playType` | Run / Pass / Kick |
| `RESULT` | `result` | |
| `ODK` | `possession` + `playType` | `Kick → K`; possession == `team_side` `→ O`, else `→ D` |
| *(verbatim)* | every other field | carried through (e.g. `yardLine`, `quarter`, `passType`) so dartclips stay rich |

Config keys this adds: `team_side` (default `'Home'` — which side is "us" for ODK)
and `play_number_offset` (added to the metadata-derived play number).

## Numbering across multiple files (e.g. 1st/2nd half)

Each half is a separate project file whose `order`/`label` restart at 1. To
continue numbering, set `play_number_offset` to the previous file's play count:

```python
VideoSplitter({'clip_naming': 'metadata', 'play_number_offset': 69})  # 2H after a 69-play 1H
```

`_build_clip_name` adds the offset to the metadata-derived number, so 2H Play 1
becomes `Play_070_...`. In the CLI (option 6) this is the "First play number"
prompt (offset = first − 1). Multi-angle splits within one file reuse the same
numbering across angles, so `Play_001` is the same play in every angle.

## perPlay project output

After splitting, `split_snapstudio` also writes a **perPlay** project that
references the cut clips (config `write_snapstudio_project`, default on;
`build_perplay_project()` / `write_perplay_project()` expose it directly). It is
the same format flipped from continuous to per-file:

- each angle source becomes `kind: "perPlay"` with a `clips` array of
  `{id, key, name, duration, fps}` — `name` is the **actual cut filename** and
  `key` is its **filename number** (so a 2nd-half `Play_070…` gets key `70`,
  not the per-half order `1`)
- each play's clip is rewritten to `{sourceId, clipKey, startTime: 0, endTime: 0}`
  (the whole file is the play), preserving any `calibration`/`view`
- each play's `id` is reassigned to **`play-<clipNumber>`** (the same number as
  the source clip `key`); `cascade*` and annotation `playId` refs are remapped to
  match. This is required: the app's *reconcile* links a play to its file by the
  numeric part of `play.id` → source clip `key`. The continuous file's
  timestamp-style ids (`play-1782…-x9k`) match nothing, so every play loads
  `missing: true` and the folder rescan re-imports the files as fresh,
  metadata-less plays (the duplicate set).
- `game`, `angles` (with a `folderName`), and `annotations` carry through;
  durations are `endTime - startTime + buffer`
- written as **`project.snapstudio.json`** — the app only loads a project file
  with that exact name, placed at the root containing the angle folders
- `_folderName` is set to the output folder's basename (`write_perplay_project`
  does this); the app warns if it differs from the folder you actually open
  (harmless — you can continue — but matching it avoids the prompt)

**Multi-file games (e.g. 1st/2nd half → one clips folder).** To produce a single
whole-game project, build each half with its `play_number_offset`, then
concatenate the `clips` arrays and plays, unify the `sourceId`, set each angle's
`folderName` to the shared folder, renumber `order`/`label` 1..N, and offset the
later half's `quarter`. Keys already carry the global filename number, so they
stay correct across the join. (See `scripts/` / the merge recipe; not yet a
library method.)

## Gotchas

- **Number from `order`, never `label`.** `label` is free display text and goes
  stale/duplicate when plays are reordered in the app (`order` stays canonical
  and contiguous). The parser sets `Name = "Play {order}"` for this reason. If a
  stale label slips through, clips still cut and number correctly.
- **Per-half files restart `quarter` at 1.** When combining halves (e.g. a single
  Hudl import list), add an offset so the 2nd half reads as Q3/Q4. Note the app
  may not mark the Q3→Q4 boundary at all — that split can't be recovered from the
  data, only the half offset.
- **`view` (zoom/pan) is ignored.** It's a virtual-camera crop, a separate
  feature from cutting.
- **The app only opens `project.snapstudio.json`.** A perPlay project under any
  other filename silently shows no plays. It must sit at the root that contains
  the per-angle `folderName` directories.
