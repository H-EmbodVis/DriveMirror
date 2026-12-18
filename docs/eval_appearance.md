# Appearance: FID / FVD on the front and native side views

Pooled FID (frames) and FVD (clips) between the recording and the agent's scene, over three cameras:

| view | reference (recording) | candidate (agent) |
|---|---|---|
| `front` | `$DATA_ROOT/<task>/<case>/eval/reference.mp4` | delivered `$SUB_ROOT/<agent>/<task>/<case>/render.mp4` |
| `front_left`, `front_right` | `$DATA_ROOT/<task>/<case>/eval/sides/<view>.mp4` | Cycles render of the delivered `scene.blend` through the recorded side camera |

One FID and one FVD per agent and task, pooled over 100 cases × 3 views × 2 segments = **600 clips, 9,600 frames**.

## Protocol

- **References** keep native optics (PhysicalAI f-theta with hood, not rectified; pinhole otherwise), 1280×720,
  24 fps, 192 frames. Side cameras: PhysicalAI `camera_cross_left/right_120fov`, NAVSIM `CAM_L0`/`CAM_R0`,
  nuScenes `CAM_FRONT_LEFT`/`CAM_FRONT_RIGHT`.
- **Side renders**: the recorded side camera is mounted rigidly on the agent's front camera (dataset
  `front_from_side` mount). Cycles, 16 samples, the scene's own materials, lights, denoiser and colour management,
  at the delivered video's size and frame rate.
- **Segments**: each pair is cut into `[0, 4)` and `[4, T)` s and sampled at **4 fps** (16 frames per segment for
  an 8 s video).
- **Features**: InceptionV3 pool3 (2048-d, torch-fidelity weights) per frame; I3D (400-d, TorchScript) per segment.
- **Distance**: `torchmetrics` `FrechetInceptionDistance` (float64); FVD uses the same class on I3D features.
- **Pooling**: all six clips of every complete case are pooled before estimating statistics. A case missing any
  clip is excluded entirely and listed in `excluded_cases`. Per-view / per-segment values in `diagnostics` are
  biased at small N; do not compare them with the pooled numbers.

## Requirements

`pip install -e '.[appearance]'`; `ffmpeg` / `ffprobe` on `PATH` (or `FFMPEG` / `FFPROBE`); Blender 5.2 for
`render-sides` (`--blender PATH`, `$BLENDER`, or `blender` on `PATH`).

## Step 1: weights (once)

```bash
drivemirror eval appearance download-weights --dir weights   # --force to re-download
```

Downloads and SHA-256-checks `weights-inception-2015-12-05-6726825d.pth` and `i3d_torchscript.pt` (~150 MB).
Other commands look in `--weights DIR`, else `$DRIVEMIRROR_WEIGHTS`, else `./weights`.

## Step 2: side references (once per data root)

Written by `drivemirror data prepare ... --with-eval` (see [data.md](data.md) for the dataset roots and flags):

```
$DATA_ROOT/<task>/<case>/eval/sides/front_left.mp4
$DATA_ROOT/<task>/<case>/eval/sides/front_right.mp4
$DATA_ROOT/<task>/<case>/eval/sides/side_cameras.json   # lenses, mounts, exposure times
```

Extra raw files read: PhysicalAI `camera/camera_cross_{left,right}_120fov/*.chunk_XXXX.zip` and calibration
parquets; NAVSIM `sensor_blobs/<log>/CAM_{L0,R0}/*.jpg` plus the nuPlan log DB; nuScenes `CAM_FRONT_LEFT` /
`CAM_FRONT_RIGHT` under `samples/` and `sweeps/`.

## Step 3: render the side views

```bash
drivemirror eval appearance render-sides --data $DATA_ROOT --submissions $SUB_ROOT \
  --agent <agent> --task v2c --out $RUN_ROOT --device GPU
```

- Output: `$RUN_ROOT/<agent>/<task>/<case>/appearance/{front_left,front_right}.mp4`, `{view}.json`, `plan.json`,
  `render.json`.
- `--case ID` (repeatable) restricts cases. Matching existing renders are reused; `--overwrite` re-renders.
- `--device GPU` uses every visible GPU (OptiX, else CUDA); select cards with `CUDA_VISIBLE_DEVICES`.
  `--device CPU` works but is much slower.
- `--compositor-device CPU`: use only if Blender aborts headless with a GPU-compositor (EGL) error.
- Keep the defaults of `--samples` (16), `--width` and `--fps` for comparable numbers.
- Cost: ~1–8 min per view per case on one GPU. Cycles is not bit-reproducible across GPUs, drivers and Blender
  versions, so re-rendered views and FID / FVD can differ slightly.

## Step 4: FID / FVD

```bash
drivemirror eval appearance run --data $DATA_ROOT --runs $RUN_ROOT --submissions $SUB_ROOT \
  --agent <agent> --task v2c --out $RUN_ROOT --weights weights --device cuda
```

- Output: `$RUN_ROOT/<agent>/<task>/appearance/metrics.json` with `status`, `fid`, `fvd`, `n_cases`, `n_clips`,
  `n_frames`, `excluded_cases`, `failures`, `diagnostics`.
- A complete task gives `n_cases 100, n_clips 600, n_frames 9600`, status `ok`.
- Features are cached in `.../appearance/features/` (`--feature-cache DIR` to share, `--refresh-features` to recompute).
- Runtime: ~1 min on a GPU, ~30–60 min on 16 CPU threads (`--device cpu --threads 16`) per agent and task.

## Step 5: tables

```bash
drivemirror eval appearance aggregate --runs $RUN_ROOT --task v2c --out $RESULTS/v2c/appearance.csv
drivemirror eval appearance aggregate --results $RESULTS --task v2c    # print FID / FVD per agent
```

`$RESULTS/<task>/appearance.csv` has columns `agent,fid,fvd,n_clips,n_frames` (one row per agent; also written by
`drivemirror results collect`). `drivemirror.eval.appearance.aggregate.summarize(results_dir, task)` returns the same
values.

## Notes

- FID / FVD are unpaired, set-level distances that depend on sample size: compare agents only on the same complete
  case set.
- Licences: torch-fidelity Inception weights (Apache-2.0); I3D TorchScript from `flateon/FVD-I3D-torchscript`
  (MIT; Kinetics-400 I3D weights from DeepMind, Apache-2.0). Dataset videos follow their own licences.
