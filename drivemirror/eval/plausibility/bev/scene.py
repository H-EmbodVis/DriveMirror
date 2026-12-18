"""Host-side scene export and BEV frame for the plausibility renderer.

Port of the scene export and BEV layout used for the reported
first-frame BEVs: Blender export probe runner, piece arrays, actor/camera overlays, the BEV frame
(origin = first-frame camera ground position, +y = first-frame camera forward, +x = right, metres),
participant grouping keywords and the overhead-occluder rule. Constants are unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from drivemirror.common.io import read_json, write_json

HERE = Path(__file__).resolve().parent
EXPORT_PROBE = HERE / "blender" / "export_probe.py"
RENDER_PROBE = HERE / "blender" / "render_probe.py"

MARGIN_M = 12.0  # around the ego path and participants
MAX_REACH_M = 70.0  # participants farther than this from the ego path's box do not widen the reference region
MIN_SIZE_M = 40.0
MOVING_M = 1.0  # participants whose path is at least this long are treated as moving
OCCLUDER_SHARE = 0.5  # backdrops that cover this share of the region from above (sky domes) are hidden
BACKDROP_HEIGHT_M = 25.0  # static objects this tall and BACKDROP_WIDTH_M wide with at least
BACKDROP_WIDTH_M = 150.0  # BACKDROP_SIDE_AREA_M2 of sideways-facing surface (sky domes, backdrop cards, huge
BACKDROP_SIDE_AREA_M2 = 1000.0  # facades) form the backdrop layer
EXPORT_THREADS = 8

KEYWORDS = (  # first match wins; whole words in the category, then any part of the actor id
    ("other", ("horse", "dog", "animal", "deer", "cow", "sheep", "bird", "cat")),
    ("two_wheeler", ("cyclist", "bicycle", "bike", "scooter", "motorcycle", "moped", "rider")),
    ("pedestrian", ("pedestrian", "person", "people", "walker", "observer", "officer", "worker", "child",
                    "woman", "man", "crowd", "human", "jogger", "infant", "toddler", "stroller", "pram",
                    "pushchair", "buggy", "wheelchair", "firefighter", "fireman", "responder", "paramedic",
                    "bystander", "policeman", "adult", "girl", "boy")),
    ("infrastructure", ("signal", "light", "sign", "cone", "barrier", "post", "bollard", "planter", "bin",
                        "pole", "board", "marker", "drum", "barricade", "tram stop", "bus stop", "shelter",
                        "furniture", "kiosk", "bench", "booth", "hydrant", "mailbox", "guardrail", "guard rail",
                        "railing", "fence", "crash barrier")),
    ("vehicle", ("vehicle", "car", "suv", "van", "truck", "bus", "tram", "taxi", "sedan", "hatchback",
                 "pickup", "minibus", "ambulance", "police", "fire", "trailer", "semi", "lorry", "coach")),
)
INFRASTRUCTURE_HEADS = {"sign", "signal", "light", "pole", "post", "board", "bollard", "cone", "barrier", "marker",
                        "barricade", "drum", "planter", "bin", "shelter", "kiosk", "bench", "station", "rack", "dock",
                        "stand"}
PREPOSITIONS = frozenset({"on", "at", "in", "near", "by", "beside", "with", "of", "along", "across", "behind", "under",
                          "over", "for", "from", "to"})


# ---------------------------------------------------------------- Blender


def blender_binary(explicit: str | os.PathLike | None = None) -> str:
    """Blender executable: --blender, $BLENDER, else `blender` on PATH (Blender 5.2.2 was used)."""
    return str(explicit or os.environ.get("BLENDER") or shutil.which("blender") or "blender")


def blender_env() -> dict[str, str]:
    """The environment for Blender subprocesses, without preloads that break its bundled libraries."""
    return {k: v for k, v in os.environ.items() if k not in ("LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME")}


def blake(path: Path) -> str:
    return hashlib.blake2b(Path(path).read_bytes(), digest_size=8).hexdigest()


def run_probe(blender: str, scene: Path, probe: Path, request: dict, workdir: Path, *, threads: int,
              timeout: float, extra: tuple[str, ...] = ()) -> dict:
    workdir.mkdir(parents=True, exist_ok=True)
    mode = request.get("mode", "probe")
    request_path, output_path = workdir / f"{mode}_request.json", workdir / f"{mode}_probe.json"
    write_json(request_path, request)
    output_path.unlink(missing_ok=True)
    command = [blender, "--factory-startup", *extra, "-b", str(Path(scene).resolve()), "-t", str(threads),
               "--python-exit-code", "2", "--python", str(probe), "--", str(request_path.resolve()), str(output_path.resolve())]
    with (workdir / f"{mode}_blender.log").open("w") as log:
        # cwd = workdir: output paths in the request are relative to it, so the saved request stays portable
        result = subprocess.run(command, cwd=workdir, stdout=log, stderr=subprocess.STDOUT, timeout=timeout, check=False,
                                env=blender_env())
    if result.returncode or not output_path.exists():
        raise RuntimeError(f"Blender {mode} probe failed ({result.returncode}); see {mode}_blender.log in the {workdir.name}/ folder")
    return read_json(output_path)


def export_scene(scene: Path, workdir: Path, *, frames: int, actors: list[dict], blender: str,
                 refresh: bool = False, timeout: float = 3600) -> tuple[dict, dict[str, np.ndarray]]:
    """Run the export probe once per scene state and request; returns (probe json, npz arrays)."""
    scene, workdir = Path(scene).resolve(), Path(workdir)
    stat = scene.stat()
    request = {"mode": "export", "frames": int(frames),
               "actors": [{"actor_id": a["actor_id"], "root_object": a["root_object"]} for a in actors],
               "subdivision": "render", "out_npz": "export.npz"}  # relative to workdir (the probe's cwd)
    state = {"scene_size": stat.st_size, "scene_mtime_ns": stat.st_mtime_ns, "probe": blake(EXPORT_PROBE),
             "request": request}
    receipt = workdir / "state.json"
    if refresh or not (receipt.is_file() and read_json(receipt) == state and (workdir / "export_probe.json").is_file()):
        receipt.unlink(missing_ok=True)
        run_probe(blender, scene, EXPORT_PROBE, request, workdir,
                  threads=int(os.environ.get("DRIVEMIRROR_BLENDER_THREADS", EXPORT_THREADS)), timeout=timeout)
        write_json(receipt, state)
    with np.load(workdir / "export.npz") as data:
        arrays = {k: data[k] for k in data.files}
    return read_json(workdir / "export_probe.json"), arrays


# ---------------------------------------------------------------- piece arrays


def bake(positions, normals, matrix):
    """Positions and int8 normals of a piece in the space of `matrix` (4x4)."""
    linear = matrix[:3, :3]
    baked = positions.astype(np.float64) @ linear.T + matrix[:3, 3]
    try:
        normal_matrix = np.linalg.inv(linear).T
    except np.linalg.LinAlgError:
        normal_matrix = linear
    turned = (normals.astype(np.float64) / 127.0) @ normal_matrix.T
    turned /= np.maximum(np.linalg.norm(turned, axis=1, keepdims=True), 1e-12)
    return baked.astype(np.float32), np.clip(np.round(turned * 127), -127, 127).astype(np.int8)


class Pieces:
    """Views into the probe's concatenated piece arrays."""

    def __init__(self, arrays):
        self.a = arrays
        self.vo, self.io = arrays["piece_vertex_offset"], arrays["piece_index_offset"]

    def __len__(self):
        return len(self.vo) - 1

    def get(self, p):
        v0, v1, i0, i1 = self.vo[p], self.vo[p + 1], self.io[p], self.io[p + 1]
        return (self.a["positions"][v0:v1], self.a["normals"][v0:v1],
                self.a["indices"][i0:i1].reshape(-1, 3), self.a["triangle_slots"][i0 // 3: i1 // 3])


def side_area(positions, triangles):
    """Surface area weighted by 1 - |normal z|: the part that faces sideways (walls, cards, domes)."""
    a, b, c = (positions[triangles[:, k]].astype(np.float64) for k in range(3))
    normals = np.cross(b - a, c - a)
    return float((np.linalg.norm(normals, axis=1) - np.abs(normals[:, 2])).sum() / 2)


def plan_area(positions, triangles):
    """Area the surface covers seen from straight above (larger of up- and down-facing projections)."""
    a, b, c = (positions[triangles[:, k]].astype(np.float64) for k in range(3))
    z = np.cross(b - a, c - a)[:, 2]
    return float(max(z[z > 0].sum(), -z[z < 0].sum()) / 2)


def is_backdrop(baked, triangles, unit):
    extent = (baked.max(axis=0) - baked.min(axis=0)) * unit
    return bool(extent[2] > BACKDROP_HEIGHT_M and max(extent[0], extent[1]) > BACKDROP_WIDTH_M
                and side_area(baked, triangles) * unit**2 >= BACKDROP_SIDE_AREA_M2)


def static_nodes(arrays):
    """Nodes that never move, change shape or disappear."""
    visible, node_piece, track_index = arrays["node_visible"], arrays["node_piece"], arrays["node_track_index"]
    return [i for i in range(len(visible)) if track_index[i] < 0 and visible[i].all() and len(np.unique(node_piece[i])) == 1]


def backdrop_nodes(export, arrays):
    pieces, unit = Pieces(arrays), export.get("scale_length", 1.0)
    first = arrays["node_first_matrix"].astype(np.float64).reshape(-1, 4, 4)
    found = []
    for i in static_nodes(arrays):
        positions, normals, triangles, _ = pieces.get(int(arrays["node_piece"][i][0]))
        if len(triangles) and is_backdrop(bake(positions, normals, first[i])[0], triangles, unit):
            found.append(i)
    return found


def overhead_occluders(export, arrays, region_area_m2):
    """Owners of backdrop-layer nodes that would cover the map from above (sky domes, ceilings)."""
    pieces, unit = Pieces(arrays), export.get("scale_length", 1.0)
    first = arrays["node_first_matrix"].astype(np.float64).reshape(-1, 4, 4)
    owners = set()
    for i in backdrop_nodes(export, arrays):
        positions, normals, triangles, _ = pieces.get(int(arrays["node_piece"][i][0]))
        baked = bake(positions, normals, first[i])[0]
        if plan_area(baked, triangles) * unit**2 >= OCCLUDER_SHARE * region_area_m2:
            owners.add(export["nodes"][i]["owner"])
    return sorted(owners)


def rigid_metres(matrix, unit):
    """A Blender world matrix (possibly scaled) as a rigid pose with its translation in metres."""
    matrix = np.asarray(matrix, dtype=np.float64).reshape(4, 4)
    u, _, vt = np.linalg.svd(matrix[:3, :3])
    rotation = u @ vt
    if np.linalg.det(rotation) < 0:
        rotation = u @ np.diag([1, 1, -1]) @ vt
    pose = np.eye(4)
    pose[:3, :3], pose[:3, 3] = rotation, matrix[:3, 3] * unit
    return pose


def camera_poses(export):
    unit = export["scale_length"]
    return np.array([rigid_metres(c["matrix_world"], unit) for c in export["camera"]])


def actor_overlay(export, arrays, pieces, world):
    """Per-frame centre (metres) of each declared actor's shown geometry, else its root origin."""
    unit, frames = export["scale_length"], export["frames"]
    visible, node_piece = arrays["node_visible"], arrays["node_piece"]
    track_index, tracks = arrays["node_track_index"], arrays["node_tracks"]
    first = arrays["node_first_matrix"].astype(np.float64)
    bounds = {}

    def local_box(p):
        if p not in bounds:
            positions = pieces.get(p)[0]
            bounds[p] = (positions.min(axis=0), positions.max(axis=0)) if len(positions) else None
        return bounds[p]

    members = {}
    for i, node in enumerate(export["nodes"]):
        if node.get("actor"):
            members.setdefault(node["actor"], []).append(i)
    described = {a["actor_id"]: a for a in world.get("actors", [])}
    actors = []
    corners = np.array([[x, y, z, 1.0] for x in (0, 1) for y in (0, 1) for z in (0, 1)])
    for actor_id, record in export["actors"].items():
        roots = np.array([rigid_metres(m, unit)[:3, 3] for m in record["matrix_world"]])
        centres, shown = roots.copy(), np.zeros(frames, dtype=bool)
        for f in range(frames):
            low, high = np.full(3, np.inf), np.full(3, -np.inf)
            for i in members.get(actor_id, []):
                if not visible[i][f]:
                    continue
                box = local_box(int(node_piece[i][f]))
                if box is None:
                    continue
                matrix = (tracks[track_index[i]][f] if track_index[i] >= 0 else first[i]).reshape(4, 4)
                span = np.where(corners[:, :3] > 0, box[1], box[0])
                world_corners = np.c_[span, np.ones(8)] @ matrix.T
                low, high = np.minimum(low, world_corners[:, :3].min(0)), np.maximum(high, world_corners[:, :3].max(0))
            if np.isfinite(low).all():
                centres[f], shown[f] = (low + high) / 2 * unit, True
        info = described.get(actor_id, {})
        actors.append({"actor_id": actor_id, "root_object": record["root_object"], "category": info.get("category"),
                       "role": info.get("role"), "semantic_type": info.get("semantic_type"),
                       "positions": centres.round(4).tolist(), "geometry_shown": shown.astype(int).tolist()})
    return actors


# ---------------------------------------------------------------- grouping


def head_noun(text):
    """Last word before any preposition: "person on sidewalk" -> person, "pedestrian crossing sign" -> sign."""
    words = re.findall(r"[a-z]+", str(text or "").lower())
    for k, word in enumerate(words):
        if k and word in PREPOSITIONS:
            words = words[:k]
            break
    return words[-1] if words else ""


def _mentions(text, words, whole):
    if whole:  # "firefighter" is not a fire engine, "woman" is not "man"
        return any(re.search(rf"(?<![a-z]){re.escape(word)}(?:e?s)?(?![a-z])", text) for word in words)
    return any(word in text for word in words)


def group_of(actor):
    """vehicle | two_wheeler | pedestrian | infrastructure | other, from category, actor id and semantic type."""
    for field in (actor.get("category") or "", actor.get("actor_id") or ""):
        head = head_noun(field)
        if head:
            if head in INFRASTRUCTURE_HEADS or (head.endswith("s") and head[:-1] in INFRASTRUCTURE_HEADS):
                return "infrastructure"
            break
    for field, whole in ((actor.get("category"), True), (actor.get("actor_id"), False), (actor.get("semantic_type"), True)):
        text = (field or "").lower()
        for group, words in KEYWORDS:
            if _mentions(text, words, whole):
                return group
    return "other"


# ---------------------------------------------------------------- frame and region


def ego_frame(camera_pose):
    """(origin xy, forward, right) of the BEV frame from the submission camera's first pose (metres)."""
    pose = np.asarray(camera_pose, dtype=float)
    forward = -pose[:3, 2]  # Blender cameras look down their local -Z
    flat = forward[:2]
    if np.linalg.norm(flat) < 1e-6:
        flat = pose[:2, 1]
    flat = flat / np.linalg.norm(flat)
    return pose[:2, 3].copy(), flat, np.array([flat[1], -flat[0]])


def to_bev(points, frame):
    origin, forward, right = frame
    delta = np.asarray(points, dtype=float)[..., :2] - origin
    return np.stack([delta @ right, delta @ forward], axis=-1)


def from_bev(points, frame):
    origin, forward, right = frame
    points = np.asarray(points, dtype=float)
    return origin + points[..., :1] * right + points[..., 1:2] * forward


def path_length(points):
    points = np.asarray(points, dtype=float)
    return float(np.linalg.norm(np.diff(points, axis=0), axis=1).sum()) if len(points) > 1 else 0.0


def bev_region(ego, others, margin=MARGIN_M, reach=MAX_REACH_M, minimum=MIN_SIZE_M):
    """(centre, size): the ego path and the participants within `reach` of its box (reference region)."""
    ego = np.asarray(ego, dtype=float).reshape(-1, 2)
    low, high = ego.min(axis=0), ego.max(axis=0)
    limit_low, limit_high = low - reach, high + reach
    for points in others:
        points = np.asarray(points, dtype=float).reshape(-1, 2)
        if len(points):
            low = np.minimum(low, np.clip(points.min(axis=0), limit_low, limit_high))
            high = np.maximum(high, np.clip(points.max(axis=0), limit_low, limit_high))
    low, high = low - margin, high + margin
    size = np.maximum(high - low, minimum)
    return (low + high) / 2, size


class Mapper:
    """BEV metres <-> pixels of the rendered image (image up = +y, right = +x)."""

    def __init__(self, centre, size, resolution):
        width_px, height_px = resolution
        span = max(size)
        self.width_m = span if width_px >= height_px else span * width_px / height_px
        self.height_m = span if height_px > width_px else span * height_px / width_px
        self.x0, self.y1 = centre[0] - self.width_m / 2, centre[1] + self.height_m / 2
        self.scale = width_px / self.width_m

    def __call__(self, points):
        points = np.asarray(points, dtype=float)
        return np.stack([(points[..., 0] - self.x0) * self.scale, (self.y1 - points[..., 1]) * self.scale], axis=-1)


def layout(scene: Path, world: dict, *, frames: int, blender: str, workdir: Path, refresh: bool = False) -> dict[str, Any]:
    """The scene in the BEV frame: export, camera, participants (moving / static) and the reference region."""
    declared = [a for a in world.get("actors", []) if a.get("actor_id") and a.get("root_object")]
    export, arrays = export_scene(scene, workdir, frames=frames, actors=declared, blender=blender, refresh=refresh)
    poses = camera_poses(export)
    fps = export["fps"]
    frame = ego_frame(poses[0])
    ego = to_bev(poses[:, :3, 3], frame)
    actors = actor_overlay(export, arrays, Pieces(arrays), world)
    moving, static = [], []
    for actor in actors:
        positions = np.asarray(actor["positions"], dtype=float)
        shown = np.asarray(actor["geometry_shown"], dtype=bool)
        path = to_bev(positions[shown] if shown.any() else positions, frame)
        item = {"actor_id": actor["actor_id"], "start": path[0].tolist(), "path_length_m": round(path_length(path), 2)}
        if item["path_length_m"] >= MOVING_M:
            moving.append({**item, "path": path})
        else:
            static.append(item)
    centre, size = bev_region(ego, [a["path"] for a in moving] + [[a["start"] for a in static]])
    return {"scene": Path(scene).resolve(), "world": world, "export": export, "arrays": arrays, "poses": poses,
            "fps": fps, "frame": frame, "ego": ego, "actors": actors, "moving": moving, "static": static,
            "centre": centre, "size": size}


def json_default(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(type(value))


def dumps(value) -> str:
    return json.dumps(value, default=json_default)
