"""Run inside Blender: orthographic top-down Cycles render(s) of a submission at native frames.

blender --factory-startup --disable-autoexec -b scene.blend -t 6 --python-exit-code 2 \
    --python render_probe.py -- batch_request.json batch_output.json

batch request: {"fps": F, "frame_count": N, "tasks": [{"key", "request": {...}}]}
request: {"frame": f (output frame, 1-based), "centre_m": [x, y], "up_m": [ux, uy] (unit vector, image up),
          "size_m": [width, height], "pixels": N (longer side), "out_png": path,
          "hide_objects": [names] (optional), "samples": S, "device": "CPU" | "GPU"}

Port of the DriveMirror BEV renderer. An orthographic camera looks down -Z from 200 m above all
geometry, centred on centre_m with image up along up_m and image right along (uy, -ux);
ortho_scale spans the longer side, so a pixel is max(size_m) / N metres. The scene keeps its own
geometry and materials; the scene lights are switched off and a uniform white world (strength 1)
lights it from all directions. Objects named in hide_objects (sky domes, ceilings) and volume-only
objects are hidden. Cycles, S samples (32 in the benchmark), adaptive sampling, denoising, Standard
view transform. Before every task the original visibility, camera and world are restored. The scene
is never saved and no replacement meshes are introduced.
"""

import json
import math
import os
import sys
import time
from pathlib import Path

import bpy
from mathutils import Vector

GEOMETRY = {"MESH", "CURVE", "SURFACE", "FONT", "META"}


def scene_frame(scene, frame):
    return scene.frame_start + frame - 1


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


def volume_only(obj):
    """Every material of the object feeds only the volume output (fog, haze boxes)."""
    materials = [slot.material for slot in obj.material_slots if slot.material is not None]
    if not materials:
        return False
    for material in materials:
        tree = material.node_tree
        output = next((n for n in tree.nodes if n.type == "OUTPUT_MATERIAL"), None) if tree else None
        if output is None or output.inputs["Surface"].is_linked or not output.inputs["Volume"].is_linked:
            return False
    return True


def height_range(scene, depsgraph):
    """Lowest and highest world z (Blender units) of the geometry: every scene object's box, and
    every evaluated instance (collection or geometry-node instances have no box of their own)."""
    low, high = math.inf, -math.inf
    # DepsgraphObjectInstance wrappers expire when their iterator advances. Own
    # both the matrix and corner coordinates before consuming the next instance.
    boxes = [(obj.matrix_world.copy(), tuple(tuple(c) for c in obj.bound_box))
             for obj in scene.objects if obj.type in GEOMETRY]
    boxes += [(i.matrix_world.copy(), tuple(tuple(c) for c in i.object.bound_box))
              for i in depsgraph.object_instances if i.object.type in GEOMETRY]
    for matrix, box in boxes:
        for corner in box:
            z = (matrix @ Vector(corner)).z
            low, high = min(low, z), max(high, z)
    return (low, high) if math.isfinite(low) else (0.0, 10.0)


