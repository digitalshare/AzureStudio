"""Stage a shot list in Blender and render previs frames with Cycles.

Run with a Python that has Blender's `bpy` module (`pip install bpy`):

    python previs/stage.py previs/lighthouse.json out_dir [--samples 16] [--only 02] [--still]

Writes out_dir/shot_<id>/frame_0001.png ... for every shot, a layout.json per shot
(where each labelled set item sits in the shot's middle frame), and out_dir/scene.blend.
`--still` renders only the middle frame of each shot (fast staging check).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

import bpy  # must be imported before bmesh / mathutils
import bmesh
from mathutils import Vector


def material(name: str, color, emission: float = 0.0, roughness: float = 0.8):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    nodes.clear()
    out = nodes.new("ShaderNodeOutputMaterial")
    if emission:
        shader = nodes.new("ShaderNodeEmission")
        shader.inputs["Color"].default_value = (*color, 1)
        shader.inputs["Strength"].default_value = emission
    else:
        shader = nodes.new("ShaderNodeBsdfDiffuse")
        shader.inputs["Color"].default_value = (*color, 1)
        shader.inputs["Roughness"].default_value = roughness
    links.new(shader.outputs[0], out.inputs["Surface"])
    return mat


def add(mesh_op, mat, **kwargs):
    mesh_op(**kwargs)
    obj = bpy.context.active_object
    obj.data.materials.append(mat)
    return obj


def lumpy(obj, seed: int, amount: float, flat_top: bool = False):
    """Subdivide and jitter a primitive so it reads as rock, not a box."""
    rng = random.Random(seed)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=5, use_grid_fill=True)
    top = max(v.co.z for v in bm.verts)
    for v in bm.verts:
        if flat_top and v.co.z > top - 1e-4:
            continue
        v.co += Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-1, 1) * 0.5)) * amount
    bm.to_mesh(obj.data)
    bm.free()
    for poly in obj.data.polygons:
        poly.use_smooth = False


def build_set(items):
    """Build the set; return [(item, [objects])] for items that carry a label."""
    labelled = []
    for i, it in enumerate(items):
        before = set(bpy.data.objects)
        build_item(i, it)
        if it.get("label"):
            labelled.append((it, [o for o in bpy.data.objects if o not in before]))
    return labelled


def build_item(i, it):
    if True:
        kind = it["type"]
        color = it.get("color", [0.5, 0.5, 0.5])
        mat = material(f"{kind}_{i}", color)
        if kind == "sea":
            add(bpy.ops.mesh.primitive_plane_add, material(f"sea_{i}", color, roughness=0.25), size=it["size"], location=(0, 0, 0))
        elif kind == "ground":
            add(bpy.ops.mesh.primitive_plane_add, mat, size=it["size"], location=(0, 0, 0))
        elif kind == "box":
            x, y, z = it["at"]
            sx, sy, sz = it["size"]
            obj = add(bpy.ops.mesh.primitive_cube_add, mat, size=1, location=(x, y, z + sz / 2))
            obj.scale = (sx, sy, sz)
        elif kind == "cylinder":
            x, y, z = it["at"]
            add(bpy.ops.mesh.primitive_cylinder_add, mat, vertices=24, radius=it["radius"], depth=it["height"], location=(x, y, z + it["height"] / 2))
        elif kind == "tree":
            x, y, z = it["at"]
            h = it["height"]
            add(bpy.ops.mesh.primitive_cylinder_add, material(f"trunk_{i}", [0.18, 0.11, 0.06]), vertices=8, radius=h * 0.04, depth=h * 0.35, location=(x, y, z + h * 0.175))
            add(bpy.ops.mesh.primitive_cone_add, mat, vertices=10, radius1=h * 0.28, radius2=0, depth=h * 0.75, location=(x, y, z + h * 0.625))
        elif kind == "cliff":
            x, y, z = it["at"]
            sx, sy, sz = it["size"]
            obj = add(bpy.ops.mesh.primitive_cube_add, mat, size=1, location=(x, y, z + sz / 2))
            obj.scale = (sx, sy, sz)
            bpy.ops.object.transform_apply(scale=True)
            lumpy(obj, it.get("seed", 0), min(sx, sy) * 0.035, flat_top=True)
        elif kind == "rock":
            x, y, z = it["at"]
            obj = add(bpy.ops.mesh.primitive_ico_sphere_add, mat, subdivisions=2, radius=it["size"], location=(x, y, z + it["size"] * 0.25))
            lumpy(obj, it.get("seed", 0), it["size"] * 0.12)
        elif kind == "tower":
            x, y, z = it["at"]
            r, h = it["radius"], it["height"]
            add(bpy.ops.mesh.primitive_cone_add, mat, vertices=24, radius1=r, radius2=r * 0.65, depth=h, location=(x, y, z + h / 2))
            add(bpy.ops.mesh.primitive_cylinder_add, material(f"gallery_{i}", [0.1, 0.1, 0.1]), vertices=24, radius=r * 0.95, depth=0.3, location=(x, y, z + h + 0.15))
            add(bpy.ops.mesh.primitive_cylinder_add, material(f"lamp_{i}", it.get("lamp", [1, 0.7, 0.3]), emission=25), vertices=16, radius=r * 0.5, depth=1.8, location=(x, y, z + h + 1.2))
            add(bpy.ops.mesh.primitive_cone_add, material(f"cap_{i}", [0.1, 0.1, 0.1]), vertices=16, radius1=r * 0.7, radius2=0, depth=1.2, location=(x, y, z + h + 2.7))
        elif kind == "house":
            x, y, z = it["at"]
            sx, sy, sz = it["size"]
            body = add(bpy.ops.mesh.primitive_cube_add, mat, size=1, location=(x, y, z + sz / 2))
            body.scale = (sx, sy, sz)
            roof = add(bpy.ops.mesh.primitive_cone_add, material(f"roof_{i}", it.get("roof", [0.4, 0.15, 0.1])), vertices=4, radius1=1, radius2=0, depth=1, location=(x, y, z + sz + sz * 0.3), rotation=(0, 0, math.radians(45)))
            roof.scale = (sx * 0.78, sy * 0.78, sz * 0.6)
        elif kind == "figure":
            x, y, z = it["at"]
            h = it["height"]
            add(bpy.ops.mesh.primitive_cylinder_add, mat, vertices=10, radius=h * 0.14, depth=h * 0.8, location=(x, y, z + h * 0.4))
            add(bpy.ops.mesh.primitive_uv_sphere_add, mat, segments=10, ring_count=6, radius=h * 0.11, location=(x, y, z + h * 0.9))
        else:
            raise SystemExit(f"Unknown set item type: {kind}")


def build_light(light):
    elevation, azimuth = math.radians(light["sun_elevation"]), math.radians(light["sun_azimuth"])
    bpy.ops.object.light_add(type="SUN", rotation=(math.pi / 2 - elevation, 0, azimuth + math.pi / 2))
    sun = bpy.context.active_object
    sun.data.energy = light["sun_strength"]
    sun.data.color = light.get("horizon", [1, 0.8, 0.6])
    sun.data.angle = math.radians(3)

    # Two-colour sky: horizon colour low, sky colour overhead.
    world = bpy.data.worlds.new("World")
    bpy.context.scene.world = world
    world.use_nodes = True
    nodes, links = world.node_tree.nodes, world.node_tree.links
    nodes.clear()
    coord = nodes.new("ShaderNodeTexCoord")
    sep = nodes.new("ShaderNodeSeparateXYZ")
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.0
    ramp.color_ramp.elements[0].color = (*light["horizon"], 1)
    ramp.color_ramp.elements[1].position = 0.35
    ramp.color_ramp.elements[1].color = (*light["sky"], 1)
    bg = nodes.new("ShaderNodeBackground")
    bg.inputs["Strength"].default_value = 0.9
    out = nodes.new("ShaderNodeOutputWorld")
    links.new(coord.outputs["Generated"], sep.inputs[0])
    links.new(sep.outputs["Z"], ramp.inputs[0])
    links.new(ramp.outputs["Color"], bg.inputs["Color"])
    links.new(bg.outputs[0], out.inputs["Surface"])


def describe_layout(scene, cam, labelled):
    """Where each labelled item sits in the current frame, in plain words."""
    from bpy_extras.object_utils import world_to_camera_view

    bpy.context.view_layer.update()
    forward = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    far = cam.matrix_world.translation + Vector((forward.x, forward.y, 0)).normalized() * 1e5
    far.z = 0
    horizon = 1 - world_to_camera_view(scene, cam, far).y  # 0 = top of frame
    # Only the parts of an object the camera can actually see count: sample a grid
    # of points through its bounding box and keep those nothing else is in front of.
    depsgraph = bpy.context.evaluated_depsgraph_get()
    origin = cam.matrix_world.translation
    steps = [i / 4 for i in range(5)]
    items = []
    for it, objs in labelled:
        pts = []
        for o in objs:
            lo, hi = Vector(o.bound_box[0]), Vector(o.bound_box[6])
            for fx in steps:
                for fy in steps:
                    for fz in steps:
                        local = Vector((lo.x + (hi.x - lo.x) * fx, lo.y + (hi.y - lo.y) * fy, lo.z + (hi.z - lo.z) * fz))
                        world = o.matrix_world @ local
                        to = world - origin
                        hit, loc, _n, _i, hit_obj, _m = scene.ray_cast(depsgraph, origin, to.normalized())
                        if hit and hit_obj not in objs and (loc - origin).length < to.length - 0.5:
                            continue
                        p = world_to_camera_view(scene, cam, world)
                        if p.z > 0 and 0 <= p.x <= 1 and 0 <= p.y <= 1:
                            pts.append(p)
        if not pts:
            continue
        x0, x1 = min(p.x for p in pts), max(p.x for p in pts)
        y0, y1 = 1 - max(p.y for p in pts), 1 - min(p.y for p in pts)
        if max(x1 - x0, y1 - y0) < 0.03:
            continue  # too small on screen to be worth describing
        items.append({"label": it["label"], "box": [round(v, 3) for v in (x0, y0, x1, y1)]})
    return {"horizon": round(horizon, 3), "items": items}


def build_camera():
    bpy.ops.object.empty_add(type="PLAIN_AXES")
    target = bpy.context.active_object
    target.name = "LookAt"
    bpy.ops.object.camera_add()
    cam = bpy.context.active_object
    cam.data.clip_end = 2000
    track = cam.constraints.new("TRACK_TO")
    track.target = target
    track.track_axis = "TRACK_NEGATIVE_Z"
    track.up_axis = "UP_Y"
    bpy.context.scene.camera = cam
    return cam, target


def key(obj, frame, location=None, lens=None):
    if location is not None:
        obj.location = location
        obj.keyframe_insert("location", frame=frame)
    if lens is not None:
        obj.data.lens = lens
        obj.data.keyframe_insert("lens", frame=frame)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("sequence")
    ap.add_argument("out")
    ap.add_argument("--samples", type=int, default=16)
    ap.add_argument("--only", help="render only this shot id")
    ap.add_argument("--still", action="store_true", help="render only each shot's middle frame")
    ap.add_argument("--scale", type=float, default=1.0, help="resolution multiplier")
    args = ap.parse_args()

    seq = json.loads(Path(args.sequence).read_text())
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = args.samples
    scene.cycles.use_adaptive_sampling = True
    scene.cycles.max_bounces = 3
    try:
        scene.cycles.use_denoising = True
    except Exception:
        pass
    scene.render.resolution_x = int(seq["resolution"][0] * args.scale)
    scene.render.resolution_y = int(seq["resolution"][1] * args.scale)
    scene.render.resolution_percentage = 100
    scene.render.fps = seq["fps"]
    scene.render.image_settings.file_format = "PNG"
    try:
        scene.view_settings.view_transform = "Filmic"
    except TypeError:
        pass  # newer Blender: keep its default view transform

    labelled = build_set(seq["set"])
    build_light(seq["light"])
    cam, target = build_camera()

    # Lay the shots end to end on one timeline; a marker binds each shot's range.
    frame = 1
    ranges = []
    for shot in seq["shots"]:
        n = round(shot["seconds"] * seq["fps"])
        first, last = frame, frame + n - 1
        key(cam, first, shot["from"], shot["lens"])
        key(cam, last, shot["to"], shot["lens"])
        key(target, first, shot["look_from"])
        key(target, last, shot.get("look_to", shot["look_from"]))
        scene.timeline_markers.new(f"shot_{shot['id']}", frame=first)
        ranges.append((shot, first, last))
        frame = last + 1
    scene.frame_start, scene.frame_end = 1, frame - 1

    # Linear moves, and no easing across cuts.
    for obj in (cam, target, cam.data):
        ad = obj.animation_data
        if not ad or not ad.action:
            continue
        curves = []
        try:
            curves = list(ad.action.fcurves)
        except AttributeError:  # layered actions (Blender 4.4+)
            for layer in ad.action.layers:
                for strip in layer.strips:
                    for bag in strip.channelbags:
                        curves.extend(bag.fcurves)
        for fc in curves:
            for kp in fc.keyframe_points:
                kp.interpolation = "LINEAR"

    bpy.ops.wm.save_as_mainfile(filepath=str(out / "scene.blend"))

    for shot, first, last in ranges:
        if args.only and shot["id"] != args.only:
            continue
        middle = (first + last) // 2
        frames = [middle] if args.still else range(first, last + 1)
        shot_dir = out / f"shot_{shot['id']}"
        shot_dir.mkdir(exist_ok=True)
        scene.frame_set(middle)
        layout = describe_layout(scene, cam, labelled)
        layout["key_frame"] = f"frame_{middle - first + 1:04d}.png"
        (shot_dir / "layout.json").write_text(json.dumps(layout, indent=1))
        for f in frames:
            scene.frame_set(f)
            scene.render.filepath = str(shot_dir / f"frame_{f - first + 1:04d}.png")
            bpy.ops.render.render(write_still=True)
        print(f"shot {shot['id']}: {len(list(frames))} frame(s)", file=sys.stderr)


if __name__ == "__main__":
    main()
