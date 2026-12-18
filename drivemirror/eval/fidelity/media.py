"""IT2C judge evidence tools: native input-image / candidate-video frames, crops and sheets.

Port of the evidence helpers used when the reported IT2C fidelity scores were produced. The input
image has the single evidence ID ``I000000`` (time zero only); candidate frames are ``C`` + six-digit
native frame index; crops are exact native-pixel crops. ``verify_evidence`` re-decodes the
candidate and rejects any altered pixels. Requires Pillow, ffmpeg and ffprobe; no model calls.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile

from .contract import canonical_sha, inside, number, read, schema_ok, sha, write

FRAME_SCHEMA = "drivemirror-it2c-score-frames/1"
SHEET_SCHEMA = "drivemirror-it2c-score-sheets/1"
# FFmpeg executables (overridable like drivemirror.common.video) and the frame-exact output flag for select filters:
# `-fps_mode passthrough` on FFmpeg >= 5.1 (newer builds dropped `-vsync`), else the equivalent older `-vsync 0`.
FFMPEG = os.environ.get("FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE", "ffprobe")
_PASSTHROUGH: list[str] = []


def passthrough_flags() -> list[str]:
    if not _PASSTHROUGH:
        try:
            text = subprocess.run([FFMPEG, "-hide_banner", "-h", "long"], capture_output=True, text=True,
                                  timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            text = ""
        _PASSTHROUGH.extend(["-fps_mode", "passthrough"] if "-fps_mode" in text else ["-vsync", "0"])
    return list(_PASSTHROUGH)
LAYOUT = {"columns": 4, "page_slots": 16, "tile_width": 384, "image_height": 216,
          "label_height": 28, "header_height": 32}


def video_metadata(path):
    result = subprocess.run([
        FFPROBE, "-v", "error", "-threads", "2", "-select_streams", "v:0", "-show_frames",
        "-show_entries", "stream=width,height,avg_frame_rate:frame=best_effort_timestamp_time",
        "-of", "json", str(path),
    ], capture_output=True, text=True, check=True, timeout=180)
    value = json.loads(result.stdout)
    ts = [float(f["best_effort_timestamp_time"]) for f in value.get("frames", [])]
    if not ts or any(not number(t) for t in ts) or any(a >= b for a, b in zip(ts, ts[1:])):
        raise ValueError("Candidate has no strictly ordered usable timeline")
    stream = value["streams"][0]
    return {"timestamps": ts, "size": [stream["width"], stream["height"]],
            "frame_count": len(ts), "last_time_s": ts[-1] - ts[0],
            "avg_frame_rate": stream.get("avg_frame_rate")}


def _ledger(out):
    path = Path(out) / "evidence/frames.json"
    result = read(path) if path.exists() else {"schema": FRAME_SCHEMA, "frames": []}
    if not schema_ok(result.get("schema"), FRAME_SCHEMA):
        raise ValueError("Unknown evidence ledger")
    indexed = {f["evidence_id"]: f for f in result["frames"]}
    if len(indexed) != len(result["frames"]):
        raise ValueError("Duplicate evidence ID")
    return indexed


def _save_ledger(out, frames):
    path = Path(out) / "evidence/frames.json"
    write(path, {
        "schema": FRAME_SCHEMA, "frames": sorted(frames.values(), key=lambda f: f["evidence_id"]),
        "note": "Files were extracted; actual visual inspection is the scoring agent's responsibility.",
    })


def _summary(frame):
    return {k: frame[k] for k in ("evidence_id", "source_kind", "frame_index", "time_s", "path", "size")}


def _decode(path, indexes, destination):
    expression = "+".join(f"eq(n\\,{i})" for i in indexes)
    subprocess.run([
        FFMPEG, "-v", "error", "-nostdin", "-threads", "2", "-filter_threads", "1",
        "-i", str(path), "-vf", "select=" + expression, *passthrough_flags(),
        "-threads", "1", "-frames:v", str(len(indexes)), str(Path(destination) / "%06d.png"),
    ], capture_output=True, check=True, timeout=240)
    return {index: Path(destination) / f"{n:06d}.png" for n, index in enumerate(indexes, 1)}


def extract_frames(input_dir, output_dir, *, times=None, count=12, source="both"):
    from PIL import Image
    inp, out = Path(input_dir).resolve(), Path(output_dir).resolve()
    if inp == out or inp.is_relative_to(out) or out.is_relative_to(inp):
        raise ValueError("Input/output directories overlap")
    if source not in ("both", "reference_image", "candidate") or type(count) is not int or not 1 <= count <= 300:
        raise ValueError("Choose an allowed source and a frame count of 1..300")
    destination = out / "evidence"
    destination.mkdir(parents=True, exist_ok=True)
    frames, requested = _ledger(out), []
    if source in ("both", "reference_image"):
        eid, target, digest = "I000000", destination / "I000000.png", sha(inp / "first_frame.png")
        if eid in frames:
            if frames[eid]["source_sha256"] != digest or sha(target) != frames[eid]["sha256"]:
                raise ValueError("Existing input-image evidence changed")
        else:
            with Image.open(inp / "first_frame.png") as image:
                image.convert("RGB").save(target)
                size = list(image.size)
            frames[eid] = {"evidence_id": eid, "source_kind": "reference_image", "frame_index": 0,
                           "time_s": 0.0, "path": str(target.relative_to(out)), "size": size,
                           "sha256": sha(target), "source_sha256": digest}
        requested.append(eid)
    if source in ("both", "candidate"):
        path = inp / "candidate.mp4"
        meta, digest = video_metadata(path), sha(path)
        ts = [t - meta["timestamps"][0] for t in meta["timestamps"]]
        if times is None:
            n = min(count, len(ts))
            indexes = [0] if n == 1 else sorted({round(i * (len(ts) - 1) / (n - 1)) for i in range(n)})
        else:
            if not times or any(not number(t) or t < 0 or t > ts[-1] + .12 for t in times):
                raise ValueError("Requested candidate times must lie in the actual clip; no repeated-end padding")
            indexes = sorted({min(range(len(ts)), key=lambda i: abs(ts[i] - t)) for t in times})
        missing = []
        for index in indexes:
            eid = f"C{index:06d}"
            requested.append(eid)
            if eid in frames:
                if frames[eid]["source_sha256"] != digest or sha(inside(out, frames[eid]["path"])) != frames[eid]["sha256"]:
                    raise ValueError("Existing candidate evidence changed")
            else:
                missing.append(index)
        if missing:
            with tempfile.TemporaryDirectory(prefix="decode_", dir=destination) as temporary:
                decoded = _decode(path, missing, temporary)
                for index in missing:
                    eid, target = f"C{index:06d}", destination / f"C{index:06d}.png"
                    decoded[index].replace(target)
                    frames[eid] = {"evidence_id": eid, "source_kind": "candidate", "frame_index": index,
                                   "time_s": ts[index], "path": str(target.relative_to(out)), "size": meta["size"],
                                   "sha256": sha(target), "source_sha256": digest}
    _save_ledger(out, frames)
    return {"requested_ids": requested, "frames": [_summary(frames[eid]) for eid in requested]}


def crop_frame(output_dir, evidence_id, box):
    from PIL import Image
    out, frames = Path(output_dir).resolve(), _ledger(output_dir)
    if evidence_id not in frames or "crop_box" in frames[evidence_id]:
        raise ValueError("Crop a native image/frame ID")
    original = frames[evidence_id]
    w, h = original["size"]
    if (not isinstance(box, list) or len(box) != 4 or any(type(x) is not int for x in box)
            or not 0 <= box[0] < box[2] <= w or not 0 <= box[1] < box[3] <= h):
        raise ValueError("Crop bounds must lie inside the native pixels")
    eid = evidence_id + "_crop_" + canonical_sha(box)[:12]
    target = out / "evidence" / (eid + ".png")
    if eid not in frames:
        with Image.open(inside(out, original["path"])) as image:
            image.crop(box).save(target)
        frames[eid] = {**original, "evidence_id": eid, "path": str(target.relative_to(out)),
                       "crop_box": box, "parent_id": evidence_id, "sha256": sha(target),
                       "size": [box[2] - box[0], box[3] - box[1]]}
        _save_ledger(out, frames)
    elif sha(target) != frames[eid]["sha256"]:
        raise ValueError("Existing crop changed")
    return _summary(frames[eid])


def _render_page(out, ids, frames):
    from PIL import Image, ImageDraw
    rows = (len(ids) + LAYOUT["columns"] - 1) // LAYOUT["columns"]
    page = Image.new("RGB", (1536, LAYOUT["header_height"] + rows * 244), (24, 27, 32))
    draw = ImageDraw.Draw(page)
    draw.text((8, 8), "IT2C: input image is time 0 ONLY; other tiles are candidate video frames", fill="white")
    tiles = []
    for n, eid in enumerate(ids):
        frame = frames[eid]
        x, y = (n % 4) * 384, 32 + (n // 4) * 244
        with Image.open(inside(out, frame["path"])) as original:
            thumb = original.convert("RGB")
            thumb.thumbnail((384, 216), Image.Resampling.LANCZOS)
            box = (x + (384 - thumb.width) // 2, y + (216 - thumb.height) // 2)
            page.paste(thumb, box)
        label = ("INPUT IMAGE t=0" if frame["source_kind"] == "reference_image"
                 else f"CANDIDATE t={frame['time_s']:.3f}s") + " " + eid
        draw.text((x + 5, y + 218), label, fill="white")
        tiles.append({"evidence_id": eid, "slot": n, "image_box": [*box, box[0] + thumb.width, box[1] + thumb.height]})
    return page, tiles


def contact_sheet(output_dir, evidence_ids):
    out, frames = Path(output_dir).resolve(), _ledger(output_dir)
    if not evidence_ids or len(evidence_ids) != len(set(evidence_ids)) or not set(evidence_ids) <= frames.keys():
        raise ValueError("Choose distinct existing evidence IDs")
    path = out / "evidence/sheets.json"
    ledger = read(path) if path.exists() else {"schema": SHEET_SCHEMA, "pages": []}
    if not schema_ok(ledger.get("schema"), SHEET_SCHEMA):
        raise ValueError("Unknown sheet ledger")
    known = {page["sheet_id"]: page for page in ledger["pages"]}
    selected = []
    for start in range(0, len(evidence_ids), 16):
        ids = evidence_ids[start:start + 16]
        sid = "sheet_" + canonical_sha({"ids": ids, "hashes": [frames[eid]["sha256"] for eid in ids], "layout": LAYOUT})[:16]
        target = out / "evidence" / (sid + ".png")
        if sid not in known:
            image, tiles = _render_page(out, ids, frames)
            image.save(target)
            known[sid] = {"sheet_id": sid, "path": str(target.relative_to(out)), "sha256": sha(target),
                          "size": list(image.size), "evidence_ids": ids, "tiles": tiles}
        elif sha(target) != known[sid]["sha256"]:
            raise ValueError("Existing evidence sheet changed")
        selected.append(known[sid])
    write(path, {"schema": ledger["schema"], "pages": list(known.values())})
    return {"pages": [{k: p[k] for k in ("sheet_id", "path", "size", "evidence_ids")} for p in selected],
            "note": "View these files. Input image is not a reference-video timeline."}


def overview(input_dir, output_dir, *, count=12, start=None, end=None, times=None):
    if times is not None and (start is not None or end is not None):
        raise ValueError("Choose explicit times or an interval")
    if start is not None or end is not None:
        last = video_metadata(Path(input_dir) / "candidate.mp4")["last_time_s"]
        start, end = 0 if start is None else start, last if end is None else end
        if not number(start) or not number(end) or not 0 <= start <= end <= last + .12 or not 1 <= count <= 300:
            raise ValueError("Invalid candidate sampling interval")
        times = [start] if count == 1 else [start + i * (end - start) / (count - 1) for i in range(count)]
    result = extract_frames(input_dir, output_dir, count=count, times=times)
    return {**contact_sheet(output_dir, result["requested_ids"]), "requested_ids": result["requested_ids"]}


def verify_evidence(input_dir, output_dir):
    """Reopen the supplied image and re-decode the candidate; reject altered pixels."""
    from PIL import Image, ImageChops
    inp, out = Path(input_dir).resolve(), Path(output_dir).resolve()
    frames = _ledger(out)
    if not frames or len(frames) > 1500:
        raise ValueError("Expected a bounded nonempty visual evidence ledger")
    candidate = [f for f in frames.values() if f.get("source_kind") == "candidate"]
    meta = video_metadata(inp / "candidate.mp4") if candidate else None
    if any(type(f.get("frame_index")) is not int or not 0 <= f["frame_index"] < len(meta["timestamps"]) for f in candidate):
        raise ValueError("Invalid candidate evidence index")
    indexes = sorted({f["frame_index"] for f in candidate})
    if len(indexes) > 600:
        raise ValueError("Candidate evidence exceeds 600 native frames")
    digests = {"reference_image": sha(inp / "first_frame.png"), "candidate": sha(inp / "candidate.mp4")}
    with tempfile.TemporaryDirectory(prefix="it2c_verify_") as temporary:
        decoded = _decode(inp / "candidate.mp4", indexes, temporary) if indexes else {}
        for eid, frame in frames.items():
            kind = frame.get("source_kind")
            if kind not in ("reference_image", "candidate"):
                raise ValueError("Reference video or unknown media in IT2C evidence")
            if type(frame.get("frame_index")) is not int or not number(frame.get("time_s")):
                raise ValueError("Invalid evidence frame/time identity")
            source = inp / ("first_frame.png" if kind == "reference_image" else "candidate.mp4")
            if frame.get("source_sha256") != digests[kind]:
                raise ValueError("Evidence belongs to a different source")
            if kind == "reference_image":
                if frame["frame_index"] != 0 or frame["time_s"] != 0:
                    raise ValueError("Input image is only time zero")
                native = source
            else:
                index = frame["frame_index"]
                if not 0 <= index < len(meta["timestamps"]) or abs(frame["time_s"] - (meta["timestamps"][index] - meta["timestamps"][0])) > .001:
                    raise ValueError("Candidate evidence timestamp/index is false")
                native = decoded[index]
            path = inside(out, frame["path"])
            if sha(path) != frame.get("sha256"):
                raise ValueError("Evidence file hash changed")
            with Image.open(native) as image, Image.open(path) as actual:
                expected = image.convert("RGB")
                if "crop_box" in frame:
                    box = frame["crop_box"]
                    w, h = expected.size
                    if (not isinstance(box, list) or len(box) != 4 or any(type(x) is not int for x in box)
                            or not 0 <= box[0] < box[2] <= w or not 0 <= box[1] < box[3] <= h):
                        raise ValueError("Invalid native crop bounds")
                    parent = frames.get(frame.get("parent_id"), {})
                    if any(parent.get(k) != frame.get(k) for k in ("source_kind", "frame_index", "time_s", "source_sha256")) or "crop_box" in parent:
                        raise ValueError("Crop has a false native parent")
                    expected = expected.crop(box)
                if list(actual.size) != frame.get("size") or expected.size != actual.size or ImageChops.difference(expected, actual.convert("RGB")).getbbox():
                    raise ValueError("Evidence pixels differ from the supplied input image/candidate")
    path = out / "evidence/sheets.json"
    sheets = {}
    if path.exists():
        ledger = read(path)
        if not schema_ok(ledger.get("schema"), SHEET_SCHEMA):
            raise ValueError("Unknown sheet schema")
        for page in ledger["pages"]:
            sid, ids = page["sheet_id"], page["evidence_ids"]
            if sid in sheets or not 1 <= len(ids) <= 16 or len(ids) != len(set(ids)) or not set(ids) <= frames.keys():
                raise ValueError("Invalid sheet identity/mapping")
            expected, tiles = _render_page(out, ids, frames)
            if page.get("tiles") != tiles or page.get("size") != list(expected.size):
                raise ValueError("Sheet native-frame mapping changed")
            image_path = inside(out, page["path"])
            if sha(image_path) != page["sha256"]:
                raise ValueError("Sheet hash changed")
            with Image.open(image_path) as actual:
                if actual.size != expected.size:
                    raise ValueError("Sheet dimensions changed")
                # Labels can use different Pillow fonts in the container and on the host. The
                # mapped image tiles, rather than font rasterization, are evidence.
                for tile in tiles:
                    box = tile["image_box"]
                    if ImageChops.difference(expected.crop(box), actual.convert("RGB").crop(box)).getbbox():
                        raise ValueError("Sheet pixels differ from their native evidence")
            sheets[sid] = page
    return frames, sheets
