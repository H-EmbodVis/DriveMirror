"""Collect Harbor plausibility judge trials into the run root.

For every trial of an exported task (see harbor_export) this

1. finds the task directory (``config.json`` -> task path, or ``--tasks``) and its
   ``plausibility_task.json`` (agent, task, case),
2. copies the judge output artifact (``artifacts/workspace/output``) to
   ``RUN/<agent>/<task>/<case>/plausibility/judge/``,
3. re-runs the verifier on the host (``runtime.validate``: frozen inputs, replay of every served
   source range and calculation, score/result consistency) against the task's frozen inputs,
4. writes ``RUN/<agent>/<task>/<case>/plausibility/score.json`` with the per-question verdicts.

A trial whose output does not validate is reported and not stored; when several trials of one
pair validate, the most recently finished one is kept. Paths in score.json are relative to the
case's ``plausibility/`` folder.
"""

from __future__ import annotations

import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterator

from drivemirror.common.io import read_json, write_json

from .harbor_export import TASK_META
from .judge.bev_score import runtime

SCORE_SCHEMA = "drivemirror-plausibility-score/1"
REQUIRED_OUTPUTS = ("score.json", "result.json", "report.md", "validation.json")
SKIP_OUTPUTS = ("bev_output.tgz",)
# The judge image runs Python 3.12. The host replay re-executes the judge's calculations and compares them within
# 1e-12, and float results can differ between Python versions (3.12 changed sum() to compensated summation).
JUDGE_PYTHON = (3, 12)


def trial_dirs(jobs: Path) -> Iterator[Path]:
    for config in sorted(Path(jobs).rglob("config.json")):
        trial = config.parent
        if (trial / "artifacts").is_dir() or (trial / "result.json").is_file():
            yield trial


def task_dir_of(trial: Path, tasks_root: Path | None) -> Path | None:
    try:
        config = read_json(trial / "config.json")
    except (OSError, ValueError):
        return None
    raw = (config.get("task") or {}).get("path") if isinstance(config, dict) else None
    if not raw:
        return None
    raw_path = Path(raw)
    candidates = [raw_path] if raw_path.is_absolute() else [Path.cwd() / raw_path, trial / raw_path]
    if tasks_root is not None:
        candidates.insert(0, Path(tasks_root) / raw_path.name)
    for path in candidates:
        if (path / TASK_META).is_file():
            return path
    return None


def output_dir_of(trial: Path) -> Path | None:
    direct = trial / "artifacts" / "workspace" / "output"
    if (direct / "score.json").is_file():
        return direct
    found = sorted(trial.glob("artifacts/**/workspace/output/score.json"))
    return found[0].parent if found else None


def reward_of(trial: Path) -> float | None:
    path = trial / "verifier" / "reward.txt"
    try:
        return float(path.read_text().strip())
    except (OSError, ValueError):
        return None


def finished_of(trial: Path) -> str:
    path = trial / "result.json"
    if path.is_file():
        try:
            value = read_json(path)
            return str(value.get("finished_at") or value.get("started_at") or "")
        except (OSError, ValueError, AttributeError):
            pass
    return datetime.fromtimestamp(trial.stat().st_mtime).isoformat()


def copy_output(source: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target, ignore=shutil.ignore_patterns(*SKIP_OUTPUTS, ".query.lock", "*.tmp"))


def score_record(meta: dict, result: dict, report: dict, *, trial: str, reward: float | None) -> dict:
    checks = [{"id": row["id"], "verdict": row["verdict"], "reason": row.get("reason", "")}
              for row in result["answer"]["checks"]]
    counts = result["summary"]["counts"]
    asked = len(checks)
    return {"schema": SCORE_SCHEMA, "agent": meta["agent"], "task": meta["task"], "case_id": meta["case_id"],
            "unit_id": meta["unit_id"],
            "judge": {"agent": result["requested_agent"], "model": result["requested_model"],
                      "reasoning_effort": result["requested_reasoning_effort"]},
            "valid": bool(report["valid"]), "reward": reward, "trial": trial,
            "counts": {k: counts.get(k, 0) for k in ("pass", "fail", "unassessable")}, "questions": asked,
            "plausibility": counts.get("pass", 0) / asked if asked else None,
            "query_rounds": report["query_rounds"], "successful_calculations": report["successful_calculations"],
            "result_sha256": report["result_sha256"], "judge_output": "judge", "checks": checks}


def collect(jobs: Path, run_root: Path, *, tasks_root: Path | None = None, log=sys.stderr) -> dict:
    """Validate and store every judge delivery found under ``jobs``."""
    if sys.version_info[:2] != JUDGE_PYTHON:
        raise SystemExit("error: plausibility collect replays the judge's calculations and must run on Python "
                         f"{JUDGE_PYTHON[0]}.{JUDGE_PYTHON[1]}, the judge image's interpreter "
                         f"(this is {sys.version_info[0]}.{sys.version_info[1]})")
    run_root = Path(run_root)
    candidates: dict[tuple[str, str, str], list[tuple[str, Path, Path, dict, float | None]]] = {}
    problems = []
    for trial in trial_dirs(jobs):
        task_dir = task_dir_of(trial, tasks_root)
        if task_dir is None:
            continue  # not a plausibility task (or the task directory moved: pass --tasks)
        meta = read_json(task_dir / TASK_META)
        output = output_dir_of(trial)
        key = (meta["agent"], meta["task"], meta["case_id"])
        if output is None or any(not (output / name).is_file() for name in REQUIRED_OUTPUTS):
            problems.append({"trial": trial.name, "pair": "/".join(key), "reason": "incomplete judge output"})
            continue
        candidates.setdefault(key, []).append((finished_of(trial), trial, output, meta, reward_of(trial)))
    stored = []
    for key, rows in sorted(candidates.items()):
        agent, task, case_id = key
        base = run_root / agent / task / case_id / "plausibility"
        for finished, trial, output, meta, reward in sorted(rows, key=lambda r: r[0], reverse=True):
            target = base / "judge"
            staging = base / ".judge.staging"
            copy_output(output, staging)
            task_dir = task_dir_of(trial, tasks_root)
            try:
                report = runtime.validate(task_dir / "environment" / "workspace" / "input", staging)
            except (ValueError, KeyError, OSError) as exc:
                shutil.rmtree(staging, ignore_errors=True)
                problems.append({"trial": trial.name, "pair": "/".join(key), "reason": f"does not validate: {exc}"})
                print(f"invalid {agent}/{task}/{case_id} ({trial.name}): {exc}", file=log)
                continue
            if target.exists():
                shutil.rmtree(target)
            staging.rename(target)
            result = read_json(target / "result.json")
            write_json(base / "score.json", score_record(meta, result, report, trial=trial.name, reward=reward))
            stored.append({"agent": agent, "task": task, "case_id": case_id, "trial": trial.name})
            print(f"stored {agent}/{task}/{case_id} ({trial.name})", file=log)
            break
    return {"stored": stored, "problems": problems}
