"""The making engine, step one: Description File -> real 3D scene.

Generates Blender Python scripts from the description (parts become real
meshes at true scale, cameras come from the description's own `cameras`,
lights from the style), runs Blender headless, and collects the outputs:

    <slug>.blend            the scene, openable in Blender
    <slug>.glb              the model, for Unreal / the web / anywhere
    render-<camera>.png     one render per saved camera + an auto iso
    <slug>.blender.py       the exact build script (kept, auditable)
    <slug>.render.py        the exact render script (kept, auditable)

Fail-loud contract: if Blender is not installed, this raises with a plain
message and the job fails - it never pretends a scene was built.

Two phases (v1.6, P3): the BUILD script makes the scene (geometry,
materials, stats, LODs, collision, GLB, .blend) and the RENDER script
opens the saved .blend and renders the cameras. A render-engine
fallback re-runs renders only - the build is not repeated.

Rendering tries EEVEE first (fast) and falls back to Cycles CPU when the
EEVEE renders do not land (headless machines without a GPU context),
which is recorded in the outputs note file. Before the full run, a
tiny EEVEE probe (v1.6, P4) decides whether EEVEE can run at all on
this machine, so a dead EEVEE never burns its full timeout.

A job that carries a real mesh (cloud-mesh GLB, or an ingested .glb /
.obj / .fbx / .stl - v1.6, T21/T30) imports that mesh into the build
instead of rebuilding its stand-in boxes: the ingested boxes measured
the mesh, the build uses the mesh itself.
"""
from __future__ import annotations

import copy
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from . import blender_domains as domains_mod
from . import live_sculpt
from . import live_work
from . import materials as materials_mod
from . import sculpt as sculpt_mod

from .expand import expand_parts
from .statue_geometry import custom_mesh
from .viewer import part_box, scene_data

# Same hues as the render window, so the window and the renders agree.
_PALETTE = ["#b0763a", "#7d8c5c", "#5c7d8c", "#8c5c74", "#a39a4f", "#6b5ca5",
            "#4f8c72", "#a55c4f", "#718355", "#946b54", "#546e7a", "#7a5c8f"]


def _slug(name: str) -> str:
    keep = [c.lower() if c.isalnum() else "-" for c in name]
    slug = "".join(keep).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug or "asset"


def _color_for(part_id: str, ptype: str) -> str:
    if ptype in ("floor", "ground"):
        return "#4a3d2c"
    h = 0
    for ch in part_id:
        h = (h * 31 + ord(ch)) % (2 ** 32)
    return _PALETTE[h % len(_PALETTE)]


def _hex_rgb(hex_color: str) -> tuple[float, float, float]:
    n = int(hex_color.lstrip("#"), 16)
    return ((n >> 16 & 255) / 255, (n >> 8 & 255) / 255, (n & 255) / 255)


# Named materials: color, metallic, roughness. A part's `material` field
# names one of these, or gives a raw "#hex" (matte, non-metal).
MATERIALS = {
    "wood": ("#7a5230", 0.0, 0.65),
    "dark_wood": ("#4e3421", 0.0, 0.7),
    "maple": ("#c9a36a", 0.0, 0.6),
    "mahogany": ("#5d2f22", 0.0, 0.55),
    "cream": ("#ece1c8", 0.0, 0.5),
    "plastic_black": ("#17181a", 0.0, 0.45),
    "metal": ("#b9bdc2", 0.9, 0.35),
    "black_metal": ("#2c2e30", 0.85, 0.4),
    "chrome": ("#d7dade", 1.0, 0.12),
    "gold": ("#c9a227", 1.0, 0.3),
    "brass": ("#a87f3f", 1.0, 0.35),
    "glass": ("#cfd8dc", 0.0, 0.08),
    "leather": ("#5a4030", 0.0, 0.8),
    "stone": ("#8d8578", 0.0, 0.9),
    "paper": ("#e8e2d2", 0.0, 0.95),
}


def resolve_material(part: dict) -> tuple[str, float, float]:
    """(hex color, metallic, roughness) for a part."""
    name = part.get("material")
    if isinstance(name, dict):
        # object form (v1.11, M1/M2): the style's base colour and
        # gloss-adjusted roughness; the metallic comes from the
        # resolved spec (metal styles are metallic, the rest are not)
        resolved = materials_mod.resolve_spec(name)
        return (materials_mod.spec_base_color(name),
                resolved.get("metallic", 0.0),
                resolved["roughness"])
    if isinstance(name, str) and name.startswith("#") and len(name) == 7:
        return name, 0.0, 0.8
    if isinstance(name, str) and name in MATERIALS:
        return MATERIALS[name]
    return _color_for(part.get("id", ""), part.get("type", "")), 0.0, 0.85


# Procedural surface textures, generated inside Blender from noise - no
# image files, so they cost no disk and run on a small PC. A part's
# `texture` field wins; otherwise the material implies one.
TEXTURE_BY_MATERIAL = {
    "wood": "wood_grain", "dark_wood": "wood_grain",
    "maple": "wood_grain", "mahogany": "wood_grain",
    "metal": "brushed_metal", "black_metal": "brushed_metal",
    "chrome": "brushed_metal", "brass": "brushed_metal", "gold": "brushed_metal",
    "leather": "worn_leather",
}


def resolve_texture(part: dict) -> str | None:
    """Procedural texture name for a part, or None for a flat material.
    An object material owns its own recipe (v1.11, M2), so it never
    takes the flat noise texture."""
    if isinstance(part.get("material"), dict):
        return None
    explicit = part.get("texture")
    if isinstance(explicit, str):
        return None if explicit == "none" else explicit
    return TEXTURE_BY_MATERIAL.get(part.get("material"))


def find_blender() -> str | None:
    """Locate a Blender executable: env override, PATH, the /opt home."""
    env = os.environ.get("DESIGNSHELL_BLENDER")
    if env and Path(env).exists():
        return env
    found = shutil.which("blender")
    if found:
        return found
    for cand in ("/opt/blender/blender", "/usr/bin/blender", "/snap/bin/blender"):
        if Path(cand).exists():
            return cand
    return None


def _grain_rotation(size_cm, flow: float) -> tuple[float, float, float]:
    """The Mapping rotation that runs the wood grain along the part's
    longest axis (v1.11, M2): the ring wave encircles texture Z, so
    the coordinates are rotated to put the longest part axis on Z.
    `flow` (0-1) blends the grain back toward the part's own Z axis.
    Verified against real renders in the v1.11 test suite."""
    x, y, z = (float(v) for v in size_cm)
    blend = math.pi / 2.0 * (1.0 - flow)
    if x >= y and x >= z:
        return (0.0, blend, 0.0)
    if y >= x and y >= z:
        return (blend, 0.0, 0.0)
    return (0.0, 0.0, 0.0)


def _face_frame(size_cm):
    """(rotation, row_axis, unit_axis) for a bond layout (M8): the
    Brick node reads texture X and Y, so the mapping rotation puts
    the part's largest face on texture XY. The row axis is the one
    the courses stack along (the block height), the unit axis the
    one the blocks run along (the block length). Axes are 0 (X) or
    1 (Y) into the separated texture vector."""
    x, y, z = (float(v) for v in size_cm)
    if z <= x and z <= y:
        # face XY (a floor): no rotation, rows stack along Y
        return (0.0, 0.0, 0.0), 1, 0
    if y <= x and y <= z:
        # face XZ (a wall): rotate about X, rows stack along Y
        return (math.pi / 2.0, 0.0, 0.0), 1, 0
    # face YZ (a wall facing X): rotate about Y, rows stack along X
    return (0.0, math.pi / 2.0, 0.0), 0, 1


def _chevron_fold_axis(size_cm):
    """Which texture axis the chevron fold runs on (M8): the face
    axis across the grain (texture Z holds the grain after the
    grain rotation). 0 is X, 1 is Y."""
    x, y, z = (float(v) for v in size_cm)
    order = sorted(((x, 0), (y, 1), (z, 2)), reverse=True)
    longest = order[0][1]
    second = order[1][1]
    if longest == 0:
        # rotation about Y: texture X is part Z, texture Y is part Y
        return 1 if second == 1 else 0
    if longest == 1:
        # rotation about X: texture X is part X, texture Y is part Z
        return 0 if second == 0 else 1
    # identity: texture axes are the part axes
    return 0 if second == 0 else 1


def _layout_rot_axis(size_cm, map_rot):
    """Which texture axis the wood layout rotation turns about
    (M8): the face normal in the texture frame. The grain rotation
    is a single-axis rotation, so the frame it is closer to (90
    degrees or identity) decides the mapping. A result of 2 (the
    grain axis itself, only when flow is high) falls back to 0:
    rotating about the grain axis would be a no-op, while any
    perpendicular axis tilts the grain visibly."""
    x, y, z = (float(v) for v in size_cm)
    smallest = min(((x, 0), (y, 1), (z, 2)))[1]
    rx, ry, _rz = map_rot
    if abs(ry) > math.pi / 4.0:
        # ~90 deg about Y: texture X is part Z, texture Y is part Y
        axis = 1 if smallest == 1 else 0
    elif abs(rx) > math.pi / 4.0:
        # ~90 deg about X: texture X is part X, texture Y is part Z
        axis = 0 if smallest == 0 else 1
    else:
        axis = smallest
    return axis if axis < 2 else 0


def _part_material_spec(src: dict, size_cm,
                        tier: str = "balanced") -> dict | None:
    """The resolved material spec for a part, or None for a string
    material. Adds the size-dependent geometry: the grain rotation
    (wood only), the bond face frame and prescale (bond layouts),
    and the chevron fold axis (chevron). The tier (v1.13, M13) is
    resolved into the spec so the recipe builds at the same tier the
    host predicted the node count for."""
    material = src.get("material")
    if not isinstance(material, dict):
        return None
    resolved = materials_mod.resolve_spec(material, tier)
    bond = resolved.get("bond")
    if resolved["family"] == "wood":
        resolved["map_rot"] = _grain_rotation(size_cm, resolved["flow"])
        if resolved["layout"] in ("parquet", "herringbone"):
            resolved["layout_rot_axis"] = _layout_rot_axis(
                size_cm, resolved["map_rot"])
    elif bond:
        rot, row, unit = _face_frame(size_cm)
        resolved["map_rot"] = rot
        resolved["bond_row"] = row
        resolved["bond_unit"] = unit
        cs = resolved["coord_scale"]
        # The bond prescale is UNIFORM on the face axes (one cell
        # is one block height), so the Brick node's single Mortar
        # Size is the same real width on both axes. Basket weave
        # shows the brick's depth face, so its cell is one depth.
        if bond["kind"] == "basket_weave":
            cell_cm = materials_mod.BRICK_DEPTH_CM
            width = (materials_mod.BRICK_LENGTH_CM
                     / materials_mod.BRICK_DEPTH_CM)
        else:
            cell_cm = bond["height_cm"]
            width = bond["length_cm"] / bond["height_cm"]
        # The Brick node's Width runs along texture X: when the
        # blocks run along Y (a wall facing X), width and height
        # swap so the length still runs horizontally. Headers show
        # the brick's depth face (english/flemish only).
        if unit == 0:
            brick_width, row_height = width, 1.0
            header_width = (materials_mod.BRICK_DEPTH_CM
                            / bond["height_cm"])
            header_row_height = 1.0
        else:
            brick_width, row_height = 1.0, width
            header_width = 1.0
            header_row_height = (materials_mod.BRICK_DEPTH_CM
                                 / bond["height_cm"])
        resolved["bond_prescale"] = (
            1.0 / (cell_cm / 100.0 * cs),
            1.0 / (cell_cm / 100.0 * cs),
            1.0,
        )
        resolved["brick_width"] = brick_width
        resolved["row_height"] = row_height
        resolved["header_width"] = header_width
        resolved["header_row_height"] = header_row_height
        if bond["kind"] == "basket_weave":
            # Basket parity cells are one brick length square.
            basket = 1.0 / (materials_mod.BRICK_LENGTH_CM / 100.0 * cs)
            resolved["basket_prescale"] = (basket, basket, basket)
    else:
        resolved["map_rot"] = (0.0, 0.0, 0.0)
    if resolved["layout"] == "chevron":
        fold = _chevron_fold_axis(size_cm)
        cs = resolved["coord_scale"]
        cell = 1.0 / (resolved["chevron_cell_cm"] / 100.0 * cs)
        prescale = [1.0, 1.0, 1.0]
        prescale[fold] = cell
        prescale[2] = cell
        resolved["fold_axis"] = fold
        resolved["fold_prescale"] = tuple(prescale)
        resolved["fold_unscale"] = tuple(1.0 / v for v in prescale)
    return resolved


def build_payload(desc: dict, out_dir: Path, slug: str) -> dict:
    """The payload dict the build script embeds. Split out of
    generate_script (v1.7, T26) so the character exporter can reuse
    the same scene payload and add its character block to it."""
    data = scene_data(desc)
    style = desc.get("style", {}) or {}
    surface = str(style.get("surface", "#241d16"))
    # The material tier (v1.13, M13) rides the resolved "render"
    # block, like engine/resolution/samples; an absent or invalid
    # tier means Balanced (the render settings resolver guarantees a
    # valid tier on the build path, but the payload is also built
    # directly by the character exporter and the preview script).
    tier = str((desc.get("render") or {}).get("tier", "balanced"))
    if tier not in materials_mod.TIERS:
        tier = "balanced"
    src_by_id = {p["id"]: p for p in expand_parts(desc)}
    parts = []
    for box in data["boxes"]:
        src = src_by_id.get(box["id"], {})
        color, metallic, roughness = resolve_material(src)
        parts.append({
            "id": box["id"], "type": box["type"],
            "min": box["min"], "size": box["size"],
            "shape": src.get("shape", "box"),
            "profile": src.get("profile_cm"),
            "path": src.get("path_cm"),
            "radius": src.get("radius_cm", 2),
            "bevel": src.get("bevel_cm"),
            # Car-body vocabulary (v1.19, C1/C2/C4): the profile
            # sweep's taper, the wedge's high-edge flip, and the
            # boolean cutters. They ride from the EXPANDED part, so
            # repeat/mirror copies carry their own moved cutters.
            "taper": src.get("taper"),
            "flip_x": bool(src.get("flip_x")),
            "subtract": src.get("subtract"),
            "sculpt": copy.deepcopy(src.get("sculpt") or []),
            "sculpt_resolution": src.get(
                "sculpt_resolution", sculpt_mod.DEFAULT_RESOLUTION),
            # Shards and swirls are generated once in
            # statue_geometry.py. Blender, the viewport, and the
            # budget estimate all use that exact mesh.
            "custom_mesh": custom_mesh(box["min"], box["size"], src),
            "texture": resolve_texture(src),
            "color": color, "metallic": metallic, "roughness": roughness,
            "glass": src.get("material") == "glass",
            "stage": src.get("stage", "anatomy"),
            "glow": box["type"] in ("lamp", "light", "lantern"),
            "light": copy.deepcopy(src.get("light")),
            "material_spec": _part_material_spec(src, box["size"], tier),
        })
    for _built in parts:
        _built["bevel_work"] = _bevel_work(_built)
    cameras = domains_mod.expand_cameras(data["cameras"])
    b = data["bounds"]
    span = b["span"] / 100.0
    center = [v / 100.0 for v in b["center"]]
    iso_pos = [center[0] - span * 0.85, center[1] - span * 1.15, center[2] + span * 0.8]
    cameras.append({"name": "Iso (auto)", "position_cm": [v * 100 for v in iso_pos],
                    "look_at_cm": list(b["center"])})
    for cam in cameras:  # one slug rule, shared by script + exporter
        cam["file"] = "render-" + _slug(str(cam["name"])) + ".png"
    mesh = _resolve_mesh_file(desc, out_dir)
    built_parts = [x for x in parts
                   if not (mesh and x.get("type") == "imported")]
    lights = domains_mod.resolved_lights(desc, built_parts)
    payload = {
        "parts": parts, "cameras": cameras, "lights": lights,
        "scene_work": domains_mod.scene_work(
            desc, built_parts, cameras, lights),
        "surface": surface,
        "out": str(out_dir), "slug": slug,
        "game_ready": bool(desc.get("game_ready")),
        "res": int((desc.get("budget", {}) or {}).get("preview_px", 640)),
    }
    # The real mesh behind this job, if it has one (T21/T30): the build
    # imports the mesh itself and skips its stand-in boxes. A missing
    # mesh file fails here, loudly, before Blender starts.
    payload["mesh_file"] = str(mesh[0]) if mesh else None
    payload["mesh_format"] = mesh[1] if mesh else None
    payload["mesh_scale"] = mesh[2] if mesh else 1.0
    payload.update(_live_payload_fields(None, None, "blender-build"))
    return payload


def _part_role(part: dict) -> str:
    if part.get("type") == "display_base":
        return "presentation"
    if part.get("stage") in ("detail", "effects"):
        return str(part["stage"])
    return "form"


# One spatial cluster holds at most this many parts. Three is a work
# size, not a worker cap: more parts make more duplicate workers in
# more places, with no ceiling on how many workers a stage plans.
# How many of them run at the same moment is the RAM gate's job.
SWARM_CLUSTER_PARTS = 3
# Measured on the verification machine (2026-12-15): a headless
# Blender worker sat at 243 MB RSS, of which 99 MB was anonymous and
# the rest file pages shared with every other Blender process or
# reclaimable. Reserving the full RSS per duplicate would charge
# the shared binary once per worker; 200 MB covers the private
# memory plus a small scene with room to spare. Whole-scene workers
# (assembly, measure, LOD, model export) reserve more, and renders
# more again, because Cycles holds the scene plus its tiles.
SWARM_WORKER_RAM_MB = 200
SWARM_SCENE_RAM_MB = 320
SWARM_RENDER_RAM_MB = 600
SWARM_RAM_RESERVE_MB = 512

# Which real setting or job domain each worker role owns. Settings
# with no backend work in a stage (style accent and text colours,
# tags, summary, keys, workspace and engine tabs, a sharp
# bevel_cm of 0, repeat and mirror once expansion has placed the
# copies) get no worker and no arrow.
SWARM_SETTING_MAP = {
    "shape, size, position, profile, path, taper, shard and swirl "
    "settings": "form, detail, effects or presentation, by part stage",
    "sculpt pull, push, carve, crease, smooth, detail and "
    "sculpt_resolution": "sculpt, one worker per tool and place, "
    "then one deterministic merge per cluster",
    "bevel_cm and default box softening": "bevel",
    "colour, metallic, roughness, glass and glow emission": "color",
    "object material family, layout, wear, bump, displacement "
    "and material tier": "materials",
    "procedural texture": "textures",
    "subtract cutters": "cuts",
    "sun, key, fill, rim, practical and lamp lights, world, fog "
    "and exposure": "lighting, one worker per light plus "
    "environment when written",
    "cameras, lens, focus, clip, shift and turntable views":
        "camera, one worker per camera or view",
    "animation timeline and keyframed channels":
        "animation, one worker per channel",
    "rigging armature bones and weights": "rigging, one per bone",
    "shader node wiring": "wiring, one per chain",
    "geometry node groups": "geometry-nodes, one per group",
    "Blender constraints": "constraints, one per constraint",
    "drivers": "drivers, one per driver",
    "UV unwrap": "uvs, one per part",
    "subdivision, mirror, array, solidify and wireframe modifiers":
        "modifiers, one per modifier",
    "shape keys": "shape-keys, one per key",
    "particles": "particles, one per system",
    "rigid bodies": "physics, one per body",
    "compositing glare and denoise": "compositing, one per effect",
    "view transform, look and gamma": "color-management",
    "imported mesh file": "mesh",
    "game_ready collision boxes": "collision",
    "style surface and merging the worker scenes": "assembly",
    "mesh measurement and stats": "measure",
    "game_ready LOD exports": "lod1 and lod2",
    "model GLB": "model-export",
    "render engine, resolution, samples and denoise":
        "render, one worker per camera",
    "part physics and mass": "physics",
    "constraints, budget and output checks": "checks",
    "game_ready gate": "game-ready",
    "rubric and critic reference": "critic",
    "Library filing": "library",
}


def _part_center(part: dict) -> list[float]:
    return [part["min"][i] + part["size"][i] / 2 for i in range(3)]


def _spatial_clusters(parts: list[dict]) -> list[list[dict]]:
    """Split parts into nearby clusters by repeated median cuts.

    The widest axis of the part centres is cut at its median until
    every cluster is a small local group, so duplicate workers take
    different spaces of the model instead of arbitrary slices of a
    list. Part order inside a cluster stays the description order.
    """
    order = {id(part): index for index, part in enumerate(parts)}

    def split(group):
        if len(group) <= SWARM_CLUSTER_PARTS:
            return [group]
        centers = [_part_center(part) for part in group]
        spreads = [max(c[i] for c in centers) - min(c[i] for c in centers)
                   for i in range(3)]
        axis = spreads.index(max(spreads))
        ranked = sorted(group, key=lambda p: (_part_center(p)[axis],
                                              str(p["id"])))
        half = len(ranked) // 2
        return split(ranked[:half]) + split(ranked[half:])

    if not parts:
        return []
    return [sorted(cluster, key=lambda p: order[id(p)])
            for cluster in split(list(parts))]


def _cluster_by(items, center_of, most=SWARM_CLUSTER_PARTS):
    """Nearby items by repeated median cuts, order preserved."""
    order = {id(item): i for i, item in enumerate(items)}

    def split(group):
        if len(group) <= most:
            return [group]
        centers = [center_of(item) for item in group]
        spreads = [max(c[i] for c in centers) - min(c[i] for c in centers)
                   for i in range(3)]
        axis = spreads.index(max(spreads))
        ranked = sorted(group, key=lambda x: (center_of(x)[axis],
                                              order[id(x)]))
        half = len(ranked) // 2
        return split(ranked[:half]) + split(ranked[half:])

    if not items:
        return []
    return [sorted(c, key=lambda x: order[id(x)])
            for c in split(list(items))]


def _region_name(cluster: list[dict], everything: list[dict]) -> str:
    """Plain place words for a cluster: left, back, high, centre."""
    centers = [_part_center(part) for part in everything] or [[0, 0, 0]]
    mine = [_part_center(part) for part in cluster]
    words = (("left", "right"), ("front", "back"), ("low", "high"))
    offsets = []
    for axis in range(3):
        lo = min(c[axis] for c in centers)
        hi = max(c[axis] for c in centers)
        if hi <= lo:
            continue
        middle = (lo + hi) / 2
        at = sum(c[axis] for c in mine) / len(mine)
        offsets.append((abs(at - middle) / ((hi - lo) / 2),
                        words[axis][0] if at < middle else words[axis][1]))
    named = [word for strength, word in
             sorted(offsets, reverse=True) if strength >= 0.25][:2]
    return "-".join(named) if named else "center"


