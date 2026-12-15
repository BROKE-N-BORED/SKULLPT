"""Every Blender setting domain SKULLPT can drive, one lead each.

One main coordinator runs a job. Under it there is a coordinator
(lead) for every Blender domain in COORDINATORS below, and each lead
makes only the real workers a job needs: one per camera, per light,
per bone, per animation channel, per node chain, per place. A domain
with no settings in the Description File gets no worker and no arrow;
it still has its lead in the registry, ready for any job that does
carry that work.

The Description File settings this module owns:

- ``cameras`` (existing list, richer): ``lens_mm``, ``clip_start_cm``,
  ``clip_end_cm``, ``shift_x``, ``shift_y``, ``focus_distance_cm`` or
  ``focus_target_cm``, ``aperture_fstop``, and ``turntable_views``
  (the written camera plus evenly spaced views around its target).
- ``lighting``: ``exposure`` (stops), ``default_sun``, ``world``
  ``{color, strength}``, ``fog`` ``{color, density}``, ``glow``
  (false, or ``{energy, color, shadow}`` for lamp parts), and
  ``lights``: ``[{name, role, type, position_cm, target_cm or
  rotation_deg, energy, color, shadow, size_cm, size_y_cm,
  angle_deg, blend}]`` with type sun, point, spot, or area and any
  plain role word (key, fill, rim, practical, and so on). A lamp
  part may carry its own ``light`` block (or false) to override the
  glow defaults. No lighting block means the old scene: the sun,
  and one point light per lamp part, at a lamp energy that no
  longer blows the render out.
- ``blender``: ``animation`` (timeline plus keyframed channels),
  ``rigging`` (an armature of named bones with part weights),
  ``wiring`` (shader node chains, geometry node groups, Blender
  constraints, drivers), ``uvs``, ``modifiers``, ``shape_keys``,
  ``particles``, ``rigid_bodies``, ``compositing`` and
  ``color_management``.

Post-assembly domains (a bone, a keyframe, a driver) cannot be
appended like objects, so they use the clay pattern: each duplicate
worker loads the assembled scene in its own Blender process, applies
only its own slice, reads the result back out of Blender, and writes
that measured record as its artifact. One deterministic apply worker
then applies every artifact in plan order, so two processes never
write one scene and the swarm matches a sequential build, which
applies the same items with the same functions in the same order.

Honest limits: these are real basic operations, not the whole of
Blender. Animation is object channels (no pose-bone tracks yet),
weights are whole parts to bones (no painted falloff), shader
wiring is a noise-to-roughness chain, geometry nodes subdivide or
transform, and compositing is glare and denoise. The Character
Studio human keeps its own MPFB rig.
"""
from __future__ import annotations

import copy
import math
import re

_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
LIGHT_TYPES = ("sun", "point", "spot", "area")
# The lamp energy old jobs now get. 60 W a hand above a lamp blew
# Cycles renders out; 8 W reads as a lamp next to the 2.2 sun.
GLOW_ENERGY = 8.0
SUN_ENERGY = 2.2

# The coordinator registry: one lead per Blender domain SKULLPT can
# drive, what real backend work it owns, and how its workers split.
# Every lead can make more workers; none has a fixed count.
COORDINATORS = (
    {"key": "form", "label": "Modeling and form",
     "work": "part shape, size, position, profiles and paths",
     "workers": "one per nearby place, by part stage"},
    {"key": "detail", "label": "Detail", "work": "detail parts",
     "workers": "one per nearby place"},
    {"key": "effects", "label": "Effects", "work": "effects parts",
     "workers": "one per nearby place"},
    {"key": "presentation", "label": "Presentation",
     "work": "display base", "workers": "one per nearby place"},
    {"key": "sculpt", "label": "Sculpting",
     "work": "clay pull, push, carve, crease, smooth, detail",
     "workers": "one per tool and place, then a merge"},
    {"key": "bevel", "label": "Bevel and edges",
     "work": "bevel modifiers and edge softening",
     "workers": "one per place with bevel work"},
    {"key": "modifiers", "label": "Modifiers",
     "work": "subdivision, mirror, array, solidify, wireframe",
     "workers": "one per modifier"},
    {"key": "cuts", "label": "Cuts and booleans",
     "work": "subtract cutters", "workers": "one per place"},
    {"key": "uvs", "label": "UVs", "work": "smart or cube unwrap",
     "workers": "one per part"},
    {"key": "color", "label": "Color",
     "work": "colour, metallic, roughness, glass, glow emission",
     "workers": "one per place"},
    {"key": "materials", "label": "Materials",
     "work": "material recipes and their shader nodes",
     "workers": "one per place"},
    {"key": "textures", "label": "Textures and surface",
     "work": "procedural textures", "workers": "one per place"},
    {"key": "wiring", "label": "Shader wiring",
     "work": "written shader node chains",
     "workers": "one per chain"},
    {"key": "geometry-nodes", "label": "Geometry nodes",
     "work": "geometry node groups", "workers": "one per group"},
    {"key": "lighting", "label": "Lighting",
     "work": "sun, key, fill, rim, practicals, world, fog, exposure",
     "workers": "one per light, plus environment when written"},
    {"key": "camera", "label": "Cameras",
     "work": "position, target, lens, focus, clip, shift, turntable",
     "workers": "one per camera or view"},
    {"key": "animation", "label": "Animation",
     "work": "timeline and keyframed channels",
     "workers": "one per object channel"},
    {"key": "rigging", "label": "Rigging",
     "work": "armature bones and part weights",
     "workers": "one per bone"},
    {"key": "constraints", "label": "Constraints",
     "work": "Blender object constraints",
     "workers": "one per constraint"},
    {"key": "drivers", "label": "Drivers", "work": "driven channels",
     "workers": "one per driver"},
    {"key": "shape-keys", "label": "Shape keys",
     "work": "named shape keys", "workers": "one per key"},
    {"key": "physics", "label": "Physics and simulation",
     "work": "part mass and rigid bodies",
     "workers": "one per rigid body, plus the mass check"},
    {"key": "particles", "label": "Particles",
     "work": "emitter and hair systems", "workers": "one per system"},
    {"key": "compositing", "label": "Compositing",
     "work": "glare and denoise nodes", "workers": "one per effect"},
    {"key": "color-management", "label": "Color management",
     "work": "view transform, look, gamma",
     "workers": "one when written"},
    {"key": "mesh", "label": "Imported mesh",
     "work": "the real mesh file", "workers": "one when present"},
    {"key": "collision", "label": "Collision",
     "work": "game collision boxes", "workers": "one per scene"},
    {"key": "assembly", "label": "Assembly",
     "work": "merging worker scenes and applying scene settings",
     "workers": "one merge, one apply when needed"},
    {"key": "measure", "label": "Measure", "work": "mesh stats",
     "workers": "one per scene"},
    {"key": "lod", "label": "LOD", "work": "LOD exports",
     "workers": "one per level"},
    {"key": "model-export", "label": "Model export",
     "work": "the model GLB", "workers": "one per scene"},
    {"key": "render", "label": "Rendering and output",
     "work": "engine, resolution, samples, denoise, PNG output",
     "workers": "one per camera"},
    {"key": "checks", "label": "Machine checks",
     "work": "constraints, budget and output checks",
     "workers": "one per stage"},
    {"key": "game-ready", "label": "Game-ready gate",
     "work": "the game-ready gate", "workers": "one when on"},
    {"key": "critic", "label": "Critic", "work": "the critic read",
     "workers": "one per stage"},
    {"key": "library", "label": "Library", "work": "Library filing",
     "workers": "the host lane"},
)

