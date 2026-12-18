# Prompts

Every prompt is a plain Markdown file inside the package that uses it. This folder indexes them and holds rendered
examples ([examples/](examples/README.md)). The generation prompt is the agent's only instruction; each judge prompt
is the `instruction.md` of a Harbor judge task.

| Prompt | Used by | Task | Stage | Source file in the package | Rendered example |
|---|---|---|---|---|---|
| V2C generation template | generation agent | V2C | generation | `drivemirror/generation/prompts/v2c.md` | [v2c_physicalai](examples/generation/v2c_physicalai.md), [v2c_navsim](examples/generation/v2c_navsim.md), [v2c_nuscenes](examples/generation/v2c_nuscenes.md) |
| IT2C generation template | generation agent | IT2C | generation | `drivemirror/generation/prompts/it2c.md` | [it2c_physicalai](examples/generation/it2c_physicalai.md), [it2c_navsim](examples/generation/it2c_navsim.md), [it2c_nuscenes](examples/generation/it2c_nuscenes.md) |
| Fisheye camera notes (PhysicalAI-AV) | generation agent | V2C / IT2C | generation | `drivemirror/generation/prompts/camera_fisheye_v2c.md`, `camera_fisheye_it2c.md` | inside the `*_physicalai` examples |
| Perspective camera notes (NAVSIM, nuScenes) | generation agent | V2C / IT2C | generation | `drivemirror/generation/prompts/camera_pinhole.md` (+ sentences in `drivemirror/generation/prompt.py`) | inside the `*_navsim` / `*_nuscenes` examples |
| Hood rule and hood check (fisheye only) | generation agent | V2C / IT2C | generation | `drivemirror/generation/prompt.py` (`HOOD_RULE`, `HOOD_CHECK`) | inside the `*_physicalai` examples |
| Workspace rules | generation agent | V2C / IT2C | generation | `drivemirror/generation/prompts/workspace_rules.md` | inside every generation example |
| Blender MCP note | generation agent | V2C / IT2C | generation | `drivemirror/generation/prompts/mcp_note.md` | inside every generation example |
| V2C fidelity judge, visual | fidelity judge | V2C | visual | `drivemirror/eval/fidelity/prompts/v2c_visual.md` | [fidelity/v2c_visual](examples/fidelity/v2c_visual.md) |
| V2C fidelity judge, code review | fidelity judge | V2C | basic_code | `drivemirror/eval/fidelity/prompts/v2c_basic_code.md` | [fidelity/v2c_basic_code](examples/fidelity/v2c_basic_code.md) |
| IT2C fidelity judge, visual | fidelity judge | IT2C | visual | `drivemirror/eval/fidelity/prompts/it2c_visual.md` | [fidelity/it2c_visual](examples/fidelity/it2c_visual.md) |
| IT2C fidelity judge, code review | fidelity judge | IT2C | basic_code | `drivemirror/eval/fidelity/prompts/it2c_basic_code.md` | [fidelity/it2c_basic_code](examples/fidelity/it2c_basic_code.md) |
| Plausibility scoring rules (three verdicts, v3.2) | plausibility judge | V2C / IT2C | BEV judge | `drivemirror/eval/plausibility/prompts/scoring_prompt.en.md` | [plausibility/scoring_prompt.en](examples/plausibility/scoring_prompt.en.md) |
| Plausibility judge task instruction | plausibility judge | V2C / IT2C | BEV judge | `drivemirror/eval/plausibility/prompts/instruction.md` | [plausibility/instruction](examples/plausibility/instruction.md) |

`drivemirror/eval/plausibility/prompts/prompt_lock.json` pins the SHA-256 of both plausibility prompts; the judge
runtime refuses tasks whose prompts do not match it.

## Rendering

```bash
# print the generation prompt of one prepared case (exactly what the agent receives)
drivemirror gen prompt --task v2c --case v2c_003 --data $DATA_ROOT

# regenerate examples/ (needs the calibration files of the six example cases in $DATA_ROOT)
python scripts/render_prompts.py --data $DATA_ROOT
python scripts/render_prompts.py --data $DATA_ROOT --check

# compare the instruction.md of exported Harbor tasks with the released prompts
python scripts/render_prompts.py --check-export ../DriveMirror-harbor --check-export judge_tasks
```
