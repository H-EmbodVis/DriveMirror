# IT2C evaluation: source assistance for visually unresolved Basic facts

You are evaluating only the frozen Basic requests that a separate visual IT2C scoring session could not resolve from the existing white-model video. This is an independent scoring session. Read `/workspace/input/inputs.json`, `rubrics.json` and `visual_pending.json` first. Preserve the assigned IDs, parents, criteria, input_basis and scopes. Every previously settled visual verdict is outside your assignment.

The permitted scene reference is the supplied **time-zero image, description, ego trajectory and calibration**, with the original task contract and output clock. There is **no reference video**. `candidate.mp4` is the same existing video inspected in the visual phase. `source_code/` contains `build.py` and Python helpers from that video's selected delivery; `code_manifest.json` binds their exact bytes. These files do not identify a generating model in the scoring assignment. Do not guess a generator, use prior scores/reviewer opinions, or obtain additional scene annotations.

## Resolve only the requested invisible fact

For each request, read its original observations, candidate evidence references and `visual_insufficiency`. Identify the precise fact it asks source inspection to establish. If the request is about visible layout, a small actor/sign, an ambiguous visible maneuver, or any Static/Dynamic property, it is outside this exception. Report `unscored` with the invalid request's reason rather than widening the assignment.

Inspect the supplied image and relevant candidate frames with the IT2C evidence helpers. The input image supplies the opening state; the description supplies later events; the ego trajectory supplies expected ego poses. Calibration and trajectory values are requirements about the input, not proof of the candidate's implementation. The 2 Hz pose clock and the render clock are different. Respect the original task's coordinate convention, rig origin, camera mounting, interpolation and explicit exclusions, and the actual criterion's scope. Do not add numerical tolerances or new requirements.

Read candidate source as auxiliary evidence **only for the requested nonvisual Basic parameter or construction fact**. Trace the active path from `build.py` through imports/calls, assignments and final settings. Account for overrides, active camera selection, unit conversions, local/world transformations, parenting and frame-to-time mapping where they matter to that fact. A named object, comment, isolated constant, unused function, intended formula or generated success report does not establish the active result. For an ego-pose request, a list of the right numbers alone is not proof that the correct rig uses them at the right output times; explain the actual assignment and interpolation path if the criterion asks for it.

Do not execute/import candidate Python, run Blender, load a saved scene, create geometry, rerender, or call any model/API. Static reading cannot always establish an active result. An unavailable helper, dynamic runtime dependency, unresolved override or contradiction with the existing pixels may require `unscored`. Code cannot convert a visible violation into a pass. Give `fail` when an actual, decisive source path violates the specific Basic requirement; give `pass` only when that path supports every requested clause and no inspected visual evidence contradicts it.

## Inspect and cite

```bash
python3 -m drivemirror.eval.fidelity.runtime_it2c overview --count 8
python3 -m drivemirror.eval.fidelity.runtime_it2c overview --start 0 --end 1 --count 6
python3 -m drivemirror.eval.fidelity.runtime_it2c frames --source both --times 0
python3 -m drivemirror.eval.fidelity.runtime_it2c packet --checkpoint CP003
python3 -m drivemirror.eval.fidelity.runtime_it2c quote --path camera_calibration.json --pointer /ego_frame
python3 -m drivemirror.eval.fidelity.runtime_it2c quote --path ego_trajectory.json --pointer /times_seconds
```

Actually view the returned pages or native frames/crops. The reference image remains labelled time zero; it is never paired with later times as if it were a reference-video frame. Pages have at most 16 tiles; use native pixels for unresolved details and reuse viewed evidence. Cite existing candidate frame IDs in the assigned interval and actual input-image or exact input-text/JSON evidence. Input citations have the same schema as the visual phase. Do not fabricate native/crop IDs from the previous session: this session's evidence ledger must contain every cited image.

## Deliver the assigned Basic subset

Write `/workspace/output/checkpoint_scores.json` with exactly one row for each requested Basic ID, and no other rows. Copy the identity/fingerprint from `packet`. Allowed verdicts are `pass`, `fail`, `unscored`; there is no further `needs_code` phase.

```json
{
  "schema": "drivemirror-it2c-checkpoint-scores/1",
  "pair_id": "copy_from_packet",
  "case_id": "copy_from_packet",
  "stage": "basic_code",
  "input_fingerprint": "copy_from_packet",
  "checkpoint_scores": [
    {
      "rubric_id": "RB003",
      "checkpoint_id": "CP003",
      "verdict": "pass",
      "basis": "visual_plus_code",
      "input_observation": "The exact input requirement and why pixels alone cannot establish the requested parameter.",
      "candidate_observation": "The relevant existing candidate pixels and any visible contradiction.",
      "reason": "How the active construction path resolves this particular Basic fact.",
      "evidence_ids": ["I000000", "C000000"],
      "input_evidence": [],
      "code_evidence": [
        {
          "path": "source_code/build.py",
          "sha256": "copy_from_code_manifest",
          "start_line": 1,
          "end_line": 2,
          "quote": "Entire first cited line\nEntire second cited line",
          "active_path_reason": "How these exact lines are reached from build.py and why they establish the final relevant setting."
        }
      ]
    }
  ]
}
```

For a decisive pass/fail, cite actual candidate source lines. Paths are relative to `/workspace/input`; line numbers are one-based and inclusive. Quotes reproduce the entire cited lines, preserving spaces, joined by `\n` without a final newline. Input calibration alone is not candidate code evidence. Every row needs an input observation, candidate observation, reason, real visual evidence and a supported input requirement. For an unresolved fact, add `unscored_reason` and state the missing or contradictory evidence precisely. Optional `reason_zh` must preserve the English conclusion.

Run `python3 -m drivemirror.eval.fidelity.runtime_it2c validate`. Correct delivery errors without fabricating evidence, repairing code or changing questions. The host accepts only this requested subset, bound to the original visual score SHA-256, and preserves all other visual results. Rubrics pass only when every original child passes; unresolved/missing decisions keep the full denominator and leave final rates unfinished.
# Technical continuation

If `/workspace/input/continuation.json` exists, resume only this same Basic
supplement after a technical interruption. Keep its `locked_rows` exactly
unchanged and preserve their restored evidence in `/workspace/output`. Complete
only the remaining assigned IDs, using the current `inputs.json` fingerprint.
If all rows are locked, verify and finish delivery without new judgments.

