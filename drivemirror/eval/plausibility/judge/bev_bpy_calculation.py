"""Execute bounded numeric calculations derived from already-read candidate BPY.

Candidate source is never imported or executed. The assessor supplies a small
arithmetic program, its source citations, and a time interval. The worker has no
file/network API and receives no model credentials. Numeric output is evidence,
not an automatic traffic-rule or collision verdict.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys

VERSION = "bpy-numeric-calculation/1"
MAX_PROGRAM_CHARS = 24000
MAX_RESULT_CHARS = 40000
SAFE_ATTRIBUTES = {
    "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sqrt", "hypot",
    "pi", "tau", "e", "radians", "degrees", "floor", "ceil", "fabs", "fmod",
    "exp", "log", "log10", "isfinite", "isclose", "copysign", "dist", "prod",
    "append", "extend", "items", "keys", "values", "get", "copy", "index", "count", "sort", "update",
    "pop", "remove", "clear", "reverse", "setdefault", "add", "discard", "union", "intersection", "difference",
    "lower", "upper", "startswith", "endswith", "split", "strip", "join",
}
SAFE_ATTRIBUTES.update(name for name in dir(math) if not name.startswith("_"))
SAFE_NODES = {
    "Module", "Expr", "Assign", "AugAssign", "AnnAssign", "Name", "Load", "Store",
    "Constant", "List", "Tuple", "Dict", "Set", "Subscript", "Slice", "Attribute",
    "BinOp", "UnaryOp", "BoolOp", "Compare", "IfExp", "Call", "keyword",
    "FunctionDef", "arguments", "arg", "Return", "For", "While", "If", "Break", "Continue", "Pass", "Starred",
    "ListComp", "DictComp", "SetComp", "GeneratorExp", "comprehension", "Lambda",
    "Add", "Sub", "Mult", "Div", "FloorDiv", "Mod", "Pow", "USub", "UAdd", "Not",
    "BitAnd", "BitOr", "BitXor", "LShift", "RShift", "Invert",
    "And", "Or", "Eq", "NotEq", "Lt", "LtE", "Gt", "GtE", "In", "NotIn", "Is", "IsNot",
}


def validate_program(code):
    if not isinstance(code, str) or not code.strip() or len(code) > MAX_PROGRAM_CHARS:
        raise ValueError("Provide a numeric program of at most 24000 characters assigning JSON-compatible output to result")
    tree = ast.parse(code)
    nodes = list(ast.walk(tree))
    if len(nodes) > 20000:
        raise ValueError("Numeric program is too large")
    for node in nodes:
        if type(node).__name__ not in SAFE_NODES:
            raise ValueError("Unsupported numeric-program syntax: " + type(node).__name__)
        if isinstance(node, (ast.Name, ast.arg)) and (getattr(node, "id", getattr(node, "arg", "")).startswith("__")
                or getattr(node, "id", "") in {"open", "eval", "exec", "compile", "globals", "locals", "getattr", "setattr", "vars", "dir", "input", "help", "exit", "quit"}):
            raise ValueError("Only numeric helpers and local variables are available")
        if isinstance(node, ast.Attribute) and node.attr not in SAFE_ATTRIBUTES:
            raise ValueError("Unsupported numeric attribute: " + node.attr)
        if isinstance(node, ast.FunctionDef) and (node.decorator_list or node.name.startswith("__")):
            raise ValueError("Only plain numeric functions are supported")
    return tree


def box_relation(center_a, size_a, yaw_a, center_b, size_b, yaw_b):
    """Exact SAT for yaw-oriented *solid boxes*, not for arbitrary enclosed meshes."""
    values = [*center_a, *size_a, yaw_a, *center_b, *size_b, yaw_b]
    if any(not math.isfinite(float(v)) for v in values) or len(center_a) != 3 or len(center_b) != 3 or len(size_a) != 3 or len(size_b) != 3:
        raise ValueError("Box centers and sizes must be finite 3-vectors; yaw is in radians")
    if any(v <= 0 for v in [*size_a, *size_b]):
        raise ValueError("Box dimensions must be positive")
    axes_a = [(math.cos(yaw_a), math.sin(yaw_a)), (-math.sin(yaw_a), math.cos(yaw_a))]
    axes_b = [(math.cos(yaw_b), math.sin(yaw_b)), (-math.sin(yaw_b), math.cos(yaw_b))]
    delta = [center_b[i] - center_a[i] for i in range(3)]
    gaps = []
    for axis in axes_a + axes_b:
        radius_a = sum(size_a[i] / 2 * abs(sum(axis[j] * axes_a[i][j] for j in range(2))) for i in range(2))
        radius_b = sum(size_b[i] / 2 * abs(sum(axis[j] * axes_b[i][j] for j in range(2))) for i in range(2))
        gaps.append(abs(sum(delta[j] * axis[j] for j in range(2))) - radius_a - radius_b)
    gaps.append(abs(delta[2]) - (size_a[2] + size_b[2]) / 2)
    return {"axis_gaps_m": gaps, "max_axis_gap_m": max(gaps),
            "positive_volume_box_overlap": max(gaps) < -1e-9,
            "boxes_touch_or_overlap": max(gaps) <= 1e-9,
            "height_overlap_m": -gaps[-1],
            "interpretation": "Exact for the supplied solid boxes; enclosing boxes alone cannot establish contact of detailed meshes."}


def transform_point(matrix, point):
    if len(matrix) != 4 or any(len(row) != 4 for row in matrix) or len(point) != 3:
        raise ValueError("Use a 4x4 world transform and a 3D point")
    result = [sum(matrix[i][j] * point[j] for j in range(3)) + matrix[i][3] for i in range(4)]
    if abs(result[3]) < 1e-12:
        raise ValueError("Invalid homogeneous coordinate")
    return [result[i] / result[3] for i in range(3)]


def linear_keyframes(t, samples):
    """Interpolation helper only when the read BPY establishes linear interpolation."""
    samples = sorted(samples, key=lambda item: item[0])
    if not samples or any(a[0] == b[0] for a, b in zip(samples, samples[1:])):
        raise ValueError("Keyframe times must be distinct")
    if t <= samples[0][0]:
        return samples[0][1]
    if t >= samples[-1][0]:
        return samples[-1][1]
    for (left, a), (right, b) in zip(samples, samples[1:]):
        if left <= t <= right:
            f = (t - left) / (right - left)
            return [x + f * (y - x) for x, y in zip(a, b)] if isinstance(a, (list, tuple)) else a + f * (b - a)


def calculate(code):
    tree = validate_program(code)
    safe = {name: value for name, value in {
        "abs": abs, "min": min, "max": max, "sum": sum, "len": len, "range": range,
        "enumerate": enumerate, "zip": zip, "next": next, "iter": iter, "reversed": reversed,
        "ord": ord, "chr": chr, "map": map, "filter": filter, "isinstance": isinstance,
        "round": round, "float": float, "int": int,
        "str": str, "bool": bool, "list": list, "tuple": tuple, "dict": dict, "set": set,
        "any": any, "all": all, "sorted": sorted, "divmod": divmod, "pow": pow,
    }.items()}
    namespace = {"__builtins__": safe, "math": math, "box_relation": box_relation,
                 "transform_point": transform_point, "linear_keyframes": linear_keyframes}
    exec(compile(tree, "bpy_derived_calculation.py", "exec"), namespace)
    if "result" not in namespace:
        raise ValueError("Assign the calculation output to result")
    encoded = json.dumps(namespace["result"], ensure_ascii=False, allow_nan=False)
    if len(encoded) > MAX_RESULT_CHARS:
        raise ValueError("Numeric result exceeds 40000 characters; summarize extrema and relevant sampled times")
    return json.loads(encoded)


def execute(request, packet, served, output):
    from . import bev_adaptive as a
    citations = request.get("bpy_evidence", [])
    sources = {source["file"]: source for source in packet["files"]}
    if not citations or not all(item.get("file") in sources and a.valid_code_citation(item, served) for item in citations):
        raise ValueError("A calculation must cite BPY ranges already returned to you; first request the actual geometry/animation source")
    interval = request.get("t")
    if (not isinstance(interval, list) or len(interval) != 2
            or not all(type(v) in (int, float) and math.isfinite(v) for v in interval)
            or not 0 <= interval[0] <= interval[1] <= packet["metadata"]["last_sample_s"] + .001):
        raise ValueError("Declare the calculation interval t within this clip's valid 0-8 s window")
    if request.get("geometry_basis") not in {"solid_primitives", "conservative_bounds", "analytic_trajectory", "other_explicit_geometry"}:
        raise ValueError("Declare geometry_basis: solid_primitives, conservative_bounds, analytic_trajectory, or other_explicit_geometry")
    validate_program(request.get("code"))
    for item in citations:
        source = sources[item["file"]]
        if a.sha(source["path"]) != source["sha256"]:
            raise ValueError("Frozen BPY source changed before calculation")
    binding = {"schema": VERSION, "case_id": packet.get("case_id"), "model": packet.get("model"),
               "packet_binding": packet["binding"], "request": request, "worker_sha256": a.sha(__file__),
               "source_sha256": {c["file"]: sources[c["file"]]["sha256"] for c in citations}}
    identifier = "calc_" + a.digest(binding)[:20]
    folder = Path(output) / identifier
    target = folder / "result.json"
    if target.is_file():
        value = a.read(target)
        if value.get("binding") == binding:
            return {"id": identifier, "path": str(target), "sha256": a.sha(target), **value}
    folder.mkdir(parents=True, exist_ok=True)
    a.write(folder / "request.json", {"code": request["code"]})
    (folder / "program.py").write_text(request["code"])
    worker_path = folder / "worker.py"
    worker_path.write_bytes(Path(__file__).read_bytes())
    if a.sha(worker_path) != binding["worker_sha256"]:
        raise ValueError("Calculation worker changed while freezing it")
    environment = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT") if key in os.environ}
    with (folder / "worker.log").open("w") as stream:
        try:
            proc = subprocess.run([sys.executable, "-I", str(worker_path),
                                   str(folder / "request.json"), str(folder / "numeric_output.json")],
                                  cwd=folder, env=environment, stdin=subprocess.DEVNULL,
                                  stdout=stream, stderr=subprocess.STDOUT, timeout=15, check=False)
            raw = a.read(folder / "numeric_output.json") if (folder / "numeric_output.json").is_file() else {"status": "error", "error": f"Numeric worker exited with code {proc.returncode}"}
        except subprocess.TimeoutExpired:
            raw = {"status": "error", "error": "Numeric calculation exceeded the 15-second wall limit"}
    value = {"binding": binding, "status": raw["status"], "geometry_basis": request["geometry_basis"], "t": interval,
             "bpy_evidence": citations, "result": raw.get("result"), "error": raw.get("error"),
             "note": "Executed arithmetic derived from cited BPY; source parameters and geometric approximation still require assessment. This is not a preassigned verdict."}
    a.write(target, value)
    return {"id": identifier, "path": str(target), "sha256": a.sha(target), **value}


def worker(request_path, output_path):
    import resource
    request = json.loads(Path(request_path).read_text())
    resource.setrlimit(resource.RLIMIT_CPU, (6, 7))
    resource.setrlimit(resource.RLIMIT_AS, (384 * 1024 ** 2, 384 * 1024 ** 2))
    try:
        value = {"status": "complete", "result": calculate(request["code"])}
    except Exception as exc:
        value = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    Path(output_path).write_text(json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n")


if __name__ == "__main__":
    worker(*sys.argv[1:])
