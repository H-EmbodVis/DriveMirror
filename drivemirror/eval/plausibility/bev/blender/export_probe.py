"""Run inside Blender: export the evaluated scene of a submission (geometry, visibility, poses per frame).

blender --factory-startup -b scene.blend -t 8 --python-exit-code 2 \
    --python export_probe.py -- request.json output.json

request: {"mode": "export", "frames": N, "out_npz": path,
          "actors": [{"actor_id", "root_object"}] (optional),
          "subdivision": "render" (default) | "viewport"}

Port of the scene export used by the DriveMirror BEV renderer. Output frame f (1-based) is scene
frame frame_start + f - 1. At every frame the depsgraph is walked: each render-visible object or
instance (an instance counts when its instancer is render-visible) is evaluated with its render
modifiers; curves and text arrive as their evaluated meshes. Each one is a node with a world matrix
and render visibility per frame and a piece of geometry (triangles, per-corner normals quantised to
int8, material slots); a node whose evaluated mesh changes between frames gets a new piece from that
frame on. Materials are reduced to a constant base colour, metallic, roughness, alpha and emission
read from their shader nodes; animated materials (signal lamps) also get their colour, emission and
alpha per frame. The camera pose and lens, actor roots, lights and the world colour are recorded per
frame or once. Blender units throughout; scale_length is reported. The scene is never saved.
"""

import json
import math
import sys
import time
from pathlib import Path

import bpy
import numpy as np


def scene_frame(scene, frame):
    return scene.frame_start + frame - 1


def excluded_layers(layer, path=(), out=None):
    """View-layer exclusion flags, read before show_all clears them."""
    out = {} if out is None else out
    path = (*path, layer.collection.name)
    out[path] = layer.exclude
    for child in layer.children:
        excluded_layers(child, path, out)
    return out


def render_visible(layer, excluded, path=(), parent_visible=True):
    """Names of render-visible objects, with exclusion taken from the snapshot."""
    collection = layer.collection
    path = (*path, collection.name)
    visible = parent_visible and not collection.hide_render and not excluded[path]
    names = {o.name for o in collection.objects if not o.hide_render and o.visible_camera} if visible else set()
    for child in layer.children:
        names |= render_visible(child, excluded, path, visible)
    return names


GEOMETRY = {"MESH", "CURVE", "SURFACE", "FONT", "META"}


def show_all(scene, subdivision):
    """Every object in the viewport depsgraph with its render modifiers.

    Only differing values are written: any write tags its ID for re-evaluation, and repeating
    them on every frame would re-evaluate the whole scene each time.
    """

    def enable(layer):
        for owner, key in ((layer, "exclude"), (layer, "hide_viewport"), (layer.collection, "hide_viewport")):
            if getattr(owner, key):
                setattr(owner, key, False)
        for child in layer.children:
            enable(child)

    enable(bpy.context.view_layer.layer_collection)
    for obj in scene.objects:
        if obj.hide_viewport:
            obj.hide_viewport = False
        if obj.hide_get():
            obj.hide_set(False)
        for modifier in obj.modifiers:
            if modifier.show_viewport != modifier.show_render:
                modifier.show_viewport = modifier.show_render
            if (subdivision == "render" and modifier.type in {"SUBSURF", "MULTIRES"}
                    and modifier.levels != modifier.render_levels):
                modifier.levels = modifier.render_levels


# ---------------------------------------------------------------- materials


def _value(socket, fallback):
    if socket is None or socket.is_linked:
        return fallback
    value = socket.default_value
    return float(value) if isinstance(value, float | int) else fallback


def _input(node, *names):
    for name in names:
        socket = node.inputs.get(name)
        if socket is not None and socket.enabled:
            return socket
    return None


