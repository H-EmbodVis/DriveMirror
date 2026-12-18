"""Evidence helpers of the plausibility judge (runs inside the judge container, stdlib only).

Port of the frozen helper subset that was packaged into every BEV judge task of the reported runs:
source read/search with an exact citation ledger, bounded calculations (bev_bpy_calculation),
answer validation and per-family counts. No model client, no scene execution.
Only user-facing strings were translated; validation rules are unchanged.
"""
from __future__ import annotations
import ast, errno, hashlib, json, math, re, time, uuid
from collections import Counter
from pathlib import Path

CATEGORIES = {"collision": "Collisions and interpenetration", "topology": "Road topology, markings, and streetscape",
              "motion": "Motion and parking"}

VERDICTS = {"pass", "fail", "unassessable", "not_applicable"}

def read(path):
    return json.loads(io_retry(lambda: Path(path).read_text()))

def sha(path):
    return hashlib.sha256(io_retry(lambda: Path(path).read_bytes())).hexdigest()

def io_retry(operation):
    transient = {errno.EMFILE, errno.ENFILE, errno.EINTR, errno.EAGAIN, errno.EIO, errno.ESTALE, errno.ETIMEDOUT}
    for attempt in range(20):
        try:
            return operation()
        except OSError as exc:
            if exc.errno not in transient or attempt == 19:
                raise
            time.sleep(min(1, .05 * 2 ** min(attempt, 5)))

def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

def write(path, value):
    path = Path(path)
    io_retry(lambda: path.parent.mkdir(parents=True, exist_ok=True))
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    def commit():
        temporary.write_text(text)
        temporary.replace(path)
    io_retry(commit)

def public_catalog(packet):
    return [{key: value for key, value in row.items() if key in {"file", "lines", "symbols", "imports", "parseable"}}
            for row in packet["files"]]

def code_clues(requests, packet, policy, *, language="en", calculation_context=None):
    """Read only requested frozen source ranges, with an exact citation ledger."""
    if not isinstance(requests, list) or not 1 <= len(requests) <= 12:
        raise ValueError("Request 1-12 targeted BPY ranges/searches at a time")
    files = {f["file"]: f for f in packet["files"]}
    results, served, remaining = [], [], policy["max_bpy_chars_per_round"]
    for query in requests:
        if not isinstance(query.get("reason"), str) or len(query["reason"].strip()) < 5:
            raise ValueError("Every BPY request needs the specific uncertainty in map")
        operation, name = query.get("op"), query.get("file")
        if operation == "calculate":
            if not policy.get("bpy_calculation_enabled") or calculation_context is None:
                raise ValueError("Numeric calculation is available only to the explicitly enabled scorer")
            from .bev_bpy_calculation import execute
            calculation = execute(query, packet, [*calculation_context["served"], *served], calculation_context["output"])
            receipt = {key: calculation[key] for key in ("id", "path", "sha256", "status", "geometry_basis", "t", "bpy_evidence")}
            calculation_context["records"].append(receipt)
            public = {key: value for key, value in calculation.items() if key not in {"path", "sha256", "binding"}}
            results.append({"request": query, "calculation": public})
            continue
        if operation not in {"read", "search"} or (name not in files and not (operation == "search" and name == "*")):
            raise ValueError("Use read/search and an exact filename from the catalog")
        chosen = list(files.values()) if name == "*" else [files[name]]
        ranges = []
        for source in chosen:
            if sha(source["path"]) != source["sha256"]:
                raise ValueError("Frozen BPY file changed: " + source["file"])
            lines = Path(source["path"]).read_text(errors="replace").splitlines()
            if operation == "read":
                start, end = query.get("line_start"), query.get("line_end")
                if (type(start) is not int or type(end) is not int or not 1 <= start <= end
                        or start > len(lines) or end - start + 1 > policy["max_lines_per_read"]):
                    raise ValueError("Read range must start in the file and contain at most 500 lines")
                ranges.append((source, lines, start, min(end, len(lines))))
            else:
                term = query.get("query")
                if not isinstance(term, str) or not term.strip():
                    raise ValueError("A literal nonempty search query is required")
                hits = [i for i, line in enumerate(lines, 1) if term.casefold() in line.casefold()]
                for hit in hits[:policy["max_search_hits"] - len(ranges)]:
                    ranges.append((source, lines, max(1, hit - 4), min(len(lines), hit + 5)))
                if len(ranges) >= policy["max_search_hits"]:
                    break
        snippets = []
        for source, lines, start, end in ranges:
            encoded, last = [], start - 1
            for number in range(start, end + 1):
                line = f"{number:04d}: {lines[number - 1]}\n"
                if len(line) > remaining:
                    break
                encoded.append(line)
                remaining -= len(line)
                last = number
            if encoded:
                item = {"file": source["file"], "line_start": start, "line_end": last,
                        "sha256": source["sha256"], "text": "".join(encoded), "truncated": last < end}
                snippets.append(item)
                served.append({k: item[k] for k in ("file", "line_start", "line_end", "sha256")})
            if last < end:
                snippets.append({"file": source["file"], "next_line": last + 1, "note": "Source-character budget exhausted; request the remaining range in the next round."})
                break
        note = "No matching text found." if not ranges else "Source is supporting evidence only; do not execute it."
        results.append({"request": query, "snippets": snippets, "note": note})
    return {"results": results, "remaining_chars": remaining}, served

