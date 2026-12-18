# Fidelity rubric judging

Fidelity measures how well a generated scene reproduces its task input. Each scene has a frozen bank of
rubrics, each made of binary checkpoints with a time window (`data/banks/fidelity/`, see its README). A judge
agent (Codex CLI, `gpt-6.1-sol`) gives every checkpoint a verdict with cited evidence.

## Scoring rules

- The judge checks each checkpoint on the rendered video. Checkpoints it cannot decide from the video are
  re-judged by reading the build script (`basic_code` stage, Basic checkpoints only).
- Verdicts are `pass`, `fail` or `unscored`. Only `pass` counts; `fail` and `unscored` (unassessable) count as
  failed and stay in the denominator.
- A rubric passes only if all its checkpoints pass.
- **CP** = passed checkpoints / all checkpoints; **Rubric** = passed rubrics / all rubrics. Both are pooled over
  all selected scenes (scenes are not weighted).
- Categories: rubric category = first letter of `primary_group`; checkpoint category = first letter of its
  `quota_group` (V2C) or of its parent rubric's group (IT2C). Source = case-id prefix `navsim_` (NAVSIM),
  `nuscenes_` (nuScenes), otherwise PhysicalAI-AV.
- `--policy skip_unscored` (pass / (pass + fail)) is a diagnostic only.

## Pass rates from the verdict table

`drivemirror results collect` (or `eval fidelity export-results`) writes `$RESULTS/<task>/fidelity_checkpoints.csv.gz`
with columns `agent,case_id,rubric_id,checkpoint_id,rubric_category,checkpoint_category,verdict`.

```bash
drivemirror eval fidelity aggregate --results $RESULTS --task all                 # Rubric, CP
drivemirror eval fidelity aggregate --results $RESULTS --task all --by category   # Basic / Static / Dynamic
drivemirror eval fidelity aggregate --results $RESULTS --task all --by source     # by data source
```

Also: `--case` (repeatable), `--by all`, `--format md|csv|json`.

## Judging new submissions with Harbor

Requirements: `pip install -e ".[harbor]"` (Python >= 3.12), Docker, and an OpenAI-compatible endpoint serving
`gpt-6.1-sol`. `$DATA_ROOT` is a prepared data root ([data.md](data.md)); `$SUB_ROOT` holds
`<agent>/<task>/<case_id>/{render.mp4,build.py,...}` ([generation.md](generation.md)).

```bash
AGENT=gpt-6-astra

# 1) visual stage: one task per (agent, case)
drivemirror eval fidelity export-harbor --data $DATA_ROOT --submissions $SUB_ROOT \
    --agent $AGENT --task v2c --stage visual --out judge_tasks/v2c_visual
harbor run -p judge_tasks/v2c_visual -o judge_jobs/v2c_visual -n 8 \
    -a codex -m <provider>/gpt-6.1-sol --ak version=0.153.4 --ak reasoning_effort=xhigh \
    --ak reasoning_summary=detailed --ak web_search=disabled \
    --ak config='{"model_context_window": 1000000}'
drivemirror eval fidelity collect --jobs judge_jobs/v2c_visual --out $RUN_ROOT

# 2) basic_code stage: only pairs with needs_code rows
drivemirror eval fidelity export-harbor --data $DATA_ROOT --submissions $SUB_ROOT \
    --agent $AGENT --task v2c --stage basic_code --runs $RUN_ROOT --out judge_tasks/v2c_basic
harbor run -p judge_tasks/v2c_basic -o judge_jobs/v2c_basic -n 8 \
    -a codex -m <provider>/gpt-6.1-sol --ak version=0.153.4 --ak reasoning_effort=xhigh \
    --ak reasoning_summary=detailed --ak web_search=disabled \
    --ak config='{"model_context_window": 1000000}'
drivemirror eval fidelity collect --jobs judge_jobs/v2c_basic --out $RUN_ROOT

# 3) verdict table and pass rates
drivemirror eval fidelity export-results --runs $RUN_ROOT --task v2c --out $RESULTS
drivemirror eval fidelity aggregate --results $RESULTS --task v2c --by all
```

- IT2C: `--task it2c`. The judge also needs the instruction the agent received: keep it as `instruction.md` in
  the submission directory or pass `--task-instructions FILE_OR_DIR` (a directory holds `<case_id>.md`).
  Otherwise it is rebuilt from `$DATA_ROOT` with the default generation prompt (with the Blender MCP note), so pass the real prompt for `--no-mcp` candidates.
- `export-harbor` writes one task directory per (agent, case, stage) plus `export_manifest.json` (exported and
  skipped pairs). Task names carry a hash token, not the agent name; the candidate is shown as `candidate01`.
- Task resources: 8 CPUs, 24,576 MB, no GPU; agent timeout 8 h, verifier 15 min, build 1 h.
- `collect` validates each trial's `/workspace/output` against its frozen inputs and keeps the latest valid
  delivery under `$RUN_ROOT/<agent>/<task>/<case>/fidelity/{visual,basic_code}/`, then writes the fused
  `fidelity/score.json`. Invalid deliveries are reported; rerun them in a fresh session.
- Check one delivery by hand: `drivemirror eval fidelity validate --task v2c --input-dir I --output-dir O`.

## Judge protocol

Each stage is a fresh container session (no web search, no scores) that sees all checkpoints of one scene.

| Stage | Inputs (`/workspace/input`) | Verdicts |
|---|---|---|
| visual, V2C | `reference.mp4`, `candidate.mp4` (the submission's `render.mp4`), `rubrics.json`, `inputs.json` | `pass`, `fail`, `unscored`, `needs_code` (Basic only) |
| visual, IT2C | `first_frame.png`, `description.md`, `camera_calibration.json`, `ego_trajectory.json`, `task_instructions.md`, `render_requirements.json`, `candidate.mp4`, `rubrics.json`, `inputs.json` | same |
| basic_code | same media, the requested Basic checkpoints, `visual_pending.json`, `source_code/` + `code_manifest.json`, V2C also `reference_calibration.json` | `pass`, `fail`, `unscored` |

- Static and Dynamic checkpoints are decided from video only. The basic_code stage reads the sources without
  running them and must cite exact source lines; it can replace only the requested checkpoints. A request
  without a valid basic_code delivery, or without `build.py`, stays `unscored`.
- Evidence tools: `python3 -m drivemirror.eval.fidelity.runtime_v2c` (IT2C: `runtime_it2c`).
- Output: `/workspace/output/checkpoint_scores.json`, one row per checkpoint with verdict, reason and evidence.
  `validate` checks input hashes, checkpoint coverage, cited frames, and evidence timing (+/- 0.12 s).
- Prompts: `drivemirror/eval/fidelity/prompts/` (`v2c_visual.md`, `v2c_basic_code.md`, `it2c_visual.md`,
  `it2c_basic_code.md`).
