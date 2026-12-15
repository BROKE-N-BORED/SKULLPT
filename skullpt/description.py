"""The Description File - the heart of SKULLPT.

A Description File is a JSON document that fully describes one thing to be
made (a UI component, a website, a graphic, a character, a scene) BEFORE any
tool runs. It holds: named parts with parameters, style tokens, machine-
checkable constraints, a resource budget sized for the user's PC, and the
rubric the result will be judged against.

It is what the user approves (not raw code), what every exporter reads
(one description -> many outputs), and what gets filed in the Asset Library
next to the asset so the asset can be re-made or varied later.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import materials as materials_mod
from . import physics as physics_mod
from . import blender_domains as domains_mod
from . import sculpt as sculpt_mod

KINDS = ("ui_component", "website", "graphic", "character", "scene", "project")
SHAPES = ("box", "cylinder", "sphere", "extrude", "lathe", "tube",
          "profile", "wedge", "shard", "swirl")
# Statue-stage part roles. A part with no stage is anatomy, so every
# description written before statue stages keeps its exact meaning.
PART_STAGES = ("anatomy", "detail", "effects")
# Boolean cutters (v1.19, C2): the shapes a part's "subtract" list
# may use. A cutter is geometry built only to be cut out of its part
# (wheel arches, grille openings) - it is never rendered or exported.
CUTTER_SHAPES = ("box", "cylinder", "profile")
TEXTURES = ("none", "wood_grain", "brushed_metal", "worn_leather")
# Render engines the Blender exporter knows (v1.6, T25): "auto" probes
# EEVEE and falls back to Cycles when it cannot run; the other two
# pin one engine (Cycles never tries EEVEE at all).
RENDER_ENGINES = ("auto", "eevee", "cycles")

# Material quality tiers (v1.13, M13) - kept in sync with
# materials.TIERS. The description layer validates what jobs carry;
# the settings layer validates what the Settings window writes.
MATERIAL_TIERS = ("draft", "balanced", "final")
# Mesh formats ingest understands and the Blender build can import
# (v1.6, T21/T30). The description's top-level "mesh" block names one.
MESH_FORMATS = ("glb", "obj", "fbx", "stl")
# Character Studio vocabulary (v1.7, T26): the MPFB2 macro sliders,
# rigs, and skin. The sliders are the MPFB macro set (0.0-1.0 each);
# race is three flat keys here and maps to MPFB's nested race dict in
# the exporter. Rigs are MPFB's built-in rig names - the files
# data/rigs/standard/rig.<name>.json (rigify/rig.<name>.json for the
# rigify.* names) inside the MPFB extension. Skins are the .mhmat file
# names from the MakeHuman system assets pack (23 of them).
CHARACTER_SLIDERS = ("gender", "age", "muscle", "weight", "proportions",
                     "height", "cupsize", "firmness",
                     "race_asian", "race_caucasian", "race_african")
CHARACTER_RIGS = ("game_engine", "game_engine_with_breast", "default",
                  "default_no_toes", "cmu_mb", "mixamo", "mixamo_unity",
                  "openpose", "rigify.human", "rigify.human_toes")
CHARACTER_DEFAULT_RIG = "game_engine"
# Triangles a Character Studio human adds to the pre-build budget
# estimate. Measured from a real MPFB 2.0.18 build in the sandbox:
# body 26,756 + low-poly eyes 172 + teeth 7,120 = 34,048. Shape keys
# move vertices, they do not add faces, so this is the real count for
# the studio's fixed body parts - and the game-ready gate still
# enforces the exact post-build total.
CHARACTER_TRIANGLE_ESTIMATE = 34048
REQUIRED_TOP = ("name", "kind", "parts")
PART_REQUIRED = ("id", "type")
# Style tokens (v1.10, N23): surface/accent/text are colors. `surface`
# is parsed as hex by the Blender exporter (_hex_rgb), so it must be
# #RRGGBB; `accent`/`text` feed the SVG exporter too, so a CSS color
# name is also fine there. Anything else (a bad hex, a number, a
# made-up word) is a validation problem, caught here instead of
# crashing the build with a bare ValueError.
_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
# Common CSS color names (the 16 base colors plus the extended names
# a planner or a user would plausibly write). Matching is
# case-insensitive; the full CSS list is 148 names, and anything
# outside this set should be written as #RRGGBB.
NAMED_COLORS = frozenset({
    "black", "silver", "gray", "grey", "white", "maroon", "red",
    "purple", "fuchsia", "magenta", "green", "lime", "olive", "yellow",
    "navy", "blue", "teal", "aqua", "cyan", "orange", "pink", "brown",
    "gold", "beige", "ivory", "coral", "salmon", "khaki", "lavender",
    "indigo", "violet", "turquoise", "tan", "plum", "orchid", "peru",
    "sienna", "crimson", "tomato", "skyblue", "steelblue", "royalblue",
    "seagreen", "forestgreen", "darkgreen", "darkblue", "darkred",
    "lightblue", "lightgreen", "lightgray", "lightgrey", "darkgray",
    "darkgrey", "dimgray", "dimgrey", "slategray", "slategrey",
    "chocolate", "sandybrown", "firebrick", "indianred", "orangered",
    "darkorange", "deeppink", "hotpink", "lightpink", "mediumpurple",
    "blueviolet", "darkviolet", "rebeccapurple", "cadetblue",
    "aquamarine", "chartreuse", "springgreen", "limegreen",
    "mediumseagreen", "darkcyan", "deepskyblue", "dodgerblue",
    "midnightblue", "darkslategray", "darkslategrey", "lightsalmon",
    "peachpuff", "mistyrose", "lavenderblush", "cornsilk",
    "lemonchiffon", "lightyellow", "palegreen", "paleturquoise",
    "lightcyan", "aliceblue", "ghostwhite", "whitesmoke", "seashell",
    "linen", "antiquewhite", "blanchedalmond", "bisque", "moccasin",
    "navajowhite", "wheat", "burlywood", "rosybrown", "darkgoldenrod",
    "goldenrod", "palegoldenrod", "darkkhaki", "yellowgreen",
    "olivedrab", "darkolivegreen", "lawngreen", "greenyellow",
    "mediumaquamarine", "lightseagreen", "darkturquoise",
    "mediumturquoise", "powderblue", "cornflowerblue", "slateblue",
    "mediumslateblue", "darkslateblue", "mediumorchid", "thistle",
    "palevioletred", "mediumvioletred",
})


class DescriptionError(ValueError):
    """Raised when a Description File is invalid; message lists every problem."""


def _is_vec3(value) -> bool:
    return (isinstance(value, list) and len(value) == 3
            and all(isinstance(v, (int, float)) for v in value))


def _is_profile2d(value, minimum: int) -> bool:
    return (isinstance(value, list) and len(value) >= minimum and all(
        isinstance(pt, list) and len(pt) == 2
        and all(isinstance(v, (int, float)) for v in pt)
        for pt in value))


def _validate_cutter(cutter, where: str) -> list[str]:
    """Problems with one boolean cutter (v1.19, C2). A cutter carries
    the same geometry fields as the part shape it mimics, positioned
    in scene cm: box cutters by min corner + size_cm, cylinder
    cutters by CENTRE position_cm + radius_cm/depth_cm/axis, profile
    cutters by min corner + profile_cm swept width_cm along Y."""
    problems: list[str] = []
    if not isinstance(cutter, dict):
        return [f"{where} must be an object"]
    cshape = cutter.get("shape")
    if cshape not in CUTTER_SHAPES:
        problems.append(
            f"{where}.shape must be one of {CUTTER_SHAPES}, got {cshape!r}")
        return problems
    if not _is_vec3(cutter.get("position_cm")):
        problems.append(f"{where} needs position_cm: [x, y, z] numbers")
    if cshape == "box":
        if not _is_vec3(cutter.get("size_cm")):
            problems.append(f"{where} (box cutter) needs size_cm: [x, y, z] numbers")
    elif cshape == "cylinder":
        for key in ("radius_cm", "depth_cm"):
            val = cutter.get(key)
            if not isinstance(val, (int, float)) or val <= 0:
                problems.append(
                    f"{where} (cylinder cutter) {key} must be a positive number")
        axis = cutter.get("axis")
        if axis is not None and axis not in ("x", "y", "z"):
            problems.append(
                f"{where} (cylinder cutter) axis must be 'x', 'y' or 'z'")
    elif cshape == "profile":
        if not _is_profile2d(cutter.get("profile_cm"), 3):
            problems.append(
                f"{where} (profile cutter) needs profile_cm: "
                "a list of at least 3 [x, z] points")
        width = cutter.get("width_cm")
        if not isinstance(width, (int, float)) or width <= 0:
            problems.append(
                f"{where} (profile cutter) width_cm must be a positive number")
    return problems


def validate(desc: dict) -> list[str]:
    """Return a list of problems with `desc` (empty list = valid)."""
    problems: list[str] = []
    if not isinstance(desc, dict):
        return ["description must be a JSON object"]
    for key in REQUIRED_TOP:
        if key not in desc:
            problems.append(f"missing required field: {key}")
    kind = desc.get("kind")
    if kind is not None and kind not in KINDS:
        problems.append(f"kind must be one of {KINDS}, got {kind!r}")
    statue_stages = desc.get("statue_stages")
    if statue_stages is not None and not isinstance(statue_stages, bool):
        problems.append("statue_stages must be true or false")
    elif statue_stages and kind != "scene":
        problems.append("statue_stages is only for kind 'scene'")
    parts = desc.get("parts")
    if parts is not None:
        # A character job may have no prop parts at all (v1.7, T26) -
        # the human comes from the character block, not from parts.
        if not isinstance(parts, list) or (not parts and kind != "character"):
            problems.append("parts must be a non-empty list")
        else:
            seen: set[str] = set()
            for i, part in enumerate(parts):
                if not isinstance(part, dict):
                    problems.append(f"parts[{i}] must be an object")
                    continue
                for key in PART_REQUIRED:
                    if key not in part:
                        problems.append(f"parts[{i}] missing required field: {key}")
                pid = part.get("id")
                if pid is not None:
                    if pid in seen:
                        problems.append(f"duplicate part id: {pid!r}")
                    seen.add(pid)
                shape = part.get("shape", "box")
                if shape not in SHAPES:
                    problems.append(f"parts[{i}].shape must be one of {SHAPES}, got {shape!r}")
                if shape == "extrude":
                    profile = part.get("profile_cm")
                    if not (isinstance(profile, list) and len(profile) >= 3 and all(
                            isinstance(pt, list) and len(pt) == 2
                            and all(isinstance(v, (int, float)) for v in pt)
                            for pt in profile)):
                        problems.append(
                            f"parts[{i}] ({pid!r}) shape=extrude needs profile_cm: "
                            "a list of at least 3 [x, y] points")
                if shape == "lathe":
                    profile = part.get("profile_cm")
                    if not (isinstance(profile, list) and len(profile) >= 2 and all(
                            isinstance(pt, list) and len(pt) == 2
                            and all(isinstance(v, (int, float)) for v in pt)
                            and pt[0] >= 0
                            for pt in profile)):
                        problems.append(
                            f"parts[{i}] ({pid!r}) shape=lathe needs profile_cm: "
                            "a list of at least 2 [radius, z] points, radius >= 0")
                if shape == "tube":
                    path = part.get("path_cm")
                    if not (isinstance(path, list) and len(path) >= 2 and all(
                            isinstance(pt, list) and len(pt) == 3
                            and all(isinstance(v, (int, float)) for v in pt)
                            for pt in path)):
                        problems.append(
                            f"parts[{i}] ({pid!r}) shape=tube needs path_cm: "
                            "a list of at least 2 [x, y, z] points")
                    radius = part.get("radius_cm", 2)
                    if not isinstance(radius, (int, float)) or radius <= 0:
                        problems.append(f"parts[{i}] ({pid!r}) radius_cm must be a positive number")
                if shape == "profile":
                    # Side-profile extrusion (v1.19, C1): profile_cm
                    # points are [x, z] - x along the part, z up -
                    # relative to position_cm (the min corner in x/z;
                    # position y is the near face). size_cm is
                    # [x span, width, z span]. "taper" optionally
                    # scales the far ring around the profile centroid.
                    if not _is_profile2d(part.get("profile_cm"), 3):
                        problems.append(
                            f"parts[{i}] ({pid!r}) shape=profile needs profile_cm: "
                            "a list of at least 3 [x, z] points (x along the "
                            "part, z up) - the side silhouette")
                    taper = part.get("taper")
                    if taper is not None and not (
                            isinstance(taper, list) and len(taper) == 2
                            and all(isinstance(v, (int, float)) and v > 0
                                    for v in taper)):
                        problems.append(
                            f"parts[{i}] ({pid!r}) taper must be "
                            "[near, far] positive numbers")
                if shape == "wedge":
                    flip = part.get("flip_x")
                    if flip is not None and not isinstance(flip, bool):
                        problems.append(
                            f"parts[{i}] ({pid!r}) flip_x must be true or false")
                stage = part.get("stage")
                if stage is not None and stage not in PART_STAGES:
                    problems.append(
                        f"parts[{i}] ({pid!r}) stage must be one of "
                        f"{PART_STAGES}, got {stage!r}")
                if shape == "shard":
                    sides = part.get("sides", 6)
                    if (not isinstance(sides, int)
                            or isinstance(sides, bool) or sides < 3):
                        problems.append(
                            f"parts[{i}] ({pid!r}) sides must be an int >= 3")
                    lean = part.get("lean_cm", [0, 0])
                    if not (isinstance(lean, list) and len(lean) == 2
                            and all(isinstance(v, (int, float))
                                    and not isinstance(v, bool)
                                    for v in lean)):
                        problems.append(
                            f"parts[{i}] ({pid!r}) lean_cm must be [x, y] numbers")
                    twist = part.get("twist_deg", 18)
                    if (not isinstance(twist, (int, float))
                            or isinstance(twist, bool)):
                        problems.append(
                            f"parts[{i}] ({pid!r}) twist_deg must be a number")
                if shape == "swirl":
                    turns = part.get("turns", 1.5)
                    if (not isinstance(turns, (int, float))
                            or isinstance(turns, bool) or turns <= 0):
                        problems.append(
                            f"parts[{i}] ({pid!r}) turns must be a positive number")
                    radius = part.get("radius_cm", 4)
                    if (not isinstance(radius, (int, float))
                            or isinstance(radius, bool) or radius <= 0):
                        problems.append(
                            f"parts[{i}] ({pid!r}) radius_cm must be a positive number")
                    clockwise = part.get("clockwise")
                    if clockwise is not None and not isinstance(clockwise, bool):
                        problems.append(
                            f"parts[{i}] ({pid!r}) clockwise must be true or false")
                subtract = part.get("subtract")
                if subtract is not None:
                    if not isinstance(subtract, list):
                        problems.append(
                            f"parts[{i}] ({pid!r}) subtract must be a list "
                            "of boolean cutters")
                    else:
                        for ci, cutter in enumerate(subtract):
                            problems.extend(_validate_cutter(
                                cutter, f"parts[{i}] ({pid!r}) subtract[{ci}]"))
                problems.extend(sculpt_mod.validate_sculpt(
                    part, f"parts[{i}] ({pid!r})"))
                bevel = part.get("bevel_cm")
                if bevel is not None and (not isinstance(bevel, (int, float)) or bevel < 0):
                    problems.append(f"parts[{i}] ({pid!r}) bevel_cm must be a non-negative number")
                texture = part.get("texture")
                if texture is not None and texture not in TEXTURES:
                    problems.append(
                        f"parts[{i}] ({pid!r}) texture must be one of {TEXTURES}, got {texture!r}")
                repeat = part.get("repeat")
                if repeat is not None:
                    if not isinstance(repeat, dict):
                        problems.append(f"parts[{i}] ({pid!r}) repeat must be an object")
                    else:
                        count = repeat.get("count")
                        if not isinstance(count, int) or count < 1:
                            problems.append(f"parts[{i}] ({pid!r}) repeat.count must be an int >= 1")
                        step = repeat.get("step_cm")
                        if not (isinstance(step, list) and len(step) == 3
                                and all(isinstance(v, (int, float)) for v in step)):
                            problems.append(f"parts[{i}] ({pid!r}) repeat.step_cm must be [x, y, z] numbers")
                mirror = part.get("mirror")
                if mirror is not None:
                    if not isinstance(mirror, dict):
                        problems.append(f"parts[{i}] ({pid!r}) mirror must be an object")
                    else:
                        if mirror.get("axis") not in ("x", "y"):
                            problems.append(f"parts[{i}] ({pid!r}) mirror.axis must be 'x' or 'y'")
                        if not isinstance(mirror.get("at_cm"), (int, float)):
                            problems.append(f"parts[{i}] ({pid!r}) mirror.at_cm must be a number")
                material = part.get("material")
                if material is None:
                    pass
                elif isinstance(material, str):
                    pass  # preset name or #hex string (the old form)
                elif isinstance(material, dict):
                    # object form (v1.11, M1): closed vocabularies
                    problems.extend(materials_mod.validate_material_spec(
                        material, f"parts[{i}].material"))
                else:
                    problems.append(
                        f"parts[{i}].material must be a preset name, "
                        "a #hex string, or a material object")
                # Physical properties (P2-14): the optional physics
                # block - material class/density, solid or shell
                # form, assembly mount. Per-part rules here; mount
                # parents and cycles are checked on the whole set
                # below (validate_mounts).
                physics = part.get("physics")
                if physics is not None:
                    problems.extend(physics_mod.validate_physics_block(
                        physics, f"parts[{i}] ({pid!r})"))
                # A part ingested from a real mesh carries its measured
                # mesh data (v1.6, T30): the triangle count is real, not
                # an estimate, and the budget gate uses it as such.
                mesh = part.get("mesh")
                if mesh is not None:
                    if not isinstance(mesh, dict):
                        problems.append(f"parts[{i}] ({pid!r}) mesh must be an object")
                    else:
                        for num_key in ("triangles", "vertices", "node"):
                            val = mesh.get(num_key)
                            if val is not None and (not isinstance(val, int) or val < 0):
                                problems.append(
                                    f"parts[{i}] ({pid!r}) mesh.{num_key} must be "
                                    "a non-negative int")
                        src = mesh.get("source")
                        if src is not None and src not in MESH_FORMATS:
                            problems.append(
                                f"parts[{i}] ({pid!r}) mesh.source must be one of "
                                f"{MESH_FORMATS}, got {src!r}")
    if isinstance(parts, list):
        problems.extend(physics_mod.validate_mounts(
            [p for p in parts if isinstance(p, dict)]))
    part_ids = {p.get("id") for p in parts if isinstance(p, dict)} if isinstance(parts, list) else set()
    for i, con in enumerate(desc.get("constraints", []) or []):
        if not isinstance(con, dict) or "type" not in con:
            problems.append(f"constraints[{i}] must be an object with a 'type'")
            continue
        for ref_key in ("part", "on", "inside"):
            ref = con.get(ref_key)
            if ref is not None and ref not in part_ids:
                problems.append(f"constraints[{i}] references unknown part {ref!r}")
    for i, cam in enumerate(desc.get("cameras", []) or []):
        if not isinstance(cam, dict):
            problems.append(f"cameras[{i}] must be an object")
            continue
        if not isinstance(cam.get("name"), str) or not cam.get("name", "").strip():
            problems.append(f"cameras[{i}] needs a non-empty 'name'")
        for key in ("position_cm", "look_at_cm"):
            val = cam.get(key)
            if not (isinstance(val, list) and len(val) == 3
                    and all(isinstance(v, (int, float)) for v in val)):
                problems.append(f"cameras[{i}].{key} must be [x, y, z] numbers")
    budget = desc.get("budget", {}) or {}
    if not isinstance(budget, dict):
        problems.append("budget must be an object")
    else:
        for key, val in budget.items():
            if not isinstance(val, (int, float)) or val < 0:
                problems.append(f"budget.{key} must be a non-negative number")
    rubric = desc.get("rubric", []) or []
    if not isinstance(rubric, list) or not all(isinstance(r, str) for r in rubric):
        problems.append("rubric must be a list of strings")
    # Style tokens (v1.10, N23): the known tokens are colors. `surface`
    # must be #RRGGBB (the Blender exporter parses it as hex);
    # `accent`/`text` may be #RRGGBB or a CSS color name (the SVG
    # exporter accepts names). Unknown style keys pass - the style
    # block is open for future tokens.
    style = desc.get("style")
    if style is not None:
        if not isinstance(style, dict):
            problems.append("style must be an object")
        else:
            for token, value in style.items():
                if token not in ("surface", "accent", "text"):
                    continue
                if not isinstance(value, str):
                    problems.append(
                        f"style.{token} must be a color string, got {value!r}")
                    continue
                if _HEX_COLOR.match(value):
                    continue
                if token == "surface":
                    problems.append(
                        f"style.surface must be a #RRGGBB hex color, got {value!r} "
                        "(the Blender exporter reads it as hex)")
                elif value.lower() not in NAMED_COLORS:
                    problems.append(
                        f"style.{token} must be a #RRGGBB hex color or a color "
                        f"name, got {value!r}")
    # Render settings (v1.6, T25): how the renders are made, not what
    # is built - so changing them never re-opens the plan gate.
    render = desc.get("render")
    if render is not None:
        if not isinstance(render, dict):
            problems.append("render must be an object")
        else:
            engine = render.get("engine")
            if engine is not None and engine not in RENDER_ENGINES:
                problems.append(f"render.engine must be one of {RENDER_ENGINES}, got {engine!r}")
            res = render.get("resolution_px")
            if res is not None and (not isinstance(res, int) or res < 128 or res > 4096):
                problems.append("render.resolution_px must be an int from 128 to 4096")
            samples = render.get("samples")
            if samples is not None and (not isinstance(samples, int) or samples < 1 or samples > 512):
                problems.append("render.samples must be an int from 1 to 512")
            denoise = render.get("denoise")
            if denoise is not None and not isinstance(denoise, bool):
                problems.append("render.denoise must be true or false")
            tier = render.get("tier")
            if tier is not None and tier not in MATERIAL_TIERS:
                problems.append(
                    f"render.tier must be one of {MATERIAL_TIERS}, "
                    f"got {tier!r}")
    # Character Studio (v1.7, T26): a character description carries a
    # "character" block - 11 MPFB macro sliders, a skin, a rig. The
    # skin is REQUIRED: without one the human stays grey. Missing
    # sliders default to 0.5 in the exporter (MPFB's own defaults).
    character = desc.get("character")
    if kind == "character":
        if character is None:
            problems.append("kind 'character' needs a character block: "
                            "11 macro sliders, a skin, and a rig")
        elif not isinstance(character, dict):
            problems.append("character must be an object")
        else:
            for slider in CHARACTER_SLIDERS:
                val = character.get(slider)
                if val is not None and (not isinstance(val, (int, float))
                                        or val < 0.0 or val > 1.0):
                    problems.append(
                        f"character.{slider} must be a number from 0.0 to 1.0")
            skin = character.get("skin")
            if not isinstance(skin, str) or not skin.strip():
                problems.append("character.skin is required: the skin .mhmat "
                                "file name, e.g. young_caucasian_male.mhmat")
            rig = character.get("rig")
            if rig is not None and rig not in CHARACTER_RIGS:
                problems.append(
                    f"character.rig must be one of {CHARACTER_RIGS}, got {rig!r}")
    elif character is not None:
        problems.append("character block is only for kind 'character'")
    # The real mesh behind an ingested job (v1.6, T21/T30): the file
    # the Blender build imports instead of rebuilding from boxes.
    mesh = desc.get("mesh")
    if mesh is not None:
        if not isinstance(mesh, dict):
            problems.append("mesh must be an object")
        else:
            if not isinstance(mesh.get("file"), str) or not mesh.get("file", "").strip():
                problems.append("mesh.file must be a non-empty path string")
            fmt = mesh.get("format")
            if fmt is not None and fmt not in MESH_FORMATS:
                problems.append(f"mesh.format must be one of {MESH_FORMATS}, got {fmt!r}")
            scale = mesh.get("import_scale")
            if scale is not None and (not isinstance(scale, (int, float)) or scale <= 0):
                problems.append("mesh.import_scale must be a positive number")
    # Cameras in full, lighting, and every other Blender domain
    # (v1.20): one module validates what its leads can build.
    problems.extend(domains_mod.validate_scene(desc))
    return problems


# Triangle estimates for the pre-build budget gate (v1.4). These mirror
# the Blender exporter's builders exactly - same segment counts, same
# face counts - so the estimate is what Blender will actually build,
# before bevel modifiers. The counts below are the BASE mesh:
#   box:      a cube, 6 quads = 12 tris
#   cylinder: primitive_cylinder_add(vertices=24): 24 side quads + two
#             24-gon caps = 48 + 2*(24-2) = 92 tris
#   sphere:   primitive_uv_sphere_add(segments=24, ring_count=12):
#             24*(12-2) quads + two 24-tri pole fans = 528 tris
#   extrude:  n-gon profile: two (n-2)-tri caps + n side quads = 4n-4
#   lathe:    R profile points, 20 segments: (R-1)*20 quads + a 20-tri
#             fan cap at each open end (radius > 0.001)
#   tube:     n path points, 10 segments: (n-1)*10 quads, no caps
#   profile:  n-gon side profile swept along Y (v1.19, C1): same
#             topology as extrude = 4n-4 (taper adds no faces)
#   wedge:    triangular prism (v1.19, C4): 2 tri caps + 3 side
#             quads = 8 tris
#   shard:    irregular base and middle rings plus a point; counted
#             from the exact generated faces
#   swirl:    tapered spiral tube with caps; counted from the exact
#             generated faces
# Boolean cutters (v1.19, C2) are not counted: a cut REMOVES material
# and adds only a ring of faces around the opening, so like bevels
# the estimate stays a lower bound and the game-ready gate enforces
# the exact post-build count.
# A shape the exporter falls back to a cube for (missing profile/path,
# unknown shape) estimates as a cube (12). Bevel modifiers add
# triangles on top, so the estimate is a LOWER bound: the pre-build
# gate refuses only when the build is certainly over budget, and the
# game-ready gate enforces the exact post-build count.
_CYLINDER_VERTICES = 24
_SPHERE_SEGMENTS = 24
_SPHERE_RINGS = 12
_LATHE_SEGMENTS = 20
_TUBE_SEGMENTS = 10


def estimate_triangles(part: dict) -> int:
    """Triangles the Blender exporter will build for one part (base mesh,
    before bevel modifiers - a lower bound on the real count). A part
    ingested from a real mesh carries its measured count (T30) - that
    is what Blender imports, so it is used as-is instead of the box
    estimate of 12, and the budget gate stops under-counting imports.
    A part with true displacement on (v1.13, M14) is subdivided at
    level 2 in the build, so its estimate is multiplied by 16 (4^2) -
    the budget gate counts displaced geometry, or the gate lies
    (design section 7). An imported part never subdivides: its
    measured count stands as-is."""
    mesh = part.get("mesh") or {}
    measured = mesh.get("triangles")
    if isinstance(measured, int) and measured >= 0:
        return measured
    shape = part.get("shape", "box")
    if shape == "cylinder":
        v = _CYLINDER_VERTICES
        base = 2 * v + 2 * (v - 2)
    elif shape == "sphere":
        base = 2 * _SPHERE_SEGMENTS * (_SPHERE_RINGS - 1)
    elif shape == "extrude":
        profile = part.get("profile_cm")
        if isinstance(profile, list) and len(profile) >= 3:
            base = 4 * len(profile) - 4
        else:
            base = 12
    elif shape == "lathe":
        profile = part.get("profile_cm")
        if isinstance(profile, list) and len(profile) >= 2:
            base = (_LATHE_SEGMENTS * 2) * (len(profile) - 1)
            if float(profile[0][0]) > 0.001:
                base += _LATHE_SEGMENTS
            if float(profile[-1][0]) > 0.001:
                base += _LATHE_SEGMENTS
        else:
            base = 12
    elif shape == "tube":
        path = part.get("path_cm")
        if isinstance(path, list) and len(path) >= 2:
            base = (_TUBE_SEGMENTS * 2) * (len(path) - 1)
        else:
            base = 12
    elif shape == "profile":
        profile = part.get("profile_cm")
        if isinstance(profile, list) and len(profile) >= 3:
            base = 4 * len(profile) - 4
        else:
            base = 12
    elif shape == "wedge":
        base = 8
    elif shape in ("shard", "swirl"):
        from .statue_geometry import custom_mesh, triangle_count

        pos = part.get("position_cm")
        size = part.get("size_cm")
        if not (isinstance(pos, list) and len(pos) == 3):
            pos = [0, 0, 0]
        if not (isinstance(size, list) and len(size) == 3):
            size = [100, 60, 100]
        base = triangle_count(custom_mesh(pos, size, part) or {})
    else:
        base = 12  # box, and anything the exporter falls back to a cube for
    if part.get("sculpt"):
        # Clay needs vertices to move: the build subdivides a
        # sculpted part, and the budget gate counts that mesh.
        levels = part.get("sculpt_resolution",
                          sculpt_mod.DEFAULT_RESOLUTION)
        if isinstance(levels, int) and not isinstance(levels, bool):
            base *= 4 ** max(0, min(4, levels))
    material = part.get("material")
    if isinstance(material, dict) and material.get("displacement"):
        from .materials import DISPLACEMENT_TRI_FACTOR

        return base * DISPLACEMENT_TRI_FACTOR
    return base


def estimate_description_triangles(desc: dict) -> int:
    """Estimated triangles for a whole description, counting every
    concrete part repeat/mirror expansion produces - plus the human
    for a character description (v1.7, T26)."""
    from .expand import expand_parts

    total = sum(estimate_triangles(p) for p in expand_parts(desc))
    if desc.get("kind") == "character":
        total += CHARACTER_TRIANGLE_ESTIMATE
    return total


def load(path: str | Path) -> dict:
    """Load and validate a Description File from disk."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        # A damaged file is a plain error, not a traceback (v1.10,
        # N22): the user hears the file is damaged and where.
        raise DescriptionError(
            f"this file is damaged - {path} is not valid JSON "
            f"({exc.msg}, line {exc.lineno})") from exc
    problems = validate(data)
    if problems:
        raise DescriptionError("Invalid Description File:\n- " + "\n- ".join(problems))
    data.setdefault("style", {})
    data.setdefault("cameras", [])
    data.setdefault("constraints", [])
    data.setdefault("budget", {})
    data.setdefault("rubric", [])
    data.setdefault("tags", [])
    return data