# Deterministic apply order for post-assembly work. The same order
# runs in a sequential build and in the swarm apply worker.
APPLY_ORDER = ("uvs", "modifiers", "geometry-nodes", "shape-keys",
               "rigging", "wiring", "constraints", "drivers",
               "particles", "physics", "animation", "lighting",
               "color-management", "compositing")


def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _vec3(value) -> bool:
    return (isinstance(value, list) and len(value) == 3
            and all(_num(v) for v in value))


def _slug(name: str) -> str:
    keep = [c.lower() if c.isalnum() else "-" for c in str(name)]
    return "-".join(p for p in "".join(keep).split("-") if p) or "item"


def _part_ids(desc: dict) -> list[str]:
    try:
        from .expand import expand_parts
        return [str(p.get("id")) for p in expand_parts(desc)
                if isinstance(p, dict) and p.get("id")]
    except Exception:
        return [str(p["id"]) for p in desc.get("parts") or []
                if isinstance(p, dict) and p.get("id")]


def expand_cameras(cameras) -> list[dict]:
    """Written cameras, plus turntable views around each target.

    ``turntable_views: 4`` keeps the written camera and adds the
    other three evenly spaced views at the same height and distance,
    with the same lens, focus, clip and shift. No view is invented
    for a camera that does not ask for a turntable.
    """
    out = []
    for cam in cameras or []:
        if not isinstance(cam, dict):
            continue
        views = cam.get("turntable_views")
        base = {k: copy.deepcopy(v) for k, v in cam.items()
                if k != "turntable_views"}
        out.append(base)
        if not isinstance(views, int) or isinstance(views, bool) \
                or views < 2 or not _vec3(cam.get("position_cm")) \
                or not _vec3(cam.get("look_at_cm")):
            continue
        pos, at = cam["position_cm"], cam["look_at_cm"]
        dx, dy = pos[0] - at[0], pos[1] - at[1]
        for step in range(1, views):
            angle = 2 * math.pi * step / views
            cos, sin = math.cos(angle), math.sin(angle)
            view = copy.deepcopy(base)
            view["name"] = f"{cam.get('name')} turntable {step + 1}"
            view["position_cm"] = [at[0] + dx * cos - dy * sin,
                                   at[1] + dx * sin + dy * cos,
                                   pos[2]]
            view.pop("focus_target_cm", None)
            if "focus_distance_cm" not in view \
                    and _vec3(cam.get("focus_target_cm")):
                view["focus_target_cm"] = list(at)
            out.append(view)
    return out


def resolved_lights(desc: dict, parts: list[dict]) -> list[dict]:
    """Every real light in the scene, in plan order.

    The written lights when the author took control, the old sun
    when they did not (or asked for it), then one point light per
    lamp part that still wants one. Lamp energy, colour and shadow
    come from the part's own ``light`` block, then ``lighting.glow``,
    then the no-blowout defaults.
    """
    lighting = desc.get("lighting") if isinstance(
        desc.get("lighting"), dict) else {}
    written = [dict(x) for x in lighting.get("lights") or []
               if isinstance(x, dict) and x.get("name")]
    lights = []
    want_sun = lighting.get("default_sun")
    if want_sun is True or (want_sun is not False and not written):
        lights.append({
            "name": "Sun", "role": "sun", "type": "sun",
            "position_cm": [0, 0, 0],
            "rotation_deg": [50, 10, -35], "energy": SUN_ENERGY})
    lights.extend(written)
    glow = lighting.get("glow")
    if glow is not False:
        glow = glow if isinstance(glow, dict) else {}
        for part in parts:
            if not part.get("glow") or part.get("light") is False:
                continue
            own = part.get("light") if isinstance(
                part.get("light"), dict) else {}
            mn, sz = part["min"], part["size"]
            light = {
                "name": part["id"] + " light", "role": "practical",
                "type": "point", "source_part": part["id"],
                "position_cm": [mn[0] + sz[0] / 2, mn[1] + sz[1] / 2,
                                mn[2] + sz[2] + 15],
                "energy": own.get("energy", glow.get("energy",
                                                     GLOW_ENERGY)),
            }
            for key in ("color", "shadow", "size_cm", "role"):
                if key in own:
                    light[key] = own[key]
                elif key in glow:
                    light[key] = glow[key]
            light.setdefault("color", "#ffbf73")
            lights.append(light)
    return lights


def environment(desc: dict) -> dict | None:
    lighting = desc.get("lighting") if isinstance(
        desc.get("lighting"), dict) else {}
    env = {k: copy.deepcopy(lighting[k])
           for k in ("exposure", "world", "fog") if k in lighting}
    return env or None


def _centers(parts, cameras, lights) -> dict:
    places = {}
    for part in parts:
        places[part["id"]] = [part["min"][i] + part["size"][i] / 2
                              for i in range(3)]
    for cam in cameras:
        places[cam["name"]] = list(cam["position_cm"])
    for light in lights:
        if _vec3(light.get("position_cm")):
            places[light["name"]] = list(light["position_cm"])
    return places


