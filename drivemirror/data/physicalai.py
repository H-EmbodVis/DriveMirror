"""PhysicalAI-AV (Hugging Face ``nvidia/PhysicalAI-Autonomous-Vehicles``) raw-file access and case preparation.

Expected layout under ``--physicalai-root`` (the Hugging Face repository as downloaded, see docs/data.md)::

    clip_index.parquet                                                    (optional; the chunk is in the CSV)
    camera/camera_front_wide_120fov/camera_front_wide_120fov.chunk_XXXX.zip   member <clip>.camera_front_wide_120fov.mp4
    calibration/camera_intrinsics/camera_intrinsics.chunk_XXXX.parquet
    calibration/sensor_extrinsics/sensor_extrinsics.chunk_XXXX.parquet
    labels/egomotion/egomotion.chunk_XXXX.zip                                 member <clip>.egomotion.parquet  (IT2C only)

Zips may also be extracted in place: ``camera/camera_front_wide_120fov/<clip>.camera_front_wide_120fov.mp4`` and
``labels/egomotion/<clip>.egomotion.parquet`` (directly or in one sub-folder, e.g. ``.../chunk_XXXX/``) are found too.
"""

from __future__ import annotations

import contextlib
import io
import shutil
import tempfile
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Iterator

from drivemirror.common.cases import Case

FRONT_CAMERA = "camera_front_wide_120fov"


class PhysicalAIRoot:
    """Resolve per-clip files inside a local copy of the PhysicalAI-AV Hugging Face repository."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        if not self.root.is_dir():
            raise FileNotFoundError(f"PhysicalAI-AV root not found: {self.root}")

    # -- chunk lookup ----------------------------------------------------------------------------------------
    def chunk(self, case: Case) -> int:
        value = case.get_int("chunk")
        if value is not None:
            return value
        index = self.root / "clip_index.parquet"
        if not index.is_file():
            raise FileNotFoundError(f"chunk unknown for {case.case_id} and {index} is missing")
        return int(_clip_index(str(index)).loc[case.get("clip_uuid"), "chunk"])

    # -- generic member resolution --------------------------------------------------------------------------
    def _find_extracted(self, folder: Path, member: str) -> Path | None:
        for candidate in (folder / member, *folder.glob(f"*/{member}")):
            if candidate.is_file():
                return candidate
        return None

    @contextlib.contextmanager
    def member(self, folder: str, archive_stem: str, chunk: int, member: str) -> Iterator[Path]:
        """Yield a local path to ``member`` (extracted file, or a temporary copy from the chunk zip)."""
        directory = self.root / folder
        found = self._find_extracted(directory, member)
        if found is not None:
            yield found
            return
        archive = directory / f"{archive_stem}.chunk_{chunk:04d}.zip"
        if not archive.is_file():
            raise FileNotFoundError(f"neither {directory / member} nor {archive} exists")
        with zipfile.ZipFile(archive) as handle:
            names = [n for n in handle.namelist() if n == member or n.endswith("/" + member)]
            if not names:
                raise FileNotFoundError(f"{member} is not in {archive}")
            with tempfile.TemporaryDirectory(prefix="drivemirror_") as tmp:
                target = Path(tmp) / member
                with handle.open(names[0]) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                yield target

    def camera_video(self, clip: str, chunk: int, camera: str = FRONT_CAMERA):
        return self.member(f"camera/{camera}", camera, chunk, f"{clip}.{camera}.mp4")

    def egomotion(self, clip: str, chunk: int):
        import pandas as pd

        with self.member("labels/egomotion", "egomotion", chunk, f"{clip}.egomotion.parquet") as path:
            return pd.read_parquet(io.BytesIO(Path(path).read_bytes()))

    def _calibration_table(self, kind: str, chunk: int) -> Path:
        path = self.root / "calibration" / kind / f"{kind}.chunk_{chunk:04d}.parquet"
        if not path.is_file():
            raise FileNotFoundError(f"missing {path}")
        return path

    def intrinsics_row(self, clip: str, chunk: int, camera: str = FRONT_CAMERA):
        return _clip_row(str(self._calibration_table("camera_intrinsics", chunk)), clip, camera)

    def extrinsics_row(self, clip: str, chunk: int, sensor: str = FRONT_CAMERA):
        return _clip_row(str(self._calibration_table("sensor_extrinsics", chunk)), clip, sensor)


@lru_cache(maxsize=4)
def _clip_index(path: str):
    import pandas as pd

    return pd.read_parquet(path)


@lru_cache(maxsize=32)
def _table(path: str):
    import pandas as pd

    return pd.read_parquet(path)


def _clip_row(path: str, clip: str, sensor: str):
    frame = _table(path)
    try:
        return frame.loc[(clip, sensor)]
    except (KeyError, TypeError):
        id_column = "camera_name" if "camera_name" in frame.columns else "sensor_name"
        rows = frame[(frame.clip_id == clip) & (frame[id_column] == sensor)]
        if rows.empty:
            raise KeyError(f"({clip}, {sensor}) not found in {path}") from None
        return rows.iloc[0]


# ---------------------------------------------------------------------------------------------------------------


def prepare_video(case: Case, root: PhysicalAIRoot, target: Path) -> dict:
    from .media import trim_video

    start = case.get_float("start_s")
    with root.camera_video(case.get("clip_uuid"), root.chunk(case), case.get("camera") or FRONT_CAMERA) as source:
        return trim_video(source, target, start)


def calibration(case: Case, root: PhysicalAIRoot) -> dict:
    from .calibration import calibration_document, ftheta_intrinsics, sensor_transform

    clip, chunk, camera = case.get("clip_uuid"), root.chunk(case), case.get("camera") or FRONT_CAMERA
    intrinsics = ftheta_intrinsics(root.intrinsics_row(clip, chunk, camera))
    mount = sensor_transform(root.extrinsics_row(clip, chunk, camera))
    return calibration_document(intrinsics, mount, "physicalai", case.task)


def ego_trajectory(case: Case, root: PhysicalAIRoot, calibration_doc: dict) -> dict:
    from .ego import physicalai_trajectory

    frame = root.egomotion(case.get("clip_uuid"), root.chunk(case))
    return physicalai_trajectory(case.case_id, frame, case.get_float("start_s"), case.get_float("end_s"),
                                 calibration_doc["ego_frame"])
