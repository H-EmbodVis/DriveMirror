"""Format-only checker for DriveMirror deliveries (standard library only).

Copied into every generation workspace as ``check_submission.py``, run by the
Harbor verifier and by ``drivemirror gen check``. It checks the delivery
contract of the generation prompt; it never judges similarity and carries no
reference data. This is the checker the reported runs used, with the scene schema
string ``drivemirror-scene/1``.

* Gate errors make a delivery unscorable (missing build.py / scene.blend /
  render.mp4, wrong video size, frame rate or frame count, unopenable blend,
  a render engine other than Cycles).
* Format errors only block world-dependent measurements (world.json contract,
  declared camera and actor roots in scene.blend, missing observations/report).
* A delivery is complete when all six deliverables exist.

    python3 check_submission.py [output_dir]      (reads ./task.json)
"""

import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

SCHEMA = "drivemirror-scene/1"
SEMANTIC_TYPES = ("vehicle", "pedestrian", "object")
ROLES = ("key", "context")
GATE_FILES = ("build.py", "scene.blend", "render.mp4")
CONTRACT_FILES = ("world.json", "observations.md", "report.md")
DELIVERABLES = GATE_FILES + CONTRACT_FILES
INPUT_NAMES = ("reference.mp4", "description.md")
MARKER = "DRIVEMIRROR_CHECK "
BLEND_SCRIPT = (
    "import bpy, json; s = bpy.context.scene; "
    f"print({MARKER!r} + json.dumps({{"
    "'camera': s.camera.name if s.camera else None, "
    "'fps': s.render.fps / s.render.fps_base, "
    "'frame_start': s.frame_start, 'frame_end': s.frame_end, "
    "'engine': s.render.engine, 'cycles_device': s.cycles.device, "
    "'objects': {o.name: (o.parent.name if o.parent else None) for o in bpy.data.objects}}))"
)


