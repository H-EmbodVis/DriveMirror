"""IT2C fidelity judge contract: frozen inputs, bank structure and checkpoint arithmetic.

Port of the contract used to produce the reported IT2C fidelity scores. It defines the judge input
file set, the bank checks (every IT2C checkpoint inherits its parent's ``primary_group`` and keeps
its ``input_basis``), the ``scoring_bank`` / ``subset_bank`` projections and the ``summarize`` /
``fuse`` arithmetic (a rubric passes iff all its checkpoints pass). No model or network calls;
standard library only, so it can run inside the judge container.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import uuid

BASIC = {f"B{i:02d}" for i in range(1, 9)}
# D4 is accepted for one IT2C rubric (counted as Dynamic); see data/banks/fidelity/README.md.
GROUPS = BASIC | {f"S{i}" for i in range(1, 7)} | {f"D{i}" for i in range(1, 5)}
FINAL_STATES = {"pass", "fail", "unscored"}
CODE_REASONS = {
    "camera_intrinsics", "camera_extrinsics", "world_coordinates_or_scale",
    "frame_or_time_configuration", "ego_trajectory_binding", "nonvisible_basic_parameter",
}
INPUT_SCHEMA = "drivemirror-it2c-score-input/1"
SCORE_SCHEMA = "drivemirror-it2c-checkpoint-scores/1"
CONTINUATION_SCHEMA = "drivemirror-it2c-score-continuation/1"


def schema_ok(value, expected):
    """True when a document carries the expected schema string."""
    return value == expected
BASE_FILES = {
    "first_frame.png", "description.md", "camera_calibration.json", "ego_trajectory.json",
    "task_instructions.md", "render_requirements.json", "rubrics.json", "candidate.mp4",
}
TEXT_INPUTS = {"description.md", "task_instructions.md"}
JSON_INPUTS = {"camera_calibration.json", "ego_trajectory.json", "render_requirements.json"}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex[:12] + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def text(value):
    return isinstance(value, str) and bool(value.strip())


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def inside(directory, name):
    if not text(name) or Path(name).is_absolute() or ".." in Path(name).parts or "\\" in name:
        raise ValueError("Expected a safe relative file path")
    directory = Path(directory).resolve()
    path = directory / name
    if path.is_symlink() or not path.resolve().is_relative_to(directory) or not path.is_file():
        raise ValueError("File is missing or escapes its bound directory: " + name)
    return path


def tree(bank):
    """Index a frozen bank. IT2C checkpoints inherit primary_group; no V2C size cap is added."""
    if not isinstance(bank, dict) or not text(bank.get("case_id")):
        raise ValueError("Bank must identify its scene")
    if not isinstance(bank.get("rubrics"), list) or not bank["rubrics"]:
        raise ValueError("Empty rubric bank")
    parents, points, owners = {}, {}, {}
    for parent in bank["rubrics"]:
        rid = parent.get("id")
        if not text(rid) or rid in parents or not text(parent.get("title")):
            raise ValueError("Duplicate or invalid rubric")
        if parent.get("primary_group") not in GROUPS or not parent.get("checkpoints"):
            raise ValueError("Rubric must have a known group and children")
        parents[rid] = parent
        for cp in parent["checkpoints"]:
            cid, window = cp.get("id"), cp.get("time_scope")
            if not text(cid) or cid in points or not text(cp.get("criterion")):
                raise ValueError("Duplicate or invalid checkpoint")
            if not isinstance(cp.get("input_basis"), str):
                raise ValueError("Checkpoint must retain its input_basis")
            if not isinstance(window, dict) or any(not number(window.get(k)) for k in ("start_s", "end_s")):
                raise ValueError("Invalid checkpoint time scope")
            if not 0 <= window["start_s"] <= window["end_s"]:
                raise ValueError("Invalid checkpoint time ordering")
            points[cid], owners[cid] = cp, rid
    if set(points) & set(parents):
        raise ValueError("Rubric and checkpoint IDs overlap")
    return parents, points, owners


def group(bank, checkpoint_id):
    parents, _, owners = tree(bank)
    return parents[owners[checkpoint_id]]["primary_group"]


def scoring_bank(bank):
    """Keep the supplied grading text and input_basis, excluding author history."""
    tree(bank)
    return {"case_id": bank["case_id"], "rubrics": [{
        "id": r["id"], "title": r["title"], "primary_group": r["primary_group"],
        "checkpoints": [{k: deepcopy(c[k]) for k in ("id", "criterion", "time_scope", "input_basis")}
                        for c in r["checkpoints"]],
    } for r in bank["rubrics"]]}


def subset_bank(bank, ids):
    selected = set(ids)
    _, points, _ = tree(bank)
    if not selected or len(selected) != len(ids) or not selected <= points.keys():
        raise ValueError("Unknown, empty or duplicate Basic subset")
    if any(group(bank, cid) not in BASIC for cid in selected):
        raise ValueError("Static/Dynamic cannot enter the code phase")
    result = deepcopy(bank)
    result["rubrics"] = [{**deepcopy(r), "checkpoints": [deepcopy(c) for c in r["checkpoints"] if c["id"] in selected]}
                         for r in bank["rubrics"] if any(c["id"] in selected for c in r["checkpoints"])]
    return result


def validate_code_request(row):
    why = row.get("visual_insufficiency", {})
    if not isinstance(why, dict) or (why.get("kind") not in CODE_REASONS
            or not text(why.get("why_video_cannot_decide"))
            or not text(why.get("parameter_or_fact_to_check"))
            or why.get("more_video_would_resolve") is not False):
        raise ValueError(str(row.get("checkpoint_id")) + ": explain the fundamentally nonvisual Basic fact")


def check_trajectory(value, case_id):
    if not isinstance(value, dict) or value.get("case_id") != case_id:
        raise ValueError("Input ego trajectory has the wrong scene identity")
    times, matrices = value.get("times_seconds"), value.get("ego_matrix_world")
    if not isinstance(times, list) or len(times) < 2 or not isinstance(matrices, list) or len(times) != len(matrices):
        raise ValueError("Input ego trajectory needs matching times and poses")
    if any(not number(t) for t in times) or times[0] != 0 or any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError("Input ego trajectory needs a strictly increasing clock starting at zero")
    for matrix in matrices:
        if (not isinstance(matrix, list) or len(matrix) != 4
                or any(not isinstance(row, list) or len(row) != 4 or any(not number(x) for x in row) for row in matrix)):
            raise ValueError("Input ego poses must be finite 4x4 matrices")


def check_inputs(input_dir):
    inp = Path(input_dir).resolve()
    meta = read(inp / "inputs.json")
    if not schema_ok(meta.get("schema"), INPUT_SCHEMA) or meta.get("stage") not in ("visual", "basic_code"):
        raise ValueError("Not an IT2C scoring input")
    allowed_meta = {"schema", "stage", "pair_id", "case_id", "candidate_id", "full_scoring_bank_sha256",
                    "file_sha256", "evidence_policy", "visual_score_sha256", "continuation_sha256"}
    if set(meta) - allowed_meta:
        raise ValueError("Unexpected scoring metadata; generation identities/history stay on the host")
    files = meta.get("file_sha256", {})
    allowed = set(BASE_FILES)
    if meta.get("continuation_sha256"):
        allowed.add("continuation.json")
        if files.get("continuation.json") != meta["continuation_sha256"]:
            raise ValueError("Continuation is not bound to the frozen assignment")
    pending = None
    if meta["stage"] == "basic_code":
        allowed |= {"code_manifest.json", "visual_pending.json"}
        code = read(inp / "code_manifest.json")
        code_rows = code.get("files", [])
        names = [f["path"] for f in code_rows]
        if len(names) != len(set(names)) or code.get("entry") not in names:
            raise ValueError("Missing or duplicate candidate source entry")
        for row in code_rows:
            name = row["path"]
            if not name.startswith("source_code/") or not name.endswith(".py") or row.get("sha256") != files.get(name):
                raise ValueError("Code bundle must contain only bound candidate Python")
        allowed |= set(names)
        pending = read(inp / "visual_pending.json")
    actual = {str(p.relative_to(inp)) for p in inp.rglob("*") if p.is_file()}
    if set(files) != allowed or actual != allowed | {"inputs.json"}:
        raise ValueError("Unexpected or missing input files (reference video and visual-phase code are forbidden)")
    for name, digest in files.items():
        if sha(inside(inp, name)) != digest:
            raise ValueError("Frozen input changed: " + name)
    bank = read(inp / "rubrics.json")
    _, points, _ = tree(bank)
    if bank["case_id"] != meta.get("case_id") or bank != scoring_bank(bank):
        raise ValueError("Unexpected criterion metadata or scene identity")
    if meta["stage"] == "visual" and files["rubrics.json"] != meta.get("full_scoring_bank_sha256"):
        raise ValueError("Visual task must contain the entire frozen scoring bank")
    if meta.get("continuation_sha256"):
        continuation = read(inp / "continuation.json")
        locked = continuation.get("locked_rows", [])
        if (not schema_ok(continuation.get("schema"), CONTINUATION_SCHEMA)
                or any(continuation.get(k) != meta[k] for k in ("pair_id", "case_id", "stage"))
                or not isinstance(locked, list) or len({r.get("checkpoint_id") for r in locked}) != len(locked)
                or not {r.get("checkpoint_id") for r in locked} <= points.keys()
                or not text(continuation.get("source_job_id")) or not text(continuation.get("source_input_fingerprint"))):
            raise ValueError("Invalid technical continuation or checkpoint ownership")
    if pending is not None:
        if any(group(bank, cid) not in BASIC for cid in points):
            raise ValueError("Code-assisted input contains Static/Dynamic")
        requests = pending.get("requests", [])
        if (pending.get("pair_id") != meta["pair_id"] or pending.get("case_id") != meta["case_id"]
                or len(requests) != len(points) or {r.get("checkpoint_id") for r in requests} != set(points)
                or set(pending.get("checkpoint_ids", [])) != set(points)
                or pending.get("visual_score_sha256") != meta.get("visual_score_sha256")):
            raise ValueError("Basic input is not bound to its original visual requests")
        for row in requests:
            if row.get("verdict") != "needs_code":
                raise ValueError("Only explicit visual needs_code requests may be supplemented")
            validate_code_request(row)
    check_trajectory(read(inp / "ego_trajectory.json"), meta["case_id"])
    if not isinstance(read(inp / "camera_calibration.json"), dict):
        raise ValueError("Invalid input calibration")
    return meta, bank, pending


def counts(values):
    values = list(values)
    if any(v not in FINAL_STATES for v in values):
        raise ValueError("Unknown final verdict")
    result = {key: values.count(key) for key in ("pass", "fail", "unscored")}
    result.update(total=len(values), evaluated=result["pass"] + result["fail"])
    total = result["total"]
    result["coverage"] = result["evaluated"] / total if total else None
    result["pass_fraction_of_all"] = result["pass"] / total if total else None
    result["pass_rate"] = result["pass"] / total if total and not result["unscored"] else None
    return result


def summarize(bank, verdicts):
    parents, points, _ = tree(bank)
    if set(verdicts) != set(points):
        raise ValueError("Every frozen checkpoint is required for aggregation")
    normalized = {cid: "unscored" if v == "needs_code" else v for cid, v in verdicts.items()}
    rubric_rows = []
    for rid, parent in parents.items():
        child = [normalized[c["id"]] for c in parent["checkpoints"]]
        verdict = "pass" if all(v == "pass" for v in child) else "fail" if "fail" in child else "unscored"
        rubric_rows.append({"rubric_id": rid, "verdict": verdict, "checkpoint_ids": [c["id"] for c in parent["checkpoints"]]})
    cp, rub = counts(normalized.values()), counts(r["verdict"] for r in rubric_rows)
    complete = cp["unscored"] == 0
    if not complete:
        rub["pass_rate"] = None
    dimensions = {label: counts(normalized[cid] for cid in points if group(bank, cid).startswith(prefix))
                  for label, prefix in (("basic", "B"), ("static", "S"), ("dynamic", "D"))}
    return {"complete": complete, "checkpoint": cp, "rubric": rub, "rubric_scores": rubric_rows,
            "checkpoint_by_dimension": dimensions, "aggregation": "fixed denominator; each parent is the AND of its children"}


def fuse(bank, visual_rows, basic_rows=None):
    _, points, owners = tree(bank)
    def unique(rows):
        result = {r["checkpoint_id"]: r for r in rows}
        if len(result) != len(rows):
            raise ValueError("Duplicate checkpoint scores")
        return result
    visual = unique(visual_rows)
    if set(visual) != set(points):
        raise ValueError("Visual results must cover the frozen bank")
    pending = {cid for cid, row in visual.items() if row["verdict"] == "needs_code"}
    for cid in pending:
        if group(bank, cid) not in BASIC:
            raise ValueError("Static/Dynamic cannot request code")
        validate_code_request(visual[cid])
    basic = unique(basic_rows or [])
    if basic_rows is not None and set(basic) != pending:
        raise ValueError("Basic results must cover only and all requested IDs")
    final = []
    for cid, original in visual.items():
        row = deepcopy(basic.get(cid, original))
        if row.get("rubric_id") != owners[cid] or (cid in basic and row.get("verdict") not in FINAL_STATES):
            raise ValueError("Supplement changes a parent or lacks a final verdict")
        row["phase"] = "basic_code" if cid in basic else "visual"
        if row["verdict"] == "needs_code":
            row.update(visual_verdict="needs_code", verdict="unscored",
                       unscored_reason="Awaiting the separately validated Basic source supplement.")
        final.append(row)
    return {"checkpoint_scores": final, "pending_basic_ids": sorted(pending - basic.keys()),
            "summary": summarize(bank, {r["checkpoint_id"]: r["verdict"] for r in final})}
