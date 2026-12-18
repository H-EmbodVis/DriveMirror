"""Compose the result tables from the per-area aggregators and check them against the expected values.

Composes, from a results directory written by ``drivemirror results collect``:

* the main table (V2C and IT2C): Rubric, CP, Plausibility, CD, AbsRel, delta1, FID, FVD, (V2C) ADE, FDE,
  #Turns, Tokens (K), #Tools; one row per agent, sorted by Rubric;
* the category / source table (fidelity Basic/Static/Dynamic, plausibility
  collision/topology/motion, fidelity rubric by data source);
* the plausibility question table (scenes, pass and unassessable shares);
* the fidelity bank counts by category.

Each column comes from ``drivemirror.<eval package>.<area>.aggregate.summarize`` (reported policy) or
:mod:`drivemirror.results.usage`. Values are printed like the reported tables, with ``format(x, '.Nf')`` of the
exact value (CD, ADE and FDE with two decimals, everything else with one).
"""

from __future__ import annotations

import csv

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from drivemirror.common.agents import BY_SLUG, SLUGS
from drivemirror.common.cases import TASKS, repo_data_dir

DIRECTIONS = {"max": "↑", "min": "↓", None: ""}


def area_module(area: str, module: str = "aggregate"):
    """Import ``drivemirror.evaluation.<area>.<module>`` (or the older ``drivemirror.eval`` package name)."""
    import importlib

    try:
        return importlib.import_module(f"drivemirror.evaluation.{area}.{module}")
    except ModuleNotFoundError as exc:
        if not (exc.name or "").startswith("drivemirror.evaluation"):
            raise
        return importlib.import_module(f"drivemirror.eval.{area}.{module}")


@dataclass(frozen=True)
class Column:
    key: str
    header: str
    latex: str
    decimals: int
    direction: str | None  # "max", "min" or None (no best value)
    group: str


MAIN_COLUMNS: dict[str, list[Column]] = {
    "v2c": [
        Column("rubric", "Rubric", "Rubric$\\uparrow$", 1, "max", "Input fidelity"),
        Column("cp", "CP", "CP$\\uparrow$", 1, "max", "Input fidelity"),
        Column("plausibility", "Plaus", "Plausibility$\\uparrow$", 1, "max", "Plausibility"),
        Column("cd_m", "CD", "CD$\\downarrow$", 2, "min", "Geometry"),
        Column("absrel", "AbsRel", "AbsRel$\\downarrow$", 1, "min", "Geometry"),
        Column("delta1", "δ1", "$\\delta_1{\\uparrow}$", 1, "max", "Geometry"),
        Column("fid", "FID", "FID$\\downarrow$", 1, "min", "Appearance"),
        Column("fvd", "FVD", "FVD$\\downarrow$", 1, "min", "Appearance"),
        Column("ade_m", "ADE", "ADE$\\downarrow$", 2, "min", "Trajectory"),
        Column("fde_m", "FDE", "FDE$\\downarrow$", 2, "min", "Trajectory"),
        Column("turns", "Turns", "\\#Turns", 1, None, "Usage"),
        Column("tokens_k", "Tokens (K)", "Tokens (K)", 1, None, "Usage"),
        Column("tool_calls", "Tools", "\\#Tools", 1, None, "Usage"),
    ],
}
MAIN_COLUMNS["it2c"] = [c for c in MAIN_COLUMNS["v2c"] if c.group != "Trajectory"]

CATEGORY_COLUMNS = [
    Column("rubric_basic", "Rubric Basic", "Basic", 1, "max", "Fidelity rubric"),
    Column("rubric_static", "Rubric Static", "Static", 1, "max", "Fidelity rubric"),
    Column("rubric_dynamic", "Rubric Dynamic", "Dynamic", 1, "max", "Fidelity rubric"),
    Column("cp_basic", "CP Basic", "Basic", 1, "max", "Fidelity CP"),
    Column("cp_static", "CP Static", "Static", 1, "max", "Fidelity CP"),
    Column("cp_dynamic", "CP Dynamic", "Dynamic", 1, "max", "Fidelity CP"),
    Column("collision", "Collision", "Collision", 1, "max", "Plausibility"),
    Column("topology", "Topology", "Topology", 1, "max", "Plausibility"),
    Column("motion", "Motion", "Motion", 1, "max", "Plausibility"),
    Column("rubric_physicalai", "PhysicalAI-AV", "PhysicalAI-AV", 1, "max", "Fidelity rubric by source"),
    Column("rubric_navsim", "NAVSIM", "NAVSIM", 1, "max", "Fidelity rubric by source"),
    Column("rubric_nuscenes", "nuScenes", "nuScenes", 1, "max", "Fidelity rubric by source"),
]

