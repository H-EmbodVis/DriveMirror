# Data: benchmark scenes and task inputs

No source data is redistributed. The repository ships:

- `data/benchmark/{v2c,it2c}_scenes.csv`: 100 + 100 clips (8 s each) as public-dataset identifiers
  ([columns](../data/benchmark/README.md)).
- `data/annotations/it2c_descriptions/<case_id>.md`: the IT2C scene descriptions.
- `data/annotations/navsim_frames/<case_id>.json`: nuPlan image tokens and timestamps of each NAVSIM clip.

`drivemirror data prepare` rebuilds the task inputs from your local copy of the datasets.

| | PhysicalAI-AV | NAVSIM / nuPlan | nuScenes |
|---|---|---|---|
| scenes (V2C / IT2C) | 60 / 60 | 20 / 20 | 20 / 20 |
| front camera | `camera_front_wide_120fov`, 30 Hz MP4, f-theta (hood visible) | `CAM_F0`, ~10 Hz JPEG, pinhole | `CAM_FRONT`, 11-12 Hz JPEG (key frames + sweeps), pinhole |
| ego origin | rear axle on the road | rear axle at axle height (road ~0.3 m below) | rear axle on the road |

Every task video is 1280x720, 24 fps, 192 frames (8 s), H.264 yuv420p, CRF 20.

## Setup

```bash
pip install -e ".[data]"        # pandas, pyarrow, scipy, huggingface-hub (hf command), ...
ffmpeg -version                 # ffmpeg with libx264 on PATH, or set FFMPEG / FFPROBE
drivemirror data list --task it2c
drivemirror data list --raw-files [--with-eval] [--task ...] [--dataset ...] > raw_files.tsv   # exact public files needed
```

`--with-eval` adds the files for the evaluation references (LiDAR, ego poses, side cameras), marked *eval* below.

## 1. Download

You download each dataset yourself under its own terms.

| dataset | source | access |
|---|---|---|
| PhysicalAI-AV | Hugging Face `nvidia/PhysicalAI-Autonomous-Vehicles` | gated: accept the terms, then `hf auth login` |
| NAVSIM logs (OpenScene v1.1 metadata) | Hugging Face `OpenDriveLab/OpenScene` or the NAVSIM download scripts | public |
| nuPlan v1.1 sensor blobs and log databases | <https://www.nuscenes.org/nuplan> | free account + nuPlan licence |
| nuScenes v1.0-trainval | <https://www.nuscenes.org/nuscenes#download> | free account + nuScenes terms |

### PhysicalAI-AV

Files per chunk (`chunk` column) are shown in the layout below; camera zips are ~1.2 GB each.

```bash
drivemirror data list --dataset physicalai --raw-files --with-eval 2>/dev/null | cut -f2 > physicalai_files.txt
hf download nvidia/PhysicalAI-Autonomous-Vehicles --repo-type dataset \
    --local-dir "$PHYSICALAI_ROOT" $(cat physicalai_files.txt)
```

Layout under `--physicalai-root` (zips may also be extracted in place):

```
camera/camera_front_wide_120fov/camera_front_wide_120fov.chunk_0014.zip     # or <clip_uuid>.camera_front_wide_120fov.mp4
calibration/camera_intrinsics/camera_intrinsics.chunk_0014.parquet
calibration/sensor_extrinsics/sensor_extrinsics.chunk_0014.parquet
labels/egomotion/egomotion.chunk_0014.zip                                   # or <clip_uuid>.egomotion.parquet
lidar/lidar_top_360fov/lidar_top_360fov.chunk_0014.zip                      # eval
camera/camera_cross_{left,right}_120fov/camera_cross_*.chunk_0014.zip       # eval
```

### NAVSIM + nuPlan

1. OpenScene v1.1 trainval metadata: `navsim_logs/trainval/<log_name>.pkl` (40 logs; `meta_datas/trainval/` also accepted).
2. nuPlan v1.1 camera blobs (~10 Hz images, not the 2 Hz OpenScene blobs): the
   `nuplan-v1.1_{train,val,mini}_camera_N.zip` archives in the `nuplan_camera_zip` column, extracted into one
   `sensor_blobs` folder. Inputs read `CAM_F0`; *eval* also reads `CAM_L0`, `CAM_R0`.
3. *eval*: nuPlan v1.1 LiDAR blobs (`MergedPointCloud/`) in the same `sensor_blobs` folder.
4. *eval*: nuPlan v1.1 log databases `<log_name>.db`. Pass `--nuplan-db-root`, or keep `nuplan-v1.1/splits/<split>/`
   next to `nuplan-v1.1/sensor_blobs/`. With `--nuplan-db-root`, `data prepare` also re-checks the shipped frame lists.

