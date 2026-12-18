"""Run inside Blender: a virtual LiDAR scan of a frozen submission, mounted on its camera.

    blender --factory-startup -b scene.blend -t 2 --python-exit-code 2 \\
        --python scan_probe.py -- request.json output.json

request: {"mode": "scan", "frames": [f, ...], "rays_npz": path with dirs_<f> (N, 3) float32,
          "origin_cv": [x, y, z], "max_range_m": R, "out_npz": path,
          "camera_from_lidar_cv": 4x4, "directions_frame": "lidar",
          "times_seconds": {"<f>": seconds}, "bvh_triangle_limit": T (optional),
          "ego_exclusion": {"mode": "navsim_ego_auto", "objects": [...]} (optional, NAVSIM ego-origin scanner),
          "exclude_objects": [...] (optional, other scanners)}

Port of the probe used for the reported results (point-chamfer v6.1). Native LiDAR-frame directions and the complete
LiDAR-to-camera transform in metres place a temporary LiDAR object on the submission camera at each
requested time (scene fps, including subframes; times within 1e-4 frame of an integer frame snap to it).
Each frame builds one BVH over the world-space triangles of all render-visible objects and instances
(evaluated, render-level modifiers) inside the scan sphere; scenes above bvh_triangle_limit triangles use
per-ray scene.ray_cast instead. ranges_<f> holds metres from the origin, +inf for a miss. The surface is
the first render-visible geometric surface; transparency, volumes and shader displacement are ignored.
The scene file is never saved.

The NAVSIM ego-origin scanner excludes the candidate's own vehicle (names, camera ancestry and local
bounds; version navsim-ego-self-exclusion-v1) so the virtual LiDAR at the rear axle does not hit it.
"""

import json
import re
import sys
import time
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

EGO_EXCLUSION_VERSION = "navsim-ego-self-exclusion-v1"


# ----------------------------------------------------------------------------- NAVSIM self-vehicle exclusion
# A nearby road, another vehicle or an unrelated primitive is not an ego vehicle. Exclusions are recorded.

EGO_ROOTS = {"ego", "egorig", "egocar", "egovehicle", "egoroot", "egocarroot", "egovehiclerig",
             "egocamerarig", "selfcar", "selfvehicle", "car", "carrig", "vehicle", "vehiclerig"}
ENVIRONMENT = {"road", "ground", "lane", "terrain", "sidewalk", "building", "bldg", "fence", "hedge",
               "plant", "tree", "pole", "light", "sign", "shadow", "mist", "grass", "lead", "other",
               "traffic", "oncoming", "parked", "following", "adjacent", "ahead"}
PART_PREFIXES = ("body", "hood", "bonnet", "wheel", "tire", "tyre", "roof", "cabin", "chassis",
                 "bumper", "door", "window", "glass", "mirror", "dash", "cockpit", "fender", "seat")


def words(name):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return re.findall(r"[a-z]+", text.lower())


def compact(name):
    return "".join(words(name))


def ego_part_name(name):
    text = compact(name)
    return any(text.startswith(prefix + part) for prefix in ("ego", "egorig", "egocar", "egovehicle", "self")
               for part in PART_PREFIXES)


