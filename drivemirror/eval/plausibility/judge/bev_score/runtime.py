"""In-container tools and verifier of the plausibility judge; never calls a model or runs candidate source.

Port of the judge runtime used for the reported BEV plausibility scores. Inside a judge task the
package lives at /workspace/project/drivemirror/ and is invoked as

    python3 -m drivemirror.bev_score.runtime {context|query --request f.json|finalize|validate|check-inputs}

with --input /workspace/input and --output /workspace/output by default.

* context   -- fixed rubric, map legend, valid IDs, source catalog and input fingerprint
* query     -- one round of source read / search / bounded calculation (at most 3 rounds)
* finalize  -- replay all evidence, validate score.json, write result.json, report.md, validation.json
* validate  -- the verifier: replay all evidence from the frozen inputs and check result.json

The verifier replays every served source range and every calculation from the frozen inputs and
compares calculation results at 1e-12 relative/absolute tolerance.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

INPUT_SCHEMA = "drivemirror-bev-input/1"
RESULT_SCHEMA = "drivemirror-bev-score/1"
THREE_VERDICT_CONTRACT = "bev-three-verdicts/1"
THREE_VERDICTS = ("pass", "fail", "unassessable")
# Scoring rules v3.2 (prompts/scoring_prompt.en.md) and the prompt-lock file accepted for it
# (prompts/prompt_lock.json).
THREE_VERDICT_PROMPT_SHA = "404a27384cdb40ea0dbce1457fa31de01d185990bb9ac873cbe11e582eaca966"
THREE_VERDICT_LOCK_SHA = "1878470b40e215231446e0bf56f8e06cd28881c94d569559f4917d08ca504f0b"
THREE_VERDICT_PROMPT_LOCKS = {THREE_VERDICT_PROMPT_SHA: {THREE_VERDICT_LOCK_SHA}}
POLICY = {"image_ids": ["map"], "max_bpy_rounds": 3, "max_lines_per_read": 500,
          "max_bpy_chars_per_round": 80000, "max_search_hits": 24,
          "bpy_calculation_enabled": True, "collision_bpy_requires_calculation": True}
# Judge of the benchmark protocol; recorded in result.json (inputs.json may name another judge).
DEFAULT_JUDGE = {"agent": "codex", "model": "gpt-6.1-sol", "reasoning_effort": "xhigh"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def grading_verdicts(contract, prompt_sha):
    require(contract == THREE_VERDICT_CONTRACT and prompt_sha in THREE_VERDICT_PROMPT_LOCKS,
            "Scoring prompt and three-verdict contract do not match")
    return THREE_VERDICTS


def read(path):
    return json.loads(Path(path).read_text(), parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Non-finite JSON: " + value)))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n"); stream.flush(); os.fsync(stream.fileno())
    temporary.replace(path)


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def inside(root, relative):
    require(isinstance(relative, str) and relative and not Path(relative).is_absolute()
            and ".." not in Path(relative).parts and "\\" not in relative, "Use a safe relative evidence path")
    root = Path(root).resolve(); path = root / relative
    require(not path.is_symlink() and path.resolve().is_relative_to(root), "Evidence escapes its input directory")
    return path


def file_set(path):
    return {str(p.relative_to(path)): sha(p) for p in sorted(Path(path).rglob("*")) if p.is_file()}


def engine():
    from .. import bev_adaptive
    return bev_adaptive


def inputs(inp):
    inp = Path(inp).resolve(); meta = read(inp / "inputs.json")
    require(meta.get("schema") == INPUT_SCHEMA and meta.get("task_type") in {"v2c_bev", "it2c_bev"},
            "Expected a BEV scoring task")
    require(meta.get("grading_contract") == THREE_VERDICT_CONTRACT, "BEV scoring requires the three-verdict contract")
    require(meta.get("input_policy") == POLICY and meta.get("canonical_language") == "en", "BEV scoring policy changed")
    files = meta["files"]
    required = {"map.png", "packet.json", "rubric.en.json", "scoring_prompt.en.md"}
    require(required <= set(files) and all(n in required or (n.startswith("source/") and n.endswith(".py")) for n in files),
            "Only one map, fixed rubric, English prompt and candidate BPY may enter this task")
    grading_verdicts(meta.get("grading_contract"), files["scoring_prompt.en.md"])
    require(meta.get("prompt_lock_sha256") in THREE_VERDICT_PROMPT_LOCKS[files["scoring_prompt.en.md"]],
            "Wrong fixed scoring-prompt version")
    actual = {str(p.relative_to(inp)) for p in inp.rglob("*") if p.is_file()}
    require(actual == set(files) | {"inputs.json"}, "Missing or extra scoring input files")
    for name, expected in files.items():
        require(sha(inside(inp, name)) == expected, "Frozen input changed: " + name)
    rubric = read(inp / "rubric.en.json"); packet = read(inp / "packet.json")
    require([c["id"] for c in rubric["categories"]] == ["collision", "topology", "motion"], "Expected the three BEV categories")
    questions = [q for c in rubric["categories"] for q in c["questions"]]
    ids = [q["id"] for q in questions]
    require(ids and len(ids) == len(set(ids)) and set(ids) == set(meta["selected_question_ids"]), "Fixed question set changed")
    require(rubric["question_policy"]["selected_question_ids"] == meta["selected_question_ids"]
            and rubric["question_policy"]["case_id"] == meta["case_id"], "Wrong fixed scene rubric")
    require(packet["case_id"] == meta["case_id"] and packet["binding"]["unit_id"] == meta["unit_id"], "Wrong candidate/scene binding")
    require(packet["metadata"]["window_s"] == [0, 8] and packet["metadata"]["entity_frame_t"] == 0
            and packet["image"]["base_t"] == 0 and packet["image"]["image"] == "map"
            and 0 < packet["metadata"]["last_sample_s"] <= 8, "Expected first-frame BEV with only 0-8s trajectories")
    require(packet["image"]["path"] == "map.png" and packet["image"]["sha256"] == files["map.png"], "Wrong map image")
    require({f["path"] for f in packet["files"]} == set(files) - required
            and len({f["file"] for f in packet["files"]}) == len(packet["files"]), "Wrong BPY catalog")
    for f in packet["files"]:
        require(f["sha256"] == files[f["path"]] and f["file"].endswith(".py"), "Wrong BPY identity")
    bound = deepcopy(packet)
    bound["image"]["path"] = str(inp / "map.png")
    for f in bound["files"]:
        f["path"] = str(inside(inp, f["path"]))
    return meta, rubric, bound


def context(inp):
    meta, rubric, packet = inputs(inp)
    allowed = grading_verdicts(meta.get("grading_contract"), meta["files"]["scoring_prompt.en.md"])
    legend = deepcopy(packet["metadata"])
    legend["coordinate_legend"]["description"] = "First-frame camera ground origin; +x right, +y first-frame forward; metres."
    return {"unit_id": meta["unit_id"], "input_fingerprint": digest(meta),
            "task": "Score each supplied BEV question exactly once. Allowed verdicts: " + ", ".join(allowed) + ".",
            "allowed_verdicts": list(allowed),
            "image": {"id": "map", "path": packet["image"]["path"], "description": "First-frame entities with complete 0-8s trajectories."},
            "image_legend": legend, "rubric": rubric, "bpy_catalog": engine().public_catalog(packet),
            "calculation_tool": {"operation": "request_bpy / calculate", "requires_returned_bpy_citations": True,
                                 "program_result_variable": "result", "source_execution": False},
            "bpy_round_limit": POLICY["max_bpy_rounds"]}


def ledger(out, fingerprint):
    path = Path(out) / "evidence/queries.json"
    value = read(path) if path.exists() else {"input_fingerprint": fingerprint, "rounds": []}
    require(value["input_fingerprint"] == fingerprint and len(value["rounds"]) <= POLICY["max_bpy_rounds"], "Wrong evidence ledger")
    return value


def tools_state(record, out):
    served, calculations = [], []
    for row in record["rounds"]:
        served.extend(row["served"])
        calculations.extend({**c, "path": str(inside(out, c["path"]))} for c in row["calculations"])
    return served, calculations


def numeric_equivalent(expected, actual):
    """Permit only roundoff in calculation results, never categorical decisions."""
    if type(expected) is not type(actual):
        return False
    if isinstance(expected, dict):
        return expected.keys() == actual.keys() and all(numeric_equivalent(expected[k], actual[k]) for k in expected)
    if isinstance(expected, list):
        return len(expected) == len(actual) and all(numeric_equivalent(a, b) for a, b in zip(expected, actual))
    if type(expected) is float:
        return math.isfinite(expected) and math.isfinite(actual) and math.isclose(expected, actual, rel_tol=1e-12, abs_tol=1e-12)
    return expected == actual


def calculation_equivalent(expected, actual):
    # IDs, source hashes, method, requested time range, status and error stay exact.
    return (isinstance(expected, dict) and isinstance(actual, dict) and expected.keys() == actual.keys()
            and {k: v for k, v in expected.items() if k != "result"} == {k: v for k, v in actual.items() if k != "result"}
            and numeric_equivalent(expected.get("result"), actual.get("result")))


def response_equivalent(expected, actual):
    if (not isinstance(actual, dict) or expected.keys() != actual.keys()
            or {k: v for k, v in expected.items() if k != "results"} != {k: v for k, v in actual.items() if k != "results"}
            or len(expected["results"]) != len(actual["results"])):
        return False
    for a, b in zip(expected["results"], actual["results"]):
        if "calculation" not in a:
            if a != b: return False
        elif (not isinstance(b, dict) or a.keys() != b.keys()
              or {k: v for k, v in a.items() if k != "calculation"} != {k: v for k, v in b.items() if k != "calculation"}
              or not calculation_equivalent(a["calculation"], b["calculation"])):
            return False
    return True


def query(inp, out, request):
    meta, _, packet = inputs(inp)
    require(set(request) == {"action", "requests"} and request["action"] == "request_bpy", "Expected the prompt's request_bpy JSON")
    out = Path(out).resolve(); out.mkdir(parents=True, exist_ok=True)
    with (out / ".query.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = ledger(out, digest(meta))
        for row in record["rounds"]:
            if row["request"] == request:
                return row["response"]
        require(len(record["rounds"]) < POLICY["max_bpy_rounds"], "All three BPY/calculation query rounds are used")
        served, _ = tools_state(record, out); computations = []
        response, accessed = engine().code_clues(request["requests"], packet, POLICY, language="en",
            calculation_context={"served": served, "records": computations, "output": out / "calculations"})
        portable = [{**c, "path": str(Path(c["path"]).relative_to(out))} for c in computations]
        record["rounds"].append({"request": request, "response": response, "served": accessed, "calculations": portable})
        write(out / "evidence/queries.json", record)
        return response


def verify_evidence(packet, record, out):
    """Reproduce delivered source snippets and calculations from frozen inputs."""
    served, verified = [], []
    with tempfile.TemporaryDirectory(prefix="bev-query-check-") as temporary:
        for row in record["rounds"]:
            computations = []
            response, accessed = engine().code_clues(row["request"]["requests"], packet, POLICY, language="en",
                calculation_context={"served": served, "records": computations, "output": Path(temporary)})
            require(response_equivalent(response, row["response"]) and accessed == row["served"], "Delivered BPY/calculation evidence does not reproduce")
            require(len(computations) == len(row["calculations"]), "Missing calculation receipt")
            for expected, actual in zip(computations, row["calculations"]):
                actual_path = inside(out, actual["path"])
                require({k: v for k, v in expected.items() if k not in {"path", "sha256"}} == {k: v for k, v in actual.items() if k not in {"path", "sha256"}}
                        and sha(actual_path) == actual["sha256"] and calculation_equivalent(read(expected["path"]), read(actual_path)), "Forged or stale numeric calculation")
                verified.append({**actual, "path": str(actual_path)})
            served.extend(accessed)
    return served, verified


def summarize(answer, rubric):
    counts = {key: 0 for key in ("pass", "fail", "unassessable", "not_applicable")}
    counts.update(Counter(row["verdict"] for row in answer["checks"]))
    judged = counts["pass"] + counts["fail"]
    categories = [category for category in engine().aggregate(answer, rubric) if category["questions"]]
    return {"questions": len(answer["checks"]), "counts": counts,
            "pass_rate": counts["pass"] / judged if judged else None,
            "categories": categories}


def validate(inp, out, *, finalize=False):
    out = Path(out).resolve()
    meta, rubric, packet = inputs(inp)
    record = ledger(out, digest(meta))
    served, calculations = verify_evidence(packet, record, out)
    answer = read(out / "score.json")
    require(set(answer) == {"action", "checks"} and answer["action"] == "final", "Save the prompt's final JSON in score.json")
    require(all(isinstance(r, dict) for r in answer["checks"]), "Malformed checks")
    allowed = grading_verdicts(meta.get("grading_contract"), meta["files"]["scoring_prompt.en.md"])
    require(all(row.get("verdict") in allowed for row in answer["checks"]),
            "Allowed question verdicts: " + ", ".join(allowed) + "; determine the verdict from evidence")
    engine().validate_score(answer, rubric, packet, served, len(record["rounds"]), calculations=calculations,
                            require_collision_calculation=True)
    judge = {**DEFAULT_JUDGE, **(meta.get("judge") or {})}
    result = {"schema": RESULT_SCHEMA, "task_type": meta["task_type"],
              "unit_id": meta["unit_id"], "case_id": meta["case_id"],
              "input_fingerprint": digest(meta), "rubric_sha256": meta["files"]["rubric.en.json"],
              "prompt_sha256": meta["files"]["scoring_prompt.en.md"], "requested_agent": judge["agent"],
              "requested_model": judge["model"], "requested_reasoning_effort": judge["reasoning_effort"], "answer": answer,
              "summary": summarize(answer, rubric), "bpy_rounds": len(record["rounds"]),
              "successful_calculations": sum(c["status"] == "complete" for c in calculations),
              "grading_contract": meta["grading_contract"]}
    if finalize:
        write(out / "result.json", result)
        lines = [f"# {meta['task_type'].split('_')[0].upper()} BEV score: {meta['case_id']}", "", "The fixed scene question list is unchanged.", "",
                 f"Counts: {json.dumps(result['summary']['counts'])}", ""]
        for row in answer["checks"]:
            lines += [f"- {row['id']}: {row['verdict']} -- {row['reason']}"]
        (out / "report.md").write_text("\n".join(lines) + "\n")
    else:
        require(read(out / "result.json") == result and (out / "report.md").is_file(),
                "Final result differs from the verified answer")
    report = {"valid": True, "unit_id": meta["unit_id"], "input_fingerprint": digest(meta),
              "questions": result["summary"]["questions"], "candidate_quality_is_not_delivery_success": True,
              "result_sha256": sha(out / "result.json"), "query_rounds": len(record["rounds"]),
              "successful_calculations": result["successful_calculations"], "model_calls_by_verifier": 0}
    write(out / "validation.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("context", "query", "finalize", "validate", "check-inputs"))
    parser.add_argument("--input", type=Path, default=Path("/workspace/input"))
    parser.add_argument("--output", type=Path, default=Path("/workspace/output"))
    parser.add_argument("--request", type=Path)
    args = parser.parse_args(argv)
    if args.command == "context": result = context(args.input)
    elif args.command == "query":
        if not args.request: parser.error("query requires --request with the request_bpy JSON")
        result = query(args.input, args.output, read(args.request))
    elif args.command == "check-inputs": result = {"valid": True, "input_fingerprint": digest(inputs(args.input)[0])}
    else: result = validate(args.input, args.output, finalize=args.command == "finalize")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
