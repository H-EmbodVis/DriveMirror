"""Export BEV plausibility judge tasks in Harbor format: one task per (agent, case).

Reproduces the judge task layout of the reported plausibility scores, as Harbor tasks::

    <out>/<task name>/
      instruction.md                  judge task prompt (prompts/instruction.md)
      task.toml                       agent 28800 s, verifier 900 s, build 3600 s, 8 CPU, 24576 MB, 0 GPU
      plausibility_task.json          host-side metadata (agent, case); never copied into the container
      environment/Dockerfile          public python:3.12-slim base, no GPU, input and runtime read-only
      environment/workspace/input/    inputs.json, map.png, packet.json, rubric.en.json,
                                      scoring_prompt.en.md, source/*.py
      environment/workspace/project/  drivemirror/ judge runtime (context / query / finalize / validate)
      tests/test.sh                   frozen-file check + ``runtime validate``; reward = delivery validity
      tests/frozen_files.json, tests/verify_frozen.py
      solution/solve.sh               no oracle

The task name and the in-task unit id are anonymous (a hash of agent, task and case), so the judge does
not see which agent built the scene. Run the tasks with the reported judge::

    harbor run -p <out> -a codex -m <provider>/gpt-6.1-sol --ak version=0.153.4 --ak reasoning_effort=xhigh -o <jobs>
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path
from typing import Iterable

from drivemirror.common.io import portable_text, read_json, sha256_file, write_json, write_text

from . import questions as qb
from .judge.bev_score import runtime

HERE = Path(__file__).resolve().parent
PROMPTS = HERE / "prompts"
ASSETS = HERE / "harbor_assets"
JUDGE = HERE / "judge"
# container package (PYTHONPATH=/workspace/project): file in the task <- file in this package
RUNTIME_FILES = {
    "drivemirror/__init__.py": JUDGE / "__init__.py",
    "drivemirror/bev_adaptive.py": JUDGE / "bev_adaptive.py",
    "drivemirror/bev_bpy_calculation.py": JUDGE / "bev_bpy_calculation.py",
    "drivemirror/bev_score/__init__.py": JUDGE / "bev_score" / "__init__.py",
    "drivemirror/bev_score/runtime.py": JUDGE / "bev_score" / "runtime.py",
}
WORKSPACE = "/workspace"  # container-side paths fixed by the judge prompts
TASK_META = "plausibility_task.json"
TASK_SCHEMA = "drivemirror-plausibility-task/1"
JUDGE_CONFIG = {"agent": "codex", "agent_version": "0.153.4", "model": "gpt-6.1-sol", "reasoning_effort": "xhigh"}


class ExportError(ValueError):
    """A (agent, case) pair cannot be packaged (missing or inconsistent BEV inputs)."""


def token(agent: str, task: str, case_id: str) -> str:
    return hashlib.sha256(f"{agent}\n{task}\n{case_id}".encode()).hexdigest()[:12]


def unit_id(agent: str, task: str, case_id: str) -> str:
    return f"bev-{case_id}-{token(agent, task, case_id)}".replace("_", "-")


def bev_dir(runs_root: Path, agent: str, task: str, case_id: str) -> Path:
    return Path(runs_root) / agent / task / case_id / "plausibility" / "bev"


def file_set(path: Path) -> dict[str, str]:
    return {p.relative_to(path).as_posix(): sha256_file(p) for p in sorted(Path(path).rglob("*")) if p.is_file()}


def copy_bound(source: Path, target: Path, expected: str | None = None) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    digest = sha256_file(target)
    if expected is not None and digest != expected:
        raise ExportError(f"{source.name}: content does not match its recorded sha256")
    return digest


def freeze_inputs(agent: str, task: str, case_id: str, bev: Path, inp: Path) -> dict:
    """Write the frozen judge inputs of one pair into ``inp``; returns inputs.json."""
    packet_path = bev / "packet.json"
    if not packet_path.is_file():
        raise ExportError(f"no rendered BEV at {bev} (run render-bev first)")
    packet = read_json(packet_path)
    if packet["case_id"] != case_id or packet["metadata"]["case_id"] != case_id:
        raise ExportError(f"{packet_path}: packet belongs to another case")
    unit = unit_id(agent, task, case_id)
    rubric = qb.rubric_path(task, case_id)
    rubric_sha = copy_bound(rubric, inp / "rubric.en.json")
    copy_bound(PROMPTS / "scoring_prompt.en.md", inp / "scoring_prompt.en.md", runtime.THREE_VERDICT_PROMPT_SHA)
    image_sha = copy_bound(bev / packet["image"]["path"], inp / "map.png", packet["image"]["sha256"])
    files = []
    for source in packet["files"]:
        relative = "source/" + source["file"]
        copy_bound(bev / source["path"], inp / relative, source["sha256"])
        files.append({**{k: v for k, v in source.items() if k != "path"}, "path": relative})
    public = {"case_id": case_id, "model": "candidate", "metadata": packet["metadata"],
              "image": {**{k: v for k, v in packet["image"].items() if k != "path"}, "path": "map.png"},
              "files": files,
              "binding": {"unit_id": unit, "case_id": case_id, "source_packet_sha256": sha256_file(packet_path),
                          "scene_sha256": packet.get("scene_sha256"), "image_sha256": image_sha,
                          "rubric_sha256": rubric_sha,
                          "question_lock_sha256": sha256_file(qb.bank_dir() / "questions.json")}}
    write_json(inp / "packet.json", public)
    return {"schema": runtime.INPUT_SCHEMA, "task_type": f"{task}_bev", "case_id": case_id, "unit_id": unit,
            "canonical_language": "en", "shared_across_models": True, "selected_question_ids": qb.selected(task, case_id),
            "input_policy": runtime.POLICY, "grading_contract": runtime.THREE_VERDICT_CONTRACT,
            "prompt_lock_sha256": runtime.THREE_VERDICT_LOCK_SHA,
            "judge": {k: JUDGE_CONFIG[k] for k in ("agent", "model", "reasoning_effort")}, "files": file_set(inp)}


def export_task(agent: str, task: str, case_id: str, runs_root: Path, out_root: Path, *, overwrite: bool = False) -> Path:
    """Write one Harbor judge task and return its directory."""
    task_dir = Path(out_root) / unit_id(agent, task, case_id)
    if task_dir.exists():
        if not overwrite:
            raise FileExistsError(f"{task_dir} exists (pass --overwrite to replace it)")
        shutil.rmtree(task_dir)
    workspace = task_dir / "environment" / "workspace"
    inp = workspace / "input"
    try:
        meta = freeze_inputs(agent, task, case_id, bev_dir(runs_root, agent, task, case_id), inp)
        write_json(inp / "inputs.json", meta)
        runtime.inputs(inp)  # the task must pass the judge's own input check
    except BaseException:
        shutil.rmtree(task_dir, ignore_errors=True)
        raise
    for target, source in RUNTIME_FILES.items():
        copy_bound(source, workspace / "project" / target)
    write_text(task_dir / "instruction.md", (PROMPTS / "instruction.md").read_text(encoding="utf-8"))
    write_text(task_dir / "task.toml", (ASSETS / "task.toml").read_text(encoding="utf-8").replace("{track}", task))
    write_text(task_dir / "environment" / "Dockerfile", (ASSETS / "Dockerfile").read_text(encoding="utf-8"))
    frozen = {f"{WORKSPACE}/{p.relative_to(workspace).as_posix()}": sha256_file(p)
              for folder in (inp, workspace / "project") for p in sorted(folder.rglob("*")) if p.is_file()}
    write_json(task_dir / "tests" / "frozen_files.json", frozen)
    write_text(task_dir / "tests" / "verify_frozen.py", (ASSETS / "verify_frozen.py").read_text(encoding="utf-8"))
    for name, target in (("test.sh", task_dir / "tests" / "test.sh"), ("solve.sh", task_dir / "solution" / "solve.sh")):
        write_text(target, (ASSETS / name).read_text(encoding="utf-8"))
        target.chmod(0o755)
    write_json(task_dir / TASK_META, {"schema": TASK_SCHEMA, "agent": agent, "task": task, "case_id": case_id,
                                      "unit_id": meta["unit_id"], "judge": JUDGE_CONFIG,
                                      "input_fingerprint": runtime.digest(meta)})
    return task_dir


def export_many(pairs: Iterable[tuple[str, str, str]], runs_root: Path, out_root: Path, *, overwrite: bool = False,
                log=sys.stderr) -> dict:
    """Export every (agent, task, case); pairs without a rendered BEV are reported, not fatal."""
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    exported, skipped = [], []
    for agent, task, case_id in pairs:
        try:
            task_dir = export_task(agent, task, case_id, runs_root, out_root, overwrite=overwrite)
        except (ExportError, FileNotFoundError) as exc:
            reason = portable_text(str(exc), RUN_ROOT=runs_root, OUT=out_root)  # no host paths in the manifest
            skipped.append({"agent": agent, "task": task, "case_id": case_id, "reason": reason})
            print(f"skip {agent}/{task}/{case_id}: {exc}", file=log)
            continue
        exported.append({"agent": agent, "task": task, "case_id": case_id, "task_dir": task_dir.name})
        print(f"exported {task_dir.name}", file=log)
    manifest_path = out_root / "export_manifest.json"
    previous = read_json(manifest_path) if manifest_path.is_file() else {}
    names = {row["task_dir"] for row in exported}
    # Keep earlier skips (e.g. the other task's) unless this export processed the same (agent, task, case).
    seen = {(row["agent"], row["task"], row["case_id"]) for row in exported + skipped}
    manifest = {"schema": "drivemirror-plausibility-export/1", "judge": JUDGE_CONFIG,
                "tasks": [row for row in previous.get("tasks", []) if row["task_dir"] not in names] + exported,
                "skipped": [row for row in previous.get("skipped", [])
                            if (row["agent"], row["task"], row["case_id"]) not in seen] + skipped}
    write_json(manifest_path, manifest)
    return manifest
