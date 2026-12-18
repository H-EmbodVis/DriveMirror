"""Fixed BEV plausibility question bank and the per-scene question sets of the benchmark.

data/banks/plausibility/questions.json holds the 15 questions (C1-C4 collision, T1-T6 topology,
M1-M5 motion). Each scene has a fixed English rubric under data/banks/plausibility/<task>/<case>.json
(the rubric.en.json given to the judge): all always-on questions plus the feature-triggered ones
(junction, ramp, roundabout) that apply to the scene. The same rubric is used for every agent.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from drivemirror.common.cases import repo_data_dir
from drivemirror.common.io import read_json

FAMILIES = {"C": "collision", "T": "topology", "M": "motion"}
CATEGORY_IDS = ("collision", "topology", "motion")


def bank_dir() -> Path:
    return repo_data_dir() / "banks" / "plausibility"


@lru_cache(maxsize=1)
def questions() -> dict:
    """The fixed 15-question bank (questions.json)."""
    return read_json(bank_dir() / "questions.json")


def family_of(question_id: str) -> str:
    return FAMILIES[question_id[0]]


def rubric_path(task: str, case_id: str) -> Path:
    path = bank_dir() / task / f"{case_id}.json"
    if not path.is_file():
        raise FileNotFoundError(f"no plausibility rubric for {task}/{case_id}")
    return path


@lru_cache(maxsize=None)
def rubric(task: str, case_id: str) -> dict:
    return read_json(rubric_path(task, case_id))


def selected(task: str, case_id: str) -> list[str]:
    """The question IDs asked for one scene, in rubric order."""
    return list(rubric(task, case_id)["question_policy"]["selected_question_ids"])


def bank_cases(task: str) -> list[str]:
    return sorted(p.stem for p in (bank_dir() / task).glob("*.json"))
