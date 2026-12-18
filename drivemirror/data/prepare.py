"""``drivemirror data prepare``: raw public datasets -> DATA/<task>/<case_id>/{input,eval}.

Writes, per case (see docs/data.md)::

    input/reference.mp4            V2C only; 1280x720, 24 fps, 192 frames (what the agent sees)
    input/first_frame.png          IT2C only; frame 0 of the clip, lossless RGB
    input/description.md           IT2C only; data/annotations/it2c_descriptions/<case_id>.md
    input/ego_trajectory.json      IT2C only; 17 ego poses at 2 Hz
    input/camera_calibration.json  front-camera intrinsics + camera-to-ego mounting
    eval/reference.mp4             recorded front clip (IT2C: the hidden 8 s clip; V2C: same as the input)
    eval/camera_calibration.json   same as the input calibration

and updates ``DATA/manifest.json``. ``--with-eval`` also runs the geometry and appearance reference preparers.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from drivemirror.common.cases import Case, repo_data_dir
from drivemirror.common.io import read_json, write_json
from drivemirror.common.layout import RawRoots, data_case_dir, find_nuplan_db

MANIFEST_SCHEMA = "drivemirror-data/1"
INPUT_FILES = {
    "v2c": ("reference.mp4", "camera_calibration.json"),
    "it2c": ("first_frame.png", "description.md", "camera_calibration.json", "ego_trajectory.json"),
}
EVAL_FILES = ("reference.mp4", "camera_calibration.json")
EVAL_PREPARERS = (
    ("geometry", "drivemirror.eval.geometry.reference"),
    ("appearance", "drivemirror.eval.appearance.reference"),
)
EVAL_OUTPUTS = {  # files under eval/ written by each preparer; a preparer is skipped when all exist
    "geometry": ("lidar/reference.json", "lidar/points.npz", "ego_poses.json"),
    "appearance": ("sides/front_left.mp4", "sides/front_right.mp4", "sides/side_cameras.json"),
}


def _log(message: str) -> None:
    print(message, flush=True)


def description_path(case_id: str) -> Path:
    return repo_data_dir() / "annotations" / "it2c_descriptions" / f"{case_id}.md"


def is_complete(case: Case, case_dir: Path) -> bool:
    return all((case_dir / "input" / n).is_file() for n in INPUT_FILES[case.task]) and \
        all((case_dir / "eval" / n).is_file() for n in EVAL_FILES)


def _link_or_copy(source: Path, target: Path) -> None:
    target.unlink(missing_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


class Preparer:
    """Holds dataset handles shared across cases (nuScenes metadata is loaded once)."""

    def __init__(self, roots: RawRoots, cases: list[Case], log: Callable[[str], None] = _log) -> None:
        self.roots = roots
        self.log = log
        self._physicalai = None
        self._nuplan = None
        self._nuscenes = None
        self._nuscenes_scenes = sorted({c.get("scene_token") for c in cases if c.dataset == "nuscenes"})

    # lazily constructed handles -----------------------------------------------------------------------
    def physicalai(self):
        if self._physicalai is None:
            from .physicalai import PhysicalAIRoot

            self._physicalai = PhysicalAIRoot(self.roots.require("physicalai"))
        return self._physicalai

    def nuplan(self):
        if self._nuplan is None:
            from .navsim import NuPlanImages

            self._nuplan = NuPlanImages(self.roots.require("nuplan_sensor"))
        return self._nuplan

    def nuscenes(self):
        if self._nuscenes is None:
            from .nuscenes import NuScenesIndex

            started = time.time()
            self.log(f"loading nuScenes metadata for {len(self._nuscenes_scenes)} scene(s) ...")
            self._nuscenes = NuScenesIndex(self.roots.require("nuscenes"), self._nuscenes_scenes)
            self.log(f"nuScenes metadata loaded in {time.time() - started:.0f} s")
        return self._nuscenes

    # per case ---------------------------------------------------------------------------------------------
    def build(self, case: Case, case_dir: Path) -> None:
        """Write the eval video and the inputs of one case into ``case_dir`` (overwrites)."""
        inp, ev = case_dir / "input", case_dir / "eval"
        inp.mkdir(parents=True, exist_ok=True)
        ev.mkdir(parents=True, exist_ok=True)
        video = ev / "reference.mp4"
        with tempfile.TemporaryDirectory(prefix="drivemirror_prep_") as work:
            if case.dataset == "physicalai":
                from . import physicalai

                root = self.physicalai()
                physicalai.prepare_video(case, root, video)
                calibration = physicalai.calibration(case, root)
                ego = (lambda: physicalai.ego_trajectory(case, root, calibration))
            elif case.dataset == "navsim":
                from . import navsim

                frames, excerpt = navsim.case_log(case, self.roots.require("navsim"))
                # with --nuplan-db-root the shipped frame list is re-derived from the nuPlan database and checked
                db = find_nuplan_db(self.roots, case.get("log_name")) if self.roots.nuplan_db is not None else None
                navsim.prepare_video(case, self.nuplan(), video, Path(work), "front", db, excerpt)
                calibration = navsim.calibration(case, excerpt)
                ego = (lambda: navsim.ego_trajectory(case, frames, excerpt, calibration))
            elif case.dataset == "nuscenes":
                from . import nuscenes

                index = self.nuscenes()
                nuscenes.prepare_video(case, index, video, Path(work))
                calibration = nuscenes.calibration(case, index)
                ego = (lambda: nuscenes.ego_trajectory(case, index, calibration))
            else:
                raise ValueError(f"unknown dataset {case.dataset!r}")
        write_json(inp / "camera_calibration.json", calibration)
        write_json(ev / "camera_calibration.json", calibration)
        if case.task == "v2c":
            _link_or_copy(video, inp / "reference.mp4")
        else:
            from .media import first_frame

            first_frame(video, inp / "first_frame.png")
            shutil.copyfile(description_path(case.case_id), inp / "description.md")
            write_json(inp / "ego_trajectory.json", ego())


def run_eval_preparers(case: Case, roots: RawRoots, case_dir: Path, log: Callable[[str], None] = _log,
                       overwrite: bool = False) -> list[str]:
    """Call the geometry / appearance reference preparers if those modules are installed.

    A preparer whose outputs all exist is skipped unless ``overwrite``.
    """
    import importlib

    done = []
    for name, module_name in EVAL_PREPARERS:
        if not overwrite and all((Path(case_dir) / "eval" / f).is_file() for f in EVAL_OUTPUTS[name]):
            continue
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as error:
            log(f"  [skip] {name} references: {module_name} is not available ({error})")
            continue
        prepare_case = getattr(module, "prepare_case", None)
        if prepare_case is None:
            log(f"  [skip] {name} references: {module_name}.prepare_case is missing")
            continue
        prepare_case(case, roots, case_dir)
        done.append(name)
    return done


def update_manifest(out: Path, cases: list[Case]) -> Path:
    from drivemirror import __version__

    from .media import ffmpeg_version

    path = Path(out) / "manifest.json"
    existing = read_json(path) if path.is_file() else {}
    entries = {(c["task"], c["case_id"]): c for c in existing.get("cases", [])}
    for case in cases:
        entries[(case.task, case.case_id)] = {"task": case.task, "case_id": case.case_id, "dataset": case.dataset}
    from drivemirror.common.cases import load_cases

    order = {(c.task, c.case_id): i for i, c in enumerate(load_cases("all"))}  # benchmark order
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "cases": sorted(entries.values(), key=lambda c: (order.get((c["task"], c["case_id"]), len(order)), c["case_id"])),
        "prepared_with": {"drivemirror": __version__, "ffmpeg": ffmpeg_version()},
    }
    return write_json(path, manifest)


def prepare_cases(cases: list[Case], roots: RawRoots, out: Path, *, with_eval: bool = False,
                  overwrite: bool = False, workers: int = 1, log: Callable[[str], None] = _log) -> dict[str, list[str]]:
    """Prepare ``cases`` into ``out``; returns {"prepared": [...], "skipped": [...], "failed": [...]}."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    preparer = Preparer(roots, cases, log)
    status: dict[str, list[str]] = {"prepared": [], "skipped": [], "failed": []}

    def one(case: Case) -> None:
        key = f"{case.task}/{case.case_id}"
        case_dir = data_case_dir(out, case.task, case.case_id)
        try:
            if is_complete(case, case_dir) and not overwrite:
                log(f"[skip] {key}: inputs exist (pass --overwrite to rebuild)")
                status["skipped"].append(key)
            else:
                started = time.time()
                preparer.build(case, case_dir)
                log(f"[ok]   {key} ({case.dataset}) in {time.time() - started:.1f} s")
                status["prepared"].append(key)
            if with_eval:
                run_eval_preparers(case, roots, case_dir, log, overwrite=overwrite)
        except Exception as error:  # noqa: BLE001 - report per case, continue with the others
            log(f"[fail] {key}: {type(error).__name__}: {error}")
            status["failed"].append(key)

    if any(c.dataset == "nuscenes" for c in cases):
        try:
            preparer.nuscenes()
        except Exception as error:  # noqa: BLE001
            log(f"[fail] nuScenes metadata: {type(error).__name__}: {error}")
            for case in [c for c in cases if c.dataset == "nuscenes"]:
                status["failed"].append(f"{case.task}/{case.case_id}")
            cases = [c for c in cases if c.dataset != "nuscenes"]
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(one, cases))
    else:
        for case in cases:
            one(case)
    done = [c for c in cases if f"{c.task}/{c.case_id}" not in status["failed"]]
    if done:
        update_manifest(out, done)
    print(f"prepared {len(status['prepared'])}, skipped {len(status['skipped'])}, failed {len(status['failed'])}",
          file=sys.stderr)
    return status
