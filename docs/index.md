# DriveMirror documentation

```text
public datasets ──data prepare──▶ $DATA_ROOT ──gen export-harbor / harbor run / gen collect──▶ $SUB_ROOT
      $SUB_ROOT + $DATA_ROOT ──eval <area> ...──▶ $RUN_ROOT ──results collect──▶ $RESULTS ──results tables──▶ tables
```

| Step | Commands | Writes | Guide |
|---|---|---|---|
| Data | `drivemirror data list / prepare / verify` | `$DATA_ROOT/<task>/<case_id>/{input,eval}/` | [data.md](data.md) |
| Prompts, workspaces, checker | `drivemirror gen prompt / stage / check` | `prompt.md`, workspaces, check reports | [generation.md](generation.md) |
| Generation (Harbor) | `drivemirror gen export-harbor / collect` | `$SUB_ROOT/<agent>/<task>/<case_id>/` | [harbor.md](harbor.md) |
| Fidelity | `drivemirror eval fidelity ...` | `$RUN_ROOT/<agent>/<task>/<case_id>/fidelity/` | [eval_fidelity.md](eval_fidelity.md) |
| Plausibility | `drivemirror eval plausibility ...` | `.../plausibility/` | [eval_plausibility.md](eval_plausibility.md) |
| Geometry, ego | `drivemirror eval geometry / ego ...` | `.../geometry/`, `.../ego/` | [eval_geometry.md](eval_geometry.md) |
| Appearance | `drivemirror eval appearance ...` | `$RUN_ROOT/<agent>/<task>/appearance/` | [eval_appearance.md](eval_appearance.md) |
| Results | `drivemirror results collect / tables` | `$RESULTS/<task>/*.csv[.gz]`, `$RESULTS/agents.csv` | [results.md](results.md) |

All prompts: [prompts/](../prompts/README.md). Every command takes `--help`.

## Repository data

| Content | Location |
|---|---|
| Scene lists (with `ablation25` column) | `data/benchmark/{v2c,it2c}_scenes.csv` |
| IT2C descriptions, NAVSIM frame lists | `data/annotations/` |
| Fidelity rubric banks | `data/banks/fidelity/<task>/<case_id>.json` |
| Plausibility questions and selections | `data/banks/plausibility/` |
| Agent slugs and metadata | `drivemirror/common/agents.py` |

## Conventions

- `$DATA_ROOT`, `$SUB_ROOT`, `$RUN_ROOT`, `$RESULTS`: directories of your choice; files inside store paths relative
  to their root.
- Tasks: `v2c`, `it2c`. Agents: slugs such as `claude-opus-5.5` (`drivemirror/common/agents.py`).
- Schema strings: `drivemirror-scene/1` (`world.json`), `drivemirror-camera-calibration/1` (`camera_calibration.json`),
  `drivemirror-ego-trajectory/1` (IT2C `ego_trajectory.json`), `drivemirror-data/1` (`$DATA_ROOT/manifest.json`).