def socket_color(socket, depth=0):
    """RGB of a colour input: its value, or a constant colour upstream (RGB, ramp, mix)."""
    if socket is None:
        return None
    if not socket.is_linked:
        value = socket.default_value
        return [float(v) for v in value[:3]] if hasattr(value, "__len__") else [float(value)] * 3
    if depth > 6:
        return None
    node = socket.links[0].from_node
    if node.type == "RGB":
        return [float(v) for v in node.outputs[0].default_value[:3]]
    if node.type == "VALTORGB":  # colour ramp: the mean of its stops
        return np.mean([list(e.color)[:3] for e in node.color_ramp.elements], axis=0).tolist()
    if node.type in ("MIX", "MIX_RGB"):
        pair = [s for s in node.inputs if s.enabled and s.type == "RGBA"][:2]
        colors = [socket_color(s, depth + 1) for s in pair]
        if len(colors) == 2 and all(c is not None for c in colors):
            fac = _value(_input(node, "Factor", "Fac"), 0.5)
            return [(1 - fac) * a + fac * b for a, b in zip(*colors)]
        return next((c for c in colors if c is not None), None)
    if node.type in ("REROUTE", "HUE_SAT", "BRIGHTCONTRAST", "GAMMA", "CURVE_RGB", "SEPARATE_COLOR"):
        upstream = _input(node, "Color", "Input") if node.type != "REROUTE" else node.inputs[0]
        return socket_color(upstream, depth + 1)
    return None


def shader_record(node, depth=0):
    """Constant appearance of the shader feeding a material output, or None."""
    if node is None or depth > 6:
        return None
    kind = node.type
    if kind == "BSDF_PRINCIPLED":
        record = {
            "color": socket_color(_input(node, "Base Color")),
            "metallic": _value(_input(node, "Metallic"), 0.0),
            "roughness": _value(_input(node, "Roughness"), 0.5),
            "alpha": _value(_input(node, "Alpha"), 1.0),
            "transmission": _value(_input(node, "Transmission Weight", "Transmission"), 0.0),
        }
        strength = _value(_input(node, "Emission Strength"), 1.0)
        emission = socket_color(_input(node, "Emission Color", "Emission"))
        if emission is not None and strength > 0 and max(emission) > 0:
            record["emission"] = [c * strength for c in emission]
        return record
    if kind == "EMISSION":
        color = socket_color(_input(node, "Color")) or [1.0, 1.0, 1.0]
        strength = _value(_input(node, "Strength"), 1.0)
        return {"color": color, "emission": [c * strength for c in color], "roughness": 1.0}
    if kind == "BSDF_TRANSPARENT":  # see-through: nothing to draw
        return {"color": socket_color(_input(node, "Color")), "roughness": 0.05, "alpha": 0.0}
    if kind in ("BSDF_GLASS", "BSDF_REFRACTION"):
        return {"color": socket_color(_input(node, "Color")), "roughness": 0.05, "alpha": 0.35}
    if kind == "HOLDOUT":
        return {"color": [0.0, 0.0, 0.0], "alpha": 0.0}
    if kind.startswith("BSDF_") or kind in ("SUBSURFACE_SCATTERING", "PRINCIPLED_VOLUME"):
        record = {
            "color": socket_color(_input(node, "Color", "Base Color")),
            "roughness": _value(_input(node, "Roughness"), 0.5),
        }
        if kind == "BSDF_METALLIC":
            record["metallic"] = 1.0
        return record
    if kind in ("MIX_SHADER", "ADD_SHADER"):
        sockets = [s for s in node.inputs if s.type == "SHADER"][:2]
        parts = [shader_record(s.links[0].from_node, depth + 1) if s.is_linked else None for s in sockets]
        parts = [p for p in parts if p is not None]
        if not parts:
            return None
        fac = 0.5 if kind == "ADD_SHADER" else _value(_input(node, "Fac", "Factor"), 0.5)
        weights = [1 - fac, fac] if len(parts) == 2 else [1.0]
        merged = {}
        for key in ("metallic", "roughness", "alpha", "transmission"):
            values = [(w, p[key]) for w, p in zip(weights, parts) if key in p]
            if values:
                merged[key] = sum(w * v for w, v in values) / max(sum(w for w, _ in values), 1e-9)
        colors = [(w, p["color"]) for w, p in zip(weights, parts) if p.get("color") is not None]
        if colors:
            total = max(sum(w for w, _ in colors), 1e-9)
            merged["color"] = [sum(w * c[i] for w, c in colors) / total for i in range(3)]
        emissions = [(w if kind == "MIX_SHADER" else 1.0, p["emission"]) for w, p in zip(weights, parts) if "emission" in p]
        if emissions:
            merged["emission"] = [sum(w * e[i] for w, e in emissions) for i in range(3)]
        return merged
    return None