TABLES = ("main", "categories", "questions", "banks")


def fmt(value: float | int | None, decimals: int) -> str:
    """Reported rounding: Python's ``format`` of the exact value; '-' when undefined."""
    if value is None:
        return "-"
    return format(float(value), f".{decimals}f")


# ---------------------------------------------------------------------------------------------- composition

def _safe(func: Callable[[], dict]) -> dict:
    """Run an aggregator; a results directory without that area's file yields no values."""
    try:
        return func() or {}
    except FileNotFoundError:
        return {}


def area_summaries(results_dir: Path, task: str) -> dict[str, dict]:
    """Raw per-area summaries ``{area: {agent: {metric: value}}}`` for one task (all cases)."""
    from drivemirror.results import usage

    appearance, ego, fidelity, geometry, plausibility = (
        area_module(a) for a in ("appearance", "ego", "fidelity", "geometry", "plausibility"))

    results_dir = Path(results_dir)
    out = {
        "fidelity": _safe(lambda: fidelity.summarize(results_dir, task)),
        "plausibility": _safe(lambda: plausibility.summarize(results_dir, task)),
        "geometry": _safe(lambda: geometry.summarize(results_dir, task)),
        "ego": _safe(lambda: ego.summarize(results_dir, task)) if task == "v2c" else {},
        "appearance": _safe(lambda: appearance.summarize(results_dir, task)),
        "usage": _safe(lambda: usage.summarize(results_dir, task)),
    }
    return out


def _agent_order(summaries: dict[str, dict]) -> list[str]:
    seen: list[str] = []
    for area in summaries.values():
        for agent in area:
            if agent not in seen:
                seen.append(agent)
    return [a for a in SLUGS if a in seen] + sorted(a for a in seen if a not in SLUGS)


def _get(summary: dict, agent: str, key: str) -> float | None:
    value = summary.get(agent, {}).get(key)
    return None if value is None else float(value)


def _listed_agents(results_dir: Path) -> dict[str, dict]:
    """Metadata of the agents in ``results_dir/agents.csv`` (written by ``results collect``), keyed by slug."""
    path = Path(results_dir) / "agents.csv"
    if not path.is_file():
        return {}
    with open(path, newline="", encoding="utf-8") as handle:
        return {row["agent"]: {k: v for k, v in row.items() if v} for row in csv.DictReader(handle)}


def main_rows(results_dir: Path, task: str, summaries: dict[str, dict] | None = None) -> list[dict]:
    """Rows of the main table for ``task``: ``{"agent", "display_name", "harness", "values": {column: value}}``.

    Rows are sorted by Rubric (descending, then CP), which is the reported row order.
    """
    s = summaries or area_summaries(results_dir, task)
    listed = _listed_agents(results_dir)
    rows = []
    for agent in _agent_order(s):
        values = {
            "rubric": _get(s["fidelity"], agent, "fidelity_rubric"),
            "cp": _get(s["fidelity"], agent, "fidelity_cp"),
            "plausibility": _get(s["plausibility"], agent, "plausibility"),
            "cd_m": _get(s["geometry"], agent, "cd_m"),
            "absrel": _get(s["geometry"], agent, "absrel"),
            "delta1": _get(s["geometry"], agent, "delta1"),
            "fid": _get(s["appearance"], agent, "fid"),
            "fvd": _get(s["appearance"], agent, "fvd"),
            "ade_m": _get(s["ego"], agent, "ade_m"),
            "fde_m": _get(s["ego"], agent, "fde_m"),
            "turns": _get(s["usage"], agent, "turns"),
            "tokens_k": _get(s["usage"], agent, "tokens_k"),
            "tool_calls": _get(s["usage"], agent, "tool_calls"),
        }
        keys = [c.key for c in MAIN_COLUMNS[task]]
        meta = BY_SLUG.get(agent) or listed.get(agent, {})
        rows.append({"agent": agent, "display_name": meta.get("display_name", agent),
                     "harness": meta.get("harness", ""), "values": {k: values[k] for k in keys}})
    rows.sort(key=lambda r: (-(r["values"]["rubric"] if r["values"]["rubric"] is not None else -1.0),
                             -(r["values"]["cp"] if r["values"]["cp"] is not None else -1.0)))
    return rows


