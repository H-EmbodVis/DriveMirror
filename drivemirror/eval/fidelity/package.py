"""Freeze the per-pair inputs of the fidelity judge (visual and basic_code stages).

A *pair* is one candidate delivery (agent, task, case) judged against the frozen checkpoint bank
of its scene. This module reproduces the input freezing used for the reported fidelity scores:

* ``visual`` stage. V2C: ``reference.mp4`` (the input video), ``candidate.mp4`` (the delivered
  ``render.mp4``) and ``rubrics.json`` (the scene's bank, byte-identical to
  ``data/banks/fidelity/v2c/<case>.json``). IT2C: the four task inputs (``first_frame.png``,
  ``description.md``, ``camera_calibration.json``, ``ego_trajectory.json``), the generation
  instruction as ``task_instructions.md``, ``render_requirements.json``, ``candidate.mp4`` and
  ``rubrics.json``. No candidate code, calibration (V2C), scores or agent identity enter this stage.
* ``basic_code`` stage, only for pairs whose validated visual delivery marked Basic checkpoints
  ``needs_code``: the same media, the bank restricted to those checkpoints, ``visual_pending.json``
  (the requests bound to the visual score's SHA-256), the candidate's Python sources under
  ``source_code/`` with ``code_manifest.json`` and, for V2C, ``reference_calibration.json``.

Every input directory ends with ``inputs.json`` binding all file hashes; its canonical SHA-256 is the
``input_fingerprint`` a delivery must echo. Freezing is deterministic: the same data, submission
and bank produce byte-identical inputs.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from drivemirror.common.cases import repo_data_dir
from drivemirror.eval.fidelity import contract as it2c_contract
from drivemirror.eval.fidelity import runtime_v2c

TASKS = ("v2c", "it2c")
STAGES = ("visual", "basic_code")
V2C_CALIBRATION_FIELDS = ("version", "units", "camera", "image", "ego_frame", "camera_to_ego", "matrix_convention")
IT2C_SCENE_FILES = ("first_frame.png", "description.md", "camera_calibration.json", "ego_trajectory.json")
IT2C_RENDER_REQUIREMENTS = {"width": 1280, "height": 720, "fps": 24, "frames": 192, "duration": 8}
MAX_SOURCE_BYTES = 32 * 1024 ** 2
DEFAULT_CANDIDATE_ID = "candidate01"


class PackageError(ValueError):
    """A pair cannot be frozen (missing media, missing visual delivery, no code to inspect...)."""


def dump_json(value: Any) -> str:
    """Serialisation used for every frozen JSON input (identical to the scoring runtime writer)."""
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_json(value), encoding="utf-8")


def sha256(path: Path) -> str:
    return runtime_v2c.sha(path)


def banks_dir(task: str) -> Path:
    return repo_data_dir() / "banks" / "fidelity" / task


def bank_path(task: str, case_id: str, banks_root: Path | None = None) -> Path:
    root = Path(banks_root) / task if banks_root else banks_dir(task)
    path = root / f"{case_id}.json"
    if not path.is_file():
        raise PackageError(f"no fidelity bank for {task}/{case_id} at {path}")
    return path


def load_bank(task: str, case_id: str, banks_root: Path | None = None) -> dict:
    bank = json.loads(bank_path(task, case_id, banks_root).read_text(encoding="utf-8"))
    if bank.get("case_id") != case_id:
        raise PackageError(f"bank file for {case_id} names {bank.get('case_id')!r}")
    if task == "v2c":
        runtime_v2c.tree(bank)
        if runtime_v2c.scoring_bank(bank) != bank:
            raise PackageError(f"{case_id}: bank carries fields outside the scoring projection")
    else:
        it2c_contract.tree(bank)
        if it2c_contract.scoring_bank(bank) != bank:
            raise PackageError(f"{case_id}: bank carries fields outside the scoring projection")
    return bank


def pair_id(case_id: str, candidate_id: str = DEFAULT_CANDIDATE_ID) -> str:
    return f"{case_id}__{candidate_id}"


def _copy(source: Path, target: Path) -> str:
    if not source.is_file():
        raise PackageError(f"missing input file: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    digest = sha256(target)
    if sha256(source) != digest:
        raise PackageError(f"file changed while copying: {source}")
    return digest


def _bindings(directory: Path) -> dict[str, str]:
    return {p.relative_to(directory).as_posix(): sha256(p)
            for p in sorted(directory.rglob("*")) if p.is_file() and p.name != "inputs.json"}


def source_files(delivery: Path) -> list[dict]:
    """Python sources of one delivery (``build.py`` plus helpers); empty when there is no build.py."""
    root = Path(delivery).resolve()
    if not (root / "build.py").is_file():
        return []
    rows = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root)
        if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
            continue
        if not path.resolve().is_relative_to(root):
            raise PackageError(f"candidate source escapes its delivery: {rel}")
        if path.is_file():
            rows.append({"relative": rel.as_posix(), "path": path, "sha256": sha256(path), "bytes": path.stat().st_size})
    if sum(r["bytes"] for r in rows) > MAX_SOURCE_BYTES:
        raise PackageError("candidate sources exceed 32 MiB; select the needed modules explicitly instead of truncating")
    return rows


def resolve_task_instructions(case_id: str, submission: Path, data_root: Path,
                              override: Path | None = None) -> Path | str:
    """Locate the generation instruction an IT2C candidate received (``task_instructions.md``).

    Search order: ``override`` (a file, or a directory with ``<case_id>.md``), then
    ``instruction.md`` / ``prompt.md`` inside the submission directory, then the prompt rebuilt from the
    prepared case with ``drivemirror.generation.prompt.prompt_for_case`` (the reported setting, with the Blender MCP
    note; pass ``override`` for candidates generated with ``--no-mcp``).
    """
    if override is not None:
        override = Path(override)
        path = override / f"{case_id}.md" if override.is_dir() else override
        if not path.is_file():
            raise PackageError(f"task instructions not found: {path}")
        return path
    for name in ("instruction.md", "prompt.md"):
        if (submission / name).is_file():
            return submission / name
    try:  # rebuild the prompt of the prepared case with the generation package
        from drivemirror.generation.prompt import prompt_for_case

        return prompt_for_case(Path(data_root), "it2c", case_id)
    except (ImportError, FileNotFoundError):
        pass
    raise PackageError(
        f"{case_id}: no task instructions; pass --task-instructions FILE|DIR or keep instruction.md in the submission")


@dataclass(frozen=True)
class Pair:
    """One (agent, task, case) candidate with the roots needed to freeze its judge inputs."""

    task: str
    case_id: str
    agent: str
    data_root: Path
    submission: Path  # SUB/<agent>/<task>/<case_id>
    candidate_id: str = DEFAULT_CANDIDATE_ID
    banks_root: Path | None = None
    task_instructions: Path | None = None

    @property
    def pair_id(self) -> str:
        return pair_id(self.case_id, self.candidate_id)

    @property
    def input_dir(self) -> Path:
        return Path(self.data_root) / self.task / self.case_id / "input"

    @property
    def candidate_video(self) -> Path:
        return Path(self.submission) / "render.mp4"


def _finish(inp: Path, pair: Pair, stage: str, bank_sha: str, visual_score_sha: str | None) -> dict:
    meta: dict[str, Any]
    if pair.task == "v2c":
        meta = {"schema": runtime_v2c.INPUT_SCHEMA, "stage": stage, "pair_id": pair.pair_id, "case_id": pair.case_id,
                "candidate_id": pair.candidate_id, "full_scoring_bank_sha256": bank_sha, "file_sha256": _bindings(inp),
                "evidence_policy": "two_videos_only" if stage == "visual" else "requested_nonvisual_basic_only"}
    else:
        meta = {"schema": it2c_contract.INPUT_SCHEMA, "stage": stage, "case_id": pair.case_id, "pair_id": pair.pair_id,
                "candidate_id": pair.candidate_id, "full_scoring_bank_sha256": bank_sha, "file_sha256": _bindings(inp),
                "evidence_policy": "image_text_and_candidate_visual" if stage == "visual" else "requested_nonvisual_basic_only"}
    if visual_score_sha is not None:
        meta["visual_score_sha256"] = visual_score_sha
    write_json(inp / "inputs.json", meta)
    return meta


def _common_media(pair: Pair, inp: Path) -> None:
    if not pair.candidate_video.is_file():
        raise PackageError(f"{pair.agent}/{pair.task}/{pair.case_id}: missing render.mp4")
    if pair.task == "v2c":
        _copy(pair.input_dir / "reference.mp4", inp / "reference.mp4")
    else:
        for name in IT2C_SCENE_FILES:
            _copy(pair.input_dir / name, inp / name)
        instructions = resolve_task_instructions(pair.case_id, Path(pair.submission), Path(pair.data_root),
                                                 pair.task_instructions)
        if isinstance(instructions, Path):
            _copy(instructions, inp / "task_instructions.md")
        else:
            (inp / "task_instructions.md").write_text(instructions, encoding="utf-8")
        write_json(inp / "render_requirements.json", IT2C_RENDER_REQUIREMENTS)
    _copy(pair.candidate_video, inp / "candidate.mp4")


def freeze_visual(pair: Pair, inp: Path) -> dict:
    """Write the visual-stage judge inputs of ``pair`` into the empty directory ``inp``; return inputs.json."""
    inp = Path(inp)
    if inp.exists() and any(inp.iterdir()):
        raise PackageError(f"input directory is not empty: {inp}")
    inp.mkdir(parents=True, exist_ok=True)
    source = bank_path(pair.task, pair.case_id, pair.banks_root)
    load_bank(pair.task, pair.case_id, pair.banks_root)
    _common_media(pair, inp)
    bank_sha = _copy(source, inp / "rubrics.json")
    return _finish(inp, pair, "visual", bank_sha, None)


def visual_fingerprint(pair: Pair, scratch: Path) -> str:
    """Input fingerprint of the visual stage, recomputed by freezing it again into ``scratch``."""
    target = Path(scratch) / "visual_input"
    if target.exists():
        shutil.rmtree(target)
    meta = freeze_visual(pair, target)
    return runtime_v2c.canonical_sha(meta)


def load_visual_delivery(visual_dir: Path) -> dict:
    """Read a collected, host-validated visual delivery (``RUN/.../fidelity/visual``)."""
    visual_dir = Path(visual_dir)
    scores = visual_dir / "checkpoint_scores.json"
    validation = visual_dir / "validation.json"
    if not scores.is_file() or not validation.is_file():
        raise PackageError(f"no collected visual delivery in {visual_dir}")
    report = json.loads(validation.read_text(encoding="utf-8"))
    if report.get("valid") is not True or report.get("stage") != "visual":
        raise PackageError(f"visual delivery in {visual_dir} is not a valid visual-stage delivery")
    document = json.loads(scores.read_text(encoding="utf-8"))
    return {"document": document, "score_sha256": sha256(scores)}


def pending_requests(document: dict) -> list[dict]:
    return [row for row in document["checkpoint_scores"] if row.get("verdict") == "needs_code"]


def freeze_basic(pair: Pair, inp: Path, visual: dict, *, check_fingerprint: Path | None = None) -> dict:
    """Write the basic_code-stage inputs for the ``needs_code`` rows of a validated visual delivery.

    ``visual`` is :func:`load_visual_delivery` output. When ``check_fingerprint`` (a scratch
    directory) is given, the visual inputs are re-frozen and must match the delivery's fingerprint.
    """
    inp = Path(inp)
    if inp.exists() and any(inp.iterdir()):
        raise PackageError(f"input directory is not empty: {inp}")
    document = visual["document"]
    if document.get("case_id") != pair.case_id or document.get("pair_id") != pair.pair_id:
        raise PackageError(f"visual delivery belongs to {document.get('pair_id')!r}, not {pair.pair_id!r}")
    if check_fingerprint is not None and visual_fingerprint(pair, check_fingerprint) != document.get("input_fingerprint"):
        raise PackageError(f"{pair.pair_id}: visual delivery was produced from different inputs")
    requests = pending_requests(document)
    if not requests:
        raise PackageError(f"{pair.pair_id}: the visual delivery requested no code inspection")
    code = source_files(Path(pair.submission))
    if not code:
        raise PackageError(f"{pair.pair_id}: the delivery has no build.py; requested checkpoints stay unscored")
    bank = load_bank(pair.task, pair.case_id, pair.banks_root)
    bank_sha = sha256(bank_path(pair.task, pair.case_id, pair.banks_root))
    ids = [row["checkpoint_id"] for row in requests]
    if pair.task == "v2c":
        for row in requests:
            runtime_v2c.validate_code_request(row)
        subset = runtime_v2c.subset_bank(bank, ids)
    else:
        for row in requests:
            it2c_contract.validate_code_request(row)
        subset = it2c_contract.subset_bank(bank, ids)
    inp.mkdir(parents=True, exist_ok=True)
    _common_media(pair, inp)
    write_json(inp / "rubrics.json", subset)
    files = []
    for record in code:
        name = "source_code/" + record["relative"]
        _copy(record["path"], inp / name)
        if pair.task == "v2c":
            files.append({"path": name, "sha256": record["sha256"], "role": "candidate_bpy_source",
                          "lines": len((inp / name).read_text(encoding="utf-8").splitlines())})
        else:
            files.append({"path": name, "sha256": record["sha256"]})
    if pair.task == "v2c":
        calibration_path = pair.input_dir / "camera_calibration.json"
        if calibration_path.is_file():
            calibration = json.loads(calibration_path.read_text(encoding="utf-8"))
            clean = {k: deepcopy(v) for k, v in calibration.items() if k in V2C_CALIBRATION_FIELDS}
            write_json(inp / "reference_calibration.json", clean)
            files.append({"path": "reference_calibration.json", "sha256": sha256(inp / "reference_calibration.json"),
                          "role": "reference_camera_parameters",
                          "lines": len((inp / "reference_calibration.json").read_text(encoding="utf-8").splitlines())})
        manifest = {"entry": "source_code/build.py", "files": files,
                    "binding_kind": "same_selected_delivery_and_frozen_hashes",
                    "restriction": "Basic-only auxiliary evidence; no execution, no S/D scoring, no author report as evidence"}
    else:
        manifest = {"schema": "drivemirror-it2c-score-code/1", "entry": "source_code/build.py", "files": files}
    write_json(inp / "code_manifest.json", manifest)
    write_json(inp / "visual_pending.json", {
        "pair_id": pair.pair_id, "case_id": pair.case_id, "checkpoint_ids": ids, "requests": requests,
        "visual_score_sha256": visual["score_sha256"], "visual_input_fingerprint": document["input_fingerprint"]})
    return _finish(inp, pair, "basic_code", bank_sha, visual["score_sha256"])


def task_token(agent: str, task: str, case_id: str) -> str:
    """Short anonymous token that keeps agent names out of judge task names."""
    return hashlib.sha256(f"{agent}\0{task}\0{case_id}".encode()).hexdigest()[:10]


def relpath(path: Path, start: Path) -> str:
    return Path(os.path.relpath(Path(path).resolve(), Path(start).resolve())).as_posix()