def animated(material):
    """Keyframes or drivers on the material or its node tree."""
    for block in (material, material.node_tree):
        data = getattr(block, "animation_data", None) if block is not None else None
        if data and (data.action or len(data.drivers) or len(data.nla_tracks)):
            return True
    return False


def appearance(record):
    """Per-frame track values: colour (3), emission (3), alpha."""
    return [*record["color"], *(record.get("emission") or (0.0, 0.0, 0.0)), record["alpha"]]


def material_record(material):
    record = {
        "name": material.name,
        "source": "viewport_colour",
        "color": [float(v) for v in material.diffuse_color[:3]],
        "alpha": float(material.diffuse_color[3]),
        "metallic": float(material.metallic),
        "roughness": float(material.roughness),
    }
    tree = material.node_tree  # Blender 5 materials always use nodes (use_nodes is deprecated)
    if tree is None:
        return record
    output = next(
        (n for n in tree.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output),
        next((n for n in tree.nodes if n.type == "OUTPUT_MATERIAL"), None),
    )
    surface = output.inputs.get("Surface") if output else None
    volume = output.inputs.get("Volume") if output else None
    if surface is not None and not surface.is_linked and volume is not None and volume.is_linked:
        return {**record, "source": "volume_only", "surface": False}  # fog/haze volume: no surface
    shader = shader_record(surface.links[0].from_node) if surface and surface.is_linked else None
    if shader is None:
        return record
    if shader.get("color") is None:
        shader.pop("color", None)
        record["source"] = "shader_nodes_viewport_colour"
    else:
        record["source"] = "shader_nodes"
    record.update(shader)
    if record.get("transmission", 0) > 0.5:
        record["alpha"] = min(record["alpha"], 0.35)
    return record


# ---------------------------------------------------------------- geometry


def read_co(mesh):
    co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    return co


def triangle_count(mesh):
    if not len(mesh.loop_triangles) and len(mesh.polygons):
        mesh.calc_loop_triangles()
    return len(mesh.loop_triangles)


def mesh_arrays(mesh):
    """Indexed triangles with per-corner normals: a vertex per (position, int8 normal) pair."""
    count = triangle_count(mesh)
    triangles = mesh.loop_triangles
    co = read_co(mesh)
    if count == 0:
        empty = np.zeros((0, 3))
        return co, empty.astype(np.float32), empty.astype(np.int8), np.zeros(0, np.uint32), np.zeros(0, np.int32)
    loops = np.empty(count * 3, dtype=np.int64)
    triangles.foreach_get("loops", loops)
    vertices = np.empty(count * 3, dtype=np.int64)
    triangles.foreach_get("vertices", vertices)
    slots = np.empty(count, dtype=np.int32)
    triangles.foreach_get("material_index", slots)
    normals = np.empty(len(mesh.loops) * 3, dtype=np.float32)
    mesh.corner_normals.foreach_get("vector", normals)
    quantised = np.clip(np.round(normals.reshape(-1, 3)[loops] * 127), -127, 127).astype(np.int64)
    key = (vertices << 24) | ((quantised[:, 0] + 128) << 16) | ((quantised[:, 1] + 128) << 8) | (quantised[:, 2] + 128)
    _, first, inverse = np.unique(key, return_index=True, return_inverse=True)
    positions = co.reshape(-1, 3)[vertices[first]]
    return co, positions, quantised[first].astype(np.int8), inverse.astype(np.uint32), slots


def may_change(obj):
    """Whether an evaluated mesh can differ between frames (otherwise its first piece is kept)."""
    data = obj.original.data if obj.original is not None else None
    return bool(
        obj.type != "MESH"
        or obj.original is None
        or obj.original.type != "MESH"
        or len(obj.original.modifiers)
        or (data is not None and (data.shape_keys is not None or data.animation_data is not None))
    )


