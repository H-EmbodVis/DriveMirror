"""Blender worker: render native side cameras mounted on the submitted front camera.

Run by :mod:`drivemirror.eval.appearance.sides` as::

    blender --factory-startup -b scene.blend -t 8 --python-exit-code 2 \
        --python side_probe.py -- request.json result.json

The request carries only side-camera intrinsics, the metre-valued side-from-front mount and
per-frame exposure offsets; no recorded world poses. The submitted scene keeps its own
materials, lights, colour management and denoising; only the camera, resolution, engine
(Cycles), sample count and frame times change. Nothing is saved back to the .blend.
"""

import json
import math
import os
import sys
import time
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix

sys.path.insert(0, str(Path(__file__).resolve().parent))
from side_camera import blender_native_lens, mounted_camera  # noqa: E402

# Standard system data directories of the freedesktop base-directory spec (default of $XDG_DATA_DIRS).
SYSTEM_DATA_DIRS = "/usr/local/share:/usr/share"


def nvoptix_available() -> bool:
    """True when the NVIDIA driver's OptiX denoiser data file ``nvidia/nvoptix.bin`` is installed.

    The driver installs it in a system data directory: ``$XDG_DATA_DIRS`` and the standard system data
    directories are searched. Without it the OptiX denoiser cannot run.
    """
    dirs = os.environ.get("XDG_DATA_DIRS", "").split(os.pathsep) + SYSTEM_DATA_DIRS.split(os.pathsep)
    return any(Path(d, "nvidia", "nvoptix.bin").is_file() for d in dirs if d)


def render_settings(scene):
    render, settings = scene.render, scene.render.image_settings
    record = {
        "engine": render.engine,
        "use_motion_blur": render.use_motion_blur,
        "film_transparent": render.film_transparent,
        "use_compositing": render.use_compositing,
        "view_transform": scene.view_settings.view_transform,
        "look": scene.view_settings.look,
        "file_format_before": settings.file_format,
    }
    if render.engine == "CYCLES":
        cycles = scene.cycles
        record.update(samples=cycles.samples, use_denoising=cycles.use_denoising,
                      denoiser=getattr(cycles, "denoiser", None), max_bounces=cycles.max_bounces,
                      use_adaptive_sampling=cycles.use_adaptive_sampling)
    return record


def use_device(scene, device):
    """Cycles device: the CPU, or every visible GPU through OptiX (else CUDA)."""
    if device == "CPU":
        scene.cycles.device = "CPU"
        return "CPU"
    preferences = bpy.context.preferences.addons["cycles"].preferences
    for backend in ("OPTIX", "CUDA"):
        try:
            preferences.compute_device_type = backend
        except TypeError:
            continue
        preferences.get_devices()
        if any(d.type == backend for d in preferences.devices):
            for d in preferences.devices:
                d.use = d.type == backend
            scene.cycles.device = "GPU"
            return backend
    raise RuntimeError("GPU rendering requested but no OptiX/CUDA device is visible")


def _fcurves(action):
    # Blender 4.4+ exposes curves through layered Action channel bags.
    if hasattr(action, "fcurves"):
        return list(action.fcurves)
    return [curve for layer in action.layers for strip in layer.strips
            for bag in strip.channelbags for curve in bag.fcurves]


