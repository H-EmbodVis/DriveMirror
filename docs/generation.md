# Generation: prompts, workspaces, deliverables and the format checker

A coding agent rebuilds an 8 s driving clip as a Blender 5.2 scene in native `bpy` and renders it.

| Task | Inputs (`input/`) |
|---|---|
| **V2C** (video to code) | `reference.mp4`, `camera_calibration.json` |
| **IT2C** (image + text to code) | `first_frame.png`, `description.md`, `camera_calibration.json`, `ego_trajectory.json` |

## 1. Prompt

Each case gets a single `prompt.md`, built from the templates in `drivemirror/generation/prompts/` (index and
rendered examples: [prompts/](../prompts/README.md)). `--no-mcp` leaves out the Blender MCP note.

```bash
drivemirror gen prompt --task it2c --case navsim_it2c_009 --data $DATA_ROOT --out prompt.md
```

## 2. The workspace

```bash
drivemirror gen stage --task v2c --case v2c_003 --data $DATA_ROOT --out work/v2c_003   # --overwrite, --no-mcp
```

```text
work/v2c_003/
  prompt.md             the complete prompt
  task.json             track, input_condition, render, blender[, first_frame, ego_trajectory]
  check_submission.py   the format checker (section 5)
  input/                copied from $DATA_ROOT/<task>/<case>/input/
  output/               empty; the agent writes here
```

The [Harbor](harbor.md) tasks package this workspace with `blender` 5.2, `python3`, `ffmpeg` and `ffprobe`.

## 3. Timing and coordinates

- **Render:** 1280x720, 24 fps, 192 frames, H.264. Frame *f* (1-based) = clip time (*f* - 1)/24 s; IT2C frame 1 =
  `first_frame.png`.
- **Ego trajectory:** `ego_matrix_world`, 4x4 ego-to-world, at `times_seconds` 0, 0.5, ..., 8.0. World: +X initial
  forward, +Y left, +Z up. Interpolate (linear + SLERP), never extrapolate.
- **Calibration** (1280x720 grid): `ftheta` has `cx`, `cy`, `fw_polynomial_ascending`, `bw_polynomial_ascending`;
  `pinhole` has `fx`, `fy`, `cx`, `cy`. `camera_to_ego` maps the Blender camera frame (looks along -Z, +Y up) to the
  ego frame (+X forward, +Y left, +Z up, rear-axle origin; height in `ego_frame.origin`).

## 4. Deliverables

All in `output/`:

| File | Content |
|---|---|
| `build.py` (+ helpers) | rebuilds the scene without reading `input/`; saves `scene.blend`, renders `render.mp4`. Run from the workspace root: `blender --factory-startup -b -t 8 --python-exit-code 2 --python output/build.py` |
| `scene.blend` | animated scene, **Cycles**; camera parented to an ego rig |
| `render.mp4` | H.264, 1280x720, 24 fps, 192 frames |
| `world.json` | scene declaration (below) |
| `observations.md`, `report.md` | agent notes and method |

### world.json (`drivemirror-scene/1`)

```json
{
  "schema": "drivemirror-scene/1",
  "units": "metres and seconds; Blender world axes, Z up",
  "fps": 24, "frame_count": 192,
  "camera": {"object": "EgoCamera", "lens_model": "fisheye", "notes": "..."},
  "actors": [{"actor_id": "cyclist_1", "root_object": "Cyclist_1", "semantic_type": "vehicle",
              "category": "cyclist", "role": "key", "description": "..."}],
  "events": [{"name": "cyclist emerges", "t_start": 1.2, "t_end": 1.6, "actors": ["cyclist_1"], "description": "..."}],
  "uncertain": ["exact truck length"]
}
```

Rules: an actor is its `root_object` plus descendants, no object in two actors; `semantic_type` is `vehicle`,
`pedestrian` or `object`; `role` is `key` or `context` (at least one `key`); events need
0 <= `t_start` <= `t_end` <= 8. Positions and motion are read from `scene.blend`.

## 5. Format checker

`drivemirror/generation/checker.py` (= `check_submission.py`) checks format only.

| Level | Raised when | Effect |
|---|---|---|
| Gate error | `build.py`, `scene.blend` or `render.mp4` missing; wrong size, frame count or fps; `scene.blend` does not open; not Cycles | unscorable |
| Format error | other deliverable missing; invalid `world.json`; declared camera/actor root missing or shared; wrong scene fps or frame range | no world-dependent metrics |
| Complete | all six deliverables exist | |

```bash
drivemirror gen check $SUB_ROOT/gpt-6.1-sol --task v2c --jobs 8          # delivery, SUB/<agent> or SUB/<agent>/<task>
drivemirror gen check $SUB_ROOT/gpt-6.1-sol --task it2c --case it2c_093 --json check.json
python3 check_submission.py                                             # inside a workspace
```

Needs `ffprobe` and Blender 5.2 (`--blender`, `$BLENDER` or PATH; `--no-blend` skips the scene probe). Prints
`OK`, `INCOMPLETE`, `FORMAT-ERRORS` or `UNSCORABLE` per case; exits 0 only if all are OK and complete.

## 6. From Harbor trials to a submissions root

`drivemirror gen collect` writes `$SUB_ROOT/<agent>/<task>/<case_id>/`; see [harbor.md](harbor.md#collect).
