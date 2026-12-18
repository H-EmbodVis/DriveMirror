# Results and tables

```bash
drivemirror results collect --runs $RUN_ROOT --submissions $SUB_ROOT --out $RESULTS   # per-case CSVs + agents.csv
drivemirror results tables --results $RESULTS --task v2c                              # main table
drivemirror results tables --results $RESULTS --table all --task v2c                  # all tables
```

- `collect`: `--task v2c|it2c|all`; `--agent SLUG` and `--area fidelity|plausibility|geometry|ego|appearance`
  (repeatable) restrict the selection. `--submissions` reads each delivery's `run.json` for the harness and model of
  agents not in `drivemirror/common/agents.py`. `--merge` keeps existing files in `--out` and replaces only the rows
  of the collected agents.
- `tables`: `--table main|categories|questions|banks|all`, `--task v2c|it2c|all`, `--format md|csv|latex`. A column
  whose file is missing from `$RESULTS` prints as `-`.

## Files

Paths relative to `$RESULTS`.

| File | Columns | Source |
|---|---|---|
| `agents.csv` | `agent,display_name,vendor,harness,harness_version,model_id,reasoning_effort` | `drivemirror/common/agents.py`, else `run.json` |
| `<task>/fidelity_checkpoints.csv.gz` | `agent,case_id,rubric_id,checkpoint_id,rubric_category,checkpoint_category,verdict` | `fidelity/score.json` ([eval_fidelity.md](eval_fidelity.md)) |
| `<task>/plausibility.csv` | `agent,case_id,question_id,verdict` | `plausibility/score.json` ([eval_plausibility.md](eval_plausibility.md)) |
| `<task>/geometry.csv` | `agent,case_id,status,cd_m,absrel,delta1` | `geometry/metrics.json` ([eval_geometry.md](eval_geometry.md)) |
| `v2c/ego.csv` | `agent,case_id,status,ade_m,fde_m` | `ego/metrics.json` |
| `<task>/appearance.csv` | `agent,fid,fvd,n_clips,n_frames` (one row per agent) | `appearance/metrics.json` ([eval_appearance.md](eval_appearance.md)) |
| `<task>/usage.csv` | `agent,case_id,turns,tokens,tool_calls` | not written by `collect`; add it from your agent logs for the #Turns, Tokens (K), #Tools columns |

## Aggregation

- **Fidelity** (`pass` / `fail` / `unscored`): `unscored` counts as fail. A rubric passes only if all its checkpoints
  pass. Rubric and CP are micro-averaged pass rates. Category = first letter (B/S/D) of the category column; source =
  case-id prefix.
- **Plausibility** (`pass` / `fail` / `unassessable`): Plaus = pass / all selected questions, pooled over scenes;
  unassessable and missing verdicts count as fail. Collision, topology and motion rates use question families C, T, M.
- **Geometry**: `cd_m` = front-view Chamfer distance in m (capped at 5 m); `absrel`, `delta1` are fractions (printed
  in %). Mean over `ok` cases where defined; empty `absrel` / `delta1` = no shared depth pixels.
- **Ego** (V2C): `ade_m`, `fde_m` = rear-axle errors in m at every rendered frame, averaged over cases.
- **Appearance**: pooled FID / FVD over the full case set (front + side views, 4 s halves); cannot be recomputed for a
  subset from the CSV.
- **Usage**: per-clip means, Tokens in thousands.

Main-table rows sort by Rubric, then CP (descending). Values print with one decimal (two for CD, ADE, FDE), rounding
half to even.

Per-area aggregators also run on their own, e.g.
`drivemirror eval fidelity aggregate --results $RESULTS --task all --by category`.