```
$NAVSIM_ROOT/navsim_logs/trainval/<log_name>.pkl
$NUPLAN_ROOT/nuplan-v1.1/sensor_blobs/<log_name>/CAM_F0/<token>.jpg            # --nuplan-sensor-root = .../sensor_blobs
$NUPLAN_ROOT/nuplan-v1.1/sensor_blobs/<log_name>/MergedPointCloud/<token>.pcd  # eval
$NUPLAN_ROOT/nuplan-v1.1/splits/<split>/<log_name>.db                          # eval (--nuplan-db-root)
```

### nuScenes v1.0-trainval

`v1.0-trainval_meta` plus the blob archives holding the 40 scenes (`scene_name` column):

```
$NUSCENES_ROOT/v1.0-trainval/*.json
$NUSCENES_ROOT/{samples,sweeps}/CAM_FRONT/*.jpg
$NUSCENES_ROOT/{samples,sweeps}/LIDAR_TOP/*.pcd.bin                        # eval
$NUSCENES_ROOT/{samples,sweeps}/{CAM_FRONT_LEFT,CAM_FRONT_RIGHT}/*.jpg     # eval
```

## 2. Prepare

```bash
drivemirror data prepare --task all \
    --physicalai-root "$PHYSICALAI_ROOT" \
    --navsim-root "$NAVSIM_ROOT" --nuplan-sensor-root "$NUPLAN_SENSOR_ROOT" \
    --nuscenes-root "$NUSCENES_ROOT" \
    --out "$DATA_ROOT" --workers 8 [--with-eval] [--nuplan-db-root ...]
drivemirror data verify --data "$DATA_ROOT"
```

- Subsets: `--task v2c`, `--case v2c_003 --case navsim_v2c_012`, `--dataset nuscenes`. Only the roots of the selected
  datasets are needed.
- Complete cases are skipped; `--overwrite` rebuilds.
- All 200 cases take about 5 min with `--workers 8`; the output is ~0.8 GB.

Output:

```
$DATA_ROOT/
  manifest.json                                  {"schema": "drivemirror-data/1", "cases": [...]}
  v2c/<case_id>/input/{reference.mp4, camera_calibration.json}
  it2c/<case_id>/input/{first_frame.png, description.md, camera_calibration.json, ego_trajectory.json}
  <task>/<case_id>/eval/{reference.mp4, camera_calibration.json}     # IT2C reference.mp4 is hidden from the agent
  <task>/<case_id>/eval/lidar/{reference.json, points.npz}           # --with-eval, see eval_geometry.md
  <task>/<case_id>/eval/ego_poses.json                               # --with-eval, see eval_geometry.md
  <task>/<case_id>/eval/sides/{front_left,front_right}.mp4, side_cameras.json   # --with-eval, see eval_appearance.md
```

Clips start at `start_s` (PhysicalAI-AV) or `start_timestamp_us` (NAVSIM, nuScenes) and are resampled to 24 fps
(nearest frame / zero-order hold). `first_frame.png` is frame 0 of the clip. Encodes are bit-identical only with the
same ffmpeg/x264 build; `drivemirror data verify --data A --compare B` compares two roots frame by frame.

## 3. File formats

### `camera_calibration.json` (`drivemirror-camera-calibration/1`)

- `camera`: intrinsics on the 1280x720 input grid; `"model": "pinhole"` (`fx, fy, cx, cy`) for NAVSIM and nuScenes,
  `"ftheta"` (`cx, cy`, `fw_polynomial_ascending`, `bw_polynomial_ascending`) for PhysicalAI-AV. Camera axes
  +X right, +Y down, +Z forward.
- `ego_frame`: axes +X forward, +Y left, +Z up; `origin` as in the table above.
- `camera_to_ego`: 4x4 matrix (column vectors, metres), camera local to ego frame.

### `ego_trajectory.json` (IT2C, `drivemirror-ego-trajectory/1`)

- 17 ego-to-world poses at 0, 0.5, ..., 8.0 s: `times_seconds`, `ego_matrix_world` (4x4, column vectors, metres).
- World frame: origin at the initial ego pose, +X along the initial heading, +Z up (pose 0 keeps its roll and pitch).
- Ego frame: the calibration's `ego_frame`.
- Interpolate translation linearly and rotation with SLERP. The 8.0 s pose is only the right boundary; the last
  rendered frame is at 191/24 s.
- `derivation.method`: `native_egomotion_resampled` (PhysicalAI-AV) or `camera_pose_extrinsics` (NAVSIM, nuScenes).

### `description.md`

Plain English: camera and lens, static layout, and time-stamped behaviour of the relevant road users. The agent
receives it unchanged.

## 4. Checks

`drivemirror data verify --data "$DATA_ROOT" [--report report.json] [--no-video] [--allow-missing]` checks per case:

- all files present;
- videos are 1280x720, 24 fps, 192 frames, PTS = i/24;
- calibration and trajectory schemas (rigid matrices, plausible camera mounting, pose 0 at the origin with zero yaw,
  matching ego frames);
- IT2C `first_frame.png` equals frame 0 of `eval/reference.mp4`; descriptions match the shipped text.