def choose_ego_parts(descriptors, camera_ancestors, explicit=()):
    """Return name/reason rows; descriptors contain ego-frame metric bounds."""
    explicit = set(explicit)
    names = {row["name"] for row in descriptors}
    if explicit - names:
        raise ValueError(f"Explicit ego geometry does not exist: {sorted(explicit - names)}")
    roots = {name for name in camera_ancestors if compact(name) in EGO_ROOTS or ego_part_name(name)}
    chosen = []
    for row in descriptors:
        name, parents = row["name"], row["parents"]
        if name in explicit or row.get("declared_ego"):
            chosen.append({"name": name, "reason": "explicit ego annotation", "bounds_ego_m": row.get("bounds")})
            continue
        ancestors = parents[:next((i for i, p in enumerate(parents) if p in roots), len(parents))]
        if any(set(words(label)) & ENVIRONMENT for label in [name, *ancestors]):
            continue
        bounds = row.get("bounds")
        if bounds is None:
            continue
        low, high = np.asarray(bounds, dtype=float)
        # This bounds an own passenger-vehicle rig, not all nearby geometry.
        nearby = (np.isfinite([low, high]).all() and np.all(low >= [-4, -3, -2])
                  and np.all(high <= [6, 3, 4.5]))
        if not nearby:
            continue
        own_hierarchy = name in roots or any(parent in roots for parent in parents)
        if ego_part_name(name) or own_hierarchy:
            chosen.append({"name": name, "reason": "ego part name and local bounds" if ego_part_name(name)
                           else "camera ego-rig descendant and local bounds", "bounds_ego_m": bounds})
    return chosen


def scene_ego_parts(scene, camera, depsgraph, ego_world, unit, visible, explicit=()):
    """Describe actual evaluated mesh bounds in the same GT-defined ego axes."""
    from mathutils import Vector

    inverse = ego_world.inverted()
    ancestors = []
    parent = camera.original.parent
    while parent:
        ancestors.append(parent.name)
        parent = parent.parent
    descriptors = []
    for obj in scene.objects:
        if obj.name not in visible or (obj.type not in {"MESH", "CURVE", "SURFACE", "FONT", "META"}
                                      and obj.instance_type != "COLLECTION"):
            continue
        parents, parent = [], obj.parent
        while parent:
            parents.append(parent.name)
            parent = parent.parent
        evaluated = obj.evaluated_get(depsgraph)
        corners = np.asarray(evaluated.bound_box, dtype=float)
        bounds = None
        if corners.shape == (8, 3) and not np.all(corners == -1):
            xyz = np.asarray([inverse @ evaluated.matrix_world @ Vector(point) for point in corners]) * unit
            bounds = [xyz.min(0).tolist(), xyz.max(0).tolist()]
        descriptors.append({"name": obj.name, "parents": parents, "bounds": bounds,
                            # optional custom property marking the ego vehicle
                            "declared_ego": obj.get("drivemirror_role") == "ego_vehicle"})
    roots = {name for name in ancestors if compact(name) in EGO_ROOTS or ego_part_name(name)}
    instancers = {row["name"]: row for row in descriptors if row["bounds"] is None
                  and (ego_part_name(row["name"]) or any(p in roots for p in row["parents"]))}
    if instancers:
        for instance in depsgraph.object_instances:
            if not instance.is_instance or instance.parent is None or instance.parent.original.name not in instancers:
                continue
            corners = np.asarray(instance.object.bound_box, dtype=float)
            if corners.shape != (8, 3) or np.all(corners == -1):
                continue
            xyz = np.asarray([inverse @ instance.matrix_world @ Vector(p) for p in corners]) * unit
            row = instancers[instance.parent.original.name]
            low, high = xyz.min(0), xyz.max(0)
            if row["bounds"] is not None:
                low, high = np.minimum(low, row["bounds"][0]), np.maximum(high, row["bounds"][1])
            row["bounds"] = [low.tolist(), high.tolist()]
    chosen = choose_ego_parts(descriptors, ancestors, explicit)
    excluded = {row["name"] for row in chosen}
    # Per-instance keys let the native ray-cast fallback skip only the selected
    # ego instance, even if another car uses the same mesh prototype.
    hits, shared_visible = {}, {}
    if excluded:
        for instance in depsgraph.object_instances:
            owner = instance.parent if instance.is_instance else instance.object
            if owner is not None and owner.original.name in excluded:
                hits.setdefault(instance.object.original.name, []).append(np.asarray(instance.matrix_world).copy())
        # Do not hide a traffic-car instance merely because it shares an ego
        # mesh prototype. This also covers source collections not linked directly.
        for instance in depsgraph.object_instances:
            owner = instance.parent if instance.is_instance else instance.object
            if (owner is not None and instance.object.original.name in hits
                    and owner.original.name in visible and owner.original.name not in excluded):
                shared_visible.setdefault(instance.object.original.name, []).append(np.asarray(instance.matrix_world).copy())
    unresolved = [row for row in descriptors if row["name"] not in excluded and row["bounds"] is not None
                  and np.all(np.asarray(row["bounds"])[0] < -1e-5)
                  and np.all(np.asarray(row["bounds"])[1] > 1e-5)]
    return {"version": EGO_EXCLUSION_VERSION, "excluded": chosen, "origin_inside_other_bounds": unresolved[:32]}, hits, shared_visible


