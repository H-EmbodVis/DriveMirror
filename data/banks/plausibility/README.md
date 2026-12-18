# Plausibility question bank

- `questions.json`: the 15 questions (bank `bev_compliance_fixed_v2_en`): collision C1-C4, topology T1-T6,
  motion M1-M5.
- `v2c/<case_id>.json`, `it2c/<case_id>.json`: the questions asked for each scene (V2C 1,038, IT2C 998 in total).
  Each file is the exact `rubric.en.json` the BEV judge receives, the same for all agents.
- `ego_mounts.json`: per scene, the front-camera mount relative to the ego rig origin (forward, left, height,
  yaw), from the public dataset calibration. The BEV renderer uses it to place the ego box.

See [docs/eval_plausibility.md](../../../docs/eval_plausibility.md) for the judge and the scoring.