def _bevel_work(part: dict) -> bool:
    """True when Blender really adds a bevel modifier to this part.

    An explicit positive bevel_cm always does. With no bevel_cm,
    only the plain-box fallback is softened, and only when it is not
    a floor and not too thin. A sharp bevel_cm of 0 is no work.
    """
    bevel = part.get("bevel")
    if bevel is not None:
        return float(bevel) > 0
    shape = part.get("shape", "box")
    shaped = ((shape in ("extrude", "profile", "lathe")
               and part.get("profile"))
              or shape in ("wedge", "cylinder", "sphere")
              or (shape == "tube" and part.get("path"))
              or (shape in ("shard", "swirl") and part.get("custom_mesh")))
    return (not shaped and part.get("type") not in ("floor", "ground")
            and min(part["size"]) > 3.0)


def swarm_groups(payload: dict) -> list[dict]:
    """The worker graph: one real process per setting domain.

    Geometry is split by part stage and then into spatial clusters,
    so form, detail, and effects each get as many duplicate workers
    as their parts need, each in its own place. Every cluster then
    keeps Blender's exact order as a chain of focused workers:
    shape, clay sculpting, bevel and edges, color, material
    recipes, procedural
    textures, boolean cuts. A domain worker exists only when its
    cluster has that work, loads the previous worker's scene, and
    saves its own, so no two processes ever write one file and the
    result matches a sequential build. Lighting, one worker per
    camera, an imported mesh, and collision boxes need no cluster,
    so they run beside the chains. Assembly merges the finished
    scenes; measure, each LOD, and the model export then read that
    one scene in parallel.
    """
    groups: list[dict] = []

    def add(lane, role, mode, parts=(), cameras=(), depends=(),
            inputs=(), cluster=None, ram=SWARM_WORKER_RAM_MB, sun=False,
            strokes=(), delta_lanes=(), lights=(), work=(),
            setting_lanes=()):
        groups.append({
            "lane": lane, "role": role, "mode": mode,
            "parts": list(parts), "cameras": list(cameras),
            "depends_on": list(depends), "input_lanes": list(inputs),
            "cluster": cluster, "ram_mb": int(ram), "sun": bool(sun),
            "coordinator": live_work.coordinator_for_lane(lane),
            "sculpt_strokes": list(strokes),
            "sculpt_delta_lanes": list(delta_lanes),
            "lights": list(lights), "scene_work": list(work),
            "setting_lanes": list(setting_lanes),
        })
        return lane

    def unique(lane, seen):
        number, base = 2, lane
        while lane in seen:
            lane = f"{base}-{number}"
            number += 1
        seen.add(lane)
        return lane

    everything = list(payload["parts"])
    built = [part for part in everything
             if not (payload.get("mesh_file")
                     and part.get("type") == "imported")]
    final_lanes: list[str] = []
    for role in ("form", "detail", "effects", "presentation"):
        role_parts = [p for p in built if _part_role(p) == role]
        clusters = _spatial_clusters(role_parts)
        for index, cluster in enumerate(clusters, start=1):
            lane = (role if len(clusters) == 1 else
                    f"{role}-{_region_name(cluster, role_parts)}-{index}")
            add(lane, role, "geometry", cluster, cluster=lane)
            previous = lane
            strokes = [{"part_id": part["id"], "index": i, "stroke": op}
                       for part in cluster
                       for i, op in enumerate(part.get("sculpt") or [])]
            if strokes:
                # The sculpting coordinator's duplicates: one worker
                # per tool and place, all reading the same clay and
                # writing only their own vertex deltas. One merge
                # worker then applies every delta in plan order, so
                # two workers never write one mesh.
                sculpt_lanes = []
                for tool in sculpt_mod.TOOLS:
                    mine = [x for x in strokes
                            if x["stroke"].get("tool") == tool]
                    places = _cluster_by(
                        mine,
                        lambda x: sculpt_mod.stroke_center_cm(x["stroke"]))
                    for n, place in enumerate(places, start=1):
                        sculpt_lane = f"sculpt-{tool}-{lane}"
                        if len(places) > 1:
                            sculpt_lane += f"-{n}"
                        touched = [p for p in cluster if p["id"] in
                                   {x["part_id"] for x in place}]
                        sculpt_lanes.append(add(
                            sculpt_lane, "sculpt", "sculpt", touched,
                            depends=[lane], inputs=[lane], cluster=lane,
                            strokes=place))
                sculpted = [p for p in cluster if p.get("sculpt")]
                previous = add(
                    f"sculpt-merge-{lane}", "sculpt", "sculpt_merge",
                    sculpted, depends=sculpt_lanes, inputs=[lane],
                    cluster=lane, delta_lanes=sculpt_lanes)
            domains = (
                ("bevel", [p for p in cluster if _bevel_work(p)]),
                ("color", list(cluster)),
                ("materials", [p for p in cluster
                               if p.get("material_spec")]),
                ("textures", [p for p in cluster if p.get("texture")]),
                ("cuts", [p for p in cluster if p.get("subtract")]),
            )
            for mode, touched in domains:
                if not touched:
                    continue
                previous = add(f"{mode}-{lane}", mode, mode, touched,
                               depends=[previous], inputs=[previous],
                               cluster=lane)
            final_lanes.append(previous)

    if payload.get("mesh_file"):
        final_lanes.append(add("mesh", "mesh", "mesh"))

    seen = {group["lane"] for group in groups}
    # The lighting lead makes one real worker per light: the sun,
    # each key, fill, rim or practical, and each lamp in its own
    # place. Duplicate practicals are duplicate workers.
    for light in payload.get("lights") or []:
        role = _slug(str(light.get("role", "light")))
        lane = unique(
            f"lighting-{role}-{_slug(str(light['name']))}", seen)
        source = [x for x in built
                  if x["id"] == light.get("source_part")]
        final_lanes.append(add(
            lane, "lighting", "lighting", source, lights=[light],
            sun=light.get("name") == "Sun"))
    for cam in payload.get("cameras") or []:
        lane = unique(f"camera-{_slug(str(cam['name']))}", seen)
        final_lanes.append(add(lane, "camera", "camera", cameras=[cam]))

    if payload.get("game_ready") and everything:
        add("collision", "collision", "collision", everything)
    add("assembly", "assembly", "assembly", depends=final_lanes,
        inputs=final_lanes, ram=SWARM_SCENE_RAM_MB)
    # Domains that need the built objects (bones, keyframes, node
    # chains, drivers, fog, compositing): each lead makes one worker
    # per bone, channel, chain or system. Each loads the assembled
    # scene, applies only its slice in Blender, and writes the
    # measured record; one apply worker then applies every record
    # in plan order, because world and scene settings cannot be
    # appended like objects.
    final = "assembly"
    work_lanes = []
    by_id = {x["id"]: x for x in everything}
    for item in payload.get("scene_work") or []:
        domain = item["domain"]
        lane = unique(
            f"{domain}-{_slug(item['label'])}-{item['index'] + 1}",
            seen)
        part = by_id.get(item.get("part_id"))
        work_lanes.append(add(
            lane, domain, "scene_work", [part] if part else [],
            depends=["assembly"], inputs=["assembly"], work=[item],
            ram=SWARM_SCENE_RAM_MB))
    if work_lanes:
        final = add("assembly-scene-settings", "assembly",
                    "scene_apply", depends=work_lanes,
                    inputs=["assembly"], setting_lanes=work_lanes,
                    ram=SWARM_SCENE_RAM_MB)
    add("measure", "measure", "measure", depends=[final],
        inputs=[final], ram=SWARM_SCENE_RAM_MB)
    if payload.get("game_ready"):
        for lane in ("lod1", "lod2"):
            add(lane, lane, lane, depends=[final],
                inputs=[final], ram=SWARM_SCENE_RAM_MB)
    add("model-export", "model-export", "export", depends=[final],
        inputs=[final], ram=SWARM_SCENE_RAM_MB)
    return groups


def swarm_ram_budget_mb(available_mb=None) -> int:
    """RAM the swarm may reserve, from the machine as it is now.

    The governor has already refused the job under its free-RAM
    floor before this runs. Of what is available, 512 MB stays with
    SKULLPT and the desktop and the rest is the budget workers
    reserve against; a worker that does not fit waits in the queue
    instead of swapping the PC. Where RAM cannot be read, two plain
    workers fit and no more is assumed.
    """
    from . import governor
    if available_mb is None:
        available_mb = governor.free_ram_mb()
    if available_mb is None:
        return 2 * SWARM_WORKER_RAM_MB
    return max(SWARM_WORKER_RAM_MB,
               int(available_mb) - SWARM_RAM_RESERVE_MB)


