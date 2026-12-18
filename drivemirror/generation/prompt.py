"""Generation prompts: the single ``prompt.md`` each agent received for a V2C or IT2C scene.

Prompt protocol ``unified/1`` (V2C ``drivemirror-generation/2.3-unified``, IT2C
``drivemirror-generation/2.5-unified``), including the Blender MCP note.

The prompt depends on three facts about a case, all read from its prepared inputs:

* the task (``v2c`` or ``it2c``),
* the lens model in ``input/camera_calibration.json`` (``ftheta`` = original PhysicalAI-AV fisheye clip with the ego
  hood in view; ``pinhole`` = NAVSIM / nuScenes native perspective camera),
* the render settings (fixed for the benchmark: 1280x720, 24 fps, 192 frames, 8 s).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROMPTS = Path(__file__).with_name("prompts")
PROMPT_PROTOCOL = "unified/1"
# 2.1: no budget, deadline or remaining time in the prompt; 2.2: Cycles on the GPU whenever Blender finds one;
# 2.3: "deliver early" opens the render-and-compare step. IT2C 2.5: 2 Hz ego-trajectory input.
PROTOCOL_VERSIONS = {
    "v2c": "drivemirror-generation/2.3-unified",
    "it2c": "drivemirror-generation/2.5-unified",
}
SCENE_SCHEMA = "drivemirror-scene/1"
RENDER = {"width": 1280, "height": 720, "fps": 24, "frames": 192, "duration": 8}
# Executables as the prompt names them inside the task container.
CONTAINER_BLENDER = "blender"
CONTAINER_PYTHON = "python3"

NATIVE = (
    "comes from an ordinary (non-fisheye) perspective camera and was only resized: it was not undistorted, "
    "re-projected or cropped. Slight residual lens distortion may remain near the image edges; match the central "
    "region first and note any edge mismatch as an assumption."
)
# V2C only: NAVSIM / nuScenes cameras record at ~10-12 Hz, resampled to 24 fps by zero-order hold.
HELD_FRAMES = (
    " The source camera may record fewer images per second than the video frame rate, so a briefly repeated "
    "frame is a held image, not a stop."
)
# Fisheye input shows the ego hood; the reconstruction must not (execution requirement 9, inspection question f).
HOOD_RULE = {
    "v2c": (
        "\n9. The ego vehicle's own hood is visible at the bottom of the fisheye video, but no part of the ego car may "
        "appear in your scene or render: do not model the hood, bonnet, dashboard or mirrors, and show the road and "
        "scene wherever the hood covers the video."
    ),
    "it2c": (
        "\n9. The ego vehicle's own hood is visible at the bottom of the fisheye first frame, but no part of the ego "
        "car may appear in your scene or render: do not model the hood, bonnet, dashboard or mirrors, and show the "
        "road and scene wherever the hood covers the first frame."
    ),
}
HOOD_CHECK = {
    "v2c": "\n   - (f) Is every part of the ego car absent from your render, with road and scene where the hood covers the video?",
    "it2c": (
        "\n   - (f) Is every part of the ego car absent from your render, with road and scene where the hood covers "
        "the first frame?"
    ),
}
# The Blender MCP note goes into the environment list, just before the checker line.
MCP_ANCHOR = "\n- `python3 check_submission.py` validates"
TASKS = ("v2c", "it2c")


@dataclass(frozen=True)
class PromptCase:
    """What the prompt needs to know about one case."""

    task: str
    fisheye: bool
    render: dict


def _read(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8")


def check_task(task: str) -> str:
    if task not in TASKS:
        raise ValueError(f"unknown task {task!r}; expected one of {TASKS}")
    return task


def prompt_case(task: str, calibration: dict[str, Any], render: dict | None = None) -> PromptCase:
    """Derive the prompt facts from a parsed ``camera_calibration.json``."""
    model = (calibration.get("camera") or {}).get("model")
    if model not in ("ftheta", "pinhole"):
        raise ValueError(f"camera_calibration.json: unsupported camera model {model!r} (expected ftheta or pinhole)")
    return PromptCase(task=check_task(task), fisheye=model == "ftheta", render=dict(render or RENDER))


def camera_notes(case: PromptCase) -> str:
    if case.fisheye:
        return _read(f"camera_fisheye_{case.task}.md").strip()
    image = "video" if case.task == "v2c" else "first frame"
    source = f"The {image} " + NATIVE + (HELD_FRAMES if case.task == "v2c" else "")
    return _read("camera_pinhole.md").strip().replace("{{SOURCE_NOTE}}", source).replace("{{IMAGE}}", image)


def add_mcp_note(prompt: str) -> str:
    """Insert the Blender MCP bullet into the environment list (or append it when there is no such list)."""
    note = _read("mcp_note.md").rstrip("\n")
    at = prompt.find(MCP_ANCHOR)
    if at < 0:
        return prompt.rstrip("\n") + "\n\n" + note + "\n"
    return prompt[:at] + "\n" + note + prompt[at:]


def build_prompt(
    case: PromptCase,
    *,
    blender: str = CONTAINER_BLENDER,
    python: str = CONTAINER_PYTHON,
    mcp: bool = True,
) -> str:
    """The complete prompt for one case (there is no separate system prompt).

    ``mcp=True`` (default, as in every reported run) adds the Blender MCP note.
    """
    render = case.render
    values = {
        "DURATION": f"{render['duration']:g}",
        "WIDTH": render["width"],
        "HEIGHT": render["height"],
        "FPS": render["fps"],
        "FRAMES": render["frames"],
        "CAMERA_NOTES": camera_notes(case),
        "LENS_MODEL": "fisheye" if case.fisheye else "perspective",
        "WORKSPACE_RULES": _read("workspace_rules.md").strip(),
        "HOOD_RULE": HOOD_RULE[case.task] if case.fisheye else "",
        "HOOD_CHECK": HOOD_CHECK[case.task] if case.fisheye else "",
    }
    text = _read(f"{case.task}.md")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", str(value))
    text = text.replace("{{BLENDER}}", blender).replace("{{PYTHON}}", python)
    if "{{" in text:
        raise ValueError("the prompt template has an unfilled placeholder")
    return add_mcp_note(text) if mcp else text


def input_dir_for(data_root: Path, task: str, case_id: str) -> Path:
    return Path(data_root) / check_task(task) / case_id / "input"


def prompt_for_case(data_root: Path, task: str, case_id: str, *, mcp: bool = True) -> str:
    """Build the prompt of a prepared case under ``DATA/<task>/<case_id>/input``."""
    calibration_path = input_dir_for(data_root, task, case_id) / "camera_calibration.json"
    if not calibration_path.is_file():
        raise FileNotFoundError(
            f"{calibration_path} not found; prepare the case first (drivemirror data prepare --task {task} --case {case_id})"
        )
    calibration = json.loads(calibration_path.read_text(encoding="utf-8"))
    return build_prompt(prompt_case(task, calibration), mcp=mcp)