def excluded_instance(name, matrix, excluded_hits):
    return any(np.allclose(matrix, value, atol=1e-5, rtol=1e-7) for value in excluded_hits.get(name, ()))


# ----------------------------------------------------------------------------- scan


def enable_view_layers(layer):
    layer.exclude = False
    layer.hide_viewport = False
    layer.collection.hide_viewport = False
    for child in layer.children:
        enable_view_layers(child)


def scene_frame(scene, frame):
    """Legacy 1-based output frame to scene frame (requests without times_seconds)."""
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
    """Names of render-visible objects; collection exclusion is taken from the snapshot."""
    collection = layer.collection
    path = (*path, collection.name)
    visible = parent_visible and not collection.hide_render and not excluded[path]
    names = {o.name for o in collection.objects if not o.hide_render and o.visible_camera} if visible else set()
    for child in layer.children:
        names |= render_visible(child, excluded, path, visible)
    return names


def show_all(scene):
    """Put every object in the viewport depsgraph with render-level modifiers."""
    enable_view_layers(bpy.context.view_layer.layer_collection)
    for obj in scene.objects:
        obj.hide_viewport = False
        obj.hide_set(False)
        for modifier in obj.modifiers:
            modifier.show_viewport = modifier.show_render
            if modifier.type in {"SUBSURF", "MULTIRES"}:
                modifier.levels = modifier.render_levels


GEOMETRY = {"MESH", "CURVE", "SURFACE", "FONT", "META"}
BVH_TRIANGLE_LIMIT = 32_000_000


def first_visible_hit(scene, depsgraph, visible, origin, direction, far, excluded_hits=None, shared_visible=None):
    travelled = 0.0
    # Skip render-hidden objects, which the viewport depsgraph can still hit.
    for _ in range(64):
        if travelled >= far:
            return None
        found, location, _normal, _face, obj, matrix = scene.ray_cast(
            depsgraph, origin + direction * travelled, direction, distance=far - travelled
        )
        if not found:
            return None
        total = (location - origin).length
        eligible = obj.name in visible or bool(shared_visible and excluded_instance(obj.original.name, matrix, shared_visible))
        if eligible and not (excluded_hits and excluded_instance(obj.original.name, matrix, excluded_hits)):
            return total
        travelled = total + 1e-4
    return None