def dump(desc: dict, path: str | Path) -> None:
    problems = validate(desc)
    if problems:
        raise DescriptionError("Invalid Description File:\n- " + "\n- ".join(problems))
    # Atomic, like job.json: write beside the file and rename, so a
    # crash or a reader mid-save never sees a torn Description File.
    target = Path(path)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(desc, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)


def plain_summary(desc: dict, max_summary_chars: int = 240) -> str:
    """The job card's summary: plain English only, no raw parameters.

    The name and kind, the description's own summary (cut at a word
    boundary when it runs long), and the parts by name only. The full
    technical summary is still summarize() - the Bench shows it in
    the Details view, never on the card (v1.14, A3)."""
    lines = [f"{desc['name']}  [{desc['kind']}]"]
    summary = (desc.get("summary") or "").strip()
    if summary:
        if len(summary) > max_summary_chars:
            cut = summary[:max_summary_chars].rsplit(" ", 1)[0]
            summary = (cut or summary[:max_summary_chars]) + "..."
        lines.append(summary)
    parts = desc.get("parts") or []
    if parts:
        names = [p.get("id", "?") for p in parts]
        shown = ", ".join(names[:6])
        if len(names) > 6:
            shown += f" and {len(names) - 6} more"
        noun = "part" if len(parts) == 1 else "parts"
        lines.append(f"{len(parts)} {noun}: {shown}")
    return "\n".join(lines)