def valid_code_citation(evidence, served):
    start, end = evidence.get("line_start"), evidence.get("line_end")
    if type(start) is not int or type(end) is not int or not 1 <= start <= end:
        return False
    cursor = start
    intervals = sorted((s["line_start"], s["line_end"]) for s in served if s["file"] == evidence.get("file"))
    for first, last in intervals:
        if last < cursor:
            continue
        if first > cursor:
            return False
        cursor = max(cursor, last + 1)
        if cursor > end:
            return True
    return False

def explicit_intragroup_pair(violation, check, image_ids):
    """One BEV group can contain multiple separately constructed physical vehicles."""
    if len(violation.get("ids", [])) != 1 or not any(e.get("source") == "bpy" for e in check.get("evidence", [])):
        return False
    text = str(violation.get("where", "")) + " " + str(violation.get("description", ""))
    if not re.search(r"within.{0,12}group", text, re.I):
        return False
    named = set(re.findall(r"[A-Za-z_][A-Za-z_0-9]*\d+", text)) - image_ids
    members = violation.get("members", [])
    if isinstance(members, list):
        named.update(m for m in members if isinstance(m, str) and m and m not in image_ids)
    return len(named) >= 2

def cited_source_names(names, check, packet):
    """Names must appear in an actually cited source string or naming template."""
    matched = set()
    sources = {source["file"]: source for source in packet["files"]}
    for evidence in check.get("evidence", []):
        if evidence.get("source") != "bpy" or evidence.get("file") not in sources:
            continue
        supported = {name for name in names if re.search(r"(?<![A-Za-z_0-9])" + re.escape(name) + r"(?![A-Za-z_0-9])", evidence.get("explanation", ""))}
        if not supported:
            continue
        source = sources[evidence["file"]]
        blob = io_retry(Path(source["path"]).read_bytes)
        if hashlib.sha256(blob).hexdigest() != source["sha256"]:
            raise ValueError("Frozen BPY changed while verifying an unlabelled participant")
        try:
            tree = ast.parse(blob.decode("utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (evidence["line_start"] <= getattr(node, "lineno", 0)
                    <= getattr(node, "end_lineno", 0) <= evidence["line_end"]):
                continue
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in supported:
                matched.add(node.value)
            if isinstance(node, ast.JoinedStr):
                constants = [v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)]
                if not any(re.search(r"[A-Za-z]{2}", value) for value in constants):
                    continue
                pattern = "".join(re.escape(v.value) if isinstance(v, ast.Constant) and isinstance(v.value, str)
                                  else r"[A-Za-z0-9_.-]+" for v in node.values)
                matched.update(name for name in supported if re.fullmatch(pattern, name))
    return matched