def visible_bvh(depsgraph, visible, limit=BVH_TRIANGLE_LIMIT, *, origin=None, far=None):
    """One BVH over the world-space triangles of every render-visible object or instance.

    An instance counts when its instancer is render-visible (Cycles renders it even if the
    source collection is hidden); render-hidden objects never enter the tree. Returns
    (tree or None, triangles, too_big); too_big stops collecting at `limit` triangles.
    Objects whose evaluated world-space bounds lie wholly beyond the scan sphere
    cannot produce a hit within `far`. Cull those before tessellating/flattening
    distant instanced scenery; keep straddling or unavailable bounds unchanged.
    """
    vertices, triangles, offset, total = [], [], 0, 0
    center = None if origin is None or far is None else np.asarray(origin, dtype=np.float64)
    radius_squared = None if center is None else (far + 1e-5 * max(1.0, far)) ** 2
    center_vector = None if center is None else Vector(center)
    owner_visibility, object_bounds, geometry_cache = {}, {}, {}
    for instance in depsgraph.object_instances:
        owner = instance.parent if instance.is_instance else instance.object
        obj = instance.object
        if owner is None:
            continue
        # Evaluated RNA addresses can be recycled during mesh extraction. A
        # pointer alone can reuse another object's visibility/bounds/vertices.
        owner_key = (owner.original.name, owner.as_pointer())
        if owner_key not in owner_visibility:
            owner_visibility[owner_key] = owner.original.name in visible
        if not owner_visibility[owner_key]:
            continue
        key = (obj.original.name, obj.as_pointer())
        if key not in object_bounds:
            if obj.type not in GEOMETRY:
                object_bounds[key] = False
            else:
                corners = np.asarray(obj.bound_box, dtype=np.float64)
                if corners.shape == (8, 3) and np.isfinite(corners).all() and not np.all(corners == -1):
                    local_center = (corners.min(0) + corners.max(0)) / 2
                    local_radius = float(np.linalg.norm(corners - local_center, axis=1).max())
                    object_bounds[key] = (Vector(local_center), local_radius)
                else:
                    object_bounds[key] = None
        bounds = object_bounds[key]
        if bounds is False:
            continue
        matrix_world = instance.matrix_world
        entirely_inside = False
        if center is not None and bounds is not None:
            local_center, local_radius = bounds
            world_center = matrix_world @ local_center
            # The length of the three column scales is the Frobenius norm,
            # an upper bound on the linear transform's spectral norm even for
            # shear. This sphere therefore contains all transformed geometry.
            world_radius = local_radius * matrix_world.to_scale().length
            distance = (world_center - center_vector).length
            margin = 1e-5 * max(1.0, far, world_radius) + 1e-6 * (
                matrix_world.translation.length + center_vector.length)
            if np.isfinite(distance) and np.isfinite(world_radius):
                if distance > far + world_radius + margin:
                    continue
                entirely_inside = distance + world_radius + margin < far
        # Millions of grass/foliage instances can share just a handful of
        # evaluated objects. Read each prototype once per evaluated frame.
        if key not in geometry_cache:
            mesh = obj.to_mesh()
            try:
                if mesh is None:
                    geometry_cache[key] = None
                    continue
                mesh.calc_loop_triangles()
                count = len(mesh.loop_triangles)
                # Match Blender's native buffer types so foreach_get uses its
                # bulk-copy path rather than per-element RNA/Python conversion.
                co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
                mesh.vertices.foreach_get("co", co)
                tri = np.empty(count * 3, dtype=np.int32)
                mesh.loop_triangles.foreach_get("vertices", tri)
                geometry_cache[key] = (co.reshape(-1, 3), tri.reshape(-1, 3))
            finally:
                obj.to_mesh_clear()
        cached = geometry_cache[key]
        if cached is not None:
            local_co, tri = cached
            count = len(tri)
            if count:
                matrix = np.asarray(matrix_world, dtype=np.float64)
                co = local_co @ matrix[:3, :3].T + matrix[:3, 3]
                if center is not None and not entirely_inside:
                    # Joined background meshes may span the sensor even though
                    # most faces are far away. A triangle's AABB is conservative:
                    # never discard a large face merely because its vertices are
                    # outside the sphere. Chunking bounds temporary memory use.
                    keep = np.empty(count, dtype=bool)
                    for start in range(0, count, 65536):
                        corners = co[tri[start:start + 65536]]
                        gap = np.maximum(np.maximum(corners.min(1) - center, center - corners.max(1)), 0)
                        distance_squared = np.einsum("ij,ij->i", gap, gap)
                        keep[start:start + 65536] = ~np.isfinite(distance_squared) | (distance_squared <= radius_squared)
                    tri = tri[keep]
                    count = len(tri)
                    if not count:
                        continue
                    used, compact = np.unique(tri, return_inverse=True)
                    co, tri = co[used], compact.reshape(-1, 3)
                total += count
                if total > limit:
                    return None, total, True
                vertices.append(co)
                triangles.append(tri + offset)
                offset += len(co)
    if not vertices:
        return None, 0, False
    vertices, triangles = np.concatenate(vertices), np.concatenate(triangles)
    tree = BVHTree.FromPolygons(vertices.tolist(), triangles.tolist(), all_triangles=True)
    return tree, len(triangles), False


