"""Export DriveMirror generation scenes as self-contained Harbor (0.23.0) tasks.

One task per (task, case): ``<namespace>/DriveMirror-<task>-<case_id>``. The agent container holds the workspace
exactly as ``drivemirror gen stage`` writes it (``/workspace/{prompt.md, task.json, check_submission.py, input/,
output/}``); ``instruction.md`` is that ``prompt.md`` verbatim, so the agent receives the released prompt. Harbor
collects ``/workspace/output`` as the trial artifact. The verifier runs the format-only checker in a separate
container and writes ``reward.json`` (format validity only; scene quality is scored by the evaluation modules).

The images are built from public sources only: the official Blender 5.2.2 tarball (sha256 pinned), Node.js 22 with
Codex CLI 0.153.4 and Claude Code 2.1.263, mcp-for-blender in a venv, and the analysis packages of the reported runs.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import re
import shutil
from pathlib import Path
from typing import Any

from drivemirror import __version__
from drivemirror.common.cases import repo_root, source_of
from drivemirror.common.io import read_json, sha256_file, write_json, write_text
from drivemirror.generation.prompt import PROMPT_PROTOCOL, PROTOCOL_VERSIONS, RENDER, SCENE_SCHEMA, TASKS
from drivemirror.generation.stage import INPUT_FILES, stage_workspace

HARBOR_VERSION = "0.23.0"
ASSETS = Path(__file__).with_name("harbor_assets")
CHECKER = Path(__file__).with_name("checker.py")
EXPORT_FORMAT = "drivemirror-harbor/1"
DATASET_VERSION = "1.0.0"
TOOLS = {
    "blender": "5.2.2",
    "blender_tarball": "blender-5.2.2-linux-x64.tar.xz",
    "blender_sha256": "84098912789dc450e95697c4184fb8a90acbe5111c2ba4aede3fecb57806a168",
    "python": "3.11 (python:3.11-slim-bookworm)",
    "node": "22.17.0",
    "codex": "0.153.4",
    "claude_code": "2.1.263",
    "mcp_for_blender": "2.1.3",
    "mcp": "1.30.0",
    "numpy": "2.4.6",
    "scipy": "1.17.1",
    "opencv_python_headless": "4.14.0.94",
    "pillow": "12.3.0",
}
# Container-side contract (Harbor / Docker paths).
WORKDIR = "/workspace"
OUTPUT_ARTIFACT = "/workspace/output"
MCP_COMMAND = "/usr/local/bin/drivemirror-blender-mcp"
SNAPSHOT_COMMAND = "bash /opt/drivemirror/snapshot_output.sh"
AGENT_ENV = {
    "SDL_AUDIODRIVER": "dummy",
    "ALSOFT_DRIVERS": "null",
    "XDG_CACHE_HOME": "/workspace/.cache",
    "TMPDIR": "/workspace/scratch",
}
ENVIRONMENT_FILES = ("install_blender.sh", "requirements-tools.txt", "requirements-mcp.txt", "blender_mcp.py",
                     "blender_mcp_startup.py", "entrypoint.sh", "snapshot_output.sh")
VERIFIER_FILES = ("install_blender.sh", "test.sh", "verify.py")
EXECUTABLES = {"install_blender.sh", "blender_mcp.py", "entrypoint.sh", "snapshot_output.sh", "test.sh"}
VERIFIER_RESOURCES = {"cpus": 4, "memory_mb": 8192, "storage_mb": 20480}
# Export-root overlay for `harbor run --extra-docker-compose`: reserves one NVIDIA GPU on local Docker.
GPU_COMPOSE = "docker-gpu.compose.yaml"


def _harbor() -> tuple[Any, Any, Any]:
    try:
        from harbor.models.dataset.manifest import DatasetManifest
        from harbor.models.task.task import Task
        from harbor.publisher.packager import Packager
    except ImportError as error:
        raise RuntimeError("Harbor export requires Python 3.12+ and pip install 'drivemirror[harbor]'") from error
    if importlib.metadata.version("harbor") != HARBOR_VERSION:
        raise RuntimeError(f"this exporter is validated with harbor=={HARBOR_VERSION}; install the pinned harbor extra")
    return DatasetManifest, Task, Packager


def task_name(namespace: str, task: str, case_id: str) -> str:
    return f"{namespace}/DriveMirror-{task}-{case_id}"


def task_dirname(task: str, case_id: str) -> str:
    return f"{task}-{case_id}"


def _dataset_lookup(data_root: Path) -> dict[tuple[str, str], str]:
    manifest = data_root / "manifest.json"
    if not manifest.is_file():
        return {}
    cases = read_json(manifest).get("cases") or []
    return {(c["task"], c["case_id"]): c.get("dataset", "") for c in cases if "task" in c and "case_id" in c}


def select_cases(data_root: Path, task: str, case_ids: list[str] | None) -> list[tuple[str, str]]:
    """(task, case_id) pairs that are prepared under ``DATA/<task>/<case_id>/input``."""
    tasks = TASKS if task == "all" else (task,)
    found = [(t, p.parent.name) for t in tasks for p in sorted((data_root / t).glob("*/input")) if p.is_dir()]
    if case_ids:
        wanted = set(case_ids)
        found = [pair for pair in found if pair[1] in wanted]
        unknown = wanted - {c for _, c in found}
        if unknown:
            raise KeyError(f"case(s) not prepared under {data_root} for task {task}: {', '.join(sorted(unknown))}")
    if not found:
        raise FileNotFoundError(f"no prepared cases under {data_root} for task {task}")
    return found


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml_str(v) for v in values) + "]"


def task_config(
    *,
    name: str,
    task: str,
    case_id: str,
    dataset: str,
    input_condition: str,
    lens_model: str,
    prompt_sha256: str,
    cpus: int,
    memory_mb: int,
    storage_mb: int,
    gpus: int,
    agent_timeout: float,
    verifier_timeout: float,
    mcp: bool,
    allowed_hosts: list[str] | None,
) -> str:
    """task.toml text (Harbor 0.23.0 TaskConfig schema)."""
    label = task.upper()
    gpu_line = f"gpus = {gpus}\n" if gpus else ""
    network = (f'network_mode = "allowlist"\nallowed_hosts = {_toml_list(allowed_hosts)}\n' if allowed_hosts else "")
    env_lines = "".join(f"{k} = {_toml_str(v)}\n" for k, v in AGENT_ENV.items())
    mcp_block = ""
    if mcp:
        mcp_block = f'''
# The background Blender MCP session (blender -b) starts with the container; the healthcheck waits for its add-on port.
[environment.healthcheck]
command = "{MCP_COMMAND} ensure"
interval_sec = 5.0
timeout_sec = 150.0
start_period_sec = 0.0
retries = 3

# Harbor registers this stdio server with the agent (Claude Code: mcp__blender__* tools).
[[environment.mcp_servers]]
name = "blender"
transport = "stdio"
command = "{MCP_COMMAND}"
args = []
'''
    return f'''# DriveMirror {label} generation task for case {case_id} (exported by drivemirror {__version__}).
schema_version = "1.4"
artifacts = [{_toml_str(OUTPUT_ARTIFACT)}]

[task]
name = {_toml_str(name)}
description = {_toml_str(f"DriveMirror {label} {case_id} ({dataset}, {lens_model} camera): rebuild the driving scene as an editable Blender 5.2 scene")}
keywords = ["drivemirror", "blender", "driving", "scene-reconstruction", {_toml_str(task)}]

[metadata]
benchmark = "DriveMirror"
task = {_toml_str(task)}
case_id = {_toml_str(case_id)}
dataset = {_toml_str(dataset)}
input_condition = {_toml_str(input_condition)}
lens_model = {_toml_str(lens_model)}
prompt_protocol = {_toml_str(PROMPT_PROTOCOL)}
protocol_version = {_toml_str(PROTOCOL_VERSIONS[task])}
scene_schema = {_toml_str(SCENE_SCHEMA)}
prompt_sha256 = {_toml_str(prompt_sha256)}
code_version = {_toml_str(__version__)}
blender_version = {_toml_str(TOOLS["blender"])}
node_version = {_toml_str(TOOLS["node"])}
codex_version = {_toml_str(TOOLS["codex"])}
claude_code_version = {_toml_str(TOOLS["claude_code"])}
mcp_for_blender_version = {_toml_str(TOOLS["mcp_for_blender"] if mcp else "none")}
render = {{ width = {RENDER["width"]}, height = {RENDER["height"]}, fps = {RENDER["fps"]}, frames = {RENDER["frames"]}, duration = {RENDER["duration"]} }}

[agent]
timeout_sec = {float(agent_timeout)}

[environment]
build_timeout_sec = 3600.0
cpus = {cpus}
memory_mb = {memory_mb}
storage_mb = {storage_mb}
{gpu_line}workdir = "{WORKDIR}"
{network}
[environment.env]
{env_lines}{mcp_block}
[verifier]
timeout_sec = {float(verifier_timeout)}
environment_mode = "separate"

[verifier.environment]
build_timeout_sec = 3600.0
cpus = {VERIFIER_RESOURCES["cpus"]}
memory_mb = {VERIFIER_RESOURCES["memory_mb"]}
storage_mb = {VERIFIER_RESOURCES["storage_mb"]}
workdir = "{WORKDIR}"

# After the agent phase, before artifact collection: stop leftover agent/render processes and snapshot output/.
[[verifier.collect]]
command = "{SNAPSHOT_COMMAND}"
timeout_sec = 120.0
'''


# Appended to the agent Dockerfile of --no-mcp exports, before the workspace is copied: no MCP session starts and the
# launcher, its virtualenv and the add-on are removed, so the agent cannot start one either.
NO_MCP_DOCKERFILE = """# --no-mcp export: no Blender MCP server in this image.
ENV DRIVEMIRROR_MCP=0
RUN rm -rf /usr/local/bin/drivemirror-blender-mcp /opt/drivemirror-mcp /opt/drivemirror/mcp
"""
WORKSPACE_MARKER = "# The workspace exactly as `drivemirror gen stage` writes it"


def agent_dockerfile(mcp: bool) -> str:
    """The agent image recipe; ``mcp=False`` strips the Blender MCP server from the image."""
    text = (ASSETS / "Dockerfile.agent").read_text(encoding="utf-8")
    if mcp:
        return text
    head, marker, tail = text.partition(WORKSPACE_MARKER)
    if not marker:
        raise RuntimeError("Dockerfile.agent: workspace marker not found")
    return head + NO_MCP_DOCKERFILE + marker + tail


def _copy_asset(name: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ASSETS / name, target)
    target.chmod(0o755 if name in EXECUTABLES else 0o644)


def _write_task(
    out: Path,
    data_root: Path,
    task: str,
    case_id: str,
    dataset: str,
    namespace: str,
    resources: dict[str, Any],
    mcp: bool,
    allowed_hosts: list[str] | None,
) -> Path:
    root = out / task_dirname(task, case_id)
    workspace = stage_workspace(data_root, task, case_id, root / "environment" / "workspace", mcp=mcp)
    prompt = (workspace / "prompt.md").read_text(encoding="utf-8")
    task_info = read_json(workspace / "task.json")
    calibration = read_json(workspace / "input" / "camera_calibration.json")
    lens = "fisheye" if calibration["camera"]["model"] == "ftheta" else "perspective"
    write_text(root / "instruction.md", prompt)
    write_text(root / "task.toml", task_config(
        name=task_name(namespace, task, case_id), task=task, case_id=case_id, dataset=dataset,
        input_condition=task_info["input_condition"], lens_model=lens,
        prompt_sha256=hashlib.sha256(prompt.encode("utf-8")).hexdigest(), mcp=mcp, allowed_hosts=allowed_hosts,
        **resources))
    env = root / "environment"
    write_text(env / "Dockerfile", agent_dockerfile(mcp))
    for name in ENVIRONMENT_FILES:
        _copy_asset(name, env / name)
    tests = root / "tests"
    _copy_asset("Dockerfile.verifier", tests / "Dockerfile")
    for name in VERIFIER_FILES:
        _copy_asset(name, tests / name)
    shutil.copyfile(CHECKER, tests / "check_submission.py")
    write_json(tests / "render.json", dict(RENDER))
    return root


def export_harbor(
    data_root: Path,
    out: Path,
    *,
    namespace: str,
    task: str = "all",
    case_ids: list[str] | None = None,
    cpus: int = 8,
    memory_mb: int = 20480,
    storage_mb: int = 51200,
    gpus: int = 0,
    agent_timeout: float = 57600,
    verifier_timeout: float = 900,
    mcp: bool = True,
    allowed_hosts: list[str] | None = None,
) -> dict[str, Any]:
    """Create a new export directory; refuses to overwrite one. Returns the export manifest without per-task rows.

    ``gpus`` defaults to 0 so that the tasks run on Harbor's local Docker environment, which has no GPU allocation
    and rejects any task that requests one. The reported runs had one GPU per task. For a GPU-capable Harbor environment
    export with ``gpus=1`` (CLI ``--gpus 1``); on local Docker keep 0 and pass the export-root
    ``docker-gpu.compose.yaml`` to ``harbor run --extra-docker-compose``.
    """
    DatasetManifest, Task, Packager = _harbor()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", namespace) or ".." in namespace:
        raise ValueError("invalid Harbor organization namespace")
    if min(cpus, memory_mb, storage_mb, agent_timeout, verifier_timeout) <= 0 or gpus < 0:
        raise ValueError("resources and timeouts must be positive; the GPU count may be zero")
    if task not in (*TASKS, "all"):
        raise ValueError(f"unknown task {task!r}")
    data_root, out = Path(data_root).resolve(), Path(out).resolve()
    if out == data_root or out.is_relative_to(data_root):
        raise ValueError("the export directory must be outside the data root")
    pairs = select_cases(data_root, task, case_ids)
    datasets = _dataset_lookup(data_root)
    out.mkdir(parents=True, exist_ok=False)
    resources = dict(cpus=cpus, memory_mb=memory_mb, storage_mb=storage_mb, gpus=gpus,
                     agent_timeout=agent_timeout, verifier_timeout=verifier_timeout)
    manifest_tasks, audit = [], []
    for task_id, case_id in pairs:
        dataset = datasets.get((task_id, case_id)) or source_of(case_id)
        root = _write_task(out, data_root, task_id, case_id, dataset, namespace, resources, mcp, allowed_hosts)
        parsed = Task(root)  # validates with the installed Harbor schema
        name = task_name(namespace, task_id, case_id)
        if parsed.name != name or parsed.instruction != (root / "instruction.md").read_text(encoding="utf-8"):
            raise RuntimeError(f"Harbor parsed {root.name} differently than written")
        digest, files = Packager.compute_content_hash(root)
        manifest_tasks.append({"name": name, "digest": "sha256:" + digest})
        workspace = root / "environment" / "workspace"
        audit.append({
            "name": name, "path": root.name, "task": task_id, "case_id": case_id, "dataset": dataset,
            "digest": "sha256:" + digest, "files": len(files),
            "prompt_sha256": sha256_file(root / "instruction.md"),
            "inputs": {n: sha256_file(workspace / "input" / n) for n in INPUT_FILES[task_id]},
        })
    manifest = DatasetManifest.model_validate({
        "dataset": {"name": f"{namespace}/DriveMirror", "version": DATASET_VERSION,
                    "description": "DriveMirror: coding agents rebuild real driving clips as editable Blender scenes "
                                   "(V2C: video to code; IT2C: image and text to code)",
                    "keywords": ["drivemirror", "blender", "autonomous-driving", "3d", "agent"]},
        "tasks": manifest_tasks,
    })
    write_text(out / "dataset.toml", manifest.to_toml())
    shutil.copyfile(ASSETS / "README.md", out / "README.md")
    shutil.copyfile(ASSETS / GPU_COMPOSE, out / GPU_COMPOSE)  # opt-in local GPU overlay (docs/harbor.md#gpu)
    license_file = repo_root() / "LICENSE"
    if license_file.is_file():
        shutil.copyfile(license_file, out / "LICENSE")
    data_manifest = data_root / "manifest.json"
    report = {
        "format": EXPORT_FORMAT,
        "harbor_version": HARBOR_VERSION,
        "code_version": __version__,
        "dataset_name": manifest.dataset.name,
        "dataset_version": DATASET_VERSION,
        "dataset_digest": "sha256:" + manifest.compute_content_hash(),
        "task_count": len(audit),
        "prompt_protocol": PROMPT_PROTOCOL,
        "protocol_versions": dict(PROTOCOL_VERSIONS),
        "scene_schema": SCENE_SCHEMA,
        "render": dict(RENDER),
        "blender_mcp": mcp,
        "tools": dict(TOOLS),
        "resources": {**resources, "verifier": dict(VERIFIER_RESOURCES),
                      "network": {"mode": "allowlist", "allowed_hosts": allowed_hosts} if allowed_hosts else
                      {"mode": "public"}},
        "source_data_manifest_sha256": sha256_file(data_manifest) if data_manifest.is_file() else None,
        "tasks": audit,
    }
    write_json(out / "export_manifest.json", report)
    files = sorted(p for p in out.rglob("*") if p.is_file())
    write_text(out / "SHA256SUMS", "".join(f"{sha256_file(p)}  {p.relative_to(out).as_posix()}\n" for p in files))
    return {k: v for k, v in report.items() if k != "tasks"}


def validate_export(out: Path) -> dict[str, Any]:
    """Re-load every exported task with Harbor and re-check its content digest and the SHA256SUMS file."""
    DatasetManifest, Task, Packager = _harbor()
    out = Path(out)
    manifest = DatasetManifest.from_toml_file(out / "dataset.toml")
    report = read_json(out / "export_manifest.json")
    by_name = {row["name"]: row for row in report["tasks"]}
    errors = []
    for ref in manifest.tasks:
        row = by_name.get(ref.name)
        if row is None:
            errors.append(f"{ref.name}: missing from export_manifest.json")
            continue
        parsed = Task(out / row["path"])
        digest, _ = Packager.compute_content_hash(out / row["path"])
        if parsed.name != ref.name or "sha256:" + digest != ref.digest:
            errors.append(f"{ref.name}: name or digest mismatch")
    for line in (out / "SHA256SUMS").read_text().splitlines():
        digest, rel = line.split("  ", 1)
        if sha256_file(out / rel) != digest:
            errors.append(f"SHA256SUMS mismatch: {rel}")
    return {"tasks": len(manifest.tasks), "errors": errors}
