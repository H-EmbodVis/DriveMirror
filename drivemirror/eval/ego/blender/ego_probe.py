"""Run inside Blender: read-only active-camera poses at the requested video timestamps.

    blender --factory-startup -b scene.blend -t 2 --python-exit-code 2 \\
        --python ego_probe.py -- request.json output.json

request: {"mode": "ego", "times_seconds": [...], "video_fps": 24.0 | null}

Port of the probe used for the reported results (ego ADE v4). For each time the scene is evaluated at
frame_start + t * fps (subframes allowed; times within 1e-6 * fps of an integer frame snap to it) and
the evaluated active camera's world matrix is read. Rotation is taken via its quaternion (scale
removed) and translation is converted to metres with unit_settings.scale_length. If the rendered
camera basis is reflected (determinant < 0), one fixed world-X reflection is applied to every pose
(never a per-frame correction or a fit to the reference).
"""
import json
import math
import sys
from pathlib import Path

import bpy
import numpy as np


def orthogonal_camera(value):
    value = np.asarray(value, dtype=float)
    if value.shape != (4, 4) or not np.isfinite(value).all() or not np.allclose(value[3], [0, 0, 0, 1], atol=1e-6):
        raise ValueError("Invalid evaluated camera matrix")
    left, singular, right = np.linalg.svd(value[:3, :3])
    if singular.min() < 1e-9:
        raise ValueError("Camera has a singular transform")
    result = np.eye(4)
    result[:3, :3] = left @ right
    result[:3, 3] = value[:3, 3]
    return result


def reflected_world_chart(matrices):
    """One global coordinate change for a reflected camera basis; inv(H E0) @ H Et == inv(E0) @ Et."""
    matrices = np.asarray(matrices, float)
    if matrices.ndim != 3 or matrices.shape[1:] != (4, 4) or not len(matrices):
        raise ValueError("Expected a nonempty camera trajectory")
    bases = np.stack([orthogonal_camera(m) for m in matrices])
    parity = np.rint(np.linalg.det(bases[:, :3, :3])).astype(int)
    if len(set(parity.tolist())) != 1:
        raise ValueError("Rendered camera handedness changes along the trajectory")
    chart = np.diag([-1.0, 1.0, 1.0, 1.0]) if parity[0] < 0 else np.eye(4)
    return chart @ bases, {
        "rendered_basis_determinant": int(parity[0]),
        "evaluation_world_from_blender_world": chart.tolist(),
        "rule": "fixed world-X chart for reflection; no fitting to GT; exact initial-relative motion retained",
    }


def sample_poses(request):
    scene = bpy.context.scene
    unit = float(scene.unit_settings.scale_length)
    fps = scene.render.fps / scene.render.fps_base
    times = request["times_seconds"]
    if not math.isfinite(unit) or unit <= 0 or not math.isfinite(fps) or fps <= 0:
        raise ValueError("Scene length scale and fps must be finite and positive")
    if len(times) < 2 or not all(math.isfinite(t) and t >= 0 for t in times) or any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("Need at least two increasing, nonnegative camera sample times")
    expected = request.get("video_fps")
    if expected is not None and abs(fps - expected) > 0.01:
        raise ValueError("Saved scene fps differs from the delivered video; no automatic retiming")
    last = (scene.frame_end - scene.frame_start) / fps
    if times[-1] > last + 1e-6:
        raise ValueError("Video sample time extends beyond the saved scene animation")
    matrices, raw_matrices, names, scene_frames = [], [], [], []
    for t in times:
        frame = min(scene.frame_end, scene.frame_start + t * fps)
        nearest = round(frame)
        if abs(frame - nearest) <= 1e-6 * fps:
            frame = float(nearest)  # ffprobe timestamps have microsecond rounding
        integer = math.floor(frame)
        scene.frame_set(integer, subframe=frame - integer)
        if scene.camera is None:
            raise ValueError("No active rendered camera at a requested time")
        graph = bpy.context.evaluated_depsgraph_get()
        matrix = scene.camera.evaluated_get(graph).matrix_world
        raw = np.asarray(matrix).copy()
        raw[:3, 3] *= unit
        raw_matrices.append(raw)
        pose = matrix.to_quaternion().to_matrix().to_4x4()
        pose.translation = matrix.translation * unit
        matrices.append([list(row) for row in pose])
        names.append(scene.camera.name)
        scene_frames.append(frame)
    proper, basis_record = reflected_world_chart(raw_matrices)
    if basis_record["rendered_basis_determinant"] < 0:
        matrices = proper.tolist()
    return {
        "times_seconds": times,
        "camera_matrix_world_blender_m": matrices,
        "camera_basis": basis_record,
        "camera_names": names,
        "scene_frames": scene_frames,
        "scene_fps": fps,
        "scene_frame_range": [scene.frame_start, scene.frame_end],
        "metres_per_blender_unit": unit,
        "blender_version": bpy.app.version_string,
    }


if __name__ == "__main__":
    request_path, output_path = sys.argv[sys.argv.index("--") + 1 :]
    result = sample_poses(json.loads(Path(request_path).read_text()))
    Path(output_path).write_text(json.dumps(result, allow_nan=False) + "\n")