def scan(request):
    scene = bpy.context.scene
    if scene.camera is None:
        raise ValueError("scene has no active camera")
    unit = scene.unit_settings.scale_length
    if not np.isfinite(unit) or unit <= 0:
        raise ValueError("scene scale_length must be finite and positive")
    sensor_transform = request.get("camera_from_lidar_cv")
    cv_to_blender = Matrix.Diagonal(Vector((1.0, -1.0, -1.0, 1.0)))
    marker = None
    if sensor_transform is not None:
        native = np.asarray(sensor_transform, dtype=float)
        if (native.shape != (4, 4) or not np.isfinite(native).all()
                or not np.allclose(native[3], [0, 0, 0, 1])
                or not np.allclose(native[:3, :3].T @ native[:3, :3], np.eye(3), atol=1e-5)
                or not np.isclose(np.linalg.det(native[:3, :3]), 1.0, atol=1e-5)):
            raise ValueError("camera_from_lidar_cv must be a rigid 4x4 transform")
        local = Matrix(native.tolist())
        local.translation /= unit
        sensor_mount = cv_to_blender @ local
        marker = bpy.data.objects.new("DriveMirror_Evaluation_LiDAR", None)
        marker.empty_display_type = "ARROWS"
        marker.empty_display_size = 0.3 / unit
        marker.hide_render = True
        scene.collection.objects.link(marker)
    else:
        x, y, z = request["origin_cv"]
        mount = Vector((x, -y, -z)) / unit  # legacy camera-CV ray request
    directions_frame = request.get("directions_frame", "camera_cv")
    if directions_frame not in {"camera_cv", "lidar"} or (directions_frame == "lidar" and marker is None):
        raise ValueError("LiDAR-frame rays require camera_from_lidar_cv")
    ego_policy = request.get("ego_exclusion")
    if ego_policy and (ego_policy.get("mode") != "navsim_ego_auto" or marker is None or directions_frame != "lidar"):
        raise ValueError("NAVSIM self exclusion requires a calibrated ego-origin scanner and ego-frame directions")
    fps = scene.render.fps / scene.render.fps_base
    far = request["max_range_m"] / unit
    excluded = excluded_layers(bpy.context.view_layer.layer_collection)
    limit = request.get("bvh_triangle_limit", BVH_TRIANGLE_LIMIT)
    method = "bvh"
    ranges, frames = {}, {}
    start = time.monotonic()
    with np.load(request["rays_npz"]) as rays:
        for f in request["frames"]:
            requested_time = None
            if request.get("times_seconds") is not None:
                requested_time = float(request["times_seconds"][str(f)])
                target_frame = scene.frame_start + requested_time * fps
                # MP4 timestamps are often rounded to microseconds. Recover an
                # intended integer scene frame before evaluating step-like drivers.
                if abs(target_frame - round(target_frame)) < 1e-4:
                    target_frame = float(round(target_frame))
                if (not np.isfinite(target_frame) or target_frame < scene.frame_start - 1e-6
                        or target_frame > scene.frame_end + 0.5 + 1e-6):
                    raise ValueError(f"Requested time {requested_time:g}s is outside the scene timeline")
                target_frame = min(max(target_frame, scene.frame_start), scene.frame_end)
            else:
                target_frame = scene_frame(scene, f)
            integer_frame = int(np.floor(target_frame))
            scene.frame_set(integer_frame, subframe=float(target_frame - integer_frame))
            # Render visibility may be animated; read it at this frame.
            visible = render_visible(bpy.context.view_layer.layer_collection, excluded)
            show_all(scene)
            bpy.context.view_layer.update()
            depsgraph = bpy.context.evaluated_depsgraph_get()
            camera = scene.camera.evaluated_get(depsgraph)
            matrix = camera.matrix_world.normalized()
            rotation = matrix.to_3x3()
            sensor_world = None
            if marker is not None:
                sensor_world = matrix @ sensor_mount
                # Evaluation-only marker follows the camera pose, without inheriting
                # any scale on the camera object. The submission is never saved.
                marker.matrix_world = sensor_world
                origin = sensor_world.translation.copy()
            else:
                origin = matrix @ mount
            if request.get("exclude_objects"):
                visible = visible - set(request["exclude_objects"])
            before_ego_exclusion = visible
            ego_record, excluded_hits, shared_visible = None, {}, {}
            if ego_policy:
                ego_record, excluded_hits, shared_visible = scene_ego_parts(
                    scene, camera, depsgraph, sensor_world, unit, visible, ego_policy.get("objects", ()))
                visible = visible - {row["name"] for row in ego_record["excluded"]}
            directions = rays[f"dirs_{f}"]
            out = np.full(len(directions), np.inf, dtype=np.float32)
            built = time.monotonic()
            bvh, triangles = None, None
            if method == "bvh":
                bvh, triangles, too_big = visible_bvh(depsgraph, visible, limit, origin=origin, far=far)
                # The geometry hardly changes between frames; keep the fallback once chosen.
                method = "scene_ray_cast" if too_big else "bvh"
            bvh_seconds = time.monotonic() - built
            for index, (dx, dy, dz) in enumerate(directions.tolist()):
                direction = ((sensor_world.to_3x3() @ Vector((dx, dy, dz)))
                             if directions_frame == "lidar" else
                             (rotation @ Vector((dx, -dy, -dz)))).normalized()
                if method == "bvh":
                    if bvh is None:
                        break
                    location, _normal, _face, distance = bvh.ray_cast(origin, direction, far)
                    hit = distance if location is not None else None
                else:
                    hit = first_visible_hit(scene, depsgraph, before_ego_exclusion, origin, direction, far,
                                            excluded_hits, shared_visible)
                if hit is not None:
                    out[index] = hit * unit
            ranges[f"ranges_{f}"] = out
            frames[str(f)] = {
                "scene_frame": float(target_frame),
                "requested_time_seconds": requested_time,
                "scene_time_seconds": float((target_frame - scene.frame_start) / fps),
                "camera": camera.name,
                "visible_objects": len(visible),
                "method": method,
                "triangles": triangles,
                "bvh_seconds": round(bvh_seconds, 2),
                "rays": len(directions),
                "hits": int(np.isfinite(out).sum()),
            }
            if sensor_world is not None:
                world_m = np.asarray(sensor_world, dtype=float)
                world_m[:3, 3] *= unit
                frames[str(f)]["T_world_from_lidar_m"] = world_m.tolist()
            if ego_record is not None:
                frames[str(f)]["ego_exclusion"] = ego_record
    np.savez_compressed(request["out_npz"], **ranges)
    return {
        "mode": "scan",
        "blender_version": bpy.app.version_string,
        "scale_length": unit,
        "scene_fps": fps,
        "scene_frame_start": scene.frame_start,
        "scene_frame_end": scene.frame_end,
        "camera_from_lidar_cv": sensor_transform,
        "directions_frame": directions_frame,
        "lidar_object": marker.name if marker is not None else None,
        "ego_exclusion": ego_policy,
        "frames": frames,
        "seconds": time.monotonic() - start,
        "surface_definition": "first render-visible geometric surface; transparency, volumes and shader displacement not simulated",
    }


if __name__ == "__main__":
    request_path, output_path = map(Path, sys.argv[sys.argv.index("--") + 1 :])
    output_path.write_text(json.dumps(scan(json.loads(request_path.read_text())), indent=2) + "\n")
