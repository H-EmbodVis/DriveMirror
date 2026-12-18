"""Virtual-LiDAR Chamfer distance against recorded LiDAR returns (port of the benchmark's geometry metric).

Protocol (version ``drivemirror-point-chamfer-v6.1-navsim-ego-no-self``, reproduced exactly):

* Checkpoints: 0, 2, 4, 6 s and the last delivered frame (real ``render.mp4`` PTS); each maps to the
  nearest reference-video frame, whose recorded returns form the reference cloud (camera frame).
* Rays: every finite recorded return farther than 0.5 m from the LiDAR origin (full 360 degrees,
  including returns beyond 50 m) plus "no-return" rays on an 8 px image grid that lie inside the
  LiDAR's elevation span (0.5-99.5 percentile of in-view returns) and more than 1 degree from every
  in-view return. No-return hits only take part in the occlusion test; they never enter the candidate
  cloud. The rays are cast in Blender from the LiDAR mounted on the agent's camera.
* Scopes: both clouds are clipped independently to 0.5 < |p - o| <= 50 m around the LiDAR origin o.
  ``front_visible`` (the reported CD) further keeps points inside the recorded front image (z > 0) and
  not occluded: a point is dropped when a point of the same cloud within 2 px is nearer by more than
  max(0.5 m, 5 %).
* CD = (mean_a min(d_a, 5) + mean_r min(d_r, 5)) / 2 (non-squared Euclidean). An empty virtual scan
  receives the 5 m cap. Frames with fewer than 50 reference points are undefined; the case value is
  the mean over defined frames and the agent value the mean over cases.
"""

from __future__ import annotations

from typing import Any

import numpy as np

VERSION = "drivemirror-point-chamfer-v6.1-navsim-ego-no-self"
DEFAULT_TIMES = (0.0, 2.0, 4.0, 6.0)  # plus the actual last output frame
CAP_M = 5.0
THRESHOLDS_M = (0.5, 1.0)
MAX_RANGE_M = 50.0  # from the LiDAR origin, on both clouds
SCOPES = ("front_visible", "full")
MIN_LIDAR_RANGE_M = 0.5
NO_RETURN_GRID_PX = 8
OCCLUSION_RADIUS_PX = 2
OCCLUSION_ABSOLUTE_M = 0.5
OCCLUSION_RELATIVE = 0.05
NO_RETURN_MIN_ANGLE_DEG = 1.0
MIN_FRAME_POINTS = 50  # fewer reference returns leave the frame undefined
SUMMARY_KEYS = (
    "chamfer_m",
    "accuracy_mean_m",
    "completeness_mean_m",
    "fscore_0.5m",
    "fscore_1m",
    "ray_hit_fraction",
    "median_distance_ratio_reference_over_candidate",
    "median_abs_range_error_m",
    "built_where_lidar_saw_nothing_fraction",
)


def in_frustum(points, camera, *, origin=None, max_range_m=MAX_RANGE_M, min_depth_m=0.0):
    """Inside the recorded image, in front of the camera, within ``max_range_m`` of ``origin``."""
    points = np.asarray(points, dtype=float).reshape(-1, 3)
    origin = np.zeros(3) if origin is None else np.asarray(origin)
    return (
        camera.in_image(camera.project(points))
        & (points[:, 2] > min_depth_m)
        & (np.linalg.norm(points - origin, axis=1) <= max_range_m)
    )


def camera_visible(points, camera):
    """Points of one cloud not clearly behind a nearer point of it within OCCLUSION_RADIUS_PX (sparse z-buffer)."""
    from scipy.ndimage import minimum_filter

    points = np.asarray(points, dtype=float).reshape(-1, 3)
    if not len(points):
        return np.zeros(0, dtype=bool)
    pixel = np.floor(camera.project(points)).astype(np.int64)
    distance = np.linalg.norm(points, axis=1)
    nearest = np.full((camera.height, camera.width), np.inf)
    np.minimum.at(nearest, (pixel[:, 1], pixel[:, 0]), distance)
    size = 2 * OCCLUSION_RADIUS_PX + 1
    local = minimum_filter(nearest, size=size, mode="constant", cval=np.inf)[pixel[:, 1], pixel[:, 0]]
    return distance <= local + np.maximum(OCCLUSION_ABSOLUTE_M, OCCLUSION_RELATIVE * local)