def scene_work(desc: dict, parts: list[dict], cameras: list[dict],
               lights: list[dict]) -> list[dict]:
    """The post-assembly work items, one per real worker.

    Each item is one bone, one channel, one node chain, one system:
    the duplicate a lead makes for that place. Items whose objects
    are not in this scene (a statue stage that filtered the part
    out) are left out by the stage filter before this runs.
    """
    block = desc.get("blender") if isinstance(
        desc.get("blender"), dict) else {}
    places = _centers(parts, cameras, lights)
    part_ids = {p["id"] for p in parts}
    items: list[dict] = []

    def add(domain, kind, label, data, place=None, part_id=None):
        index = sum(1 for x in items if x["domain"] == domain)
        items.append({
            "key": f"{domain}:{index}:{_slug(label)}",
            "domain": domain, "kind": kind, "label": label,
            "index": index, "location_cm": place,
            "part_id": part_id if part_id in part_ids else None,
            "data": copy.deepcopy(data)})

    def at(name):
        return places.get(name)

    for spec in block.get("uvs") or []:
        add("uvs", "uv", f"Unwrap {spec['part']}", spec,
            at(spec["part"]), spec["part"])
    for spec in block.get("modifiers") or []:
        add("modifiers", "modifier",
            f"{spec['type']} modifier on {spec['part']}", spec,
            at(spec["part"]), spec["part"])
    wiring = block.get("wiring") or {}
    for spec in wiring.get("geometry") or []:
        add("geometry-nodes", "geometry_nodes",
            f"Geometry nodes on {spec['part']}", spec,
            at(spec["part"]), spec["part"])
    for spec in block.get("shape_keys") or []:
        add("shape-keys", "shape_key",
            f"Shape key {spec['name']} on {spec['part']}", spec,
            at(spec["part"]), spec["part"])
    rig = block.get("rigging") or {}
    for bone in rig.get("bones") or []:
        data = dict(bone)
        data["armature"] = rig.get("name", "Rig")
        add("rigging", "bone", f"Bone {bone['name']}", data,
            list(bone["head_cm"]),
            (bone.get("parts") or [None])[0])
    for spec in wiring.get("shader") or []:
        add("wiring", "shader", f"Shader wiring on {spec['part']}",
            spec, at(spec["part"]), spec["part"])
    for spec in wiring.get("constraints") or []:
        add("constraints", "constraint",
            f"{spec['type']} constraint on {spec['object']}", spec,
            at(spec["object"]), spec["object"])
    for spec in wiring.get("drivers") or []:
        add("drivers", "driver",
            f"Driver on {spec['object']} {spec.get('property', 'location')}",
            spec, at(spec["object"]), spec["object"])
    for spec in block.get("particles") or []:
        add("particles", "particles",
            f"Particles on {spec['part']}", spec,
            at(spec["part"]), spec["part"])
    for spec in block.get("rigid_bodies") or []:
        add("physics", "rigid_body",
            f"Rigid body {spec['part']}", spec,
            at(spec["part"]), spec["part"])
    anim = block.get("animation") or {}
    timeline = {k: anim[k] for k in ("fps", "frame_start", "frame_end")
                if k in anim}
    if timeline:
        add("animation", "timeline", "Set the timeline", timeline)
    for spec in anim.get("tracks") or []:
        add("animation", "track",
            f"Animate {spec['object']} {spec['channel']}", spec,
            at(spec["object"]), spec["object"])
    env = environment(desc)
    if env:
        add("lighting", "environment",
            "World, fog and exposure", env)
    if block.get("color_management"):
        add("color-management", "color_management",
            "Color management", block["color_management"])
    comp = block.get("compositing") or {}
    if comp.get("denoise"):
        add("compositing", "denoise", "Compositing denoise", comp)
    if comp.get("glare_threshold") is not None:
        add("compositing", "glare", "Compositing glare", comp)
    items.sort(key=lambda x: (APPLY_ORDER.index(x["domain"]),
                              x["index"]))
    return items


def filter_stage(desc: dict, clay: bool = False) -> None:
    """Keep only the scene settings this stage can really build.

    Lighting always rides along. Work naming a part, camera or
    light that this stage filtered out is dropped for this stage
    only, and clay stages drop shader wiring with the real
    materials it would have wired.
    """
    block = desc.get("blender")
    if not isinstance(block, dict):
        return
    parts = set(_part_ids(desc))
    names = parts | {c.get("name") for c in expand_cameras(
        desc.get("cameras"))} | {"Iso (auto)", "Sun"}
    lighting = desc.get("lighting") or {}
    names |= {x.get("name") for x in lighting.get("lights") or []
              if isinstance(x, dict)}
    names |= {f"{p} light" for p in parts}
    for key in ("uvs", "modifiers", "shape_keys", "particles",
                "rigid_bodies"):
        if isinstance(block.get(key), list):
            block[key] = [x for x in block[key]
                          if isinstance(x, dict)
                          and x.get("part") in parts]
    wiring = block.get("wiring")
    if isinstance(wiring, dict):
        wiring["shader"] = [] if clay else [
            x for x in wiring.get("shader") or []
            if x.get("part") in parts]
        wiring["geometry"] = [x for x in wiring.get("geometry") or []
                              if x.get("part") in parts]
        wiring["constraints"] = [
            x for x in wiring.get("constraints") or []
            if x.get("object") in names
            and (x.get("target") is None or x.get("target") in names)]
        wiring["drivers"] = [
            x for x in wiring.get("drivers") or []
            if x.get("object") in names and x.get("source") in names]
    rig = block.get("rigging")
    if isinstance(rig, dict):
        bones = []
        for bone in rig.get("bones") or []:
            bone = dict(bone)
            bone["parts"] = [p for p in bone.get("parts") or []
                             if p in parts]
            bones.append(bone)
        rig["bones"] = bones
    anim = block.get("animation")
    if isinstance(anim, dict) and isinstance(anim.get("tracks"), list):
        anim["tracks"] = [x for x in anim["tracks"]
                          if x.get("object") in names]


def summary_lines(desc: dict) -> list[str]:
    lines = []
    lighting = desc.get("lighting")
    if isinstance(lighting, dict) and lighting:
        bits = []
        if lighting.get("lights"):
            bits.append(", ".join(
                f"{x.get('name')} ({x.get('role', x.get('type', 'light'))})"
                for x in lighting["lights"] if isinstance(x, dict)))
        for key in ("exposure", "world", "fog"):
            if key in lighting:
                bits.append(f"{key}={lighting[key]}")
        lines.append("Lighting: " + ("; ".join(bits) or "written settings"))
    block = desc.get("blender")
    if isinstance(block, dict) and block:
        names = []
        for key, word in (("animation", "animation"),
                          ("rigging", "rigging"), ("wiring", "wiring"),
                          ("uvs", "UVs"), ("modifiers", "modifiers"),
                          ("shape_keys", "shape keys"),
                          ("particles", "particles"),
                          ("rigid_bodies", "rigid bodies"),
                          ("compositing", "compositing"),
                          ("color_management", "color management")):
            if block.get(key):
                names.append(word)
        if names:
            lines.append("Blender settings: " + ", ".join(names))
    return lines


# ---------------------------------------------------------------- validation

