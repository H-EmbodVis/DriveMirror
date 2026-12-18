"""Reported aggregation of the ego-trajectory metrics (main table: ADE, FDE; V2C).

Input: ``$RESULTS/v2c/ego.csv`` with columns ``agent,case_id,status,ade_m,fde_m`` (metres, rear-axle
xy). Reported policy: unweighted mean over the selected cases with a value. ``summarize`` returns
``ade_m``, ``fde_m`` and the count ``n_ego``.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path

from drivemirror.common.io import read_json

COLUMNS = ["agent", "case_id", "status", "ade_m", "fde_m"]
STATUSES = ("ok", "missing", "failed")


def csv_path(results_dir: Path, task: str) -> Path:
    return Path(results_dir) / task / "ego.csv"


def read_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = set(COLUMNS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        rows = list(reader)
    bad = {r["status"] for r in rows} - set(STATUSES)
    if bad:
        raise ValueError(f"{path}: unknown status {sorted(bad)}")
    return rows


def write_rows(path: Path, rows: list[dict]) -> int:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COLUMNS)
        for row in rows:
            writer.writerow([_cell(row.get(c)) for c in COLUMNS])
    return len(rows)


def _cell(value) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return repr(float(value)) if isinstance(value, float) else str(value)


def summarize_rows(rows: list[dict], cases: list[str] | None = None) -> dict[str, dict[str, float]]:
    wanted = set(cases) if cases is not None else None
    values: dict[str, dict[str, list[float]]] = {}
    for row in rows:
        if wanted is not None and row["case_id"] not in wanted:
            continue
        entry = values.setdefault(row["agent"], {"ade_m": [], "fde_m": []})
        if row["status"] == "ok" and row["ade_m"] not in ("", None):
            entry["ade_m"].append(float(row["ade_m"]))
            entry["fde_m"].append(float(row["fde_m"]))
    return {
        agent: {
            "ade_m": sum(e["ade_m"]) / len(e["ade_m"]) if e["ade_m"] else None,
            "fde_m": sum(e["fde_m"]) / len(e["fde_m"]) if e["fde_m"] else None,
            "n_ego": len(e["ade_m"]),
        }
        for agent, e in values.items()
    }


def summarize(results_dir: Path, task: str = "v2c", cases: list[str] | None = None) -> dict[str, dict[str, float]]:
    """{agent: {"ade_m", "fde_m", "n_ego"}} in file order (only V2C is reported)."""
    path = csv_path(results_dir, task)
    if not path.is_file():
        return {}
    return summarize_rows(read_rows(path), cases)


def collect(run_root: Path, task: str, agents: list[str] | None = None) -> list[dict]:
    """Rows of ego.csv from ``RUN/<agent>/<task>/<case>/ego/metrics.json``."""
    run_root = Path(run_root)
    names = agents or sorted(p.name for p in run_root.iterdir() if (p / task).is_dir())
    rows = []
    for agent in names:
        task_dir = run_root / agent / task
        for case_dir in sorted(p for p in task_dir.iterdir() if p.is_dir()) if task_dir.is_dir() else []:
            path = case_dir / "ego" / "metrics.json"
            if path.is_file():
                metrics = read_json(path)
                ok = metrics.get("ade_m") is not None
                rows.append(
                    {
                        "agent": agent,
                        "case_id": case_dir.name,
                        "status": "ok" if ok else "failed",
                        "ade_m": metrics.get("ade_m"),
                        "fde_m": metrics.get("fde_m"),
                    }
                )
            elif (case_dir / "ego" / "error.json").is_file():
                rows.append({"agent": agent, "case_id": case_dir.name, "status": "failed"})
    return rows
