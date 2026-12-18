"""Benchmark scene lists (``data/benchmark/{v2c,it2c}_scenes.csv``).

Each CSV row identifies one 8 s clip in a public dataset. Required columns are
``task, case_id, dataset``; the remaining columns are dataset specific (see
docs/data.md and data/benchmark/README.md).
"""

from __future__ import annotations

import csv
import os
from dataclasses import dataclass, field
from pathlib import Path

TASKS = ("v2c", "it2c")
DATASETS = ("physicalai", "navsim", "nuscenes")


def repo_root() -> Path:
    """Repository root (editable install) or ``$DRIVEMIRROR_HOME``."""
    env = os.environ.get("DRIVEMIRROR_HOME")
    return Path(env).resolve() if env else Path(__file__).resolve().parents[2]


RESULTS_HINT = "pass --results <dir> (the output of `drivemirror results collect`)"


def resolve_results_dir(path: Path | None) -> Path:
    """Results directory of the table / aggregate commands.

    ``path`` is the ``--results`` argument. Without it, ``<repository>/results`` is used if that directory
    exists locally (it is not part of the release). Raises ``FileNotFoundError`` with a hint otherwise.
    """
    if path is None:
        candidate = repo_root() / "results"
        if not candidate.is_dir():
            raise FileNotFoundError(f"no results directory given; {RESULTS_HINT}")
        return candidate
    candidate = Path(path)
    if not candidate.is_dir():
        raise FileNotFoundError(f"results directory not found: {candidate}; {RESULTS_HINT}")
    return candidate


def repo_data_dir() -> Path:
    path = repo_root() / "data"
    if not path.is_dir():
        raise FileNotFoundError(
            f"benchmark data directory not found at {path}; install the repository in editable mode "
            "(pip install -e .) or set DRIVEMIRROR_HOME to the repository root"
        )
    return path


@dataclass(frozen=True)
class Case:
    task: str
    case_id: str
    dataset: str
    row: dict = field(default_factory=dict, compare=False, repr=False)

    def get(self, key: str, default: str = "") -> str:
        value = self.row.get(key, default)
        return default if value is None else value

    def get_float(self, key: str) -> float | None:
        value = self.get(key)
        return float(value) if value not in ("", None) else None

    def get_int(self, key: str) -> int | None:
        value = self.get(key)
        return int(float(value)) if value not in ("", None) else None


def scenes_csv(task: str) -> Path:
    if task not in TASKS:
        raise ValueError(f"unknown task {task!r}; expected one of {TASKS}")
    return repo_data_dir() / "benchmark" / f"{task}_scenes.csv"


def load_cases(
    task: str,
    ids: list[str] | None = None,
    dataset: str | None = None,
) -> list[Case]:
    """Load cases for ``task`` ('v2c', 'it2c' or 'all'), optionally filtered by case ids and dataset."""
    tasks = TASKS if task == "all" else (task,)
    cases: list[Case] = []
    for name in tasks:
        with open(scenes_csv(name), newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                cases.append(
                    Case(
                        task=row["task"],
                        case_id=row["case_id"],
                        dataset=row["dataset"],
                        row=dict(row),
                    )
                )
    if ids:
        wanted = set(ids)
        unknown = wanted - {c.case_id for c in cases}
        if unknown:
            raise KeyError(f"unknown case id(s): {', '.join(sorted(unknown))}")
        cases = [c for c in cases if c.case_id in wanted]
    if dataset:
        cases = [c for c in cases if c.dataset == dataset]
    return cases


def case_ids(task: str) -> list[str]:
    return [c.case_id for c in load_cases(task)]


def source_of(case_id: str) -> str:
    """Dataset of a case from its id prefix (navsim_*, nuscenes_*, otherwise PhysicalAI-AV)."""
    if case_id.startswith("navsim_"):
        return "navsim"
    if case_id.startswith("nuscenes_"):
        return "nuscenes"
    return "physicalai"
