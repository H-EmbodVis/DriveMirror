"""Collect DriveMirror deliveries from Harbor (0.23.0) job directories into a submissions root.

    SUB/<agent>/<task>/<case_id>/{build.py, scene.blend, render.mp4, world.json, observations.md, report.md, ...}
    SUB/<agent>/<task>/<case_id>/run.json

Harbor writes one directory per trial (``<jobs>/<job>/<trial>/``) with ``result.json`` (TrialResult: task name,
agent name/version/model, timing) and ``artifacts/``: the task artifact ``/workspace/output`` lands in ``artifacts/workspace/output/`` and
the snapshot that the task's collect hook writes to ``/logs/artifacts/output.tgz`` in ``artifacts/logs/artifacts/output.tgz``
(used as a fallback). Symbolic links or
archive members that leave the delivery are rejected. Each collected delivery is re-checked with the format checker.
``run.json`` records the harness, its version, the model, the agent-phase duration and the check result.
"""

from __future__ import annotations

import json
import re
import shutil
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from drivemirror.common.io import read_json, write_json
from drivemirror.generation import checker
from drivemirror.generation.prompt import RENDER, TASKS

TASK_NAME = re.compile(r"DriveMirror-(v2c|it2c)-([A-Za-z0-9_.-]+)$")
TASK_DIR = re.compile(r"^(v2c|it2c)-([A-Za-z0-9_.-]+)$")
OUTPUT_ARTIFACT = Path("artifacts") / "workspace" / "output"  # host mirror of /workspace/output
# Harbor mirrors the container's /logs/artifacts (where the collect hook writes the snapshot) to artifacts/logs/artifacts/.
OUTPUT_SNAPSHOTS = (Path("artifacts") / "logs" / "artifacts" / "output.tgz", Path("artifacts") / "output.tgz")
HARNESS_NAMES = {"codex": "Codex CLI", "claude-code": "Claude Code"}


def output_snapshot(trial: Path) -> Path | None:
    """The trial's ``output.tgz`` snapshot, if Harbor collected one."""
    return next((trial / rel for rel in OUTPUT_SNAPSHOTS if (trial / rel).is_file()), None)


class UnsafeDelivery(ValueError):
    """The delivery contains a link or archive member that points outside it."""


def iter_trials(jobs: Path) -> Iterator[Path]:
    """Trial directories under a jobs root, a job directory or a single trial directory."""
    jobs = Path(jobs)
    for result in sorted(jobs.rglob("result.json")):
        try:
            data = read_json(result)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and "trial_name" in data and "task_name" in data:
            yield result.parent


def task_and_case(result: dict[str, Any]) -> tuple[str, str] | None:
    match = TASK_NAME.search(str(result.get("task_name", "")))
    if match:
        return match.group(1), match.group(2)
    path = (((result.get("config") or {}).get("task") or {}).get("path")) or ""
    match = TASK_DIR.match(PurePosixPath(str(path)).name)
    return (match.group(1), match.group(2)) if match else None


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _seconds(timing: dict | None) -> float | None:
    if not isinstance(timing, dict):
        return None
    start, end = _parse_time(timing.get("started_at")), _parse_time(timing.get("finished_at"))
    return round((end - start).total_seconds(), 3) if start and end else None


def run_record(trial: Path, result: dict[str, Any], agent: str) -> dict[str, Any]:
    info = result.get("agent_info") or {}
    model = info.get("model_info") or {}
    model_name = model.get("name")
    if model_name and model.get("provider"):
        model_name = f"{model['provider']}/{model_name}"
    verifier = (result.get("verifier_result") or {}).get("rewards")
    exception = result.get("exception_info") or {}
    return {
        "agent": agent,
        "harness": HARNESS_NAMES.get(info.get("name"), info.get("name")),
        "harness_version": info.get("version"),
        "model": model_name,
        "seconds": _seconds(result.get("agent_execution")),
        "status": None,  # filled after the format check
        "harbor": {
            "task_name": result.get("task_name"),
            "trial_name": result.get("trial_name"),
            "agent_name": info.get("name"),
            "started_at": result.get("started_at"),
            "finished_at": result.get("finished_at"),
            "verifier_rewards": verifier,
            "exception": exception.get("exception_type"),
        },
    }


def _inside(root: Path, target: Path) -> bool:
    root = root.resolve()
    target = target.resolve()
    return target == root or root in target.parents


def check_links(root: Path) -> None:
    for path in root.rglob("*"):
        if path.is_symlink() and not _inside(root, path):
            raise UnsafeDelivery(f"symbolic link {path.relative_to(root).as_posix()} points outside the delivery")


