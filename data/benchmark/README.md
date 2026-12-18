# Benchmark scene lists

`v2c_scenes.csv` and `it2c_scenes.csv` list the 100 scenes of each task (V2C: video-to-scene, IT2C:
image+text-to-scene), one 8 s clip per row, in benchmark order. They hold identifiers only; build the inputs with
`drivemirror data prepare` ([docs/data.md](../../docs/data.md)).

Per task: 60 PhysicalAI-AV, 20 NAVSIM / nuPlan and 20 nuScenes scenes. V2C and IT2C share no clips, logs or scenes.

## Columns

Empty when not applicable to the row.

| column | dataset | meaning |
|---|---|---|
| `task` | all | `v2c` or `it2c` |
| `case_id` | all | case id (prefix `navsim_` / `nuscenes_`; none for PhysicalAI-AV) |
| `dataset` | all | `physicalai`, `navsim` or `nuscenes` |
| `ablation25` | all | `1` for the 25 ablation scenes per task (15 / 5 / 5), else `0` |
| `camera` | all | source front-camera channel |
| `clip_uuid` | PhysicalAI-AV | clip id (prefix of every per-clip file) |
| `start_s`, `end_s` | PhysicalAI-AV | 8 s window in the front-camera MP4 |
| `chunk` | PhysicalAI-AV | dataset chunk holding the clip |
| `hf_file` | PhysicalAI-AV | front-camera archive holding `<clip_uuid>.camera_front_wide_120fov.mp4` |
| `log_name` | NAVSIM | log (`navsim_logs/trainval/<log_name>.pkl`, nuPlan `<log_name>.db`) |
| `navsim_scene_token` | NAVSIM | OpenScene `scene_token` of the first annotated frame |
| `first_sample_token`, `last_sample_token` | NAVSIM | first and 17th 2 Hz frame |
| `first_frame_idx` | NAVSIM | `frame_idx` of the first frame in the log |
| `openscene_split` | NAVSIM | OpenScene split (`trainval`) |
| `nuplan_blob_set` | NAVSIM | nuPlan sensor split (`train`, `val`, `mini`) |
| `nuplan_camera_zip` | NAVSIM | nuPlan camera archive (`<nuplan_camera_zip>.zip`) |
| `scene_name`, `scene_token` | nuScenes | scene |
| `log` | nuScenes | `log.logfile` of the scene |
| `first_sample_token` | nuScenes | first key frame of the clip |
| `start_timestamp_us` | NAVSIM, nuScenes | clip start (first annotated frame / CAM_FRONT key frame) |
| `location` | NAVSIM, nuScenes | map location |

## Related files

- `data/annotations/it2c_descriptions/<case_id>.md`: IT2C scene descriptions, as given to the agents.
- `data/annotations/navsim_frames/<case_id>.json`: nuPlan image tokens and timestamps of the dense front, front-left
  and front-right frames of each NAVSIM clip, so the nuPlan databases are not needed to rebuild the videos.

## Dataset terms

Get the data from the official sources and follow their terms. Files written by `data prepare` stay under the terms
of their source dataset.

- **PhysicalAI-AV**: NVIDIA Autonomous Vehicle Dataset License Agreement (gated,
  <https://huggingface.co/datasets/nvidia/PhysicalAI-Autonomous-Vehicles>).
- **NAVSIM / OpenScene / nuPlan**: nuPlan dataset terms, <https://www.nuscenes.org/nuplan> (non-commercial).
- **nuScenes**: CC BY-NC-SA 4.0 and the nuScenes terms of use, <https://www.nuscenes.org/terms-of-use>
  (non-commercial).
