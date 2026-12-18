"""PhysicalAI's calibrated f-theta model (OpenCV camera coordinates).

Equations follow NVlabs/physical_ai_av/utils/camera_models.py. Polynomial
coefficients are ascending powers; forward maps angle in radians to radius in
native image pixels. This is deliberately not a pinhole approximation.
"""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class PinholeCamera:
    """Rectified camera; continuous image coordinates have pixel centres at .5."""

    width: int
    height: int
    fx: float
    fy: float
    cx: float
    cy: float

    @classmethod
    def from_dict(cls, value):
        return cls(**{k: value[k] for k in ("width", "height", "fx", "fy", "cx", "cy")})

    def project(self, xyz):
        xyz = np.asarray(xyz, dtype=float)
        z = xyz[..., 2:3]
        uv = np.divide(xyz[..., :2], z, out=np.zeros_like(xyz[..., :2]), where=z > 0)
        uv = uv * [self.fx, self.fy] + [self.cx, self.cy]
        return np.where(
            (z > 0) & np.isfinite(xyz).all(axis=-1, keepdims=True), uv, np.nan
        )

    def unproject(self, uv):
        xy = (np.asarray(uv, dtype=float) - [self.cx, self.cy]) / [self.fx, self.fy]
        rays = np.concatenate((xy, np.ones((*xy.shape[:-1], 1))), axis=-1)
        return rays / np.linalg.norm(rays, axis=-1, keepdims=True)

    def in_image(self, uv):
        uv = np.asarray(uv)
        return (
            np.isfinite(uv).all(axis=-1)
            & (uv[..., 0] >= 0)
            & (uv[..., 0] < self.width)
            & (uv[..., 1] >= 0)
            & (uv[..., 1] < self.height)
        )

    def as_dict(self):
        return {
            "model": "pinhole",
            **self.__dict__,
            "camera_axes": "+X right, +Y down, +Z forward",
            "pixel_coordinates": "continuous; top-left pixel centre is (0.5, 0.5)",
        }


@dataclass(frozen=True)
class FThetaCamera:
    width: int
    height: int
    cx: float
    cy: float
    forward: tuple[float, ...]
    backward: tuple[float, ...]

    @classmethod
    def from_row(cls, row):
        return cls(
            int(row["width"]),
            int(row["height"]),
            float(row["cx"]),
            float(row["cy"]),
            tuple(float(row[f"fw_poly_{i}"]) for i in range(5)),
            tuple(float(row[f"bw_poly_{i}"]) for i in range(5)),
        )

    @classmethod
    def from_dict(cls, value):
        """Inverse of as_dict()."""
        return cls(
            int(value["width"]),
            int(value["height"]),
            float(value["cx"]),
            float(value["cy"]),
            tuple(float(c) for c in value["fw_polynomial_ascending"]),
            tuple(float(c) for c in value["bw_polynomial_ascending"]),
        )

    def project(self, xyz):
        """Project camera XYZ in metres; optical axis is +Z, X right, Y down.

        Invalid/behind-camera points are returned as NaN. Optical-axis points
        use the continuous principal-point limit rather than dividing by zero.
        """
        xyz = np.asarray(xyz, dtype=np.float64)
        radial = np.linalg.norm(xyz[..., :2], axis=-1)
        theta = np.arctan2(radial, xyz[..., 2])
        radius = np.polynomial.polynomial.polyval(theta, self.forward)
        direction = np.divide(
            xyz[..., :2],
            radial[..., None],
            out=np.zeros_like(xyz[..., :2]),
            where=radial[..., None] > 1e-12,
        )
        uv = np.array([self.cx, self.cy]) + radius[..., None] * direction
        valid = np.isfinite(xyz).all(axis=-1) & (xyz[..., 2] > 0) & (radius >= 0)
        return np.where(valid[..., None], uv, np.nan)

    def unproject(self, uv):
        """Return unit camera rays using the dataset's backward polynomial.

        Forward/backward polynomials are independent calibration fits, so their
        roundtrip need not be exact. Reference ranges use measured XYZ, not a
        reconstructed XYZ obtained by inverting this fit.
        """
        delta = np.asarray(uv, dtype=np.float64) - [self.cx, self.cy]
        radius = np.linalg.norm(delta, axis=-1)
        theta = np.polynomial.polynomial.polyval(radius, self.backward)
        factor = np.divide(
            np.sin(theta), radius, out=np.zeros_like(radius), where=radius > 1e-12
        )
        rays = np.concatenate(
            (delta * factor[..., None], np.cos(theta)[..., None]), axis=-1
        )
        rays = np.where((radius <= 1e-12)[..., None], [0, 0, 1], rays)
        return rays / np.linalg.norm(rays, axis=-1, keepdims=True)

    def in_image(self, uv):
        uv = np.asarray(uv)
        return (
            np.isfinite(uv).all(axis=-1)
            & (uv[..., 0] >= 0)
            & (uv[..., 0] < self.width)
            & (uv[..., 1] >= 0)
            & (uv[..., 1] < self.height)
        )

    def as_dict(self):
        return {
            "model": "ftheta",
            "width": self.width,
            "height": self.height,
            "cx": self.cx,
            "cy": self.cy,
            "fw_polynomial_ascending": list(self.forward),
            "bw_polynomial_ascending": list(self.backward),
            "camera_axes": "+X right, +Y down, +Z forward",
            "forward_input": "radians",
            "forward_output": "native image pixels",
        }


def camera_from_dict(value):
    """A stored camera of either model; dictionaries without a model are pinhole."""
    return FThetaCamera.from_dict(value) if value.get("model") == "ftheta" else PinholeCamera.from_dict(value)