def run(request):
    scene = bpy.context.scene
    if scene.camera is None:
        raise ValueError("submitted scene has no active front camera")
    unit = float(scene.unit_settings.scale_length)
    fps = scene.render.fps / scene.render.fps_base
    start, end = int(scene.frame_start), int(scene.frame_end)
    duration = (end - start) / fps
    if duration < 0 or unit <= 0:
        raise ValueError("invalid scene frame range or units")
    root = Path(request["out_dir"]).resolve()  # relative paths: the probe's cwd
    root.mkdir(parents=True, exist_ok=True)
    result = {"version": request["version"], "blender_version": bpy.app.version_string,
              "submission_render_settings": render_settings(scene), "scale_length": unit,
              "scene_frame_start": start, "scene_frame_end": end, "scene_fps": fps,
              "mounting": "model front camera pose(t) @ D @ metre side-to-front mount / scene units @ D",
              "views": {}}
    times, specs = np.asarray(request["times_seconds"], float), request["views"]
    if (times.ndim != 1 or not len(times) or not np.isfinite(times).all()
            or times[0] < 0 or np.any(np.diff(times) <= 0) or times[-1] > duration + 1e-6):
        raise ValueError("requested frame times are outside the submitted scene's own timeline")
    frames_by_view, clipped = {}, {}
    for view, spec in specs.items():
        offsets = np.asarray(spec["capture_offsets_seconds"], float)
        if offsets.shape != times.shape or not np.isfinite(offsets).all():
            raise ValueError(f"{view}: invalid capture-time offsets")
        sample = times + offsets
        held = np.clip(sample, 0.0, duration)
        clipped[view] = {"indices": np.flatnonzero(sample != held).tolist(),
                         "requested_seconds": sample[sample != held].tolist(),
                         "used_seconds": held[sample != held].tolist(),
                         "rule": "camera/scene held at the existing animation boundary for exposure offset only"}
        frames_by_view[view] = start + held * fps
    # Bake the model's own rigid camera motion at every scene frame and every exact
    # exposure time. This also supplies camera motion to Cycles motion blur.
    bake_times = sorted(set(range(start, end + 1)) | {
        float(t) for frames in frames_by_view.values() for t in frames})
    front, clips = {}, {}
    for value in bake_times:
        frame = math.floor(value)
        scene.frame_set(frame, subframe=value - frame)
        camera = scene.camera.evaluated_get(bpy.context.evaluated_depsgraph_get())
        front[value] = np.asarray(camera.matrix_world).copy()
        clips[value] = (camera.data.clip_start, camera.data.clip_end)
    parities = {int(np.sign(np.linalg.det(matrix[:3, :3]))) for matrix in front.values()}
    if len(parities) != 1 or 0 in parities:
        raise ValueError("camera handedness changes during the clip or is singular")
    result["front_camera_handedness"] = next(iter(parities))
    for marker in scene.timeline_markers:
        marker.camera = None
    # File Output compositor nodes must not write anywhere.
    compositor = getattr(scene, "compositing_node_group", None) or getattr(scene, "node_tree", None)
    if compositor:
        pending, visited = [compositor], set()
        while pending:
            tree = pending.pop()
            if tree.name in visited:
                continue
            visited.add(tree.name)
            for node in tree.nodes:
                if node.type == "GROUP" and node.node_tree:
                    pending.append(node.node_tree)
                if node.type == "OUTPUT_FILE":
                    node.mute = True
                if node.type == "R_LAYERS" and node.scene and node.scene != scene:
                    raise ValueError("compositor uses another scene; the side render would not represent this scene")
    scene.render.use_sequencer = False
    scene.render.use_border = False
    scene.render.use_crop_to_border = False
    scene.render.use_persistent_data = True
    settings = scene.render.image_settings
    if hasattr(settings, "media_type"):
        settings.media_type = "IMAGE"
    settings.file_format, settings.color_mode, settings.color_depth = "PNG", "RGB", "8"
    if request.get("compositor_device") == "CPU":
        # Some GPU compositors abort under headless EGL; the node graph is kept, only its device changes.
        result["compositor_runtime"] = {"original": scene.render.compositor_device, "effective": "CPU"}
        scene.render.compositor_device = "CPU"
    original_engine = scene.render.engine
    denoiser_compatibility = None
    for view, spec in specs.items():
        record = {"rgb": "error", "camera": spec["camera"], "boundary_holds": clipped[view]}
        result["views"][view] = record
        before = time.monotonic()
        try:
            lens = blender_native_lens(spec["camera"])
            engine = request.get("engine", "CYCLES")
            if engine == "auto":
                engine = "CYCLES" if spec["camera"]["model"] == "ftheta" else original_engine
            elif engine == "submission":
                engine = original_engine
            if spec["camera"]["model"] == "ftheta" and engine != "CYCLES":
                raise ValueError("the native f-theta lens requires Cycles")
            scene.render.engine = engine
            if engine == "CYCLES":
                record["render_device"] = use_device(scene, request.get("device", "CPU"))
                if scene.cycles.use_denoising and scene.cycles.denoiser in ("OPTIX", ""):
                    if record["render_device"] == "CPU":
                        denoiser_compatibility = {"original": scene.cycles.denoiser, "effective": "OPENIMAGEDENOISE",
                                                  "reason": "the OptiX denoiser needs an OptiX GPU; CPU render"}
                    elif not nvoptix_available():
                        denoiser_compatibility = {"original": scene.cycles.denoiser, "effective": "OPENIMAGEDENOISE",
                                                  "reason": "host NVIDIA OptiX denoiser weights are unavailable"}
                if denoiser_compatibility:
                    record["denoiser_compatibility"] = denoiser_compatibility
                    scene.cycles.denoiser = "OPENIMAGEDENOISE"
                if hasattr(scene.cycles, "denoising_use_gpu"):
                    scene.cycles.denoising_use_gpu = record["render_device"] != "CPU"
                record["denoising"] = {"enabled": bool(scene.cycles.use_denoising), "denoiser": scene.cycles.denoiser,
                                       "use_gpu": bool(getattr(scene.cycles, "denoising_use_gpu", False))}
                if request.get("samples") is not None:
                    scene.cycles.samples = int(request["samples"])
                elif original_engine != "CYCLES":
                    scene.cycles.samples = 32
                record["samples"] = scene.cycles.samples
            record["engine"] = engine
            data = bpy.data.cameras.new(f"native_{view}")
            for key, value in lens["camera"].items():
                setattr(data, key, value)
            obj = bpy.data.objects.new(f"native_{view}", data)
            scene.collection.objects.link(obj)
            obj.rotation_mode = "QUATERNION"
            previous = None
            for frame in bake_times:
                transform = mounted_camera(front[frame], spec["front_from_side_cv"], unit)
                obj.matrix_world = Matrix(transform.tolist())
                rotation = obj.rotation_quaternion.copy()
                if previous is not None and rotation.dot(previous) < 0:
                    rotation.negate()
                obj.rotation_quaternion = rotation
                previous = rotation
                obj.keyframe_insert("location", frame=frame)
                obj.keyframe_insert("rotation_quaternion", frame=frame)
                obj.keyframe_insert("scale", frame=frame)
            for curve in _fcurves(obj.animation_data.action):
                for point in curve.keyframe_points:
                    point.interpolation = "LINEAR"
            scene.camera = obj
            render = scene.render
            render.resolution_x, render.resolution_y = spec["camera"]["width"], spec["camera"]["height"]
            render.resolution_percentage = 100
            render.pixel_aspect_x, render.pixel_aspect_y = lens["pixel_aspect"]
            folder = root / view
            folder.mkdir(parents=True, exist_ok=True)
            matrices = []
            for index, value in enumerate(frames_by_view[view], 1):
                base = math.floor(value)
                scene.frame_set(base, subframe=value - base)
                data.clip_start, data.clip_end = clips[float(value)]
                bpy.context.view_layer.update()
                matrices.append(np.asarray(obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).matrix_world).tolist())
                scene.render.filepath = str(folder / f"rgb_{index:04d}.png")
                bpy.ops.render.render(write_still=True)
            record.update(rgb="ok", frames=len(times), scene_frames=frames_by_view[view].tolist(),
                          camera_matrix_world=matrices, blender_lens=lens)
        except (RuntimeError, ValueError, TypeError) as exc:
            record["rgb_error"] = f"{type(exc).__name__}: {exc}"
        record["seconds"] = time.monotonic() - before
    return result


if __name__ == "__main__":
    request_path, output_path = map(Path, sys.argv[sys.argv.index("--") + 1:])
    output_path.write_text(json.dumps(run(json.loads(request_path.read_text())), indent=2) + "\n")
