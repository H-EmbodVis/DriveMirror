"""Generation usage per agent: the #Turns, Tokens (K) and #Tools columns of the main table.

Input: ``$RESULTS/<task>/usage.csv`` with columns ``agent,case_id,turns,tokens,tool_calls``, one row per agent and
case. ``drivemirror results collect`` does not write this file; without it the usage columns stay empty.

Reported policy: each column is the per-clip mean over the cases of the agent that have a value; Tokens
is reported in thousands.
"""

from __future__ import annotations

import csv
from pathlib import Path

COLUMNS = ["agent", "case_id", "turns", "tokens", "tool_calls"]
FIELDS = ("turns", "tokens", "tool_calls")


def csv_path(results_dir: Path, task: str) -> Path:
    return Path(results_dir) / task / "usage.csv"


def read_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = set(COLUMNS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        return list(reader)


def _int(value) -> int | None:
    if value in (None, ""):
        return None
    return int(float(value))


def summarize_rows(rows: list[dict], cases: list[str] | None = None) -> dict[str, dict[str, float]]:
    wanted = set(cases) if cases is not None else None
    sums: dict[str, dict[str, list[int]]] = {}
    for row in rows:
        if wanted is not None and row["case_id"] not in wanted:
            continue
        entry = sums.setdefault(row["agent"], {f: [] for f in FIELDS})
        for field in FIELDS:
            value = _int(row.get(field))
            if value is not None:
                entry[field].append(value)
    out = {}
    for agent, entry in sums.items():
        def mean(values: list[int]) -> float | None:
            return sum(values) / len(values) if values else None

        tokens = mean(entry["tokens"])
        out[agent] = {
            "turns": mean(entry["turns"]),
            "tokens_k": None if tokens is None else tokens / 1000.0,
            "tool_calls": mean(entry["tool_calls"]),
            "n_usage": len(entry["turns"]),
        }
    return out


def summarize(results_dir: Path, task: str, cases: list[str] | None = None) -> dict[str, dict[str, float]]:
    """{agent: {"turns", "tokens_k", "tool_calls", "n_usage"}} (per-clip means; empty if no usage.csv)."""
    path = csv_path(results_dir, task)
    if not path.is_file():
        return {}
    return summarize_rows(read_rows(path), cases)
