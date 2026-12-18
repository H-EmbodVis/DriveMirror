"""Native side-camera lens and rigid mount, shared by the host and the Blender worker.

Only NumPy is needed, so the module can be imported inside Blender's Python.

* Mount: ``side_world(t) = orthonormalize(front_camera.matrix_world(t)) @ D @ M @ D`` with
  ``D = diag(1, -1, -1, 1)`` (OpenCV <-> Blender camera axes) and ``M = front_from_side_cv``
  (metres, OpenCV axes) whose translation is divided by the scene's ``unit_settings.scale_length``.
  Only the submitted scene's own front-camera motion is used.
* Lens: pinhole through ``PERSP`` with exact fx/fy (unequal focal lengths through pixel aspect),
  PhysicalAI f-theta through Cycles ``FISHEYE_LENS_POLYNOMIAL`` built from the backward polynomial.
"""

import math

import numpy as np

CV_FROM_BLENDER = np.diag([1.0, -1.0, -1.0, 1.0])


def rigid_matrix(value, label="camera transform"):
    value = np.asarray(value, dtype=float)
    if (value.shape != (4, 4) or not np.isfinite(value).all()
            or not np.allclose(value[3], [0, 0, 0, 1], atol=1e-7)
            or not np.allclose(value[:3, :3].T @ value[:3, :3], np.eye(3), atol=1e-5)
            or not np.isclose(np.linalg.det(value[:3, :3]), 1, atol=1e-5)):
        raise ValueError(f"{label} must be a rigid 4x4 transform")
    return value


def camera_pose_without_scale(value):
    """Keep the camera's position and rotation; local object scale is removed (SVD polar part)."""
    value = np.asarray(value, dtype=float)
    if value.shape != (4, 4) or not np.isfinite(value).all():
        raise ValueError("invalid evaluated front camera matrix")
    left, singular, right = np.linalg.svd(value[:3, :3])
    if singular.min() < 1e-9:
        raise ValueError("front camera has a singular transform")
    result = np.eye(4)
    result[:3, :3], result[:3, 3] = left @ right, value[:3, 3]
    return result


def mounted_camera(front_matrix, front_from_side_cv, scale_length):
    if not math.isfinite(scale_length) or scale_length <= 0:
        raise ValueError("scene scale_length must be finite and positive")
    relative = rigid_matrix(front_from_side_cv, "front_from_side_cv").copy()
    relative[:3, 3] /= scale_length
    return camera_pose_without_scale(front_matrix) @ CV_FROM_BLENDER @ relative @ CV_FROM_BLENDER


def blender_native_lens(camera, sensor_width=36.0):
    """Blender camera settings for an exact pinhole or PhysicalAI's backward f-theta polynomial.

    Perspective shift_y is measured in image widths (after pixel aspect); panoramic shift_y
    in image heights. The f-theta backward polynomial maps pixel radius to positive theta;
    Cycles uses theta = -sum(k_i * r_mm**i).
    """
    width, height = int(camera["width"]), int(camera["height"])
    cx, cy = float(camera["cx"]), float(camera["cy"])
    if min(width, height, sensor_width) <= 0 or not np.isfinite([cx, cy]).all():
        raise ValueError("invalid camera dimensions/principal point")
    common = {"sensor_fit": "HORIZONTAL", "sensor_width": float(sensor_width),
              "sensor_height": float(sensor_width * height / width),
              "shift_x": float((width / 2 - cx) / width)}
    if camera["model"] == "pinhole":
        fx, fy = float(camera["fx"]), float(camera["fy"])
        if not np.isfinite([fx, fy]).all() or min(fx, fy) <= 0:
            raise ValueError("invalid pinhole focal lengths")
        aspect = fx / fy
        # pixel_aspect_y / pixel_aspect_x = fx / fy; both RNA values are >= 1.
        pixel_aspect = [max(1.0, 1.0 / aspect), max(1.0, aspect)]
        return {"camera": {**common, "type": "PERSP", "lens": fx * sensor_width / width,
                           "shift_y": (cy - height / 2) * aspect / width},
                "pixel_aspect": pixel_aspect}
    if camera["model"] != "ftheta":
        raise ValueError(f"unsupported native camera model: {camera['model']}")
    coefficients = np.asarray(camera["bw_polynomial_ascending"], dtype=float)
    if coefficients.shape != (5,) or not np.isfinite(coefficients).all():
        raise ValueError("f-theta needs five finite backward polynomial coefficients")
    if abs(coefficients[0]) > 1e-8 or coefficients[1] <= 0:
        raise ValueError("f-theta must have zero on-axis angle and positive radial slope")
    radius = math.hypot(max(abs(cx), abs(width - cx)), max(abs(cy), abs(height - cy)))
    radii = np.linspace(0, radius, 1024)
    derivative = np.polynomial.polynomial.polyval(radii, coefficients[1:] * np.arange(1, 5))
    theta = float(np.polynomial.polynomial.polyval(radius, coefficients))
    if np.min(derivative) <= 0 or not 0 < theta < math.pi:
        raise ValueError("f-theta polynomial is not a valid monotone lens over the image")
    settings = {**common, "type": "PANO", "panorama_type": "FISHEYE_LENS_POLYNOMIAL",
                "shift_y": (cy - height / 2) / height,
                "fisheye_fov": min(2 * math.pi, max(math.pi, 2 * theta + 0.01))}
    settings.update({f"fisheye_polynomial_k{i}": float(-c * (width / sensor_width) ** i)
                     for i, c in enumerate(coefficients)})
    return {"camera": settings, "pixel_aspect": [1.0, 1.0]}


def scaled_camera(camera, width):
    """The same lens on a proportionally resized image (pinhole: K * s; f-theta: fw * s, bw / s^i)."""
    scale = width / float(camera["width"])
    height = round(camera["height"] * scale)
    if height % 2:
        raise ValueError("requested width produces an odd video height; choose another even width")
    if camera["model"] == "ftheta":
        return {"model": "ftheta", "width": round(camera["width"] * scale), "height": height,
                "cx": camera["cx"] * scale, "cy": camera["cy"] * scale,
                "fw_polynomial_ascending": [c * scale for c in camera["fw_polynomial_ascending"]],
                "bw_polynomial_ascending": [c / scale ** i for i, c in enumerate(camera["bw_polynomial_ascending"])],
                "camera_axes": "+X right, +Y down, +Z forward", "forward_input": "radians",
                "forward_output": "native image pixels"}
    return {"model": "pinhole", "width": int(width), "height": height,
            "fx": camera["fx"] * scale, "fy": camera["fy"] * scale,
            "cx": camera["cx"] * scale, "cy": camera["cy"] * scale,
            "camera_axes": "+X right, +Y down, +Z forward"}
