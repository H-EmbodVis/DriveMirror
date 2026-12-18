# DriveMirror: Benchmarking Executable Driving Scene Construction from Video and Language

<div align="center">
  <a href="https://arxiv.org/pdf/2612.29442"><img src="https://img.shields.io/badge/Paper-arXiv-b31b1b?logo=arxiv&logoColor=white" alt="Paper"></a>
  <a href="https://h-embodvis.github.io/DriveMirror/"><img src="https://img.shields.io/badge/Homepage-DriveMirror-d97706?logo=googlehome&logoColor=white" alt="Homepage"></a>
  <a href="docs/harbor.md"><img src="https://img.shields.io/badge/Harbor-0.23.0-7c3aed" alt="Harbor"></a>
</div>

<p align="center">
  Xin Zhou<sup>1*</sup>, Zongchuang Zhao<sup>1*</sup>, Zhibo Yang<sup>2†</sup>, Zhaohai Li<sup>2</sup>, <a href="https://dk-liang.github.io/">Dingkang Liang</a><sup>1†</sup>, Xiang Bai<sup>1</sup><br>
  <sup>1</sup>Huazhong University of Science and Technology &nbsp; <sup>2</sup>Alibaba Token Hub, Alibaba Group<br>
  <sub>* Equal contribution. &nbsp; † Project lead</sub>
</p>

---

[![DriveMirror overview: coding agents turn a driving video, or a first frame with a description and an ego trajectory, into an executable Blender scene](docs/assets/teaser.png)](docs/assets/teaser.png)

*Coding agents build executable driving scenes in Blender from a recorded video (V2C) or from a first frame, a description and a future ego trajectory (IT2C). The scenes can be rendered from new viewpoints, edited and used for closed-loop driving.*

DriveMirror tests whether coding agents can rebuild a real driving clip as an editable, simulation-ready 3D world. The agent writes a Blender program that rebuilds the road layout, traffic controls, participants and their 8 s motion. It then renders the result through the recorded front camera. Each built scene is scored on three things:

- **Fidelity**: participants, relations and events checked through time-windowed front-view checkpoints.
- **Plausibility**: whole-scene collisions, road topology and participant motion checked on bird's-eye-view renders.
- **Reference metrics**: geometry (CD, AbsRel, δ1), appearance (FID, FVD) and V2C ego trajectory (ADE, FDE) against the recorded data.

