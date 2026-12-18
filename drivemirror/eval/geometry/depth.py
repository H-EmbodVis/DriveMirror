"""Projected depth AbsRel / delta1 between recorded and virtual LiDAR clouds (port of the benchmark's depth metric).

Protocol (``drivemirror-pointcloud-depth-v1`` + ``drivemirror-projected-depth-metrics-v1``, absolute):

* Inputs are the ``full``-scope clouds of the Chamfer step (0.5-50 m from the LiDAR origin), stored as
  float32 exactly as in the reported pipeline, at the same five checkpoints.
* Each cloud is rasterised separately into the recorded front camera resized to the delivered video
  width (1280x720): the nearest point per pixel by camera distance, then the same sparse 2 px /
  max(0.5 m, 5 %) occlusion filter. Depth is planar camera Z; holes stay NaN (no interpolation).
* AbsRel = mean(|p - g| / g) and delta1 = mean(max(p/g, g/p) < 1.25) over pixels valid in both maps,
  per image, without scale or shift. Images without shared pixels are undefined; the case value is the
  mean over defined images and the agent value the mean over defined cases.
"""

from __future__ import annotations

import numpy as np

from drivemirror.common.cameras import FThetaCamera, PinholeCamera, camera_from_dict

PROJECTION_VERSION = "drivemirror-pointcloud-depth-v1"
METRICS_VERSION = "drivemirror-projected-depth-metrics-v1"
MAX_RANGE_M = 50.0
OCCLUSION_RADIUS_PX = 2
OCCLUSION_ABSOLUTE_M = 0.5
OCCLUSION_RELATIVE = 0.05


def resize_camera(camera, width: int | None = None):
    """Proportional full-image resize, preserving the original pinhole / f-theta optics."""
    if isinstance(camera, dict):
        camera = camera_from_dict(camera)
    if width is None or width == camera.width:
        return camera
    scale = width / camera.width
    height = round(camera.height * scale)
    if height < 1 or abs(height - camera.height * scale) > 1e-6:
        raise ValueError("Choose a width with an integer proportional height (for example 640 for 16:9)")
    if isinstance(camera, FThetaCamera):
        return FThetaCamera(
            width,
            height,
            camera.cx * scale,
            camera.cy * scale,
            tuple(c * scale for c in camera.forward),
            tuple(c / scale**i for i, c in enumerate(camera.backward)),
        )
    return PinholeCamera(width, height, camera.fx * scale, camera.fy * scale, camera.cx * scale, camera.cy * scale)


def project_depth(points_camera, camera, *, range_origin_camera, max_range_m=MAX_RANGE_M, min_range_m=0.0):
    """Sparse planar depth map (float32, NaN holes) of camera-frame points: nearest per pixel + occlusion filter."""
    from scipy.ndimage import minimum_filter

    xyz = np.asarray(points_camera, dtype=np.float64).reshape(-1, 3)
    finite = np.isfinite(xyz).all(axis=1)
    xyz = np.where(finite[:, None], xyz, np.nan)
    uv = camera.project(xyz)
    distance = np.linalg.norm(xyz, axis=1)
    roi = np.linalg.norm(xyz - np.asarray(range_origin_camera, dtype=float), axis=1)
    candidate = np.flatnonzero(camera.in_image(uv) & (roi >= min_range_m) & (roi <= max_range_m))
    pix = np.floor(uv[candidate]).astype(np.int64)
    index = pix[:, 1] * camera.width + pix[:, 0]
    order = np.lexsort((candidate, distance[candidate], index))
    unique = np.r_[True, np.diff(index[order]) != 0] if len(order) else np.array([], dtype=bool)
    candidate = candidate[order[unique]]
    pix = np.floor(uv[candidate]).astype(np.int64)
    nearest = np.full((camera.height, camera.width), np.inf)
    nearest[pix[:, 1], pix[:, 0]] = distance[candidate]
    foreground = minimum_filter(nearest, size=2 * OCCLUSION_RADIUS_PX + 1, mode="constant", cval=np.inf)
    local = foreground[pix[:, 1], pix[:, 0]]
    visible = distance[candidate] <= local + np.maximum(OCCLUSION_ABSOLUTE_M, OCCLUSION_RELATIVE * local)
    candidate = candidate[visible]
    pix = np.floor(uv[candidate]).astype(np.int64)
    depth = np.full((camera.height, camera.width), np.nan, np.float32)
    depth[pix[:, 1], pix[:, 0]] = xyz[candidate, 2]
    return depth


def evaluate_depth_metrics(prediction, reference) -> dict:
    """Absolute protocol: AbsRel and strict delta_k < 1.25**k on pixels valid in both [T,H,W] maps."""
    pred, gt = np.asarray(prediction, dtype=np.float64), np.asarray(reference, dtype=np.float64)
    if pred.shape != gt.shape or pred.ndim < 2 or not pred.size:
        raise ValueError("Prediction/reference must have the same nonempty [...,H,W] shape")
    gt_valid = np.isfinite(gt) & (gt > 0)
    pred_valid = np.isfinite(pred) & (pred > 0)
    common = gt_valid & pred_valid
    errors, ratio = np.zeros_like(pred), np.zeros_like(pred)
    errors[common] = np.abs(pred[common] - gt[common]) / gt[common]
    ratio[common] = np.maximum(pred[common] / gt[common], gt[common] / pred[common])
    pixels = pred.shape[-2] * pred.shape[-1]
    gt_rows, pred_rows, rows = gt_valid.reshape(-1, pixels), pred_valid.reshape(-1, pixels), common.reshape(-1, pixels)
    error_rows, ratio_rows = errors.reshape(-1, pixels), ratio.reshape(-1, pixels)
    frames = []
    for i, valid in enumerate(rows):
        ngt, n = int(gt_rows[i].sum()), int(valid.sum())
        row = {
            "index": i,
            "status": "ok" if n else "undefined",
            "reference_valid_pixels": ngt,
            "prediction_available_pixels": int(pred_rows[i].sum()),
            "overlap_pixels": n,
            "coverage_of_reference": n / ngt if ngt else None,
            "absrel": float(error_rows[i][valid].mean()) if n else None,
        }
        row.update({f"delta{k}": float((ratio_rows[i][valid] < 1.25**k).mean()) if n else None for k in (1, 2, 3)})
        if not n:
            row["reason"] = "no paired valid pixels"
        frames.append(row)
    defined = [r for r in frames if r["status"] == "ok"]
    ngt, ncommon = int(gt_valid.sum()), int(common.sum())
    return {
        "version": METRICS_VERSION,
        "protocol": "absolute",
        "status": "ok" if len(defined) == len(frames) else "partial" if defined else "undefined",
        **{k: float(np.mean([r[k] for r in defined])) if defined else None for k in ("absrel", "delta1", "delta2", "delta3")},
        "images": len(frames),
        "defined_images": len(defined),
        "reference_valid_pixels": ngt,
        "overlap_pixels": ncommon,
        "coverage_of_reference": ncommon / ngt if ngt else None,
        "per_frame": frames,
    }