def summarize(desc: dict) -> str:
    """Render a plain-English summary - this is what the user approves."""
    lines = [f"{desc['name']}  [{desc['kind']}]"]
    if desc.get("summary"):
        lines.append(desc["summary"])
    style = desc.get("style") or {}
    if style:
        tokens = ", ".join(f"{k}={v}" for k, v in sorted(style.items()))
        lines.append(f"Style: {tokens}")
    character = desc.get("character")
    if character:
        lines.append(f"Character: skin={character.get('skin')}, "
                     f"rig={character.get('rig', CHARACTER_DEFAULT_RIG)}")
    lines.append(f"Parts ({len(desc['parts'])}):")
    for part in desc["parts"]:
        params = {k: v for k, v in part.items() if k not in ("id", "type")}
        if isinstance(params.get("material"), dict):
            # object materials render as their breadcrumb (M1/M5),
            # not as a raw dict the user has to parse
            params["material"] = materials_mod.breadcrumb(
                params["material"])
        if isinstance(params.get("physics"), dict):
            # physics blocks render as one compact line (P2-14),
            # not as a raw dict either
            params["physics"] = physics_mod.summary_line(
                params["physics"])
        detail = ", ".join(f"{k}={v}" for k, v in sorted(params.items()))
        lines.append(f"  - {part['id']} ({part['type']})" + (f": {detail}" if detail else ""))
    if desc.get("cameras"):
        lines.append("Cameras (his angles, set in the render window):")
        for cam in desc["cameras"]:
            extra = ", ".join(
                f"{k}={cam[k]}" for k in
                ("lens_mm", "focus_distance_cm", "focus_target_cm",
                 "aperture_fstop", "clip_start_cm", "clip_end_cm",
                 "shift_x", "shift_y", "turntable_views")
                if k in cam)
            lines.append(f"  - {cam['name']}: at {cam.get('position_cm')} "
                         f"looking at {cam.get('look_at_cm')}"
                         + (f" ({extra})" if extra else ""))
    lines.extend(domains_mod.summary_lines(desc))
    if desc.get("constraints"):
        lines.append("Constraints (machine-checked):")
        for con in desc["constraints"]:
            bits = " ".join(f"{k}={v}" for k, v in con.items())
            lines.append(f"  - {bits}")
    if desc.get("budget"):
        lines.append("Budget: " + ", ".join(f"{k}<={v}" for k, v in sorted(desc["budget"].items())))
    if desc.get("rubric"):
        lines.append("Judged on:")
        for item in desc["rubric"]:
            lines.append(f"  - {item}")
    return "\n".join(lines)
