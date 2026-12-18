"""First-frame BEV of one submission: native t=0 entities plus every participant's 0-8 s trajectory.

Port of the original BEV preparation (first-frame overview, 4000 px): the submission's scene.blend is
exported frame by frame in Blender, participants are grouped and numbered (V/B/P by distance inside
the reference region, E for the ego), the view grows to contain every participant footprint and
trajectory inside the 0-8 s window, Blender renders the scene at frame 1 from straight above
(orthographic Cycles, 32 samples, uniform white world), and the trajectories, IDs and time marks are
drawn on top. The output folder also holds the judge packet: map legend, ID lookup and a catalog
of the submission's Python sources.

Outputs (all paths inside are relative to the output folder):

    map.png               the judged image
    packet.json           metadata (window, fps, coordinate legend, id_lookup), image, source catalog
    source/*.py           copies of the submission's Python files
    trajectories.json     per-participant samples of the drawn tracks, view region, drawing record
    entities.json         participants and signal heads with IDs, footprints and first/last frames
    render_ledger.json    the Blender render request and probe record
    work/                 export cache, raw render and Blender logs
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

from drivemirror.common.cases import repo_data_dir
from drivemirror.common.io import read_json, sha256_file, write_json

from . import entities as en
from .overview import draw_overview
from .scene import (RENDER_PROBE, Mapper, blender_binary, from_bev, layout, overhead_occluders, run_probe)

VERSION = "drivemirror-bev-first-frame/1"
RENDER_VERSION = "drivemirror-bev-render/1"
PIXELS = 4000
SAMPLES = 32
FRAMES = 192  # 8 s at 24 fps: the render contract of every benchmark case
RENDER_THREADS = 6
FULL_MARGIN_M = 6.0
FULL_MIN_M = 30.0
FULL_MAX_ASPECT = 2.5
LEGEND_TEXT = "First-frame camera ground origin; +x right, +y first-frame forward; metres."
IMAGE_KIND = "first-frame entity BEV + all 0-8 s trajectories"
GROUP_TEXT = {"ego": "ego", "vehicle": "vehicle", "two_wheeler": "two-wheeler", "pedestrian": "pedestrian"}


def ego_mount(case_id: str) -> dict | None:
    """The recorded front-camera mount of a benchmark case (data/banks/plausibility/ego_mounts.json)."""
    path = repo_data_dir() / "banks" / "plausibility" / "ego_mounts.json"
    return read_json(path)["cases"].get(case_id) if path.is_file() else None


def code_index(text: str) -> dict:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return {"symbols": [], "imports": [], "parseable": False}
    symbols = [{"name": node.name, "line_start": node.lineno, "line_end": node.end_lineno}
               for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    imports = sorted({node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
                     | {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names})
    return {"symbols": symbols, "imports": imports, "parseable": True}


def copy_sources(submission: Path, out: Path) -> list[dict]:
    """Copy every *.py of the submission into out/source/ and catalog it (the judge reads only these)."""
    submission = Path(submission).resolve()
    files = []
    for source in sorted(submission.rglob("*.py")):
        if not source.resolve().is_relative_to(submission) or "__pycache__" in source.parts:
            continue
        relative = source.relative_to(submission).as_posix()
        raw = source.read_bytes()
        text = raw.decode("utf-8", errors="replace")
        target = out / "source" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        files.append({"file": relative, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                      "lines": len(text.splitlines()), **code_index(text), "path": "source/" + relative})
    return files


# ---------------------------------------------------------------- participants in the 0-8 s window


def clipped_actors(lay, boxes, ego):
    """All participants (no region crop) truncated to the 0-8 s window; tracks are NaN where not shown."""
    fps = float(lay["fps"])
    frames = min(int(lay["export"]["frames"]), int(math.floor(8 * fps + 1e-6)) + 1)
    found = en.participants(lay, boxes, ego, np.zeros(2), np.full(2, np.inf))
    kept = []
    for actor in found:
        actor = dict(actor)
        for key in ("boxes", "track", "shown"):
            actor[key] = actor[key][:frames]
        if not actor["shown"].any():
            continue
        actor["track"] = np.asarray(actor["track"], float).copy()
        actor["track"][~actor["shown"]] = np.nan
        actor["first_frame"] = int(np.flatnonzero(actor["shown"])[0])
        points = actor["track"][np.isfinite(actor["track"]).all(axis=1)]
        # Even slow motion is drawn.
        actor["draw_trajectory"] = len(points) > 1 and float(np.linalg.norm(np.ptp(points, axis=0))) > .02
        kept.append(actor)
    return kept, frames


def preserve_ids(actors, reference):
    """Keep the reference-region IDs; number participants outside it after the existing ones."""
    existing = {a["actor_id"]: a["id"] for a in reference}
    used = set(existing.values())
    added = []
    for actor in actors:
        if actor["actor_id"] in existing:
            actor["id"] = existing[actor["actor_id"]]
            continue
        prefix = en.GROUP_PREFIX[actor["group"]]
        number = 1
        while f"{prefix}{number}" in used:
            number += 1
        actor["id"] = f"{prefix}{number}"
        used.add(actor["id"])
        added.append({"id": actor["id"], "actor_id": actor["actor_id"]})
    return added


def canonical_ego(actors, reference):
    """Prefer a modelled ego body (actor id "ego") to the synthetic camera-mount reference box."""
    native = [a for a in actors if a["actor_id"] == "ego" and a["group"] != "ego"]
    synthetic = [a for a in actors if a["group"] == "ego"]
    if len(native) > 1 or len(synthetic) > 1:
        raise ValueError("Ambiguous native or synthetic ego identity")
    policy = {"ego_geometry_source": "native" if native else "camera_reference",
              "synthetic_reference_suppressed": bool(native and synthetic),
              "suppressed_reference_actor_ids": [a["actor_id"] for a in synthetic] if native else [],
              "coordinate_origin": "first-frame camera ground position"}
    if native:
        actors = [a for a in actors if a["group"] != "ego"]
    additions = preserve_ids(actors, reference)
    if native:
        native[0]["id"] = "E"
    ids = [a["id"] for a in actors]
    actor_ids = [a["actor_id"] for a in actors]
    if len(ids) != len(set(ids)) or len(actor_ids) != len(set(actor_ids)):
        raise ValueError("Duplicate participant or annotation identity")
    return actors, additions, policy


def full_region(actors, centre, size, *, margin=FULL_MARGIN_M, minimum=FULL_MIN_M, max_aspect=FULL_MAX_ASPECT):
    """The reference region grown to every footprint and trajectory sample (plus margin)."""
    low = np.asarray(centre, float) - np.asarray(size, float) / 2
    high = np.asarray(centre, float) + np.asarray(size, float) / 2
    for actor in actors:
        points = [en.outline(box) for box in actor["boxes"] if box is not None]
        valid = actor["track"][np.isfinite(actor["track"]).all(axis=1)]
        if len(valid):
            points.append(valid)
        if points:
            points = np.vstack(points)
            low = np.minimum(low, points.min(axis=0) - margin)
            high = np.maximum(high, points.max(axis=0) + margin)
    size = np.maximum(high - low, minimum)
    size = np.maximum(size, size.max() / max_aspect)
    return (low + high) / 2, size


def spec_key(frame, centre, size, pixels):
    spec = {"frame_index": int(frame), "centre_bev_m": np.round(centre, 8).tolist(),
            "size_m": np.round(size, 8).tolist(), "pixels": int(pixels)}
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:24], spec


def spans(flags, fps):
    flags = np.asarray(flags, dtype=bool)
    edges = np.flatnonzero(np.diff(np.r_[False, flags, False]))
    return [[round(a / fps, 2), round((b - 1) / fps, 2)] for a, b in zip(edges[::2], edges[1::2])]


def actor_record(actor, fps):
    first = actor["first_frame"]
    box = actor["boxes"][first]
    shown = np.flatnonzero(actor["shown"])
    return {"id": actor["id"], "actor_id": actor["actor_id"], "type": GROUP_TEXT[actor["group"]],
            "category": actor.get("category"),
            "position_t0_m": box.centre.round(1).tolist() if actor["shown"][0] else None,
            "first_position_m": box.centre.round(1).tolist(), "first_seen_s": round(first / fps, 2),
            "last_seen_s": round(int(shown[-1]) / fps, 2), "length_m": round(2 * float(box.half[0]), 1),
            "width_m": round(2 * float(box.half[1]), 1), "shown_s": spans(actor["shown"], fps),
            "trajectory_drawn": bool(actor["draw_trajectory"])}


def signal_record(head):
    return {"id": head["id"], "actor_id": head["actor_id"], "declared": head["declared"], "kind": head["kind"],
            "position_m": np.round(head["position_m"], 1).tolist(), "height_m": head["height_m"],
            "lamps": head["lamps"]}


# ---------------------------------------------------------------- render


def render_map(lay, centre, size, *, pixels, samples, device, hidden, frames, blender, workdir, timeout=7200):
    """One orthographic Cycles render of frame 1 covering (centre, size); returns (task, probe row)."""
    key, spec = spec_key(0, centre, size, pixels)
    out_png = workdir / f"{key}.png"
    request = {"frame": 1, "centre_m": from_bev(np.asarray(centre), lay["frame"]).tolist(),
               "up_m": lay["frame"][1].tolist(), "size_m": list(map(float, size)), "pixels": int(pixels),
               "samples": int(samples), "device": device, "hide_objects": hidden,
               "out_png": out_png.name}  # relative to workdir (the probe's cwd)
    task = {"key": key, "spec": spec, "request": request, "roles": ["map"]}
    batch = {"mode": "bev", "fps": float(lay["fps"]), "frame_count": int(frames), "tasks": [task]}
    result = run_probe(blender, lay["scene"], RENDER_PROBE, batch, workdir, threads=RENDER_THREADS, timeout=timeout,
                       extra=("--disable-autoexec",))
    if result.get("status") != "complete" or result.get("completed") != 1:
        raise RuntimeError("Incomplete BEV render batch")
    row = result["rows"][0]
    if row["key"] != key or row["frame_index"] != 0:
        raise RuntimeError("Rendered image has the wrong native frame")
    return task, row


def prepare(submission: Path, case_id: str, out: Path, *, device: str = "CPU", pixels: int = PIXELS,
            samples: int = SAMPLES, blender: str | None = None, frames: int | None = None,
            refresh: bool = False) -> dict[str, Any]:
    """Render the first-frame BEV of one submission into `out`; returns the trajectories record."""
    submission, out = Path(submission).resolve(), Path(out).resolve()
    scene_path = submission / "scene.blend"
    if not scene_path.is_file():
        raise FileNotFoundError(f"{case_id}: submission has no scene.blend")
    world_path = submission / "world.json"
    world = read_json(world_path) if world_path.is_file() else {}
    frames = int(frames or FRAMES)
    blender = blender_binary(blender)
    work = out / "work"
    scene_sha = sha256_file(scene_path)
    lay = layout(scene_path, world, frames=frames, blender=blender, workdir=work / "export", refresh=refresh)
    fps = float(lay["fps"])
    if int(lay["export"]["frames"]) != frames:
        raise ValueError("Exported frame count differs from the render contract")
    # reference region (reported runs: ego path, moving paths and static starts, 12 m margin, 70 m reach)
    boxes = en.participant_boxes(lay)
    mount = ego_mount(case_id)
    ego, mount_record = en.ego_boxes(lay, mount)
    hidden = overhead_occluders(lay["export"], lay["arrays"], float(lay["size"][0] * lay["size"][1]))
    reference = en.participants(lay, boxes, ego, lay["centre"], lay["size"])
    signals = en.signal_heads(lay, ground_z=float(ego[0].z[0]))
    actors, window = clipped_actors(lay, boxes, ego)
    if window != frames or not 0 < (window - 1) / fps < 8.000001:
        raise ValueError("Unexpected native 0-8 s window")
    actors, additions, ego_policy = canonical_ego(actors, reference)
    centre, size = full_region(actors, lay["centre"], lay["size"])
    task, row = render_map(lay, centre, size, pixels=pixels, samples=samples, device=device, hidden=hidden,
                           frames=window, blender=blender, workdir=work / "render")
    probe = row["probe"]
    mapper = Mapper(centre, size, probe["resolution"])
    low = np.array([mapper.x0, mapper.y1 - mapper.height_m])
    high = np.array([mapper.x0 + mapper.width_m, mapper.y1])
    outside = [{"id": a["id"], "frame": f} for a in actors for f, box in enumerate(a["boxes"])
               if box is not None and (np.any(en.outline(box) < low) or np.any(en.outline(box) > high))]
    if outside:
        raise ValueError(f"First-frame image clips in-window participant geometry: {outside[:5]}")
    duration = (window - 1) / fps
    image = out / "map.png"
    map_png = work / "render" / task["request"]["out_png"]
    drawing = draw_overview(map_png, actors, signals, mapper, image, case_id=case_id, fps=fps,
                            frames=window, blender=blender)
    tracks = {"schema": VERSION, "case_id": case_id, "window_s": [0, 8], "base_frame_index": 0,
              "ego_identity_policy": ego_policy, "ego_geometry_source": ego_policy["ego_geometry_source"],
              "fps": fps, "frames": window, "duration_s": duration,
              "coordinate_frame": "ego camera at t=0; +x right; +y forward",
              "region_bev_m": {"centre": centre.tolist(), "size": [mapper.width_m, mapper.height_m]},
              "reference_region_bev_m": {"centre": np.asarray(lay["centre"]).tolist(),
                                         "size": np.asarray(lay["size"]).tolist()},
              "added_participants": additions, "outside_samples": outside, **drawing,
              "actors": [{"id": a["id"], "actor_id": a["actor_id"], "group": a["group"],
                          "present_at_t0": bool(a["shown"][0]), "trajectory_drawn": a["draw_trajectory"],
                          "samples": [{"frame": f, "t": f / fps,
                                       "position_m": a["track"][f].tolist() if np.isfinite(a["track"][f]).all() else None}
                                      for f in range(window)]} for a in actors]}
    write_json(out / "trajectories.json", tracks)
    write_json(out / "entities.json", {
        "schema": "drivemirror-bev-entities/1", "case_id": case_id, "fps": fps, "duration_s": duration,
        "ego_mount": mount_record, "hidden_objects": hidden,
        "actors": [actor_record(a, fps) for a in actors], "signals": [signal_record(h) for h in signals]})
    relative_task = {**task, "request": {**task["request"], "out_png": map_png.relative_to(out).as_posix()}}
    write_json(out / "render_ledger.json", {
        "version": RENDER_VERSION, "window_s": [0, 8], "actual_geometry": True, "replacement_meshes": False,
        "scene_sha256": scene_sha, "tasks": [{**relative_task, "png_sha256": sha256_file(map_png),
                                              "probe": probe}]})
    files = copy_sources(submission, out)
    up = task["request"]["up_m"][:2]
    right = [up[1], -up[0]]
    centre_world, centre_bev = task["request"]["centre_m"], task["spec"]["centre_bev_m"]
    origin = [centre_world[i] - centre_bev[0] * right[i] - centre_bev[1] * up[i] for i in range(2)]
    metadata = {"case_id": case_id, "window_s": [0, 8], "last_sample_s": duration, "fps": fps, "entity_frame_t": 0,
                "native_first_frame": probe["scene_frame"],
                "coordinate_legend": {"description": LEGEND_TEXT, "origin_world_m": origin, "right_xy": right,
                                      "forward_xy": up, "metres_per_bpy_unit": lay["export"]["scale_length"]},
                "id_lookup": ([{"id": a["id"], "bpy_actor_id": a["actor_id"]} for a in actors]
                              + [{"id": s["id"], "bpy_actor_id": s.get("actor_id")} for s in signals])}
    packet = {"schema": "drivemirror-bev-packet/1", "case_id": case_id, "metadata": metadata,
              "image": {"image": "map", "kind": IMAGE_KIND, "sha256": sha256_file(image), "panels": [], "base_t": 0,
                        "trajectory_t_range": [0, duration], "path": "map.png"},
              "files": files, "scene_sha256": scene_sha}
    write_json(out / "packet.json", packet)
    if sha256_file(scene_path) != scene_sha:
        raise RuntimeError("Submission changed while drawing the BEV")
    return tracks