def chamfer(reference, candidate, cap=CAP_M, thresholds=THRESHOLDS_M) -> dict[str, Any]:
    """Truncated two-way nearest-neighbour distances and F-scores (metres)."""
    from scipy.spatial import cKDTree

    reference = np.asarray(reference, dtype=float).reshape(-1, 3)
    candidate = np.asarray(candidate, dtype=float).reshape(-1, 3)
    if not len(reference):
        raise ValueError("Chamfer distance needs reference points")
    out: dict[str, Any] = {"reference_points": len(reference), "candidate_points": len(candidate)}
    if not len(candidate):
        out.update(
            accuracy_mean_m=None,
            accuracy_median_m=None,
            completeness_mean_m=cap,
            completeness_median_m=cap,
            chamfer_m=cap,
        )
        for t in thresholds:
            out.update({f"precision_{t:g}m": None, f"recall_{t:g}m": 0.0, f"fscore_{t:g}m": 0.0})
        return out
    accuracy = np.minimum(cKDTree(reference).query(candidate, distance_upper_bound=cap)[0], cap)
    completeness = np.minimum(cKDTree(candidate).query(reference, distance_upper_bound=cap)[0], cap)
    out.update(
        accuracy_mean_m=float(accuracy.mean()),
        accuracy_median_m=float(np.median(accuracy)),
        completeness_mean_m=float(completeness.mean()),
        completeness_median_m=float(np.median(completeness)),
        chamfer_m=float((accuracy.mean() + completeness.mean()) / 2),
    )
    for t in thresholds:
        precision = float((accuracy < t).mean())
        recall = float((completeness < t).mean())
        fscore = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        out.update({f"precision_{t:g}m": precision, f"recall_{t:g}m": recall, f"fscore_{t:g}m": fscore})
    return out


class Rig:
    """The complete LiDAR-to-camera mount (OpenCV camera axes, metres)."""

    def __init__(self, T_ego_from_camera_cv, T_ego_from_lidar, ego_exclusion=None):
        self.camera_from_lidar = np.linalg.inv(np.asarray(T_ego_from_camera_cv, float)) @ np.asarray(T_ego_from_lidar, float)
        self.origin = self.camera_from_lidar[:3, 3]
        self.lidar_from_camera = self.camera_from_lidar[:3, :3].T
        self.ego_exclusion = ego_exclusion


def _elevation_deg(directions, rig):
    up = (directions @ rig.lidar_from_camera.T)[:, 2]  # LiDAR frame, +Z up
    return np.degrees(np.arcsin(np.clip(up, -1.0, 1.0)))


def reference_frame(points_camera, camera, rig, meta=None) -> dict:
    """Full measured ray pattern plus no-return rays, shared by both scopes."""
    from scipy.spatial import cKDTree

    meta = dict(meta or {})
    virtual = np.asarray(points_camera, dtype=float).reshape(-1, 3)
    lengths = np.linalg.norm(virtual - rig.origin, axis=1)
    points = virtual[np.isfinite(virtual).all(axis=1) & (lengths > MIN_LIDAR_RANGE_M)]
    in_view = points[in_frustum(points, camera, origin=rig.origin, min_depth_m=0.0)]
    returns = in_view - rig.origin
    returns /= np.linalg.norm(returns, axis=1, keepdims=True)
    offsets = points - rig.origin
    ranges = np.linalg.norm(offsets, axis=1)
    directions = offsets / ranges[:, None]
    step = NO_RETURN_GRID_PX
    u, v = np.meshgrid(np.arange(step / 2, camera.width, step), np.arange(step / 2, camera.height, step))
    grid = camera.unproject(np.stack([u.ravel(), v.ravel()], axis=-1)) * 50.0 - rig.origin
    grid /= np.linalg.norm(grid, axis=1, keepdims=True)
    if len(in_view) >= MIN_FRAME_POINTS:
        low, high = np.percentile(_elevation_deg(returns, rig), [0.5, 99.5])
        elevation = _elevation_deg(grid, rig)
        grid = grid[(elevation >= low) & (elevation <= high)]
        chord = cKDTree(returns).query(grid)[0]
        grid = grid[2 * np.arcsin(np.minimum(chord / 2, 1.0)) > np.radians(NO_RETURN_MIN_ANGLE_DEG)]
        meta["lidar_elevation_span_deg"] = [float(low), float(high)]
    else:
        grid = grid[:0]
    meta.update(reference_in_view=len(in_view), reference_ray_points=len(points), no_return_rays=len(grid))
    return {"points": points, "directions": directions, "ranges": ranges, "no_return": grid, "meta": meta}