def probe_video(path):
    result = subprocess.run(
        [
            os.environ.get("FFPROBE", "ffprobe"),
            "-v",
            "error",
            "-count_frames",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,avg_frame_rate,nb_read_frames",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(f"ffprobe failed: {result.stderr.strip()[-500:]}")
    streams = json.loads(result.stdout).get("streams") or []
    if not streams:
        raise RuntimeError("render.mp4 has no video stream")
    stream = streams[0]
    numerator, denominator = map(int, stream["avg_frame_rate"].split("/"))
    return {
        "width": stream["width"],
        "height": stream["height"],
        "fps": numerator / denominator if denominator else 0.0,
        "frames": int(stream["nb_read_frames"]),
    }


def check_world(world, render):
    """Return contract errors in a parsed world.json."""
    errors = []
    if not isinstance(world, dict):
        return ["world.json must be a JSON object"]
    if world.get("schema") != SCHEMA:
        errors.append(f'world.json "schema" must be "{SCHEMA}"')
    if world.get("frame_count") != render["frames"]:
        errors.append(f'world.json "frame_count" must be {render["frames"]}')
    if (
        type(world.get("fps")) not in (int, float)
        or not math.isfinite(world["fps"])
        or abs(world["fps"] - render["fps"]) > 0.01
    ):
        errors.append(f'world.json "fps" must be {render["fps"]}')
    camera = world.get("camera")
    if not isinstance(camera, dict) or not isinstance(camera.get("object"), str):
        errors.append('world.json "camera.object" must name the scene camera')
    actors = world.get("actors")
    if not isinstance(actors, list) or not actors:
        errors.append('world.json "actors" must be a nonempty list')
        actors = []
    seen = set()
    for index, actor in enumerate(actors):
        where = f"actors[{index}]"
        if not isinstance(actor, dict):
            errors.append(f"{where} must be an object")
            continue
        actor_id = actor.get("actor_id")
        if not isinstance(actor_id, str) or not actor_id.strip():
            errors.append(f"{where}.actor_id must be a nonempty string")
        elif actor_id in seen:
            errors.append(f"{where}.actor_id {actor_id!r} is duplicated")
        if isinstance(actor_id, str):
            seen.add(actor_id)
        if not isinstance(actor.get("root_object"), str) or not actor["root_object"]:
            errors.append(f"{where}.root_object must name a Blender object")
        if actor.get("semantic_type") not in SEMANTIC_TYPES:
            errors.append(f"{where}.semantic_type must be one of {SEMANTIC_TYPES}")
        if actor.get("role") not in ROLES:
            errors.append(f"{where}.role must be one of {ROLES}")
    if not any(isinstance(a, dict) and a.get("role") == "key" for a in actors):
        errors.append('world.json needs at least one actor with role "key"')
    events = world.get("events")
    if not isinstance(events, list):
        errors.append('world.json "events" must be a list')
    else:
        for index, event in enumerate(events):
            if not isinstance(event, dict) or not all(
                type(event.get(k)) in (int, float) and math.isfinite(event[k])
                for k in ("t_start", "t_end")
            ):
                errors.append(f"events[{index}] needs numeric t_start and t_end")
            elif not 0 <= event["t_start"] <= event["t_end"] <= render["duration"]:
                errors.append(f"events[{index}] interval must lie within the clip")
            if isinstance(event, dict) and (
                not isinstance(event.get("actors", []), list)
                or any(
                    not isinstance(a, str) or a not in seen
                    for a in event.get("actors", [])
                )
            ):
                errors.append(f"events[{index}] refers to an undeclared actor")
    if not isinstance(world.get("uncertain", []), list):
        errors.append('world.json "uncertain" must be a list')
    return errors


def probe_blend(blend, blender, timeout=300):
    result = subprocess.run(
        [
            str(blender),
            "--factory-startup",
            "-b",
            str(blend),
            "--python-exit-code",
            "2",
            "--python-expr",
            BLEND_SCRIPT,
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    for line in result.stdout.splitlines():
        if not result.returncode and line.startswith(MARKER):
            return json.loads(line[len(MARKER) :])
    raise RuntimeError(
        f"scene.blend could not be opened: {(result.stderr or result.stdout)[-500:]}"
    )


def descendants(parents, root):
    children = {}
    for name, parent in parents.items():
        children.setdefault(parent, []).append(name)
    found, stack = set(), [root]
    while stack:
        name = stack.pop()
        found.add(name)
        stack.extend(children.get(name, []))
    return found


def check_blend(info, world, render):
    errors, warnings = [], []
    camera = world.get("camera")
    camera = camera.get("object") if isinstance(camera, dict) else None
    if info["camera"] is None:
        errors.append("scene.blend has no scene camera")
    elif camera and info["camera"] != camera:
        errors.append(
            f"scene camera is {info['camera']!r}, world.json declares {camera!r}"
        )
    owner = {}
    actors = world.get("actors")
    for actor in actors if isinstance(actors, list) else []:
        root = actor.get("root_object") if isinstance(actor, dict) else None
        if not isinstance(root, str):
            continue
        if root not in info["objects"]:
            errors.append(f"actor root {root!r} does not exist in scene.blend")
            continue
        for name in descendants(info["objects"], root):
            if name in owner:
                errors.append(
                    f"object {name!r} belongs to both {owner[name]!r} and {actor.get('actor_id')!r}"
                )
            owner[name] = actor.get("actor_id")
    if abs(info["fps"] - render["fps"]) > 0.01:
        errors.append(f"scene fps is {info['fps']}, task fps is {render['fps']}")
    if info["frame_end"] - info["frame_start"] + 1 != render["frames"]:
        errors.append(
            f"scene frame range {info['frame_start']}-{info['frame_end']} "
            f"does not span {render['frames']} frames"
        )
    return errors, warnings


def build_sources(output):
    """build.py plus local modules it imports; comparison scripts are free to read inputs."""
    build = output / "build.py"
    if not build.is_file():
        return []
    text = build.read_text(errors="replace")
    imported = re.findall(r"^\s*(?:from|import)\s+([A-Za-z_]\w*)", text, re.MULTILINE)
    return [build] + [
        output / f"{name}.py"
        for name in sorted(set(imported))
        if (output / f"{name}.py").is_file()
    ]


def check_submission(output, render, blender=None):
    """Gate errors make a submission unscorable; format errors only block
    world-dependent measurements (editing, control, ego trajectory)."""
    output = Path(output)
    report = {
        "gate_errors": [],
        "format_errors": [],
        "warnings": [],
        "video": None,
        "blend": None,
    }
    for name in GATE_FILES:
        if not (output / name).is_file():
            report["gate_errors"].append(f"missing {name}")
    for name in CONTRACT_FILES:
        if not (output / name).is_file():
            report["format_errors"].append(f"missing {name}")
    if (output / "render.mp4").is_file():
        try:
            video = probe_video(output / "render.mp4")
            report["video"] = video
            wrong = [k for k in ("width", "height", "frames") if video[k] != render[k]]
            if abs(video["fps"] - render["fps"]) > 0.01:
                wrong.append("fps")
            if wrong:
                report["gate_errors"].append(
                    "render.mp4 "
                    + ", ".join(f"{k}={video[k]} (expected {render[k]})" for k in wrong)
                )
        except (RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            report["gate_errors"].append(f"render.mp4 unreadable: {exc}")
    for script in build_sources(output):
        text = script.read_text(errors="replace")
        for name in INPUT_NAMES:
            if name in text:
                report["warnings"].append(
                    f"{script.name} mentions {name}; the build must not read inputs "
                    "(a filename mention alone does not prove a dependency; check the rebuild)"
                )
    world = None
    if (output / "world.json").is_file():
        try:
            world = json.loads((output / "world.json").read_text())
            report["format_errors"].extend(check_world(world, render))
        except ValueError as exc:
            report["format_errors"].append(f"world.json is not valid JSON: {exc}")
    if blender and (output / "scene.blend").is_file():
        try:
            info = probe_blend(output / "scene.blend", blender)
            report["blend"] = {
                k: info.get(k)
                for k in ("camera", "fps", "frame_start", "frame_end", "engine", "cycles_device")
            }
            report["blend"]["object_count"] = len(info["objects"])
            # The task renders with Cycles; EEVEE and Workbench need a GPU context the machines do not offer.
            if info.get("engine") not in (None, "CYCLES"):
                report["gate_errors"].append(
                    f"scene.blend renders with {info['engine']}; the task requires Cycles"
                )
            if isinstance(world, dict):
                errors, warnings = check_blend(info, world, render)
                report["format_errors"].extend(errors)
                report["warnings"].extend(warnings)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            report["gate_errors"].append(str(exc))
    report["missing"] = [name for name in DELIVERABLES if not (output / name).is_file()]
    report["complete"] = not report["missing"]
    report["ok"] = not report["gate_errors"] and not report["format_errors"]
    return report


def main():
    task = json.loads(Path("task.json").read_text())
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("output")
    report = check_submission(output, task["render"], task.get("blender"))
    for label in ("gate_errors", "format_errors", "warnings"):
        for message in report[label]:
            print(f"{label[:-1].replace('_', ' ')}: {message}")
    print("OK: format checks passed" if report["ok"] else "NOT OK")
    print("(Format only; similarity to the source is not checked.)")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
