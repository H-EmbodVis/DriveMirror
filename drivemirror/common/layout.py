"""Directory conventions for raw datasets, prepared data, submissions and evaluation runs."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class RawRoots:
    """Local roots of the public datasets (any may be None if that dataset is not needed)."""

    physicalai: Path | None = None  # Hugging Face snapshot of nvidia/PhysicalAI-Autonomous-Vehicles
    navsim: Path | None = None  # OpenScene / NAVSIM root (navsim_logs/...)
    nuplan_sensor: Path | None = None  # nuPlan sensor_blobs root (camera / lidar)
    nuscenes: Path | None = None  # nuScenes v1.0-trainval root (samples/, sweeps/, v1.0-trainval/)
    nuplan_db: Path | None = None  # nuPlan v1.1 log databases root (splits/<split>/<log>.db)

    def require(self, name: str) -> Path:
        value = getattr(self, name)
        if value is None:
            flag = "--" + name.replace("_", "-") + "-root"
            raise SystemExit(f"error: this case needs {flag}")
        return value


def add_raw_root_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--physicalai-root", type=Path, help="local snapshot of nvidia/PhysicalAI-Autonomous-Vehicles")
    parser.add_argument("--navsim-root", type=Path, help="OpenScene/NAVSIM root containing navsim_logs/")
    parser.add_argument("--nuplan-sensor-root", type=Path, help="nuPlan sensor_blobs root")
    parser.add_argument("--nuscenes-root", type=Path, help="nuScenes root (samples/, sweeps/, v1.0-trainval/)")
    parser.add_argument("--nuplan-db-root", type=Path,
                        help="nuPlan v1.1 log databases (nuplan-v1.1/splits/<split>/<log>.db); needed for NAVSIM "
                        "evaluation references (default: the splits/ folder next to --nuplan-sensor-root); when "
                        "given, data prepare also re-derives and checks the shipped NAVSIM frame lists")


def raw_roots_from_args(args: argparse.Namespace) -> RawRoots:
    return RawRoots(
        physicalai=getattr(args, "physicalai_root", None),
        navsim=getattr(args, "navsim_root", None),
        nuplan_sensor=getattr(args, "nuplan_sensor_root", None),
        nuscenes=getattr(args, "nuscenes_root", None),
        nuplan_db=getattr(args, "nuplan_db_root", None),
    )


def find_nuplan_db(roots: RawRoots, log: str) -> Path:
    """The nuPlan v1.1 log database ``<log>.db`` of a NAVSIM case.

    Searched under ``--nuplan-db-root`` (``<root>/<log>.db``, ``<root>/<split>/<log>.db`` or
    ``<root>/splits/<split>/<log>.db``) and in the public layout next to the sensor root
    (``nuplan-v1.1/splits/<split>/<log>.db`` beside ``nuplan-v1.1/sensor_blobs/``). Only fixed-depth patterns are
    used, so the (large) sensor tree is never walked.
    """
    bases = [Path(roots.nuplan_db)] if roots.nuplan_db is not None else []
    if roots.nuplan_sensor is not None:
        bases.append(Path(roots.nuplan_sensor).parent)
    for base in bases:
        for pattern in (f"{log}.db", f"*/{log}.db", f"splits/*/{log}.db", f"nuplan-v1.1/splits/*/{log}.db"):
            found = sorted(p for p in base.glob(pattern) if p.is_file())  # skip broken links
            if found:
                return found[0]
    raise FileNotFoundError(f"nuPlan database {log}.db not found (pass --nuplan-db-root with "
                            f"nuplan-v1.1/splits/<split>/{log}.db, or place splits/ next to sensor_blobs/)")


def data_case_dir(data_root: Path, task: str, case_id: str) -> Path:
    return Path(data_root) / task / case_id


def input_dir(data_root: Path, task: str, case_id: str) -> Path:
    return data_case_dir(data_root, task, case_id) / "input"


def eval_dir(data_root: Path, task: str, case_id: str) -> Path:
    return data_case_dir(data_root, task, case_id) / "eval"


def sub_case_dir(sub_root: Path, agent: str, task: str, case_id: str) -> Path:
    return Path(sub_root) / agent / task / case_id


def run_case_dir(run_root: Path, agent: str, task: str, case_id: str) -> Path:
    return Path(run_root) / agent / task / case_id


def list_agents(root: Path) -> list[str]:
    root = Path(root)
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")) if root.is_dir() else []