def scan_rays_lidar(reference: dict, rig: Rig) -> np.ndarray:
    """Measured + no-return ray directions in the LiDAR frame, as sent to Blender."""
    return np.concatenate((reference["directions"], reference["no_return"])) @ rig.lidar_from_camera.T


def scope_mask(points, origin, camera, scope):
    """Apply the spherical LiDAR ROI and the selected visibility rule to one cloud."""
    if scope not in SCOPES:
        raise ValueError(f"Unknown Chamfer scope: {scope}")
    points = np.asarray(points, dtype=float).reshape(-1, 3)
    distances = np.linalg.norm(points - origin, axis=1)
    mask = np.isfinite(points).all(axis=1) & (distances > MIN_LIDAR_RANGE_M) & (distances <= MAX_RANGE_M)
    if scope == "front_visible":
        mask &= in_frustum(points, camera, origin=origin, min_depth_m=0.0)
        indices = np.flatnonzero(mask)
        mask[indices[~camera_visible(points[mask], camera)]] = False
    return mask


def scoped_point_clouds(reference, ranges, origin, camera, scope="front_visible") -> dict:
    """Select reference / candidate returns of one scope without computing metrics."""
    count = len(reference["directions"])
    if len(ranges) != count + len(reference["no_return"]):
        raise ValueError("Scan ranges do not match the measured and no-return ray counts")
    ray_ranges, no_return = ranges[:count], ranges[count:]
    real_mask = scope_mask(reference["points"], origin, camera, scope)
    real = reference["points"][real_mask]
    points = origin + np.where(np.isfinite(ray_ranges), ray_ranges, 0.0)[:, None] * reference["directions"]
    built = origin + np.where(np.isfinite(no_return), no_return, 0.0)[:, None] * reference["no_return"]
    # No-return grid hits take part in front occlusion only.
    combined = scope_mask(np.concatenate([points, built]), origin, camera, scope)
    hit = np.isfinite(ray_ranges) & combined[:count]
    built_hit = np.isfinite(no_return) & combined[count:]
    return {
        "reference": real,
        "candidate": points[hit],
        "real_mask": real_mask,
        "points": points,
        "hit": hit,
        "built_hit": built_hit,
        "ray_ranges": ray_ranges,
        "no_return_ranges": no_return,
    }


def frame_readings(reference, ranges, origin, camera, scope="front_visible", clouds=None) -> dict:
    """Metrics of one frame and scope (``clouds``: optional precomputed ``scoped_point_clouds`` output)."""
    clouds = clouds if clouds is not None else scoped_point_clouds(reference, ranges, origin, camera, scope)
    real, candidate = clouds["reference"], clouds["candidate"]
    if len(real) < MIN_FRAME_POINTS:
        return {"status": "undefined", "reason": f"{len(real)} reference returns in {scope} within 50 m"}
    real_mask, points, hit = clouds["real_mask"], clouds["points"], clouds["hit"]
    built_hit, ray_ranges, no_return = clouds["built_hit"], clouds["ray_ranges"], clouds["no_return_ranges"]
    readings = {"status": "ok", **chamfer(real, candidate)}
    readings["candidate_in_view"] = int(hit.sum())
    paired = hit & real_mask
    readings["ray_hit_fraction"] = float(paired.sum() / len(real))
    scale_pairs = (
        paired & (np.linalg.norm(points, axis=1) > 1e-8) & (np.linalg.norm(reference["points"], axis=1) > 1e-8)
    )
    if scale_pairs.any():
        distance = np.linalg.norm(reference["points"][scale_pairs], axis=1)
        readings["median_distance_ratio_reference_over_candidate"] = float(
            np.median(distance / np.linalg.norm(points[scale_pairs], axis=1))
        )
        readings["median_abs_range_error_m"] = float(np.median(np.abs(ray_ranges[paired] - reference["ranges"][paired])))
    else:
        readings["median_distance_ratio_reference_over_candidate"] = None
        readings["median_abs_range_error_m"] = None
    readings["no_return_rays"] = len(no_return)
    readings["built_where_lidar_saw_nothing_fraction"] = (
        float(built_hit.mean()) if len(no_return) and scope == "front_visible" else None
    )
    return readings


def _mean(values):
    values = [v for v in values if v is not None]
    return float(np.mean(values)) if values else None


def summarize(per_frame: list[dict]) -> dict:
    rows = [r for r in per_frame if r.get("status") == "ok"]
    summary = {key: _mean([r.get(key) for r in rows]) for key in SUMMARY_KEYS}
    summary["frames_defined"] = len(rows)
    return summary
