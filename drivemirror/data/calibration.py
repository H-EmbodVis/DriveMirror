"""``camera_calibration.json`` given to agents (format ``drivemirror-camera-calibration/1``).

Port of the benchmark's calibration writer. The file holds the front camera's intrinsics on the 1280x720 pixel
grid of the task input and the fixed camera-to-ego mounting in Blender camera axes:

* PhysicalAI-AV: the clip's f-theta row of ``camera_intrinsics`` scaled by s = 1280/1920 (``cx, cy, fw_i`` times s,
  ``bw_i`` divided by s**i); mounting = ``sensor_extrinsics`` row (OpenCV camera to rig) @ diag(1, -1, -1, 1).
* NAVSIM: pinhole ``cam_intrinsic`` of CAM_F0 from the OpenScene log, resized to 1280x720; mounting =
  ``lidar2ego @ [sensor2lidar_rotation | sensor2lidar_translation]`` rounded to 1e-10, @ diag(1, -1, -1, 1).
* nuScenes: CAM_FRONT ``calibrated_sensor`` intrinsics resized by 0.8; mounting = its translation/rotation,
  rounded to 1e-10, @ diag(1, -1, -1, 1).
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from drivemirror.common.cameras import FThetaCamera

VERSION = "drivemirror-camera-calibration/1"
CV_FROM_BLENDER = np.diag([1.0, -1.0, -1.0, 1.0])
EGO_AXES = "+X forward, +Y left, +Z up"
EGO_ORIGIN = {
    "physicalai": "centre of the rear axle projected onto the road surface (z = 0 is the road)",
    "nuscenes": "centre of the rear axle on the road surface (z = 0 is the road)",
    "navsim": "centre of the rear axle at axle height; the road surface is about 0.3 m below the origin",
}
IMAGE_NOTE = {
    "v2c": "The intrinsics refer to the pixel grid of input/reference.mp4; the requested render is a uniform scaling of it.",
    "it2c": "The intrinsics refer to the pixel grid of input/first_frame.png; the requested render has the same size.",
}
MATRIX_CONVENTION = ("4x4 for column vectors, camera local to ego frame; Blender camera axes: the camera looks along -Z, "
                     "local +Y up")
PINHOLE_PIXELS = "Source dataset pinhole pixel convention, proportionally resized."
CAMERA_AXES_CV = "+X right, +Y down, +Z forward"


def quaternion_matrix(translation: Any, rotation: Any) -> np.ndarray:
    """4x4 from a translation and either a 3x3 rotation or a (w, x, y, z) quaternion (nuScenes / NAVSIM order)."""
    from scipy.spatial.transform import Rotation

    result = np.eye(4)
    rotation = np.asarray(rotation, float)
    result[:3, :3] = rotation if rotation.shape == (3, 3) else Rotation.from_quat(rotation[[1, 2, 3, 0]]).as_matrix()
    result[:3, 3] = translation
    return result


def sensor_transform(row: Any) -> np.ndarray:
    """PhysicalAI-AV sensor-to-rig matrix from a ``sensor_extrinsics`` row (qx, qy, qz, qw, x, y, z)."""
    from scipy.spatial.transform import Rotation

    matrix = np.eye(4)
    matrix[:3, :3] = Rotation.from_quat([row[k] for k in ("qx", "qy", "qz", "qw")]).as_matrix()
    matrix[:3, 3] = [row[k] for k in ("x", "y", "z")]
    return matrix


def scaled_ftheta(camera: FThetaCamera, scale: float) -> FThetaCamera:
    """The same lens on an image scaled by ``scale``: radii scale linearly, so ``bw_i`` scales by ``scale**-i``."""
    return FThetaCamera(round(camera.width * scale), round(camera.height * scale), camera.cx * scale, camera.cy * scale,
                        tuple(c * scale for c in camera.forward),
                        tuple(c / scale**i for i, c in enumerate(camera.backward)))


def ftheta_intrinsics(row: Any, video_width: int = 1280, video_height: int = 720) -> dict:
    """f-theta intrinsics on the input video grid from a PhysicalAI-AV ``camera_intrinsics`` row."""
    source = FThetaCamera.from_row(row)
    scale = video_width / source.width
    if abs(source.height * scale - video_height) > 1:
        raise ValueError("the input clip is not a uniform scaling of the calibrated image")
    return {**scaled_ftheta(source, scale).as_dict(), "forward_output": "input video pixels"}


def pinhole_intrinsics(intrinsic: Any, width: int, height: int) -> dict:
    """Pinhole intrinsics proportionally resized to 1280 px width (the benchmark's ``camera_trajectory`` camera)."""
    intrinsic = np.asarray(intrinsic, float)
    scale = 1280 / width
    output_height = round(height * scale / 2) * 2
    k = np.diag([scale, output_height / height, 1.0]) @ intrinsic
    return {"model": "pinhole", "width": 1280, "height": output_height, "fx": float(k[0, 0]), "fy": float(k[1, 1]),
            "cx": float(k[0, 2]), "cy": float(k[1, 2]), "camera_axes": CAMERA_AXES_CV, "pixel_coordinates": PINHOLE_PIXELS}


def calibration_document(camera: dict, ego_from_camera_cv: np.ndarray, dataset: str, task: str) -> dict:
    """Assemble the calibration file. ``ego_from_camera_cv`` maps OpenCV camera axes to the ego frame."""
    return {
        "version": VERSION,
        "units": "metres",
        "camera": camera,
        "image": IMAGE_NOTE[task],
        "ego_frame": {"axes": EGO_AXES, "origin": EGO_ORIGIN[dataset]},
        "camera_to_ego": (np.asarray(ego_from_camera_cv, float) @ CV_FROM_BLENDER).tolist(),
        "matrix_convention": MATRIX_CONVENTION,
    }


def camera_to_ego_blender(document: dict) -> np.ndarray:
    return np.asarray(document["camera_to_ego"], dtype=float)


def validate_calibration(document: Any, task: str | None = None) -> list[str]:
    """Schema and plausibility checks; returns a list of problems (empty = valid)."""
    problems: list[str] = []
    if not isinstance(document, dict):
        return ["calibration is not a JSON object"]
    if document.get("version") != VERSION:
        problems.append(f"version {document.get('version')!r} is not {VERSION}")
    if document.get("units") != "metres":
        problems.append("units must be 'metres'")
    camera = document.get("camera")
    if not isinstance(camera, dict):
        return problems + ["camera missing"]
    if (camera.get("width"), camera.get("height")) != (1280, 720):
        problems.append(f"camera size {camera.get('width')}x{camera.get('height')} != 1280x720")
    model = camera.get("model")
    if model == "pinhole":
        for key in ("fx", "fy", "cx", "cy"):
            value = camera.get(key)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or (key in ("fx", "fy") and value <= 0):
                problems.append(f"camera.{key} invalid")
    elif model == "ftheta":
        for key in ("cx", "cy"):
            if not isinstance(camera.get(key), (int, float)):
                problems.append(f"camera.{key} invalid")
        for key in ("fw_polynomial_ascending", "bw_polynomial_ascending"):
            poly = camera.get(key)
            if not isinstance(poly, list) or len(poly) != 5 or not all(isinstance(c, (int, float)) for c in poly):
                problems.append(f"camera.{key} must be 5 numbers")
    else:
        problems.append(f"camera.model {model!r} not pinhole/ftheta")
    if task in IMAGE_NOTE and document.get("image") != IMAGE_NOTE[task]:
        problems.append("image note does not match the task")
    ego = document.get("ego_frame") or {}
    if ego.get("axes") != EGO_AXES or not str(ego.get("origin") or "").strip():
        problems.append("ego_frame must give axes '+X forward, +Y left, +Z up' and an origin")
    try:
        matrix = np.asarray(document.get("camera_to_ego"), dtype=float)
        if matrix.shape != (4, 4) or not np.isfinite(matrix).all():
            raise ValueError
    except (TypeError, ValueError):
        return problems + ["camera_to_ego must be a finite 4x4 matrix"]
    rotation = matrix[:3, :3]
    if np.abs(matrix[3] - [0, 0, 0, 1]).max() > 1e-9 or np.abs(rotation.T @ rotation - np.eye(3)).max() > 1e-6 \
            or abs(np.linalg.det(rotation) - 1) > 1e-6:
        problems.append("camera_to_ego is not a rigid transform")
    looks, up, height = rotation @ [0, 0, -1], rotation @ [0, 1, 0], matrix[2, 3]
    if looks[0] < 0.5 or up[2] < 0.5 or not 0 <= height <= 5:
        problems.append("camera_to_ego does not describe a forward-looking, upright camera 0-5 m above the ego origin")
    if document.get("matrix_convention") != MATRIX_CONVENTION:
        problems.append("matrix_convention differs from the DriveMirror convention")
    return problems