def slot_materials(obj, mesh):
    """Materials per slot index: object-linked slots override the mesh's own list."""
    materials = list(mesh.materials)
    for index, slot in enumerate(obj.material_slots):
        if index < len(materials):
            if slot.link == "OBJECT" and slot.material is not None:
                materials[index] = slot.material
        else:
            materials.append(slot.material)
    return materials


# ---------------------------------------------------------------- export


def camera_record(camera, scene):
    data = camera.data
    matrix = camera.matrix_world
    record = {
        "name": camera.name,
        "matrix_world": [list(row) for row in matrix],
        "type": data.type,
        "lens_mm": data.lens,
        "sensor_width_mm": data.sensor_width,
        "sensor_height_mm": data.sensor_height,
        "sensor_fit": data.sensor_fit,
        "shift": [data.shift_x, data.shift_y],
        "clip": [data.clip_start, data.clip_end],
    }
    if data.type == "PANO":
        record.update(
            panorama_type=data.panorama_type,
            fisheye_fov=data.fisheye_fov,
            fisheye_lens=data.fisheye_lens,
            fisheye_polynomial=[getattr(data, f"fisheye_polynomial_k{i}") for i in range(5)],
        )
    return record


def world_color(scene):
    world = scene.world
    if world is None:
        return None
    if world.node_tree:
        for node in world.node_tree.nodes:
            if node.type == "BACKGROUND":
                color = socket_color(node.inputs.get("Color"))
                if color is not None:
                    return color
    return [float(v) for v in world.color[:3]]


