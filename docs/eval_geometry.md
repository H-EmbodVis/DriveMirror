# Geometry and ego-trajectory evaluation (CD, AbsRel, δ1, ADE, FDE)

| metric | what it measures |
|---|---|
| **CD** (m) | front-view Chamfer distance between recorded LiDAR returns and a virtual LiDAR scan of the delivered `scene.blend` |
| **AbsRel**, **δ1** | depth error between the two point sets, projected into the recorded front camera |
| **ADE**, **FDE** (m) | rear-axle trajectory error of the rendered camera path (V2C only) |

Code: `drivemirror/eval/geometry/` and `drivemirror/eval/ego/`.

## 1. Requirements

- `pip install -e ".[geometry]"` (or `".[all]"`).
- `ffprobe` on `PATH`, or set `FFPROBE`.
- Blender 5.2: `--blender PATH`, `$BLENDER`, or `blender` on `PATH`. The scan runs on the CPU; no GPU needed.
- Blender threads per probe: 2 by default (`--threads` or `$DRIVEMIRROR_BLENDER_THREADS`). Results do not depend on it.
- nuScenes: building the index reads `v1.0-trainval/sample_data.json` once (~25 s, ~4.5 GB RAM; less with `ijson` installed).

## 2. Evaluation references

`drivemirror data prepare ... --with-eval` writes the references (dataset roots: [data.md](data.md)):

```
$DATA_ROOT/<task>/<case_id>/eval/
  lidar/reference.json   camera model (1280x720), LiDAR/camera mounts, scanner, per-frame status
  lidar/points.npz       frame_000000, frame_000048, frame_000096, frame_000144, frame_000191 (float64, metres)
  ego_poses.json         recorded rear-axle poses at the 192 video-frame times
```

- **Frames.** The five scored frames are 0, 2, 4, 6 s and the last frame (frames 0, 48, 96, 144, 191 at 24 fps).
- **Points** are in the front camera at that frame's capture time, OpenCV axes (+X right, +Y down, +Z forward).
- A frame with no recorded sweep within 50 ms of the camera frame is stored as `undefined` and skipped.

Extra raw files read, on top of the task inputs in [data.md](data.md):

| dataset | files | LiDAR source |
|---|---|---|
| PhysicalAI-AV | `lidar/lidar_top_360fov/*.chunk_XXXX.zip`, `labels/egomotion/*.chunk_XXXX.zip`, front-camera timestamps, calibration parquets (needs `DracoPy`) | `lidar_top_360fov` spin, motion-compensated to the camera time with egomotion |
| NAVSIM | `navsim_logs/<split>/<log_name>.pkl`, nuPlan v1.1 log DB `<log_name>.db`, `sensor_blobs/<log_name>/MergedPointCloud/*.pcd` | merged 5-LiDAR sweep, ego box removed; scanner is a virtual LiDAR at the rear axle |
| nuScenes | `samples/LIDAR_TOP/*.pcd.bin`, `sweeps/LIDAR_TOP/*.pcd.bin`, `v1.0-trainval` metadata | `LIDAR_TOP` sweep, ego box removed; scanner is the recorded `LIDAR_TOP` mount |

The nuPlan DB is looked up under `--nuplan-db-root` (`<log_name>.db`, `<split>/<log_name>.db` or
`splits/<split>/<log_name>.db`), then at `<nuplan>/nuplan-v1.1/splits/<split>/<log_name>.db` next to
`--nuplan-sensor-root <nuplan>/nuplan-v1.1/sensor_blobs`.

## 3. Protocol

**Checkpoints.** 0, 2, 4, 6 s and the last frame of the delivered `render.mp4` (from its ffprobe timestamps), each
mapped to the nearest reference frame.

**Virtual scan.** Blender opens `scene.blend` read-only. At each checkpoint it mounts the recorded LiDAR on the
agent's **active camera** and casts every recorded return direction (plus "no-return" rays used only for
occlusion) against all render-visible geometry within 50 m. Only the agent's camera *pose* is used; projections
always use the **recorded** camera model (f-theta for PhysicalAI, pinhole otherwise).

**CD**

1. Keep points with 0.5 m < range ≤ 50 m from the LiDAR origin.
2. Front-visible scope: keep points that project into the recorded front image and are not occluded (another point
   within 2 px is nearer by more than max(0.5 m, 5 %)).
3. `CD = ½ (mean_a min(d_a, τ) + mean_r min(d_r, τ))`, nearest-neighbour distances capped at **τ = 5 m**.
   An empty scan scores 5 m; a frame with < 50 reference points is undefined.
4. Case value = mean over defined frames. A `full` scope (no visibility filter) is also stored and feeds the depth metrics.

**AbsRel / δ1**

1. Project both `full`-scope clouds into the recorded camera at the delivered video size (1280×720); nearest point
   per pixel, same occlusion filter, planar depth, no hole filling.
