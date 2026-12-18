"""Fidelity pass rates from collected checkpoint verdicts (default policy).

Input: ``$RESULTS/<task>/fidelity_checkpoints.csv.gz`` (``drivemirror results collect``) with columns
``agent,case_id,rubric_id,checkpoint_id,rubric_category,checkpoint_category,verdict``.

Default policy (main table, category/source table):

* checkpoint value ``v_c = 1`` only for ``pass``; ``fail`` and ``unscored`` (unassessable, including a
  leftover ``needs_code``) count as 0;
* a rubric passes iff all its checkpoints pass;
* CP rate = sum of v_c over all checkpoints of the selected scenes / number of checkpoints, and the
  rubric rate likewise (micro-averaged, scenes unweighted);
* category: rubric -> first letter of its ``primary_group`` (``rubric_category``); checkpoint ->
  first letter of ``checkpoint_category`` (V2C ``quota_group``; IT2C the parent's group);
* source: case-id prefix ``navsim_`` / ``nuscenes_`` / otherwise PhysicalAI-AV.

``policy="skip_unscored"`` (diagnostics only) computes pass / (pass + fail) and skips rubrics whose
outcome is undetermined (no failed checkpoint but at least one unscored).
"""

from __future__ import annotations

import csv
import gzip
import io
from collections import defaultdict
from pathlib import Path
from typing import Iterable

from drivemirror.common.cases import source_of

COLUMNS = ["agent", "case_id", "rubric_id", "checkpoint_id", "rubric_category", "checkpoint_category", "verdict"]
VERDICTS = ("pass", "fail", "unscored")
CATEGORIES = {"B": "basic", "S": "static", "D": "dynamic"}
SOURCES = ("physicalai", "navsim", "nuscenes")
POLICY_DEFAULT = "default"
POLICIES = (POLICY_DEFAULT, "skip_unscored")


def csv_path(results_dir: Path, task: str) -> Path:
    return Path(results_dir) / task / "fidelity_checkpoints.csv.gz"


def read_rows(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = set(COLUMNS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        rows = list(reader)
    bad = {r["verdict"] for r in rows} - set(VERDICTS)
    if bad:
        raise ValueError(f"{path}: unknown verdicts {sorted(bad)}")
    return rows


def write_rows(path: Path, rows: Iterable[list[str]]) -> int:
    """Write a deterministic gzip CSV (mtime 0) in the results column order; returns the row count."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS)
    count = 0
    for row in rows:
        writer.writerow(row)
        count += 1
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle, gzip.GzipFile(filename="", mode="wb", fileobj=handle, mtime=0) as gz:
        gz.write(buffer.getvalue().encode("utf-8"))
    return count


def _rate(passed: int, failed: int, total: int, policy: str) -> float | None:
    denominator = total if policy == POLICY_DEFAULT else passed + failed
    return 100.0 * passed / denominator if denominator else None


def summarize_rows(rows: Iterable[dict], cases: list[str] | None = None, policy: str = POLICY_DEFAULT) -> dict[str, dict[str, float]]:
    """Per-agent metrics (percentages) from checkpoint rows; see module docstring for the policy."""
    if policy not in POLICIES:
        raise ValueError(f"unknown policy {policy!r}; expected one of {POLICIES}")
    wanted = set(cases) if cases is not None else None
    cps: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(lambda: [0, 0, 0]))
    rubrics: dict[str, dict[tuple, list]] = defaultdict(dict)
    seen_cases: dict[str, set] = defaultdict(set)
    for row in rows:
        if wanted is not None and row["case_id"] not in wanted:
            continue
        agent, verdict = row["agent"], row["verdict"]
        seen_cases[agent].add(row["case_id"])
        index = VERDICTS.index(verdict)
        cat = CATEGORIES[row["checkpoint_category"][0]]
        for key in ("all", cat, source_of(row["case_id"])):
            cps[agent][key][index] += 1
        rkey = (row["case_id"], row["rubric_id"])
        entry = rubrics[agent].setdefault(rkey, [row["rubric_category"], row["case_id"], set()])
        entry[2].add(verdict)
    result: dict[str, dict[str, float]] = {}
    for agent in cps:
        rub: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
        for category, case_id, verdicts in rubrics[agent].values():
            if verdicts == {"pass"}:
                outcome = 0
            elif "fail" in verdicts or policy == POLICY_DEFAULT:
                outcome = 1  # default policy: an unscored child makes the rubric fail
            else:
                outcome = 2
            for key in ("all", CATEGORIES[category[0]], source_of(case_id)):
                rub[key][outcome] += 1
        metrics: dict[str, float] = {}
        for prefix, counts in (("fidelity_rubric", rub), ("fidelity_cp", cps[agent])):
            for key in ("all", *CATEGORIES.values(), *SOURCES):
                p, f, u = counts[key] if key in counts else (0, 0, 0)
                value = _rate(p, f, p + f + u, policy)
                if value is not None:
                    metrics[prefix if key == "all" else f"{prefix}_{key}"] = value
        p, f, u = cps[agent]["all"]
        metrics["fidelity_cp_unscored"] = 100.0 * u / (p + f + u)
        metrics["fidelity_n_cases"] = float(len(seen_cases[agent]))
        metrics["fidelity_n_rubrics"] = float(sum(rub["all"]))
        metrics["fidelity_n_checkpoints"] = float(p + f + u)
        result[agent] = metrics
    return result


def summarize(results_dir: Path, task: str, cases: list[str] | None = None,
              policy: str = POLICY_DEFAULT) -> dict[str, dict[str, float]]:
    """Reported metrics per agent for ``task`` from ``results_dir/<task>/fidelity_checkpoints.csv.gz``.

    Keys (percent): ``fidelity_rubric``, ``fidelity_cp``, ``fidelity_{rubric,cp}_{basic,static,dynamic}``,
    ``fidelity_{rubric,cp}_{physicalai,navsim,nuscenes}``, ``fidelity_cp_unscored``; plus the counts
    ``fidelity_n_cases``, ``fidelity_n_rubrics``, ``fidelity_n_checkpoints``. Agents keep file order.
    """
    rows = read_rows(csv_path(results_dir, task))
    order = list(dict.fromkeys(r["agent"] for r in rows))
    summary = summarize_rows(rows, cases, policy)
    return {agent: summary[agent] for agent in order if agent in summary}