def export(request):
    started = time.monotonic()
    scene = bpy.context.scene
    unit = scene.unit_settings.scale_length
    if not math.isfinite(unit) or unit <= 0:
        raise ValueError("Scene length scale must be finite and positive")
    frames = int(request["frames"])
    if frames < 1 or frames > scene.frame_end - scene.frame_start + 1:
        raise ValueError("Requested frames extend outside the saved scene frame range")
    if scene.camera is None:
        raise ValueError("The rendered scene has no active camera")
    subdivision = request.get("subdivision", "render")
    if subdivision not in ("render", "viewport"):
        raise ValueError("subdivision must be 'render' or 'viewport'")
    excluded = excluded_layers(bpy.context.view_layer.layer_collection)
    actors = request.get("actors", [])
    actor_of, actor_roots, warnings = {}, {}, []
    for actor in actors:
        root = bpy.data.objects.get(actor["root_object"])
        if root is None:
            warnings.append(f"actor root {actor['root_object']!r} not found")
            continue
        actor_roots[actor["actor_id"]] = root.name
        for obj in (root, *root.children_recursive):
            actor_of.setdefault(obj.name, actor["actor_id"])

    materials, material_index = [], {}

    def material_id(material):
        if material is None:
            return -1
        if material.name not in material_index:
            material_index[material.name] = len(materials)
            materials.append(material_record(material))
        return material_index[material.name]

    nodes, node_index = [], {}
    matrices, visible, node_piece, current = [], [], [], []
    pieces = []  # dicts: co (raw float32 for change detection), positions, normals, indices, slots

    def new_piece(mesh):
        co, positions, normals, indices, slots = mesh_arrays(mesh)
        pieces.append(
            {"co": co, "triangles": len(slots), "positions": positions, "normals": normals,
             "indices": indices, "slots": slots}
        )
        return len(pieces) - 1

    def unchanged(piece, obj, mesh):
        if len(mesh.vertices) * 3 != len(piece["co"]):
            return False
        if not may_change(obj):
            return True
        return triangle_count(mesh) == piece["triangles"] and np.array_equal(read_co(mesh), piece["co"])

    changed_pieces = 0

    def place(f, key, name, owner, obj, mesh, matrix, instance, shared):
        """Record node `key` at frame f; `shared` maps this frame's mesh pointers to pieces."""
        nonlocal changed_pieces
        index = node_index.get(key)
        if index is None:
            index = node_index[key] = len(nodes)
            nodes.append(
                {"name": name, "owner": owner, "instance": instance, "type": obj.original.type
                 if obj.original is not None else obj.type,
                 "materials": [material_id(m) for m in slot_materials(obj, mesh)],
                 "actor": actor_of.get(owner), "first_frame": f}
            )
            matrices.append(np.full((frames, 16), np.nan, dtype=np.float64))
            visible.append(np.zeros(frames, dtype=bool))
            node_piece.append(np.full(frames, -1, dtype=np.int32))
            current.append(-1)
        pointer = mesh.as_pointer() if shared is not None else None
        piece = shared.get(pointer) if pointer is not None else None
        if piece is None:
            previous = current[index]
            if previous >= 0 and unchanged(pieces[previous], obj, mesh):
                piece = previous
            else:
                piece = new_piece(mesh)
                changed_pieces += previous >= 0
            if pointer is not None:
                shared[pointer] = piece
        current[index] = piece
        node_piece[index][f - 1] = piece
        matrices[index][f - 1] = np.asarray(matrix, dtype=np.float64).ravel()
        visible[index][f - 1] = True

    camera_frames, actor_frames = [], {a: [] for a in actor_roots}
    for f in range(1, frames + 1):
        if f % 8 == 1:
            print(f"scene viewer export: frame {f}/{frames}, {len(nodes)} nodes, {len(pieces)} pieces, "
                  f"{time.monotonic() - started:.1f} s", flush=True)
        scene.frame_set(scene_frame(scene, f))
        # Render visibility may be animated; read it at this frame, before show_all.
        shown = render_visible(bpy.context.view_layer.layer_collection, excluded)
        show_all(scene, subdivision)
        bpy.context.view_layer.update()
        depsgraph = bpy.context.evaluated_depsgraph_get()
        camera_frames.append(camera_record(scene.camera.evaluated_get(depsgraph), scene))
        for actor_id, name in actor_roots.items():
            root = bpy.data.objects[name].evaluated_get(depsgraph)
            actor_frames[actor_id].append([list(row) for row in root.matrix_world])
        # Linked duplicates and instances share one evaluated mesh: one piece per mesh pointer.
        shared, delivered, curve_like = {}, set(), []

        for instance in depsgraph.object_instances:
            obj = instance.object
            owner = instance.parent if instance.is_instance else obj
            if owner is None or owner.original.name not in shown or obj.type not in GEOMETRY:
                continue
            owner_name = owner.original.name
            if obj.type != "MESH":
                if not instance.is_instance:
                    curve_like.append(owner_name)
                continue
            if instance.is_instance:
                delivered.add(owner_name)
                source = obj.original.name if obj.original is not None else owner_name
                key = (owner_name, tuple(instance.persistent_id))
                name = owner_name if source == owner_name else f"{owner_name}/{source}"
            else:
                key, name = (owner_name, None), owner_name
            place(f, key, name, owner_name, obj, obj.data, instance.matrix_world, instance.is_instance, shared)
        # Curves, text, surfaces and metaballs without a mesh instance: convert them explicitly.
        for name in curve_like:
            if name in delivered:
                continue
            obj = bpy.data.objects[name].evaluated_get(depsgraph)
            mesh = obj.to_mesh()
            try:
                if mesh is not None and len(mesh.polygons):
                    place(f, (name, "to_mesh"), name, name, obj, mesh, obj.matrix_world, False, None)
            finally:
                obj.to_mesh_clear()

    # Animated materials: read their appearance at every frame; keep the ones that change.
    material_track_index = np.full(len(materials), -1, dtype=np.int32)
    candidates = [i for i, m in enumerate(materials) if animated(bpy.data.materials[m["name"]])]
    values = np.zeros((len(candidates), frames, 7), dtype=np.float32)
    if candidates:
        for f in range(1, frames + 1):
            scene.frame_set(scene_frame(scene, f))
            for k, i in enumerate(candidates):
                values[k, f - 1] = appearance(material_record(bpy.data.materials[materials[i]["name"]]))
    changing_materials = [k for k in range(len(candidates)) if not np.allclose(values[k], values[k, :1])]
    for row, k in enumerate(changing_materials):
        material_track_index[candidates[k]] = row
    material_tracks = values[changing_materials]

    used = np.array([v.any() for v in visible], dtype=bool) if nodes else np.zeros(0, bool)
    order = np.flatnonzero(used)
    tracked, track_index = [], np.full(len(order), -1, dtype=np.int32)
    first_matrix = np.zeros((len(order), 16), dtype=np.float64)
    for out_index, index in enumerate(order):
        rows, seen = matrices[index], visible[index]
        first = rows[np.argmax(seen)]
        first_matrix[out_index] = first
        moved = rows[seen]
        if not np.allclose(moved, first, rtol=0, atol=1e-6 * (1 + np.abs(first).max())):
            track_index[out_index] = len(tracked)
            tracked.append(rows)  # NaN where the node is not shown
    kept_pieces = np.array([node_piece[i] for i in order], dtype=np.int32).reshape(len(order), frames)
    piece_triangles = np.array([p["triangles"] for p in pieces] + [0], dtype=np.int64)
    triangles_per_frame = piece_triangles[kept_pieces].sum(axis=0) if len(order) else np.zeros(frames, np.int64)
    piece_sizes = [(len(p["positions"]), len(p["indices"])) for p in pieces]
    vertex_offset = np.concatenate([[0], np.cumsum([s[0] for s in piece_sizes])]).astype(np.int64)
    index_offset = np.concatenate([[0], np.cumsum([s[1] for s in piece_sizes])]).astype(np.int64)

    def stack(key, shape, dtype):
        values = [p[key] for p in pieces if len(p[key])]
        return np.concatenate(values).astype(dtype) if values else np.zeros(shape, dtype)

    np.savez(
        request["out_npz"],
        piece_vertex_offset=vertex_offset,
        piece_index_offset=index_offset,
        positions=stack("positions", (0, 3), np.float32),
        normals=stack("normals", (0, 3), np.int8),
        indices=stack("indices", (0,), np.uint32),
        triangle_slots=stack("slots", (0,), np.int32),
        node_first_matrix=first_matrix.astype(np.float32),
        node_track_index=track_index,
        node_tracks=np.array(tracked, dtype=np.float32).reshape(len(tracked), frames, 16),
        node_visible=np.array([visible[i] for i in order], dtype=bool).reshape(len(order), frames),
        node_piece=kept_pieces,
        material_track_index=material_track_index,
        material_tracks=material_tracks,
    )
    lights = []
    for obj in scene.objects:
        if obj.type == "LIGHT" and obj.name in shown:
            lights.append(
                {"name": obj.name, "type": obj.data.type, "color": list(obj.data.color),
                 "energy": obj.data.energy, "matrix_world": [list(r) for r in obj.matrix_world]}
            )
    render = scene.render
    return {
        "mode": "export",
        "blender_version": bpy.app.version_string,
        "scale_length": unit,
        "fps": render.fps / render.fps_base,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "frames": frames,
        "subdivision": subdivision,
        "render": {
            "engine": render.engine,
            "resolution": [render.resolution_x, render.resolution_y, render.resolution_percentage],
            "pixel_aspect": [render.pixel_aspect_x, render.pixel_aspect_y],
        },
        "camera": camera_frames,
        "nodes": [nodes[i] for i in order],
        "materials": materials,
        "actors": {a: {"root_object": actor_roots[a], "matrix_world": actor_frames[a]} for a in actor_roots},
        "lights": lights,
        "world_color": world_color(scene),
        "stats": {
            "nodes": len(order),
            "moving_nodes": len(tracked),
            "pieces": len(pieces),
            "pieces_from_shape_changes": changed_pieces,
            "triangles_per_frame_max": int(triangles_per_frame.max()),
            "triangles_stored": int(index_offset[-1] // 3),
            "materials": len(materials),
            "animated_materials": len(changing_materials),
        },
        "warnings": warnings,
        "seconds": time.monotonic() - started,
    }


if __name__ == "__main__":
    request_path, output_path = map(Path, sys.argv[sys.argv.index("--") + 1 :])
    request = json.loads(request_path.read_text())
    if request.get("mode") != "export":
        raise ValueError(f"unknown mode {request.get('mode')!r}")
    output_path.write_text(json.dumps(export(request), indent=2) + "\n")
