#!/usr/bin/env python3
"""Transcribe the reported result tables from the LaTeX sources into a JSON file of expected values.

``drivemirror results tables --check --expected FILE`` compares the values recomputed from a results
directory against this file. The script only reads the two LaTeX files given on the command line:

    python scripts/extract_expected_tables.py --main <tex>/main.tex --appendix <tex>/appendix.tex \
        --out expected_tables.json

``--main`` holds the main table and the judge-agreement tables; ``--appendix`` holds the
category/source table, the plausibility question table and the fidelity bank counts.

Transcribed tables: the main table (both tasks, all 15 rows, all columns), the
category/source table, the plausibility question table, the fidelity bank counts and the
judge-agreement tables. ``known_discrepancies`` (reported values that the per-case data reproduce only
up to a documented difference) is kept from an existing output file, because it is curated by hand.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from drivemirror.common.agents import AGENTS  # noqa: E402

NAME_TO_SLUG = {row["display_name"]: row["agent"] for row in AGENTS}

MAIN_COLUMNS = {
    "v2c": ["rubric", "cp", "plausibility", "cd_m", "absrel", "delta1", "fid", "fvd", "ade_m", "fde_m",
            "turns", "tokens_k", "tool_calls"],
    "it2c": ["rubric", "cp", "plausibility", "cd_m", "absrel", "delta1", "fid", "fvd", "turns", "tokens_k",
             "tool_calls"],
}
CATEGORY_COLUMNS = ["rubric_basic", "rubric_static", "rubric_dynamic", "cp_basic", "cp_static", "cp_dynamic",
                    "collision", "topology", "motion", "rubric_physicalai", "rubric_navsim", "rubric_nuscenes"]


def _strip(cell: str) -> str:
    cell = re.sub(r"\\logo\{[^}]*\}", "", cell)
    cell = re.sub(r"~?\\cite\{[^}]*\}", "", cell)
    cell = re.sub(r"\\perf\{[^}]*\}", "", cell)
    cell = re.sub(r"\\textbf\{([^}]*)\}", r"\1", cell)
    cell = re.sub(r"\\texttt\{([^}]*)\}", r"\1", cell)
    cell = cell.replace("\\mbox", "").replace("{", "").replace("}", "").replace("\\ ", " ")
    return cell.strip().rstrip("\\").strip()


def _number(cell: str) -> float | int:
    text = _strip(cell).replace(",", "")
    return int(text) if re.fullmatch(r"-?\d+", text) else float(text)


def _bold(cell: str) -> bool:
    return "\\textbf" in cell


def _block(tex: str, label: str) -> str:
    """Body between the label and the next \\end{tabular*} (comment lines removed)."""
    start = tex.index(f"\\label{{{label}}}")
    end = tex.index("\\end{tabular*}", start)
    lines = [ln for ln in tex[start:end].splitlines() if not ln.lstrip().startswith("%")]
    return "\n".join(lines)


def _data_rows(block: str) -> list[list[str]]:
    body = block.split("\\midrule", 1)[1] if "\\midrule" in block else block
    rows = []
    for line in body.splitlines():
        line = line.strip()
        if "&" not in line or line.startswith("\\multicolumn"):
            continue
        rows.append([c.strip() for c in line.rstrip("\\").split("&")])
    return rows


def main_table(tex: str, task: str) -> dict:
    rows = []
    for cells in _data_rows(_block(tex, f"tab:main_{task}")):
        name = _strip(cells[0])
        harness = "Codex CLI" if "codex" in cells[1] else "Claude Code"
        values = cells[2:]
        cols = MAIN_COLUMNS[task]
        if len(values) != len(cols):
            raise ValueError(f"{task}: {name}: expected {len(cols)} values, got {len(values)}")
        rows.append({
            "agent": NAME_TO_SLUG[name],
            "display_name": name,
            "harness": harness,
            "values": {c: _number(v) for c, v in zip(cols, values)},
            "bold": [c for c, v in zip(cols, values) if _bold(v)],
        })
    return {"columns": MAIN_COLUMNS[task], "rows": rows}


def categories_table(appendix: str) -> dict:
    block = _block(appendix, "tab:supp_categories")
    out: dict[str, list] = {"v2c": [], "it2c": []}
    task = None
    for line in block.splitlines():
        if "\\textit{V2C}" in line:
            task = "v2c"
        elif "\\textit{IT2C}" in line:
            task = "it2c"
        elif task and "&" in line and not line.strip().startswith("\\multicolumn"):
            cells = [c.strip() for c in line.strip().rstrip("\\").split("&")]
            name = _strip(cells[0])
            out[task].append({"agent": NAME_TO_SLUG[name], "values": {c: _number(v) for c, v in zip(CATEGORY_COLUMNS, cells[1:])}})
    return {"columns": CATEGORY_COLUMNS, **out}


def questions_table(appendix: str) -> dict:
    rows = []
    for cells in _data_rows(_block(appendix, "tab:supp_questions")):
        qid = re.sub(r"\$.*?\$", "", cells[0]).strip()
        if not re.fullmatch(r"[CTM]\d", qid):
            continue
        nums = [_number(c) for c in cells[2:8]]
        rows.append({"question_id": qid, "conditional": "\\ast" in cells[0],
                     "v2c": {"scenes": nums[0], "pass": nums[1], "unassessable": nums[2]},
                     "it2c": {"scenes": nums[3], "pass": nums[4], "unassessable": nums[5]}})
    return {"rows": rows}


def bank_counts(appendix: str) -> dict:
    out = {}
    for cells in _data_rows(_block(appendix, "tab:fidelity_annotation_counts")):
        name = _strip(cells[0]).lower()
        nums = [_number(c) for c in cells[1:5]]
        out[name] = {"v2c": {"rubrics": nums[0], "checkpoints": nums[1]},
                     "it2c": {"rubrics": nums[2], "checkpoints": nums[3]}}
    return out


def six_column(tex: str, label: str, key: str) -> list[dict]:
    rows = []
    for cells in _data_rows(_block(tex, label)):
        nums = [_number(c) for c in cells[1:7]]
        rows.append({key: _strip(cells[0]),
                     "v2c": {"rubric": nums[0], "cp": nums[1], "plausibility": nums[2]},
                     "it2c": {"rubric": nums[3], "cp": nums[4], "plausibility": nums[5]}})
    return rows


def human_ranking(tex: str) -> list[dict]:
    rows = []
    for cells in _data_rows(_block(tex, "tab:human_ranking")):
        nums = [_number(c) for c in cells[1:5]]
        rows.append({"judge": _strip(cells[0]), "v2c": {"spearman": nums[0], "vote_pct": nums[1]},
                     "it2c": {"spearman": nums[2], "vote_pct": nums[3]}})
    return rows


def build(main_tex: str, appendix_tex: str) -> dict:
    return {
        "schema": "drivemirror-expected-tables/1",
        "source": "Transcribed from the LaTeX table sources (--main, --appendix) by scripts/extract_expected_tables.py.",
        "rounding": {
            "rule": "values are printed with Python format(x, '.Nf') of the exact value (round half to even on the binary value)",
            "decimals": {"rubric": 1, "cp": 1, "plausibility": 1, "cd_m": 2, "absrel": 1, "delta1": 1, "fid": 1, "fvd": 1,
                         "ade_m": 2, "fde_m": 2, "turns": 1, "tokens_k": 1, "tool_calls": 1},
        },
        "main": {task: main_table(main_tex, task) for task in ("v2c", "it2c")},
        "categories": categories_table(appendix_tex),
        "questions": questions_table(appendix_tex),
        "fidelity_bank_counts": bank_counts(appendix_tex),
        "judge_agreement": {
            "note": "Transcribed for reference; the alternative-judge verdicts and human votes are not released.",
            "pearson": six_column(main_tex, "tab:judge_judge", "pair"),
            "human_ranking": human_ranking(main_tex),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--main", required=True, type=Path, help="LaTeX source of the main and judge-agreement tables")
    parser.add_argument("--appendix", required=True, type=Path,
                        help="LaTeX source of the category/source, question and bank-count tables")
    parser.add_argument("--out", required=True, type=Path, help="output JSON (e.g. expected_tables.json)")
    args = parser.parse_args()
    data = build(args.main.read_text(encoding="utf-8"), args.appendix.read_text(encoding="utf-8"))
    if args.out.is_file():
        previous = json.loads(args.out.read_text(encoding="utf-8"))
        if "known_discrepancies" in previous:
            data["known_discrepancies"] = previous["known_discrepancies"]
    data.setdefault("known_discrepancies", [])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    counts = {t: len(data["main"][t]["rows"]) for t in ("v2c", "it2c")}
    print(f"wrote {args.out}: main rows {counts}, questions {len(data['questions']['rows'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