This repository contains the benchmark scene lists, the annotations, the rubric banks, the prompts, the generation and judge tasks for [Harbor](https://github.com/laude-institute/harbor), and all evaluation code.

---

## 🚗 Benchmark

| | V2C (video → code) | IT2C (image + text → code) |
|---|---|---|
| Input | 8 s front video + camera calibration | first frame + description + 2 Hz future ego trajectory + calibration |
| Output | Blender project, build script, `world.json`, 1280×720 / 24 fps / 192-frame render | same |
| Clips | 100 (60 PhysicalAI-AV, 20 NAVSIM, 20 nuScenes) | 100 (60 / 20 / 20), disjoint from V2C |
| Fidelity bank | 1,884 rubrics / 4,466 checkpoints | 1,338 rubrics / 3,267 checkpoints |
| Plausibility bank | 1,038 rubrics (15 fixed questions) | 998 rubrics |

<div align="center">
  <img src="docs/assets/benchmark_overview.jpg" alt="Dataset composition: sources, conditions, road layouts, participants and ego motions" width="100%">
</div>

<details>
<summary><strong>How rubrics are built and scenes are evaluated</strong></summary>

<br />

<div align="center">
  <img src="docs/assets/pipeline.png" alt="Rubric curation and the evaluation pipeline" width="100%">
  <br>
  <sub>(a) Fidelity rubric curation, (b) plausibility rubric selection, (c) category counts and (d) the evaluation protocol. Fidelity is judged on the rendered front view. Plausibility is judged on a first-frame BEV with time-labelled trajectories. Geometry, appearance and trajectory are compared with the recording.</sub>
</div>

</details>

The clips are not redistributed. `drivemirror data prepare` rebuilds every task input and evaluation reference from the public downloads of [PhysicalAI-AV](https://huggingface.co/datasets/nvidia/PhysicalAI-Autonomous-Vehicles), [NAVSIM / OpenScene](https://github.com/autonomousvision/navsim) with nuPlan camera images, and [nuScenes](https://www.nuscenes.org/). Compared with the inputs the agents received, the rebuilt videos are byte-identical and the first frames pixel-identical when the same ffmpeg builds are used, and the JSON files differ only in the renamed schema string and IT2C case id. See [docs/data.md](docs/data.md).

---

## ⚙️ Installation

Requires Python 3.10+ on Linux. Harbor needs Python 3.12.

```bash
git clone <repository-url> DriveMirror
cd DriveMirror
python -m pip install -e '.[all]'
python -m pip install -e '.[harbor]'           # Python >= 3.12
```

---

## 🚀 Quickstart

The steps below evaluate an agent `my-agent` on V2C. Use `--task it2c` for the other task.

```bash
export DATA_ROOT=$PWD/work/data SUB_ROOT=$PWD/work/submissions RUN_ROOT=$PWD/work/runs RESULTS=$PWD/work/results
export BLENDER=<path-to-blender-5.2.2>/blender
```

### 1️⃣ Download the data

Download PhysicalAI-AV, NAVSIM / OpenScene with nuPlan, and nuScenes as described in [docs/data.md](docs/data.md). Then build the task inputs and evaluation references:

```bash
drivemirror data prepare --task all --with-eval \
    --physicalai-root <physicalai-root> --navsim-root <navsim-root> \
    --nuplan-sensor-root <nuplan-root>/nuplan-v1.1/sensor_blobs --nuplan-db-root <nuplan-root>/nuplan-v1.1/splits \
    --nuscenes-root <nuscenes-root> --out $DATA_ROOT --workers 8
drivemirror data verify --data $DATA_ROOT
```

Each case gets `input/` (what the agent sees) and `eval/` (references for scoring).

### 2️⃣ Generate scenes

Export the generation tasks, run the agent with Harbor, then collect and check the deliveries:

```bash
drivemirror gen export-harbor --data $DATA_ROOT --task v2c --out work/harbor_gen --namespace <org>
harbor run -p work/harbor_gen -o work/gen_jobs -n 4 -a codex -m <provider/model> \
    --ak version=0.153.4 --ak reasoning_effort=max --ak reasoning_summary=detailed \
    --ak config='{"model_context_window": 1000000}'
drivemirror gen collect --jobs work/gen_jobs --agent my-agent --out $SUB_ROOT
drivemirror gen check $SUB_ROOT/my-agent --task v2c
```

Each delivery holds `render.mp4`, `scene.blend`, `build.py`, `world.json` and the agent's notes. Agent, model endpoint and GPU settings: [docs/harbor.md](docs/harbor.md).

### 3️⃣ Evaluate

**Fidelity**: the judge checks each checkpoint on the rendered video; checkpoints it cannot decide from the video are re-judged by reading the build script ([docs/eval_fidelity.md](docs/eval_fidelity.md)).

```bash
drivemirror eval fidelity export-harbor --data $DATA_ROOT --submissions $SUB_ROOT --agent my-agent \
    --task v2c --stage visual --out work/judge/fid_visual
harbor run -p work/judge/fid_visual -o work/judge_jobs/fid_visual -n 8 -a codex -m <provider>/gpt-6.1-sol \
    --ak version=0.153.4 --ak reasoning_effort=xhigh --ak reasoning_summary=detailed --ak web_search=disabled \
    --ak config='{"model_context_window": 1000000}'
drivemirror eval fidelity collect --jobs work/judge_jobs/fid_visual --out $RUN_ROOT

drivemirror eval fidelity export-harbor --data $DATA_ROOT --submissions $SUB_ROOT --agent my-agent \
    --task v2c --stage basic_code --runs $RUN_ROOT --out work/judge/fid_code
harbor run -p work/judge/fid_code -o work/judge_jobs/fid_code -n 8 -a codex -m <provider>/gpt-6.1-sol \
    --ak version=0.153.4 --ak reasoning_effort=xhigh --ak reasoning_summary=detailed --ak web_search=disabled \
    --ak config='{"model_context_window": 1000000}'
drivemirror eval fidelity collect --jobs work/judge_jobs/fid_code --out $RUN_ROOT
```

**Plausibility**: render the BEV, then judge it ([docs/eval_plausibility.md](docs/eval_plausibility.md)).

```bash
drivemirror eval plausibility render-bev --submissions $SUB_ROOT --agent my-agent --task v2c --out $RUN_ROOT --blender $BLENDER --device GPU
drivemirror eval plausibility export-harbor --runs $RUN_ROOT --agent my-agent --task v2c --out work/judge/bev
harbor run -p work/judge/bev -o work/judge_jobs/bev -n 8 -a codex -m <provider>/gpt-6.1-sol \
    --ak version=0.153.4 --ak reasoning_effort=xhigh
drivemirror eval plausibility collect --jobs work/judge_jobs/bev --out $RUN_ROOT --tasks work/judge/bev
```

**Geometry and ego trajectory** ([docs/eval_geometry.md](docs/eval_geometry.md)):

```bash
drivemirror eval geometry run --data $DATA_ROOT --submissions $SUB_ROOT --agent my-agent --task v2c --out $RUN_ROOT --blender $BLENDER
drivemirror eval ego run --data $DATA_ROOT --submissions $SUB_ROOT --agent my-agent --task v2c --out $RUN_ROOT --blender $BLENDER
```

**Appearance**: FID / FVD over front and side views ([docs/eval_appearance.md](docs/eval_appearance.md)).

```bash
drivemirror eval appearance download-weights --dir weights
drivemirror eval appearance render-sides --data $DATA_ROOT --submissions $SUB_ROOT --agent my-agent --task v2c --out $RUN_ROOT
drivemirror eval appearance run --data $DATA_ROOT --runs $RUN_ROOT --submissions $SUB_ROOT --agent my-agent \
    --task v2c --out $RUN_ROOT --weights weights --device cuda
```

**Scores**: gather all metrics and print the table.

```bash
drivemirror results collect --runs $RUN_ROOT --submissions $SUB_ROOT --out $RESULTS
drivemirror results tables --results $RESULTS --task v2c
```

---

## 📊 Leaderboard

Rubric, CP and Plaus are pass rates (%). CD, ADE and FDE in m, AbsRel and δ1 in %. Tokens are output tokens per clip (K). Codex = Codex CLI 0.153.4, CC = Claude Code 2.1.263. **Bold** = best.

**V2C** (video → code)

| Agent | Harness | Rubric↑ | CP↑ | Plaus↑ | CD↓ | AbsRel↓ | δ1↑ | FID↓ | FVD↓ | ADE↓ | FDE↓ | Tokens (K) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Claude Sonnet 5.5 | CC | **59.4** | **72.5** | 36.0 | 0.85 | 12.5 | 86.0 | **52.2** | **274.9** | 1.03 | 2.01 | 1551.7 |
| GPT-6 Astra | Codex | 58.8 | 71.3 | 32.9 | 0.79 | 13.5 | 82.7 | 65.7 | 322.1 | 1.53 | 2.95 | 198.1 |
| Claude Opus 5.5 | CC | 56.1 | 69.2 | **40.0** | **0.70** | **10.6** | **88.2** | 60.9 | 280.8 | **0.90** | **1.72** | 938.5 |
| GPT-6.1 Sol | Codex | 55.5 | 68.0 | 33.3 | 0.85 | 14.4 | 81.3 | 75.2 | 355.8 | 1.79 | 3.43 | 216.4 |
| Gemini 4 Argon | CC | 50.5 | 63.0 | 30.0 | 1.03 | 18.0 | 74.2 | 115.3 | 588.8 | 2.13 | 3.80 | 311.1 |
| GPT-6.1 Terra | Codex | 44.7 | 54.3 | 34.5 | 0.95 | 16.7 | 76.5 | 88.9 | 445.0 | 2.37 | 4.39 | 153.8 |
| Kimi K3.1 Pro | CC | 40.5 | 49.0 | 21.7 | 0.97 | 17.4 | 76.1 | 97.0 | 495.3 | 3.10 | 5.52 | 121.4 |
| DeepSeek-V4.1-Flash | CC | 37.9 | 41.2 | 28.3 | 1.04 | 20.1 | 71.1 | 99.9 | 512.7 | 3.44 | 6.52 | 471.4 |
| Kimi K3 | CC | 31.8 | 31.0 | 18.9 | 1.20 | 26.5 | 64.9 | 134.0 | 721.9 | 5.07 | 9.39 | 357.5 |
| Muse Spark 1.3 | CC | 31.7 | 34.3 | 21.7 | 1.17 | 24.5 | 66.2 | 149.6 | 803.6 | 5.98 | 12.44 | 318.8 |
| MiMo-V2.6-Pro | CC | 29.8 | 25.5 | 19.8 | 1.19 | 25.5 | 64.9 | 144.3 | 761.4 | 6.00 | 12.25 | 164.5 |
| Qwen3.8-Max | CC | 29.7 | 30.3 | 18.2 | 1.23 | 27.1 | 65.4 | 145.8 | 768.8 | 5.44 | 10.59 | 309.4 |
| GLM-5.3-Flash | CC | 28.1 | 25.3 | 22.9 | 1.36 | 25.7 | 65.7 | 147.8 | 767.1 | 3.39 | 6.87 | 330.2 |
| Doubao-Seed-2.1-Pro | CC | 27.3 | 24.6 | 16.6 | 1.22 | 26.2 | 65.2 | 158.2 | 849.3 | 6.50 | 12.86 | 266.3 |
| Grok 4.7 | CC | 26.2 | 21.0 | 24.3 | 1.40 | 31.7 | 60.3 | 175.5 | 1020.5 | 9.32 | 17.30 | 87.0 |

**IT2C** (image + text → code)

| Agent | Harness | Rubric↑ | CP↑ | Plaus↑ | CD↓ | AbsRel↓ | δ1↑ | FID↓ | FVD↓ | Tokens (K) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| GPT-6 Astra | Codex | **71.0** | **84.7** | 47.6 | 0.96 | 16.9 | 75.2 | 58.3 | 272.1 | 180.5 |
| Claude Opus 5.5 | CC | 70.1 | **84.7** | **53.7** | **0.89** | **14.9** | **79.4** | **51.8** | **246.3** | 593.0 |
| Claude Sonnet 5.5 | CC | 66.6 | 82.3 | 42.7 | 1.03 | 18.9 | 74.1 | 53.8 | 282.3 | 1261.6 |
| GPT-6.1 Sol | Codex | 66.3 | 83.3 | 43.4 | 1.01 | 17.8 | 73.3 | 67.6 | 315.4 | 190.9 |
| GPT-6.1 Terra | Codex | 58.6 | 75.4 | 34.6 | 1.10 | 20.2 | 68.9 | 84.1 | 403.3 | 114.6 |
| Gemini 4 Argon | CC | 57.3 | 75.5 | 34.4 | 1.11 | 20.0 | 66.8 | 107.8 | 527.7 | 154.4 |
| Kimi K3.1 Pro | CC | 56.7 | 74.4 | 28.5 | 1.11 | 21.9 | 65.9 | 93.4 | 475.9 | 115.8 |
| DeepSeek-V4.1-Flash | CC | 50.7 | 68.2 | 29.6 | 1.12 | 23.1 | 65.0 | 91.3 | 424.2 | 385.7 |
| Muse Spark 1.3 | CC | 46.2 | 61.1 | 22.0 | 1.21 | 24.8 | 61.0 | 129.0 | 625.2 | 249.5 |
| MiMo-V2.6-Pro | CC | 40.8 | 51.7 | 22.5 | 1.17 | 23.9 | 64.5 | 115.7 | 524.4 | 325.1 |
| Qwen3.8-Max | CC | 40.7 | 54.1 | 23.2 | 1.22 | 25.1 | 60.3 | 119.7 | 559.5 | 203.5 |
| Kimi K3 | CC | 36.8 | 45.4 | 19.7 | 1.43 | 30.9 | 53.3 | 133.9 | 716.0 | 415.5 |
| GLM-5.3-Flash | CC | 36.7 | 44.9 | 21.6 | 1.27 | 27.6 | 60.4 | 119.2 | 576.6 | 353.4 |
| Grok 4.7 | CC | 34.2 | 40.2 | 20.1 | 1.31 | 29.0 | 56.7 | 153.2 | 781.8 | 147.0 |
| Doubao-Seed-2.1-Pro | CC | 33.8 | 39.9 | 16.5 | 1.30 | 28.4 | 55.1 | 135.8 | 681.1 | 255.2 |

<div align="center">
  <img src="docs/assets/failure_cases.jpg" alt="Typical failures on two V2C clips (top) and two IT2C clips (bottom)" width="100%">
  <br>
  <sub>Typical failures. Each row compares a recorded frame with renders from three agents, and red ellipses mark errors. IT2C agents see only the first frame of the recording.</sub>
</div>

<details>
<summary><strong>Scene gallery: four clips (V2C and IT2C), eight agents</strong></summary>

<br />

The recording and eight agents at 0, 2, 4, 6 and 8 s. Scores beside each agent are its fidelity rubric pass rate on that clip.

<p align="center"><strong>V2C · NAVSIM</strong></p>
<div align="center">
  <img src="docs/assets/scene_gallery_v2c_navsim.jpg" alt="Scene gallery, V2C · NAVSIM: recording and eight agents at 0, 2, 4, 6 and 8 s" width="100%">
</div>

<p align="center"><strong>V2C · PhysicalAI-AV</strong></p>
<div align="center">
  <img src="docs/assets/scene_gallery_v2c_physicalai.jpg" alt="Scene gallery, V2C · PhysicalAI-AV: recording and eight agents at 0, 2, 4, 6 and 8 s" width="100%">
</div>

<p align="center"><strong>IT2C · nuScenes</strong></p>
<div align="center">
  <img src="docs/assets/scene_gallery_it2c_nuscenes.jpg" alt="Scene gallery, IT2C · nuScenes: recording and eight agents at 0, 2, 4, 6 and 8 s" width="100%">
</div>

<p align="center"><strong>IT2C · PhysicalAI-AV</strong></p>
<div align="center">
  <img src="docs/assets/scene_gallery_it2c_physicalai.jpg" alt="Scene gallery, IT2C · PhysicalAI-AV: recording and eight agents at 0, 2, 4, 6 and 8 s" width="100%">
</div>

</details>

---

## 🗂️ Repository Layout

```text
DriveMirror/
├── drivemirror/
│   ├── data/
│   ├── generation/
│   │   ├── prompts/
│   │   └── harbor_assets/
│   ├── eval/
│   │   ├── fidelity/
│   │   ├── plausibility/
│   │   ├── geometry/
│   │   ├── ego/
│   │   └── appearance/
│   ├── results/
│   └── common/
├── data/
│   ├── benchmark/
│   ├── annotations/
│   └── banks/
├── docs/
├── prompts/
└── scripts/
```

---

## 📚 Documentation

| Document | Contents |
|---|---|
| [docs/index.md](docs/index.md) | overview of the workflow and where every artifact lives |
| [docs/data.md](docs/data.md) | dataset downloads, `data prepare` / `verify`, input file formats |
| [docs/generation.md](docs/generation.md) | workspace, deliverables, `world.json`, format checker |
| [docs/harbor.md](docs/harbor.md) | Harbor generation tasks, agent image, run commands, per-agent settings |
| [docs/eval_fidelity.md](docs/eval_fidelity.md) | fidelity rubrics, judge protocol and prompts, Harbor judging |
| [docs/eval_plausibility.md](docs/eval_plausibility.md) | BEV construction, the 15 questions, judge protocol |
| [docs/eval_geometry.md](docs/eval_geometry.md) | references, virtual LiDAR, CD, AbsRel, δ1, ADE, FDE |
| [docs/eval_appearance.md](docs/eval_appearance.md) | side references and renders, FID / FVD protocol |
| [docs/results.md](docs/results.md) | `results collect` / `tables`, results schema, aggregation policy |

The prompts used for the reported results are plain Markdown files: `drivemirror/generation/prompts/`, `drivemirror/eval/fidelity/prompts/` and `drivemirror/eval/plausibility/prompts/`. [`prompts/`](prompts/) indexes them with rendered examples.

---

## 📜 License

The code is released under the [MIT License](LICENSE). The annotations and rubric banks (`data/`) are released under [CC BY-NC-SA 4.0](LICENSE-DATA). The source recordings are not redistributed. When you download PhysicalAI-AV, NAVSIM / OpenScene / nuPlan and nuScenes, their own licenses and terms of use apply.

---

## 📖 Citation

```bibtex
@article{zhou2026drivemirror,
  title={DriveMirror: Benchmarking Executable Driving Scene Construction from Video and Language},
  author={Zhou, Xin and Zhao, Zongchuang and Yang, Zhibo and Li, Zhaohai and Liang, Dingkang and Bai, Xiang},
  journal={arXiv preprint arXiv:2612.29442},
  year={2026},
  url={https://arxiv.org/pdf/2612.29442}
}
```

---

## 👍 Acknowledgements

DriveMirror builds on the [PhysicalAI-Autonomous-Vehicles](https://huggingface.co/datasets/nvidia/PhysicalAI-Autonomous-Vehicles) dataset, [NAVSIM](https://github.com/autonomousvision/navsim) / [OpenScene](https://github.com/OpenDriveLab/OpenScene) and [nuPlan](https://www.nuscenes.org/nuplan), and [nuScenes](https://www.nuscenes.org/). The scenes are built and rendered with [Blender](https://www.blender.org/). Agents and judges run through [Harbor](https://github.com/laude-institute/harbor) with [Codex CLI](https://github.com/openai/codex) and [Claude Code](https://github.com/anthropics/claude-code). FID uses the [torch-fidelity](https://github.com/toshas/torch-fidelity) InceptionV3 weights, and FVD uses an I3D TorchScript port of the [Kinetics-I3D](https://github.com/google-deepmind/kinetics-i3d) model.
