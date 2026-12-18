"""IT2C fidelity judge runtime: evidence CLI and delivery validator.

Runs inside the judge container (``python3 -m drivemirror.eval.fidelity.runtime_it2c <action>``)
and on the host. Port of the runtime used to produce the reported IT2C fidelity scores. Actions:
``overview``, ``frames``, ``crop``, ``sheet``, ``packet``, ``quote`` (exact citations of the text and
JSON inputs), ``validate`` (Harbor verifier; writes validation.json and stage_result.json),
``verify`` and ``partial-verify``. No model or network calls.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess

from .contract import (
    BASIC, FINAL_STATES, JSON_INPUTS, SCORE_SCHEMA, TEXT_INPUTS, canonical_sha,
    check_inputs, group, inside, read, schema_ok, sha, summarize, text, tree, validate_code_request, write,
)
from .media import contact_sheet, crop_frame, extract_frames, overview, verify_evidence

VALIDATION_SCHEMA = "drivemirror-it2c-score-validation/1"
STAGE_SCHEMA = "drivemirror-it2c-score-stage/1"


def json_pointer(value, pointer):
    if not isinstance(pointer, str) or (pointer and not pointer.startswith("/")):
        raise ValueError("Use an RFC 6901 JSON pointer")
    for token in pointer.split("/")[1:] if pointer else []:
        if re.search(r"~(?![01])", token):
            raise ValueError("Invalid JSON pointer escape")
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", token):
                raise ValueError("JSON array pointer requires a nonnegative canonical index")
            value = value[int(token)]
        else:
            value = value[token]
    return value


def input_citation(input_dir, path, *, start=None, end=None, find=None, pointer=None):
    inp = Path(input_dir)
    meta = read(inp / "inputs.json")
    if path not in TEXT_INPUTS | JSON_INPUTS:
        raise ValueError("Cite an actual supplied text/calibration/trajectory requirement")
    result = {"path": path, "sha256": meta["file_sha256"][path]}
    if path in TEXT_INPUTS:
        value = inside(inp, path).read_text(encoding="utf-8")
        if find is not None:
            start, end = value.index(find), value.index(find) + len(find)
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(value):
            raise ValueError("Choose a nonempty exact Unicode character span")
        result.update(start_char=start, end_char=end, quote=value[start:end])
    else:
        if pointer is None:
            raise ValueError("A JSON requirement citation needs --pointer")
        result.update(json_pointer=pointer, value=json_pointer(read(inside(inp, path)), pointer))
    return result


def _verify_input_citation(inp, meta, cite):
    if not isinstance(cite, dict) or cite.get("path") not in TEXT_INPUTS | JSON_INPUTS:
        raise ValueError("Unknown input evidence source")
    name = cite["path"]
    if cite.get("sha256") != meta["file_sha256"][name]:
        raise ValueError("Input citation has the wrong source hash")
    if name in TEXT_INPUTS:
        value = inside(inp, name).read_text(encoding="utf-8")
        start, end = cite.get("start_char"), cite.get("end_char")
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(value) or cite.get("quote") != value[start:end]:
            raise ValueError("Input text quote/character span does not match the actual submitted file")
    elif "value" not in cite or canonical_sha(json_pointer(read(inside(inp, name)), cite.get("json_pointer"))) != canonical_sha(cite["value"]):
        raise ValueError("Input JSON citation differs from the supplied parameter/pose")


def validate_artifacts(input_dir, output_dir, *, partial=False):
    inp, out = Path(input_dir).resolve(), Path(output_dir).resolve()
    report = {"schema": VALIDATION_SCHEMA, "valid": False, "errors": [],
              "scope": "Frozen inputs, isolated modalities, exact coverage and real pixel/text/code citations. Semantic verdicts are authored by the scoring agent."}
    if partial:
        report["partial_only"] = True
    try:
        if inp == out or inp.is_relative_to(out) or out.is_relative_to(inp):
            raise ValueError("Input/output overlap")
        meta, bank, pending = check_inputs(inp)
        _, points, owners = tree(bank)
        stage = meta["stage"]
        report.update(stage=stage, case_id=meta["case_id"], pair_id=meta["pair_id"], input_fingerprint=canonical_sha(meta))
        document = read(out / "checkpoint_scores.json")
        if (not schema_ok(document.get("schema"), SCORE_SCHEMA) or any(document.get(k) != meta[k] for k in ("stage", "case_id", "pair_id"))
                or document.get("input_fingerprint") != canonical_sha(meta)):
            raise ValueError("Score schema, assignment or frozen-input fingerprint differs")
        rows = document.get("checkpoint_scores")
        if (not isinstance(rows, list) or not rows or any(not isinstance(r, dict) for r in rows)
                or len({r.get("checkpoint_id") for r in rows}) != len(rows)
                or not {r.get("checkpoint_id") for r in rows} <= points.keys()
                or (not partial and (len(rows) != len(points) or {r.get("checkpoint_id") for r in rows} != set(points)))):
            raise ValueError("Every assigned checkpoint must appear exactly once")
        frames, sheets = verify_evidence(inp, out)
        code_files = {f["path"]: f for f in read(inp / "code_manifest.json")["files"]} if pending else {}
        continuation = read(inp / "continuation.json") if meta.get("continuation_sha256") else {}
        locked = {r["checkpoint_id"]: r for r in continuation.get("locked_rows", [])}
        for eid, original in continuation.get("locked_frames", {}).items():
            if frames.get(eid) != original:
                raise ValueError("Continuation changed validated visual evidence: " + eid)

        def validate_row(row):
            cid, verdict = row["checkpoint_id"], row.get("verdict")
            if cid in locked and row != locked[cid]:
                raise ValueError(cid + ": continuation changed a validated checkpoint decision")
            cp, dimension = points[cid], group(bank, cid)
            allowed = FINAL_STATES | ({"needs_code"} if stage == "visual" and dimension in BASIC else set())
            if verdict not in allowed or row.get("rubric_id") != owners[cid]:
                raise ValueError(cid + ": invalid verdict or parent")
            if any(not text(row.get(k)) for k in ("input_observation", "candidate_observation", "reason")):
                raise ValueError(cid + ": explain the input requirement, visible candidate and decision")
            ids, citations = row.get("evidence_ids"), row.get("input_evidence", [])
            if not isinstance(ids, list) or not ids or len(ids) != len(set(ids)) or not set(ids) <= frames.keys():
                raise ValueError(cid + ": cite distinct existing visual evidence IDs")
            cited = [frames[eid] for eid in ids]
            candidates = [f for f in cited if f["source_kind"] == "candidate"]
            if not candidates:
                raise ValueError(cid + ": actual candidate video evidence is required")
            if not isinstance(citations, list):
                raise ValueError(cid + ": input_evidence must be a list")
            for cite in citations:
                _verify_input_citation(inp, meta, cite)
            if not citations and not any(f["source_kind"] == "reference_image" for f in cited):
                raise ValueError(cid + ": cite the supplied image or exact input text/parameter requirement")
            window = cp["time_scope"]
            if not any(window["start_s"] - .12 <= f["time_s"] <= window["end_s"] + .12 for f in candidates):
                if not text(row.get("time_alignment_note")):
                    raise ValueError(cid + ": candidate evidence falls outside the assigned time scope")
            if dimension == "B01" and (not any(f["source_kind"] == "reference_image" for f in cited)
                                       or not any(f["frame_index"] == 0 for f in candidates)):
                raise ValueError(cid + ": opening appearance needs the input image and candidate frame zero")
            sheet_ids = row.get("evidence_sheet_ids", [])
            if not isinstance(sheet_ids, list) or len(sheet_ids) != len(set(sheet_ids)):
                raise ValueError(cid + ": invalid sheet citations")
            for sid in sheet_ids:
                if sid not in sheets or not set(ids) & set(sheets[sid]["evidence_ids"]):
                    raise ValueError(cid + ": sheet is unknown or unrelated to the cited pixels")
            code = row.get("code_evidence", [])
            if stage == "visual":
                if row.get("basis") != "visual" or code:
                    raise ValueError(cid + ": visual scores cannot use candidate code")
            else:
                if row.get("basis") != "visual_plus_code" or not isinstance(code, list):
                    raise ValueError(cid + ": invalid Basic code-assistance basis")
                if verdict in ("pass", "fail") and not code:
                    raise ValueError(cid + ": a decisive supplement needs candidate source citations")
                for cite in code:
                    name = cite.get("path")
                    if name not in code_files or cite.get("sha256") != meta["file_sha256"][name]:
                        raise ValueError(cid + ": source citation lies outside the selected delivery")
                    lines = inside(inp, name).read_text(encoding="utf-8").splitlines()
                    start, end = cite.get("start_line"), cite.get("end_line")
                    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines):
                        raise ValueError(cid + ": invalid source line numbers")
                    if cite.get("quote") != "\n".join(lines[start - 1:end]) or not text(cite.get("active_path_reason")):
                        raise ValueError(cid + ": quote exact entire source lines and explain their active construction path")
            if verdict == "needs_code":
                validate_code_request(row)
            if verdict == "unscored" and not text(row.get("unscored_reason")):
                raise ValueError(cid + ": explain why a defensible binary decision is unavailable")
        valid_rows = []
        for row in rows:
            try:
                validate_row(row)
                valid_rows.append(row)
            except (ValueError, TypeError, KeyError, IndexError, AttributeError) as error:
                if not partial:
                    raise
                report.setdefault("row_errors", []).append({"checkpoint_id": row.get("checkpoint_id"), "error": str(error)})
        report.update(valid=bool(valid_rows), rows=len(valid_rows), binary_scored=sum(r["verdict"] in ("pass", "fail") for r in valid_rows),
                      needs_code=sum(r["verdict"] == "needs_code" for r in valid_rows), unscored=sum(r["verdict"] == "unscored" for r in valid_rows))
        if partial:
            report["validated_rows"] = valid_rows
            report["missing_checkpoint_ids"] = sorted(set(points) - {r["checkpoint_id"] for r in valid_rows})
        elif stage == "visual":
            report["summary"] = summarize(bank, {r["checkpoint_id"]: r["verdict"] for r in rows})
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, UnicodeError, subprocess.SubprocessError) as error:
        report["errors"].append(f"{type(error).__name__}: {error}")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m drivemirror.eval.fidelity.runtime_it2c", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("overview", "frames", "crop", "sheet", "packet", "quote", "validate", "verify", "partial-verify"))
    parser.add_argument("--input-dir", type=Path, default=Path("/workspace/input"))
    parser.add_argument("--output-dir", type=Path, default=Path("/workspace/output"))
    parser.add_argument("--count", type=int, default=12)
    parser.add_argument("--times", type=float, nargs="+")
    parser.add_argument("--start", type=float)
    parser.add_argument("--end", type=float)
    parser.add_argument("--source", choices=("both", "reference_image", "candidate"), default="both")
    parser.add_argument("--checkpoint")
    parser.add_argument("--id")
    parser.add_argument("--ids", nargs="+")
    parser.add_argument("--box", type=int, nargs=4)
    parser.add_argument("--path")
    parser.add_argument("--find")
    parser.add_argument("--start-char", type=int)
    parser.add_argument("--end-char", type=int)
    parser.add_argument("--pointer")
    args = parser.parse_args(argv)
    if args.action == "overview":
        value = overview(args.input_dir, args.output_dir, count=args.count, start=args.start, end=args.end, times=args.times)
    elif args.action == "frames":
        value = extract_frames(args.input_dir, args.output_dir, count=args.count, times=args.times, source=args.source)
        if len(value["requested_ids"]) > 6:
            value = {**contact_sheet(args.output_dir, value["requested_ids"]), "requested_ids": value["requested_ids"]}
    elif args.action == "crop":
        value = crop_frame(args.output_dir, args.id, args.box)
    elif args.action == "sheet":
        value = contact_sheet(args.output_dir, args.ids)
    elif args.action == "quote":
        value = input_citation(args.input_dir, args.path, start=args.start_char, end=args.end_char, find=args.find, pointer=args.pointer)
    elif args.action == "packet":
        meta, bank, _ = check_inputs(args.input_dir)
        _, points, owners = tree(bank)
        value = {"pair_id": meta["pair_id"], "case_id": meta["case_id"], "stage": meta["stage"],
                 "input_fingerprint": canonical_sha(meta), "input_hashes": meta["file_sha256"]}
        if args.checkpoint:
            cp = points[args.checkpoint]
            value.update(checkpoint=cp, rubric_id=owners[args.checkpoint], group=group(bank, args.checkpoint))
    else:
        value = validate_artifacts(args.input_dir, args.output_dir, partial=args.action == "partial-verify")
        if args.action == "validate":
            write(args.output_dir / "validation.json", value)
            if value["valid"]:
                write(args.output_dir / "stage_result.json", {"schema": STAGE_SCHEMA,
                    "pair_id": value["pair_id"], "case_id": value["case_id"], "stage": value["stage"],
                    "input_fingerprint": value["input_fingerprint"], "scores_sha256": sha(args.output_dir / "checkpoint_scores.json"),
                    "delivery_valid": True, "scoring_complete": value["needs_code"] == value["unscored"] == 0})
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0 if value["valid"] else 1
    print(json.dumps(value, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
