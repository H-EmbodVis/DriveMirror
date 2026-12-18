# Fidelity checkpoint banks

Frozen rubric banks for the fidelity judge, one JSON per scene. Each file is the exact `rubrics.json` the judge
receives (`drivemirror eval fidelity export-harbor` copies it unchanged).

```
data/banks/fidelity/
  v2c/<case_id>.json     100 V2C scenes: 1,884 rubrics, 4,466 checkpoints
  it2c/<case_id>.json    100 IT2C scenes: 1,338 rubrics, 3,267 checkpoints
```

## Format

```json
{
  "case_id": "v2c_003",
  "rubrics": [
    {"id": "R001", "title": "Frame-Zero Weather and Illumination", "primary_group": "B01",
     "checkpoints": [
       {"id": "CP001", "quota_group": "B01",
        "criterion": "At 0.0 s, the scene has clear daytime illumination ...",
        "time_scope": {"start_s": 0.0, "end_s": 0.0}}
     ]}
  ]
}
```

| Field | Meaning |
|---|---|
| `rubric.id`, `checkpoint.id` | IDs, unique within the scene; scores reference them |
| `rubric.primary_group` | sub-dimension (`B01`-`B08`, `S1`-`S6`, `D1`-`D3`); first letter = rubric category |
| `checkpoint.criterion` | the pass condition, judged literally |
| `checkpoint.time_scope` | window in seconds on the output clock; evidence must fall inside it (+/- 0.12 s) |
| `checkpoint.quota_group` | V2C only: the checkpoint's own sub-dimension (may differ from its rubric's) |
| `checkpoint.input_basis` | IT2C only: the task inputs that support the checkpoint (not graded) |

- Checkpoint category = first letter of `quota_group` (V2C) or of the parent rubric's `primary_group` (IT2C).
  Basic is written with two digits (`B01` = B1).
- A rubric passes only if all its checkpoints pass; unassessable counts as failed.
- Only Basic checkpoints can be re-judged from the build script; Static and Dynamic are judged from video only.
- IT2C has one rubric labelled `D4` (`it2c_059`, `RB020`); it counts as Dynamic.

## Sub-dimensions

| ID | Sub-dimension | ID | Sub-dimension |
|---|---|---|---|
| B1 | Weather and time of day | S1 | Participant presence and count |
| B2 | Camera calibration and mounting | S2 | Road topology and lane markings |
| B3 | Ego ground support | S3 | Traffic signals and controls |
| B4 | Interpenetration | S4 | Traffic signs |
| B5 | Ground contact of vehicles | S5 | Streetscape and road boundaries |
| B6 | Wheel rolling | S6 | Relative position and orientation |
| B7 | Motion continuity | D1 | Vehicle motion and interactions |
| B8 | Static-world stability | D2 | Vehicle lights and signal timing |
| | | D3 | Pedestrian actions and interactions |

## Counts

| Category | V2C rubrics | V2C checkpoints | IT2C rubrics | IT2C checkpoints |
|---|---:|---:|---:|---:|
| Basic | 792 | 840 | 501 | 502 |
| Static | 729 | 2,542 | 505 | 1,672 |
| Dynamic | 363 | 1,084 | 332 | 1,093 |
| Total | 1,884 | 4,466 | 1,338 | 3,267 |

A V2C scene has 16-20 rubrics and 30-50 checkpoints; an IT2C scene has 10-16 rubrics and 23-36 checkpoints.
IT2C has no B2 or B6 rubrics.
