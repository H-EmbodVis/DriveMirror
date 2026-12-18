"""BEV plausibility rates from collected judge verdicts (reported policy).

Each scene asks a fixed set of questions (data/banks/plausibility/<task>/<case>.json) and the judge
answers every question with pass, fail or unassessable. The reported Plaus is pooled over questions:

    Plaus = sum(pass) / sum(pass + fail + unassessable)

over all selected questions of all scenes of the agent (unassessable counts against the agent; it
is not a scene mean). The per-family rates (collision C*, topology T*, motion M*) use the same ratio
restricted to that family. A question without a verdict (no judge delivery) counts as fail and is
reported in ``missing``.

Input: $RESULTS/<task>/plausibility.csv (drivemirror results collect) with columns agent,case_id,question_id,verdict.
"""

from __future__ import annotations

import csv
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

from drivemirror.common.agents import SLUGS
from drivemirror.common.io import read_json

from . import questions as qb

COLUMNS = ["agent", "case_id", "question_id", "verdict"]
VERDICTS = ("pass", "fail", "unassessable")


def csv_path(results_dir: Path, task: str) -> Path:
    return Path(results_dir) / task / "plausibility.csv"


def read_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        if row["verdict"] not in VERDICTS:
            raise ValueError(f"{path}: unexpected verdict {row['verdict']!r}")
    return rows


def write_rows(path: Path, rows: Iterable[dict]) -> int:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(COLUMNS)
        for row in rows:
            writer.writerow([row[c] for c in COLUMNS])
            count += 1
    return count


def _expected(task: str, case_ids: Iterable[str]) -> dict[str, list[str]]:
    return {case: qb.selected(task, case) for case in case_ids}


def _pct(part: int, whole: int) -> float | None:
    return 100.0 * part / whole if whole else None


def summarize_rows(rows: Iterable[dict], task: str, cases: list[str] | None = None) -> dict[str, dict[str, float]]:
    """Per-agent percentages: plausibility, collision, topology, motion, unassessable; plus counts."""
    verdicts: dict[str, dict[tuple[str, str], str]] = defaultdict(dict)
    for row in rows:
        verdicts[row["agent"]][(row["case_id"], row["question_id"])] = row["verdict"]
    # Without an explicit case list, every scene that any agent was judged on is expected of all agents.
    case_ids = sorted(cases) if cases is not None else sorted({c for given in verdicts.values() for c, _ in given})
    expected = _expected(task, case_ids)
    result = {}
    for agent, given in verdicts.items():
        counts: dict[str, Counter] = {"all": Counter(), **{f: Counter() for f in qb.CATEGORY_IDS}}
        missing = 0
        for case, ids in expected.items():
            for qid in ids:
                verdict = given.get((case, qid))
                if verdict is None:
                    missing += 1
                    verdict = "fail"
                counts["all"][verdict] += 1
                counts[qb.family_of(qid)][verdict] += 1
        total = sum(counts["all"].values())
        summary = {"plausibility": _pct(counts["all"]["pass"], total)}
        for family in qb.CATEGORY_IDS:
            summary[family] = _pct(counts[family]["pass"], sum(counts[family].values()))
        summary["unassessable"] = _pct(counts["all"]["unassessable"], total)
        summary["judged_pass_rate"] = _pct(counts["all"]["pass"], counts["all"]["pass"] + counts["all"]["fail"])
        summary.update({"questions": float(total), "scenes": float(len(expected)), "pass": float(counts["all"]["pass"]),
                        "fail": float(counts["all"]["fail"]), "unassessable_count": float(counts["all"]["unassessable"]),
                        "missing": float(missing)})
        result[agent] = summary
    return result


def summarize(results_dir: Path, task: str, cases: list[str] | None = None) -> dict[str, dict[str, float]]:
    """Reported metrics per agent for ``task`` from ``results_dir/<task>/plausibility.csv`` (percent)."""
    summary = summarize_rows(read_rows(csv_path(results_dir, task)), task, cases)
    order = [a for a in SLUGS if a in summary] + sorted(a for a in summary if a not in SLUGS)
    return {agent: summary[agent] for agent in order}


def question_table(results_dir: Path, task: str, cases: list[str] | None = None,
                   agents: Iterable[str] | None = None) -> dict[str, dict[str, float]]:
    """Per question over all agents (or only ``agents``): scenes asked, pass and unassessable shares (percent)."""
    rows = read_rows(csv_path(results_dir, task))
    if agents is not None:
        keep_agents = set(agents)
        rows = [r for r in rows if r["agent"] in keep_agents]
    if cases is not None:
        keep = set(cases)
        rows = [r for r in rows if r["case_id"] in keep]
    counts: dict[str, Counter] = defaultdict(Counter)
    scenes: dict[str, set] = defaultdict(set)
    for row in rows:
        counts[row["question_id"]][row["verdict"]] += 1
        scenes[row["question_id"]].add(row["case_id"])
    order = [q["id"] for q in qb.questions()["questions"]]
    return {qid: {"scenes": float(len(scenes[qid])), "pass": _pct(counts[qid]["pass"], sum(counts[qid].values())),
                  "unassessable": _pct(counts[qid]["unassessable"], sum(counts[qid].values())),
                  "verdicts": float(sum(counts[qid].values()))}
            for qid in order if qid in counts}


def rows_from_runs(run_root: Path, task: str) -> list[dict]:
    """Verdict rows from RUN/<agent>/<task>/<case>/plausibility/score.json (written by ``collect``)."""
    rows = []
    run_root = Path(run_root)
    for path in sorted(run_root.glob(f"*/{task}/*/plausibility/score.json")):
        score = read_json(path)
        agent, case_id = path.parents[3].name, path.parents[1].name
        if score.get("agent", agent) != agent or score.get("case_id", case_id) != case_id:
            raise ValueError(f"{path}: score.json belongs to another agent or case")
        for check in score["checks"]:
            rows.append({"agent": agent, "case_id": case_id, "question_id": check["id"], "verdict": check["verdict"]})
    return rows


def format_table(summary: dict[str, dict[str, float]]) -> str:
    lines = ["| agent | Plaus | collision | topology | motion | unassessable | questions | missing |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]

    def cell(value):
        return "-" if value is None else f"{value:.1f}"

    for agent, row in summary.items():
        lines.append(f"| {agent} | {cell(row['plausibility'])} | {cell(row['collision'])} | {cell(row['topology'])} | "
                     f"{cell(row['motion'])} | {cell(row['unassessable'])} | {int(row['questions'])} | {int(row['missing'])} |")
    return "\n".join(lines)
