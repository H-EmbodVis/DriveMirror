# DriveMirror generation tasks for Harbor

A Harbor export of the DriveMirror generation tasks: V2C (video to code) and IT2C (first image + text + ego
trajectory to code). `dataset.toml` pins every task's content digest. Each task directory holds:

- `instruction.md`: the prompt (= `environment/workspace/prompt.md`);
- `environment/`: the agent image (Blender 5.2.2, FFmpeg, Codex CLI 0.153.4, Claude Code 2.1.263, Blender MCP)
  and the workspace;
- `tests/`: a separate verifier that runs the format checker on `/workspace/output`.

Requirements: Linux x86-64, Python 3.12+, Harbor 0.23.0, Docker (or another Harbor environment). Defaults: 8 CPUs,
20 GiB RAM, 50 GiB storage, no GPU, 16 h agent timeout (`export_manifest.json`, `resources`).

```bash
sha256sum -c SHA256SUMS
python -m pip install harbor==0.23.0
harbor run -p ./v2c-v2c_003 -a codex --ak version=0.153.4 --ak reasoning_effort=max -m <provider/model>          # GPT models
harbor run -p ./v2c-v2c_003 -a claude-code --ak version=2.1.263 --ak reasoning_effort=max -m <provider/model>    # other models
harbor run -p . -a codex --ak version=0.153.4 --ak reasoning_effort=max -m <provider/model>                      # every task
```

- Keep `--ak version=...` so Harbor uses the CLI version the image pins.
- GPU on local Docker: add `--extra-docker-compose docker-gpu.compose.yaml` (needs the NVIDIA Container Toolkit).
  On a GPU-capable environment (`-e <type>`), re-export with `drivemirror gen export-harbor --gpus 1`; such an
  export needs `--override-gpus 0` on local Docker.
- For runs you report, export with `--allowed-host <model endpoint>`: the evaluation banks are public.

Deliveries land in `<trial>/artifacts/workspace/output/`. `/logs/verifier/reward.json` holds 0/1 format checks
`reward` (scorable), `format_valid` and `complete`. There is no `solution/`. Collect and check:

```bash
drivemirror gen collect --jobs jobs/<job> --agent <agent-name> --out submissions
drivemirror gen check submissions/<agent-name> --task v2c
```

See `docs/harbor.md` in the DriveMirror repository for export options, per-agent settings and publishing.