def explicit_unlabelled_participant(violation, check, packet, image_ids, *, allow_empty_static=False):
    """Support a visible, source-named participant without inventing diagram IDs."""
    count = len(violation.get("ids", []))
    obstacle = violation.get("static_object")
    if count != 1 and not (allow_empty_static and count == 0 and isinstance(obstacle, str) and obstacle):
        return False
    text = str(violation.get("where", "")) + " " + str(violation.get("description", ""))
    if not re.search(r"unlabelled|unlabeled|unnumbered", text, re.I):
        return False
    names = {name for name in re.findall(r"[A-Za-z_][A-Za-z_0-9]*", text)
             if name not in image_ids and name != obstacle and ("_" in name or re.search(r"\d", name))}
    if not cited_source_names(names, check, packet):
        return False
    return count == 1 or bool(cited_source_names({obstacle}, check, packet))

def generated_source_names(names, check, packet):
    """Resolve literal/bounded-loop names passed through cited naming constructors."""
    import itertools
    matched=set()
    sources={source['file']:source for source in packet['files']}
    ranges={}
    for citation in check.get('evidence',[]):
        if citation.get('source')=='bpy':ranges.setdefault(citation['file'],[]).append((citation['line_start'],citation['line_end']))
    for filename,intervals in ranges.items():
        if filename not in sources:continue
        source=sources[filename];raw=io_retry(Path(source['path']).read_bytes)
        if hashlib.sha256(raw).hexdigest()!=source['sha256']:raise ValueError('Frozen BPY changed during named-member verification')
        try:tree=ast.parse(raw.decode('utf-8',errors='replace'))
        except SyntaxError:continue
        parents={child:parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        covered=lambda node:any(first<=getattr(node,'lineno',0)<=getattr(node,'end_lineno',0)<=last for first,last in intervals)
        literals={}
        for node in ast.walk(tree):
            if isinstance(node,ast.Assign) and covered(node):
                try:value=ast.literal_eval(node.value)
                except (ValueError,TypeError,SyntaxError):continue
                for target in node.targets:
                    if isinstance(target,ast.Name):literals[target.id]=value
        def literal(node):
            if isinstance(node,ast.Name):return literals.get(node.id)
            try:return ast.literal_eval(node)
            except (ValueError,TypeError,SyntaxError):return None
        def environment(node,base=None):
            env=dict(base or {});ancestors=[];cursor=node
            while cursor in parents:
                cursor=parents[cursor]
                if isinstance(cursor,ast.For):ancestors.append(cursor)
            for loop in reversed(ancestors):
                if not covered(loop.iter) or not isinstance(loop.iter,ast.Call) or not isinstance(loop.iter.func,ast.Name):continue
                call=loop.iter
                if call.func.id=='range' and isinstance(loop.target,ast.Name):
                    args=[literal(arg) for arg in call.args]
                    if args and all(type(v)==int for v in args):
                        try:values=list(range(*args))
                        except (TypeError,ValueError):continue
                        if len(values)<=512:env[loop.target.id]=values
                elif call.func.id=='enumerate' and call.args and isinstance(loop.target,(ast.Tuple,ast.List)) and isinstance(loop.target.elts[0],ast.Name):
                    values=literal(call.args[0])
                    if isinstance(values,(list,tuple)) and len(values)<=512:env[loop.target.elts[0].id]=list(range(len(values)))
            return env
        def values(node,env):
            if isinstance(node,ast.Constant):return [node.value] if isinstance(node.value,(str,int)) else []
            if isinstance(node,ast.Name):return env.get(node.id,[])
            if isinstance(node,ast.BinOp) and isinstance(node.op,(ast.Add,ast.Mod)):
                left,right=values(node.left,env),values(node.right,env)
                if len(left)*len(right)>2048:return []
                output=[]
                for x,y in itertools.product(left,right):
                    try:result=x+y if isinstance(node.op,ast.Add) else x%y
                    except (TypeError,ValueError,OverflowError):continue
                    if isinstance(result,(str,int)):output.append(result)
                return output
            return []
        functions={node.name:node for node in ast.walk(tree) if isinstance(node,ast.FunctionDef) and node.args.args}
        for call in ast.walk(tree):
            if not isinstance(call,ast.Call) or not call.args or not isinstance(call.func,ast.Name) or not covered(call):continue
            env=environment(call);roots=values(call.args[0],env)
            matched.update(x for x in roots if isinstance(x,str) and x in names)
            function=functions.get(call.func.id)
            if function is None or not covered(function.args.args[0]):continue
            for root_name in roots:
                if not isinstance(root_name,str):continue
                for child in ast.walk(function):
                    if not isinstance(child,ast.Call) or not child.args or not covered(child):continue
                    child_env=environment(child,{**env,function.args.args[0].arg:[root_name]})
                    matched.update(x for x in values(child.args[0],child_env) if isinstance(x,str) and x in names)
    return matched

def named_collision_pair(violation, check, packet, image_ids, calculations):
    """A group ID or no diagram ID can still identify two distinct source-built bodies."""
    actual_ids=violation.get('ids',[])
    if len(actual_ids)>1:return False
    text=str(violation.get('where',''))+' '+str(violation.get('description',''))
    if not actual_ids and not re.search(r'unlabelled|unlabeled|unnumbered',text,re.I):return False
    if not re.search(r'independent|different|separate|group|row',text,re.I):return False
    names={name for name in re.findall(r'[A-Za-z_][A-Za-z_0-9]*',text) if name not in image_ids and re.search(r'\d',name)}
    supported=generated_source_names(names,check,packet)
    output=' '.join(json.dumps(calculations[e['id']]['result'],ensure_ascii=False) for e in check.get('evidence',[]) if e.get('source')=='calculation' and e.get('id') in calculations)
    roots=set()
    for name in supported:
        if not re.search(r'(?<![A-Za-z_0-9])'+re.escape(name)+r'(?![A-Za-z_0-9])',output):continue
        match=re.fullmatch(r'([A-Za-z_][A-Za-z_0-9]*?\d+)(?:_[A-Za-z_0-9]+)?',name)
        if match:roots.add(match[1])
    return len(roots)>=2

def validate_score(value, rubric, packet, served, bpy_rounds, *, calculations=None, require_collision_calculation=False):
    if value.get("action") != "final":
        raise ValueError("Expected final scoring action")
    questions = {q["id"]: q for c in rubric["categories"] for q in c["questions"]}
    checks = value.get("checks", [])
    if len(checks) != len(questions) or {c.get("id") for c in checks} != set(questions):
        raise ValueError("Answer every actual question exactly once")
    ids = {i["id"] for i in packet["metadata"]["id_lookup"]}
    end = packet["metadata"]["last_sample_s"]
    verified_calculations = {}
    for item in calculations or []:
        if item.get("status") != "complete":
            continue
        if sha(item["path"]) != item["sha256"]:
            raise ValueError("Calculation evidence changed")
        record = read(item["path"])
        if record.get("status") != "complete" or record["binding"]["packet_binding"] != packet["binding"]:
            raise ValueError("Calculation evidence belongs to a different input or did not complete")
        if not all(valid_code_citation(citation, served) for citation in record["bpy_evidence"]):
            raise ValueError("Calculation source citations were not returned to this scorer")
        verified_calculations[item["id"]] = record

    def span(t):
        return isinstance(t, list) and len(t) == 2 and all(type(x) in (int, float) and math.isfinite(x) for x in t) and 0 <= t[0] <= t[1] <= end + .01

    for check in checks:
        verdict = check.get("verdict")
        if verdict not in VERDICTS or not check.get("reason"):
            raise ValueError("Every answer needs a verdict and an English reason")
        if verdict == "unassessable" and packet["files"] and not bpy_rounds:
            raise ValueError("Before unassessable, request BPY clues for the specific uncertainty in map")
        bev = False
        for evidence in check.get("evidence", []):
            if evidence.get("source") == "bev":
                if evidence.get("image") != "map" or not set(evidence.get("ids", [])) <= ids or not evidence.get("where"):
                    raise ValueError("Only map and valid object IDs/location can be visual evidence")
                if evidence.get("t") is not None and not span(evidence["t"]):
                    raise ValueError("BEV evidence time must be a valid interval inside this 0-8s clip")
                bev = True
            elif evidence.get("source") == "bpy":
                if not valid_code_citation(evidence, served) or not evidence.get("explanation"):
                    raise ValueError("Cite an actually read BPY range and explain its contribution")
            elif evidence.get("source") == "calculation":
                if evidence.get("id") not in verified_calculations or not evidence.get("explanation"):
                    raise ValueError("Cite a completed calculation ID actually returned for this candidate and explain its numerical evidence")
            else:
                raise ValueError("Evidence source must be bev, bpy, or an executed calculation")
        if verdict in {"pass", "fail"} and not bev:
            raise ValueError("Each pass/fail must reference the supplied first-frame map")
        evidence_sources = {e.get("source") for e in check.get("evidence", [])}
        if (require_collision_calculation and check["id"].startswith("C") and verdict in {"pass", "fail"}
                and "bpy" in evidence_sources and "calculation" not in evidence_sources):
            raise ValueError("A collision verdict supported by BPY must include executed numeric calculation evidence; request calculate using the cited geometry and animation")
        violations = check.get("violations", [])
        if (verdict == "fail" and not violations) or (verdict != "fail" and violations):
            raise ValueError("Only fail has a nonempty violations list")
        for violation in violations:
            actual_ids = violation.get("ids", [])
            if not set(actual_ids) <= ids or len(actual_ids) != len(set(actual_ids)):
                raise ValueError("Violation object IDs must be real and distinct")
            if not span(violation.get("t")) or not violation.get("where") or not violation.get("description"):
                raise ValueError("Each violation needs a location, description and in-clip interval")
            if check["id"].startswith("C") and len(actual_ids) < 2:
                named_static_pair = (not actual_ids and "calculation" in evidence_sources
                                     and explicit_unlabelled_participant(violation, check, packet, ids, allow_empty_static=True))
                named_participant_pair = named_collision_pair(violation, check, packet, ids, verified_calculations)
                if not named_static_pair and not named_participant_pair and (not actual_ids or (not violation.get("static_object")
                        and not explicit_intragroup_pair(violation, check, ids)
                        and not explicit_unlabelled_participant(violation, check, packet, ids))):
                    raise ValueError("Collision needs two participant IDs, an identified static object, or an explicitly unlabelled participant with a cited BPY name")
    return value

def aggregate(value, rubric):
    by_id = {c["id"]: c for c in value["checks"]}
    result = []
    for category in rubric["categories"]:
        counts = Counter(by_id[q["id"]]["verdict"] for q in category["questions"])
        assessed = counts["pass"] + counts["fail"]
        applicable = assessed + counts["unassessable"]
        verdict = "fail" if counts["fail"] else "unassessable" if counts["unassessable"] else "pass" if counts["pass"] else "not_applicable"
        result.append({"id": category["id"], "title": CATEGORIES[category["id"]], "verdict": verdict,
                       "counts": dict(counts), "questions": len(category["questions"]),
                       "pass_rate": counts["pass"] / assessed if assessed else None,
                       "assessable_rate": assessed / applicable if applicable else None})
    return result