def category_rows(results_dir: Path, task: str, summaries: dict[str, dict] | None = None) -> list[dict]:
    """Rows of the category / source table (same order as the main table)."""
    s = summaries or area_summaries(results_dir, task)
    order = [r["agent"] for r in main_rows(results_dir, task, s)]
    listed = _listed_agents(results_dir)
    rows = []
    for agent in order:
        values = {}
        for kind in ("rubric", "cp"):
            for cat in ("basic", "static", "dynamic"):
                values[f"{kind}_{cat}"] = _get(s["fidelity"], agent, f"fidelity_{kind}_{cat}")
        for family in ("collision", "topology", "motion"):
            values[family] = _get(s["plausibility"], agent, family)
        for source in ("physicalai", "navsim", "nuscenes"):
            values[f"rubric_{source}"] = _get(s["fidelity"], agent, f"fidelity_rubric_{source}")
        meta = BY_SLUG.get(agent) or listed.get(agent, {})
        rows.append({"agent": agent, "display_name": meta.get("display_name", agent), "values": values})
    return rows


def question_rows(results_dir: Path, tasks: tuple[str, ...] = TASKS, agents: list[str] | None = None) -> list[dict]:
    """Rows of the question table: per question and task, scenes / pass % / unassessable %.

    The table pools over every agent in ``results_dir`` unless ``agents`` restricts it.
    """
    plausibility = area_module("plausibility")
    per_task = {}
    for task in tasks:
        per_task[task] = _safe(lambda: plausibility.question_table(Path(results_dir), task, None, agents))
    order: list[str] = []
    for table in per_task.values():
        order += [q for q in table if q not in order]
    return [{"question_id": q, **{t: per_task[t].get(q) for t in tasks}} for q in order]


def bank_counts(banks_root: Path | None = None) -> dict[str, dict[str, dict[str, int]]]:
    """Fidelity rubrics and checkpoints by category: ``{category: {task: {"rubrics", "checkpoints"}}}``.

    A rubric's category is the first letter of its ``primary_group``; a checkpoint's is the first letter of
    its ``quota_group`` (falling back to the rubric's group), as in the verdict tables.
    """
    root = Path(banks_root) if banks_root else repo_data_dir() / "banks" / "fidelity"
    names = {"B": "basic", "S": "static", "D": "dynamic"}
    out = {name: {} for name in (*names.values(), "total")}
    for task in TASKS:
        rub = {k: 0 for k in names.values()}
        cps = {k: 0 for k in names.values()}
        for path in sorted((root / task).glob("*.json")):
            bank = json.loads(path.read_text(encoding="utf-8"))
            for rubric in bank["rubrics"]:
                rub[names[rubric["primary_group"][0]]] += 1
                for cp in rubric["checkpoints"]:
                    cps[names[cp.get("quota_group", rubric["primary_group"])[0]]] += 1
        for name in names.values():
            out[name][task] = {"rubrics": rub[name], "checkpoints": cps[name]}
        out["total"][task] = {"rubrics": sum(rub.values()), "checkpoints": sum(cps.values())}
    return out


# ---------------------------------------------------------------------------------------------- rendering

def _best(rows: list[dict], columns: list[Column]) -> dict[str, set[str]]:
    """Agents holding the best printed value of each column (ties share it, printed in bold)."""
    best: dict[str, set[str]] = {}
    for col in columns:
        if col.direction is None:
            continue
        printed = {r["agent"]: float(fmt(r["values"][col.key], col.decimals))
                   for r in rows if r["values"].get(col.key) is not None}
        if not printed:
            continue
        target = max(printed.values()) if col.direction == "max" else min(printed.values())
        best[col.key] = {a for a, v in printed.items() if v == target}
    return best


