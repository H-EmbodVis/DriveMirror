"""Reported aggregation of the geometry metrics (main table: CD, AbsRel, delta1).

Input: ``$RESULTS/<task>/geometry.csv`` with columns ``agent,case_id,status,cd_m,absrel,delta1``
(``absrel`` / ``delta1`` as fractions; empty when undefined).

Reported policy: each agent's value is the unweighted mean over the selected cases that have a value.
A case whose virtual and recorded depth maps share no pixel in any of the five images has no
AbsRel / delta1 and is skipped for those two columns (its CD still counts). ``summarize`` returns
``cd_m`` in metres and ``absrel`` / ``delta1`` in percent, as printed in the reported tables, plus the counts
``n_cd`` / ``n_depth``.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path

from drivemirror.common.io import read_json

COLUMNS = ["agent", "case_id", "status", "cd_m", "absrel", "delta1"]
STATUSES = ("ok", "missing", "failed")


def csv_path(results_dir: Path, task: str) -> Path:
    return Path(results_dir) / task / "geometry.csv"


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


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize_rows(rows: list[dict], cases: list[str] | None = None) -> dict[str, dict[str, float]]:
    wanted = set(cases) if cases is not None else None
    values: dict[str, dict[str, list[float]]] = {}
    for row in rows:
        if wanted is not None and row["case_id"] not in wanted:
            continue
        entry = values.setdefault(row["agent"], {"cd_m": [], "absrel": [], "delta1": []})
        if row["status"] != "ok":
            continue
        for key in entry:
            if row[key] not in ("", None):
                entry[key].append(float(row[key]))
    out = {}
    for agent, entry in values.items():
        absrel, delta1 = _mean(entry["absrel"]), _mean(entry["delta1"])
        out[agent] = {
            "cd_m": _mean(entry["cd_m"]),
            "absrel": None if absrel is None else 100 * absrel,
            "delta1": None if delta1 is None else 100 * delta1,
            "n_cd": len(entry["cd_m"]),
            "n_depth": len(entry["absrel"]),
        }
    return out


def summarize(results_dir: Path, task: str, cases: list[str] | None = None) -> dict[str, dict[str, float]]:
    """{agent: {"cd_m", "absrel" (%), "delta1" (%), "n_cd", "n_depth"}} in file order."""
    return summarize_rows(read_rows(csv_path(results_dir, task)), cases)


def collect(run_root: Path, task: str, agents: list[str] | None = None) -> list[dict]:
    """Rows of geometry.csv from ``RUN/<agent>/<task>/<case>/geometry/metrics.json``."""
    run_root = Path(run_root)
    names = agents or sorted(p.name for p in run_root.iterdir() if (p / task).is_dir())
    rows = []
    for agent in names:
        task_dir = run_root / agent / task
        for case_dir in sorted(p for p in task_dir.iterdir() if p.is_dir()) if task_dir.is_dir() else []:
            path = case_dir / "geometry" / "metrics.json"
            if path.is_file():
                metrics = read_json(path)
                rows.append(
                    {
                        "agent": agent,
                        "case_id": case_dir.name,
                        "status": "ok" if metrics.get("cd_m") is not None else "failed",
                        "cd_m": metrics.get("cd_m"),
                        "absrel": metrics.get("absrel"),
                        "delta1": metrics.get("delta1"),
                    }
                )
            elif (case_dir / "geometry" / "error.json").is_file():
                rows.append({"agent": agent, "case_id": case_dir.name, "status": "failed"})
    return rows