def validate_scene(desc: dict) -> list[str]:
    problems: list[str] = []
    parts = set(_part_ids(desc))
    cameras = expand_cameras(desc.get("cameras"))
    names = parts | {c.get("name") for c in cameras} | {"Iso (auto)"}

    def bad(text):
        problems.append(text)

    seen_cams = set()
    for i, cam in enumerate(desc.get("cameras") or []):
        if not isinstance(cam, dict):
            continue
        at = f"cameras[{i}]"
        if cam.get("name") in seen_cams:
            bad(f"{at} duplicate camera name {cam.get('name')!r}")
        seen_cams.add(cam.get("name"))
        for key in ("lens_mm", "clip_start_cm", "clip_end_cm",
                    "focus_distance_cm", "aperture_fstop"):
            if key in cam and (not _num(cam[key]) or cam[key] <= 0):
                bad(f"{at}.{key} must be a positive number")
        for key in ("shift_x", "shift_y"):
            if key in cam and not _num(cam[key]):
                bad(f"{at}.{key} must be a number")
        if "focus_target_cm" in cam and not _vec3(cam["focus_target_cm"]):
            bad(f"{at}.focus_target_cm must be [x, y, z] numbers")
        if _num(cam.get("clip_start_cm")) and _num(cam.get("clip_end_cm")) \
                and cam["clip_end_cm"] <= cam["clip_start_cm"]:
            bad(f"{at}.clip_end_cm must be past clip_start_cm")
        views = cam.get("turntable_views")
        if views is not None and (not isinstance(views, int)
                                  or isinstance(views, bool)
                                  or views < 2):
            bad(f"{at}.turntable_views must be a whole number of 2 or more")

    def light_block(spec, at, full=True):
        if not isinstance(spec, dict):
            bad(f"{at} must be an object")
            return
        if "energy" in spec and (not _num(spec["energy"])
                                 or spec["energy"] < 0):
            bad(f"{at}.energy must be a non-negative number")
        if "color" in spec and not (isinstance(spec["color"], str)
                                    and _HEX.match(spec["color"])):
            bad(f"{at}.color must be a #RRGGBB hex color")
        if "shadow" in spec and not isinstance(spec["shadow"], bool):
            bad(f"{at}.shadow must be true or false")
        for key in ("size_cm", "size_y_cm", "angle_deg"):
            if key in spec and (not _num(spec[key]) or spec[key] <= 0):
                bad(f"{at}.{key} must be a positive number")
        if "blend" in spec and (not _num(spec["blend"])
                                or not 0 <= spec["blend"] <= 1):
            bad(f"{at}.blend must be from 0 to 1")
        if not full:
            return
        if not isinstance(spec.get("name"), str) \
                or not spec["name"].strip():
            bad(f"{at} needs a non-empty 'name'")
        if spec.get("type", "point") not in LIGHT_TYPES:
            bad(f"{at}.type must be one of {LIGHT_TYPES}")
        if spec.get("type", "point") != "sun" \
                and not _vec3(spec.get("position_cm")):
            bad(f"{at}.position_cm must be [x, y, z] numbers")
        for key in ("position_cm", "target_cm", "rotation_deg"):
            if key in spec and not _vec3(spec[key]):
                bad(f"{at}.{key} must be [x, y, z] numbers")

    for i, part in enumerate(desc.get("parts") or []):
        if isinstance(part, dict) and part.get("light") is not None \
                and part["light"] is not False:
            light_block(part["light"], f"parts[{i}].light", full=False)

    lighting = desc.get("lighting")
    if lighting is not None:
        if not isinstance(lighting, dict):
            bad("lighting must be an object")
            lighting = {}
        if "exposure" in lighting and not _num(lighting["exposure"]):
            bad("lighting.exposure must be a number of stops")
        if "default_sun" in lighting and not isinstance(
                lighting["default_sun"], bool):
            bad("lighting.default_sun must be true or false")
        for key, fields in (("world", ("strength",)),
                            ("fog", ("density",))):
            spec = lighting.get(key)
            if spec is None:
                continue
            if not isinstance(spec, dict):
                bad(f"lighting.{key} must be an object")
                continue
            if "color" in spec and not _HEX.match(str(spec["color"])):
                bad(f"lighting.{key}.color must be a #RRGGBB hex color")
            for field in fields:
                if field in spec and (not _num(spec[field])
                                      or spec[field] < 0):
                    bad(f"lighting.{key}.{field} must be non-negative")
        if lighting.get("glow") is not None \
                and lighting["glow"] is not False:
            light_block(lighting["glow"], "lighting.glow", full=False)
        lights = lighting.get("lights")
        if lights is not None and not isinstance(lights, list):
            bad("lighting.lights must be a list")
        seen = set()
        for i, spec in enumerate(lights or []):
            light_block(spec, f"lighting.lights[{i}]")
            if isinstance(spec, dict):
                if spec.get("name") in seen or spec.get("name") in parts:
                    bad(f"lighting.lights[{i}] name {spec.get('name')!r} "
                        "is already used in this scene")
                seen.add(spec.get("name"))
                names.add(spec.get("name"))
    names.add("Sun")
    names |= {f"{p} light" for p in parts}

    block = desc.get("blender")
    if block is None:
        return problems
    if not isinstance(block, dict):
        return problems + ["blender must be an object"]

    def ref(spec, key, at, pool=None, required=True):
        value = spec.get(key)
        if value is None and not required:
            return
        if value not in (pool if pool is not None else names):
            bad(f"{at}.{key} names {value!r}, which is not in this scene")

    def listing(value, at):
        if value is None:
            return []
        if not isinstance(value, list) or not all(
                isinstance(x, dict) for x in value):
            bad(f"{at} must be a list of objects")
            return []
        return value

    for i, spec in enumerate(listing(block.get("uvs"), "blender.uvs")):
        ref(spec, "part", f"blender.uvs[{i}]", parts)
        if spec.get("method", "smart") not in ("smart", "cube"):
            bad(f"blender.uvs[{i}].method must be 'smart' or 'cube'")
    for i, spec in enumerate(listing(block.get("modifiers"),
                                     "blender.modifiers")):
        at = f"blender.modifiers[{i}]"
        ref(spec, "part", at, parts)
        kind = spec.get("type")
        if kind not in ("subdivision", "mirror", "array", "solidify",
                        "wireframe"):
            bad(f"{at}.type must be subdivision, mirror, array, "
                "solidify or wireframe")
        if kind == "mirror" and spec.get("axis", "x") not in ("x", "y", "z"):
            bad(f"{at}.axis must be 'x', 'y' or 'z'")
        if kind == "array" and (not isinstance(spec.get("count"), int)
                                or spec["count"] < 2
                                or not _vec3(spec.get("offset_cm"))):
            bad(f"{at} array needs count of 2 or more and offset_cm")
        if kind in ("solidify", "wireframe") and (
                not _num(spec.get("thickness_cm"))
                or spec["thickness_cm"] <= 0):
            bad(f"{at}.thickness_cm must be a positive number")
    for i, spec in enumerate(listing(block.get("shape_keys"),
                                     "blender.shape_keys")):
        at = f"blender.shape_keys[{i}]"
        ref(spec, "part", at, parts)
        if not spec.get("name") or not _vec3(spec.get("offset_cm")):
            bad(f"{at} needs a name and offset_cm [x, y, z]")
    for i, spec in enumerate(listing(block.get("particles"),
                                     "blender.particles")):
        at = f"blender.particles[{i}]"
        ref(spec, "part", at, parts)
        if not isinstance(spec.get("count"), int) or spec["count"] < 1:
            bad(f"{at}.count must be a whole number of 1 or more")
        if spec.get("type", "emitter") not in ("emitter", "hair"):
            bad(f"{at}.type must be 'emitter' or 'hair'")
    for i, spec in enumerate(listing(block.get("rigid_bodies"),
                                     "blender.rigid_bodies")):
        at = f"blender.rigid_bodies[{i}]"
        ref(spec, "part", at, parts)
        if spec.get("kind", "active") not in ("active", "passive"):
            bad(f"{at}.kind must be 'active' or 'passive'")
        if "mass_kg" in spec and (not _num(spec["mass_kg"])
                                  or spec["mass_kg"] <= 0):
            bad(f"{at}.mass_kg must be a positive number")
    rig = block.get("rigging")
    if rig is not None:
        if not isinstance(rig, dict):
            bad("blender.rigging must be an object")
        else:
            bones = listing(rig.get("bones"), "blender.rigging.bones")
            bone_names = {b.get("name") for b in bones}
            for i, bone in enumerate(bones):
                at = f"blender.rigging.bones[{i}]"
                if not bone.get("name") or not _vec3(bone.get("head_cm")) \
                        or not _vec3(bone.get("tail_cm")):
                    bad(f"{at} needs a name, head_cm and tail_cm")
                elif bone["head_cm"] == bone["tail_cm"]:
                    bad(f"{at} head and tail cannot be the same point")
                if bone.get("parent") is not None \
                        and bone["parent"] not in bone_names:
                    bad(f"{at}.parent names no bone in this rig")
                for part in bone.get("parts") or []:
                    if part not in parts:
                        bad(f"{at}.parts names {part!r}, not a part here")
    wiring = block.get("wiring") or {}
    if not isinstance(wiring, dict):
        bad("blender.wiring must be an object")
        wiring = {}
    for i, spec in enumerate(listing(wiring.get("shader"),
                                     "blender.wiring.shader")):
        ref(spec, "part", f"blender.wiring.shader[{i}]", parts)
    for i, spec in enumerate(listing(wiring.get("geometry"),
                                     "blender.wiring.geometry")):
        at = f"blender.wiring.geometry[{i}]"
        ref(spec, "part", at, parts)
        if spec.get("operation", "subdivide") not in (
                "subdivide", "transform"):
            bad(f"{at}.operation must be 'subdivide' or 'transform'")
    for i, spec in enumerate(listing(wiring.get("constraints"),
                                     "blender.wiring.constraints")):
        at = f"blender.wiring.constraints[{i}]"
        ref(spec, "object", at)
        if spec.get("type") not in ("copy_location", "copy_rotation",
                                    "track_to", "limit_location"):
            bad(f"{at}.type must be copy_location, copy_rotation, "
                "track_to or limit_location")
        elif spec["type"] != "limit_location":
            ref(spec, "target", at)
    for i, spec in enumerate(listing(wiring.get("drivers"),
                                     "blender.wiring.drivers")):
        at = f"blender.wiring.drivers[{i}]"
        ref(spec, "object", at)
        ref(spec, "source", at)
        if spec.get("property", "location") not in ("location", "scale"):
            bad(f"{at}.property must be 'location' or 'scale'")
        for key in ("axis", "source_axis"):
            if spec.get(key, "z") not in ("x", "y", "z"):
                bad(f"{at}.{key} must be 'x', 'y' or 'z'")
    anim = block.get("animation")
    if anim is not None:
        if not isinstance(anim, dict):
            bad("blender.animation must be an object")
        else:
            for key in ("fps", "frame_start", "frame_end"):
                if key in anim and (not isinstance(anim[key], int)
                                    or isinstance(anim[key], bool)):
                    bad(f"blender.animation.{key} must be a whole number")
            for i, spec in enumerate(listing(
                    anim.get("tracks"), "blender.animation.tracks")):
                at = f"blender.animation.tracks[{i}]"
                ref(spec, "object", at)
                if spec.get("channel") not in ("location", "rotation",
                                               "scale"):
                    bad(f"{at}.channel must be location, rotation or scale")
                keys = spec.get("keys")
                if not isinstance(keys, list) or len(keys) < 2 or not all(
                        isinstance(k, dict)
                        and isinstance(k.get("frame"), int)
                        and _vec3(k.get("value")) for k in keys):
                    bad(f"{at}.keys needs 2 or more "
                        "{frame, value [x, y, z]} keys")
    comp = block.get("compositing")
    if comp is not None and not isinstance(comp, dict):
        bad("blender.compositing must be an object")
    color = block.get("color_management")
    if color is not None:
        if not isinstance(color, dict):
            bad("blender.color_management must be an object")
        elif "gamma" in color and (not _num(color["gamma"])
                                   or color["gamma"] <= 0):
            bad("blender.color_management.gamma must be positive")
    return problems