def render(rows: list[dict], columns: list[Column], fmt_name: str, *, with_harness: bool = True,
           title: str | None = None) -> str:
    best = _best(rows, columns)
    lines: list[str] = []
    if fmt_name == "csv":
        head = ["agent", "display_name"] + (["harness"] if with_harness else []) + [c.key for c in columns]
        lines.append(",".join(head))
        for r in rows:
            cells = [r["agent"], r["display_name"]] + ([r["harness"]] if with_harness else [])
            cells += ["" if r["values"][c.key] is None else fmt(r["values"][c.key], c.decimals) for c in columns]
            lines.append(",".join(f'"{x}"' if "," in x else x for x in cells))
        return "\n".join(lines)
    if fmt_name == "latex":
        if title:
            lines.append(f"% {title}")
        lines.append("Model" + (" & Harness" if with_harness else "") + "".join(f" & {c.latex}" for c in columns) + " \\\\")
        lines.append("\\midrule")
        for r in rows:
            cells = [r["display_name"]] + ([r["harness"]] if with_harness else [])
            for c in columns:
                text = fmt(r["values"][c.key], c.decimals)
                cells.append(f"\\textbf{{{text}}}" if r["agent"] in best.get(c.key, ()) else text)
            lines.append(" & ".join(cells) + " \\\\")
        return "\n".join(lines)
    # Markdown
    if title:
        lines += [f"**{title}**", ""]
    head = ["Agent"] + (["Harness"] if with_harness else []) + [f"{c.header}{DIRECTIONS[c.direction]}" for c in columns]
    lines.append("| " + " | ".join(head) + " |")
    lines.append("|" + "---|" * (1 + int(with_harness)) + "---:|" * len(columns))
    for r in rows:
        cells = [r["display_name"]] + ([r["harness"]] if with_harness else [])
        for c in columns:
            text = fmt(r["values"][c.key], c.decimals)
            cells.append(f"**{text}**" if r["agent"] in best.get(c.key, ()) else text)
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def render_questions(rows: list[dict], tasks: tuple[str, ...], fmt_name: str) -> str:
    keys = [(t, k) for t in tasks for k in ("scenes", "pass", "unassessable")]

    def cell(entry: dict | None, key: str) -> str:
        if not entry or entry.get(key) is None:
            return "-"
        return str(int(entry[key])) if key == "scenes" else fmt(entry[key], 1)

    if fmt_name == "csv":
        lines = [",".join(["question_id"] + [f"{t}_{k}" for t, k in keys])]
        lines += [",".join([r["question_id"]] + [cell(r.get(t), k) for t, k in keys]) for r in rows]
        return "\n".join(lines)
    if fmt_name == "latex":
        lines = ["ID" + "".join(f" & {t.upper()} {k}" for t, k in keys) + " \\\\", "\\midrule"]
        lines += [" & ".join([r["question_id"]] + [cell(r.get(t), k) for t, k in keys]) + " \\\\" for r in rows]
        return "\n".join(lines)
    lines = ["| ID | " + " | ".join(f"{t.upper()} {k.replace('unassessable', 'unas.')}" for t, k in keys) + " |",
             "|---|" + "---:|" * len(keys)]
    lines += ["| " + " | ".join([r["question_id"]] + [cell(r.get(t), k) for t, k in keys]) + " |" for r in rows]
    return "\n".join(lines)


def render_banks(counts: dict, fmt_name: str) -> str:
    order = ("basic", "static", "dynamic", "total")
    cells = [[name.capitalize()] + [str(counts[name][t][k]) for t in TASKS for k in ("rubrics", "checkpoints")]
             for name in order]
    head = ["Category", "V2C rubrics", "V2C CP", "IT2C rubrics", "IT2C CP"]
    if fmt_name == "csv":
        return "\n".join(",".join(r) for r in [head] + cells)
    if fmt_name == "latex":
        return "\n".join(" & ".join(r) + " \\\\" for r in [head] + cells)
    return "\n".join(["| " + " | ".join(head) + " |", "|---|---:|---:|---:|---:|"] +
                     ["| " + " | ".join(r) + " |" for r in cells])


# ---------------------------------------------------------------------------------------------- checking

@dataclass
class Comparison:
    table: str
    task: str
    row: str
    column: str
    computed: str
    expected: str
    status: str  # "ok", "mismatch", "known", "missing"
    note: str = ""