def swarm_worker_cap(available_mb=None, cores=None) -> int:
    """Plain build workers that fit the RAM budget at once.

    There is no worker ceiling and no core cap: Blender startup is
    much of a small worker's life and overlaps well, and the old
    three-worker ceiling was the arbitrary limit Joshua corrected.
    ``cores`` is accepted for old callers and deliberately unused;
    measured RAM, reserved per worker with backpressure, is the
    only gate. Whole-scene and render workers reserve more than a
    plain worker, so fewer of those run together.
    """
    del cores
    return max(1, swarm_ram_budget_mb(available_mb) // SWARM_WORKER_RAM_MB)


def _render_lane(cam: dict, seen: set) -> str:
    lane = f"render-{_slug(str(cam['name']))}"
    number = 2
    while lane in seen:
        lane = f"render-{_slug(str(cam['name']))}-{number}"
        number += 1
    seen.add(lane)
    return lane


def _group_output_tasks(group: dict) -> list[str]:
    mode = group["mode"]
    ids = [str(part["id"]) for part in group["parts"]]
    if mode == "geometry":
        return [f"part:{i}" for i in ids]
    if mode in ("bevel", "color", "cuts"):
        return [f"{mode}:{i}" for i in ids]
    if mode == "materials":
        return [f"material:{i}" for i in ids]
    if mode == "textures":
        return [f"texture:{i}" for i in ids]
    if mode == "lighting":
        return [f"light:{x['name']}" for x in group["lights"]]
    if mode == "scene_work":
        return [f"scene:{x['key']}" for x in group["scene_work"]]
    if mode == "scene_apply":
        return ["apply-scene-settings"]
    if mode == "camera":
        return [f"camera:{cam['name']}" for cam in group["cameras"]]
    if mode == "sculpt":
        return [f"sculpt:{x['part_id']}:{x['index']}"
                for x in group["sculpt_strokes"]]
    if mode == "sculpt_merge":
        return [f"sculpt-merge:{i}" for i in ids]
    if mode == "collision":
        return ["export-collision"]
    return {"mesh": ["import-mesh"], "assembly": ["save-blend"],
            "measure": ["measure"], "lod1": ["export-lod1"],
            "lod2": ["export-lod2"], "export": ["export-glb"]}[mode]


def coordinator_plan(groups: list[dict]) -> dict:
    """The whole hierarchy in one plain record.

    One main coordinator for the job, one coordinator for each
    setting that has work, and only the workers that setting made
    for this model. A small job therefore has a small swarm and a
    big detailed job a bigger one, with no fixed counts anywhere.
    """
    settings = {}
    for group in groups:
        name = group.get("coordinator") or \
            live_work.coordinator_for_lane(group["lane"])
        settings.setdefault(name, {
            "coordinator": name,
            "label": live_work.coordinator_label(name),
            "workers": []})["workers"].append(group["lane"])
    return {"main_coordinator": "main",
            "settings": list(settings.values()),
            "coordinators": [dict(x) for x in domains_mod.COORDINATORS],
            "idle_coordinators": [
                x["key"] for x in domains_mod.COORDINATORS
                if x["key"] not in settings]}


def live_work_plan(desc: dict, out_dir: Path | None = None) -> list[dict]:
    """The swarm plan: every worker, its tasks, and its dependencies.

    This reads the same payload as the generated scripts, so part,
    cutter, camera, export, and render identities cannot drift from
    the work Blender actually receives.
    """
    payload = build_payload(desc, out_dir or Path("."), _slug(desc["name"]))
    tasks: list[dict] = []
    groups = swarm_groups(payload)
    outputs = {group["lane"]: _group_output_tasks(group)
               for group in groups}
    last_for_part: dict[str, str] = {}
    for group in groups:
        lane, mode = group["lane"], group["mode"]
        waiting = [task_id for dep in group["depends_on"]
                   for task_id in outputs[dep]]
        location = None
        if mode == "sculpt" and group["sculpt_strokes"]:
            location = sculpt_mod.stroke_center_cm(
                group["sculpt_strokes"][0]["stroke"])
        elif mode == "scene_work" and group["scene_work"]:
            location = group["scene_work"][0].get("location_cm")
        elif mode == "lighting" and group["lights"]:
            light = group["lights"][0]
            location = (light.get("position_cm")
                        if light.get("type") != "sun" else None)
        elif group["parts"]:
            location = _part_center(group["parts"][0])
        elif group["cameras"]:
            location = group["cameras"][0]["position_cm"]
        tasks.append(live_work.task(
            f"worker:{lane}", "process",
            f"{live_work.lane_label(lane)} worker starting Blender", lane,
            part_id=(group["parts"][0]["id"] if location and group["parts"]
                     else None),
            location_cm=location, spatial=location is not None,
            depends_on=waiting))
        tasks.append(live_work.task(
            f"setup:{lane}", "scene",
            f"{live_work.lane_label(lane)} setting up its scene", lane,
            depends_on=[f"worker:{lane}"]))
        setup = f"setup:{lane}"

        def part_task(task_id, kind, label, part, extra=()):
            tasks.append(live_work.task(
                task_id, kind, label, lane, part_id=part["id"],
                location_cm=_part_center(part), spatial=True,
                depends_on=[setup, *extra]))

        if mode == "geometry":
            for part in group["parts"]:
                if part["type"] == "display_base":
                    label = f"Build display base {part['id']}"
                elif part.get("stage") == "effects":
                    label = f"Build effects part {part['id']}"
                elif part.get("stage") == "detail":
                    label = f"Build detail part {part['id']}"
                else:
                    label = f"Build part {part['id']}"
                part_task(f"part:{part['id']}", "part", label, part)
                last_for_part[part["id"]] = f"part:{part['id']}"
        elif mode == "sculpt":
            by_id = {p["id"]: p for p in group["parts"]}
            for stroke in group["sculpt_strokes"]:
                part = by_id[stroke["part_id"]]
                tool = stroke["stroke"]["tool"]
                tasks.append(live_work.task(
                    f"sculpt:{part['id']}:{stroke['index']}", "sculpt",
                    f"Sculpt {tool} on {part['id']}", lane,
                    part_id=part["id"],
                    location_cm=sculpt_mod.stroke_center_cm(
                        stroke["stroke"]),
                    spatial=True,
                    depends_on=[setup, f"part:{part['id']}"]))
        elif mode == "sculpt_merge":
            for part in group["parts"]:
                part_task(f"sculpt-merge:{part['id']}", "sculpt",
                          f"Merge sculpting on {part['id']}", part,
                          waiting)
                last_for_part[part["id"]] = f"sculpt-merge:{part['id']}"
        elif mode in ("bevel", "color", "materials", "textures", "cuts"):
            words = {
                "bevel": ("bevel", "Soften edges on {}"),
                "color": ("color", "Color {}"),
                "materials": ("material", "Make material for {}"),
                "textures": ("texture", "Texture {}"),
                "cuts": ("cuts", "Cut openings in {}"),
            }[mode]
            for part in group["parts"]:
                before = last_for_part.get(part["id"])
                task_id = f"{words[0]}:{part['id']}"
                part_task(task_id, mode, words[1].format(part["id"]), part,
                          [before] if before else [])
                last_for_part[part["id"]] = task_id
        elif mode == "lighting":
            for light in group["lights"]:
                place = (light.get("position_cm")
                         if light.get("type") != "sun" else None)
                tasks.append(live_work.task(
                    f"light:{light['name']}", "lighting",
                    f"Place {light.get('role', 'light')} light "
                    f"{light['name']}", lane,
                    part_id=light.get("source_part"),
                    location_cm=place, spatial=place is not None,
                    depends_on=[setup]))
        elif mode == "scene_work":
            for item in group["scene_work"]:
                tasks.append(live_work.task(
                    f"scene:{item['key']}", item["domain"],
                    item["label"], lane, part_id=item.get("part_id"),
                    location_cm=item.get("location_cm"),
                    spatial=item.get("location_cm") is not None,
                    depends_on=[setup, *waiting]))
        elif mode == "scene_apply":
            tasks.append(live_work.task(
                "apply-scene-settings", "assembly",
                "Apply scene settings in order", lane,
                depends_on=[setup, *waiting]))
        elif mode == "camera":
            for cam in group["cameras"]:
                tasks.append(live_work.task(
                    f"camera:{cam['name']}", "camera",
                    f"Place camera {cam['name']}", lane,
                    location_cm=cam["position_cm"], spatial=True,
                    depends_on=[setup]))
        elif mode == "mesh":
            tasks.append(live_work.task(
                "import-mesh", "mesh", "Import the scene mesh", lane,
                depends_on=[setup]))
        elif mode == "collision":
            for part in group["parts"]:
                part_task(f"collision:{part['id']}", "collision",
                          f"Collision box for {part['id']}", part)
            tasks.append(live_work.task(
                "export-collision", "export", "Export collision boxes",
                lane, depends_on=[f"collision:{p['id']}"
                                  for p in group["parts"]]))
        elif mode == "assembly":
            tasks.append(live_work.task(
                "assembly", "assembly", "Assemble the swarm scenes", lane,
                depends_on=[setup, *waiting]))
            tasks.append(live_work.task(
                "save-blend", "export", "Save the Blender scene", lane,
                depends_on=["assembly"]))
        elif mode == "measure":
            tasks.append(live_work.task(
                "measure", "measure", "Measure the built meshes", lane,
                depends_on=[setup, *waiting]))
        elif mode in ("lod1", "lod2"):
            tasks.append(live_work.task(
                f"export-{mode}", "export",
                f"Export LOD {mode[-1]}", lane,
                depends_on=[setup, *waiting]))
        elif mode == "export":
            tasks.append(live_work.task(
                "export-glb", "export", "Export the model", lane,
                depends_on=[setup, *waiting]))

    build_done = [task_id for group in groups
                  if group["mode"] in ("assembly", "scene_apply",
                                       "measure", "lod1",
                                       "lod2", "export", "collision")
                  for task_id in outputs[group["lane"]]]
    tasks.append(live_work.task(
        "render-engine", "render_setup", "Choose the render engine",
        "blender_render", depends_on=build_done))
    seen: set = set()
    for cam in payload["cameras"]:
        lane = _render_lane(cam, seen)
        tasks.append(live_work.task(
            f"worker:{lane}", "process",
            f"{live_work.lane_label(lane)} worker starting Blender", lane,
            location_cm=cam["look_at_cm"], spatial=True,
            depends_on=["render-engine"]))
        tasks.append(live_work.task(
            f"open-render:{cam['file']}", "render_setup",
            f"Open the scene for {cam['name']}", lane,
            depends_on=[f"worker:{lane}"]))
        tasks.append(live_work.task(
            f"render:{cam['file']}", "render", f"Render {cam['name']}",
            lane, location_cm=cam["look_at_cm"], spatial=True,
            depends_on=[f"open-render:{cam['file']}"]))
    return tasks


def _live_payload_fields(context, tasks, source: str) -> dict:
    return {
        "live_context": context,
        "live_tasks": {str(item["id"]): item for item in (tasks or [])},
        "live_source": source,
    }


def render_build_template(payload: dict) -> str:
    """Fill the build template with a payload (v1.7, T26): the payload
    dict first, then the surface colour as an RGB tuple. Same two
    replaces, same order as generate_script always did."""
    script = _BUILD_TEMPLATE.replace("__PAYLOAD__", repr(payload))
    script = script.replace("__SCULPT_SOURCE__",
                            sculpt_mod.template_source())
    script = script.replace("__DOMAIN_SOURCE__",
                            domains_mod.BLENDER_SOURCE)
    script = script.replace("__LIVE_EVENT_HELPER__", _LIVE_EVENT_TEMPLATE)
    return script.replace("__SURFACE__", repr(_hex_rgb(payload["surface"])))


def generate_script(desc: dict, out_dir: Path, slug: str,
                    live_context=None, live_tasks=None) -> str:
    """Build the Blender Python script for a description. Pure function."""
    payload = build_payload(desc, out_dir, slug)
    payload.update(_live_payload_fields(
        live_context, live_tasks, "blender-build"))
    return render_build_template(payload)


def _resolve_mesh_file(desc: dict, out_dir: Path):
    """The real mesh behind this job, if it has one: (path, format, scale).

    From the description's "mesh" block (T30 ingest) or, for a cloud-mesh
    job, its "cloud_mesh" record (T21). The file may be named relative to
    the job folder (cloud GLB, ingested copy), to the workspace
    (workspace/meshes/...) or absolute; the first existing candidate
    wins. A missing file is NOT silent - this raises with a plain
    message naming it. Returns None when the job has no mesh at all
    (a built-from-parts job).
    """
    mesh = desc.get("mesh") or {}
    if mesh.get("file"):
        name, fmt = mesh["file"], mesh.get("format", "glb")
        scale = mesh.get("import_scale", 1.0)
    elif (desc.get("cloud_mesh") or {}).get("glb"):
        name, fmt = desc["cloud_mesh"]["glb"], "glb"
        scale = 1.0
    else:
        return None
    if not isinstance(scale, (int, float)) or scale <= 0:
        scale = 1.0
    # out_dir is <workspace>/jobs/<slug>/output: parent is the job
    # folder, parent.parent.parent is the workspace root. The job
    # folder wins (v1.9, N7); the launch directory is never a
    # candidate - a stray same-named file there must not shadow the
    # job's own mesh.
    path = Path(name)
    if path.is_absolute():
        candidates = [path]
    else:
        candidates = [out_dir.parent / name,
                      out_dir.parent.parent.parent / name]
    for cand in candidates:
        if cand.exists():
            return cand, fmt, float(scale)
    raise RuntimeError(
        f"The mesh file for this job is missing: {name}. "
        "The mesh was recorded when the job was made, but the file is "
        "no longer there - re-ingest the asset or rebuild the job from "
        "its description.")


def generate_render_script(desc: dict, out_dir: Path, slug: str,
                           live_context=None, live_tasks=None,
                           cameras=None, start_task=None, open_task=None,
                           render_threads=None, source="blender-render") -> str:
    """The RENDER script (P3): opens the .blend the build script saved
    and renders every camera in it. The engine comes from the DS_ENGINE
    environment variable (set by the caller); resolution, samples and
    denoise come from the description's resolved "render" block, with
    the pre-v1.6 budget.preview_px as the resolution fallback."""
    data = scene_data(desc)
    if cameras is None:
        cameras = [{"name": cam["name"],
                    "file": "render-" + _slug(str(cam["name"])) + ".png"}
                   for cam in domains_mod.expand_cameras(data["cameras"])
                   + [{"name": "Iso (auto)"}]]
    render = desc.get("render") or {}
    res = render.get("resolution_px")
    if not isinstance(res, int):
        res = int((desc.get("budget", {}) or {}).get("preview_px", 640))
    payload = {
        "out": str(out_dir), "slug": slug, "cameras": cameras,
        "res": res, "samples": render.get("samples", 24),
        "denoise": bool(render.get("denoise", False)),
        "start_task": start_task, "open_task": open_task,
        "render_threads": render_threads,
    }
    payload.update(_live_payload_fields(
        live_context, live_tasks, source))
    script = _RENDER_TEMPLATE.replace("__PAYLOAD__", repr(payload))
    return script.replace("__LIVE_EVENT_HELPER__", _LIVE_EVENT_TEMPLATE)


_PROBE_SCRIPT = '''
import bpy, os, sys
bpy.ops.mesh.primitive_cube_add(size=1)
bpy.ops.object.camera_add(location=(3, -3, 2))
cam = bpy.context.active_object
cam.rotation_euler = (1.0, 0.0, 0.785)
bpy.context.scene.camera = cam
scene = bpy.context.scene
scene.render.engine = "BLENDER_EEVEE_NEXT"
scene.render.resolution_x = 64
scene.render.resolution_y = 64
scene.render.filepath = os.path.join(sys.argv[sys.argv.index("--") + 1], "probe.png")
bpy.ops.render.render(write_still=True)
print("DS_PROBE_OK")
'''


def probe_engine(exe: str, timeout: int = 60, cancel=None) -> str:
    """Ask Blender whether EEVEE can render headless on this machine
    (v1.6, P4): one cube, one 64 px render, 60 seconds. Returns
    "BLENDER_EEVEE_NEXT" when the probe render lands, "CYCLES" when
    it does not - a failed probe is information, not an error, so it
    never raises; the full run simply starts with Cycles. A set
    `cancel` event is the one exception: it kills the probe and
    raises governor.Cancelled, so a cancelled build never silently
    starts a full Cycles render (v1.9, N8)."""
    from . import governor, subproc

    try:
        with tempfile.TemporaryDirectory(prefix="skullpt-eevee-probe-") as tmp:
            script = Path(tmp) / "probe.py"
            script.write_text(_PROBE_SCRIPT)
            rc, out = subproc.run_cancellable(
                [exe, "--background", "--python", str(script), "--", tmp],
                timeout=timeout, cancel=cancel)
            if rc == 0 and "DS_PROBE_OK" in out \
                    and (Path(tmp) / "probe.png").exists():
                return "BLENDER_EEVEE_NEXT"
    except governor.Cancelled:
        raise
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "CYCLES"


def preview_material_script(spec: dict, out_dir: Path, slug: str,
                            tier: str = "draft") -> str:
    """A minimal Blender script: one sample slab with the material,
    one camera, one sun, a 128x96 render. Pure function. Previews
    use Draft (v1.13, M13) unless the caller asks otherwise: the
    dial needs fast feedback, and the tier is in the cache key."""
    desc = {
        "name": "material preview", "kind": "scene",
        "parts": [{"id": "preview_slab", "type": "prop", "shape": "box",
                   "position_cm": [-30, -20, 0], "size_cm": [60, 40, 4],
                   "material": spec}],
        "cameras": [], "constraints": [], "rubric": [],
        "budget": {"max_tris": 40000, "preview_px": 640},
        "render": {"tier": tier},
    }
    payload = build_payload(desc, out_dir, slug)
    return _PREVIEW_TEMPLATE.replace("__PAYLOAD__", repr(payload))


def render_material_preview(spec: dict, workspace, exe=None,
                            timeout: int = 180, tier: str = "draft") -> Path:
    """Render a 128x96 preview of a material spec, cached by spec
    hash and tier under the workspace (v1.11, M3; v1.13, M13 - the
    tier is in the cache key, so a Draft preview never serves a
    Balanced one, and pre-v1.13 cache entries are simply never hit).
    Returns the PNG path. Raises RuntimeError with a plain message
    when Blender is missing or the render does not land. The cache
    keeps the newest 20 previews."""
    from . import settings as settings_mod

    ws = Path(workspace)
    cache_dir = ws / materials_mod.PREVIEW_DIRNAME
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = f"{materials_mod.spec_hash(spec)}-{tier}"
    png = cache_dir / f"{key}.png"
    if png.exists():
        return png
    exe = exe or find_blender()
    if not exe:
        raise RuntimeError("Blender is not installed, so no preview "
                           "can be rendered.")
    existing = sorted(cache_dir.glob("*.png"),
                      key=lambda p: p.stat().st_mtime)
    while len(existing) >= materials_mod.PREVIEW_CACHE_LIMIT:
        existing.pop(0).unlink(missing_ok=True)
    # The remembered engine avoids a probe run per preview; a
    # machine that has never built probes once, like a build does.
    remembered = settings_mod.last_render_engine(ws).get("engine")
    engine = (remembered if remembered in ("BLENDER_EEVEE_NEXT",
                                           "CYCLES")
              else probe_engine(exe))
    with tempfile.TemporaryDirectory(prefix="skullpt-preview-") as tmp:
        tmp_path = Path(tmp)
        script_path = tmp_path / "preview.py"
        script_path.write_text(preview_material_script(spec, tmp_path,
                                                       key, tier))
        env = dict(os.environ, DS_ENGINE=engine)
        try:
            subprocess.run(
                [exe, "--background", "--factory-startup", "--python",
                 str(script_path)], env=env, capture_output=True,
                text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError("the preview render timed out")
        rendered = tmp_path / f"{key}.png"
        if not rendered.exists():
            raise RuntimeError("Blender ran but the preview did not "
                               "render")
        shutil.copyfile(rendered, png)
    return png


_LIVE_EVENT_TEMPLATE = r'''
import json as _ds_json
import os as _ds_os
import time as _ds_time
_DS_EVENT_SEQUENCE = [0]

def _ds_event(event, task_id=None, phase=None, detail=None):
    context = D.get("live_context")
    if not context:
        return
    planned = D.get("live_tasks") or {}
    if task_id and planned and task_id not in planned:
        return
    item = planned.get(task_id, {}) if task_id else {}
    _DS_EVENT_SEQUENCE[0] += 1
    row = {
        "job": context.get("job"), "stage": context.get("stage"),
        "attempt": context.get("attempt"), "event": event,
        "lane": item.get("lane"), "coordinator": item.get("coordinator"),
        "task_id": task_id,
        "task_kind": item.get("kind"), "label": item.get("label"),
        "part_id": item.get("part_id"),
        "location_cm": item.get("location_cm"),
        "spatial": bool(item.get("spatial")), "phase": phase,
        "detail": detail or "", "source": D.get("live_source", "blender"),
        "source_sequence": _DS_EVENT_SEQUENCE[0],
        "source_time": _ds_time.time(), "data": {"pid": _ds_os.getpid()},
    }
    print("SKULLPT_EVENT " + _ds_json.dumps(row, separators=(",", ":")),
          flush=True)
'''


_BUILD_TEMPLATE_HEAD = r'''
import bpy, math, os, json
from mathutils import Vector

D = __PAYLOAD__
OUT = D["out"]
os.makedirs(OUT, exist_ok=True)
__LIVE_EVENT_HELPER__
_ds_event("task_completed", D.get("start_task") or "start-blender")
_ds_event("task_started", D.get("setup_task") or "scene-setup")

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

# World: dark room tone from the style tokens.
world = bpy.data.worlds.new("DSWorld")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes["Background"]
sr, sg, sb = (max(0.0, min(1.0, float(c))) for c in __SURFACE__)
bg.inputs[0].default_value = (sr, sg, sb, 1.0)
bg.inputs[1].default_value = 0.6
_ds_event("task_completed", D.get("setup_task") or "scene-setup")
'''

# The material section, shared by the build script and the preview
# script (v1.11, M2/M3): one source of truth for make_material.
_MATERIAL_TEMPLATE = r'''
def _shade(hex_color, k):
    r = int(hex_color[1:3], 16) / 255.0 * k
    g = int(hex_color[3:5], 16) / 255.0 * k
    b = int(hex_color[5:7], 16) / 255.0 * k
    return (max(0.0, min(1.0, r)), max(0.0, min(1.0, g)), max(0.0, min(1.0, b)), 1.0)

_WEAR_GROUP = None

def _wear_group():
    """The shared SKULLPT Wear node group (v1.12, M9): one group per
    .blend, instanced by every worn material. 32 internal nodes
    (materials.WEAR_GROUP_NODE_COUNT). The group takes the base
    colour, base roughness, a coordinate vector and the ten wear
    amounts, and returns the worn colour and roughness. Wear that
    does not apply to a family is zeroed host-side, so a zero
    amount is a no-op pass, not a branch."""
    global _WEAR_GROUP
    if _WEAR_GROUP is not None:
        return _WEAR_GROUP
    grp = bpy.data.node_groups.new("SKULLPT Wear", "ShaderNodeTree")
    have_in = {s.name for s in grp.interface.items_tree
               if s.in_out == "INPUT"}
    have_out = {s.name for s in grp.interface.items_tree
                if s.in_out == "OUTPUT"}

    def _socket(name, io, stype):
        have = have_in if io == "INPUT" else have_out
        if name not in have:
            # Signature is new_socket(name, description="",
            # in_out=..., socket_type=...): everything after the
            # name must be a keyword (probed on Blender 4.5.9).
            grp.interface.new_socket(name, description="",
                                     in_out=io, socket_type=stype)

    _socket("Base Color", "INPUT", "NodeSocketColor")
    _socket("Base Roughness", "INPUT", "NodeSocketFloat")
    _socket("Vector", "INPUT", "NodeSocketVector")
    for _name in ("dirt", "grime", "edge_wear", "edge_width", "dust",
                  "wet", "moss", "rust", "chips", "scratches"):
        _socket(_name, "INPUT", "NodeSocketFloat")
    _socket("Color", "OUTPUT", "NodeSocketColor")
    _socket("Roughness", "OUTPUT", "NodeSocketFloat")
    nt = grp
    links = nt.links
    gin = nt.nodes.new("NodeGroupInput")
    gout = nt.nodes.new("NodeGroupOutput")
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    links.new(geo.outputs["Normal"], sep.inputs["Vector"])
    top_range = nt.nodes.new("ShaderNodeMapRange")
    top_range.inputs["From Min"].default_value = 0.5
    top_range.inputs["From Max"].default_value = 1.0
    top_range.inputs["To Min"].default_value = 0.0
    top_range.inputs["To Max"].default_value = 1.0
    links.new(sep.outputs["Z"], top_range.inputs["Value"])
    edge_range = nt.nodes.new("ShaderNodeMapRange")
    edge_range.inputs["From Min"].default_value = 0.0
    edge_range.inputs["To Min"].default_value = 0.0
    edge_range.inputs["To Max"].default_value = 1.0
    links.new(geo.outputs["Pointiness"], edge_range.inputs["Value"])
    edge_mult = nt.nodes.new("ShaderNodeMath")
    edge_mult.operation = "MULTIPLY"
    edge_mult.inputs[1].default_value = 0.8
    links.new(gin.outputs["edge_width"], edge_mult.inputs[0])
    edge_sub = nt.nodes.new("ShaderNodeMath")
    edge_sub.operation = "SUBTRACT"
    edge_sub.inputs[0].default_value = 1.0
    links.new(edge_mult.outputs["Value"], edge_sub.inputs[1])
    links.new(edge_sub.outputs["Value"], edge_range.inputs["From Max"])
    ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
    ao.inputs["Distance"].default_value = 1.0
    dep_noise = nt.nodes.new("ShaderNodeTexNoise")
    dep_noise.inputs["Scale"].default_value = 6.0
    dep_noise.inputs["Detail"].default_value = 3.0
    links.new(gin.outputs["Vector"], dep_noise.inputs["Vector"])
    dep_top = nt.nodes.new("ShaderNodeMath")
    dep_top.operation = "MULTIPLY"
    links.new(top_range.outputs["Result"], dep_top.inputs[0])
    links.new(dep_noise.outputs["Fac"], dep_top.inputs[1])
    dep_add = nt.nodes.new("ShaderNodeMath")
    dep_add.operation = "ADD"
    dep_add.use_clamp = True
    links.new(gin.outputs["dirt"], dep_add.inputs[0])
    links.new(gin.outputs["dust"], dep_add.inputs[1])
    dep_mask = nt.nodes.new("ShaderNodeMath")
    dep_mask.operation = "MULTIPLY"
    links.new(dep_top.outputs["Value"], dep_mask.inputs[0])
    links.new(dep_add.outputs["Value"], dep_mask.inputs[1])
    dep_mix = nt.nodes.new("ShaderNodeMix")
    dep_mix.data_type = "RGBA"
    dep_mix.inputs["B"].default_value = (0.35, 0.30, 0.25, 1.0)
    links.new(gin.outputs["Base Color"], dep_mix.inputs["A"])
    links.new(dep_mask.outputs["Value"], dep_mix.inputs["Factor"])
    grime_inv = nt.nodes.new("ShaderNodeMath")
    grime_inv.operation = "SUBTRACT"
    grime_inv.inputs[0].default_value = 1.0
    links.new(ao.outputs["AO"], grime_inv.inputs[1])
    grime_mask = nt.nodes.new("ShaderNodeMath")
    grime_mask.operation = "MULTIPLY"
    links.new(grime_inv.outputs["Value"], grime_mask.inputs[0])
    links.new(gin.outputs["grime"], grime_mask.inputs[1])
    grime_mix = nt.nodes.new("ShaderNodeMix")
    grime_mix.data_type = "RGBA"
    grime_mix.inputs["B"].default_value = (0.12, 0.11, 0.10, 1.0)
    links.new(dep_mix.outputs["Result"], grime_mix.inputs["A"])
    links.new(grime_mask.outputs["Value"], grime_mix.inputs["Factor"])
    moss_mask = nt.nodes.new("ShaderNodeMath")
    moss_mask.operation = "MULTIPLY"
    links.new(top_range.outputs["Result"], moss_mask.inputs[0])
    links.new(gin.outputs["moss"], moss_mask.inputs[1])
    moss_mix = nt.nodes.new("ShaderNodeMix")
    moss_mix.data_type = "RGBA"
    moss_mix.inputs["B"].default_value = (0.25, 0.35, 0.15, 1.0)
    links.new(grime_mix.outputs["Result"], moss_mix.inputs["A"])
    links.new(moss_mask.outputs["Value"], moss_mix.inputs["Factor"])
    rust_mask = nt.nodes.new("ShaderNodeMath")
    rust_mask.operation = "MULTIPLY"
    links.new(dep_noise.outputs["Fac"], rust_mask.inputs[0])
    links.new(gin.outputs["rust"], rust_mask.inputs[1])
    rust_mix = nt.nodes.new("ShaderNodeMix")
    rust_mix.data_type = "RGBA"
    rust_mix.inputs["B"].default_value = (0.45, 0.25, 0.12, 1.0)
    links.new(moss_mix.outputs["Result"], rust_mix.inputs["A"])
    links.new(rust_mask.outputs["Value"], rust_mix.inputs["Factor"])
    chip_ramp = nt.nodes.new("ShaderNodeValToRGB")
    chip_ramp.color_ramp.interpolation = "CONSTANT"
    chip_ramp.color_ramp.elements[0].position = 0.75
    chip_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    chip_ramp.color_ramp.elements[1].position = 0.85
    chip_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    links.new(dep_noise.outputs["Fac"], chip_ramp.inputs["Fac"])
    chip_mask = nt.nodes.new("ShaderNodeMath")
    chip_mask.operation = "MULTIPLY"
    links.new(chip_ramp.outputs["Color"], chip_mask.inputs[0])
    links.new(gin.outputs["chips"], chip_mask.inputs[1])
    chip_mix = nt.nodes.new("ShaderNodeMix")
    chip_mix.data_type = "RGBA"
    chip_mix.inputs["B"].default_value = (0.15, 0.13, 0.12, 1.0)
    links.new(rust_mix.outputs["Result"], chip_mix.inputs["A"])
    links.new(chip_mask.outputs["Value"], chip_mix.inputs["Factor"])
    scratch_wave = nt.nodes.new("ShaderNodeTexWave")
    scratch_wave.wave_type = "BANDS"
    scratch_wave.bands_direction = "X"
    scratch_wave.inputs["Scale"].default_value = 60.0
    links.new(gin.outputs["Vector"], scratch_wave.inputs["Vector"])
    scratch_mask = nt.nodes.new("ShaderNodeMath")
    scratch_mask.operation = "MULTIPLY"
    links.new(scratch_wave.outputs["Fac"], scratch_mask.inputs[0])
    links.new(gin.outputs["scratches"], scratch_mask.inputs[1])
    scratch_mix = nt.nodes.new("ShaderNodeMix")
    scratch_mix.data_type = "RGBA"
    scratch_mix.inputs["B"].default_value = (0.80, 0.78, 0.72, 1.0)
    links.new(chip_mix.outputs["Result"], scratch_mix.inputs["A"])
    links.new(scratch_mask.outputs["Value"], scratch_mix.inputs["Factor"])
    edge_mask = nt.nodes.new("ShaderNodeMath")
    edge_mask.operation = "MULTIPLY"
    links.new(edge_range.outputs["Result"], edge_mask.inputs[0])
    links.new(gin.outputs["edge_wear"], edge_mask.inputs[1])
    edge_mix = nt.nodes.new("ShaderNodeMix")
    edge_mix.data_type = "RGBA"
    edge_mix.inputs["B"].default_value = (0.85, 0.82, 0.75, 1.0)
    links.new(scratch_mix.outputs["Result"], edge_mix.inputs["A"])
    links.new(edge_mask.outputs["Value"], edge_mix.inputs["Factor"])
    links.new(edge_mix.outputs["Result"], gout.inputs["Color"])
    wet_mult = nt.nodes.new("ShaderNodeMath")
    wet_mult.operation = "MULTIPLY"
    wet_mult.inputs[1].default_value = 0.7
    links.new(gin.outputs["wet"], wet_mult.inputs[0])
    wet_sub = nt.nodes.new("ShaderNodeMath")
    wet_sub.operation = "SUBTRACT"
    wet_sub.inputs[0].default_value = 1.0
    links.new(wet_mult.outputs["Value"], wet_sub.inputs[1])
    rough_mult = nt.nodes.new("ShaderNodeMath")
    rough_mult.operation = "MULTIPLY"
    links.new(gin.outputs["Base Roughness"], rough_mult.inputs[0])
    links.new(wet_sub.outputs["Value"], rough_mult.inputs[1])
    links.new(rough_mult.outputs["Value"], gout.inputs["Roughness"])
    _WEAR_GROUP = grp
    return grp

def _parity_factor(nt, links, vec, prescale):
    """A 3-axis checkerboard parity (M8): 8 nodes. FLOORED_MODULO,
    not MODULO: plain MODULO gives -1 for negative coordinates and
    the Mix factor clamps it to 0, which eats half the cells."""
    pre = nt.nodes.new("ShaderNodeVectorMath")
    pre.operation = "MULTIPLY"
    pre.inputs[1].default_value = tuple(prescale)
    links.new(vec, pre.inputs[0])
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    links.new(pre.outputs["Vector"], sep.inputs["Vector"])
    floors = []
    for out in ("X", "Y", "Z"):
        f = nt.nodes.new("ShaderNodeMath")
        f.operation = "FLOOR"
        links.new(sep.outputs[out], f.inputs[0])
        floors.append(f.outputs["Value"])
    a1 = nt.nodes.new("ShaderNodeMath")
    a1.operation = "ADD"
    links.new(floors[0], a1.inputs[0])
    links.new(floors[1], a1.inputs[1])
    a2 = nt.nodes.new("ShaderNodeMath")
    a2.operation = "ADD"
    links.new(a1.outputs["Value"], a2.inputs[0])
    links.new(floors[2], a2.inputs[1])
    mod = nt.nodes.new("ShaderNodeMath")
    mod.operation = "FLOORED_MODULO"
    mod.inputs[1].default_value = 2.0
    links.new(a2.outputs["Value"], mod.inputs[0])
    return mod.outputs["Value"]

def _rotate_90(nt, links, vec, axis, parity):
    """A per-cell 90-degree rotation about a texture axis (M8):
    4 nodes. axis 0 is X, 1 is Y (the face normal in the texture
    frame, host-side). The wave rings encircle texture Z, so
    rotating about the face normal flips the grain between the
    two face directions."""
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    links.new(vec, sep.inputs["Vector"])
    axes = ("X", "Y", "Z")
    # The two axes that are not the rotation axis swap, one negated.
    others = [a for a in (0, 1, 2) if a != axis]
    neg = nt.nodes.new("ShaderNodeMath")
    neg.operation = "MULTIPLY"
    neg.inputs[1].default_value = -1.0
    links.new(sep.outputs[axes[others[1]]], neg.inputs[0])
    rot = nt.nodes.new("ShaderNodeCombineXYZ")
    links.new(sep.outputs[axes[axis]], rot.inputs[axes[axis]])
    links.new(neg.outputs["Value"], rot.inputs[axes[others[0]]])
    links.new(sep.outputs[axes[others[0]]], rot.inputs[axes[others[1]]])
    mixv = nt.nodes.new("ShaderNodeMix")
    mixv.data_type = "VECTOR"
    links.new(vec, mixv.inputs["A"])
    links.new(rot.outputs["Vector"], mixv.inputs["B"])
    links.new(parity, mixv.inputs["Factor"])
    return mixv.outputs["Result"]

def _rotate_90_z(nt, links, vec, parity):
    """A per-cell 90-degree rotation about texture Z (M8): 4 nodes.
    Basket weave only: the face rotation already puts the face on
    texture XY, so Z is the face normal and the brick pattern flips
    between running along X and along Y."""
    return _rotate_90(nt, links, vec, 2, parity)

def _rotate_45(nt, links, vec, axis, parity):
    """A per-cell +-45-degree rotation about a texture axis (M8):
    6 nodes. The 0.7071 factor is skipped: both parities scale
    the same, so the ring spacing stays consistent."""
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    links.new(vec, sep.inputs["Vector"])
    axes = ("X", "Y", "Z")
    others = [a for a in (0, 1, 2) if a != axis]
    add = nt.nodes.new("ShaderNodeMath")
    add.operation = "ADD"
    links.new(sep.outputs[axes[others[0]]], add.inputs[0])
    links.new(sep.outputs[axes[others[1]]], add.inputs[1])
    sub = nt.nodes.new("ShaderNodeMath")
    sub.operation = "SUBTRACT"
    links.new(sep.outputs[axes[others[0]]], sub.inputs[0])
    links.new(sep.outputs[axes[others[1]]], sub.inputs[1])
    m0 = nt.nodes.new("ShaderNodeMix")
    m0.data_type = "FLOAT"
    links.new(sub.outputs["Value"], m0.inputs["A"])
    links.new(add.outputs["Value"], m0.inputs["B"])
    links.new(parity, m0.inputs["Factor"])
    m1 = nt.nodes.new("ShaderNodeMix")
    m1.data_type = "FLOAT"
    links.new(add.outputs["Value"], m1.inputs["A"])
    links.new(sub.outputs["Value"], m1.inputs["B"])
    links.new(parity, m1.inputs["Factor"])
    comb = nt.nodes.new("ShaderNodeCombineXYZ")
    links.new(sep.outputs[axes[axis]], comb.inputs[axes[axis]])
    links.new(m0.outputs["Result"], comb.inputs[axes[others[0]]])
    links.new(m1.outputs["Result"], comb.inputs[axes[others[1]]])
    return comb.outputs["Vector"]

def _chevron_vec(nt, links, vec, mspec):
    """Fold + 45-degree rotation (M8): 7 nodes. The fold runs in
    cell units and the result is scaled back to mapped units, so
    the wave sees its normal coordinate scale."""
    pre = nt.nodes.new("ShaderNodeVectorMath")
    pre.operation = "MULTIPLY"
    pre.inputs[1].default_value = tuple(mspec["fold_prescale"])
    links.new(vec, pre.inputs[0])
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    links.new(pre.outputs["Vector"], sep.inputs["Vector"])
    axes = ("X", "Y", "Z")
    fold_axis = mspec["fold_axis"]
    other_axis = 1 - fold_axis
    fold = nt.nodes.new("ShaderNodeMath")
    fold.operation = "PINGPONG"
    fold.inputs[1].default_value = 1.0
    links.new(sep.outputs[axes[fold_axis]], fold.inputs[0])
    add = nt.nodes.new("ShaderNodeMath")
    add.operation = "ADD"
    links.new(fold.outputs["Value"], add.inputs[0])
    links.new(sep.outputs["Z"], add.inputs[1])
    sub = nt.nodes.new("ShaderNodeMath")
    sub.operation = "SUBTRACT"
    links.new(fold.outputs["Value"], sub.inputs[0])
    links.new(sep.outputs["Z"], sub.inputs[1])
    comb = nt.nodes.new("ShaderNodeCombineXYZ")
    links.new(sep.outputs[axes[other_axis]],
              comb.inputs[axes[other_axis]])
    links.new(sub.outputs["Value"], comb.inputs[axes[fold_axis]])
    links.new(add.outputs["Value"], comb.inputs["Z"])
    unscale = nt.nodes.new("ShaderNodeVectorMath")
    unscale.operation = "MULTIPLY"
    unscale.inputs[1].default_value = tuple(mspec["fold_unscale"])
    links.new(comb.outputs["Vector"], unscale.inputs[0])
    return unscale.outputs["Vector"]

def _brick_node(nt, links, vec, width, row_height, bias, mortar):
    """One Brick node (M8): the 4.0+ Brick node has no
    Offset/Frequency inputs (probed on Blender 4.5.9): Brick Width
    and Row Height size the cells directly, and Bias 0 is a stack
    bond, Bias 1 a running bond."""
    brick = nt.nodes.new("ShaderNodeTexBrick")
    brick.inputs["Scale"].default_value = 1.0
    brick.inputs["Brick Width"].default_value = width
    brick.inputs["Row Height"].default_value = row_height
    brick.inputs["Mortar Size"].default_value = mortar
    brick.inputs["Mortar Smooth"].default_value = 0.0
    brick.inputs["Bias"].default_value = bias
    brick.inputs["Color1"].default_value = (1.0, 1.0, 1.0, 1.0)
    brick.inputs["Color2"].default_value = (0.82, 0.82, 0.82, 1.0)
    brick.inputs["Mortar"].default_value = (0.45, 0.45, 0.45, 1.0)
    links.new(vec, brick.inputs["Vector"])
    return brick

def make_material(part, phase="full", mat=None):
    # One recipe, three swarm phases plus the sequential whole:
    # color creates the base (colour, metallic, roughness, glass,
    # glow emission), materials adds an object recipe to that same
    # material, textures adds a procedural surface. Full is the
    # ordinary one-process build and keeps its exact old order.
    hex_color = part["color"]
    r = int(hex_color[1:3], 16) / 255.0
    g = int(hex_color[3:5], 16) / 255.0
    b = int(hex_color[5:7], 16) / 255.0
    if mat is None:
        mat = bpy.data.materials.new(part["id"])
        mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes["Principled BSDF"]
    if phase in ("full", "color"):
        bsdf.inputs["Base Color"].default_value = (r, g, b, 1.0)
        bsdf.inputs["Roughness"].default_value = part["roughness"]
        bsdf.inputs["Metallic"].default_value = part["metallic"]
    mspec = part.get("material_spec")
    if phase == "color":
        # A recipe part returns before glass and glow in the full
        # build, so its color phase does the same.
        if not mspec:
            if part["glass"]:
                bsdf.inputs["Alpha"].default_value = 0.35
                mat.surface_render_method = "DITHERED"
            if part["glow"]:
                bsdf.inputs["Emission Color"].default_value = (r, g, b, 1.0)
                bsdf.inputs["Emission Strength"].default_value = 2.0
        return mat
    if mspec and phase in ("full", "materials"):
        # Parametric recipes (v1.11 M2, v1.12 M7-M9, v1.13 M13-M14):
        # one branch per family, each producing color_out (the
        # colour socket, or None for glass, whose Base Color is
        # already the tinted style colour) and bump_height (the
        # height socket, or None). The wood recipe's structure
        # follows the NK Wood Grain group in video-to-blender
        # (MIT); every recipe is wired here in plain bpy. Node
        # counts are predicted host-side (materials.py) and the
        # measured count is recorded in the stats.
        #
        # Quality tiers (M13): Draft skips the wear layer, the
        # knots/chips/frost branches, and one fine-detail node per
        # family (guarded by `not draft` below); Final adds one
        # fine-detail noise plus a merge node to the bump chain.
        # The guards below must match materials.node_count exactly,
        # or the e2e test (predicted == measured) fails.
        tier = mspec.get("tier", "balanced")
        draft = tier == "draft"
        final = tier == "final"
        links = nt.links
        coord = nt.nodes.new("ShaderNodeTexCoord")
        mapping = nt.nodes.new("ShaderNodeMapping")
        mapping.inputs["Location"].default_value = tuple(mspec["seed_loc"])
        mapping.inputs["Rotation"].default_value = tuple(mspec["map_rot"])
        cs = mspec["coord_scale"]
        mapping.inputs["Scale"].default_value = (cs, cs, cs)
        links.new(coord.outputs["Object"], mapping.inputs["Vector"])
        vec = mapping.outputs["Vector"]
        fam = mspec["family"]
        layout = mspec["layout"]
        if fam == "wood" and layout == "parquet":
            vec = _rotate_90(nt, links, vec, mspec["layout_rot_axis"],
                             _parity_factor(nt, links, vec,
                                            mspec["parity_prescale"]))
        elif fam == "wood" and layout == "herringbone":
            vec = _rotate_45(nt, links, vec, mspec["layout_rot_axis"],
                             _parity_factor(nt, links, vec,
                                            mspec["parity_prescale"]))
        elif fam == "wood" and layout == "chevron":
            vec = _chevron_vec(nt, links, vec, mspec)
        color_out = None
        bump_height = None
        if fam == "wood":
            # Rings: a saw-profile wave around Z (the grain axis
            # after the mapping rotation), cubed for a sharp
            # latewood edge.
            wave = nt.nodes.new("ShaderNodeTexWave")
            wave.wave_type = "RINGS"
            wave.rings_direction = "Z"
            wave.wave_profile = "SAW"
            wave.inputs["Scale"].default_value = mspec["ring_scale"]
            wave.inputs["Distortion"].default_value = mspec["distort"]
            links.new(vec, wave.inputs["Vector"])
            ring_pow = nt.nodes.new("ShaderNodeMath")
            ring_pow.operation = "POWER"
            ring_pow.inputs[1].default_value = 3.0
            links.new(wave.outputs["Fac"], ring_pow.inputs[0])
            # Fibres: noise stretched along the grain axis.
            stretch = nt.nodes.new("ShaderNodeVectorMath")
            stretch.operation = "MULTIPLY"
            stretch.inputs[1].default_value = (40.0, 40.0, 1.5)
            links.new(vec, stretch.inputs[0])
            fibre = nt.nodes.new("ShaderNodeTexNoise")
            fibre.inputs["Scale"].default_value = 1.0
            fibre.inputs["Detail"].default_value = 4.0
            links.new(stretch.outputs["Vector"], fibre.inputs["Vector"])
            # Blotch: large soft tone variation. Draft (M13) skips
            # it - the tone node then scales by its 1.0 default.
            blotch_range = None
            if not draft:
                blotch = nt.nodes.new("ShaderNodeTexNoise")
                blotch.inputs["Scale"].default_value = 2.0
                blotch.inputs["Detail"].default_value = 3.0
                links.new(vec, blotch.inputs["Vector"])
                blotch_range = nt.nodes.new("ShaderNodeMapRange")
                blotch_range.inputs["From Min"].default_value = 0.3
                blotch_range.inputs["From Max"].default_value = 0.7
                blotch_range.inputs["To Min"].default_value = 0.9
                blotch_range.inputs["To Max"].default_value = 1.08
                links.new(blotch.outputs["Fac"],
                          blotch_range.inputs["Value"])
            # Colour: mix light/dark by ring + fibre, toned by blotch.
            ring_term = nt.nodes.new("ShaderNodeMath")
            ring_term.operation = "MULTIPLY"
            ring_term.inputs[1].default_value = 0.85
            links.new(ring_pow.outputs["Value"], ring_term.inputs[0])
            fibre_term = nt.nodes.new("ShaderNodeMath")
            fibre_term.operation = "MULTIPLY"
            fibre_term.inputs[1].default_value = mspec["fibre_k"]
            links.new(fibre.outputs["Fac"], fibre_term.inputs[0])
            tone_t = nt.nodes.new("ShaderNodeMath")
            tone_t.operation = "ADD"
            tone_t.use_clamp = True
            links.new(ring_term.outputs["Value"], tone_t.inputs[0])
            links.new(fibre_term.outputs["Value"], tone_t.inputs[1])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            # The Mix node carries sockets for every data type, but
            # Blender's name lookup returns the enabled (RGBA)
            # sockets for the current data type - verified on
            # Blender 4.5.9.
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(tone_t.outputs["Value"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            if mspec["knots"] > 0 and not draft:
                # Knots: a hard mask over high-frequency noise,
                # mixed toward the dark colour. The knots value
                # moves the ramp thresholds host-side
                # (materials.resolve_spec). Draft (M13) skips them.
                knot_noise = nt.nodes.new("ShaderNodeTexNoise")
                knot_noise.inputs["Scale"].default_value = \
                    mspec["knot_scale"]
                knot_noise.inputs["Detail"].default_value = 3.0
                links.new(vec, knot_noise.inputs["Vector"])
                knot_ramp = nt.nodes.new("ShaderNodeValToRGB")
                knot_ramp.color_ramp.interpolation = "CONSTANT"
                knot_ramp.color_ramp.elements[0].position = \
                    mspec["knot_low"]
                knot_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
                knot_ramp.color_ramp.elements[1].position = \
                    mspec["knot_high"]
                knot_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
                links.new(knot_noise.outputs["Fac"], knot_ramp.inputs["Fac"])
                knot_mix = nt.nodes.new("ShaderNodeMix")
                knot_mix.data_type = "RGBA"
                knot_mix.inputs["B"].default_value = \
                    tuple(mspec["dark"]) + (1.0,)
                links.new(color_out, knot_mix.inputs["A"])
                links.new(knot_ramp.outputs["Color"],
                          knot_mix.inputs["Factor"])
                color_out = knot_mix.outputs["Result"]
            tone = nt.nodes.new("ShaderNodeVectorMath")
            tone.operation = "SCALE"
            # The 1.0 default is the Draft path: no blotch, no tone
            # shift. A linked input ignores its default.
            tone.inputs["Scale"].default_value = 1.0
            links.new(color_out, tone.inputs["Vector"])
            if blotch_range is not None:
                links.new(blotch_range.outputs["Result"],
                          tone.inputs["Scale"])
            color_out = tone.outputs["Vector"]
            bump_add = nt.nodes.new("ShaderNodeMath")
            bump_add.operation = "ADD"
            links.new(fibre.outputs["Fac"], bump_add.inputs[0])
            links.new(ring_pow.outputs["Value"], bump_add.inputs[1])
            bump_height = bump_add.outputs["Value"]
        elif fam == "brick":
            # Kiln variation: one noise, remapped by the variation
            # knob, mixing light and dark brick.
            kiln = nt.nodes.new("ShaderNodeTexNoise")
            kiln.inputs["Scale"].default_value = mspec["kiln_scale"]
            kiln.inputs["Detail"].default_value = 3.0
            links.new(vec, kiln.inputs["Vector"])
            kiln_range = nt.nodes.new("ShaderNodeMapRange")
            kiln_range.inputs["From Min"].default_value = 0.3
            kiln_range.inputs["From Max"].default_value = 0.7
            var = mspec["variation"]
            kiln_range.inputs["To Min"].default_value = 0.5 - var * 0.45
            kiln_range.inputs["To Max"].default_value = 0.5 + var * 0.45
            links.new(kiln.outputs["Fac"], kiln_range.inputs["Value"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(kiln_range.outputs["Result"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            bump_height = kiln.outputs["Fac"]
        elif fam == "stone":
            vor = nt.nodes.new("ShaderNodeTexVoronoi")
            vor.inputs["Scale"].default_value = mspec["vein_scale"]
            links.new(vec, vor.inputs["Vector"])
            # Draft (M13) skips the grain noise: the bump is the
            # vein distance alone (the unlinked ADD input is 0.0).
            grain = None
            if not draft:
                grain = nt.nodes.new("ShaderNodeTexNoise")
                grain.inputs["Scale"].default_value = mspec["grain_scale"]
                grain.inputs["Detail"].default_value = 3.0
                links.new(vec, grain.inputs["Vector"])
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].position = 0.25
            ramp.color_ramp.elements[1].position = 0.75
            links.new(vor.outputs["Distance"], ramp.inputs["Fac"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(ramp.outputs["Color"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            bump_add = nt.nodes.new("ShaderNodeMath")
            bump_add.operation = "ADD"
            links.new(vor.outputs["Distance"], bump_add.inputs[0])
            if grain is not None:
                links.new(grain.outputs["Fac"], bump_add.inputs[1])
            bump_height = bump_add.outputs["Value"]
        elif fam == "marble":
            # Veins: noise sampled on coordinates distorted by a
            # second noise, so the veins wander instead of
            # running straight. Draft (M13) skips the distortion:
            # the veins run straight (the unlinked ADD input is
            # (0, 0, 0)).
            dscale = None
            if not draft:
                distort = nt.nodes.new("ShaderNodeTexNoise")
                distort.inputs["Scale"].default_value = 2.0
                distort.inputs["Detail"].default_value = 3.0
                links.new(vec, distort.inputs["Vector"])
                dscale = nt.nodes.new("ShaderNodeVectorMath")
                dscale.operation = "MULTIPLY"
                dk = 0.2 + mspec["contrast"] * 0.6
                dscale.inputs[1].default_value = (dk, dk, dk)
                links.new(distort.outputs["Color"], dscale.inputs[0])
            dadd = nt.nodes.new("ShaderNodeVectorMath")
            dadd.operation = "ADD"
            links.new(vec, dadd.inputs[0])
            if dscale is not None:
                links.new(dscale.outputs["Vector"], dadd.inputs[1])
            veins = nt.nodes.new("ShaderNodeTexNoise")
            veins.inputs["Scale"].default_value = mspec["vein_scale"]
            veins.inputs["Detail"].default_value = 4.0
            links.new(dadd.outputs["Vector"], veins.inputs["Vector"])
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            vw = mspec["vein_width"]
            ramp.color_ramp.elements[0].position = max(0.0, 0.7 - vw * 0.25)
            ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
            ramp.color_ramp.elements[1].position = min(1.0, 0.7 + vw * 0.25)
            ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
            links.new(veins.outputs["Fac"], ramp.inputs["Fac"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(ramp.outputs["Color"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            bump_height = veins.outputs["Fac"]
        elif fam == "concrete":
            patch = nt.nodes.new("ShaderNodeTexNoise")
            patch.inputs["Scale"].default_value = mspec["patch_scale"]
            patch.inputs["Detail"].default_value = 3.0
            links.new(vec, patch.inputs["Vector"])
            # Draft (M13) skips the aggregate cells: the bump is
            # the patch noise alone.
            agg = None
            if not draft:
                agg = nt.nodes.new("ShaderNodeTexVoronoi")
                agg.inputs["Scale"].default_value = \
                    mspec["aggregate_scale"]
                links.new(vec, agg.inputs["Vector"])
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].position = 0.3
            ramp.color_ramp.elements[1].position = 0.7
            links.new(patch.outputs["Fac"], ramp.inputs["Fac"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(ramp.outputs["Color"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            bump_add = nt.nodes.new("ShaderNodeMath")
            bump_add.operation = "ADD"
            if agg is not None:
                links.new(agg.outputs["Distance"], bump_add.inputs[0])
            links.new(patch.outputs["Fac"], bump_add.inputs[1])
            bump_height = bump_add.outputs["Value"]
        elif fam == "metal":
            # Brushed metal: noise stretched along one axis, so the
            # brush lines run in one direction.
            stretch = nt.nodes.new("ShaderNodeVectorMath")
            stretch.operation = "MULTIPLY"
            stretch.inputs[1].default_value = (
                5.0 + mspec["brushed"] * 40.0, 1.0, 1.0)
            links.new(vec, stretch.inputs[0])
            brush = nt.nodes.new("ShaderNodeTexNoise")
            brush.inputs["Scale"].default_value = 2.0
            brush.inputs["Detail"].default_value = 2.0
            links.new(stretch.outputs["Vector"], brush.inputs["Vector"])
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            tarn = mspec["tarnish"]
            ramp.color_ramp.elements[0].position = 0.45 - tarn * 0.35
            ramp.color_ramp.elements[1].position = 0.55 + tarn * 0.35
            links.new(brush.outputs["Fac"], ramp.inputs["Fac"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(ramp.outputs["Color"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            bump_height = brush.outputs["Fac"]
        elif fam == "fabric":
            # Weave: two perpendicular band waves, added.
            wave_x = nt.nodes.new("ShaderNodeTexWave")
            wave_x.wave_type = "BANDS"
            wave_x.bands_direction = "X"
            wave_x.inputs["Scale"].default_value = mspec["weave_scale"]
            links.new(vec, wave_x.inputs["Vector"])
            wave_y = nt.nodes.new("ShaderNodeTexWave")
            wave_y.wave_type = "BANDS"
            wave_y.bands_direction = "Y"
            wave_y.inputs["Scale"].default_value = mspec["weave_scale"]
            links.new(vec, wave_y.inputs["Vector"])
            wadd = nt.nodes.new("ShaderNodeMath")
            wadd.operation = "ADD"
            wadd.use_clamp = True
            links.new(wave_x.outputs["Fac"], wadd.inputs[0])
            links.new(wave_y.outputs["Fac"], wadd.inputs[1])
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].position = 0.3
            ramp.color_ramp.elements[1].position = 0.7
            links.new(wadd.outputs["Value"], ramp.inputs["Fac"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(ramp.outputs["Color"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            # Draft (M13) skips the fuzz noise: the bump is the
            # weave sum alone.
            fuzz = None
            if not draft:
                fuzz = nt.nodes.new("ShaderNodeTexNoise")
                fuzz.inputs["Scale"].default_value = mspec["fuzz_scale"]
                fuzz.inputs["Detail"].default_value = 2.0
                links.new(vec, fuzz.inputs["Vector"])
            bump_height = (fuzz.outputs["Fac"] if fuzz is not None
                           else wadd.outputs["Value"])
        elif fam == "leather":
            pores = nt.nodes.new("ShaderNodeTexVoronoi")
            pores.inputs["Scale"].default_value = mspec["pore_scale"]
            links.new(vec, pores.inputs["Vector"])
            # Draft (M13) skips the crease noise: the bump is the
            # pore distance alone.
            crease = None
            if not draft:
                crease = nt.nodes.new("ShaderNodeTexNoise")
                crease.inputs["Scale"].default_value = \
                    mspec["crease_scale"]
                crease.inputs["Detail"].default_value = 3.0
                links.new(vec, crease.inputs["Vector"])
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].position = 0.25
            ramp.color_ramp.elements[1].position = 0.75
            links.new(pores.outputs["Distance"], ramp.inputs["Fac"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(ramp.outputs["Color"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            bump_add = nt.nodes.new("ShaderNodeMath")
            bump_add.operation = "ADD"
            links.new(pores.outputs["Distance"], bump_add.inputs[0])
            if crease is not None:
                links.new(crease.outputs["Fac"], bump_add.inputs[1])
            bump_height = bump_add.outputs["Value"]
        elif fam == "ground":
            clump = nt.nodes.new("ShaderNodeTexNoise")
            clump.inputs["Scale"].default_value = mspec["clump_scale"]
            clump.inputs["Detail"].default_value = 3.0
            links.new(vec, clump.inputs["Vector"])
            # Draft (M13) skips the stone cells: the bump is the
            # clump noise alone.
            stones = None
            if not draft:
                stones = nt.nodes.new("ShaderNodeTexVoronoi")
                stones.inputs["Scale"].default_value = \
                    mspec["stone_scale"]
                links.new(vec, stones.inputs["Vector"])
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].position = 0.3
            ramp.color_ramp.elements[1].position = 0.7
            links.new(clump.outputs["Fac"], ramp.inputs["Fac"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(ramp.outputs["Color"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            bump_add = nt.nodes.new("ShaderNodeMath")
            bump_add.operation = "ADD"
            links.new(clump.outputs["Fac"], bump_add.inputs[0])
            if stones is not None:
                links.new(stones.outputs["Distance"], bump_add.inputs[1])
            bump_height = bump_add.outputs["Value"]
        elif fam == "paint":
            peel = nt.nodes.new("ShaderNodeTexNoise")
            peel.inputs["Scale"].default_value = mspec["peel_scale"]
            peel.inputs["Detail"].default_value = 2.0
            links.new(vec, peel.inputs["Vector"])
            ramp = nt.nodes.new("ShaderNodeValToRGB")
            ramp.color_ramp.elements[0].position = 0.35
            ramp.color_ramp.elements[1].position = 0.65
            links.new(peel.outputs["Fac"], ramp.inputs["Fac"])
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            mix.inputs["A"].default_value = tuple(mspec["light"]) + (1.0,)
            mix.inputs["B"].default_value = tuple(mspec["dark"]) + (1.0,)
            links.new(ramp.outputs["Color"], mix.inputs["Factor"])
            color_out = mix.outputs["Result"]
            if mspec["chip"] > 0 and not draft:
                # Chips: a hard mask over cell noise, mixed toward
                # the dark substrate colour. Draft (M13) skips them.
                chip_vor = nt.nodes.new("ShaderNodeTexVoronoi")
                chip_vor.inputs["Scale"].default_value = 12.0
                links.new(vec, chip_vor.inputs["Vector"])
                chip_ramp = nt.nodes.new("ShaderNodeValToRGB")
                chip_ramp.color_ramp.interpolation = "CONSTANT"
                chip_ramp.color_ramp.elements[0].position = \
                    mspec["chip_low"]
                chip_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
                chip_ramp.color_ramp.elements[1].position = \
                    mspec["chip_high"]
                chip_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
                links.new(chip_vor.outputs["Distance"],
                          chip_ramp.inputs["Fac"])
                chip_mix = nt.nodes.new("ShaderNodeMix")
                chip_mix.data_type = "RGBA"
                chip_mix.inputs["B"].default_value = \
                    tuple(mspec["dark"]) + (1.0,)
                links.new(color_out, chip_mix.inputs["A"])
                links.new(chip_ramp.outputs["Color"],
                          chip_mix.inputs["Factor"])
                color_out = chip_mix.outputs["Result"]
            bump_height = peel.outputs["Fac"]
        elif fam == "glass":
            # No pattern nodes: the Base Color is already the
            # tinted style colour, and transmission is set below.
            # Draft (M13) skips the frost bump.
            if mspec["frost"] > 0 and not draft:
                frost_noise = nt.nodes.new("ShaderNodeTexNoise")
                frost_noise.inputs["Scale"].default_value = \
                    mspec["frost_scale"]
                frost_noise.inputs["Detail"].default_value = 3.0
                links.new(vec, frost_noise.inputs["Vector"])
                bump_height = frost_noise.outputs["Fac"]
        if mspec.get("boards"):
            # Boards: the Brick node on board-scaled coordinates,
            # staggered joints, tone variation per board plus
            # darker mortar grooves in one multiply.
            prescale = nt.nodes.new("ShaderNodeVectorMath")
            prescale.operation = "MULTIPLY"
            prescale.inputs[1].default_value = tuple(mspec["board_prescale"])
            links.new(mapping.outputs["Vector"], prescale.inputs[0])
            brick = nt.nodes.new("ShaderNodeTexBrick")
            brick.inputs["Scale"].default_value = 1.0
            brick.inputs["Brick Width"].default_value = 1.0
            brick.inputs["Row Height"].default_value = 1.0
            brick.inputs["Mortar Size"].default_value = 0.02
            brick.inputs["Mortar Smooth"].default_value = 0.0
            brick.inputs["Color1"].default_value = (1.0, 1.0, 1.0, 1.0)
            brick.inputs["Color2"].default_value = (0.82, 0.82, 0.82, 1.0)
            brick.inputs["Mortar"].default_value = (0.45, 0.45, 0.45, 1.0)
            links.new(prescale.outputs["Vector"], brick.inputs["Vector"])
            board_tone = nt.nodes.new("ShaderNodeVectorMath")
            board_tone.operation = "MULTIPLY"
            links.new(color_out, board_tone.inputs[0])
            links.new(brick.outputs["Color"], board_tone.inputs[1])
            color_out = board_tone.outputs["Vector"]
        bond = mspec.get("bond")
        if bond:
            # Bond layouts (M8): the Brick node on face-rotated,
            # uniformly-scaled coordinates, multiplying the family
            # colour. The face rotation (host-side) puts the
            # part's largest face on texture XY.
            kind = bond["kind"]
            mortar = mspec.get("mortar", 0.05)
            axes = ("X", "Y", "Z")
            if kind != "basket_weave":
                # Basket weave prescales the rotated vector instead,
                # so the shared prescale is not built for it (a dead
                # node would break the predicted count).
                prescale = nt.nodes.new("ShaderNodeVectorMath")
                prescale.operation = "MULTIPLY"
                prescale.inputs[1].default_value = tuple(
                    mspec["bond_prescale"])
                links.new(mapping.outputs["Vector"], prescale.inputs[0])
            if kind in ("stack", "stretcher"):
                brick = _brick_node(nt, links, prescale.outputs["Vector"],
                                    mspec["brick_width"],
                                    mspec["row_height"], bond["bias"],
                                    mortar)
                brick_color = brick.outputs["Color"]
            elif kind == "english":
                sep = nt.nodes.new("ShaderNodeSeparateXYZ")
                links.new(prescale.outputs["Vector"], sep.inputs["Vector"])
                row_floor = nt.nodes.new("ShaderNodeMath")
                row_floor.operation = "FLOOR"
                links.new(sep.outputs[axes[mspec["bond_row"]]],
                          row_floor.inputs[0])
                row_mod = nt.nodes.new("ShaderNodeMath")
                row_mod.operation = "FLOORED_MODULO"
                row_mod.inputs[1].default_value = 2.0
                links.new(row_floor.outputs["Value"], row_mod.inputs[0])
                brick_s = _brick_node(nt, links,
                                      prescale.outputs["Vector"],
                                      mspec["brick_width"],
                                      mspec["row_height"], 1.0, mortar)
                brick_h = _brick_node(nt, links,
                                      prescale.outputs["Vector"],
                                      mspec["header_width"],
                                      mspec["header_row_height"], 0.0,
                                      mortar)
                bond_mix = nt.nodes.new("ShaderNodeMix")
                bond_mix.data_type = "RGBA"
                links.new(brick_s.outputs["Color"], bond_mix.inputs["A"])
                links.new(brick_h.outputs["Color"], bond_mix.inputs["B"])
                links.new(row_mod.outputs["Value"],
                          bond_mix.inputs["Factor"])
                brick_color = bond_mix.outputs["Result"]
            elif kind == "flemish":
                sep = nt.nodes.new("ShaderNodeSeparateXYZ")
                links.new(prescale.outputs["Vector"], sep.inputs["Vector"])
                divide = nt.nodes.new("ShaderNodeMath")
                divide.operation = "DIVIDE"
                divide.inputs[1].default_value = bond["unit_ratio"]
                links.new(sep.outputs[axes[mspec["bond_unit"]]],
                          divide.inputs[0])
                row_floor = nt.nodes.new("ShaderNodeMath")
                row_floor.operation = "FLOOR"
                links.new(sep.outputs[axes[mspec["bond_row"]]],
                          row_floor.inputs[0])
                row_mod = nt.nodes.new("ShaderNodeMath")
                row_mod.operation = "FLOORED_MODULO"
                row_mod.inputs[1].default_value = 2.0
                links.new(row_floor.outputs["Value"], row_mod.inputs[0])
                offset = nt.nodes.new("ShaderNodeMath")
                offset.operation = "MULTIPLY"
                offset.inputs[1].default_value = 0.5
                links.new(row_mod.outputs["Value"], offset.inputs[0])
                unit_pos = nt.nodes.new("ShaderNodeMath")
                unit_pos.operation = "ADD"
                links.new(divide.outputs["Value"], unit_pos.inputs[0])
                links.new(offset.outputs["Value"], unit_pos.inputs[1])
                fract = nt.nodes.new("ShaderNodeMath")
                fract.operation = "FRACT"
                links.new(unit_pos.outputs["Value"], fract.inputs[0])
                greater = nt.nodes.new("ShaderNodeMath")
                greater.operation = "GREATER_THAN"
                greater.inputs[1].default_value = bond["header_frac"]
                links.new(fract.outputs["Value"], greater.inputs[0])
                brick_s = _brick_node(nt, links,
                                      prescale.outputs["Vector"],
                                      mspec["brick_width"],
                                      mspec["row_height"], 1.0, mortar)
                brick_h = _brick_node(nt, links,
                                      prescale.outputs["Vector"],
                                      mspec["header_width"],
                                      mspec["header_row_height"], 0.0,
                                      mortar)
                bond_mix = nt.nodes.new("ShaderNodeMix")
                bond_mix.data_type = "RGBA"
                links.new(brick_s.outputs["Color"], bond_mix.inputs["A"])
                links.new(brick_h.outputs["Color"], bond_mix.inputs["B"])
                links.new(greater.outputs["Value"],
                          bond_mix.inputs["Factor"])
                brick_color = bond_mix.outputs["Result"]
            else:  # basket_weave
                parity = _parity_factor(nt, links,
                                        mapping.outputs["Vector"],
                                        mspec["basket_prescale"])
                rotated = _rotate_90_z(nt, links,
                                       mapping.outputs["Vector"], parity)
                bprescale = nt.nodes.new("ShaderNodeVectorMath")
                bprescale.operation = "MULTIPLY"
                bprescale.inputs[1].default_value = tuple(
                    mspec["bond_prescale"])
                links.new(rotated, bprescale.inputs[0])
                brick = _brick_node(nt, links, bprescale.outputs["Vector"],
                                    mspec["brick_width"],
                                    mspec["row_height"], 0.0, mortar)
                brick_color = brick.outputs["Color"]
            bond_tone = nt.nodes.new("ShaderNodeVectorMath")
            bond_tone.operation = "MULTIPLY"
            links.new(color_out, bond_tone.inputs[0])
            links.new(brick_color, bond_tone.inputs[1])
            color_out = bond_tone.outputs["Vector"]
        if mspec["wear_any"] and not draft:
            # The shared wear group (M9): one group node per worn
            # material. Glass has no colour socket of its own, so
            # its Base Color goes in as the constant style colour.
            # Draft (M13) skips the wear layer entirely.
            grp = _wear_group()
            wnode = nt.nodes.new("ShaderNodeGroup")
            wnode.node_tree = grp
            if color_out is not None:
                links.new(color_out, wnode.inputs["Base Color"])
            else:
                wnode.inputs["Base Color"].default_value = (r, g, b, 1.0)
            wnode.inputs["Base Roughness"].default_value = \
                part["roughness"]
            links.new(mapping.outputs["Vector"], wnode.inputs["Vector"])
            for _name, _value in mspec["wear"].items():
                wnode.inputs[_name].default_value = _value
            color_out = wnode.outputs["Color"]
            links.new(wnode.outputs["Roughness"],
                      bsdf.inputs["Roughness"])
        if color_out is not None:
            links.new(color_out, bsdf.inputs["Base Color"])
        if mspec.get("transmission"):
            bsdf.inputs["Transmission Weight"].default_value = \
                mspec["transmission"]
        if final and bump_height is not None:
            # Final (M13): one fine-detail noise merged into the
            # bump chain - two nodes, counted in node_count.
            fine = nt.nodes.new("ShaderNodeTexNoise")
            fine.inputs["Scale"].default_value = 40.0
            fine.inputs["Detail"].default_value = 2.0
            links.new(vec, fine.inputs["Vector"])
            fine_add = nt.nodes.new("ShaderNodeMath")
            fine_add.operation = "ADD"
            links.new(bump_height, fine_add.inputs[0])
            links.new(fine.outputs["Fac"], fine_add.inputs[1])
            bump_height = fine_add.outputs["Value"]
        if bump_height is not None:
            bump = nt.nodes.new("ShaderNodeBump")
            bump.inputs["Strength"].default_value = mspec["bump"]
            bump.inputs["Distance"].default_value = 0.005
            links.new(bump_height, bump.inputs["Height"])
            links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
        if mspec.get("displacement") and bump_height is not None:
            # True displacement (M14): the bump height drives the
            # Material Output's Displacement socket. The build
            # loop subdivides parts whose material wires this
            # socket, so there is geometry to move. Cycles renders
            # the displaced surface; EEVEE shows bump only. A
            # material with no bump chain (glass without frost)
            # cannot displace: the socket stays unwired and the
            # build loop leaves the part alone.
            out_node = nt.nodes["Material Output"]
            links.new(bump_height, out_node.inputs["Displacement"])
            mat.cycles.displacement_method = "BOTH"
        return mat
    if phase == "materials":
        return mat
    texture = part.get("texture")
    if texture and phase in ("full", "textures"):
        # Procedural surface from noise, in object coordinates - no image
        # files, no UV dependence, cheap on a small PC.
        coord = nt.nodes.new("ShaderNodeTexCoord")
        noise = nt.nodes.new("ShaderNodeTexNoise")
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        bump = nt.nodes.new("ShaderNodeBump")
        nt.links.new(coord.outputs["Object"], noise.inputs["Vector"])
        ramp.color_ramp.elements[0].position = 0.25
        ramp.color_ramp.elements[1].position = 0.75
        if texture == "wood_grain":
            noise.inputs["Scale"].default_value = 5.0
            noise.inputs["Detail"].default_value = 7.0
            ramp.color_ramp.elements[0].color = _shade(hex_color, 0.55)
            ramp.color_ramp.elements[1].color = _shade(hex_color, 1.25)
            bump.inputs["Strength"].default_value = 0.22
        elif texture == "brushed_metal":
            noise.inputs["Scale"].default_value = 90.0
            noise.inputs["Detail"].default_value = 2.0
            ramp.color_ramp.elements[0].color = _shade(hex_color, 0.8)
            ramp.color_ramp.elements[1].color = _shade(hex_color, 1.12)
            bump.inputs["Strength"].default_value = 0.06
        else:  # worn_leather
            noise.inputs["Scale"].default_value = 9.0
            noise.inputs["Detail"].default_value = 9.0
            ramp.color_ramp.elements[0].color = _shade(hex_color, 0.7)
            ramp.color_ramp.elements[1].color = _shade(hex_color, 1.18)
            bump.inputs["Strength"].default_value = 0.3
        nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
        nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
        nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
        nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    if phase == "full" and part["glass"]:
        bsdf.inputs["Alpha"].default_value = 0.35
        mat.surface_render_method = "DITHERED"
    if phase == "full" and part["glow"]:
        bsdf.inputs["Emission Color"].default_value = (r, g, b, 1.0)
        bsdf.inputs["Emission Strength"].default_value = 2.0
    return mat
'''

_BUILD_TEMPLATE_TAIL = r'''
def look_at(obj, point):
    direction = Vector(point) - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

def _finish_mesh(part, verts, faces, uvs):
    mesh = bpy.data.meshes.new(part["id"])
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    if uvs and len(uvs) == len(verts):
        layer = mesh.uv_layers.new(name="UVMap")
        for loop in mesh.loops:
            layer.data[loop.index].uv = uvs[loop.vertex_index]
    obj = bpy.data.objects.new(part["id"], mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj

def build_extrude(part, mn, sz):
    profile = [(pt[0] / 100.0, pt[1] / 100.0) for pt in part["profile"]]
    n = len(profile)
    z0, z1 = mn[2], mn[2] + sz[2]
    verts = [(mn[0] + x, mn[1] + y, z0) for x, y in profile]
    verts += [(mn[0] + x, mn[1] + y, z1) for x, y in profile]
    uvs = [(x * 0.5, y * 0.5) for x, y in profile] * 2
    faces = [tuple(range(n - 1, -1, -1)), tuple(range(n, 2 * n))]
    for i in range(n):
        j = (i + 1) % n
        faces.append((i, j, n + j, n + i))
    return _finish_mesh(part, verts, faces, uvs)

def build_profile(part, mn, sz):
    # Side-profile extrusion (v1.19, C1) - THE car-body op. The
    # profile points are [x, z] offsets in metres-from-cm from the
    # part's min corner: x along the part, z up. The silhouette is
    # swept along Y across sz[1]. "taper" [near, far] scales each
    # ring's points around the profile centroid, so a body can
    # narrow toward one side (a tapering greenhouse, a haunch that
    # swells out). Winding is normalised from the signed area, so a
    # profile written in either direction builds with outward
    # normals.
    prof = [(pt[0] / 100.0, pt[1] / 100.0) for pt in part["profile"]]
    area = 0.0
    for i in range(len(prof)):
        x0, z0 = prof[i]
        x1, z1 = prof[(i + 1) % len(prof)]
        area += x0 * z1 - x1 * z0
    if area < 0:
        prof = prof[::-1]
    taper = part.get("taper") or [1.0, 1.0]
    cx = sum(p[0] for p in prof) / len(prof)
    cz = sum(p[1] for p in prof) / len(prof)
    def ring(scale, y):
        return [(mn[0] + cx + (x - cx) * scale, y,
                 mn[2] + cz + (z - cz) * scale) for x, z in prof]
    n = len(prof)
    verts = ring(float(taper[0]), mn[1]) + ring(float(taper[1]), mn[1] + sz[1])
    uvs = [(x * 0.5, z * 0.5) for x, z in prof] * 2
    faces = [tuple(range(n)), tuple(range(2 * n - 1, n - 1, -1))]
    for i in range(n):
        j = (i + 1) % n
        faces.append((i, n + i, n + j, j))
    return _finish_mesh(part, verts, faces, uvs)

def build_wedge(part, mn, sz):
    # Triangular prism (v1.19, C4): the high edge stands at +X
    # (flip_x puts it at -X) - splitters, spoiler blades, power
    # domes. Built as a 3-point profile extrusion, so it shares the
    # profile builder's winding and UV rules exactly.
    if part.get("flip_x"):
        prof = [[0.0, 0.0], [sz[0] * 100.0, 0.0], [0.0, sz[2] * 100.0]]
    else:
        prof = [[0.0, 0.0], [sz[0] * 100.0, 0.0], [sz[0] * 100.0, sz[2] * 100.0]]
    sub = dict(part)
    sub["profile"] = prof
    sub["taper"] = [1.0, 1.0]
    return build_profile(sub, mn, sz)

def build_lathe(part, mn, sz):
    # profile points are [radius_cm, z_cm]; position_cm was the centre of
    # the base, so the footprint min sits one radius out on x/y.
    cx, cy, z0 = mn[0] + sz[0] / 2, mn[1] + sz[1] / 2, mn[2]
    profile = [(pt[0] / 100.0, pt[1] / 100.0) for pt in part["profile"]]
    seg = 20
    verts, uvs = [], []
    rings = len(profile)
    for ri, (r, pz) in enumerate(profile):
        for s in range(seg):
            t = 2 * math.pi * s / seg
            verts.append((cx + r * math.cos(t), cy + r * math.sin(t), z0 + pz))
            uvs.append((s / seg, ri / max(1, rings - 1)))
    faces = []
    for ri in range(rings - 1):
        for s in range(seg):
            j = (s + 1) % seg
            a, b = ri * seg + s, ri * seg + j
            c, d = (ri + 1) * seg + j, (ri + 1) * seg + s
            faces.append((a, b, c, d))
    if profile[0][0] > 0.001:
        ci = len(verts); verts.append((cx, cy, z0 + profile[0][1])); uvs.append((0.5, 0.0))
        for s in range(seg):
            faces.append((ci, (s + 1) % seg, s))
    if profile[-1][0] > 0.001:
        ci = len(verts); base = (rings - 1) * seg
        verts.append((cx, cy, z0 + profile[-1][1])); uvs.append((0.5, 1.0))
        for s in range(seg):
            faces.append((ci, base + s, base + (s + 1) % seg))
    return _finish_mesh(part, verts, faces, uvs)

def _vsub(a, b): return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def _vcross(a, b): return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
def _vnorm(a):
    l = math.sqrt(sum(v * v for v in a)) or 1.0
    return (a[0] / l, a[1] / l, a[2] / l)

def build_tube(part):
    path = [tuple(v / 100.0 for v in pt) for pt in part["path"]]
    r = float(part.get("radius") or 2) / 100.0
    seg = 10
    verts, uvs = [], []
    n = len(path)
    for i, p in enumerate(path):
        p0 = path[max(0, i - 1)]; p1 = path[min(n - 1, i + 1)]
        d = _vnorm(_vsub(p1, p0))
        up = (1.0, 0.0, 0.0) if abs(d[2]) > 0.9 else (0.0, 0.0, 1.0)
        side = _vnorm(_vcross(d, up))
        upv = _vcross(side, d)
        for s in range(seg):
            t = 2 * math.pi * s / seg
            off = tuple(r * (math.cos(t) * side[k] + math.sin(t) * upv[k]) for k in range(3))
            verts.append((p[0] + off[0], p[1] + off[1], p[2] + off[2]))
            uvs.append((s / seg, i / max(1, n - 1)))
    faces = []
    for i in range(n - 1):
        for s in range(seg):
            j = (s + 1) % seg
            a, b = i * seg + s, i * seg + j
            c, d2 = (i + 1) * seg + j, (i + 1) * seg + s
            faces.append((a, b, c, d2))
    return _finish_mesh(part, verts, faces, uvs)

def build_custom(part):
    # Statue shards and swirls arrive as the exact centimetre mesh
    # generated by statue_geometry.py, so Blender does not carry a
    # second copy of the shape rules.
    mesh = part["custom_mesh"]
    verts = [tuple(v / 100.0 for v in point) for point in mesh["verts_cm"]]
    faces = [tuple(face) for face in mesh["faces"]]
    uvs = [tuple(uv) for uv in mesh.get("uvs", [])]
    return _finish_mesh(part, verts, faces, uvs)

MAT_STATS = dict(D.get("mat_stats") or {})
# full is the ordinary one-process build. Every other mode is one
# swarm worker: it loads only the scenes named in append_blends,
# does only its own domain, and saves only its own folder.
MODE = D.get("swarm_mode") or "full"
__DOMAIN_SOURCE__

def _append_scenes(paths):
    for _blend in paths:
        with bpy.data.libraries.load(_blend, link=False) as (_src, _dst):
            _dst.objects = list(_src.objects)
        for _obj in _dst.objects:
            if _obj is not None and _obj.name not in scene.objects:
                scene.collection.objects.link(_obj)

def _add_bevel(part, obj):
    if part.get("bevel") is not None:
        # An explicit bevel_cm replaces the default softening
        # (0 = sharp). Since v1.19 (C3) it applies to EVERY shape.
        for mod in list(obj.modifiers):
            if mod.type == "BEVEL":
                obj.modifiers.remove(mod)
        if float(part["bevel"]) > 0:
            bevel = obj.modifiers.new("bevel", "BEVEL")
            bevel.width = float(part["bevel"]) / 100.0
            bevel.segments = 3
    else:
        bevel = obj.modifiers.new("soften", "BEVEL")
        bevel.width = 0.012
        bevel.segments = 2

def _apply_displacement(part, obj, mat):
    # True displacement (v1.13, M14): the socket is the truth. The
    # SIMPLE level 2 subdivision is applied at once, before stats,
    # exactly as the sequential build always did.
    if not part.get("material_spec"):
        return False
    out_node = mat.node_tree.nodes.get("Material Output")
    if out_node is None or not out_node.inputs["Displacement"].is_linked:
        return False
    subdiv = obj.modifiers.new("displace-subdiv", "SUBSURF")
    subdiv.subdivision_type = "SIMPLE"
    subdiv.levels = 2
    subdiv.render_levels = 2
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.modifier_apply(modifier=subdiv.name)
    return True

def _record_material(part, mat, displaced):
    if part.get("material_spec"):
        MAT_STATS[part["id"]] = {
            "breadcrumb": part["material_spec"]["breadcrumb"],
            "nodes": len(mat.node_tree.nodes),
            "displacement": displaced,
        }


__SCULPT_SOURCE__

def _subdivide_clay(part, obj):
    # Clay must be a smooth surface, not a subdivided facet grid.
    # SIMPLE subdivision only splits each flat face into smaller
    # flat faces, so a 24-segment body kept its blocky silhouette
    # and facet bands however dense it got.  Round forms therefore
    # take Catmull-Clark - the real limit surface a sculptor works
    # on - and are scaled back to the authored bounds afterwards,
    # because Catmull-Clark pulls a coarse primitive a few percent
    # inside its size and the Description File's size is the truth.
    # Mechanical forms (box, extrude, profile, wedge, shard) keep
    # SIMPLE, so their edges stay edges under the brush.
    levels = int(part.get("sculpt_resolution", 3))
    if levels:
        round_clay = part.get("shape") in (
            "sphere", "cylinder", "lathe", "tube", "swirl")
        def _bounds():
            rows = [tuple(v.co) for v in obj.data.vertices]
            return ([min(r[i] for r in rows) for i in range(3)],
                    [max(r[i] for r in rows) for i in range(3)])
        before = _bounds() if round_clay else None
        subdiv = obj.modifiers.new("clay", "SUBSURF")
        subdiv.subdivision_type = (
            "CATMULL_CLARK" if round_clay else "SIMPLE")
        subdiv.levels = levels
        subdiv.render_levels = levels
        # The editor's clay (skullpt/clay_mesh.py) is this same mesh,
        # so these two are named, not left to Blender's defaults:
        # round clay sits on its limit surface, mechanical SIMPLE
        # caps stay bilinear (the limit step would shift a cap's
        # interior vertices inside its own plane), and quality keeps
        # up with level 4, whose poles and cap centres the default
        # quality 3 leaves off the true limit.
        subdiv.use_limit_surface = round_clay
        subdiv.quality = max(3, levels)
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.modifier_apply(modifier=subdiv.name)
        if before is not None:
            lo, hi = _bounds()
            for v in obj.data.vertices:
                for i in range(3):
                    span = hi[i] - lo[i]
                    if span > 1e-9:
                        v.co[i] = (before[0][i] + (v.co[i] - lo[i])
                                   * (before[1][i] - before[0][i]) / span)
    for poly in obj.data.polygons:
        poly.use_smooth = True
    obj.data.update()

def _clay_arrays(obj):
    obj.data.update()
    matrix = obj.matrix_world
    normal_matrix = matrix.to_3x3().inverted().transposed()
    vertices = [tuple(matrix @ v.co) for v in obj.data.vertices]
    normals = []
    for v in obj.data.vertices:
        normal = normal_matrix @ v.normal
        normals.append(tuple(normal.normalized()) if normal.length
                       else (0.0, 0.0, 1.0))
    neighbours = [[] for _ in vertices]
    for edge in obj.data.edges:
        a, b = edge.vertices
        neighbours[a].append(b)
        neighbours[b].append(a)
    return vertices, normals, neighbours

def _live_sculpt_key(part_id):
    import hashlib
    return hashlib.sha256(str(part_id).encode("utf-8")).hexdigest()

def _write_live_json(path, row):
    # Atomic in this worker's own folder: the window can poll at any
    # moment and sees either no artifact or the whole artifact,
    # never half a stroke.
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp-" + str(os.getpid())
    with open(tmp, "w") as fh:
        json.dump(row, fh, separators=(",", ":"))
        fh.write("\n")
        fh.flush()
    os.replace(tmp, path)

def _land_sculpt_base(part, obj, vertices):
    # The exact subdivided clay this worker measured, in Blender's
    # vertex order. The viewport tessellation has different
    # numbering, so deltas alone could never be shown honestly.
    import hashlib
    payload = {
        "vertices_m": [list(vertex) for vertex in vertices],
        "faces": [list(poly.vertices) for poly in obj.data.polygons],
    }
    digest = hashlib.sha256(json.dumps(
        payload, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")).hexdigest()
    row = dict(payload)
    row.update({"schema": 1, "kind": "sculpt_base",
                "part_id": part["id"], "base_sha256": digest,
                "shape": part.get("shape", "")})
    _write_live_json(os.path.join(
        OUT, "live-sculpt",
        "base-" + _live_sculpt_key(part["id"]) + ".json"), row)
    return digest

def _land_sculpt_stroke(task, record, digest):
    row = dict(record)
    row.update({"schema": 1, "kind": "sculpt_stroke",
                "task_id": task, "lane": D["slug"],
                "base_sha256": digest})
    _write_live_json(os.path.join(
        OUT, "live-sculpt",
        "stroke-%s-%s.json" % (_live_sculpt_key(record["part_id"]),
                                record["index"])), row)

def _apply_sculpt_deltas(obj, total):
    inverse = obj.matrix_world.to_3x3().inverted()
    for index, delta in total.items():
        obj.data.vertices[int(index)].co += inverse @ Vector(delta)
    obj.data.update()

def _sum_deltas(total, deltas):
    for index, delta in deltas.items():
        at = total.setdefault(int(index), [0.0, 0.0, 0.0])
        for i in range(3):
            at[i] += float(delta[i])

def _sculpt_full(part, obj):
    _subdivide_clay(part, obj)
    arrays = _clay_arrays(obj)
    total = {}
    for stroke in part.get("sculpt") or []:
        _sum_deltas(total, sculpt_delta(*arrays, stroke))
    _apply_sculpt_deltas(obj, total)

if MODE != "full" and D.get("append_blends"):
    if MODE == "assembly":
        _ds_event("task_started", "assembly", phase="merging worker scenes")
    _append_scenes(D["append_blends"])
    if MODE == "assembly":
        _ds_event("task_completed", "assembly")

for part in (D["parts"] if MODE in ("full", "geometry") else []):
    # A job that carries a real mesh does not rebuild the mesh's
    # stand-in boxes (T21/T30): the mesh itself is imported below and
    # already occupies that volume. Hand-added parts (floor, props)
    # still build.
    if D.get("mesh_file") and part["type"] == "imported":
        _ds_event("task_skipped", "part:" + part["id"],
                  detail="The imported mesh already carries this part.")
        continue
    _ds_event("task_started", "part:" + part["id"], phase="geometry")
    mn = [v / 100.0 for v in part["min"]]
    sz = [v / 100.0 for v in part["size"]]
    center = (mn[0] + sz[0] / 2, mn[1] + sz[1] / 2, mn[2] + sz[2] / 2)
    shape = part["shape"]
    if shape == "extrude" and part["profile"]:
        obj = build_extrude(part, mn, sz)
    elif shape == "profile" and part["profile"]:
        obj = build_profile(part, mn, sz)
    elif shape == "wedge":
        obj = build_wedge(part, mn, sz)
    elif shape == "lathe" and part["profile"]:
        obj = build_lathe(part, mn, sz)
    elif shape == "tube" and part["path"]:
        obj = build_tube(part)
    elif shape in ("shard", "swirl") and part.get("custom_mesh"):
        obj = build_custom(part)
    elif shape == "cylinder":
        bpy.ops.mesh.primitive_cylinder_add(vertices=24, radius=sz[0] / 2, depth=sz[2], location=center)
        obj = bpy.context.active_object
        obj.dimensions = (max(sz[0], 0.01), max(sz[1], 0.01), max(sz[2], 0.01))
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    elif shape == "sphere":
        bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=12, radius=1.0, location=center)
        obj = bpy.context.active_object
        obj.dimensions = (max(sz[0], 0.01), max(sz[1], 0.01), max(sz[2], 0.01))
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        bpy.ops.object.shade_smooth()
    else:
        bpy.ops.mesh.primitive_cube_add(location=center)
        obj = bpy.context.active_object
        obj.dimensions = (max(sz[0], 0.01), max(sz[1], 0.01), max(sz[2], 0.01))
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        if MODE == "full" and not part.get("sculpt") and part["type"] not in ("floor", "ground") and min(sz) > 0.03:
            bevel = obj.modifiers.new("soften", "BEVEL")
            bevel.width = 0.012
            bevel.segments = 2
    if MODE == "full" and not part.get("sculpt") and part.get("bevel") is not None:
        _add_bevel(part, obj)
    obj.name = part["id"]
    if MODE == "geometry":
        _ds_event("task_completed", "part:" + part["id"])
        continue
    if part.get("sculpt"):
        _sculpt_full(part, obj)
        if part.get("bevel_work"):
            _add_bevel(part, obj)
    _ds_event("task_progress", "part:" + part["id"], phase="material",
              detail="Making the material for " + part["id"] + ".")
    mat = make_material(part)
    obj.data.materials.append(mat)
    displaced = _apply_displacement(part, obj, mat)
    _record_material(part, mat, displaced)
    _ds_event("task_completed", "part:" + part["id"])

if MODE == "sculpt":
    _arrays = {}
    _base_digests = {}
    for part in D["parts"]:
        obj = bpy.data.objects.get(part["id"])
        if obj is None or obj.type != "MESH":
            raise RuntimeError("worker scene has no mesh for " + part["id"])
        _subdivide_clay(part, obj)
        _arrays[part["id"]] = _clay_arrays(obj)
        _base_digests[part["id"]] = _land_sculpt_base(
            part, obj, _arrays[part["id"]][0])
    _records = []
    for _stroke in D.get("sculpt_strokes") or []:
        _task = "sculpt:%s:%s" % (_stroke["part_id"], _stroke["index"])
        _ds_event("task_started", _task, phase=_stroke["stroke"]["tool"])
        _deltas = sculpt_delta(*_arrays[_stroke["part_id"]],
                               _stroke["stroke"])
        _record = {
            "part_id": _stroke["part_id"], "index": _stroke["index"],
            "tool": _stroke["stroke"]["tool"],
            "deltas": {str(i): d for i, d in sorted(_deltas.items())}}
        _records.append(_record)
        # The delta lands before completion is reported. The live
        # window gates on both, so an in-progress stroke is never
        # shown as finished and a finished one is ready at once.
        _land_sculpt_stroke(
            _task, _record, _base_digests[_stroke["part_id"]])
        _ds_event("task_completed", _task)
    _write_live_json(os.path.join(OUT, D["slug"] + ".sculpt.json"),
                     {"strokes": _records})

if MODE == "sculpt_merge":
    _strokes = []
    for _path in D.get("sculpt_delta_files") or []:
        with open(_path) as fh:
            _strokes.extend(json.load(fh)["strokes"])
    _order = {p["id"]: i for i, p in enumerate(D["parts"])}
    _strokes.sort(key=lambda x: (_order.get(x["part_id"], 0), x["index"]))
    for part in D["parts"]:
        _task = "sculpt-merge:" + part["id"]
        _ds_event("task_started", _task, phase="sculpt merge")
        obj = bpy.data.objects.get(part["id"])
        if obj is None or obj.type != "MESH":
            raise RuntimeError("worker scene has no mesh for " + part["id"])
        _subdivide_clay(part, obj)
        _total = {}
        for _stroke in _strokes:
            if _stroke["part_id"] == part["id"]:
                _sum_deltas(_total, _stroke["deltas"])
        _apply_sculpt_deltas(obj, _total)
        _ds_event("task_completed", _task)

# Focused cluster workers. Each loaded the previous worker's scene
# above, touches only the parts named for its domain, and keeps the
# sequential order: sculpt, bevel, color, recipes, textures, cuts.
if MODE in ("bevel", "color", "materials", "textures"):
    _words = {"bevel": "bevel", "color": "color",
              "materials": "material", "textures": "texture"}
    for part in D["parts"]:
        _task = _words[MODE] + ":" + part["id"]
        _ds_event("task_started", _task, phase=MODE)
        obj = bpy.data.objects.get(part["id"])
        if obj is None or obj.type != "MESH":
            raise RuntimeError("worker scene has no mesh for " + part["id"])
        if MODE == "bevel":
            _add_bevel(part, obj)
        elif MODE == "color":
            obj.data.materials.append(make_material(part, phase="color"))
        else:
            mat = obj.data.materials[0] if obj.data.materials else None
            if mat is None:
                raise RuntimeError("color worker left no material for "
                                   + part["id"])
            make_material(part, phase=MODE, mat=mat)
            if MODE == "materials":
                _record_material(part, mat,
                                 _apply_displacement(part, obj, mat))
        _ds_event("task_completed", _task)

def _make_cutter(spec, name):
    # Boolean cutter geometry (v1.19, C2): built only to be cut out
    # of its part - never materialed, never exported. Positions are
    # scene cm: box by min corner, cylinder by centre, profile by
    # min corner swept width_cm along Y (the build_profile rules).
    cshape = spec.get("shape", "box")
    pos = [float(v) / 100.0 for v in spec["position_cm"]]
    if cshape == "cylinder":
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=32, radius=float(spec["radius_cm"]) / 100.0,
            depth=float(spec["depth_cm"]) / 100.0, location=tuple(pos))
        obj = bpy.context.active_object
        axis = spec.get("axis", "z")
        if axis == "y":
            obj.rotation_euler = (math.radians(90), 0, 0)
        elif axis == "x":
            obj.rotation_euler = (0, math.radians(90), 0)
        if axis in ("x", "y"):
            bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
        obj.name = name
        return obj
    if cshape == "profile":
        prof = spec["profile_cm"]
        sz = [max(float(pt[0]) for pt in prof) / 100.0,
              float(spec["width_cm"]) / 100.0,
              max(float(pt[1]) for pt in prof) / 100.0]
        return build_profile({"id": name, "profile": prof, "taper": [1.0, 1.0]},
                             pos, sz)
    size = [float(v) / 100.0 for v in spec["size_cm"]]
    center = tuple(pos[i] + size[i] / 2 for i in range(3))
    bpy.ops.mesh.primitive_cube_add(location=center)
    obj = bpy.context.active_object
    obj.dimensions = tuple(max(v, 0.001) for v in size)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.name = name
    return obj

# Boolean subtraction (v1.19, C2): each part's "subtract" cutters are
# cut out of it with an EXACT boolean, applied at once so the GLB
# carries the real openings (wheel arches, grille mouths). The
# bevel modifiers sit BELOW the boolean in the stack, so panel
# edges stay softened while the cut edges stay crisp. Cutters are
# deleted as soon as their cut lands.
CUTS = 0
for part in (D["parts"] if MODE in ("full", "cuts") else []):
    cuts = part.get("subtract") or []
    if not cuts:
        continue
    _ds_event("task_started", "cuts:" + part["id"], phase="boolean cuts")
    target = bpy.data.objects.get(part["id"])
    if target is None or target.type != "MESH":
        _ds_event("task_skipped", "cuts:" + part["id"],
                  detail="The built mesh for this part was not found.")
        continue
    for ci, spec in enumerate(cuts):
        cutter = _make_cutter(spec, "__cut_%s_%d" % (part["id"], ci))
        mod = target.modifiers.new("cut%d" % ci, "BOOLEAN")
        mod.operation = "DIFFERENCE"
        if hasattr(mod, "solver"):
            mod.solver = "EXACT"
        mod.object = cutter
        bpy.ops.object.select_all(action="DESELECT")
        target.select_set(True)
        bpy.context.view_layer.objects.active = target
        bpy.ops.object.modifier_apply(modifier=mod.name)
        target.select_set(False)
        bpy.data.objects.remove(cutter, do_unlink=True)
        CUTS += 1
    _ds_event("task_completed", "cuts:" + part["id"])
print("DS_CUTS", CUTS)

if MODE in ("full", "mesh") and D.get("mesh_file"):
    _ds_event("task_started", "import-mesh")
    # The real mesh behind the job (T21/T30): imported before stats,
    # LODs and the GLB export, so it counts everywhere the built parts
    # count. .obj/.stl sources are measured as centimetres on ingest
    # but Blender imports one source unit as one metre, so the
    # recorded import scale (0.01 for those formats) is applied here.
    before = set(bpy.data.objects.keys())
    fmt = D.get("mesh_format", "glb")
    if fmt == "glb":
        bpy.ops.import_scene.gltf(filepath=D["mesh_file"])
    elif fmt == "obj":
        # bpy.ops.import_scene.obj was removed in Blender 4.0; the
        # operator moved to bpy.ops.wm.obj_import. The hasattr check
        # keeps the script working on older Blender too.
        if hasattr(bpy.ops.wm, "obj_import"):
            bpy.ops.wm.obj_import(filepath=D["mesh_file"])
        else:
            bpy.ops.import_scene.obj(filepath=D["mesh_file"])
    elif fmt == "stl":
        if hasattr(bpy.ops.wm, "stl_import"):
            bpy.ops.wm.stl_import(filepath=D["mesh_file"])
        else:
            bpy.ops.import_mesh.stl(filepath=D["mesh_file"])
    elif fmt == "fbx":
        bpy.ops.import_scene.fbx(filepath=D["mesh_file"])
    else:
        raise RuntimeError("unsupported mesh format: " + str(fmt))
    scale = float(D.get("mesh_scale") or 1.0)
    if scale != 1.0:
        for name in list(bpy.data.objects.keys()):
            if name not in before:
                obj = bpy.data.objects[name]
                obj.scale = (scale, scale, scale)
                bpy.context.view_layer.objects.active = obj
                bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    print("DS_MESH", D["mesh_file"])
    _ds_event("task_completed", "import-mesh")

if MODE == "full" and D.get("append_blends"):
    _ds_event("task_started", "assembly", phase="merging worker scenes")
    _append_scenes(D["append_blends"])
    _ds_event("task_completed", "assembly")

# Lights and cameras are real objects, so a duplicate worker per
# light or camera saves its own scene and assembly appends it. The
# same functions run in a sequential build.
for _light in (D.get("lights") or [] if MODE in ("full", "lighting") else []):
    _ds_event("task_started", "light:" + _light["name"], phase="lighting")
    _apply_light(_light)
    _ds_event("task_completed", "light:" + _light["name"])

for cam in (D["cameras"] if MODE in ("full", "camera") else []):
    _ds_event("task_started", "camera:" + cam["name"])
    _apply_camera(cam)
    _ds_event("task_completed", "camera:" + cam["name"])

# Post-assembly domains. A duplicate worker applies only its slice
# to the assembled scene and writes what Blender read back; the
# apply worker applies every record in plan order; a sequential
# build applies the same items here, before measure and export.
if MODE == "scene_work":
    _item = D["scene_work"][0]
    _ds_event("task_started", "scene:" + _item["key"],
              phase=_item["domain"])
    _records = _apply_scene_work([_item])
    with open(os.path.join(OUT, D["slug"] + ".scene.json"), "w") as fh:
        json.dump({"items": [_item], "records": _records}, fh, indent=2)
    _ds_event("task_completed", "scene:" + _item["key"])
if MODE == "scene_apply":
    _ds_event("task_started", "apply-scene-settings",
              phase="scene settings")
    _items = []
    for _path in D.get("scene_setting_files") or []:
        with open(_path) as fh:
            _items.extend(json.load(fh)["items"])
    _records = _apply_scene_work(_items)
    with open(os.path.join(OUT, D["slug"] + ".scene.json"), "w") as fh:
        json.dump({"items": _items, "records": _records}, fh, indent=2)
    _ds_event("task_completed", "apply-scene-settings")
if MODE == "full" and D.get("scene_work"):
    _apply_scene_work(D["scene_work"])

# Rendering is the second phase (generate_render_script): the build
# script creates the camera objects and stops. The render script opens
# the saved .blend and renders them, so an engine fallback re-runs
# renders only (P3).
def _mesh_measure(em, matrix):
    # Volume, surface area and centroid of an evaluated mesh, in
    # world space (P2-14): the divergence-theorem sum over the loop
    # triangles. Volume is translation-invariant; the centroid is
    # not, so the object's world matrix goes in first. An open or
    # flat mesh (a tube has no caps) has no honest enclosed volume:
    # it reports the signed sum's magnitude like any other mesh and
    # the physics stage decides what the number means (shell parts
    # use area x wall, never this volume). The centroid falls back
    # to the area-weighted face centroid when the volume vanishes.
    em.calc_loop_triangles()
    verts = em.vertices
    vol6 = 0.0
    area = 0.0
    cx = cy = cz = 0.0
    ax = ay = az = 0.0
    for tri in em.loop_triangles:
        a = matrix @ verts[tri.vertices[0]].co
        b = matrix @ verts[tri.vertices[1]].co
        c = matrix @ verts[tri.vertices[2]].co
        ux, uy, uz = b.x - a.x, b.y - a.y, b.z - a.z
        vx, vy, vz = c.x - a.x, c.y - a.y, c.z - a.z
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        tarea = 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)
        area += tarea
        ax += tarea * (a.x + b.x + c.x) / 3.0
        ay += tarea * (a.y + b.y + c.y) / 3.0
        az += tarea * (a.z + b.z + c.z) / 3.0
        w = (a.x * (b.y * c.z - b.z * c.y)
             - a.y * (b.x * c.z - b.z * c.x)
             + a.z * (b.x * c.y - b.y * c.x))
        vol6 += w
        cx += w * (a.x + b.x + c.x)
        cy += w * (a.y + b.y + c.y)
        cz += w * (a.z + b.z + c.z)
    volume = abs(vol6) / 6.0
    if abs(vol6) > 1e-12:
        centroid = (cx / (4.0 * vol6), cy / (4.0 * vol6),
                    cz / (4.0 * vol6))
    elif area > 0:
        centroid = (ax / area, ay / area, az / area)
    else:
        centroid = (0.0, 0.0, 0.0)
    return volume, area, centroid

if MODE in ("full", "measure"):
    _ds_event("task_started", "measure")
    dg = bpy.context.evaluated_depsgraph_get()
    stats = {"parts": {}, "total_tris": 0, "materials": MAT_STATS,
             "wear_nodes": (len(_WEAR_GROUP.nodes) if _WEAR_GROUP else int(D.get("wear_nodes") or 0))}
    for o in scene.objects:
        if o.type != "MESH":
            continue
        eo = o.evaluated_get(dg)
        em = eo.to_mesh()
        tris = 0
        for poly in em.polygons:
            tris += max(0, len(poly.vertices) - 2)
        volume, area, centroid = _mesh_measure(em, eo.matrix_world)
        stats["parts"][o.name] = {"tris": tris, "uv": bool(o.data.uv_layers),
                                  "volume_m3": round(volume, 6),
                                  "area_m2": round(area, 6),
                                  "centroid_m": [round(v, 4) for v in centroid]}
        stats["total_tris"] += tris
        eo.to_mesh_clear()
    with open(os.path.join(OUT, D["slug"] + ".stats.json"), "w") as fh:
        json.dump(stats, fh, indent=2)
    print("DS_STATS total_tris", stats["total_tris"])
    _ds_event("task_completed", "measure")


if (MODE == "full" and D["game_ready"]) or MODE in ("lod1", "lod2", "collision"):
    mesh_objs = [o for o in scene.objects if o.type == "MESH"]
    for ratio, suffix in [x for x in ((0.5, "lod1"), (0.25, "lod2")) if MODE == "full" or MODE == x[1]]:
        _ds_event("task_started", "export-" + suffix)
        lod_path = os.path.join(OUT, D["slug"] + "_" + suffix + ".glb")
        # LOD export (v1.10, N53): DECIMATE in the stack, evaluated
        # by the exporter. The exporter special-cases armatures, so
        # skinned meshes keep their skins through export_apply=True
        # (verified against real Blender 4.5.9 on a shape-keyed MPFB
        # human: lod1/lod2 carry skins and fewer triangles than the
        # main GLB). Bevels are hidden for the LOD pass: baking the
        # default "soften" bevel into a LOD inflates it past the
        # main GLB (a 12-tri box became 54 tris at lod1). A hidden
        # modifier is skipped by the exporter; both visibility
        # flags are saved and restored, so the main export and the
        # renders are unaffected.
        added = []
        hidden = []
        for o in mesh_objs:
            for mod in o.modifiers:
                if mod.type == "BEVEL" and (
                        mod.show_viewport or mod.show_render):
                    hidden.append((mod, mod.show_viewport,
                                   mod.show_render))
                    mod.show_viewport = False
                    mod.show_render = False
            mod = o.modifiers.new("lod", "DECIMATE")
            mod.ratio = ratio
            added.append((o, mod))
        bpy.ops.export_scene.gltf(filepath=lod_path, export_format="GLB", export_apply=True)
        for o, mod in added:
            o.modifiers.remove(mod)
        for mod, viewport, render in hidden:
            mod.show_viewport = viewport
            mod.show_render = render
        print("DS_LOD", lod_path)
        _ds_event("task_completed", "export-" + suffix)
    if MODE in ("full", "collision"):
        ucx_objs = []
        for part in (D.get("collision_parts") or D["parts"]):
            _ds_event("task_started", "collision:" + part["id"], phase="collision")
            mn = [v / 100.0 for v in part["min"]]
            sz = [max(v / 100.0, 0.01) for v in part["size"]]
            center = (mn[0] + sz[0] / 2, mn[1] + sz[1] / 2, mn[2] + sz[2] / 2)
            bpy.ops.mesh.primitive_cube_add(location=center)
            o = bpy.context.active_object
            o.dimensions = tuple(sz)
            bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
            o.name = "UCX_" + part["id"]
            ucx_objs.append(o)
            _ds_event("task_completed", "collision:" + part["id"])
        if D.get("character"):
            # The human gets a collision box too (v1.7, T26): a character
            # job may have no prop parts at all, and without this its
            # collision export would be empty.
            cb = D["character"]["bounds"]
            mn = [v / 100.0 for v in cb["min"]]
            sz = [max(v / 100.0, 0.01) for v in cb["size"]]
            center = (mn[0] + sz[0] / 2, mn[1] + sz[1] / 2, mn[2] + sz[2] / 2)
            bpy.ops.mesh.primitive_cube_add(location=center)
            o = bpy.context.active_object
            o.dimensions = tuple(sz)
            bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
            o.name = "UCX_character"
            ucx_objs.append(o)
        _ds_event("task_started", "export-collision")
        bpy.ops.object.select_all(action="DESELECT")
        for o in ucx_objs:
            o.select_set(True)
        collision_path = os.path.join(OUT, D["slug"] + "_collision.glb")
        bpy.ops.export_scene.gltf(filepath=collision_path, export_format="GLB", use_selection=True)
        bpy.ops.object.select_all(action="DESELECT")
        print("DS_COLLISION", collision_path)
        _ds_event("task_completed", "export-collision")

if MODE == "export" or (MODE == "full" and D.get("export_glb", True)):
    _ds_event("task_started", "export-glb")
    glb_path = os.path.join(OUT, D["slug"] + ".glb")
    bpy.ops.export_scene.gltf(filepath=glb_path, export_format="GLB")
    print("DS_GLB", glb_path)
    _ds_event("task_completed", "export-glb")
if MODE not in ("full", "measure"):
    # The worker's own record: what its scene holds, any material
    # node counts it measured, and its real resident memory, so
    # the RAM reservations stay answerable to fact.
    _rss = None
    try:
        for _line in open("/proc/self/status"):
            if _line.startswith("VmRSS:"):
                _rss = int(_line.split()[1]) // 1024
    except Exception:
        pass
    with open(os.path.join(OUT, D["slug"] + ".stats.json"), "w") as fh:
        json.dump({"parts": {}, "total_tris": 0, "materials": MAT_STATS,
                   "wear_nodes": len(_WEAR_GROUP.nodes) if _WEAR_GROUP else 0,
                   "objects": sorted(o.name for o in scene.objects),
                   "mode": MODE, "rss_mb": _rss}, fh, indent=2)
if MODE in ("full", "geometry", "sculpt_merge", "bevel", "color", "materials",
            "textures", "cuts", "lighting", "camera", "mesh", "assembly",
            "scene_apply"):
    _ds_event("task_started", "save-blend")
    blend_path = os.path.join(OUT, D["slug"] + ".blend")
    bpy.ops.wm.save_as_mainfile(filepath=blend_path)
    print("DS_BLEND", blend_path)
    _ds_event("task_completed", "save-blend")
print("DS_DONE")
'''

_BUILD_TEMPLATE = (_BUILD_TEMPLATE_HEAD + _MATERIAL_TEMPLATE
                   + _BUILD_TEMPLATE_TAIL)


# The material preview (v1.11, M3): one cube with the material, one
# camera, one sun, a 128x96 render. Shares _MATERIAL_TEMPLATE with
# the build script, so the preview is the same recipe the build
# uses - not a second implementation that can drift.
_PREVIEW_TEMPLATE_HEAD = r'''
import bpy, math, os
from mathutils import Vector

D = __PAYLOAD__
OUT = D["out"]
os.makedirs(OUT, exist_ok=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

world = bpy.data.worlds.new("DSPreviewWorld")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes["Background"]
bg.inputs[0].default_value = (0.09, 0.09, 0.1, 1.0)
bg.inputs[1].default_value = 0.8
'''

_PREVIEW_TEMPLATE_TAIL = r'''
part = D["parts"][0]
# A flat sample slab, not a cube: 60 x 40 cm shows several 12 cm
# board rows on the top face, where a 20 cm cube shows none.
bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0.02))
obj = bpy.context.active_object
obj.dimensions = (0.6, 0.4, 0.04)
bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
obj.data.materials.append(make_material(part))

sun_data = bpy.data.lights.new("Sun", "SUN")
sun_data.energy = 3.0
sun = bpy.data.objects.new("Sun", sun_data)
scene.collection.objects.link(sun)
sun.rotation_euler = (math.radians(50), math.radians(10), math.radians(-35))

cam_data = bpy.data.cameras.new("Preview")
cam_obj = bpy.data.objects.new("Preview", cam_data)
scene.collection.objects.link(cam_obj)
cam_obj.location = (0.35, -0.45, 0.42)
scene.camera = cam_obj
direction = Vector((0, 0, 0.02)) - cam_obj.location
cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

scene.render.engine = os.environ.get("DS_ENGINE", "BLENDER_EEVEE_NEXT")
if scene.render.engine == "CYCLES":
    scene.cycles.samples = 16
scene.render.resolution_x = 128
scene.render.resolution_y = 96
scene.render.filepath = os.path.join(OUT, D["slug"] + ".png")
bpy.ops.render.render(write_still=True)
print("DS_PREVIEW_OK", scene.render.filepath)
'''

_PREVIEW_TEMPLATE = (_PREVIEW_TEMPLATE_HEAD + _MATERIAL_TEMPLATE
                     + _PREVIEW_TEMPLATE_TAIL)


# The render phase (P3): opens the .blend the build script saved and
# renders each camera in it. The engine comes from DS_ENGINE (the
# caller picks it); resolution, samples and denoise from the payload.
_RENDER_TEMPLATE = r'''
import bpy, os

D = __PAYLOAD__
OUT = D["out"]
os.makedirs(OUT, exist_ok=True)
__LIVE_EVENT_HELPER__
if D.get("start_task"):
    _ds_event("task_completed", D["start_task"])
    _ds_event("task_started", D.get("open_task") or "open-render-scene")

blend_path = os.path.join(OUT, D["slug"] + ".blend")
bpy.ops.wm.open_mainfile(filepath=blend_path)
scene = bpy.context.scene

engine = os.environ.get("DS_ENGINE", "BLENDER_EEVEE_NEXT")
try:
    scene.render.engine = engine
except Exception:
    scene.render.engine = "CYCLES"
if scene.render.engine == "CYCLES":
    scene.cycles.samples = int(D.get("samples", 24))
    if D.get("denoise"):
        scene.cycles.use_denoising = True
scene.render.resolution_x = int(D["res"])
scene.render.resolution_y = int(int(D["res"]) * 0.75)
scene.render.image_settings.file_format = "PNG"
if D.get("render_threads"):
    # Parallel render workers share the PC instead of each
    # spawning a thread per core on top of the others.
    scene.render.threads_mode = "FIXED"
    scene.render.threads = int(D["render_threads"])
_ds_event("task_completed", D.get("open_task") or "open-render-scene")

for cam in D["cameras"]:
    _ds_event("task_started", "render:" + cam["file"], phase="rendering")
    cam_obj = scene.objects.get(cam["name"])
    if cam_obj is None:
        raise RuntimeError("camera not found in the built scene: " + str(cam["name"]))
    scene.camera = cam_obj
    scene.render.filepath = os.path.join(OUT, cam["file"])
    bpy.ops.render.render(write_still=True)
    print("DS_RENDER", scene.render.filepath)
    _ds_event("task_completed", "render:" + cam["file"])
print("DS_DONE")
'''


# The bake phase (v1.13, M12): opens the .blend the build script saved
# and bakes one material at a time into a PBR texture pack. Cycles,
# 1 sample, CPU - baking is deterministic at 1 sample, so more
# samples would only burn time. The .blend on disk is never saved
# over: the image nodes and the temp materials live only in this
# run. The host (skullpt.bake) decides which parts bake and which
# maps each gets; glass never reaches this script.
#
# Two Blender behaviours this template works around (both probed on
# 4.5.9, not assumed):
#  - bpy.ops.object.bake() ignores scene.cycles.bake_type - the
#    operator's own `type` property is sticky across calls, so the
#    type is passed explicitly on every call.
#  - There is no albedo-only DIFFUSE bake: with direct and indirect
#    off, the colour pass bakes black. So the colour map is baked
#    like the height map - a temp copy of the material rewired to
#    emit the Base Color chain, baked as EMIT.
_BAKE_TEMPLATE = r'''
import bpy, os

D = __PAYLOAD__
OUT = D["out"]
RES = int(D["res"])

blend_path = os.path.join(OUT, D["slug"] + ".blend")
bpy.ops.wm.open_mainfile(filepath=blend_path)
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 1
scene.cycles.device = "CPU"
scene.render.bake.margin = 8
scene.render.bake.use_clear = True

def _bake_map(obj, mat, map_name, path, bake_type):
    """Bake one map of one material into a PNG at path. Returns
    True on success. The image node is added to the material for
    the bake and removed after, and the image is freed - a 1024
    bake holds one image at a time, never the whole pack. The bake
    type is passed to the operator explicitly: the operator ignores
    scene.cycles.bake_type (probed on 4.5.9)."""
    nt = mat.node_tree
    img = bpy.data.images.new("bake_" + map_name, width=RES,
                              height=RES, alpha=False,
                              float_buffer=False)
    node = nt.nodes.new("ShaderNodeTexImage")
    node.image = img
    node.select = True
    nt.nodes.active = node
    if map_name in ("roughness", "normal", "height"):
        img.colorspace_settings.name = "Non-Color"
    if map_name == "normal":
        scene.render.bake.normal_space = "TANGENT"
    bpy.ops.object.bake(type=bake_type)
    img.filepath_raw = path
    img.file_format = "PNG"
    img.save()
    nt.nodes.remove(node)
    bpy.data.images.remove(img)
    return os.path.exists(path) and os.path.getsize(path) > 0

def _emit_material(mat, source):
    """A temp copy of `mat` rewired to emit one thing: the Base
    Color chain ("color") or the bump height ("height"). The source
    socket feeds an Emission node, so an EMIT bake writes it as a
    map. Returns the temp material, or None when the source is
    missing (no bump chain for height; no Principled BSDF or no
    Base Color for colour)."""
    nt = mat.node_tree
    if source == "color":
        bsdf = None
        for node in nt.nodes:
            if node.type == "BSDF_PRINCIPLED":
                bsdf = node
                break
        if bsdf is None:
            return None
        default = None
        if not bsdf.inputs["Base Color"].is_linked:
            default = tuple(bsdf.inputs["Base Color"].default_value)
    else:  # height
        bump = None
        for node in nt.nodes:
            if node.type == "BUMP":
                bump = node
                break
        if bump is None or not bump.inputs["Height"].is_linked:
            return None
        default = None
    tmp = mat.copy()
    tmp.name = mat.name + "_bake_" + source
    tnt = tmp.node_tree
    src = None
    if source == "color":
        bsdf = None
        for node in tnt.nodes:
            if node.type == "BSDF_PRINCIPLED":
                bsdf = node
                break
        inp = bsdf.inputs["Base Color"]
        if inp.is_linked:
            src = inp.links[0].from_socket
    else:
        bump = None
        for node in tnt.nodes:
            if node.type == "BUMP":
                bump = node
                break
        src = bump.inputs["Height"].links[0].from_socket
    out = tnt.nodes["Material Output"]
    for link in list(out.inputs["Surface"].links):
        tnt.links.remove(link)
    em = tnt.nodes.new("ShaderNodeEmission")
    if src is not None:
        tnt.links.new(src, em.inputs["Color"])
    else:
        em.inputs["Color"].default_value = default
    tnt.links.new(em.outputs["Emission"], out.inputs["Surface"])
    return tmp

for job in D["parts"]:
    part_id = job["id"]
    obj = scene.objects.get(part_id)
    if obj is None:
        print("DS_BAKE_SKIP", part_id, "not in the built scene")
        continue
    if obj.type != "MESH":
        print("DS_BAKE_SKIP", part_id, "not a mesh")
        continue
    if not obj.data.uv_layers:
        print("DS_BAKE_SKIP", part_id, "has no UV map to bake onto")
        continue
    if not obj.data.materials:
        print("DS_BAKE_SKIP", part_id, "has no material")
        continue
    mat = obj.data.materials[0]
    if mat is None or not mat.use_nodes:
        print("DS_BAKE_SKIP", part_id, "material has no node tree")
        continue
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    for map_name in job["maps"]:
        path = os.path.join(
            OUT, D["slug"] + "-" + part_id + "-" + map_name + ".png")
        if map_name in ("color", "height"):
            # Colour and height bake through a temp material that
            # emits the source chain (see the note above the
            # template): there is no albedo-only DIFFUSE bake.
            tmp = _emit_material(mat, map_name)
            if tmp is None:
                reason = ("no bump chain to bake height from"
                          if map_name == "height" else
                          "no base colour to bake")
                print("DS_BAKE_SKIP", part_id, map_name, reason)
                continue
            obj.data.materials[0] = tmp
            try:
                ok = _bake_map(obj, tmp, map_name, path, "EMIT")
            finally:
                obj.data.materials[0] = mat
                bpy.data.materials.remove(tmp)
        else:
            bake_type = {"roughness": "ROUGHNESS",
                         "normal": "NORMAL"}[map_name]
            ok = _bake_map(obj, mat, map_name, path, bake_type)
        if ok:
            print("DS_BAKE", part_id, map_name, path)
        else:
            print("DS_BAKE_SKIP", part_id, map_name,
                  "the bake did not land")
    obj.select_set(False)
print("DS_BAKE_DONE")
'''


def generate_bake_script(payload: dict) -> str:
    """The bake script for a payload built by skullpt.bake: opens
    the job's .blend and bakes one material at a time into its PBR
    pack. Pure function."""
    return _BAKE_TEMPLATE.replace("__PAYLOAD__", repr(payload))


def _expected_outputs(desc: dict, slug: str) -> list[str]:
    data = scene_data(desc)
    names = [f"{slug}.blend", f"{slug}.glb", f"{slug}.stats.json"]
    if desc.get("game_ready"):
        names += [f"{slug}_lod1.glb", f"{slug}_lod2.glb", f"{slug}_collision.glb"]
    for cam in domains_mod.expand_cameras(data["cameras"]) + [{"name": "Iso (auto)"}]:
        safe = _slug(str(cam["name"]))
        names.append(f"render-{safe}.png")
    return names


def _landed(out_dir: Path, names: list[str]) -> list[str]:
    return [n for n in names
            if (out_dir / n).exists() and (out_dir / n).stat().st_size > 0]


def _run_blender(exe: str, script_path: Path, engine: str, timeout: int = 1200,
                 cancel=None, on_line=None) -> str:
    """Run Blender once. A timeout is a result, not an explosion: EEVEE can
    hang forever on a headless machine with no GL context, and the caller
    needs the chance to fall back to Cycles instead of dying with it.
    `cancel`, when given, is a threading.Event - a set event kills the
    Blender process and raises governor.Cancelled (v1.9, N8). `on_line`,
    when given, is called with each output line as it arrives (v1.9, N9)."""
    from . import subproc

    env = dict(os.environ)
    env["DS_ENGINE"] = engine
    # Blender's embedded Python block-buffers a piped stdout; without
    # this the lines arrive in bursts instead of live.
    env["PYTHONUNBUFFERED"] = "1"
    try:
        _rc, out = subproc.run_cancellable(
            [exe, "--background", "--factory-startup", "--python", str(script_path)],
            timeout=timeout, cancel=cancel, on_line=on_line, env=env)
        return out
    except subprocess.TimeoutExpired as exc:
        out = exc.output if isinstance(exc.output, str) else ""
        return out + f"\nDS_TIMEOUT after {timeout}s ({engine})"


def _build_outputs(desc: dict, slug: str) -> list[str]:
    """The outputs the build phase must land (everything except the
    renders): the .blend, the GLB, stats, and LODs/collision when the
    job is game-ready."""
    names = [f"{slug}.blend", f"{slug}.glb", f"{slug}.stats.json"]
    if desc.get("game_ready"):
        names += [f"{slug}_lod1.glb", f"{slug}_lod2.glb", f"{slug}_collision.glb"]
    return names


def _render_outputs(desc: dict, slug: str) -> list[str]:
    data = scene_data(desc)
    return ["render-" + _slug(str(cam["name"])) + ".png"
            for cam in domains_mod.expand_cameras(data["cameras"]) + [{"name": "Iso (auto)"}]]


class _BlenderStream:
    """Turns Blender's stdout into Bench progress (v1.9, N9).

    The build phase has no countable milestones, so its lines move
    the text while the fraction sits near the start of the export
    stage. The render phase counts Blender's "Saved:" lines against
    the renders this job expects, so the fraction advances as each
    render lands. Lines are throttled (Blender prints a "Fra:" line
    per tile, far faster than any eye) except "Saved:" lines, which
    always go through - they are the real milestones. The fraction
    never goes backwards, so a Cycles fallback re-run does not rewind
    the bar. The progress callback takes (stage, detail, fraction)
    with fraction relative to the export stage, 0.0 to 1.0.
    """

    def __init__(self, progress, expected_renders: int, event_sink=None):
        self._progress = progress
        self._event_sink = event_sink
        self._expected = max(1, expected_renders)
        self._saved = 0
        self._best = 0.0
        self._last_sent = 0.0
        self._lock = threading.Lock()

    def _event(self, line: str) -> dict | None:
        row = live_work.parse_stream_line(line)
        if row is not None and self._event_sink is not None:
            # Immediate, before any progress throttling: this is the
            # live record, not a replay after Blender exits.
            self._event_sink(row)
        return row

    def build_line(self, line: str) -> None:
        with self._lock:
            self._build_line(line)

    def _build_line(self, line: str) -> None:
        row = self._event(line)
        if row is not None:
            self._send(str(row.get("label") or row.get("event")), 0.1)
            return
        self._send(line, 0.1)

    def render_line(self, line: str) -> None:
        with self._lock:
            self._render_line(line)

    def _render_line(self, line: str) -> None:
        row = self._event(line)
        if row is not None:
            frac = 0.25 + 0.75 * (self._saved / self._expected)
            self._send(str(row.get("label") or row.get("event")), frac,
                       force=row.get("event") == "task_completed")
            return
        saved = "Saved:" in line
        if saved:
            self._saved += 1
        frac = 0.25 + 0.75 * (self._saved / self._expected)
        self._send(line, frac, force=saved)

    def _send(self, line: str, fraction: float, force: bool = False) -> None:
        if self._progress is None:
            return
        text = line.strip()
        if not text:
            return
        now = time.monotonic()
        if not force and now - self._last_sent < 0.5:
            return
        self._last_sent = now
        self._best = max(self._best, min(1.0, fraction))
        self._progress("export", text[:120], self._best)


def _worker_outputs(group: dict) -> list[str]:
    lane, mode = group["lane"], group["mode"]
    if mode == "sculpt":
        # The merge file, plus the exact clay base and per-stroke
        # delta artifacts the live viewport reads. Naming them here
        # makes a worker retry clear its old live clay first and
        # keeps a worker from succeeding with preview files missing.
        return ([f"{lane}.sculpt.json", f"{lane}.stats.json"]
                + [live_sculpt.base_filename(part["id"])
                   for part in group["parts"]]
                + [live_sculpt.stroke_filename(
                    stroke["part_id"], stroke["index"])
                   for stroke in group["sculpt_strokes"]])
    if mode == "scene_work":
        return [f"{lane}.scene.json", f"{lane}.stats.json"]
    if mode == "scene_apply":
        return [f"{lane}.blend", f"{lane}.scene.json",
                f"{lane}.stats.json"]
    if mode == "measure":
        return [f"{lane}.stats.json"]
    if mode in ("lod1", "lod2"):
        return [f"{lane}_{mode}.glb", f"{lane}.stats.json"]
    if mode == "collision":
        return [f"{lane}_collision.glb", f"{lane}.stats.json"]
    if mode == "export":
        return [f"{lane}.glb", f"{lane}.stats.json"]
    return [f"{lane}.blend", f"{lane}.stats.json"]


def _run_swarm(exe, desc, out_dir, slug, build_path, *, cancel=None,
               progress=None, live_context=None, live_tasks=None,
               event_sink=None, host_event=None) -> str:
    """Run the worker graph, then place its finished files.

    Every worker is a separate Blender process writing only its own
    folder. A worker starts when the workers it loads have finished
    and its RAM reservation fits the budget measured at the start;
    the rest wait, which is the backpressure that keeps an 8 GB PC
    out of swap without capping how many workers a stage may plan.
    A failed worker is retried once, its dependents never start, and
    independent workers keep their artifacts. Cancel reaches every
    running Blender through the cancellable subprocess path and no
    queued worker starts after it. Assembly order is plan order, so
    finishing order cannot change the model.
    """
    from . import governor
    base = build_payload(desc, out_dir, slug)
    groups = swarm_groups(base)
    tasks = list(live_tasks or [])
    budget = swarm_ram_budget_mb()
    root = out_dir / "swarm"
    root.mkdir(parents=True, exist_ok=True)
    progress_lock = threading.Lock()
    results: dict[str, dict] = {}
    results_lock = threading.Lock()

    def safe_progress(*args):
        if progress is not None:
            with progress_lock:
                progress(*args)

    safe_progress("export",
                  f"Swarm: {len(groups)} workers, "
                  f"{swarm_worker_cap_from_budget(budget)} plain workers "
                  f"fit the {budget} MB memory budget",
                  0.05)

    def run_worker(group):
        lane, mode = group["lane"], group["mode"]
        if cancel is not None and cancel.is_set():
            raise governor.Cancelled("swarm cancelled")
        worker_dir = root / lane
        worker_dir.mkdir(parents=True, exist_ok=True)
        payload = copy.deepcopy(base)
        payload.update({
            "parts": copy.deepcopy(group["parts"]),
            "cameras": copy.deepcopy(group["cameras"]),
            "out": str(worker_dir), "slug": lane, "game_ready": False,
            "swarm_mode": mode,
            "start_task": f"worker:{lane}", "setup_task": f"setup:{lane}",
            "lights": copy.deepcopy(group["lights"]),
            "scene_work": copy.deepcopy(group["scene_work"]),
            "scene_setting_files": [
                str(root / name / f"{name}.scene.json")
                for name in group["setting_lanes"]],
            "export_glb": False,
            "append_blends": [str(root / name / f"{name}.blend")
                              for name in group["input_lanes"]],
            "mat_stats": {}, "wear_nodes": 0, "collision_parts": [],
            "sculpt_strokes": copy.deepcopy(group["sculpt_strokes"]),
            "sculpt_delta_files": [
                str(root / name / f"{name}.sculpt.json")
                for name in group["sculpt_delta_lanes"]],
        })
        if mode != "mesh":
            payload["mesh_file"] = None
        if mode == "measure":
            # Material node counts were measured by the materials
            # workers that made the recipes; the final stats carry
            # them rather than guessing from the merged scene.
            with results_lock:
                done = list(results.values())
            for row in done:
                payload["mat_stats"].update(
                    row["stats"].get("materials") or {})
                payload["wear_nodes"] = max(
                    payload["wear_nodes"],
                    int(row["stats"].get("wear_nodes") or 0))
        own = [t for t in tasks if t.get("lane") == lane]
        payload.update(_live_payload_fields(
            live_context, own, f"blender-{lane}"))
        script = worker_dir / f"{lane}.blender.py"
        script.write_text(render_build_template(payload), encoding="utf-8")
        stream = _BlenderStream(safe_progress, 1, event_sink=event_sink)
        expected = _worker_outputs(group)
        log = ""
        for attempt in (1, 2):
            if cancel is not None and cancel.is_set():
                raise governor.Cancelled("swarm cancelled")
            for name in expected:
                (worker_dir / name).unlink(missing_ok=True)
            if host_event is not None:
                host_event("task_started", f"worker:{lane}",
                           detail=(f"{live_work.lane_label(lane)} worker "
                                   f"started (attempt {attempt})."))
            log = _run_blender(exe, script, "BLENDER_EEVEE_NEXT",
                               timeout=1200, cancel=cancel,
                               on_line=stream.build_line)
            if all((worker_dir / name).exists()
                   and (worker_dir / name).stat().st_size
                   for name in expected):
                stats = json.loads(
                    (worker_dir / f"{lane}.stats.json").read_text(
                        encoding="utf-8"))
                manifest = {
                    "lane": lane, "role": group["role"], "mode": mode,
                    "cluster": group["cluster"],
                    "parts": [p["id"] for p in group["parts"]],
                    "cameras": [c["name"] for c in group["cameras"]],
                    "lights": [x["name"] for x in group["lights"]],
                    "scene_work": [x["key"]
                                   for x in group["scene_work"]],
                    "depends_on": list(group["depends_on"]),
                    "input_lanes": list(group["input_lanes"]),
                    "coordinator": group["coordinator"],
                    "ram_mb": group["ram_mb"], "outputs": expected,
                    "attempt": attempt,
                }
                tmp = worker_dir / "manifest.json.tmp"
                tmp.write_text(json.dumps(manifest, indent=2),
                               encoding="utf-8")
                tmp.replace(worker_dir / "manifest.json")
                row = {"group": group, "dir": worker_dir, "log": log,
                       "manifest": manifest, "stats": stats}
                with results_lock:
                    results[lane] = row
                return row
        raise RuntimeError(
            f"the {live_work.lane_label(lane)} worker did not finish "
            f"after one retry. Last lines from Blender:\n"
            + "\n".join(log.strip().splitlines()[-8:]))

    errors: list[str] = []
    failed: set[str] = set()
    pending = list(groups)
    active: dict = {}
    reserved = 0
    max_at_once = 0
    max_reserved = 0
    cancelled = False
    with ThreadPoolExecutor(max_workers=max(1, len(groups)),
                            thread_name_prefix="skullpt-swarm") as pool:
        while pending or active:
            if cancel is not None and cancel.is_set():
                cancelled = True
            if not cancelled:
                blocked = [g for g in pending
                           if any(dep in failed for dep in g["depends_on"])]
                for group in blocked:
                    pending.remove(group)
                    failed.add(group["lane"])
                for group in list(pending):
                    if not all(dep in results
                               for dep in group["depends_on"]):
                        continue
                    # One worker always runs, even when the measured
                    # budget is smaller than its reservation: the
                    # governor already let the job start, and a
                    # queue that can never move helps nobody.
                    if active and reserved + group["ram_mb"] > budget:
                        continue
                    pending.remove(group)
                    reserved += group["ram_mb"]
                    active[pool.submit(run_worker, group)] = group
                    max_at_once = max(max_at_once, len(active))
                    max_reserved = max(max_reserved, reserved)
            if not active:
                break
            done, _waiting = wait(active, timeout=0.1,
                                  return_when=FIRST_COMPLETED)
            for future in done:
                group = active.pop(future)
                reserved -= group["ram_mb"]
                try:
                    future.result()
                except governor.Cancelled:
                    cancelled = True
                    failed.add(group["lane"])
                except Exception as exc:  # keep independent artifacts
                    failed.add(group["lane"])
                    errors.append(str(exc))
    if cancelled:
        raise governor.Cancelled("swarm cancelled")
    if errors:
        raise RuntimeError("; ".join(errors))

    ordered = [results[g["lane"]] for g in groups]
    by_lane = {row["group"]["lane"]: row for row in ordered}
    placements = {
        # The scene-settings apply scene is the final scene when a
        # job carries post-assembly work; plain jobs place assembly.
        ("assembly-scene-settings"
         if "assembly-scene-settings" in by_lane else "assembly"):
            (("assembly-scene-settings.blend"
              if "assembly-scene-settings" in by_lane
              else "assembly.blend"), f"{slug}.blend"),
        "measure": ("measure.stats.json", f"{slug}.stats.json"),
        "model-export": ("model-export.glb", f"{slug}.glb"),
        "lod1": ("lod1_lod1.glb", f"{slug}_lod1.glb"),
        "lod2": ("lod2_lod2.glb", f"{slug}_lod2.glb"),
        "collision": ("collision_collision.glb", f"{slug}_collision.glb"),
    }
    for lane, (source, target) in placements.items():
        if lane in by_lane:
            shutil.copy2(by_lane[lane]["dir"] / source, out_dir / target)
    # The attempt keeps the assembly script under the name the
    # build has always carried; every worker script sits beside its
    # own scene under swarm/.
    shutil.copy2(root / "assembly" / "assembly.blender.py", build_path)
    (root / "swarm.json").write_text(json.dumps({
        "worker_cap": swarm_worker_cap_from_budget(budget),
        "ram_budget_mb": budget,
        "ram_reserve_mb": SWARM_RAM_RESERVE_MB,
        "plain_worker_ram_mb": SWARM_WORKER_RAM_MB,
        "scene_worker_ram_mb": SWARM_SCENE_RAM_MB,
        "max_workers_at_once": max_at_once,
        "max_reserved_mb": max_reserved,
        "setting_map": SWARM_SETTING_MAP,
        "coordinators": coordinator_plan(groups),
        "workers": [r["manifest"] for r in ordered],
    }, indent=2), encoding="utf-8")
    return "\n".join(r["log"] for r in ordered)


def swarm_worker_cap_from_budget(budget_mb: int) -> int:
    return max(1, int(budget_mb) // SWARM_WORKER_RAM_MB)


def _run_render_swarm(exe, desc, out_dir, slug, engine, timeout, *,
                      cancel=None, progress=None, live_context=None,
                      live_tasks=None, event_sink=None, host_event=None,
                      only_files=None) -> str:
    """One Blender render worker per camera, RAM gated.

    Renders reserve far more memory than build workers and share
    the PC's threads between the workers that fit, so two Cycles
    renders do not each spawn a thread per core. A camera whose
    render does not land is left missing for the caller's engine
    fallback, exactly as the one-process render left it.
    """
    from . import governor
    payload = build_payload(desc, out_dir, slug)
    seen: set = set()
    workers = []
    for cam in payload["cameras"]:
        lane = _render_lane(cam, seen)
        if only_files is None or cam["file"] in only_files:
            workers.append((lane, cam))
    if not workers:
        return ""
    budget = swarm_ram_budget_mb()
    cap = max(1, budget // SWARM_RENDER_RAM_MB)
    cores = os.cpu_count() or 2
    threads = max(1, -(-cores // min(cap, len(workers))))
    root = out_dir / "swarm"
    stream = _BlenderStream(progress, len(payload["cameras"]),
                            event_sink=event_sink)

    def run_one(item):
        lane, cam = item
        if cancel is not None and cancel.is_set():
            raise governor.Cancelled("swarm cancelled")
        folder = root / lane
        folder.mkdir(parents=True, exist_ok=True)
        own = [t for t in (live_tasks or []) if t.get("lane") == lane]
        script = folder / f"{lane}.render.py"
        script.write_text(generate_render_script(
            desc, out_dir, slug, live_context=live_context,
            live_tasks=own,
            cameras=[{"name": cam["name"], "file": cam["file"]}],
            start_task=f"worker:{lane}",
            open_task=f"open-render:{cam['file']}",
            render_threads=threads, source=f"blender-{lane}"),
            encoding="utf-8")
        if host_event is not None:
            host_event("task_started", f"worker:{lane}",
                       detail=(f"{live_work.lane_label(lane)} worker "
                               f"started with {engine}."))
        log = _run_blender(exe, script, engine, timeout=timeout,
                           cancel=cancel, on_line=stream.render_line)
        landed = ((out_dir / cam["file"]).exists()
                  and (out_dir / cam["file"]).stat().st_size > 0)
        if landed:
            manifest = {"lane": lane, "role": "render", "mode": "render",
                        "cameras": [cam["name"]], "outputs": [cam["file"]],
                        "engine": engine, "ram_mb": SWARM_RENDER_RAM_MB,
                        "render_threads": threads}
            tmp = folder / "manifest.json.tmp"
            tmp.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            tmp.replace(folder / "manifest.json")
        return log

    logs = {}
    with ThreadPoolExecutor(max_workers=min(cap, len(workers)),
                            thread_name_prefix="skullpt-render") as pool:
        futures = {pool.submit(run_one, item): item[0] for item in workers}
        for future, lane in futures.items():
            logs[lane] = future.result()
    return "\n".join(logs[lane] for lane, _cam in workers)


def export_blender_with_build_script(desc: dict, out_dir: Path,
                                     build_script_fn, kind_word: str,
                                     cancel=None, progress=None,
                                     live_context=None, live_tasks=None,
                                     event_sink=None, swarm=False) -> list[str]:
    """The shared two-phase Blender run (v1.7, T26): the scene exporter
    and the character exporter differ only in the build script they
    run and the word their error messages use - everything else
    (stale clearing, EEVEE probe, Cycles fallback, engine memory,
    build note) is the same run. `build_script_fn` takes
    (desc, out_dir, slug) and returns the build script text;
    `kind_word` is "scene" or "character".

    `cancel`, when given, is a threading.Event - a set event kills
    the Blender process at once and raises governor.Cancelled
    (v1.9, N8). `progress`, when given, is called with
    (stage, detail, fraction) as Blender's output streams in
    (v1.9, N9).

    Raises RuntimeError with a plain message when Blender is missing
    or the run produces nothing - the builder records it as a failed
    job.
    """
    exe = find_blender()
    if exe is None:
        raise RuntimeError(
            f"Blender was not found on this machine, so no 3D {kind_word} was built. "
            "Install Blender through the installer (the Setup check does it) "
            "and run the build again.")
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = _slug(desc["name"])
    if swarm:
        build_script = None
    elif live_context is not None:
        build_script = build_script_fn(
            desc, out_dir, slug, live_context=live_context,
            live_tasks=live_tasks)
    else:
        build_script = build_script_fn(desc, out_dir, slug)
    build_path = out_dir / f"{slug}.blender.py"
    if build_script is not None:
        build_path.write_text(build_script, encoding="utf-8")
    render_script = generate_render_script(
        desc, out_dir, slug, live_context=live_context,
        live_tasks=live_tasks)
    render_path = out_dir / f"{slug}.render.py"
    render_path.write_text(render_script, encoding="utf-8")

    expected = _expected_outputs(desc, slug)
    # Freshness: a previous build's files in this folder must never be
    # mistaken for this run's outputs - clear the expected names first,
    # so "landed" always means "landed in THIS run".
    for name in expected:
        stale = out_dir / name
        if stale.exists():
            stale.unlink()

    stream = _BlenderStream(progress, len(_render_outputs(desc, slug)),
                            event_sink=event_sink)
    task_by_id = {str(item["id"]): item for item in (live_tasks or [])}

    def host_event(event, task_id=None, detail=None, phase=None):
        if event_sink is None or live_context is None:
            return
        item = task_by_id.get(str(task_id), {}) if task_id else {}
        event_sink({
            **live_context, "event": event, "lane": item.get("lane"),
            "task_id": task_id, "task_kind": item.get("kind"),
            "label": item.get("label"), "part_id": item.get("part_id"),
            "location_cm": item.get("location_cm"),
            "spatial": bool(item.get("spatial")), "phase": phase,
            "detail": detail or "", "source": "skullpt-export",
            "source_sequence": None, "source_time": time.time(),
            "data": {},
        })

    # Phase one: build. The build script ignores DS_ENGINE, but the
    # runner needs a value; EEVEE is the name it has always carried.
    if swarm:
        build_log = _run_swarm(
            exe, desc, out_dir, slug, build_path, cancel=cancel,
            progress=progress, live_context=live_context,
            live_tasks=live_tasks, event_sink=event_sink,
            host_event=host_event)
    else:
        host_event("task_started", "start-blender")
        build_log = _run_blender(exe, build_path, "BLENDER_EEVEE_NEXT",
                                 timeout=1200, cancel=cancel,
                                 on_line=stream.build_line)
    build_expected = _build_outputs(desc, slug)
    build_landed = _landed(out_dir, build_expected)
    missing_build = [n for n in build_expected if n not in build_landed]
    if missing_build:
        tail = "\n".join(build_log.strip().splitlines()[-8:])
        raise RuntimeError(
            f"Blender ran but the {kind_word} did not build - these outputs "
            f"did not land: {missing_build}. "
            f"Last lines from Blender:\n{tail}")

    # Phase two: render. The engine the job asked for decides whether
    # the probe runs at all (P4): only "auto" probes.
    render = desc.get("render") or {}
    engine_setting = render.get("engine", "auto")
    probe_note = ""
    host_event("task_started", "render-engine")
    if engine_setting == "cycles":
        engine_used = "CYCLES"
    elif engine_setting == "eevee":
        engine_used = "BLENDER_EEVEE_NEXT"
    else:
        engine_used = probe_engine(exe, cancel=cancel)
        probe_note = ("EEVEE probe: "
                      + ("EEVEE renders on this machine" if engine_used == "BLENDER_EEVEE_NEXT"
                         else "EEVEE cannot render here, Cycles chosen") + ". ")
    host_event("task_completed", "render-engine",
               detail=f"Using {engine_used}.")
    timeout = 600 if engine_used == "BLENDER_EEVEE_NEXT" else 1500
    if swarm:
        render_log = _run_render_swarm(
            exe, desc, out_dir, slug, engine_used, timeout, cancel=cancel,
            progress=progress, live_context=live_context,
            live_tasks=live_tasks, event_sink=event_sink,
            host_event=host_event)
    else:
        host_event("task_started", "open-render-scene")
        render_log = _run_blender(exe, render_path, engine_used,
                                  timeout=timeout, cancel=cancel,
                                  on_line=stream.render_line)
    render_expected = _render_outputs(desc, slug)
    render_landed = _landed(out_dir, render_expected)
    if len(render_landed) < len(render_expected) and engine_used == "BLENDER_EEVEE_NEXT":
        # EEVEE needs a GPU/GL context some headless machines cannot
        # give (or hangs waiting for one). Cycles on CPU always can -
        # slower, but the renders are real. Only the render phase
        # re-runs; the build stands (P3).
        host_event("task_started", "render-engine",
                   detail="EEVEE renders did not land. Switching to Cycles.")
        engine_used = "CYCLES"
        host_event("task_completed", "render-engine",
                   detail="Using CYCLES after the EEVEE fallback.")
        if swarm:
            # Only the cameras EEVEE missed run again, each in its
            # own Cycles worker.
            render_log = _run_render_swarm(
                exe, desc, out_dir, slug, engine_used, 1500, cancel=cancel,
                progress=progress, live_context=live_context,
                live_tasks=live_tasks, event_sink=event_sink,
                host_event=host_event,
                only_files={n for n in render_expected
                            if n not in render_landed})
        else:
            host_event("task_started", "open-render-scene")
            render_log = _run_blender(exe, render_path, engine_used,
                                      timeout=1500, cancel=cancel,
                                      on_line=stream.render_line)
        render_landed = _landed(out_dir, render_expected)
    landed = _landed(out_dir, expected)
    missing = [n for n in expected if n not in landed]
    if missing:
        tail = "\n".join(render_log.strip().splitlines()[-8:])
        raise RuntimeError(
            f"Blender built the {kind_word} but these renders did not land: {missing}. "
            f"Last lines from Blender:\n{tail}")
    # Remember which engine actually worked (P4): the Settings window
    # shows it, so the user can see what their machine does.
    try:
        from . import settings as settings_mod
        workspace = out_dir.parent.parent.parent
        if (workspace / "jobs").exists():
            settings_mod.record_render_engine(workspace, engine_used)
    except (OSError, ValueError):
        pass
    note = (f"Built by Blender ({engine_used}) from {desc['name']}. "
            f"{probe_note}"
            f"Build script: {build_path.name}. Render script: {render_path.name}. "
            f"Outputs: {', '.join(sorted(landed))}.\n")
    (out_dir / f"{slug}.build-note.txt").write_text(note, encoding="utf-8")
    return sorted(landed + [build_path.name, render_path.name, f"{slug}.build-note.txt"])


def export_blender_scene(desc: dict, out_dir: Path,
                         cancel=None, progress=None, live_context=None,
                         live_tasks=None, event_sink=None) -> list[str]:
    """Exporter entry point: (desc, out_dir) -> output file names.

    Two phases (P3): the build script runs once (geometry, stats,
    LODs, GLB, .blend), then the render script renders the cameras.
    The render engine comes from the description's resolved "render"
    block: "cycles" runs Cycles only; "eevee" tries EEVEE then
    Cycles; "auto" (the default) runs the EEVEE probe (P4) first so
    a headless machine that cannot do EEVEE goes straight to Cycles
    instead of burning the EEVEE timeout. A render fallback re-runs
    renders only - the build is never repeated.

    `cancel` kills the Blender process at once (v1.9, N8);
    `progress` streams Blender's output as (stage, detail, fraction)
    (v1.9, N9).

    Raises RuntimeError with a plain message when Blender is missing
    or the run produces nothing - the builder records it as a failed
    job.
    """
    return export_blender_with_build_script(desc, out_dir, generate_script, "scene",
                                            cancel=cancel, progress=progress,
                                            live_context=live_context,
                                            live_tasks=live_tasks,
                                            event_sink=event_sink,
                                            swarm=live_context is not None)
