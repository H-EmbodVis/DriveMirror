"""Export fidelity judge tasks in Harbor format: one task per (agent, case, stage).

Reproduces the task layout used for the reported fidelity judging, as Harbor tasks::

    <out>/<task>-<case>-<stage>-<token>/
      instruction.md                  judge prompt (prompts/<task>_<stage>.md)
      task.toml                       agent 28800 s, verifier 900 s, build 3600 s, 8 CPU, 24576 MB, 0 GPU
      fidelity_task.json              host-side metadata (agent, case, stage); never copied into the container
      environment/Dockerfile          public python base + ffmpeg + Pillow; input made read-only
      environment/workspace/input/    frozen judge inputs (see package.py)
      environment/workspace/project/  the minimal drivemirror runtime (validator and evidence tools)
      tests/test.sh                   runs ``validate``; reward = delivery validity, never the scene's score
      solution/solve.sh               no oracle

Run the exported directory with the Codex agent, e.g.::

    harbor run -p <out> -a codex -m <provider>/gpt-6.1-sol --ak version=0.153.4 \
        --ak reasoning_effort=xhigh --ak reasoning_summary=detailed --ak web_search=disabled
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Iterable

from drivemirror.common.io import portable_text, read_json, write_json, write_text
from drivemirror.eval.fidelity import package
from drivemirror.eval.fidelity.package import Pair, PackageError

PACKAGE_ROOT = Path(__file__).resolve().parents[2]  # .../drivemirror
PROMPTS = Path(__file__).resolve().parent / "prompts"
RUNTIME_FILES = (
    "__init__.py",
    "eval/__init__.py",
    "eval/fidelity/__init__.py",
    "eval/fidelity/contract.py",
    "eval/fidelity/media.py",
    "eval/fidelity/runtime_v2c.py",
    "eval/fidelity/runtime_it2c.py",
)
RUNTIME_MODULE = {"v2c": "drivemirror.eval.fidelity.runtime_v2c", "it2c": "drivemirror.eval.fidelity.runtime_it2c"}
TASK_META = "fidelity_task.json"
TASK_SCHEMA = "drivemirror-fidelity-task/1"

# Judge container contract (reported settings).
AGENT_TIMEOUT_SEC = 28800.0
VERIFIER_TIMEOUT_SEC = 900.0
BUILD_TIMEOUT_SEC = 3600.0
CPUS = 8
MEMORY_MB = 24576
STORAGE_MB = 51200
BASE_IMAGE = "python:3.12-slim-bookworm"
PILLOW_VERSION = "13.0.0"
WORKSPACE = "/workspace"  # container-side paths fixed by the judge prompts

DOCKERFILE = f"""FROM {BASE_IMAGE}
RUN apt-get update \\
 && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core ca-certificates curl ripgrep \\
 && rm -rf /var/lib/apt/lists/*
RUN python3 -m pip install --no-cache-dir Pillow=={PILLOW_VERSION}
ENV PYTHONPATH={WORKSPACE}/project PYTHONDONTWRITEBYTECODE=1 TMPDIR={WORKSPACE}/scratch XDG_CACHE_HOME={WORKSPACE}/.cache
COPY workspace/ {WORKSPACE}/
RUN mkdir -p {WORKSPACE}/output {WORKSPACE}/scratch {WORKSPACE}/.cache \\
 && chmod -R a-w {WORKSPACE}/input {WORKSPACE}/project \\
 && chmod -R a+rwX {WORKSPACE}/output {WORKSPACE}/scratch {WORKSPACE}/.cache
WORKDIR {WORKSPACE}
CMD ["/bin/bash"]
"""

TEST_SH = """#!/bin/bash
# Harbor verifier: the reward is the validity of the score delivery, never the candidate's score.
set -uo pipefail
mkdir -p /logs/verifier
if PYTHONPATH={workspace}/project python3 -P -m {module} validate; then  # -P: cwd cannot shadow the runtime
  printf '{{"reward": 1}}\\n' > /logs/verifier/reward.json
else
  printf '{{"reward": 0}}\\n' > /logs/verifier/reward.json
  exit 1
fi
"""

SOLVE_SH = """#!/bin/bash
printf 'The fidelity judge has no oracle solution.\\n' >&2
exit 1
"""


def task_toml(task: str, stage: str) -> str:
    return f"""version = "1.0"
artifacts = ["{WORKSPACE}/output"]

[metadata]
category = "drivemirror-fidelity-judge"
tags = ["{task}", "fidelity", "{stage}", "cpu"]

[agent]
timeout_sec = {AGENT_TIMEOUT_SEC}

[verifier]
timeout_sec = {VERIFIER_TIMEOUT_SEC}

[environment]
build_timeout_sec = {BUILD_TIMEOUT_SEC}
cpus = {CPUS}
memory_mb = {MEMORY_MB}
storage_mb = {STORAGE_MB}
gpus = 0

[environment.env]
PYTHONPATH = "{WORKSPACE}/project"
PYTHONDONTWRITEBYTECODE = "1"
TMPDIR = "{WORKSPACE}/scratch"
XDG_CACHE_HOME = "{WORKSPACE}/.cache"
"""


def task_name(pair: Pair, stage: str) -> str:
    return f"{pair.task}-{pair.case_id}-{stage}-{package.task_token(pair.agent, pair.task, pair.case_id)}".replace("_", "-")


def copy_runtime(project_dir: Path) -> None:
    for rel in RUNTIME_FILES:
        target = project_dir / "drivemirror" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        source = PACKAGE_ROOT / rel
        if rel == "__init__.py":
            # Only the version string; the full package __init__ is not needed by the runtime.
            from drivemirror import __version__

            target.write_text(f'"""DriveMirror fidelity judge runtime (container copy)."""\n\n__version__ = "{__version__}"\n',
                              encoding="utf-8")
        elif rel == "eval/__init__.py":
            target.write_text("", encoding="utf-8")
        else:
            shutil.copyfile(source, target)


def export_task(pair: Pair, stage: str, out_root: Path, *, runs_root: Path | None = None, overwrite: bool = False) -> Path:
    """Write one Harbor judge task and return its directory."""
    if stage not in package.STAGES:
        raise ValueError(f"unknown stage {stage!r}")
    task_dir = Path(out_root) / task_name(pair, stage)
    if task_dir.exists():
        if not overwrite:
            raise FileExistsError(f"{task_dir} exists (pass --overwrite to replace it)")
        shutil.rmtree(task_dir)
    workspace = task_dir / "environment" / "workspace"
    inp = workspace / "input"
    try:
        if stage == "visual":
            meta = package.freeze_visual(pair, inp)
        else:
            if runs_root is None:
                raise PackageError("the basic_code stage needs --runs (collected visual deliveries)")
            visual_dir = Path(runs_root) / pair.agent / pair.task / pair.case_id / "fidelity" / "visual"
            visual = package.load_visual_delivery(visual_dir)
            meta = package.freeze_basic(pair, inp, visual, check_fingerprint=task_dir / ".scratch")
            shutil.rmtree(task_dir / ".scratch", ignore_errors=True)
    except BaseException:
        shutil.rmtree(task_dir, ignore_errors=True)
        raise
    copy_runtime(workspace / "project")
    (workspace / "output").mkdir(parents=True, exist_ok=True)
    write_text(task_dir / "instruction.md", (PROMPTS / f"{pair.task}_{stage}.md").read_text(encoding="utf-8"))
    write_text(task_dir / "task.toml", task_toml(pair.task, stage))
    write_text(task_dir / "environment" / "Dockerfile", DOCKERFILE)
    test_sh = task_dir / "tests" / "test.sh"
    write_text(test_sh, TEST_SH.format(workspace=WORKSPACE, module=RUNTIME_MODULE[pair.task]))
    solve_sh = task_dir / "solution" / "solve.sh"
    write_text(solve_sh, SOLVE_SH)
    for script in (test_sh, solve_sh):
        script.chmod(0o755)
    write_json(task_dir / TASK_META, {
        "schema": TASK_SCHEMA, "agent": pair.agent, "task": pair.task, "case_id": pair.case_id, "stage": stage,
        "pair_id": pair.pair_id, "candidate_id": pair.candidate_id,
        "input_fingerprint": package.runtime_v2c.canonical_sha(meta)})
    return task_dir


def export_many(pairs: Iterable[Pair], stage: str, out_root: Path, *, runs_root: Path | None = None,
                overwrite: bool = False, log=sys.stderr) -> dict:
    """Export every pair; pairs that cannot be packaged (e.g. no ``needs_code`` rows) are reported, not fatal."""
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    exported, skipped = [], []
    for pair in pairs:
        try:
            task_dir = export_task(pair, stage, out_root, runs_root=runs_root, overwrite=overwrite)
        except (PackageError, FileNotFoundError) as exc:
            reason = portable_text(str(exc), RUN_ROOT=runs_root, DATA_ROOT=pair.data_root,
                                   SUB_ROOT=pair.submission.parents[2], OUT=out_root)
            skipped.append({"agent": pair.agent, "task": pair.task, "case_id": pair.case_id, "stage": stage,
                            "reason": reason})
            print(f"skip {pair.agent}/{pair.task}/{pair.case_id} [{stage}]: {exc}", file=log)
            continue
        exported.append({"agent": pair.agent, "task": pair.task, "case_id": pair.case_id, "stage": stage,
                         "task_dir": task_dir.name})
        print(f"exported {task_dir.name}", file=log)
    manifest_path = out_root / "export_manifest.json"
    previous = read_json(manifest_path) if manifest_path.is_file() else {"tasks": [], "skipped": []}
    names = {row["task_dir"] for row in exported}
    # Keep earlier skips (e.g. the other task's) unless this export processed the same (agent, task, case, stage).
    seen = {(r["agent"], r["task"], r["case_id"], r["stage"]) for r in exported + skipped}
    manifest = {"schema": "drivemirror-fidelity-export/1",
                "tasks": [r for r in previous.get("tasks", []) if r["task_dir"] not in names] + exported,
                "skipped": [r for r in previous.get("skipped", [])
                            if (r["agent"], r["task"], r["case_id"], r["stage"]) not in seen] + skipped}
    write_json(manifest_path, manifest)
    return manifest
