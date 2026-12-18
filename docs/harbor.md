# Run DriveMirror generation with Harbor

Every prepared case exports as a self-contained [Harbor](https://pypi.org/project/harbor/) 0.23.0 task: the
generation prompt, a public agent image recipe, the staged workspace ([generation.md](generation.md)), a separate
format-check verifier and content-hashed manifests. Export writes local files only.

## Export

Harbor needs Python 3.12+ (the rest of DriveMirror: 3.10+).

```bash
python -m pip install -e '.[harbor]'          # installs harbor==0.23.0
drivemirror gen export-harbor --data $DATA_ROOT --task all --out ../DriveMirror-harbor --namespace <org>
drivemirror gen export-harbor --data $DATA_ROOT --task v2c --case v2c_003 --case navsim_v2c_012 \
  --out ../DriveMirror-harbor-small --namespace <org>
```

| Flag | Default | Meaning |
|---|---|---|
| `--namespace` | (required) | Harbor organization; tasks are named `<org>/DriveMirror-<task>-<case_id>` |
| `--case` | all prepared | repeatable |
| `--cpus`, `--memory-mb`, `--storage-mb` | 8, 20480, 51200 | agent container resources (verifier: 4 cores, 8 GiB) |
| `--gpus` | 0 | see [GPU](#gpu) |
| `--agent-timeout` | 57600 (16 h) | keep the default |
| `--verifier-timeout` | 900 | seconds |
| `--allowed-host` | none (open network) | repeatable; allowlist network for the agent, see [Network](#network) |
| `--no-mcp` | off | no Blender MCP server and no MCP note in the prompt |

The exporter refuses an existing output directory and any path inside the data root.

```text
DriveMirror-harbor/
  dataset.toml            <org>/DriveMirror, every task with its content digest
  export_manifest.json    tool pins, resources, protocol versions, input SHA-256s
  SHA256SUMS              all exported files (check with: sha256sum -c SHA256SUMS)
  README.md
  docker-gpu.compose.yaml overlay for GPU runs on local Docker
  v2c-v2c_003/
    task.toml             Harbor TaskConfig schema 1.4
    instruction.md        = environment/workspace/prompt.md
    environment/          agent Dockerfile, workspace/, install and MCP scripts
    tests/                verifier Dockerfile, test.sh, verify.py, check_submission.py
```

## The agent image

Built from public sources; versions are pinned and asserted at build time.

| Component | Version |
|---|---|
| Base | `python:3.11-slim-bookworm` + `node:22.17.0-bookworm-slim` |
| Blender | 5.2.2 official Linux build (SHA-256 checked), `/opt/blender` |
| Python tools | numpy 2.4.6, scipy 1.17.1, opencv-python-headless 4.14.0.94, Pillow 12.3.0 |
| System | Debian `ffmpeg`/`ffprobe`, X11/GL client libs (no X server), Mesa EGL |
| Agents | `@openai/codex@0.153.4`, `@anthropic-ai/claude-code@2.1.263` |
| Blender MCP | `mcp-for-blender==2.1.3` (`mcp==1.30.0`), own virtualenv |

- Record your image digest (`docker image inspect`): transitive packages resolve at build time.
- Cycles uses CUDA/OptiX if a GPU is present, else the CPU. EEVEE and Workbench do not work headless.
- **Blender MCP:** one stdio server `blender` connected to a background Blender session (`blender -b`, port 9876)
  that the entrypoint starts. The final scene must still come from `build.py`.
- The agent starts in `/workspace`. Harbor collects `/workspace/output`; a collect hook also writes `output.tgz`.

## Run

Needs Docker (or another Harbor environment, `-e <type>`) and model credentials for the agent. The default export
renders on CPU.

```bash
# GPT models: Codex CLI
harbor run -p ../DriveMirror-harbor/v2c-v2c_003 -a codex --ak version=0.153.4 \
  --ak reasoning_effort=max --ak reasoning_summary=detailed -m <provider/model>

# all other models: Claude Code
harbor run -p ../DriveMirror-harbor/v2c-v2c_003 -a claude-code --ak version=2.1.263 \
  --ak reasoning_effort=max --ak max_turns=2000 \
  --ae CLAUDE_CODE_AUTO_COMPACT_WINDOW=750000 --ae CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH=1 \
  --ae CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS=2 --ae CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1 \
  -m <provider/model>

# a whole export (every immediate task subdirectory)
harbor run -p ../DriveMirror-harbor -n 4 -a codex --ak version=0.153.4 --ak reasoning_effort=max -m <provider/model>
```

- Always pass `--ak version=...`, or Harbor may install a different CLI than the image pins.
- Pass the export directory to `-p`, not `dataset.toml`.
- To run part of an export, filter by task directory name: `-i v2c-v2c_003` (repeatable, globs allowed). The
  `<org>/DriveMirror-...` task name does not match a local export.
- `<provider/model>` is your provider's model name.

### Model endpoint

Set the provider's key (and base URL for a custom gateway) in the shell that runs `harbor run`; Harbor passes them
to the agent in the container:

```bash
export <PROVIDER>_API_KEY=<key>
export <PROVIDER>_BASE_URL=<gateway-url>      # custom gateway only
harbor run ... -a <agent> -m <provider>/<model> ...
```

### GPU

Harbor 0.23.0's local Docker cannot allocate GPUs, so the default export requests none. To use an NVIDIA GPU:

- **Local Docker** (NVIDIA Container Toolkit installed): add the overlay, which gives one GPU to the agent only:

  ```bash
  harbor run -p ../DriveMirror-harbor/v2c-v2c_003 --extra-docker-compose ../DriveMirror-harbor/docker-gpu.compose.yaml \
    -a codex --ak version=0.153.4 --ak reasoning_effort=max --ak reasoning_summary=detailed -m <provider/model>
  ```

- **GPU-capable Harbor environment** (`-e modal`, `-e daytona`, `-e gke`, ...): export with `--gpus 1`:

  ```bash
  drivemirror gen export-harbor --data $DATA_ROOT --task all --out ../DriveMirror-harbor-gpu --namespace <org> --gpus 1
  harbor run -p ../DriveMirror-harbor-gpu/v2c-v2c_003 -e <gpu-capable environment> -a codex --ak version=0.153.4 \
    --ak reasoning_effort=max --ak reasoning_summary=detailed -m <provider/model>
  ```

  A `--gpus 1` export needs `--override-gpus 0` on local Docker.

Report the GPU setting with your results.

### Per-agent settings

| Agents | Harness | Effort | Context | Auto-compact window |
|---|---|---|---|---|
| gpt-6-astra, gpt-6.1-sol, gpt-6.1-terra | Codex 0.153.4 | max | 1M | harness default |
| claude-opus-5.5, claude-sonnet-5.5, gemini-4-argon, kimi-k3.1-pro, deepseek-v4.1-flash, kimi-k3, muse-spark-1.3, mimo-v2.6-pro, qwen3.8-max, doubao-seed-2.1-pro | Claude Code 2.1.263 | max | 1M | 750K |
| glm-5.3-flash | Claude Code 2.1.263 | max | 1M | 900K |
| grok-4.7 | Claude Code 2.1.263 | xhigh | 500K | 450K |

- **Codex:** `reasoning_summary=detailed`.
- **Claude Code:** `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH=1`, `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS=2`,
  `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`; 2,000 iterations; API and stream-idle timeouts of 30-60 min; 131,072
  output tokens where the endpoint allows it.
- **glm-5.3-flash:** 500 iterations, 2 h API timeout, 128,000 output tokens, `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=90`.
- Pass environment settings with `--ae NAME=VALUE`.
- **Timeout:** 16 h (57,600 s) for every agent, the `--agent-timeout` default.

### Network

The prompt forbids network use, but the container has public network access by default. The evaluation banks are
public, so **for runs you report, export with `--allowed-host <model endpoint host>`** (repeatable).

## Verifier and reward

The verifier runs in a separate container (`tests/Dockerfile`, same Blender and FFmpeg) on the restored
`/workspace/output`. `tests/verify.py` rejects symlinks that leave the delivery, runs `check_submission.py`
([format checker](generation.md#5-format-checker)) and writes `/logs/verifier/reward.json`:

```json
{"reward": 1, "format_valid": 1, "complete": 1}
```

| Field | 1 means |
|---|---|
| `reward` | no gate errors (scorable) |
| `format_valid` | no gate or format errors |
| `complete` | all six deliverables present |

`metrics.json` holds the full checker report. There is no oracle solution.

## Collect

```bash
drivemirror gen collect --jobs jobs/<job> --agent gpt-6.1-sol --out $SUB_ROOT
drivemirror gen check $SUB_ROOT/gpt-6.1-sol --task v2c --jobs 8
```

- For each (task, case), takes the latest trial with an output (`--select best`: highest verifier reward).
- Copies `<trial>/artifacts/workspace/output/` (fallback: `output.tgz`) to `$SUB_ROOT/<agent>/<task>/<case_id>/`.
- Re-runs the format checker (`--blender`, `--no-blend`) and writes `run.json`: `agent`, `harness`,
  `harness_version`, `model`, `seconds` (agent phase), `status` (`complete`, `incomplete`, `format_errors`,
  `unscorable`), `check` and a `harbor` block (trial, times, rewards).
- Exits non-zero unless every case is complete. `--overwrite` replaces an earlier collection.

## Verify and publish

Export validation does not build images.
Before reporting, run one fisheye V2C, one perspective V2C and one IT2C task and check that the MCP server answers
(`get_scene_info`), Cycles renders, and the verifier writes `reward.json`.

```bash
harbor auth login
harbor publish ../DriveMirror-harbor --tag v1 --public
```

Keep dataset, code and agent versions with your results.
