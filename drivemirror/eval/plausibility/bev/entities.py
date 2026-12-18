"""Participant footprints, trajectories, ego reference box and signal heads for the first-frame BEV.

Port of the footprint and labelling code behind the reported BEVs: per-frame convex-hull
footprints of every declared participant, root-following trajectories, the synthetic ego box from the
camera pose and the recorded camera mount, V/B/P numbering by distance, and signal-head detection
for the S labels. Constants are unchanged.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass

import cv2
import numpy as np
from scipy.spatial import ConvexHull, QhullError

from .scene import Pieces, group_of, head_noun, rigid_metres

GROUP_PREFIX = {"vehicle": "V", "two_wheeler": "B", "pedestrian": "P"}
ROOT_FOLLOW_M = 0.5
EGO_SIZE = {  # metres from the rig origin (rear axle): front, rear, half width, height
    "physicalai": (3.85, 1.05, 0.975, 1.6),
    "nuscenes": (3.2, 0.9, 0.875, 1.6),
    "navsim": (3.9, 1.05, 0.95, 1.6),
}
DEFAULT_MOUNT = (2.0, 0.0, 1.4, 0.0)  # forward, left, height (m), yaw (rad) when no calibration is known
# Participants that are regions, not bodies (a declared zebra crossing, an excavation pit).
AREA_HEADS = ("crossing", "crosswalk", "zebra", "marking", "markings", "trench", "pit", "puddle", "shadow", "manhole",
              "pothole", "excavation")
AREA_PHRASES = ("excavation", "crosswalk", "zebra crossing", "pedestrian crossing")
NOT_AREA_WORDS = ("sign", "signal", "light", "guard", "worker", "vehicle", "person")

# signal heads
LIGHT_EMISSION = 0.2
LAMP_MAX_M = 0.6
HOUSING_MARGIN_M = 0.12
HOUSING_NEAR_M = 1.0
VISOR_NEAR_M = 0.4
POLE_NEAR_M = 2.5
FACING_MIN_XY = 0.3
SAME_FACING_DEG = 30.0
SIGNAL_WORDS = re.compile(r"signal|traffic.?light|semaphore|stoplight")
LAMP_TOKENS = {"lens", "lenses", "lamp", "lamps", "bulb", "bulbs", "aperture", "apertures", "led", "leds"}
HOUSING_TOKENS = {"housing", "head", "body", "backplate", "backboard", "case", "casing", "box", "black", "inset",
                  "outer", "shell", "enclosure"}
NOT_HOUSING_TOKENS = {"pole", "mast", "upright", "support", "post", "column", "arm", "bracket", "sign", "blade", "plate",
                      "border", "face", "visor", "hood", "rim", "base", "stripe", "name", "letter", "street",
                      "restriction", "yield", "warning", "bolt", "cable", "wire", "triangle"}
VISOR_TOKENS = {"visor", "visors", "hood", "hoods", "shade", "cowl", "sunshade", "peak"}
POLE_TOKENS = {"pole", "mast", "upright", "support", "post", "column", "standard", "arm", "gantry", "boom"}
PEDESTRIAN_TOKENS = {"pedestrian", "pedestrians", "ped", "walk", "walking", "hand", "palm", "finger", "thumb",
                     "figure", "silhouette", "man", "countdown", "wait", "dontwalk"}
TRAM_WORDS = ("tram", "streetcar", "lrt", "light rail", "rail")


@dataclass
class Box:
    """Oriented rectangle in the BEV plane (metres) with a world height range."""

    centre: np.ndarray
    axes: np.ndarray  # rows: unit long axis, unit short axis
    half: np.ndarray  # half length, half width
    z: tuple
    hull: np.ndarray | None = None  # convex polygon of the footprint (participants)

    def corners(self):
        u, v = self.axes[0] * self.half[0], self.axes[1] * self.half[1]
        return np.array([self.centre + u + v, self.centre + u - v, self.centre - u - v, self.centre - u + v])

    def as_dict(self):
        return {"centre": self.centre.round(3).tolist(), "long_axis": self.axes[0].round(4).tolist(),
                "length": round(2 * float(self.half[0]), 3), "width": round(2 * float(self.half[1]), 3),
                "z": [round(float(self.z[0]), 3), round(float(self.z[1]), 3)]}


def outline(box):
    return box.hull if box.hull is not None else box.corners()


def box_from_points(xy, z):
    """Minimum-area rectangle of BEV points; long axis first."""
    corners = cv2.boxPoints(cv2.minAreaRect(np.asarray(xy, dtype=np.float32))).astype(np.float64)
    first, second = corners[1] - corners[0], corners[2] - corners[1]
    sides = [(np.linalg.norm(first), first), (np.linalg.norm(second), second)]
    sides.sort(key=lambda s: -s[0])
    axes = np.array([s[1] / s[0] if s[0] > 1e-9 else np.array([1.0, 0.0]) for s in sides])
    if np.linalg.norm(sides[0][1]) <= 1e-9:
        axes = np.array([[0.0, 1.0], [1.0, 0.0]])
    if abs(axes[0][0] * axes[1][1] - axes[0][1] * axes[1][0]) < 0.5:  # degenerate: keep it perpendicular
        axes[1] = [-axes[0][1], axes[0][0]]
    return Box(corners.mean(axis=0), axes, np.array([sides[0][0] / 2, sides[1][0] / 2]), (float(z.min()), float(z.max())))


def hull_vertices(positions):
    """Vertices of a piece's 3D convex hull (its footprint and height range are those of the hull)."""
    positions = np.asarray(positions, dtype=np.float64)
    if len(positions) <= 16:
        return positions
    try:
        return positions[ConvexHull(positions, qhull_options="QJ").vertices]
    except (QhullError, ValueError):
        return positions[:: max(1, len(positions) // 2000)]


def _matrix(arrays, node, f):
    index = arrays["node_track_index"][node]
    flat = arrays["node_tracks"][index][f] if index >= 0 else arrays["node_first_matrix"][node]
    return np.asarray(flat, dtype=np.float64).reshape(4, 4)


def to_frame(points, frame):
    origin, forward, right = frame
    delta = np.asarray(points, dtype=float)[..., :2] - origin
    return np.stack([delta @ right, delta @ forward], axis=-1)


def direction_to_frame(vector, frame):
    _, forward, right = frame
    v = np.asarray(vector, dtype=float)[..., :2]
    return np.stack([v @ right, v @ forward], axis=-1)


def rotate(v, angle):
    c, s = math.cos(angle), math.sin(angle)
    return np.array([c * v[0] - s * v[1], s * v[0] + c * v[1]])


def participant_boxes(layout):
    """{actor_id: [Box or None per output frame]} from the members' hulls."""
    export, arrays, frame = layout["export"], layout["arrays"], layout["frame"]
    unit, frames = export["scale_length"], export["frames"]
    pieces = Pieces(arrays)
    members = defaultdict(list)
    for i, node in enumerate(export["nodes"]):
        if node.get("actor"):
            members[node["actor"]].append(i)
    hulls, boxes = {}, {}
    for actor in layout["actors"]:
        row = []
        for f in range(frames):
            points = []
            for i in members.get(actor["actor_id"], []):
                if not arrays["node_visible"][i][f]:
                    continue
                piece = int(arrays["node_piece"][i][f])
                if piece not in hulls:
                    hulls[piece] = hull_vertices(pieces.get(piece)[0])
                if len(hulls[piece]):
                    m = _matrix(arrays, i, f)
                    points.append(hulls[piece] @ m[:3, :3].T + m[:3, 3])
            if points:
                world = np.concatenate(points) * unit
                xy = to_frame(world, frame)
                box = box_from_points(xy, world[:, 2])
                box.hull = cv2.convexHull(xy.astype(np.float32)).reshape(-1, 2).astype(np.float64)
                row.append(box)
            else:
                row.append(None)
        boxes[actor["actor_id"]] = row
    return boxes


def ego_boxes(layout, mount: dict | None):
    """The ego reference box per frame from the submission camera and the rig's camera mount."""
    if mount:
        forward_m, left_m, height_m = mount["camera_forward_m"], mount["camera_left_m"], mount["camera_height_m"]
        yaw, dataset, source = mount["camera_yaw_rad"], mount["dataset"], mount.get("source", "calibration")
    else:
        (forward_m, left_m, height_m, yaw), dataset, source = DEFAULT_MOUNT, "physicalai", "default mount (no calibration)"
    front, rear, half_width, car_height = EGO_SIZE.get(dataset, EGO_SIZE["physicalai"])
    frame, boxes = layout["frame"], []
    for pose in layout["poses"]:
        camera = to_frame(pose[:3, 3], frame)
        look = direction_to_frame(-pose[:3, 2], frame)
        look = look / max(np.linalg.norm(look), 1e-9)
        ahead = rotate(look, -yaw)
        left = np.array([-ahead[1], ahead[0]])
        origin = camera - forward_m * ahead - left_m * left
        ground = pose[2, 3] - height_m
        boxes.append(Box(origin + (front - rear) / 2 * ahead, np.array([ahead, -left]),
                         np.array([(front + rear) / 2, half_width]), (ground, ground + car_height)))
    return boxes, {"camera_forward_m": round(forward_m, 3), "camera_left_m": round(left_m, 3),
                   "camera_height_m": round(height_m, 3), "camera_yaw_deg": round(math.degrees(yaw), 2),
                   "size_m": {"front": front, "rear": rear, "width": 2 * half_width, "height": car_height},
                   "dataset": dataset, "source": source}


def motion_track(layout, actor_id, centres):
    """(track, source): the actor root's origin when it carries the geometry, else the footprint centres."""
    record = layout["export"]["actors"].get(actor_id)
    shown = np.isfinite(centres).all(axis=1)
    if record is None or shown.sum() < 3:
        return centres, "footprint"
    unit = layout["export"]["scale_length"]
    roots = to_frame(np.array([rigid_metres(m, unit)[:3, 3] for m in record["matrix_world"]]), layout["frame"])
    offset = centres[shown] - roots[shown]
    if np.ptp(offset, axis=0).max() > ROOT_FOLLOW_M:
        return centres, "footprint"
    track = np.full_like(centres, np.nan)
    track[shown] = roots[shown] + np.median(offset, axis=0)
    return track, "root"


def area_like(actor):
    text = (actor.get("category") or actor.get("actor_id") or "").lower()
    if not text or any(w in text for w in NOT_AREA_WORDS):
        return False
    return head_noun(text) in AREA_HEADS or any(phrase in text for phrase in AREA_PHRASES)


def participants(layout, boxes, ego, centre, size):
    """Vehicles, two-wheelers, pedestrians and the ego with IDs, footprints and tracks.

    Participants never inside the (centre, size) region are left out; IDs number each group by the
    distance of the first shown footprint centre from the origin (V1, V2, ... / B1 ... / P1 ...).
    """
    frames = layout["export"]["frames"]
    moving_ids = {a["actor_id"] for a in layout["moving"]}
    low = np.asarray(centre, dtype=float) - np.asarray(size, dtype=float) / 2
    high = np.asarray(centre, dtype=float) + np.asarray(size, dtype=float) / 2
    found = []
    for actor in layout["actors"]:
        actor_id = actor["actor_id"]
        group = "area" if area_like(actor) else group_of(actor)
        row = boxes.get(actor_id) or []
        shown = np.array([b is not None for b in row], dtype=bool)
        if group not in GROUP_PREFIX or not shown.any():
            continue
        centres = np.array([b.centre if b is not None else [np.nan, np.nan] for b in row])
        inside = shown & np.all((centres >= low) & (centres <= high), axis=1)
        if not inside.any():
            continue
        track = motion_track(layout, actor_id, centres)[0] if actor_id in moving_ids else centres
        found.append({"actor_id": actor_id, "group": group, "category": actor.get("category"), "boxes": row,
                      "shown": shown, "track": track})
    for item in found:
        first = int(np.argmax(item["shown"]))
        item["first_frame"] = first
        item["distance"] = float(np.linalg.norm(item["boxes"][first].centre))
    numbered = []
    for group, prefix in GROUP_PREFIX.items():
        members = sorted((a for a in found if a["group"] == group), key=lambda a: a["distance"])
        for k, item in enumerate(members, start=1):
            item["id"] = f"{prefix}{k}"
            numbered.append(item)
    centres = np.array([b.centre for b in ego])
    numbered.insert(0, {"actor_id": "ego", "id": "E", "group": "ego", "category": "ego", "boxes": list(ego),
                        "shown": np.ones(frames, dtype=bool), "track": centres, "first_frame": 0, "distance": 0.0})
    return numbered


# ---------------------------------------------------------------- signal heads


class UnionFind:
    def __init__(self, n):
        self.parent = list(range(n))

    def find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a, b):
        self.parent[self.find(a)] = self.find(b)

    def groups(self):
        found = defaultdict(list)
        for i in range(len(self.parent)):
            found[self.find(i)].append(i)
        return list(found.values())


def tokens(text):
    return set(re.findall(r"[a-z]+", (text or "").lower()))


def _world_vertices(arrays, pieces, node, unit):
    frames = arrays["node_visible"].shape[1]
    visible = np.flatnonzero(arrays["node_visible"][node])
    f = int(visible[0]) if len(visible) else 0
    positions = pieces.get(int(arrays["node_piece"][node][f]))[0]
    if not len(positions):
        return None, f
    m = _matrix(arrays, node, min(f, frames - 1))
    return (positions.astype(np.float64) @ m[:3, :3].T + m[:3, 3]) * unit, f


def node_emission(arrays, materials, node):
    """Brightest emission RGB per frame over a node's material slots."""
    frames = arrays["node_visible"].shape[1]
    out = np.zeros((frames, 3))
    index = arrays["material_track_index"]
    for m in node.get("materials") or []:
        if m is None or m < 0:
            continue
        if index[m] >= 0:
            values = np.asarray(arrays["material_tracks"][index[m]][:, 3:6], dtype=float)
        else:
            values = np.broadcast_to(np.asarray(materials[m].get("emission") or (0.0, 0.0, 0.0), dtype=float), (frames, 3))
        brighter = values.max(axis=1) > out.max(axis=1)
        out[brighter] = values[brighter]
    return out


def _part(arrays, pieces, materials, i, node, unit):
    world, f = _world_vertices(arrays, pieces, i, unit)
    if world is None or not len(world):
        return None
    low, high = world.min(axis=0), world.max(axis=0)
    centre = (low + high) / 2
    spread = world - world.mean(axis=0)
    values, vectors = np.linalg.eigh(np.cov(spread.T)) if len(world) >= 4 else (np.zeros(3), np.eye(3))
    values = np.sqrt(np.maximum(values, 0))
    flat = len(world) >= 4 and values[1] > 1e-6 and values[0] / values[1] < 0.3
    emission = node_emission(arrays, materials, node)
    name = node["name"].split("/")[-1]
    size = high - low
    return {"node": i, "name": name, "tokens": tokens(name), "low": low, "high": high, "centre": centre, "size": size,
            "volume": float(np.prod(np.maximum(size, 1e-3))), "normal": vectors[:, 0] if flat else None,
            "emission": emission, "emits": bool(emission.max() >= LIGHT_EMISSION), "first_frame": f}


def _facing(lamp, housing, visors, poles, root_minus_y):
    """Unit facing 3-vector (or None) of one lamp."""
    normal = lamp["normal"]

    def signed(direction):
        if normal is not None and abs(normal @ direction) > 0.005:
            return normal * np.sign(normal @ direction)
        flat = np.array([direction[0], direction[1], 0.0])
        if normal is None and np.linalg.norm(flat) > 0.03:
            return flat / np.linalg.norm(flat)
        return None

    if housing is not None:
        facing = signed(lamp["centre"] - housing["centre"])
        if facing is not None:
            return facing
    near = [v for v in visors if np.linalg.norm(v["centre"] - lamp["centre"]) <= VISOR_NEAR_M]
    if near:
        facing = signed(np.sum([v["centre"] - lamp["centre"] for v in near], axis=0))
        if facing is not None:
            return facing
    near = [p for p in poles if np.linalg.norm((p["centre"] - lamp["centre"])[:2]) <= POLE_NEAR_M]
    if near:
        pole = min(near, key=lambda p: np.linalg.norm((p["centre"] - lamp["centre"])[:2]))
        offset = lamp["centre"] - pole["centre"]
        offset[2] = 0.0
        facing = signed(offset)
        if facing is not None:
            return facing
    return root_minus_y


def _housing_of(lamp, named, generic):
    for housings in (named, generic):
        inside = [h for h in housings if np.all(lamp["centre"] >= h["low"] - HOUSING_MARGIN_M)
                  and np.all(lamp["centre"] <= h["high"] + HOUSING_MARGIN_M)]
        if inside:
            return min(inside, key=lambda h: h["volume"])
    for housings in (named, generic):
        near = [h for h in housings if np.linalg.norm(h["centre"] - lamp["centre"]) <= HOUSING_NEAR_M]
        if near:
            return min(near, key=lambda h: np.linalg.norm(h["centre"] - lamp["centre"]))
    return None


def _horizontal(vector):
    flat = np.array([vector[0], vector[1]], dtype=float)
    norm = np.linalg.norm(flat)
    return flat / norm if norm > 1e-9 else flat


def _heads(placed):
    """Lamps grouped into heads: one housing and one facing (within SAME_FACING_DEG), else nearby lamps."""
    cos = math.cos(math.radians(SAME_FACING_DEG))
    union = UnionFind(len(placed))
    for i, (lamp_i, housing_i, facing_i) in enumerate(placed):
        for j in range(i + 1, len(placed)):
            lamp_j, housing_j, facing_j = placed[j]
            same_way = (facing_i is not None and facing_j is not None
                        and _horizontal(facing_i) @ _horizontal(facing_j) >= cos)
            if housing_i is not None and housing_j is not None:
                if housing_i["node"] == housing_j["node"] and (same_way or facing_i is None or facing_j is None):
                    union.union(i, j)
            elif np.linalg.norm(lamp_i["centre"] - lamp_j["centre"]) <= 0.5 and (same_way or facing_i is None):
                union.union(i, j)
    return [[placed[i] for i in members] for members in union.groups()]


def _head_record(head, owner, declared, info, frame, ground):
    lamps = [lamp for lamp, *_ in head]
    housing = next((h for _, h, _ in head if h is not None), None)
    centre = np.mean([lamp["centre"] for lamp in lamps], axis=0)
    names = " ".join([lamp["name"] for lamp in lamps] + ([housing["name"]] if housing else []))
    text = f"{owner} {info.get('category') or ''} {info.get('root_object') or ''} {names}".lower()
    category = (info.get("category") or "").lower()
    if tokens(names) & PEDESTRIAN_TOKENS or re.search(r"pedestrian|walk", owner.lower()):
        kind = "pedestrian"
    elif "vehicle" in tokens(names):
        kind = "vehicle"
    elif "pedestrian" in category:
        kind = "pedestrian"
    elif any(word in text for word in TRAM_WORDS):
        kind = "tram"
    elif len(lamps) == 2 and centre[2] - ground < 3.5:
        kind = "pedestrian"
    else:
        kind = "vehicle"
    return {"actor_id": owner if declared else None, "owner": owner, "declared": declared, "kind": kind,
            "position_m": to_frame(centre[None], frame)[0], "height_m": round(float(centre[2] - ground), 2),
            "lamps": len(lamps), "housing": housing["name"] if housing else None}


def signal_heads(layout, ground_z=None):
    """Signal heads of the scene (declared signal actors and signal-named objects), numbered S1, S2, ... by distance."""
    export, arrays, frame = layout["export"], layout["arrays"], layout["frame"]
    unit = export["scale_length"]
    nodes, materials = export["nodes"], export["materials"]
    pieces = Pieces(arrays)
    groups, declared = defaultdict(list), {}
    infos = {a["actor_id"]: a for a in layout["actors"]}
    for i, node in enumerate(nodes):
        actor_id = node.get("actor")
        if actor_id:
            info = infos.get(actor_id, {})
            text = f"{actor_id} {info.get('category') or ''} {info.get('root_object') or ''}".lower()
            if group_of(info) == "infrastructure" and SIGNAL_WORDS.search(text):
                groups[actor_id].append(i)
                declared[actor_id] = True
        elif SIGNAL_WORDS.search(f"{node.get('owner') or ''} {node['name']}".lower()):
            key = "undeclared:" + str(node.get("owner") or node["name"])
            groups[key].append(i)
            declared[key] = False
    heads = []
    for owner, members in groups.items():
        parts = [p for p in (_part(arrays, pieces, materials, i, nodes[i], unit) for i in members) if p is not None]
        lamps = [p for p in parts if p["size"].max() <= LAMP_MAX_M and not p["tokens"] & VISOR_TOKENS
                 and (p["emits"] or p["tokens"] & LAMP_TOKENS)]
        lamp_ids = {p["node"] for p in lamps}
        visors = [p for p in parts if p["tokens"] & VISOR_TOKENS and p["node"] not in lamp_ids]
        poles = [p for p in parts if p["tokens"] & POLE_TOKENS and p["node"] not in lamp_ids]
        housings = [p for p in parts if p["node"] not in lamp_ids and p["tokens"] & HOUSING_TOKENS
                    and not p["tokens"] & NOT_HOUSING_TOKENS and 0.2 <= p["size"].max() <= 2.5
                    and p["size"].min() >= 0.04]
        generic = [p for p in parts if p["node"] not in lamp_ids and not p["tokens"] & (VISOR_TOKENS | POLE_TOKENS)
                   and not p["tokens"] & NOT_HOUSING_TOKENS and 0.2 <= p["size"].max() <= 2.0
                   and p["size"].min() >= 0.04 and p not in housings]
        root_minus_y = None
        record = export["actors"].get(owner)
        if record is not None:
            m = np.asarray(record["matrix_world"][0], dtype=float).reshape(4, 4)
            axis = -m[:3, 1]
            root_minus_y = axis / max(np.linalg.norm(axis), 1e-12)
        placed = []
        for lamp in lamps:
            housing = _housing_of(lamp, housings, generic)
            placed.append([lamp, housing, _facing(lamp, housing, visors, poles, root_minus_y)])
        for item in placed:  # figures, arrows and rims follow the lens discs of their housing
            lamp, housing, facing = item
            if lamp["normal"] is not None or housing is None or facing is None:
                continue
            discs = [f for other, h, f in placed if h is housing and other["normal"] is not None and f is not None
                     and _horizontal(f) @ _horizontal(facing) > 0]
            if discs:
                item[2] = np.sum(discs, axis=0) / len(discs)
        placed = [tuple(item) for item in placed]
        ground = ground_z if ground_z is not None else min(float(p["low"][2]) for p in parts) if parts else 0.0
        for head in _heads(placed):
            heads.append(_head_record(head, owner, declared[owner], infos.get(owner, {}), frame, ground))
    heads.sort(key=lambda h: float(np.linalg.norm(h["position_m"])))
    for k, head in enumerate(heads, start=1):
        head["id"] = f"S{k}"
    return heads
