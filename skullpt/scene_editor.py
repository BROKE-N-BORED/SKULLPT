"""The real scene settings the editor window can change.

This is the one list of editor fields, and every field in it is read
by a real build path: blender_domains.py for cameras, lighting, and
the Blender setting domains, and sculpt.py for clay strokes. There
are no decorative controls here. If a build path stops reading a
field, the field leaves this file too.

The editor works on the Description File as a plain dict. Items keep
any fields this module does not know, and blocks the editor never
touches are never rewritten, so opening and saving a job changes
nothing the user did not change.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass

from . import blender_domains as domains
from .expand import expand_parts


@dataclass(frozen=True)
class Field:
    """One real setting and the control that edits it.

    kind is text, number, whole, place (three numbers), pair (two
    numbers), color, yesno, choice, combo_text, part, object, parts,
    bone, or keys. A blank optional field means the setting is not
    written, which is different from writing a zero.
    """

    key: str
    label: str
    kind: str = "number"
    choices: tuple = ()
    hint: str = ""
    needed: bool = False


def _choices(*pairs):
    return tuple(pairs)


AXES = _choices(("x", "X, side to side"), ("y", "Y, front to back"),
                ("z", "Z, up and down"))

CAMERA_FIELDS = (
    Field("name", "Name", "text", needed=True),
    Field("position_cm", "Camera place, cm", "place", needed=True),
    Field("look_at_cm", "Looking at, cm", "place", needed=True),
    Field("lens_mm", "Lens, mm", "number",
          hint="Small is wide. Large is close and flat."),
    Field("focus_distance_cm", "Focus distance, cm", "number"),
    Field("focus_target_cm", "Or focus on this place, cm", "place"),
    Field("aperture_fstop", "Blur amount, f stop", "number",
          hint="A small f stop blurs what is out of focus more."),
    Field("clip_start_cm", "Nearest thing shown, cm", "number"),
    Field("clip_end_cm", "Farthest thing shown, cm", "number"),
    Field("shift_x", "Shift side to side", "number"),
    Field("shift_y", "Shift up and down", "number"),
    Field("turntable_views", "Turntable views", "whole",
          hint="Four keeps this view and adds three around the target."),
)

LIGHT_FIELDS = (
    Field("name", "Name", "text", needed=True),
    Field("role", "Job of this light", "text",
          hint="Your own word, like key, fill, rim, or practical."),
    Field("type", "Kind", "choice", _choices(
        ("sun", "Sun"), ("point", "Bulb"), ("spot", "Spot"),
        ("area", "Soft panel"))),
    Field("position_cm", "Place, cm", "place"),
    Field("target_cm", "Aimed at, cm", "place"),
    Field("rotation_deg", "Or turned, degrees", "place"),
    Field("energy", "Strength", "number"),
    Field("color", "Color", "color"),
    Field("shadow", "Casts a shadow", "yesno"),
    Field("size_cm", "Size, cm", "number",
          hint="Panel width, or how soft a bulb or spot shadow is."),
    Field("size_y_cm", "Panel height, cm", "number"),
    Field("angle_deg", "Beam or sun angle, degrees", "number"),
    Field("blend", "Spot edge softness, 0 to 1", "number"),
)

# The lamp settings resolved_lights really reads, for every lamp
# together and for one lamp part on its own.
LAMP_FIELDS = (
    Field("energy", "Strength", "number"),
    Field("color", "Color", "color"),
    Field("shadow", "Casts a shadow", "yesno"),
    Field("size_cm", "Shadow softness size, cm", "number"),
    Field("role", "Job of this light", "text"),
)

TRACK_FIELDS = (
    Field("object", "What moves", "object", needed=True),
    Field("channel", "What changes", "choice", _choices(
        ("location", "Place, cm"), ("rotation", "Turn, degrees"),
        ("scale", "Size, 1 is normal")), needed=True),
    Field("keys", "Moments", "keys", needed=True,
          hint="At least two moments. The build moves between them."),
)

BONE_FIELDS = (
    Field("name", "Name", "text", needed=True),
    Field("head_cm", "Starts at, cm", "place", needed=True),
    Field("tail_cm", "Ends at, cm", "place", needed=True),
    Field("parent", "Hangs from", "bone"),
    Field("parts", "Whole parts it carries", "parts",
          hint="Whole parts only. Painted falloff is not built yet."),
)

SHADER_FIELDS = (
    Field("part", "Part", "part", needed=True),
    Field("scale", "Grain size", "number"),
    Field("detail", "Grain detail", "number"),
    Field("roughness", "Shine range, rough low to high", "pair",
          hint="Noise drives roughness. That is the one shader chain built."),
)

GEOMETRY_FIELDS = (
    Field("part", "Part", "part", needed=True),
    Field("name", "Name", "text"),
    Field("operation", "What it does", "choice", _choices(
        ("subdivide", "Make the mesh finer"),
        ("transform", "Move and resize"))),
    Field("levels", "Finer levels", "whole"),
    Field("offset_cm", "Move by, cm", "place"),
    Field("scale", "Size, 1 is normal", "place"),
)

CONSTRAINT_FIELDS = (
    Field("object", "What is held", "object", needed=True),
    Field("type", "Rule", "choice", _choices(
        ("copy_location", "Follow a place"),
        ("copy_rotation", "Follow a turn"),
        ("track_to", "Always look at"),
        ("limit_location", "Stay inside a box")), needed=True),
    Field("name", "Name", "text"),
    Field("target", "Follows or looks at", "object"),
    Field("influence", "How strongly, 0 to 1", "number"),
    Field("min_cm", "Box low corner, cm", "place"),
    Field("max_cm", "Box high corner, cm", "place"),
)

DRIVER_FIELDS = (
    Field("object", "What is driven", "object", needed=True),
    Field("property", "What changes", "choice", _choices(
        ("location", "Place"), ("scale", "Size"))),
    Field("axis", "Direction", "choice", AXES),
    Field("source", "Driven by", "object", needed=True),
    Field("source_property", "Reading its", "choice", _choices(
        ("location", "Place"), ("scale", "Size"),
        ("rotation_euler", "Turn"))),
    Field("source_axis", "In this direction", "choice", AXES),
    Field("factor", "Times", "number"),
    Field("offset_cm", "Plus this far, cm", "number",
          hint="Used when place is driven."),
    Field("offset", "Plus this much size", "number",
          hint="Used when size is driven."),
)

UV_FIELDS = (
    Field("part", "Part", "part", needed=True),
    Field("method", "How it unwraps", "choice", _choices(
        ("smart", "Smart, by angle"), ("cube", "Cube sides"))),
    Field("angle_deg", "Smart angle, degrees", "number"),
)

MODIFIER_FIELDS = (
    Field("part", "Part", "part", needed=True),
    Field("type", "Kind", "choice", _choices(
        ("subdivision", "Smoother and finer"),
        ("mirror", "Mirror"), ("array", "Copies in a row"),
        ("solidify", "Give it thickness"),
        ("wireframe", "Wire frame")), needed=True),
    Field("name", "Name", "text"),
    Field("levels", "Finer levels", "whole"),
    Field("axis", "Mirror direction", "choice", AXES),
    Field("count", "Copies", "whole"),
    Field("offset_cm", "Each copy moves, cm", "place"),
    Field("thickness_cm", "Thickness, cm", "number"),
)

SHAPE_KEY_FIELDS = (
    Field("part", "Part", "part", needed=True),
    Field("name", "Name", "text", needed=True),
    Field("offset_cm", "Whole shape moves, cm", "place", needed=True),
    Field("value", "How far on, 0 to 1", "number"),
)

PARTICLE_FIELDS = (
    Field("part", "Part", "part", needed=True),
    Field("name", "Name", "text"),
    Field("type", "Kind", "choice", _choices(
        ("emitter", "Thrown pieces"), ("hair", "Hair"))),
    Field("count", "How many", "whole", needed=True),
    Field("frame_start", "Starts at frame", "number"),
    Field("frame_end", "Ends at frame", "number"),
    Field("lifetime_frames", "Each one lives, frames", "number"),
    Field("size_cm", "Piece size, cm", "number"),
    Field("length_cm", "Hair length, cm", "number"),
)

RIGID_FIELDS = (
    Field("part", "Part", "part", needed=True),
    Field("kind", "Kind", "choice", _choices(
        ("active", "Falls and hits"), ("passive", "Stays put"))),
    Field("mass_kg", "Weight, kg", "number"),
    Field("friction", "Grip", "number"),
    Field("bounciness", "Bounce", "number"),
)

STROKE_FIELDS = (
    Field("tool", "Brush", "choice", _choices(
        ("pull", "Pull out"), ("push", "Push in"),
        ("carve", "Carve a bowl"), ("crease", "Crease a line"),
        ("smooth", "Smooth"), ("detail", "Surface detail")),
        needed=True),
    Field("at_cm", "Place, cm", "place"),
    Field("from_cm", "Crease starts, cm", "place"),
    Field("to_cm", "Crease ends, cm", "place"),
    Field("radius_cm", "Brush reach, cm", "number",
          needed=True, hint="How far the brush reaches from its middle."),
    Field("strength_cm", "How far the clay moves, cm", "number"),
    Field("amount", "Smooth amount, above 0 to 1", "number"),
    Field("scale_cm", "Detail grain, cm", "number"),
)

# key -> where the list lives, its plain title, its fields, and the
# one or two sentences the tab shows.
COLLECTIONS = {
    "cameras": {
        "path": ("cameras",), "title": "Cameras", "one": "camera",
        "fields": CAMERA_FIELDS,
        "intro": "Each camera is one saved render view. Add a camera, "
                 "then set where it stands and what it looks at."},
    "lights": {
        "path": ("lighting", "lights"), "title": "Lights",
        "one": "light", "fields": LIGHT_FIELDS,
        "intro": "These are the lights you place yourself. Lamp parts "
                 "and the room live in the next tab."},
    "tracks": {
        "path": ("blender", "animation", "tracks"),
        "title": "Moving things", "one": "movement",
        "fields": TRACK_FIELDS,
        "intro": "One movement changes one thing over time. Whole "
                 "objects move here; pose bone tracks are not built yet."},
    "bones": {
        "path": ("blender", "rigging", "bones"), "title": "Bones",
        "one": "bone", "fields": BONE_FIELDS,
        "intro": "A bone carries whole parts. Painted falloff across "
                 "one part is not built yet."},
    "shader": {
        "path": ("blender", "wiring", "shader"),
        "title": "Surface wiring", "one": "surface chain",
        "fields": SHADER_FIELDS,
        "intro": "The one chain built is grain driving shine, so a "
                 "surface is not evenly glossy."},
    "geometry": {
        "path": ("blender", "wiring", "geometry"),
        "title": "Geometry nodes", "one": "geometry group",
        "fields": GEOMETRY_FIELDS,
        "intro": "A group can make one part finer, or move and resize it."},
    "constraints": {
        "path": ("blender", "wiring", "constraints"),
        "title": "Rules", "one": "rule", "fields": CONSTRAINT_FIELDS,
        "intro": "A rule makes one thing follow, look at, or stay "
                 "inside a box."},
    "drivers": {
        "path": ("blender", "wiring", "drivers"), "title": "Drivers",
        "one": "driver", "fields": DRIVER_FIELDS,
        "intro": "A driver ties one number to another thing, times a "
                 "factor, plus an offset."},
    "uvs": {
        "path": ("blender", "uvs"), "title": "UVs", "one": "unwrap",
        "fields": UV_FIELDS,
        "intro": "Unwrapping lays a part flat for textures, smart by "
                 "angle or as cube sides."},
    "modifiers": {
        "path": ("blender", "modifiers"), "title": "Modifiers",
        "one": "modifier", "fields": MODIFIER_FIELDS,
        "intro": "One modifier on one part: finer, mirror, copies, "
                 "thickness, or wire frame."},
    "shape_keys": {
        "path": ("blender", "shape_keys"), "title": "Shape keys",
        "one": "shape key", "fields": SHAPE_KEY_FIELDS,
        "intro": "A shape key is a named second place for a whole "
                 "part, turned on part way or all the way."},
    "particles": {
        "path": ("blender", "particles"), "title": "Particles",
        "one": "particle system", "fields": PARTICLE_FIELDS,
        "intro": "Thrown pieces or hair on one part."},
    "rigid_bodies": {
        "path": ("blender", "rigid_bodies"), "title": "Physics",
        "one": "physics body", "fields": RIGID_FIELDS,
        "intro": "A part can fall and hit things, or stay put while "
                 "other things hit it."},
}

TIMELINE_FIELDS = (
    Field("fps", "Frames a second", "whole"),
    Field("frame_start", "First frame", "whole"),
    Field("frame_end", "Last frame", "whole"),
)

ROOM_FIELDS = (
    Field("exposure", "Exposure, stops", "number",
          hint="Plus is brighter. Minus is darker."),
    Field("default_sun", "Keep the plain sun", "yesno"),
)

WORLD_FIELDS = (
    Field("color", "Room color", "color"),
    Field("strength", "Room light strength", "number"),
)

FOG_FIELDS = (
    Field("color", "Fog color", "color"),
    Field("density", "Fog thickness", "number",
          hint="Small numbers. Try 0.01 first."),
)

COMPOSITING_FIELDS = (
    Field("denoise", "Clean the grain", "yesno"),
    Field("glare_threshold", "Glow on bright spots above", "number",
          hint="Blank means no glare. One is a plain start."),
)

COLOR_FIELDS = (
    Field("view_transform", "Color look", "combo_text", _choices(
        ("AgX", "AgX"), ("Khronos PBR Neutral", "Khronos PBR Neutral"),
        ("Filmic", "Filmic"), ("Standard", "Standard"),
        ("False Color", "False Color"), ("Raw", "Raw")),
        hint="The build says plainly if its Blender has no look by this name."),
    Field("look", "Contrast look", "combo_text", _choices(
        ("None", "None"),)),
    Field("gamma", "Gamma", "number"),
)


def part_ids(desc: dict) -> list[str]:
    """Every concrete part a setting may name, copies included."""
    return [str(p["id"]) for p in expand_parts(desc)
            if isinstance(p, dict) and p.get("id")]


def written_parts(desc: dict) -> list[dict]:
    return [p for p in desc.get("parts") or []
            if isinstance(p, dict) and p.get("id")]


def lamp_parts(desc: dict) -> list[dict]:
    """Written parts the build gives a bulb to."""
    return [p for p in written_parts(desc)
            if p.get("type") in ("lamp", "light", "lantern")]


def object_names(desc: dict) -> list[str]:
    """Everything animation, rules, and drivers may name.

    The same pool validation accepts: concrete parts, cameras with
    turntable views, the plain sun, written lights, and lamp bulbs.
    """
    names = list(part_ids(desc))
    for cam in domains.expand_cameras(desc.get("cameras")):
        if cam.get("name") and cam["name"] not in names:
            names.append(str(cam["name"]))
    lighting = desc.get("lighting") or {}
    for light in lighting.get("lights") or []:
        if isinstance(light, dict) and light.get("name") \
                and light["name"] not in names:
            names.append(str(light["name"]))
    for extra in ("Iso (auto)", "Sun"):
        if extra not in names:
            names.append(extra)
    for part in part_ids(desc):
        names.append(f"{part} light")
    return names


def bone_names(desc: dict) -> list[str]:
    bones = ((desc.get("blender") or {}).get("rigging") or {}).get("bones")
    return [str(b["name"]) for b in bones or []
            if isinstance(b, dict) and b.get("name")]


def block(desc: dict, path: tuple, create: bool = False):
    """The dict at path, or None. create makes the way there."""
    here = desc
    for key in path:
        if not isinstance(here, dict):
            return None
        if key not in here or not isinstance(here[key], dict):
            if not create:
                return None
            here[key] = {}
        here = here[key]
    return here


def collection(desc: dict, key: str, create: bool = False) -> list:
    path = COLLECTIONS[key]["path"]
    parent = block(desc, path[:-1], create=create) if len(path) > 1 else desc
    if parent is None:
        return []
    rows = parent.get(path[-1])
    if not isinstance(rows, list):
        if not create:
            return []
        rows = []
        parent[path[-1]] = rows
    return rows


def scene_center(desc: dict) -> list:
    from .viewer import scene_data

    center = scene_data(desc)["bounds"]["center"]
    return [round(float(v), 2) for v in center]


def _unique(name: str, taken) -> str:
    taken = {str(x) for x in taken}
    if name not in taken:
        return name
    number = 2
    while f"{name} {number}" in taken:
        number += 1
    return f"{name} {number}"


def new_item(desc: dict, key: str) -> dict:
    """A plain starting item the user then makes their own.

    Starting values exist only because the user pressed Add. They
    are written in the open, in the form, never hidden.
    """
    center = scene_center(desc)
    parts = part_ids(desc)
    part = parts[0] if parts else ""
    objects = object_names(desc)
    if key == "cameras":
        from .viewer import scene_data

        span = float(scene_data(desc)["bounds"]["span"]) or 100.0
        return {"name": _unique("Camera", [c.get("name") for c in
                                           collection(desc, key)
                                           if isinstance(c, dict)]),
                "position_cm": [center[0], round(center[1] - span * 2, 2),
                                round(center[2] + span * 0.5, 2)],
                "look_at_cm": list(center)}
    if key == "lights":
        return {"name": _unique("Light", objects), "type": "point",
                "position_cm": [center[0], center[1] - 150,
                                center[2] + 150], "energy": 30}
    if key == "tracks":
        anim = block(desc, ("blender", "animation")) or {}
        first = anim.get("frame_start", 1)
        last = anim.get("frame_end", 48)
        return {"object": part, "channel": "rotation",
                "keys": [{"frame": first, "value": [0, 0, 0]},
                         {"frame": last, "value": [0, 0, 0]}]}
    if key == "bones":
        return {"name": _unique("bone", bone_names(desc)),
                "head_cm": [center[0], center[1], 0],
                "tail_cm": list(center), "parts": []}
    if key == "shader":
        return {"part": part, "scale": 6, "detail": 3,
                "roughness": [0.25, 0.85]}
    if key == "geometry":
        return {"part": part, "operation": "subdivide", "levels": 1}
    if key == "constraints":
        return {"object": part, "type": "limit_location"}
    if key == "drivers":
        source = next((x for x in objects if x != part), part)
        return {"object": part, "property": "location", "axis": "z",
                "source": source, "source_axis": "z", "factor": 1}
    if key == "uvs":
        return {"part": part, "method": "smart"}
    if key == "modifiers":
        return {"part": part, "type": "subdivision", "levels": 1}
    if key == "shape_keys":
        return {"part": part, "name": "shape", "offset_cm": [0, 0, 0],
                "value": 0}
    if key == "particles":
        return {"part": part, "type": "emitter", "count": 40}
    if key == "rigid_bodies":
        return {"part": part, "kind": "active"}
    raise KeyError(key)


def item_label(key: str, item: dict, index: int) -> str:
    if not isinstance(item, dict):
        return f"Item {index + 1}"
    name = item.get("name")
    if key in ("cameras", "lights", "bones") and name:
        return str(name)
    if key == "tracks":
        word = {"location": "place", "rotation": "turn",
                "scale": "size"}.get(item.get("channel"), "movement")
        return f"{item.get('object', '?')} {word}"
    if key == "constraints":
        return str(name or f"{item.get('object', '?')} rule")
    if key == "drivers":
        return f"{item.get('object', '?')} driven by {item.get('source', '?')}"
    if key == "shape_keys":
        return f"{item.get('part', '?')}: {name or 'shape'}"
    if key == "modifiers":
        return str(name or f"{item.get('part', '?')} {item.get('type', '')}").strip()
    if item.get("part"):
        return str(name or item["part"])
    return f"Item {index + 1}"


def stroke_label(stroke: dict, index: int) -> str:
    tool = str(stroke.get("tool") or "brush")
    return f"{index + 1}. {tool.capitalize()}"


# Validation speaks in file paths. The window speaks in the names
# on its tabs, so paths are turned back into those names here.
_PATH_WORDS = (
    ("blender.animation.tracks", "Movement"),
    ("blender.rigging.bones", "Bone"),
    ("blender.wiring.shader", "Surface chain"),
    ("blender.wiring.geometry", "Geometry group"),
    ("blender.wiring.constraints", "Rule"),
    ("blender.wiring.drivers", "Driver"),
    ("blender.shape_keys", "Shape key"),
    ("blender.rigid_bodies", "Physics body"),
    ("blender.modifiers", "Modifier"),
    ("blender.particles", "Particle system"),
    ("blender.uvs", "Unwrap"),
    ("blender.animation", "Timeline"),
    ("blender.rigging", "Bones"),
    ("blender.wiring", "Wiring"),
    ("blender.compositing", "Finish"),
    ("blender.color_management", "Color"),
    ("lighting.lights", "Light"),
    ("lighting.glow", "Lamp settings"),
    ("lighting.world", "Room"),
    ("lighting.fog", "Fog"),
    ("lighting", "Lighting"),
    ("cameras", "Camera"),
    ("parts", "Part"),
    ("blender", "Blender settings"),
)

_FIELD_WORDS = {}
for _fields in (CAMERA_FIELDS, LIGHT_FIELDS, LAMP_FIELDS, TRACK_FIELDS,
                BONE_FIELDS, SHADER_FIELDS, GEOMETRY_FIELDS,
                CONSTRAINT_FIELDS, DRIVER_FIELDS, UV_FIELDS,
                MODIFIER_FIELDS, SHAPE_KEY_FIELDS, PARTICLE_FIELDS,
                RIGID_FIELDS, STROKE_FIELDS, TIMELINE_FIELDS, ROOM_FIELDS,
                WORLD_FIELDS, FOG_FIELDS, COMPOSITING_FIELDS, COLOR_FIELDS):
    for _field in _fields:
        _FIELD_WORDS.setdefault(_field.key, _field.label)
_FIELD_WORDS.update({
    "sculpt_resolution": "Clay fineness", "sculpt": "brush stroke",
    "exposure": "Exposure", "density": "Fog thickness",
    "strength": "Strength", "gamma": "Gamma", "light": "lamp settings",
})


def plain_problem(text: str) -> str:
    """One validation line in the window's own words."""
    out = str(text)
    for path, word in _PATH_WORDS:
        out = re.sub(re.escape(path) + r"\[(\d+)\]",
                     lambda m, w=word: f"{w} {int(m.group(1)) + 1}", out)
        out = out.replace(path, word)
    out = re.sub(r"sculpt\[(\d+)\]",
                 lambda m: f"brush stroke {int(m.group(1)) + 1}", out)
    for key in sorted(_FIELD_WORDS, key=len, reverse=True):
        out = re.sub(r"(?<=[.\s])" + re.escape(key) + r"(?=[\s.,:])",
                     _FIELD_WORDS[key], out)
        out = out.replace(f".{key} ", f", {_FIELD_WORDS[key]} ")
        out = out.replace(f".{key}", f", {_FIELD_WORDS[key]}")
    out = out.replace("[x, y, z] numbers", "three numbers, X Y and Z")
    out = out.replace("must be an object", "is not in a form the build can read")
    out = out.replace("must be a list of objects",
                      "is not a list the build can read")
    return out


def copy_of(desc: dict) -> dict:
    return copy.deepcopy(desc)
