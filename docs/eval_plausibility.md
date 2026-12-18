# BEV plausibility

Plausibility asks whether the traffic in a delivered scene could physically happen: no collisions, sensible road
topology and markings, plausible motion. A judge agent reads a first-frame bird's-eye view (BEV) of the scene and,
when needed, the delivered Python sources, and answers a fixed list of questions with **pass**, **fail** or
**unassessable**.

## Scoring rules

- **Plaus** = pass / (pass + fail + unassessable), pooled over all selected questions of all scenes of an agent.
- Unassessable counts as failed. A question without a verdict counts as fail and is reported as `missing`.
- Family rates (collision / topology / motion) use the same ratio over C*, T* or M* questions.

## Questions

`data/banks/plausibility/questions.json` (bank `bev_compliance_fixed_v2_en`) holds 15 questions:

| family | IDs | content |
|---|---|---|
| collision | C1-C4 | vehicle-vehicle, vehicle-pedestrian, vehicle-two-wheeler, vehicle-fixture (buildings, trees, guardrails) |
| topology | T1-T6 | road connectivity, road markings, streetscape placement, junction crossings, ramps, roundabouts |
| motion | M1-M5 | motor vehicles (location, direction, red lights), pedestrians, two-wheelers, stopping/parking/waiting, ramp merging/exiting |

Each scene asks only the questions that apply to it (e.g. C2/M2 only with pedestrians; T4, T5/M5, T6 only with a
junction, ramp or roundabout). The per-scene lists are frozen in `data/banks/plausibility/<task>/<case_id>.json`
(the exact `rubric.en.json` the judge receives, same for all agents): V2C 1,038 questions, IT2C 998.

## Commands

```bash
# 1. render BEVs (Blender, CPU by default)
drivemirror eval plausibility render-bev --submissions $SUB_ROOT --agent gpt-6.1-sol --task v2c --out $RUN_ROOT

# 2. export Harbor judge tasks, one per (agent, case)
drivemirror eval plausibility export-harbor --runs $RUN_ROOT --agent gpt-6.1-sol --task v2c --out judge_tasks

# 3. run the judge (endpoint and credentials: harbor.md#model-endpoint)
harbor run -p judge_tasks -a codex -m <provider>/gpt-6.1-sol --ak version=0.153.4 --ak reasoning_effort=xhigh -o jobs

# 4. validate and store deliveries (run on Python 3.12)
drivemirror eval plausibility collect --jobs jobs --out $RUN_ROOT [--tasks judge_tasks]

# 5. rates, and write $RESULTS/<task>/plausibility.csv
drivemirror eval plausibility aggregate --runs $RUN_ROOT --task v2c --write-results $RESULTS
```

- `render-bev` reads `$SUB_ROOT/<agent>/<task>/<case>/scene.blend` (+ `world.json`). Flags: `--case`
  (repeatable), `--device CPU|GPU`, `--pixels` (long side, default 4000), `--blender` (else `$BLENDER`, else
  `blender` on `PATH`), `--overwrite`. A 4000 px render of a small scene takes about 3 min on CPU.
- `collect` re-runs the verifier on the host and stores only valid deliveries, under
  `$RUN_ROOT/<agent>/<task>/<case>/plausibility/{judge/,score.json}`. It needs Python 3.12 (the judge image's
  interpreter), because the judge's calculations are replayed and compared within 1e-12.
- From a results directory (`drivemirror results collect` writes `$RESULTS/<task>/plausibility.csv` with
  `agent,case_id,question_id,verdict`):

```bash
drivemirror eval plausibility aggregate --results $RESULTS --task all               # Plaus + families
drivemirror eval plausibility aggregate --results $RESULTS --task v2c --by question  # per question
```

## BEV output

`$RUN_ROOT/<agent>/<task>/<case>/plausibility/bev/`:

| file | content |
|---|---|
| `map.png` | the judged image: frame 1 from straight above (orthographic), 10 m grid, footprints at t=0, 0-8 s trajectories with time marks |
| `packet.json` | window, fps, BEV axes, `id_lookup` (map ID -> actor id), catalog of the submission's `*.py` files |
| `source/*.py` | copies of the submission's Python sources |
| `trajectories.json`, `entities.json`, `render_ledger.json`, `work/` | tracks, participants and signal heads, render record, Blender cache and logs |

BEV axes: origin = first-frame camera ground position, +y = camera forward, +x = right (metres). Map IDs:
vehicles `V1..`, two-wheelers `B1..`, pedestrians `P1..`, signals `S1..`; the ego box `E` is placed from the camera
pose and `data/banks/plausibility/ego_mounts.json` (or is the actor with id `ego`).

## Judge protocol

- Inputs: `instruction.md` (`drivemirror/eval/plausibility/prompts/instruction.md`), `input/scoring_prompt.en.md`
  (scoring rules), `input/map.png`, `input/packet.json`, `input/rubric.en.json`, `input/source/*.py`,
  `input/inputs.json`. Task resources: 8 CPUs, 24,576 MB, no GPU, agent timeout 8 h.
- The judge reads the map first, then may use at most 3 query rounds
  (`python3 -m drivemirror.bev_score.runtime query --request request.json`), each with up to 12 requests:
  `read` (up to 500 source lines), `search` (literal, up to 24 hits) or `calculate` (sandboxed arithmetic on
  returned source values). It never executes the delivered sources.
- Every pass/fail must reference the map; unassessable is allowed only after a query round; a collision verdict
  that cites source lines must also cite a calculation.
- `finalize` and the verifier replay every query and check that each question is answered once with valid
  evidence. The Harbor reward is delivery validity, never the scene's score. Task names are hashed.