def copy_delivery(source: Path, target: Path) -> int:
    """Copy a delivery directory without links (links inside the tree are copied as files). Returns file count."""
    check_links(source)
    count = 0
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        destination = target / relative
        if path.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
        elif path.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
            count += 1
    return count


def extract_snapshot(archive: Path, target: Path) -> Path:
    """Safely extract ``output.tgz`` (a tar of ``output/``) into ``target``; returns the extracted output dir."""
    with tarfile.open(archive, "r:gz") as tar:
        members = []
        for member in tar.getmembers():
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise UnsafeDelivery(f"archive member {member.name!r} leaves the delivery")
            if member.issym() or member.islnk():
                link = PurePosixPath(member.linkname)
                resolved = (name.parent / link) if member.issym() else link
                if link.is_absolute() or ".." in PurePosixPath(*resolved.parts).parts:
                    raise UnsafeDelivery(f"archive link {member.name!r} -> {member.linkname!r} leaves the delivery")
            elif not (member.isfile() or member.isdir()):
                continue  # devices, fifos
            members.append(member)
        if hasattr(tarfile, "data_filter"):  # Python >= 3.10.12 / 3.11.4
            tar.extractall(target, members=members, filter="data")
        else:
            tar.extractall(target, members=members)  # members were validated above
    output = target / "output"
    if not output.is_dir():
        raise UnsafeDelivery(f"{archive.name} has no output/ directory")
    return output


def status_of(report: dict[str, Any]) -> str:
    if report["gate_errors"]:
        return "unscorable"
    if report["format_errors"]:
        return "format_errors"
    return "complete" if report["complete"] else "incomplete"


def collect(
    jobs: Path,
    agent: str,
    out: Path,
    *,
    blender: str | None = None,
    overwrite: bool = False,
    select: str = "latest",
) -> dict[str, Any]:
    """Copy each (task, case)'s chosen trial output into ``out/<agent>/<task>/<case>`` and write run.json."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", agent):
        raise ValueError(f"invalid agent name {agent!r}")
    candidates: dict[tuple[str, str], list[tuple[Path, dict]]] = {}
    skipped = []
    for trial in iter_trials(jobs):
        result = read_json(trial / "result.json")
        pair = task_and_case(result)
        if pair is None:
            skipped.append({"trial": trial.name, "reason": "not a DriveMirror task"})
            continue
        candidates.setdefault(pair, []).append((trial, result))
    rows = []
    for (task, case_id), trials in sorted(candidates.items()):
        def key(item: tuple[Path, dict]) -> tuple:
            trial, result = item
            has_output = (trial / OUTPUT_ARTIFACT).is_dir() or output_snapshot(trial) is not None
            reward = ((result.get("verifier_result") or {}).get("rewards") or {}).get("reward") or 0
            finished = str(result.get("finished_at") or "")
            return (has_output, reward, finished) if select == "best" else (has_output, finished)
        trial, result = max(trials, key=key)
        target = Path(out) / agent / task / case_id
        row: dict[str, Any] = {"task": task, "case_id": case_id, "trial": trial.name, "trials": len(trials)}
        if target.exists() and any(target.iterdir()):
            if not overwrite:
                raise FileExistsError(f"{target} exists (pass --overwrite to replace it)")
            shutil.rmtree(target)
        record = run_record(trial, result, agent)
        try:
            with tempfile.TemporaryDirectory(prefix=".collect-", dir=Path(out)) as scratch:
                if (trial / OUTPUT_ARTIFACT).is_dir():
                    source, origin = trial / OUTPUT_ARTIFACT, "artifact"
                elif (snapshot := output_snapshot(trial)) is not None:
                    source, origin = extract_snapshot(snapshot, Path(scratch)), "snapshot"
                else:
                    raise FileNotFoundError("the trial has no /workspace/output artifact or output.tgz snapshot")
                target.mkdir(parents=True, exist_ok=True)
                row["files"] = copy_delivery(source, target)
                row["source"] = origin
        except (UnsafeDelivery, FileNotFoundError, tarfile.TarError, OSError) as error:
            shutil.rmtree(target, ignore_errors=True)
            row.update(status="missing", error=str(error))
            rows.append(row)
            continue
        report = checker.check_submission(target, dict(RENDER), blender)
        record["status"] = status_of(report)
        record["check"] = {k: report[k] for k in ("gate_errors", "format_errors", "warnings", "missing")}
        write_json(target / "run.json", record)
        row.update(status=record["status"], gate_errors=len(report["gate_errors"]),
                   format_errors=len(report["format_errors"]), missing=report["missing"])
        rows.append(row)
    return {"agent": agent, "collected": rows, "skipped": skipped}


def is_task(name: str) -> bool:
    return name in TASKS