# The Blender side of the same settings. This source is embedded in
# the generated build script, so a sequential build, a duplicate
# worker, and the apply worker all run these exact functions.
BLENDER_SOURCE = r'''
def _ds_rgb(value):
    n = int(str(value).lstrip("#"), 16)
    return ((n >> 16 & 255) / 255.0, (n >> 8 & 255) / 255.0,
            (n & 255) / 255.0)

def _ds_m(cm):
    return tuple(float(v) / 100.0 for v in cm)

def _ds_obj(name):
    obj = scene.objects.get(str(name))
    if obj is None:
        raise RuntimeError("scene settings name an object that is "
                           "not in the built scene: " + str(name))
    return obj

def _ds_active(obj):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj

def _apply_light(spec):
    kind = str(spec.get("type", "point")).upper()
    data = bpy.data.lights.new(spec["name"], kind)
    if spec.get("energy") is not None:
        data.energy = float(spec["energy"])
    if spec.get("color"):
        data.color = _ds_rgb(spec["color"])
    if spec.get("shadow") is not None:
        data.use_shadow = bool(spec["shadow"])
    if kind == "SPOT":
        if spec.get("angle_deg"):
            data.spot_size = math.radians(float(spec["angle_deg"]))
        if spec.get("blend") is not None:
            data.spot_blend = float(spec["blend"])
    elif kind == "SUN" and spec.get("angle_deg"):
        data.angle = math.radians(float(spec["angle_deg"]))
    elif kind == "AREA":
        if spec.get("size_cm"):
            data.size = float(spec["size_cm"]) / 100.0
        if spec.get("size_y_cm"):
            data.shape = "RECTANGLE"
            data.size_y = float(spec["size_y_cm"]) / 100.0
    if kind in ("POINT", "SPOT") and spec.get("size_cm"):
        data.shadow_soft_size = float(spec["size_cm"]) / 100.0
    obj = bpy.data.objects.new(spec["name"], data)
    scene.collection.objects.link(obj)
    if spec.get("position_cm"):
        obj.location = _ds_m(spec["position_cm"])
    if spec.get("target_cm"):
        look_at(obj, _ds_m(spec["target_cm"]))
    elif spec.get("rotation_deg"):
        obj.rotation_euler = tuple(math.radians(float(v))
                                   for v in spec["rotation_deg"])
    obj["skullpt_role"] = str(spec.get("role", "light"))
    return obj

def _apply_camera(cam):
    data = bpy.data.cameras.new(cam["name"])
    obj = bpy.data.objects.new(cam["name"], data)
    scene.collection.objects.link(obj)
    obj.location = _ds_m(cam["position_cm"])
    look_at(obj, _ds_m(cam["look_at_cm"]))
    if cam.get("lens_mm"):
        data.lens = float(cam["lens_mm"])
    if cam.get("clip_start_cm"):
        data.clip_start = float(cam["clip_start_cm"]) / 100.0
    if cam.get("clip_end_cm"):
        data.clip_end = float(cam["clip_end_cm"]) / 100.0
    data.shift_x = float(cam.get("shift_x", 0.0))
    data.shift_y = float(cam.get("shift_y", 0.0))
    focus = cam.get("focus_distance_cm")
    if focus is None and cam.get("focus_target_cm"):
        focus = math.sqrt(sum(
            (float(cam["position_cm"][i])
             - float(cam["focus_target_cm"][i])) ** 2 for i in range(3)))
    if focus is not None or cam.get("aperture_fstop"):
        data.dof.use_dof = True
        if focus is not None:
            data.dof.focus_distance = float(focus) / 100.0
        if cam.get("aperture_fstop"):
            data.dof.aperture_fstop = float(cam["aperture_fstop"])
    return obj

def _domain_uv(spec):
    obj = _ds_obj(spec["part"])
    _ds_active(obj)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    if spec.get("method", "smart") == "cube":
        bpy.ops.uv.cube_project(cube_size=1.0)
    else:
        bpy.ops.uv.smart_project(
            angle_limit=math.radians(float(spec.get("angle_deg", 66))))
    bpy.ops.object.mode_set(mode="OBJECT")
    layer = obj.data.uv_layers.active
    return {"uv_layer": layer.name if layer else None,
            "loops": len(obj.data.loops)}

def _domain_modifier(spec):
    obj = _ds_obj(spec["part"])
    kind = spec["type"]
    name = spec.get("name", "SKULLPT " + kind)
    types = {"subdivision": "SUBSURF", "mirror": "MIRROR",
             "array": "ARRAY", "solidify": "SOLIDIFY",
             "wireframe": "WIREFRAME"}
    mod = obj.modifiers.new(name, types[kind])
    if kind == "subdivision":
        mod.levels = int(spec.get("levels", 2))
        mod.render_levels = int(spec.get("levels", 2))
    elif kind == "mirror":
        axis = "xyz".index(spec.get("axis", "x"))
        mod.use_axis = tuple(i == axis for i in range(3))
    elif kind == "array":
        mod.count = int(spec["count"])
        mod.use_relative_offset = False
        mod.use_constant_offset = True
        mod.constant_offset_displace = _ds_m(spec["offset_cm"])
    else:
        mod.thickness = float(spec["thickness_cm"]) / 100.0
    return {"modifier": mod.name, "type": mod.type}

def _domain_geometry_nodes(spec):
    obj = _ds_obj(spec["part"])
    group = bpy.data.node_groups.new(
        spec.get("name", "SKULLPT nodes " + spec["part"]),
        "GeometryNodeTree")
    group.interface.new_socket("Geometry", in_out="INPUT",
                               socket_type="NodeSocketGeometry")
    group.interface.new_socket("Geometry", in_out="OUTPUT",
                               socket_type="NodeSocketGeometry")
    nodes, links = group.nodes, group.links
    entry = nodes.new("NodeGroupInput")
    exit_ = nodes.new("NodeGroupOutput")
    if spec.get("operation", "subdivide") == "transform":
        op = nodes.new("GeometryNodeTransform")
        op.inputs["Translation"].default_value = _ds_m(
            spec.get("offset_cm", [0, 0, 0]))
        if spec.get("scale"):
            op.inputs["Scale"].default_value = tuple(
                float(v) for v in spec["scale"])
        links.new(entry.outputs[0], op.inputs["Geometry"])
        links.new(op.outputs["Geometry"], exit_.inputs[0])
    else:
        op = nodes.new("GeometryNodeSubdivisionSurface")
        op.inputs["Level"].default_value = int(spec.get("levels", 1))
        links.new(entry.outputs[0], op.inputs["Mesh"])
        links.new(op.outputs["Mesh"], exit_.inputs[0])
    mod = obj.modifiers.new("SKULLPT geometry nodes", "NODES")
    mod.node_group = group
    return {"group": group.name, "nodes": len(nodes),
            "links": len(links)}

def _domain_shape_key(spec):
    obj = _ds_obj(spec["part"])
    if not obj.data.shape_keys:
        obj.shape_key_add(name="Basis")
    basis = obj.data.shape_keys.key_blocks[0]
    key = obj.shape_key_add(name=spec["name"])
    offset = Vector(_ds_m(spec["offset_cm"]))
    for i, point in enumerate(key.data):
        point.co = basis.data[i].co + offset
    key.value = float(spec.get("value", 0.0))
    return {"key": key.name, "value": key.value,
            "points": len(key.data)}

def _domain_rigging(specs):
    name = specs[0].get("armature", "Rig")
    rig = scene.objects.get(name)
    if rig is None:
        rig = bpy.data.objects.new(name, bpy.data.armatures.new(name))
        scene.collection.objects.link(rig)
    _ds_active(rig)
    bpy.ops.object.mode_set(mode="EDIT")
    edit = rig.data.edit_bones
    for spec in specs:
        bone = edit.get(spec["name"]) or edit.new(spec["name"])
        bone.head = _ds_m(spec["head_cm"])
        bone.tail = _ds_m(spec["tail_cm"])
        bone.use_deform = True
    for spec in specs:
        parent = edit.get(spec.get("parent") or "")
        if parent is not None:
            edit[spec["name"]].parent = parent
    bpy.ops.object.mode_set(mode="OBJECT")
    measured = []
    for spec in specs:
        weighted = []
        for part in spec.get("parts") or []:
            obj = _ds_obj(part)
            group = obj.vertex_groups.get(spec["name"]) or \
                obj.vertex_groups.new(name=spec["name"])
            group.add(list(range(len(obj.data.vertices))), 1.0,
                      "REPLACE")
            if not any(m.type == "ARMATURE" for m in obj.modifiers):
                mod = obj.modifiers.new("SKULLPT rig", "ARMATURE")
                mod.object = rig
            weighted.append({"part": part,
                             "vertices": len(obj.data.vertices)})
        bone = rig.data.bones[spec["name"]]
        measured.append({
            "bone": bone.name,
            "parent": bone.parent.name if bone.parent else None,
            "head_m": [round(v, 4) for v in bone.head_local],
            "tail_m": [round(v, 4) for v in bone.tail_local],
            "weighted": weighted})
    return measured

def _domain_shader(spec):
    obj = _ds_obj(spec["part"])
    mat = obj.data.materials[0] if obj.data.materials else None
    if mat is None or not mat.use_nodes:
        raise RuntimeError("shader wiring needs a node material on "
                           + spec["part"])
    tree = mat.node_tree
    principled = next((n for n in tree.nodes
                       if n.bl_idname == "ShaderNodeBsdfPrincipled"),
                      None)
    if principled is None:
        raise RuntimeError("no Principled node to wire on "
                           + spec["part"])
    coord = tree.nodes.new("ShaderNodeTexCoord")
    coord.name = "SKULLPT wiring coords"
    noise = tree.nodes.new("ShaderNodeTexNoise")
    noise.name = "SKULLPT wiring noise"
    noise.inputs["Scale"].default_value = float(spec.get("scale", 6.0))
    noise.inputs["Detail"].default_value = float(
        spec.get("detail", 3.0))
    spread = tree.nodes.new("ShaderNodeMapRange")
    spread.name = "SKULLPT wiring roughness"
    lo, hi = spec.get("roughness", [0.25, 0.85])
    spread.inputs["To Min"].default_value = float(lo)
    spread.inputs["To Max"].default_value = float(hi)
    tree.links.new(coord.outputs["Object"], noise.inputs["Vector"])
    tree.links.new(noise.outputs["Fac"], spread.inputs["Value"])
    tree.links.new(spread.outputs["Result"],
                   principled.inputs["Roughness"])
    return {"material": mat.name, "nodes": len(tree.nodes),
            "links": len(tree.links)}

def _domain_constraint(spec):
    obj = _ds_obj(spec["object"])
    types = {"copy_location": "COPY_LOCATION",
             "copy_rotation": "COPY_ROTATION",
             "track_to": "TRACK_TO",
             "limit_location": "LIMIT_LOCATION"}
    con = obj.constraints.new(types[spec["type"]])
    con.name = spec.get("name", "SKULLPT " + spec["type"])
    con.influence = float(spec.get("influence", 1.0))
    if spec["type"] == "limit_location":
        for i, axis in enumerate("xyz"):
            if spec.get("min_cm"):
                setattr(con, "use_min_" + axis, True)
                setattr(con, "min_" + axis,
                        float(spec["min_cm"][i]) / 100.0)
            if spec.get("max_cm"):
                setattr(con, "use_max_" + axis, True)
                setattr(con, "max_" + axis,
                        float(spec["max_cm"][i]) / 100.0)
    else:
        con.target = _ds_obj(spec["target"])
        if spec["type"] == "track_to":
            con.track_axis = "TRACK_NEGATIVE_Z"
            con.up_axis = "UP_Y"
    return {"constraint": con.name, "type": con.type,
            "target": spec.get("target")}

def _domain_driver(spec):
    obj = _ds_obj(spec["object"])
    path = spec.get("property", "location")
    axis = "xyz".index(spec.get("axis", "z"))
    curve = obj.driver_add(path, axis)
    driver = curve.driver
    driver.type = "SCRIPTED"
    var = driver.variables.new()
    var.name = "src"
    var.type = "SINGLE_PROP"
    var.targets[0].id = _ds_obj(spec["source"])
    source_axis = "xyz".index(spec.get("source_axis",
                                       spec.get("axis", "z")))
    var.targets[0].data_path = "%s[%d]" % (
        spec.get("source_property", "location"), source_axis)
    offset = float(spec.get("offset_cm", 0.0)) / 100.0 \
        if path == "location" else float(spec.get("offset", 0.0))
    driver.expression = "%r * src + %r" % (
        float(spec.get("factor", 1.0)), offset)
    return {"path": "%s[%d]" % (path, axis),
            "expression": driver.expression,
            "source": var.targets[0].data_path}

def _domain_particles(spec):
    obj = _ds_obj(spec["part"])
    mod = obj.modifiers.new(spec.get("name", "SKULLPT particles"),
                            "PARTICLE_SYSTEM")
    settings = mod.particle_system.settings
    settings.count = int(spec["count"])
    settings.type = "HAIR" if spec.get("type") == "hair" else "EMITTER"
    settings.frame_start = float(spec.get("frame_start", 1))
    settings.frame_end = float(spec.get("frame_end", 50))
    settings.lifetime = float(spec.get("lifetime_frames", 50))
    settings.particle_size = float(spec.get("size_cm", 5)) / 100.0
    if settings.type == "HAIR":
        settings.hair_length = float(spec.get("length_cm", 20)) / 100.0
    return {"system": mod.name, "count": settings.count,
            "type": settings.type}

def _domain_rigid(spec):
    obj = _ds_obj(spec["part"])
    if scene.rigidbody_world is None:
        bpy.ops.rigidbody.world_add()
    _ds_active(obj)
    if obj.rigid_body is None:
        bpy.ops.rigidbody.object_add(
            type="PASSIVE" if spec.get("kind") == "passive"
            else "ACTIVE")
    body = obj.rigid_body
    if spec.get("mass_kg"):
        body.mass = float(spec["mass_kg"])
    if spec.get("friction") is not None:
        body.friction = float(spec["friction"])
    if spec.get("bounciness") is not None:
        body.restitution = float(spec["bounciness"])
    return {"kind": body.type, "mass_kg": body.mass}

def _domain_track(spec):
    obj = _ds_obj(spec["object"])
    channel = spec["channel"]
    path = {"location": "location", "rotation": "rotation_euler",
            "scale": "scale"}[channel]
    for key in sorted(spec["keys"], key=lambda k: k["frame"]):
        value = key["value"]
        if channel == "location":
            obj.location = _ds_m(value)
        elif channel == "rotation":
            obj.rotation_euler = tuple(math.radians(float(v))
                                       for v in value)
        else:
            obj.scale = tuple(float(v) for v in value)
        obj.keyframe_insert(data_path=path, frame=int(key["frame"]))
    action = obj.animation_data.action
    curves = []
    try:
        curves = list(action.fcurves)
    except Exception:
        for layer in getattr(action, "layers", []):
            for strip in layer.strips:
                bag = getattr(strip, "channelbag", None)
                if bag is not None:
                    curves.extend(bag.fcurves)
    mine = [c for c in curves if c.data_path == path]
    return {"action": action.name, "curves": len(mine),
            "keys": sum(len(c.keyframe_points) for c in mine)}

def _domain_environment(spec):
    world = scene.world
    world.use_nodes = True
    tree = world.node_tree
    bg = next(n for n in tree.nodes
              if n.bl_idname == "ShaderNodeBackground")
    out = next(n for n in tree.nodes
               if n.bl_idname == "ShaderNodeOutputWorld")
    if spec.get("world"):
        if spec["world"].get("color"):
            r, g, b = _ds_rgb(spec["world"]["color"])
            bg.inputs[0].default_value = (r, g, b, 1.0)
        if spec["world"].get("strength") is not None:
            bg.inputs[1].default_value = float(
                spec["world"]["strength"])
    if spec.get("fog"):
        fog = tree.nodes.new("ShaderNodeVolumePrincipled")
        fog.name = "SKULLPT fog"
        if spec["fog"].get("color"):
            r, g, b = _ds_rgb(spec["fog"]["color"])
            fog.inputs["Color"].default_value = (r, g, b, 1.0)
        fog.inputs["Density"].default_value = float(
            spec["fog"].get("density", 0.01))
        tree.links.new(fog.outputs[0], out.inputs["Volume"])
    if spec.get("exposure") is not None:
        scene.view_settings.exposure = float(spec["exposure"])
    return {"world_strength": bg.inputs[1].default_value,
            "world_color": [round(v, 4)
                            for v in bg.inputs[0].default_value[:3]],
            "fog": bool(spec.get("fog")),
            "exposure": scene.view_settings.exposure}

def _domain_color(spec):
    view = scene.view_settings
    for key, field in (("view_transform", "view_transform"),
                      ("look", "look")):
        if spec.get(key):
            try:
                setattr(view, field, str(spec[key]))
            except Exception:
                raise RuntimeError(
                    "this Blender has no color management " + key
                    + " called " + str(spec[key]))
    if spec.get("gamma"):
        view.gamma = float(spec["gamma"])
    return {"view_transform": view.view_transform,
            "look": view.look, "exposure": view.exposure}

def _domain_compositing(items):
    tree = getattr(scene, "compositing_node_group", None)
    if tree is None:
        scene.use_nodes = True
        tree = scene.node_tree
    layers = next((n for n in tree.nodes
                   if n.bl_idname == "CompositorNodeRLayers"), None)
    final = next((n for n in tree.nodes
                  if n.bl_idname in ("CompositorNodeComposite",
                                     "NodeGroupOutput")), None)
    if layers is None or final is None:
        raise RuntimeError("this Blender compositing tree has no "
                           "render layers or output node to wire")
    socket = layers.outputs["Image"]
    measured = []
    for item in items:
        spec = item["data"]
        if item["kind"] == "denoise":
            node = tree.nodes.new("CompositorNodeDenoise")
            node.name = "SKULLPT denoise"
            tree.links.new(socket, node.inputs["Image"])
            socket = node.outputs["Image"]
        else:
            node = tree.nodes.new("CompositorNodeGlare")
            node.name = "SKULLPT glare"
            if hasattr(node, "threshold"):
                node.threshold = float(spec.get("glare_threshold", 1.0))
            elif "Threshold" in node.inputs:
                node.inputs["Threshold"].default_value = float(
                    spec.get("glare_threshold", 1.0))
            tree.links.new(socket, node.inputs["Image"])
            socket = node.outputs["Image"]
        measured.append({"node": node.name, "type": node.bl_idname})
    tree.links.new(socket, final.inputs["Image"]
                   if "Image" in final.inputs else final.inputs[0])
    for row in measured:
        row["nodes"] = len(tree.nodes)
        row["links"] = len(tree.links)
    return measured

def _apply_scene_work(items):
    """Apply work items in plan order; return measured records."""
    records = {}
    simple = {"uv": _domain_uv, "modifier": _domain_modifier,
              "geometry_nodes": _domain_geometry_nodes,
              "shape_key": _domain_shape_key,
              "shader": _domain_shader,
              "constraint": _domain_constraint,
              "driver": _domain_driver,
              "particles": _domain_particles,
              "rigid_body": _domain_rigid,
              "track": _domain_track,
              "environment": _domain_environment,
              "color_management": _domain_color}
    done = set()
    for item in items:
        if item["key"] in done:
            continue
        if item["kind"] == "bone":
            group = [x for x in items if x["kind"] == "bone"]
            for x, row in zip(group, _domain_rigging(
                    [x["data"] for x in group])):
                records[x["key"]] = row
                done.add(x["key"])
        elif item["kind"] in ("glare", "denoise"):
            group = [x for x in items
                     if x["kind"] in ("glare", "denoise")]
            for x, row in zip(group, _domain_compositing(group)):
                records[x["key"]] = row
                done.add(x["key"])
        elif item["kind"] == "timeline":
            spec = item["data"]
            if spec.get("fps"):
                scene.render.fps = int(spec["fps"])
            if spec.get("frame_start") is not None:
                scene.frame_start = int(spec["frame_start"])
            if spec.get("frame_end") is not None:
                scene.frame_end = int(spec["frame_end"])
            records[item["key"]] = {
                "fps": scene.render.fps,
                "frame_start": scene.frame_start,
                "frame_end": scene.frame_end}
            done.add(item["key"])
        else:
            records[item["key"]] = simple[item["kind"]](item["data"])
            done.add(item["key"])
    if any(x["domain"] == "animation" for x in items):
        scene.frame_set(scene.frame_start)
    return [{"key": x["key"], "domain": x["domain"],
             "kind": x["kind"], "label": x["label"],
             "data": x["data"], "measured": records.get(x["key"])}
            for x in items]
'''
