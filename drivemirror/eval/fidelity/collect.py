"""Collect fidelity judge deliveries from Harbor job directories and fuse them into per-case scores.

For each Harbor trial of an exported judge task (see harbor_export.py) this module

1. finds the task directory (``config.json`` -> ``task.path``, or by name under ``--tasks``) and its
   host-side metadata ``fidelity_task.json``;
2. re-runs the same deterministic validator on the downloaded ``/workspace/output`` artifact against
   the frozen task inputs (the Harbor reward is only a convenience; the host check is authoritative);
3. stores valid deliveries under ``RUN/<agent>/<task>/<case>/fidelity/<stage>/``;
4. writes ``RUN/<agent>/<task>/<case>/fidelity/score.json`` with ``fuse``: the visual verdicts, of which
   only the requested Basic ``needs_code`` IDs may be replaced by basic_code verdicts. Requests left
   without a valid basic_code delivery stay ``unscored`` (counted as failed by the default policy).

``checkpoint_rows`` turns a run root into rows of ``$RESULTS/<task>/fidelity_checkpoints.csv.gz``.
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterator

from drivemirror.common.io import read_json, write_json
from drivemirror.eval.fidelity import contract as it2c_contract
from drivemirror.eval.fidelity import package, runtime_it2c, runtime_v2c
from drivemirror.eval.fidelity.harbor_export import TASK_META

SCORE_SCHEMA = {"v2c": "drivemirror-v2c-final-score/1", "it2c": "drivemirror-it2c-final-score/1"}


def validate(task: str, input_dir: Path, output_dir: Path) -> dict:
    """Host-side validation with the same code the Harbor verifier runs."""
    if task == "v2c":
        return runtime_v2c.validate_artifacts(input_dir, output_dir)
    return runtime_it2c.validate_artifacts(input_dir, output_dir)


def _trial_dirs(jobs: Path) -> Iterator[Path]:
    for config in sorted(Path(jobs).rglob("config.json")):
        trial = config.parent
        if (trial / "artifacts").is_dir() or (trial / "result.json").is_file() or (trial / "results.json").is_file():
            try:
                if "task" not in read_json(config):
                    continue  # a Harbor job directory (its config lists tasks/datasets), not a trial
            except (OSError, ValueError, TypeError):
                pass
            yield trial


def _task_dir(trial: Path, tasks_root: Path | None) -> Path | None:
    try:
        config = read_json(trial / "config.json")
    except (OSError, ValueError):
        return None
    raw = (config.get("task") or {}).get("path") if isinstance(config, dict) else None
    candidates = []
    if raw:
        raw_path = Path(raw)
        # Harbor stores the task path as given to ``harbor run -p``: absolute, or relative to the directory the run
        # was started from (usually the current directory when collecting).
        candidates.extend([raw_path] if raw_path.is_absolute() else [Path.cwd() / raw_path, trial / raw_path])
        if tasks_root is not None:
            candidates.append(Path(tasks_root) / raw_path.name)
    for path in candidates:
        if (path / TASK_META).is_file():
            return path
    return None


def _output_dir(trial: Path) -> Path | None:
    direct = trial / "artifacts" / "workspace" / "output"
    if (direct / "checkpoint_scores.json").is_file():
        return direct
    found = sorted(trial.glob("artifacts/**/workspace/output/checkpoint_scores.json"))
    return found[0].parent if found else None


def _finished(trial: Path) -> str:
    for name in ("result.json", "results.json"):
        path = trial / name
        if path.is_file():
            try:
                value = read_json(path)
                return str(value.get("finished_at") or value.get("started_at") or "")
            except (OSError, ValueError, AttributeError):
                pass
    return datetime.fromtimestamp(trial.stat().st_mtime).isoformat()


def collect(jobs: Path, run_root: Path, *, tasks_root: Path | None = None, log=sys.stderr) -> dict:
    """Validate and store every judge delivery found under ``jobs``; then rebuild affected score.json files."""
    run_root = Path(run_root)
    best: dict[tuple, tuple] = {}
    report = {"trials": 0, "valid": 0, "invalid": [], "unmatched": []}
    for trial in _trial_dirs(jobs):
        task_dir = _task_dir(trial, tasks_root)
        if task_dir is None:
            report["unmatched"].append(f"{trial.parent.name}/{trial.name}")
            continue
        report["trials"] += 1
        meta = read_json(task_dir / TASK_META)
        key = (meta["agent"], meta["task"], meta["case_id"], meta["stage"])
        output = _output_dir(trial)
        name = f"{trial.parent.name}/{trial.name}"
        if output is None:
            report["invalid"].append({"trial": name, "task_dir": task_dir.name, "error": "no /workspace/output artifact"})
            continue
        scratch = run_root / ".collect_scratch" / trial.name
        if scratch.exists():
            shutil.rmtree(scratch)
        shutil.copytree(output, scratch)  # validate a copy: validation writes receipts into the output dir
        result = validate(meta["task"], task_dir / "environment" / "workspace" / "input", scratch)
        if not result.get("valid"):
            report["invalid"].append({"trial": name, "task_dir": task_dir.name, "errors": result.get("errors")})
            shutil.rmtree(scratch, ignore_errors=True)
            continue
        report["valid"] += 1
        write_json(scratch / "validation.json", result)  # host-side receipt (replaces the container's copy)
        stamp = _finished(trial)
        if key not in best or stamp > best[key][0]:
            if key in best:
                shutil.rmtree(best[key][1], ignore_errors=True)
            best[key] = (stamp, scratch, name, task_dir)
        else:
            shutil.rmtree(scratch, ignore_errors=True)
    touched = set()
    for (agent, task, case_id, stage), (stamp, scratch, name, task_dir) in sorted(best.items()):
        target = run_root / agent / task / case_id / "fidelity" / stage
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(scratch), target)
        shutil.copyfile(task_dir / "environment" / "workspace" / "input" / "inputs.json", target / "inputs.json")
        write_json(target / "collect.json", {"trial": name, "task_dir": task_dir.name, "finished": stamp})
        touched.add((agent, task, case_id))
        print(f"collected {agent}/{task}/{case_id} [{stage}] from {name}", file=log)
    shutil.rmtree(run_root / ".collect_scratch", ignore_errors=True)
    for agent, task, case_id in sorted(touched):
        write_score(run_root, agent, task, case_id)
    report["collected"] = len(best)
    return report


def fuse_case(task: str, bank: dict, visual_rows: list[dict], basic_rows: list[dict] | None) -> dict:
    if task == "v2c":
        return runtime_v2c.fuse(bank, visual_rows, basic_rows)
    return it2c_contract.fuse(bank, visual_rows, basic_rows)


def write_score(run_root: Path, agent: str, task: str, case_id: str, *, banks_root: Path | None = None) -> Path | None:
    """Fuse the collected stages of one case into ``fidelity/score.json`` (None when no visual delivery)."""
    base = Path(run_root) / agent / task / case_id / "fidelity"
    visual_path = base / "visual" / "checkpoint_scores.json"
    if not visual_path.is_file():
        return None
    bank = package.load_bank(task, case_id, banks_root)
    visual = read_json(visual_path)
    visual_sha = package.sha256(visual_path)
    basic_rows, basic_sha = None, None
    basic_path = base / "basic_code" / "checkpoint_scores.json"
    if basic_path.is_file():
        bound = read_json(base / "basic_code" / "inputs.json").get("visual_score_sha256")
        if bound == visual_sha:
            basic_rows, basic_sha = read_json(basic_path)["checkpoint_scores"], package.sha256(basic_path)
        else:
            print(f"warning: {agent}/{task}/{case_id}: basic_code delivery belongs to another visual score; ignored",
                  file=sys.stderr)
    merged = fuse_case(task, bank, visual["checkpoint_scores"], basic_rows)
    document = {"schema": SCORE_SCHEMA[task], "agent": agent, "task": task, "case_id": case_id,
                "pair_id": visual.get("pair_id"), "complete": merged["summary"]["complete"],
                "bank_sha256": package.sha256(package.bank_path(task, case_id, banks_root)),
                "visual_score_sha256": visual_sha, "basic_score_sha256": basic_sha, **merged}
    target = base / "score.json"
    write_json(target, document)
    return target


def checkpoint_rows(run_root: Path, task: str, agents: list[str] | None = None,
                    *, banks_root: Path | None = None) -> Iterator[list[str]]:
    """Rows ``agent,case_id,rubric_id,checkpoint_id,rubric_category,checkpoint_category,verdict``.

    Every bank checkpoint of every agent that has a ``RUN/<agent>/<task>`` directory gets a row; a case
    without ``score.json`` yields ``unscored`` rows (missing deliveries count as failed under the default policy).
    """
    run_root = Path(run_root)
    names = agents or sorted(p.name for p in run_root.iterdir() if p.is_dir() and not p.name.startswith("."))
    bank_files = sorted(package.banks_dir(task).glob("*.json")) if banks_root is None else sorted((Path(banks_root) / task).glob("*.json"))
    for agent in names:
        if not (run_root / agent / task).is_dir():
            continue
        for path in bank_files:
            bank = json.loads(path.read_text(encoding="utf-8"))
            case_id = bank["case_id"]
            score_path = run_root / agent / task / case_id / "fidelity" / "score.json"
            verdicts = {}
            if score_path.is_file():
                verdicts = {r["checkpoint_id"]: r["verdict"] for r in read_json(score_path)["checkpoint_scores"]}
            for rubric in bank["rubrics"]:
                for cp in rubric["checkpoints"]:
                    verdict = verdicts.get(cp["id"], "unscored")
                    verdict = verdict if verdict in ("pass", "fail") else "unscored"
                    cp_group = cp.get("quota_group", rubric["primary_group"])
                    yield [agent, case_id, rubric["id"], cp["id"], rubric["primary_group"], cp_group, verdict]