def render(request):
    started = time.monotonic()
    scene = bpy.context.scene
    unit = scene.unit_settings.scale_length
    scene.frame_set(scene_frame(scene, request["frame"]))
    hidden = []
    names = set(request.get("hide_objects", []))
    for obj in scene.objects:
        if obj.type == "LIGHT" and not obj.hide_render:
            obj.hide_render = True  # uniform world light instead of the scene's lights
        elif not obj.hide_render and (obj.name in names or (obj.type in GEOMETRY and volume_only(obj))):
            obj.hide_render = True
            hidden.append(obj.name)
    world = bpy.data.worlds.new("drivemirror_bev_world")
    world.use_nodes = True
    background = world.node_tree.nodes["Background"]
    background.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    background.inputs["Strength"].default_value = 1.0
    scene.world = world
    depsgraph = bpy.context.evaluated_depsgraph_get()
    low, high = height_range(scene, depsgraph)
    (cx, cy), (ux, uy) = request["centre_m"], request["up_m"]
    width, height = request["size_m"]
    data = bpy.data.cameras.new("drivemirror_bev")
    data.type = "ORTHO"
    data.ortho_scale = max(width, height) / unit
    data.sensor_fit = "AUTO"
    # Orthographic rays are parallel: height only has to clear the geometry; the margin covers
    # objects whose boxes Blender does not report.
    lift = 200.0 / unit
    data.clip_start = 0.01
    data.clip_end = (high - low) + 2 * lift
    camera = bpy.data.objects.new("drivemirror_bev", data)
    scene.collection.objects.link(camera)
    camera.location = (cx / unit, cy / unit, high + lift)
    camera.rotation_euler = (0.0, 0.0, math.atan2(-ux, uy))  # local +Y (image up) onto up_m
    for marker in scene.timeline_markers:
        marker.camera = None
    scene.camera = camera
    render_settings = scene.render
    pixels = int(request["pixels"])
    if width >= height:
        render_settings.resolution_x, render_settings.resolution_y = pixels, max(1, round(pixels * height / width))
    else:
        render_settings.resolution_x, render_settings.resolution_y = max(1, round(pixels * width / height)), pixels
    render_settings.resolution_percentage = 100
    render_settings.pixel_aspect_x = render_settings.pixel_aspect_y = 1.0
    render_settings.use_motion_blur = False
    render_settings.film_transparent = False
    render_settings.use_compositing = False
    render_settings.use_sequencer = False
    render_settings.engine = "CYCLES"
    device = use_device(scene, request.get("device", "CPU"))
    scene.cycles.samples = int(request.get("samples", 32))
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.use_denoising = True
    if device != "CPU":
        scene.cycles.denoising_use_gpu = True
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0
    settings = render_settings.image_settings
    if hasattr(settings, "media_type"):
        settings.media_type = "IMAGE"
    settings.file_format, settings.color_mode, settings.color_depth = "PNG", "RGB", "8"
    render_settings.filepath = str(Path(request["out_png"]).resolve())  # relative paths: the probe's cwd
    began = time.monotonic()
    bpy.ops.render.render(write_still=True)
    return {
        "mode": "bev",
        "blender_version": bpy.app.version_string,
        "scale_length": unit,
        "scene_frame": scene.frame_current,
        "resolution": [render_settings.resolution_x, render_settings.resolution_y],
        "metres_per_pixel": max(width, height) / pixels,
        "camera_rotation_z_rad": camera.rotation_euler.z,
        "height_range_m": [low * unit, high * unit],
        "device": device,
        "samples": scene.cycles.samples,
        "hidden_objects": hidden,
        "render_seconds": time.monotonic() - began,
        "seconds": time.monotonic() - started,
    }


def write(path, data):
    path = Path(path)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    temporary.replace(path)


def main(request_path, output_path):
    request = json.loads(Path(request_path).read_text())
    scene = bpy.context.scene
    camera, world = scene.camera, scene.world
    visibility = [(obj, obj.hide_render) for obj in scene.objects]
    markers = [(marker, marker.camera) for marker in scene.timeline_markers]
    rows = []
    for task in request["tasks"]:
        frame = task["request"]["frame"]
        if not 1 <= frame <= request["frame_count"]:
            raise ValueError("Requested render outside frozen frame interval")
        t = (frame - 1) / request["fps"]
        if not 0 <= t <= 8:
            raise ValueError("Requested render outside the 0-8s video")
        scene.camera, scene.world = camera, world
        for obj, hidden in visibility:
            obj.hide_render = hidden
        for marker, bound in markers:
            marker.camera = bound
        before_cameras = set(bpy.data.cameras)
        before_worlds = set(bpy.data.worlds)
        before_objects = set(bpy.data.objects)
        started = time.monotonic()
        result = render(task["request"])
        if result["scene_frame"] != scene_frame(scene, frame):
            raise ValueError("Rendered frame is not the requested native Blender frame")
        rows.append({"key": task["key"], "frame_index": frame - 1, "time_seconds": t,
                     "request": task["request"], "probe": result, "elapsed_seconds": time.monotonic() - started})
        write(output_path, {"status": "running", "completed": len(rows), "planned": len(request["tasks"]),
                            "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"), "rows": rows})
        scene.camera, scene.world = camera, world
        for obj in set(bpy.data.objects) - before_objects:
            if obj.type == "CAMERA":
                bpy.data.objects.remove(obj, do_unlink=True)
        for item in set(bpy.data.cameras) - before_cameras:
            if item.users == 0:
                bpy.data.cameras.remove(item)
        for item in set(bpy.data.worlds) - before_worlds:
            if item.users == 0:
                bpy.data.worlds.remove(item)
    write(output_path, {"status": "complete", "completed": len(rows), "planned": len(request["tasks"]),
                        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"), "rows": rows})


if __name__ == "__main__":
    main(*sys.argv[sys.argv.index("--") + 1:])