2. `AbsRel = mean |p − g| / g`, `δ1 = mean(max(p/g, g/p) < 1.25)` over pixels valid in **both** maps, with
   **no scale or shift alignment**.
3. Case value = mean over images with shared pixels. A case with no shared pixel in any image has no AbsRel / δ1.

**ADE / FDE** (V2C)

1. Sample the agent's active camera at every `render.mp4` timestamp inside the reference interval and convert it to
   the rear axle with the recorded camera-to-ego mount.
2. Interpolate the recorded poses to the same times (no extrapolation).
3. Express both trajectories in the dataset's initial ego frame at t0.
4. ADE = mean horizontal (xy) error over all samples; FDE = error at the last compared sample.

## 4. Commands

```bash
# references (once)
drivemirror data prepare --task all --with-eval \
    --physicalai-root "$PHYSICALAI_ROOT" --navsim-root "$NAVSIM_ROOT" \
    --nuplan-sensor-root "$NUPLAN_SENSOR_ROOT" --nuscenes-root "$NUSCENES_ROOT" --out "$DATA_ROOT"

# per-case evaluation; submissions at $SUB_ROOT/<agent>/<task>/<case_id>/{scene.blend,render.mp4}
drivemirror eval geometry run --data "$DATA_ROOT" --submissions "$SUB_ROOT" --agent claude-opus-5.5 \
    --task v2c --out "$RUN_ROOT" --blender "$BLENDER" --workers 4
drivemirror eval ego run --data "$DATA_ROOT" --submissions "$SUB_ROOT" --agent claude-opus-5.5 \
    --task v2c --out "$RUN_ROOT" --blender "$BLENDER" --workers 4

# per-agent tables
drivemirror eval geometry aggregate --results "$RESULTS" --task v2c   # CD, AbsRel (%), delta1 (%)
drivemirror eval ego aggregate --results "$RESULTS" --task v2c        # ADE, FDE
drivemirror eval geometry aggregate --runs "$RUN_ROOT" --task v2c --write-csv "$RESULTS/v2c/geometry.csv"
drivemirror eval ego aggregate --runs "$RUN_ROOT" --task v2c --write-csv "$RESULTS/v2c/ego.csv"
```

Key flags:

| flag | commands | meaning |
|---|---|---|
| `--case ID` | run, aggregate | restrict to cases (repeatable; default: every submitted case) |
| `--overwrite` | run | recompute cases that already have `metrics.json` |
| `--timeout S` | run | seconds per Blender probe |
| `--save-clouds` | geometry run | also write `point_clouds.npz` |
| `--keep-work` | geometry run | keep the ray file sent to Blender |
| `--exclude-object NAME` | geometry run | ignore a Blender object in the scan (repeatable) |
| `--agent`, `--format {md,json}` | aggregate | filter agents, output format |

Python: `drivemirror.eval.geometry.aggregate.summarize(results, task)` returns
`{agent: {"cd_m", "absrel", "delta1", "n_cd", "n_depth"}}` (percentages for depth);
`drivemirror.eval.ego.aggregate.summarize(results, "v2c")` returns `{agent: {"ade_m", "fde_m", "n_ego"}}`.

## 5. Outputs

```
$RUN_ROOT/<agent>/<task>/<case_id>/geometry/
  metrics.json       status, cd_m, absrel, delta1, per-frame Chamfer (front_visible, full), per-image depth
  work/              scan_request.json, scan_probe.json, scan_blender.log, ranges.npz
  point_clouds.npz   with --save-clouds
  error.json         instead of metrics.json when the case failed
$RUN_ROOT/<agent>/<task>/<case_id>/ego/
  metrics.json       status, ade_m, fde_m, sample_count, per-sample xy errors
  trajectories.npz   reference / candidate rear-axle poses
```

Results CSVs (from `drivemirror results collect` or `aggregate --runs ... --write-csv`), one row per agent and case:

| file | columns |
|---|---|
| `$RESULTS/<task>/geometry.csv` | `agent,case_id,status,cd_m,absrel,delta1` |
| `$RESULTS/v2c/ego.csv` | `agent,case_id,status,ade_m,fde_m` |

- `absrel` and `delta1` are fractions in the CSVs; `summarize` and the CLI print percentages.
- Status `ok` = evaluated; `missing` (no submission) and `failed` rows are skipped.
- Agent means are over cases with a value, so an agent's depth columns can average fewer cases than CD.

## 6. Notes

- `scene.blend` must keep its animation, active camera and render visibility. The evaluation never modifies it and
  checks that it is unchanged afterwards.
- `render.mp4` must be 192 frames at 24 fps (`drivemirror gen check`); a shorter video leaves its last checkpoint
  undefined.
- NAVSIM: the agent's own ego-vehicle geometry is excluded from the scan, including any object with custom
  property `drivemirror_role` set to `ego_vehicle`.