def load_expected_tables(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _known_index(expected: dict) -> dict[tuple, dict]:
    return {(k["table"], k["task"], k["row"], k["column"]): k for k in expected.get("known_discrepancies", [])}


def _compare(out: list[Comparison], known: dict, table: str, task: str, row: str, column: str,
             computed: float | int | None, expected: float | int, decimals: int) -> None:
    exp = str(int(expected)) if decimals == 0 else fmt(expected, decimals)
    if computed is None:
        out.append(Comparison(table, task, row, column, "-", exp, "missing"))
        return
    got = str(int(round(float(computed)))) if decimals == 0 else fmt(computed, decimals)
    if got == exp:
        out.append(Comparison(table, task, row, column, got, exp, "ok"))
        return
    entry = known.get((table, task, row, column))
    if entry and fmt(entry["computed"], decimals) == got and fmt(entry["expected"], decimals) == exp:
        out.append(Comparison(table, task, row, column, got, exp, "known", entry.get("reason", "")))
    else:
        out.append(Comparison(table, task, row, column, got, exp, "mismatch"))


def check(results_dir: Path, expected: dict, tasks: tuple[str, ...] = TASKS,
          banks_root: Path | None = None) -> list[Comparison]:
    """Compare recomputed values with ``expected_tables.json``.

    Checks the main table, the category/source table, the question table and the bank counts.
    """
    results_dir = Path(results_dir)
    known = _known_index(expected)
    out: list[Comparison] = []
    decimals = expected.get("rounding", {}).get("decimals", {})
    for task in tasks:
        s = area_summaries(results_dir, task)
        computed = {r["agent"]: r for r in main_rows(results_dir, task, summaries=s)}
        for row in expected["main"][task]["rows"]:
            mine = computed.get(row["agent"], {"values": {}})
            for key, value in row["values"].items():
                _compare(out, known, "main", task, row["agent"], key, mine["values"].get(key), value,
                         decimals.get(key, 1))
        cats = {r["agent"]: r for r in category_rows(results_dir, task, summaries=s)}
        for row in expected["categories"][task]:
            mine = cats.get(row["agent"], {"values": {}})
            for key, value in row["values"].items():
                _compare(out, known, "categories", task, row["agent"], key, mine["values"].get(key), value, 1)
        # The reported question table pools over the 15 released agents; agents added with --merge are left out.
        questions = {r["question_id"]: r for r in question_rows(results_dir, (task,), agents=list(SLUGS))}
        for row in expected["questions"]["rows"]:
            mine = (questions.get(row["question_id"]) or {}).get(task) or {}
            for key, value in row[task].items():
                _compare(out, known, "questions", task, row["question_id"], key, mine.get(key), value,
                         0 if key == "scenes" else 1)
        counts = bank_counts(banks_root)
        for category, per_task in expected["fidelity_bank_counts"].items():
            for key, value in per_task[task].items():
                _compare(out, known, "fidelity_bank_counts", task, category, key,
                         counts[category][task][key], value, 0)
    return out


def check_report(comparisons: list[Comparison], verbose: bool = False) -> tuple[str, bool]:
    """Human-readable summary; second value is True when nothing mismatched or went missing."""
    lines = []
    by_table: dict[tuple[str, str], list[Comparison]] = {}
    for c in comparisons:
        by_table.setdefault((c.table, c.task), []).append(c)
    for (table, task), items in by_table.items():
        n_ok = sum(c.status == "ok" for c in items)
        n_known = sum(c.status == "known" for c in items)
        n_bad = sum(c.status in ("mismatch", "missing") for c in items)
        lines.append(f"[check] {table:<22} {task:<5} {len(items):4d} values: {n_ok} match, "
                     f"{n_known} known discrepancies, {n_bad} mismatches")
    for c in comparisons:
        if c.status in ("mismatch", "missing") or (c.status == "known") or verbose:
            tag = {"ok": "ok", "known": "KNOWN", "mismatch": "MISMATCH", "missing": "MISSING"}[c.status]
            note = f"  ({c.note})" if c.note else ""
            lines.append(f"  {tag:<8} {c.table}/{c.task}/{c.row}/{c.column}: computed {c.computed}, expected {c.expected}{note}")
    ok = not any(c.status in ("mismatch", "missing") for c in comparisons)
    total = len(comparisons)
    lines.append(f"[check] {'PASS' if ok else 'FAIL'}: {total} values compared, "
                 f"{sum(c.status == 'ok' for c in comparisons)} match, "
                 f"{sum(c.status == 'known' for c in comparisons)} known discrepancies, "
                 f"{sum(c.status in ('mismatch', 'missing') for c in comparisons)} mismatches")
    return "\n".join(lines), ok
