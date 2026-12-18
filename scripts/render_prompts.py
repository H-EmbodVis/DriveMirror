"""Render the example prompts under ``prompts/examples/`` from the released code.

Every example is produced by the same code path that builds the real prompt:

* generation: ``drivemirror.generation.prompt.prompt_for_case`` (what ``drivemirror gen prompt`` prints and what
  ``drivemirror gen stage`` / ``gen export-harbor`` write as ``prompt.md`` / ``instruction.md``), one case per task
  and dataset, read from a prepared data root;
* fidelity judge: the ``instruction.md`` that ``drivemirror eval fidelity export-harbor`` writes for each task and
  stage (the prompt files of ``drivemirror/eval/fidelity/prompts/``);
* plausibility judge: the ``instruction.md`` and the scoring rules (``input/scoring_prompt.en.md``) that
  ``drivemirror eval plausibility export-harbor`` writes, checked against the hashes pinned by the judge runtime.

Judge prompts are identical for every (agent, case) pair: the candidate appears in the judge task only as an anonymous
id (fidelity pair ``<case_id>__candidate01``, plausibility unit ``bev-<case_id>-<token>``), never in the prompt.

Usage (from the repository root)::

    python scripts/render_prompts.py --data $DATA_ROOT            # (re)write prompts/examples/
    python scripts/render_prompts.py --data $DATA_ROOT --check    # exit 1 if prompts/examples/ is out of date
    python scripts/render_prompts.py --check-export judge_tasks/v2c_visual   # compare exported Harbor tasks

``--data`` needs only ``<task>/<case_id>/input/camera_calibration.json`` of the example cases
(``drivemirror data prepare --task all --case v2c_003 --case navsim_v2c_012 ...``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from drivemirror.common.cases import load_cases  # noqa: E402
from drivemirror.eval.fidelity import harbor_export as fidelity_export  # noqa: E402
from drivemirror.eval.plausibility import harbor_export as plausibility_export  # noqa: E402
from drivemirror.eval.plausibility.judge.bev_score import runtime as bev_runtime  # noqa: E402
from drivemirror.generation import prompt as gen_prompt  # noqa: E402

DEFAULT_OUT = REPO / "prompts" / "examples"
# One example case per task and dataset (the cases used throughout the docs).
GENERATION_CASES = (
    ("v2c", "v2c_003"),
    ("v2c", "navsim_v2c_012"),
    ("v2c", "nuscenes_v2c_014"),
    ("it2c", "it2c_093"),
    ("it2c", "navsim_it2c_009"),
    ("it2c", "nuscenes_it2c_011"),
)
FIDELITY = (("v2c", "visual"), ("v2c", "basic_code"), ("it2c", "visual"), ("it2c", "basic_code"))
# Host paths must never leak into a released prompt (container paths such as /workspace/... are part of the task).
HOST_PATH = re.compile(r"(?<![\w.:/-])/(?:home|root|tmp|mnt|data\w*|nas\w*|Users|private|var/folders)/")
# Extra deny patterns (one regex per line, case-insensitive) can be given with --deny-file; keep that file outside
# the repository.
DENY: list[re.Pattern[str]] = []


def load_deny_file(path: Path) -> list[re.Pattern[str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [re.compile(line.strip(), re.I) for line in lines if line.strip() and not line.lstrip().startswith("#")]


def dataset_of(task: str, case_id: str) -> str:
    rows = load_cases(task, ids=[case_id])
    if not rows:
        raise SystemExit(f"{case_id} is not a benchmark {task} case")
    return rows[0].dataset


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_text(name: str, text: str, data_root: Path | None) -> None:
    problems = []
    if HOST_PATH.search(text):
        problems.append("absolute host path")
    if data_root is not None and str(data_root.resolve()) in text:
        problems.append("data root path")
    for pattern in DENY:
        match = pattern.search(text)
        if match:
            problems.append(f"denied token {match.group(0)!r}")
    if "{{" in text:
        problems.append("unfilled placeholder")
    if problems:
        raise SystemExit(f"{name}: " + ", ".join(problems))


def generation_examples(data_root: Path) -> list[dict]:
    rows = []
    for task, case_id in GENERATION_CASES:
        dataset = dataset_of(task, case_id)
        text = gen_prompt.prompt_for_case(data_root, task, case_id)
        calibration = json.loads((gen_prompt.input_dir_for(data_root, task, case_id) / "camera_calibration.json")
                                 .read_text(encoding="utf-8"))
        lens = "fisheye" if gen_prompt.prompt_case(task, calibration).fisheye else "perspective"
        rows.append({"path": f"generation/{task}_{dataset}.md", "text": text, "task": task, "case": case_id,
                     "dataset": dataset, "lens": lens,
                     "produced_by": f"drivemirror gen prompt --task {task} --case {case_id} --data $DATA_ROOT"})
    return rows


def fidelity_examples() -> list[dict]:
    rows = []
    for task, stage in FIDELITY:
        source = fidelity_export.PROMPTS / f"{task}_{stage}.md"
        rows.append({"path": f"fidelity/{task}_{stage}.md", "text": source.read_text(encoding="utf-8"),
                     "task": task, "stage": stage, "source": source.relative_to(REPO).as_posix(),
                     "produced_by": f"drivemirror eval fidelity export-harbor --task {task} --stage {stage} ... "
                                    "(instruction.md)"})
    return rows


def plausibility_examples() -> list[dict]:
    instruction = plausibility_export.PROMPTS / "instruction.md"
    rules = plausibility_export.PROMPTS / "scoring_prompt.en.md"
    lock = plausibility_export.PROMPTS / "prompt_lock.json"
    pinned = json.loads(lock.read_text(encoding="utf-8"))["files"]
    for path, key in ((rules, "scoring_prompt"), (instruction, "instruction")):
        if sha256(path.read_text(encoding="utf-8")) != pinned[key]["sha256"]:
            raise SystemExit(f"{path.name} does not match prompt_lock.json")
    if sha256(rules.read_text(encoding="utf-8")) != bev_runtime.THREE_VERDICT_PROMPT_SHA:
        raise SystemExit("scoring_prompt.en.md does not match the hash pinned by the judge runtime")
    if hashlib.sha256(lock.read_bytes()).hexdigest() != bev_runtime.THREE_VERDICT_LOCK_SHA:
        raise SystemExit("prompt_lock.json does not match THREE_VERDICT_LOCK_SHA of the judge runtime")
    return [
        {"path": "plausibility/instruction.md", "text": instruction.read_text(encoding="utf-8"),
         "source": instruction.relative_to(REPO).as_posix(),
         "produced_by": "drivemirror eval plausibility export-harbor ... (instruction.md)"},
        {"path": "plausibility/scoring_prompt.en.md", "text": rules.read_text(encoding="utf-8"),
         "source": rules.relative_to(REPO).as_posix(),
         "produced_by": "drivemirror eval plausibility export-harbor ... (environment/workspace/input/scoring_prompt.en.md)"},
    ]


def index(rows: list[dict]) -> str:
    lines = [
        "# Rendered example prompts",
        "",
        "Generated by `python scripts/render_prompts.py --data $DATA_ROOT` from the released code; do not edit by hand.",
        "Each file is byte-identical to the prompt the agent or judge receives. See [../README.md](../README.md).",
        "",
        "Generation prompts depend only on the task and the lens of `input/camera_calibration.json`, so the NAVSIM and",
        "nuScenes examples of a task are identical. Judge prompts are the same for every (agent, case) pair; the",
        "candidate is identified inside a judge task only by an anonymous id.",
        "",
        "| File | Task | Example | Produced by | SHA-256 (first 12) |",
        "|---|---|---|---|---|",
    ]
    for row in rows:
        if "case" in row:
            example = f"`{row['case']}` ({row['dataset']}, {row['lens']})"
        elif "stage" in row:
            example = f"{row['stage']} stage, any pair"
        else:
            example = "any pair"
        task = row.get("task", "v2c, it2c").upper()
        lines.append(f"| [{row['path']}]({row['path']}) | {task} | {example} | `{row['produced_by']}` | "
                     f"`{sha256(row['text'])[:12]}` |")
    return "\n".join(lines) + "\n"


def render(data_root: Path) -> dict[str, str]:
    rows = generation_examples(data_root) + fidelity_examples() + plausibility_examples()
    files = {row["path"]: row["text"] for row in rows}
    for name, text in files.items():
        check_text(name, text, data_root)
    files["README.md"] = index(rows)
    return files


def check_export(root: Path) -> int:
    """Compare the instruction.md of exported Harbor tasks (generation, fidelity, plausibility) with the released code."""
    failures = checked = 0
    for instruction in sorted(root.rglob("instruction.md")):
        task_dir = instruction.parent
        text = instruction.read_text(encoding="utf-8")
        expected: list[str] = []
        if (task_dir / "fidelity_task.json").is_file():
            meta = json.loads((task_dir / "fidelity_task.json").read_text(encoding="utf-8"))
            expected = [(fidelity_export.PROMPTS / f"{meta['task']}_{meta['stage']}.md").read_text(encoding="utf-8")]
        elif (task_dir / "plausibility_task.json").is_file():
            expected = [(plausibility_export.PROMPTS / "instruction.md").read_text(encoding="utf-8")]
            rules = task_dir / "environment" / "workspace" / "input" / "scoring_prompt.en.md"
            if sha256(rules.read_text(encoding="utf-8")) != bev_runtime.THREE_VERDICT_PROMPT_SHA:
                print(f"DIFF {rules.relative_to(root)}")
                failures += 1
        elif (task_dir / "environment" / "workspace" / "task.json").is_file():
            ws = task_dir / "environment" / "workspace"
            track = json.loads((ws / "task.json").read_text(encoding="utf-8"))["track"]
            task = "it2c" if track == "it2c" else "v2c"
            calibration = json.loads((ws / "input" / "camera_calibration.json").read_text(encoding="utf-8"))
            case = gen_prompt.prompt_case(task, calibration)
            expected = [gen_prompt.build_prompt(case, mcp=True), gen_prompt.build_prompt(case, mcp=False)]
        else:
            continue
        checked += 1
        if text not in expected:
            print(f"DIFF {instruction.relative_to(root)}")
            failures += 1
        else:
            print(f"ok   {instruction.relative_to(root)}")
    print(f"{checked} task(s) checked, {failures} difference(s)")
    return 1 if failures or not checked else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data", type=Path, help="prepared data root with the example cases (DATA)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory (default: prompts/examples)")
    parser.add_argument("--check", action="store_true", help="compare with the files in --out instead of writing")
    parser.add_argument("--check-export", type=Path, action="append", default=[], metavar="DIR",
                        help="compare instruction.md of exported Harbor tasks under DIR (repeatable)")
    parser.add_argument("--deny-file", type=Path, metavar="FILE",
                        help="extra regexes (one per line) that must not occur in any rendered prompt")
    args = parser.parse_args(argv)
    if args.deny_file is not None:
        DENY[:] = load_deny_file(args.deny_file)
    if args.check_export and args.data is None:
        return max(check_export(d) for d in args.check_export)
    if args.data is None:
        parser.error("--data is required to render the generation examples")
    files = render(args.data)
    status = 0
    if args.check:
        stale = sorted(n for n, t in files.items()
                       if not (args.out / n).is_file() or (args.out / n).read_text(encoding="utf-8") != t)
        extra = sorted(p.relative_to(args.out).as_posix() for p in args.out.rglob("*")
                       if p.is_file() and p.relative_to(args.out).as_posix() not in files) if args.out.is_dir() else []
        for name in stale:
            print(f"out of date: {name}")
        for name in extra:
            print(f"not generated: {name}")
        status = 1 if stale or extra else 0
        if not status:
            print(f"{len(files)} file(s) up to date")
    else:
        for name, text in files.items():
            path = args.out / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        print(f"wrote {len(files)} file(s) to {args.out}")
    for directory in args.check_export:
        status = max(status, check_export(directory))
    return status


if __name__ == "__main__":
    sys.exit(main())
