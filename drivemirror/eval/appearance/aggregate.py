"""Reported-policy summaries of the appearance results (``$RESULTS/<task>/appearance.csv``).

FID / FVD are pooled set-level distances: one value per agent and task over the 100 cases
(600 clips, 9,600 frames per distribution). They cannot be recomputed for a case subset from
the CSV; re-run ``drivemirror eval appearance run --case ...`` on the subset instead.
"""

from __future__ import annotations

import csv
from pathlib import Path

from drivemirror.common.io import read_json

FIELDS = ("agent", "fid", "fvd", "n_clips", "n_frames")


def read_csv(results_dir: Path, task: str) -> list[dict]:
    path = Path(results_dir) / task / "appearance.csv"
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_csv(rows: list[dict], path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key) for key in FIELDS})
    return path


def summarize(results_dir: Path, task: str, cases: list[str] | None = None) -> dict[str, dict[str, float]]:
    """{agent: {"fid": ..., "fvd": ...}} as in the main table (full 100-case set only)."""
    rows = read_csv(results_dir, task)
    out = {}
    for row in rows:
        n_cases = int(row["n_clips"]) // 6
        if cases is not None and len(set(cases)) != n_cases:
            raise ValueError("pooled FID/FVD are only available for the full case set; "
                             "run `drivemirror eval appearance run --case ...` for a subset")
        out[row["agent"]] = {"fid": float(row["fid"]), "fvd": float(row["fvd"])}
    return out


def collect(run_root: Path, task: str, agents: list[str] | None = None) -> list[dict]:
    """Rows of appearance.csv from ``RUN/<agent>/<task>/appearance/metrics.json``."""
    run_root = Path(run_root)
    names = agents or sorted(p.name for p in run_root.iterdir() if (p / task / "appearance" / "metrics.json").is_file())
    rows = []
    for agent in names:
        metrics = read_json(run_root / agent / task / "appearance" / "metrics.json")
        if metrics.get("fid") is None or metrics.get("fvd") is None:
            raise ValueError(f"{agent}/{task}: appearance metrics unavailable ({metrics.get('reason')})")
        rows.append({"agent": agent, "fid": metrics["fid"], "fvd": metrics["fvd"], "n_clips": metrics["n_clips"],
                     "n_frames": metrics["n_frames"]})
    return rows
