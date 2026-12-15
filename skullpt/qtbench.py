"""The Bench as native Linux desktop windows (Qt).

Joshua's standing requirement: this is FOR LINUX - real desktop
windows, not web pages. (The web Bench in bench.py was Arlo's choice,
never his; v1.0 replaced it as the default, and v1.9 removed it.)

v1.5 splits the Bench into one window per job (U1): Jobs is home
(bento job cards, the selected-job strip, chat, status bar); Render
holds the Live Render Window - a real OpenGL viewport drawing the
selected job's description parts as true-scale 3D shapes, with a
free inspection camera (drag to orbit, right-drag to pan, scroll to
zoom) plus named scene cameras saved into the Description File
itself, click a part to select and edit it; Images is the native
image picker; Library is the filed assets; Settings holds engines
and the Hugging Face token. The windows live in qtwindows.py; this
module holds the viewport, the Jobs window, and main().

The viewport tessellates the same shapes the Blender exporter builds
(box / cylinder / sphere / extrude / lathe / tube) from the same
normalized scene data (viewer.scene_data), so what you see is what
builds. No web tech anywhere in this module: no http.server, no
HTML, no browser.

Needs PySide6, installed by install.sh into the shell's private .venv
(v1.2 - before that, install.sh only warned about it and the Bench never
opened on Joshua's PC, because Mint's Python refuses to install packages
outside a venv). Without PySide6 the CLI says so plainly
instead of crashing.
"""
from __future__ import annotations

import json
import math
import os
import threading
from pathlib import Path

from . import bench as bench_mod
from . import description as desc_mod
from . import governor
from .blender_export import resolve_material
from .expand import expand_parts
from .jobs import Job
from .live_work import pill_label as _pill_label
from . import smooth_shading
from .statue_geometry import custom_mesh
from .viewer import scene_data, upsert_camera

try:
    from PySide6 import QtCore, QtGui, QtNetwork, QtWidgets
    from PySide6.QtOpenGL import QOpenGLFunctions_2_1
    from PySide6.QtOpenGLWidgets import QOpenGLWidget

    QT_AVAILABLE = True
    QT_ERROR: Exception | None = None
except Exception as exc:  # PySide6 missing - the CLI reports it plainly
    QT_AVAILABLE = False
    QT_ERROR = exc


# ---------------------------------------------------------- startup timings
# P8: where the startup time goes, so a slow launch is diagnosable
# instead of a shrug. Stages are recorded by main() and BenchWindow;
# the debug report prints them.

import time as _time

_STARTUP_T0 = _time.perf_counter()
STARTUP_LOG: list[tuple[str, float]] = []


def log_startup(stage: str) -> None:
    """Record one startup milestone (ms since module import)."""
    STARTUP_LOG.append((stage, (_time.perf_counter() - _STARTUP_T0) * 1000.0))


def startup_timings() -> list[tuple[str, float]]:
    """The recorded (stage, ms) pairs, oldest first."""
    return list(STARTUP_LOG)


def default_workspace() -> Path:
    """The workspace when none is given: the folder chosen in
    Settings, else ~/design-shell-workspace."""
    try:
        from PySide6 import QtCore

        settings = QtCore.QSettings("BrokeNBored", "SKULLPT")
        saved = settings.value("workspace")
        if saved:
            return Path(str(saved))
    except Exception:
        pass
    return Path.home() / "design-shell-workspace"


# ------------------------------------------------------------------ geometry
# Pure functions (no Qt): tessellate a description's parts into triangles,
# in cm, z-up, following blender_export's builders.  Round forms are
# tessellated finer here than Blender's base primitives (the same
# analytic shape and bounds, more preview segments) and shaded with
# smooth vertex normals, so clay reads as clay in the viewport, not
# as a grid of blocky facets; sculpted parts get their real dense
# Blender mesh from the live-clay artifacts instead.

def hex_to_rgb(value: str) -> tuple[float, float, float]:
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def _selection_rgb() -> tuple[float, float, float]:
    """The viewport's selection highlight in the identity amber,
    the documented token like every other amber in the app. Falls
    back to a fixed amber when the design module cannot load."""
    try:
        from .qtdesign import AMBER

        return hex_to_rgb(AMBER())
    except Exception:
        return (0.93, 0.62, 0.12)


def _tri_normal(a, b, c) -> tuple[float, float, float]:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
    length = math.sqrt(nx * nx + ny * ny + nz * nz)
    if length < 1e-9:
        return (0.0, 0.0, 1.0)
    return (nx / length, ny / length, nz / length)


def _quad(out, a, b, c, d) -> None:
    out.append((a, b, c))
    out.append((a, c, d))


def _box_tris(mn, sz) -> list:
    x0, y0, z0 = mn
    x1, y1, z1 = mn[0] + sz[0], mn[1] + sz[1], mn[2] + sz[2]
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    tris: list = []
    _quad(tris, v[0], v[3], v[2], v[1])  # bottom
    _quad(tris, v[4], v[5], v[6], v[7])  # top
    _quad(tris, v[0], v[1], v[5], v[4])  # front (y0)
    _quad(tris, v[2], v[3], v[7], v[6])  # back (y1)
    _quad(tris, v[1], v[2], v[6], v[5])  # right (x1)
    _quad(tris, v[3], v[0], v[4], v[7])  # left (x0)
    return tris


def _cylinder_tris(mn, sz, segments: int = 48) -> list:
    cx, cy = mn[0] + sz[0] / 2, mn[1] + sz[1] / 2
    rx, ry = sz[0] / 2, sz[1] / 2
    z0, z1 = mn[2], mn[2] + sz[2]
    ring0, ring1 = [], []
    for s in range(segments):
        t = 2 * math.pi * s / segments
        ring0.append((cx + rx * math.cos(t), cy + ry * math.sin(t), z0))
        ring1.append((cx + rx * math.cos(t), cy + ry * math.sin(t), z1))
    tris: list = []
    for s in range(segments):
        j = (s + 1) % segments
        _quad(tris, ring0[s], ring0[j], ring1[j], ring1[s])
    top_c, bot_c = (cx, cy, z1), (cx, cy, z0)
    for s in range(segments):
        j = (s + 1) % segments
        tris.append((top_c, ring1[s], ring1[j]))
        tris.append((bot_c, ring0[j], ring0[s]))
    return tris


def _sphere_tris(mn, sz, segments: int = 48, rings: int = 24) -> list:
    cx, cy, cz = mn[0] + sz[0] / 2, mn[1] + sz[1] / 2, mn[2] + sz[2] / 2
    rx, ry, rz = sz[0] / 2, sz[1] / 2, sz[2] / 2
    pts = []
    for r in range(rings + 1):
        phi = math.pi * r / rings  # 0 = south pole, pi = north pole
        for s in range(segments):
            theta = 2 * math.pi * s / segments
            pts.append((cx + rx * math.sin(phi) * math.cos(theta),
                        cy + ry * math.sin(phi) * math.sin(theta),
                        cz - rz * math.cos(phi)))
    tris: list = []
    for r in range(rings):
        for s in range(segments):
            j = (s + 1) % segments
            a, b = r * segments + s, r * segments + j
            c, d = (r + 1) * segments + j, (r + 1) * segments + s
            _quad(tris, pts[a], pts[b], pts[c], pts[d])
    return tris


def _extrude_tris(mn, sz, profile) -> list:
    # Fan triangulation: exact for convex profiles; concave profiles render
    # approximated (the Blender build is the authority, this is a preview).
    pts = [(mn[0] + float(p[0]), mn[1] + float(p[1])) for p in profile]
    n = len(pts)
    z0, z1 = mn[2], mn[2] + sz[2]
    bot = [(x, y, z0) for x, y in pts]
    top = [(x, y, z1) for x, y in pts]
    tris: list = []
    for i in range(1, n - 1):
        tris.append((bot[0], bot[i + 1], bot[i]))
        tris.append((top[0], top[i], top[i + 1]))
    for i in range(n):
        j = (i + 1) % n
        _quad(tris, bot[i], bot[j], top[j], top[i])
    return tris


def _profile_tris(mn, sz, profile, taper=None) -> list:
    # Side-profile sweep preview (v1.19, C1): fan caps like the
    # extrude preview - exact for convex silhouettes, approximated
    # for concave ones (the Blender build is the authority).
    prof = [(float(p[0]), float(p[1])) for p in profile]
    n = len(prof)
    taper = taper or [1.0, 1.0]
    cx = sum(p[0] for p in prof) / n
    cz = sum(p[1] for p in prof) / n

    def ring(scale, y):
        return [(mn[0] + cx + (x - cx) * scale, y,
                 mn[2] + cz + (z - cz) * scale) for x, z in prof]

    near = ring(float(taper[0]), mn[1])
    far = ring(float(taper[1]), mn[1] + sz[1])
    tris: list = []
    for i in range(1, n - 1):
        tris.append((near[0], near[i], near[i + 1]))
        tris.append((far[0], far[i + 1], far[i]))
    for i in range(n):
        j = (i + 1) % n
        _quad(tris, near[i], far[i], far[j], near[j])
    return tris


def _wedge_tris(mn, sz, flip_x=False) -> list:
    # Triangular prism preview (v1.19, C4): a 3-point profile sweep.
    if flip_x:
        prof = [[0.0, 0.0], [sz[0], 0.0], [0.0, sz[2]]]
    else:
        prof = [[0.0, 0.0], [sz[0], 0.0], [sz[0], sz[2]]]
    return _profile_tris(mn, sz, prof)


def _lathe_tris(mn, sz, profile, segments: int = 48) -> list:
    cx, cy, z0 = mn[0] + sz[0] / 2, mn[1] + sz[1] / 2, mn[2]
    prof = [(float(p[0]), float(p[1])) for p in profile]
    rings = len(prof)
    verts = []
    for r, pz in prof:
        for s in range(segments):
            t = 2 * math.pi * s / segments
            verts.append((cx + r * math.cos(t), cy + r * math.sin(t), z0 + pz))
    tris: list = []
    for ri in range(rings - 1):
        for s in range(segments):
            j = (s + 1) % segments
            a, b = ri * segments + s, ri * segments + j
            c, d = (ri + 1) * segments + j, (ri + 1) * segments + s
            _quad(tris, verts[a], verts[b], verts[c], verts[d])
    if prof[0][0] > 0.001:
        cap = (cx, cy, z0 + prof[0][1])
        for s in range(segments):
            tris.append((cap, verts[(s + 1) % segments], verts[s]))
    if prof[-1][0] > 0.001:
        base = (rings - 1) * segments
        cap = (cx, cy, z0 + prof[-1][1])
        for s in range(segments):
            tris.append((cap, verts[base + s], verts[base + (s + 1) % segments]))
    return tris


def _tube_tris(path, radius: float, segments: int = 20) -> list:
    pts = [(float(p[0]), float(p[1]), float(p[2])) for p in path]
    n = len(pts)

    def sub(a, b):
        return (a[0] - b[0], a[1] - b[1], a[2] - b[2])

    def cross(a, b):
        return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
                a[0] * b[1] - a[1] * b[0])

    def norm(a):
        length = math.sqrt(sum(v * v for v in a)) or 1.0
        return (a[0] / length, a[1] / length, a[2] / length)

    rings = []
    for i, p in enumerate(pts):
        p0, p1 = pts[max(0, i - 1)], pts[min(n - 1, i + 1)]
        d = norm(sub(p1, p0))
        up = (1.0, 0.0, 0.0) if abs(d[2]) > 0.9 else (0.0, 0.0, 1.0)
        side = norm(cross(d, up))
        upv = cross(side, d)
        ring = []
        for s in range(segments):
            t = 2 * math.pi * s / segments
            ring.append(tuple(p[k] + radius * (math.cos(t) * side[k]
                                               + math.sin(t) * upv[k])
                              for k in range(3)))
        rings.append(ring)
    tris: list = []
    for i in range(n - 1):
        for s in range(segments):
            j = (s + 1) % segments
            _quad(tris, rings[i][s], rings[i][j], rings[i + 1][j], rings[i + 1][s])
    return tris


def _custom_tris(mn, sz, box: dict) -> list:
    mesh = custom_mesh(mn, sz, box) or {}
    verts = [tuple(point) for point in mesh.get("verts_cm", [])]
    tris = []
    for face in mesh.get("faces", []):
        for i in range(1, len(face) - 1):
            tris.append((verts[face[0]], verts[face[i]], verts[face[i + 1]]))
    return tris


def mesh_for_box(box: dict, src: dict, node_tris=None) -> dict:
    """Triangles + color for one normalized scene box.

    Normals are precomputed here, once, and stored with the triangles
    (v1.5, P1) - the viewport used to recompute every normal on every
    frame, so every orbit drag re-did all of them.

    `node_tris` (v1.10, N52) is the part's real mesh geometry from
    its GLB: when given, the part draws its true shape instead of
    the box the shape field describes. Bounds still come from the
    drawn triangles, so picking and framing follow the real shape.
    """
    mn, sz = box["min"], box["size"]
    shape = box.get("shape", "box")
    if node_tris:
        tris = [tuple(tuple(v) for v in tri) for tri in node_tris]
    elif shape == "cylinder":
        tris = _cylinder_tris(mn, sz)
    elif shape == "sphere":
        tris = _sphere_tris(mn, sz)
    elif shape == "extrude" and box.get("profile"):
        tris = _extrude_tris(mn, sz, box["profile"])
    elif shape == "profile" and box.get("profile"):
        tris = _profile_tris(mn, sz, box["profile"], box.get("taper"))
    elif shape == "wedge":
        tris = _wedge_tris(mn, sz, box.get("flip_x"))
    elif shape == "lathe" and box.get("profile"):
        tris = _lathe_tris(mn, sz, box["profile"])
    elif shape == "tube" and box.get("path"):
        tris = _tube_tris(box["path"], float(box.get("radius") or 2))
    elif shape in ("shard", "swirl"):
        tris = _custom_tris(mn, sz, box)
    else:
        tris = _box_tris(mn, sz)
    color, _, _ = resolve_material(src)
    # An imported GLB carries no authored shape rule; it takes the
    # default smooth-by-angle.  Everything else shades by its shape:
    # round clay continuous, mechanical edges crisp, shards faceted.
    arrays = smooth_shading.arrays_for_triangles(
        tris, smooth_shading.DEFAULT_ANGLE if node_tris
        else smooth_shading.angle_for_shape(shape))
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    return {
        "id": box["id"], "type": box.get("type", "part"),
        "tris": tris, "normals": [_tri_normal(a, b, c) for a, b, c in tris],
        "bounds": {"min": [min(xs), min(ys), min(zs)],
                   "max": [max(xs), max(ys), max(zs)]},
        "color": hex_to_rgb(color),
        "glass": src.get("material") == "glass",
        "glow": box.get("type") in ("lamp", "light", "lantern"),
        **arrays,
    }


def _mannequin_mesh(character: dict) -> dict:
    """The viewport stand-in for a character (v1.7, T26): leg and arm
    cylinders, a torso capsule, a head sphere, sized from the macro
    sliders through the same framing box the Iso camera and the
    collision box use: the right height and build at the origin,
    feet at z=0. It is NOT the real mesh: the human appears in the
    Blender renders. Clicking it selects nothing editable (the
    Render window says so); the human is edited in Character Studio.
    """
    from .blender_character import character_bounds_cm

    _, size = character_bounds_cm(character)
    width, depth, height = size
    # Proportions of the height (they sum to the full height, so the
    # mannequin stands as tall as the frame it is drawn in): legs
    # 48%, torso 34%, neck 4%, head 14%.
    leg_h = height * 0.48
    torso_h = height * 0.34
    head_d = height * 0.14
    neck = height * 0.04
    tris: list = []
    # Legs: two cylinders, feet at z=0.
    leg_w = width * 0.16
    for side in (-1, 1):
        tris += _cylinder_tris(
            [side * width * 0.14 - leg_w / 2, -leg_w / 2, 0.0],
            [leg_w, leg_w, leg_h], segments=20)
    # Torso: one wider cylinder, hips to shoulders.
    tris += _cylinder_tris(
        [-width * 0.26, -depth * 0.32, leg_h],
        [width * 0.52, depth * 0.64, torso_h], segments=24)
    # Arms: two cylinders hanging at the sides, shoulder to mid-thigh.
    arm_w = width * 0.11
    arm_top = leg_h + torso_h
    for side in (-1, 1):
        tris += _cylinder_tris(
            [side * (width * 0.26 + arm_w / 2) - arm_w / 2, -arm_w / 2,
             leg_h * 0.45],
            [arm_w, arm_w, arm_top - leg_h * 0.45], segments=16)
    # Head: a sphere on top, with a neck gap.
    head_z = leg_h + torso_h + neck
    tris += _sphere_tris(
        [-head_d / 2, -head_d / 2, head_z],
        [head_d, head_d, head_d], segments=32, rings=16)
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    return {
        "id": "character", "type": "character",
        "tris": tris, "normals": [_tri_normal(a, b, c) for a, b, c in tris],
        "bounds": {"min": [min(xs), min(ys), min(zs)],
                   "max": [max(xs), max(ys), max(zs)]},
        "color": hex_to_rgb("#b8b0a0"),
        "glass": False,
        "glow": False,
        **smooth_shading.arrays_for_triangles(
            tris, smooth_shading.angle_for_shape("character")),
    }


def _union_bounds(a: dict, b: dict) -> dict:
    """The bounds box covering both bounds dicts (min/max/center/span)."""
    lo = [min(a["min"][i], b["min"][i]) for i in range(3)]
    hi = [max(a["max"][i], b["max"][i]) for i in range(3)]
    center = [(lo[i] + hi[i]) / 2 for i in range(3)]
    span = max(hi[i] - lo[i] for i in range(3)) or 100.0
    return {"min": lo, "max": hi, "center": center, "span": float(span)}


def _resolve_mesh_file(desc: dict, mesh_dirs) -> Path | None:
    """The description's mesh file, resolved against the given
    folders in order (v1.10, N52) - the job folder first, then the
    workspace. Only a GLB is drawable, so anything else returns
    None. An absolute mesh path just works (pathlib: an absolute
    right operand wins)."""
    if not mesh_dirs:
        return None
    mesh = desc.get("mesh") or {}
    rel = mesh.get("file")
    if not rel or not str(rel).lower().endswith(".glb"):
        return None
    for base in mesh_dirs:
        candidate = Path(base) / rel
        if candidate.is_file():
            return candidate
    return None


def _load_node_tris(desc: dict, mesh_dirs):
    """The GLB node triangles for a description, or None when there
    is no GLB to read (no mesh block, not a .glb, file not found,
    unreadable). Never raises: the viewport falls back to boxes."""
    path = _resolve_mesh_file(desc, mesh_dirs)
    if path is None:
        return None
    try:
        from .ingest import glb_node_triangles

        return glb_node_triangles(path)
    except Exception:
        return None


def _mesh_stamp(desc: dict, mesh_dirs) -> str | None:
    """The mesh file's mtime + size, so the scene cache (below)
    notices a re-exported GLB the description never mentions."""
    path = _resolve_mesh_file(desc, mesh_dirs)
    if path is None:
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def scene_meshes(desc: dict, mesh_dirs=None) -> dict:
    """Everything the viewport needs: meshes, bounds, cameras.
    mesh_dirs (v1.10, N52) are folders searched, in order, for the
    description's mesh file: when the file is a GLB, an imported
    part draws its real node geometry instead of its box. A part
    whose node is missing, or a mesh that cannot be read, still
    draws its box."""
    data = scene_data(desc)
    src_by_id = {p["id"]: p for p in expand_parts(desc)}
    node_tris = _load_node_tris(desc, mesh_dirs)
    meshes = []
    for box in data["boxes"]:
        src = src_by_id.get(box["id"], {})
        tris = None
        if node_tris is not None:
            node = (src.get("mesh") or {}).get("node")
            if isinstance(node, int):
                tris = node_tris.get(node)
        meshes.append(mesh_for_box(box, src, tris))
    bounds = data["bounds"]
    character = desc.get("character")
    if desc.get("kind") == "character" and isinstance(character, dict):
        # The mannequin stands in for the human (v1.7, T26). A
        # partless job has only the default cube for bounds, so the
        # mannequin IS the bounds there; with props, it joins them.
        mannequin = _mannequin_mesh(character)
        meshes = meshes + [mannequin]
        mb = mannequin["bounds"]
        if data["boxes"]:
            bounds = _union_bounds(bounds, mb)
        else:
            lo, hi = mb["min"], mb["max"]
            center = [(lo[i] + hi[i]) / 2 for i in range(3)]
            bounds = {"min": lo, "max": hi, "center": center,
                      "span": float(max(hi[i] - lo[i] for i in range(3)) or 100.0)}
    return {
        "name": data["name"], "kind": data.get("kind", ""),
        "meshes": meshes, "bounds": bounds,
        "cameras": data["cameras"],
    }


# ------------------------------------------------------- mesh cache (P2)
# The scene used to be re-tessellated on every refresh even when the
# description had not changed. Scenes are cached by a hash of the
# description JSON; a refresh only re-tessellates when the description
# actually changed. The cache is small (8 scenes) and keyed on
# content, so an edited description simply misses and rebuilds.

_MESH_CACHE: dict[str, dict] = {}
_MESH_CACHE_MAX = 8


def _desc_key(desc: dict) -> str:
    import hashlib

    blob = json.dumps(desc, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()


def cached_scene_meshes(desc: dict, mesh_dirs=None) -> dict:
    """scene_meshes, cached by description content. The key also
    carries the mesh file's stamp (v1.10, N52), so a re-exported
    GLB rebuilds the scene even when the description is unchanged."""
    key = _desc_key(desc)
    stamp = _mesh_stamp(desc, mesh_dirs)
    if stamp is not None:
        key += ":" + stamp
    scene = _MESH_CACHE.get(key)
    if scene is None:
        scene = scene_meshes(desc, mesh_dirs)
        if len(_MESH_CACHE) >= _MESH_CACHE_MAX:
            _MESH_CACHE.pop(next(iter(_MESH_CACHE)))
        _MESH_CACHE[key] = scene
    return scene


def clear_mesh_cache() -> None:
    _MESH_CACHE.clear()


# ------------------------------------------------------------- ray picking
# Pure functions (no Qt): a mouse click becomes a ray, and the ray is
# tested against each mesh's bounding box first (cheap rejection) and
# then its triangles (Moller-Trumbore). Used by the viewport for
# click-to-select (T11) and hover-to-name (R9).

def _ray_box(origin, direction, mn, mx) -> bool:
    """Slab test: does the ray hit the axis-aligned box?"""
    t_min, t_max = 0.0, float("inf")
    for i in range(3):
        if abs(direction[i]) < 1e-9:
            if origin[i] < mn[i] or origin[i] > mx[i]:
                return False
        else:
            inv = 1.0 / direction[i]
            t0 = (mn[i] - origin[i]) * inv
            t1 = (mx[i] - origin[i]) * inv
            if t0 > t1:
                t0, t1 = t1, t0
            t_min = max(t_min, t0)
            t_max = min(t_max, t1)
            if t_max < t_min:
                return False
    return True


def _ray_triangle(origin, direction, a, b, c) -> float | None:
    """Moller-Trumbore: distance along the ray to the triangle, or
    None when the ray misses. Back faces count - a part is solid."""
    e1 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    e2 = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
    px = direction[1] * e2[2] - direction[2] * e2[1]
    py = direction[2] * e2[0] - direction[0] * e2[2]
    pz = direction[0] * e2[1] - direction[1] * e2[0]
    det = e1[0] * px + e1[1] * py + e1[2] * pz
    if abs(det) < 1e-9:
        return None
    inv = 1.0 / det
    tv = (origin[0] - a[0], origin[1] - a[1], origin[2] - a[2])
    u = (tv[0] * px + tv[1] * py + tv[2] * pz) * inv
    if u < 0.0 or u > 1.0:
        return None
    qx = tv[1] * e1[2] - tv[2] * e1[1]
    qy = tv[2] * e1[0] - tv[0] * e1[2]
    qz = tv[0] * e1[1] - tv[1] * e1[0]
    v = (direction[0] * qx + direction[1] * qy + direction[2] * qz) * inv
    if v < 0.0 or u + v > 1.0:
        return None
    t = (e2[0] * qx + e2[1] * qy + e2[2] * qz) * inv
    return t if t > 1e-6 else None


def pick_mesh_point(meshes, origin, direction,
                    part_id: str | None = None) -> dict | None:
    """The nearest real surface point the ray hits, or None.

    Same triangles the viewport draws, so a brush click lands on
    the surface the user sees, in scene centimetres. part_id keeps
    the brush on the one part being sculpted, even when another
    part stands in front of the click.

    The hit also carries "normal": the hit triangle's unit normal,
    flipped to face back along the ray (toward the camera), since
    a part is solid and its winding is not promised to face out.
    That is what lets the brush ring lie in the surface's own
    plane instead of floating flat on the screen.
    """
    best: dict | None = None
    best_t = float("inf")
    for mesh in meshes:
        if part_id is not None and mesh["id"] != part_id:
            continue
        bounds = mesh.get("bounds")
        if bounds is not None and not _ray_box(origin, direction,
                                               bounds["min"], bounds["max"]):
            continue
        for tri in mesh["tris"]:
            t = _ray_triangle(origin, direction, *tri)
            if t is not None and t < best_t:
                best_t = t
                normal = _tri_normal(*tri)
                if sum(normal[i] * direction[i] for i in range(3)) > 0.0:
                    normal = tuple(-v for v in normal)
                best = {"part_id": mesh["id"],
                        "at_cm": [origin[i] + direction[i] * t
                                  for i in range(3)],
                        "distance_cm": t,
                        "normal": list(normal)}
    return best


def _tangent_ring_cm(center, normal, radius_cm: float,
                     segments: int = 48, offset_cm: float = 0.0) -> list:
    """A real circle in the surface's tangent plane, in cm.

    Every point sits radius_cm from the hit, in the plane the
    surface normal defines, lifted offset_cm along that normal.
    Projected point by point, the ring foreshortens as the surface
    turns away - near a silhouette it goes edge-on and stays on
    the clay, where a screen-space circle kept its full round
    shape and read as floating. It is the tangent plane, not a
    true wrap over the mesh: on a tight curve the ring's far edge
    can stand a little proud of the clay under it, the way a real
    brush rim does, but it never lies about the surface's tilt.
    A normal with no length falls back to facing up.
    """
    length = math.sqrt(sum(float(v) ** 2 for v in normal))
    n = ((0.0, 0.0, 1.0) if length < 1e-9
         else tuple(float(v) / length for v in normal))
    # Any axis the normal is not nearly parallel to seeds the basis.
    seed = (0.0, 0.0, 1.0) if abs(n[2]) < 0.9 else (1.0, 0.0, 0.0)

    def cross(a, b):
        return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
                a[0] * b[1] - a[1] * b[0])

    side = cross(seed, n)
    side_len = math.sqrt(sum(v * v for v in side)) or 1.0
    side = tuple(v / side_len for v in side)
    up = cross(n, side)  # already unit: n and side are, and square
    base = [float(center[i]) + n[i] * offset_cm for i in range(3)]
    points = []
    for s in range(segments):
        t = 2 * math.pi * s / segments
        points.append([base[i] + radius_cm * (math.cos(t) * side[i]
                                              + math.sin(t) * up[i])
                       for i in range(3)])
    return points


def _usable_normal(normal) -> list | None:
    """A normal as three finite floats with real length, or None."""
    try:
        values = [float(v) for v in normal]
    except (TypeError, ValueError):
        return None
    if (len(values) != 3 or not all(math.isfinite(v) for v in values)
            or math.sqrt(sum(v * v for v in values)) < 1e-9):
        return None
    return values


def _point_triangle_distance2(point, a, b, c, normal) -> float:
    """Squared distance from a point to a triangle, in cm.

    Inside the triangle that is the plain distance to its plane;
    outside, the nearest place on its three edges. A degenerate
    (zero-area) triangle is only its edges.
    """
    def segment2(p, q):
        edge = [q[i] - p[i] for i in range(3)]
        length2 = sum(v * v for v in edge)
        t = (0.0 if length2 < 1e-12 else
             min(1.0, max(0.0, sum((point[i] - p[i]) * edge[i]
                                   for i in range(3)) / length2)))
        return sum((point[i] - p[i] - t * edge[i]) ** 2 for i in range(3))

    v0 = [b[i] - a[i] for i in range(3)]
    v1 = [c[i] - a[i] for i in range(3)]
    d00 = sum(v * v for v in v0)
    d01 = sum(v0[i] * v1[i] for i in range(3))
    d11 = sum(v * v for v in v1)
    denom = d00 * d11 - d01 * d01
    if denom > 1e-12:
        depth = sum((point[i] - a[i]) * normal[i] for i in range(3))
        flat = [point[i] - depth * normal[i] - a[i] for i in range(3)]
        d20 = sum(flat[i] * v0[i] for i in range(3))
        d21 = sum(flat[i] * v1[i] for i in range(3))
        u = (d11 * d20 - d01 * d21) / denom
        v = (d00 * d21 - d01 * d20) / denom
        if u >= -1e-9 and v >= -1e-9 and u + v <= 1.0 + 1e-9:
            return depth * depth
    return min(segment2(a, b), segment2(b, c), segment2(c, a))


def _nearest_surface_normal(meshes, center,
                            part_id: str | None = None) -> list | None:
    """The unit normal of the scene triangle nearest a point.

    This is how a stroke marker, which remembers only where it
    landed, finds the surface it landed on again: the point was
    picked off that surface, so its own triangle is the nearest
    one (within the rounding the stroke was saved with). A given
    part_id keeps the search on that part; without one, parts are
    tried nearest-bounds first and skipped once even their bounds
    are farther than the best triangle found, so a crowded scene
    costs about the one part the point sits on. The normal keeps
    the triangle's own winding; the caller turns it to the camera.
    None when there is no triangle to find.
    """
    point = [float(v) for v in center]
    candidates = []
    for mesh in meshes:
        if part_id is not None and mesh["id"] != part_id:
            continue
        bounds = mesh.get("bounds")
        gap2 = 0.0 if bounds is None else sum(
            max(bounds["min"][i] - point[i], 0.0,
                point[i] - bounds["max"][i]) ** 2 for i in range(3))
        candidates.append((gap2, mesh))
    best: list | None = None
    best2 = float("inf")
    for gap2, mesh in sorted(candidates, key=lambda row: row[0]):
        if gap2 > best2:
            break  # sorted: no later part can come closer either
        tris = mesh["tris"]
        normals = mesh.get("normals")
        if not normals or len(normals) != len(tris):
            normals = [_tri_normal(*tri) for tri in tris]
        for tri, normal in zip(tris, normals):
            distance2 = _point_triangle_distance2(point, *tri, normal)
            if distance2 < best2:
                best2, best = distance2, list(normal)
    return best


def pick_mesh(meshes, origin, direction) -> str | None:
    """The id of the nearest mesh the ray hits, or None."""
    hit = pick_mesh_point(meshes, origin, direction)
    return hit["part_id"] if hit else None


# ------------------------------------------------------------- live viewport
# Only defined when Qt is importable, so the geometry above (and the CLI's
# other commands) keep working on a machine without PySide6.

if QT_AVAILABLE:

    class _LiveMarkerOverlay(QtWidgets.QWidget):
        """Transparent cursor layer above the OpenGL viewport.

        QPainter inside this legacy compatibility-profile GL frame
        darkened the whole scene in the real proof. A native child
        widget keeps the model and the truthful task cursors separate.
        """

        def __init__(self, viewport):
            super().__init__(viewport)
            self._viewport = viewport
            self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
            self.setAttribute(QtCore.Qt.WA_NoSystemBackground, True)
            self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)

        def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
            if not (self._viewport._live_markers
                    or self._viewport._stroke_markers
                    or self._viewport.brush_cursor):
                return
            painter = QtGui.QPainter(self)
            self._viewport._draw_stroke_markers(painter)
            self._viewport._draw_brush_cursor(painter)
            self._viewport._draw_live_markers(painter)
            painter.end()

    class LiveRenderWidget(QOpenGLWidget):
        """A real OpenGL viewport: the description's parts as 3D shapes,
        free orbit / pan / zoom camera, grid + axes. No web tech."""

        partSelected = QtCore.Signal(str)  # a click landed on a part
        partHovered = QtCore.Signal(str)  # "" when hovering empty space
        partDoubleClicked = QtCore.Signal(str)  # a double-click on a part
        partEyedropper = QtCore.Signal(str)  # a Ctrl+click on a part
        # Brush mode: a left press, drag, and release on the clay,
        # each carrying the real surface hit (or None for a miss).
        brushPressed = QtCore.Signal(object)
        brushDragged = QtCore.Signal(object)
        brushReleased = QtCore.Signal(object)

        def __init__(self, parent=None):
            super().__init__(parent)
            fmt = QtGui.QSurfaceFormat()
            fmt.setVersion(2, 1)
            fmt.setProfile(QtGui.QSurfaceFormat.CompatibilityProfile)
            fmt.setDepthBufferSize(24)
            fmt.setSamples(4)
            self.setFormat(fmt)
            self.setMinimumSize(320, 240)
            self.setFocusPolicy(QtCore.Qt.StrongFocus)
            self.setMouseTracking(True)  # hover works with no button held
            self._scene: dict | None = None
            self._gl: QOpenGLFunctions_2_1 | None = None
            self._selected_part: str | None = None
            self._hovered_part: str | None = None
            # Live colour overrides (the dial's feedback, v1.11 M3):
            # {part_id: (r, g, b)}; consulted at draw time, never
            # written into the cached scene.
            self._color_overrides: dict = {}
            # Live statue work: None shows the whole scene. A set
            # shows only parts whose backend task completed. Markers
            # come only from active event-record tasks.
            self._visible_parts: set[str] | None = None
            self._live_markers: list[dict] = []
            # Versioned clay by part, supplied by the caller: Statue
            # passes clay built from landed sculpt worker artifacts,
            # and the editor passes clay bent live with the shared
            # sculpt math. Empty means the ordinary scene
            # tessellation; this widget only draws what it is given
            # and never recomputes a stroke itself.
            self._live_sculpt_meshes: dict[str, dict] = {}
            self._live_labels_visible = True
            self._live_pill_rects: list = []
            # The clay itself bends live in the editor, so markers
            # no longer stand in for strokes: _stroke_markers holds
            # at most the one chosen stroke, and the brush cursor
            # is the ring under the mouse. Nothing else is drawn
            # over the clay for a stroke.
            self._stroke_markers: list[dict] = []
            # Surface normals found for marker points, by part and
            # point, for this scene only: finding one scans a part's
            # triangles, and an orbit redraws the marker every frame.
            self._marker_normal_cache: dict = {}
            self._brush_mode = False
            self._brush_part: str | None = None
            self._brush_down = False
            self._brush_radius_cm: float | None = None
            self._brush_cursor_hit: dict | None = None
            self._brush_pick_pos: QtCore.QPoint | None = None
            self._press_pos: QtCore.QPoint | None = None
            self._last_pick_pos: QtCore.QPoint | None = None
            # Orbit camera: target + distance + azimuth/elevation (degrees).
            self.target = (0.0, 0.0, 0.0)
            self.distance = 200.0
            self.azimuth = -126.0
            self.elevation = 29.0
            self._drag_button: QtCore.Qt.MouseButton | None = None
            self._drag_pos: QtCore.QPoint | None = None
            self._marker_overlay = _LiveMarkerOverlay(self)
            self._marker_overlay.setGeometry(self.rect())
            self._marker_overlay.raise_()

        # -- picking ----------------------------------------------------
        def set_selected_part(self, part_id: str | None) -> None:
            """Highlight a part (or clear the highlight with None)."""
            self._selected_part = part_id
            self.update()

        @property
        def selected_part(self) -> str | None:
            return self._selected_part

        @property
        def hovered_part(self) -> str | None:
            return self._hovered_part

        @property
        def visible_part_ids(self) -> set[str] | None:
            return (None if self._visible_parts is None
                    else set(self._visible_parts))

        @property
        def live_markers(self) -> list[dict]:
            return [dict(row) for row in self._live_markers]

        @property
        def live_sculpt_meshes(self) -> dict[str, dict]:
            return dict(self._live_sculpt_meshes)

        @property
        def live_labels_visible(self) -> bool:
            return self._live_labels_visible

        def set_live_labels_visible(self, visible: bool) -> None:
            """Show or hide the name pills; arrows stay either way."""
            self._live_labels_visible = bool(visible)
            self._marker_overlay.update()

        def set_live_work(self, visible_part_ids, markers) -> None:
            """Show completed parts and active real task markers.

            This deliberately does not move the camera, so orbiting
            during a build survives every event update.
            """
            visible = (None if visible_part_ids is None
                       else {str(part) for part in visible_part_ids})
            rows = [dict(row) for row in (markers or [])]
            if visible != self._visible_parts or rows != self._live_markers:
                self._visible_parts = visible
                self._live_markers = rows
                self.update()
                self._marker_overlay.update()

        def set_live_sculpt_meshes(self, meshes) -> None:
            """Replace sculpted parts with caller-built clay.

            Statue supplies landed worker clay; the editor supplies
            clay bent live with the shared sculpt math. Camera,
            visibility, arrows, and labels are untouched. A repaint
            happens only when a mesh version changes, so a poll that
            learns nothing new does not redraw a large clay mesh.
            """
            rows = dict(meshes or {})
            before = {part: mesh.get("version")
                      for part, mesh in self._live_sculpt_meshes.items()}
            after = {part: mesh.get("version")
                     for part, mesh in rows.items()}
            if before != after:
                self._live_sculpt_meshes = rows
                self.update()
                self._marker_overlay.update()

        def set_color_override(self, part_id: str,
                               rgb: tuple[float, float, float] | None
                               ) -> None:
            """Temporarily recolour a part in the viewport (the
            dial's live feedback, v1.11 M3). None clears it."""
            if rgb is None:
                self._color_overrides.pop(part_id, None)
            else:
                self._color_overrides[part_id] = rgb
            self.update()

        def grid_step(self) -> float:
            """The grid spacing in cm - the legend's true step (span/10)."""
            return self.span() / 10.0

        def _ray(self, x: int, y: int):
            """The world ray through pixel (x, y), or None."""
            if not self._scene or self.width() < 1 or self.height() < 1:
                return None
            proj, view = self._matrices()
            inv_proj, ok1 = proj.inverted()
            inv_view, ok2 = view.inverted()
            if not (ok1 and ok2):
                return None
            nx = 2.0 * x / self.width() - 1.0
            ny = 1.0 - 2.0 * y / self.height()
            near_eye = inv_proj.map(QtGui.QVector3D(nx, ny, -1.0))
            far_eye = inv_proj.map(QtGui.QVector3D(nx, ny, 1.0))
            near_world = inv_view.map(near_eye)
            far_world = inv_view.map(far_eye)
            direction = (far_world.x() - near_world.x(),
                         far_world.y() - near_world.y(),
                         far_world.z() - near_world.z())
            length = math.sqrt(sum(v * v for v in direction)) or 1.0
            return tuple(v / length for v in direction)

        def _pickable(self) -> list:
            return [mesh for mesh in self._scene["meshes"]
                    if self._visible_parts is None
                    or mesh["id"] in self._visible_parts]

        def pick(self, x: int, y: int) -> str | None:
            """The part id under pixel (x, y), or None (T11)."""
            direction = self._ray(x, y)
            if direction is None:
                return None
            return pick_mesh(self._pickable(), self.camera_position(),
                             direction)

        def pick_surface(self, x: int, y: int,
                         part_id: str | None = None) -> dict | None:
            """The real surface point under pixel (x, y), in cm.

            The brush uses this, so a stroke is placed where the
            click truly landed on the drawn clay.
            """
            direction = self._ray(x, y)
            if direction is None:
                return None
            return pick_mesh_point(self._pickable(),
                                   self.camera_position(), direction,
                                   part_id)

        # -- brush mode ---------------------------------------------------
        @property
        def brush_mode(self) -> bool:
            return self._brush_mode

        @property
        def stroke_markers(self) -> list[dict]:
            return [dict(row) for row in self._stroke_markers]

        @property
        def brush_radius_cm(self) -> float | None:
            return self._brush_radius_cm

        @property
        def brush_cursor(self) -> dict | None:
            """The brush ring now on screen, or None.

            The real surface hit under the mouse (part_id, at_cm,
            distance_cm, and the camera-facing surface normal, as
            pick_surface returns it) plus the radius_cm the ring
            is sized to. None whenever brush mode is off, no radius
            is set, or the mouse is not on the brush part.
            """
            if (not self._brush_mode or self._brush_cursor_hit is None
                    or self._brush_radius_cm is None):
                return None
            row = dict(self._brush_cursor_hit)
            row["at_cm"] = list(row["at_cm"])
            if row.get("normal") is not None:
                row["normal"] = list(row["normal"])
            row["radius_cm"] = self._brush_radius_cm
            return row

        def set_brush_mode(self, on: bool,
                           part_id: str | None = None) -> None:
            """Left drag paints instead of orbiting while this is on."""
            self._brush_mode = bool(on)
            self._brush_part = part_id
            self._brush_down = False
            # Off, on, or a different part: any ring on screen is
            # stale until the mouse moves over the clay again.
            self._clear_brush_cursor()
            self.setCursor(QtCore.Qt.CrossCursor if on
                           else QtCore.Qt.ArrowCursor)

        def set_brush_radius(self, radius_cm: float | None) -> None:
            """The real brush reach the cursor ring is sized to.

            None (or anything that is not a positive finite number,
            e.g. a half-typed field) hides the ring; the surface
            hit is kept, so a valid radius shows it again in place.
            """
            try:
                value = None if radius_cm is None else float(radius_cm)
            except (TypeError, ValueError):
                value = None
            if value is not None and not (math.isfinite(value)
                                          and value > 0.0):
                value = None
            if value != self._brush_radius_cm:
                self._brush_radius_cm = value
                self._marker_overlay.update()

        def _set_brush_cursor(self, hit) -> None:
            row = dict(hit) if hit else None
            if row is not None:
                row["at_cm"] = list(row["at_cm"])
                if row.get("normal") is not None:
                    row["normal"] = list(row["normal"])
            if row != self._brush_cursor_hit:
                self._brush_cursor_hit = row
                self._marker_overlay.update()

        def _clear_brush_cursor(self) -> None:
            # Forget the throttled pick spot too, so the next mouse
            # move re-picks at once instead of waiting out 4 px.
            self._brush_pick_pos = None
            self._set_brush_cursor(None)

        def set_stroke_markers(self, rows) -> None:
            self._stroke_markers = [dict(row) for row in (rows or [])]
            self._marker_overlay.update()

        # -- scene ------------------------------------------------------
        def set_scene(self, desc: dict | None, mesh_dirs=None) -> None:
            self._scene = (cached_scene_meshes(desc, mesh_dirs)
                           if desc else None)
            self._selected_part: str | None = None
            self._color_overrides = {}
            self._visible_parts = None
            self._live_markers = []
            self._live_sculpt_meshes = {}
            self._stroke_markers = []
            self._marker_normal_cache = {}
            self._clear_brush_cursor()
            self.frame()
            self.update()

        def scene_mesh(self, part_id: str | None) -> dict | None:
            """The ordinary scene mesh for a part, or None.

            Read-only: scenes are cached and shared, so a caller
            building clay from this mesh must copy what it bends.
            Live sculpt clay, when present, stays in
            live_sculpt_meshes; this is always the undeformed base.
            """
            if not self._scene or part_id is None:
                return None
            return next((mesh for mesh in self._scene["meshes"]
                         if mesh["id"] == part_id), None)

        def span(self) -> float:
            if self._scene:
                return max(float(self._scene["bounds"]["span"]), 1.0)
            return 100.0

        def frame(self) -> None:
            """Fit the camera to the whole scene (the iso view)."""
            if self._scene:
                c = self._scene["bounds"]["center"]
                self.target = (float(c[0]), float(c[1]), float(c[2]))
            else:
                self.target = (0.0, 0.0, 0.0)
            self.distance = self.span() * 1.6
            self.azimuth = -126.0
            self.elevation = 29.0
            self.update()

        # -- camera math -------------------------------------------------
        def camera_position(self) -> tuple[float, float, float]:
            az, el = math.radians(self.azimuth), math.radians(self.elevation)
            d = self.distance
            return (self.target[0] + d * math.cos(el) * math.cos(az),
                    self.target[1] + d * math.cos(el) * math.sin(az),
                    self.target[2] + d * math.sin(el))

        def set_camera_position(self, position, look_at) -> None:
            self.target = (float(look_at[0]), float(look_at[1]), float(look_at[2]))
            dx = float(position[0]) - self.target[0]
            dy = float(position[1]) - self.target[1]
            dz = float(position[2]) - self.target[2]
            dist = math.sqrt(dx * dx + dy * dy + dz * dz)
            if dist < 1e-6:
                return
            self.distance = dist
            self.elevation = math.degrees(math.asin(max(-1.0, min(1.0, dz / dist))))
            self.azimuth = math.degrees(math.atan2(dy, dx))
            self.update()

        def current_camera(self, name: str) -> dict:
            eye = self.camera_position()
            return {"name": name,
                    "position_cm": [round(v, 2) for v in eye],
                    "look_at_cm": [round(v, 2) for v in self.target]}

        def _view_dir(self):
            eye = self.camera_position()
            dx = self.target[0] - eye[0]
            dy = self.target[1] - eye[1]
            dz = self.target[2] - eye[2]
            length = math.sqrt(dx * dx + dy * dy + dz * dz) or 1.0
            return (dx / length, dy / length, dz / length)

        def _pan(self, dx_pixels: int, dy_pixels: int) -> None:
            vx, vy, vz = self._view_dir()
            # Camera right = view dir x world up (z); camera up = right x dir.
            rx, ry, rz = vy * 1.0 - vz * 0.0, vz * 0.0 - vx * 1.0, 0.0
            # (cross of view dir with (0,0,1)): (vy*1 - vz*0, vz*0 - vx*1, 0)
            rlen = math.sqrt(rx * rx + ry * ry) or 1.0
            rx, ry = rx / rlen, ry / rlen
            ux, uy, uz = ry * vz - 0.0 * vy, 0.0 * vx - rx * vz, rx * vy - ry * vx
            ulen = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
            ux, uy, uz = ux / ulen, uy / ulen, uz / ulen
            scale = self.distance * 0.0012
            self.target = (self.target[0] - rx * dx_pixels * scale
                           + ux * dy_pixels * scale,
                           self.target[1] - ry * dx_pixels * scale
                           + uy * dy_pixels * scale,
                           self.target[2] + uz * dy_pixels * scale)
            self.update()

        # -- GL ----------------------------------------------------------
        @staticmethod
        def _apply_clay_lighting(gl) -> None:
            """Matcap-like sculpt lighting: warm key, cool fill, rim.

            One flat directional light over high ambient was half of
            why clay read as blocky grey plastic - every facet took
            one value and the form never turned.  Three lights with
            a soft specular let a smooth surface roll from highlight
            through midtone to a cool shadow side, the way Blender's
            clay matcaps do.  Positions are set per frame in eye
            space (see _paint_gl_scene), so the light stays with the
            camera while orbiting, like a matcap, instead of the
            model going dark when turned around.
            """
            gl.glEnable(0x0B71)  # GL_DEPTH_TEST
            gl.glEnable(0x0B50)  # GL_LIGHTING
            gl.glEnable(0x0B57)  # GL_COLOR_MATERIAL
            gl.glEnable(0x809D)  # GL_MULTISAMPLE (the 4x surface)
            gl.glLightModelfv(0x0B53, (0.17, 0.18, 0.20, 1.0))
            gl.glLightModelf(0x0B52, 1.0)  # LIGHT_MODEL_TWO_SIDE
            for light, diffuse, specular in (
                    (0x4000, (0.92, 0.89, 0.83), (0.55, 0.54, 0.50)),
                    (0x4001, (0.22, 0.27, 0.36), (0.05, 0.06, 0.08)),
                    (0x4002, (0.38, 0.43, 0.52), (0.12, 0.13, 0.16))):
                gl.glEnable(light)
                gl.glLightfv(light, 0x1201, (*diffuse, 1.0))   # DIFFUSE
                gl.glLightfv(light, 0x1202, (*specular, 1.0))  # SPECULAR
                gl.glLightfv(light, 0x1200, (0.0, 0.0, 0.0, 1.0))
            # A broad, weak clay sheen, not plastic gloss.
            gl.glMaterialfv(0x0408, 0x1202, (0.20, 0.20, 0.21, 1.0))
            gl.glMaterialf(0x0408, 0x1601, 26.0)  # SHININESS
            gl.glClearColor(0.09, 0.09, 0.10, 1.0)

        def initializeGL(self) -> None:
            self._gl = QOpenGLFunctions_2_1()
            self._gl.initializeOpenGLFunctions()
            self._apply_clay_lighting(self._gl)

        def resizeGL(self, width: int, height: int) -> None:
            if self._gl is not None:
                self._gl.glViewport(0, 0, max(1, width), max(1, height))

        def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
            super().resizeEvent(event)
            self._marker_overlay.setGeometry(self.rect())
            self._marker_overlay.raise_()

        def _matrices(self):
            """The projection + view matrices paintGL draws with, shared
            with pick() so the ray matches the picture."""
            width, height = max(1, self.width()), max(1, self.height())
            eye = self.camera_position()
            proj = QtGui.QMatrix4x4()
            proj.perspective(45.0, width / height,
                             max(0.1, self.distance / 100.0),
                             self.distance * 20.0 + self.span() * 10.0)
            view = QtGui.QMatrix4x4()
            view.lookAt(QtGui.QVector3D(*eye),
                        QtGui.QVector3D(*self.target),
                        QtGui.QVector3D(0.0, 0.0, 1.0))
            return proj, view

        def paintGL(self) -> None:
            gl = self._gl
            if gl is None:
                return
            self._paint_gl_scene(gl)
            if (self._live_markers or self._stroke_markers
                    or self.brush_cursor):
                self._marker_overlay.update()

        def _paint_gl_scene(self, gl) -> None:
            # QPainter cursor overlays change native GL state. Restore
            # the viewport state every frame instead of trusting the
            # state initializeGL left behind.
            self._apply_clay_lighting(gl)
            gl.glClear(0x00004000 | 0x00000100)  # COLOR + DEPTH
            proj, view = self._matrices()
            gl.glMatrixMode(0x1701)  # PROJECTION
            gl.glLoadMatrixf(list(proj.data()))
            gl.glMatrixMode(0x1700)  # MODELVIEW
            # Eye-space lights, matcap style: placed under identity
            # before the view loads, so key/fill/rim keep their
            # places on screen while the model orbits under them.
            gl.glLoadIdentity()
            gl.glLightfv(0x4000, 0x1203, (-0.55, 0.75, 0.85, 0.0))
            gl.glLightfv(0x4001, 0x1203, (0.85, -0.15, 0.45, 0.0))
            gl.glLightfv(0x4002, 0x1203, (0.35, 0.65, -1.0, 0.0))
            gl.glLoadMatrixf(list(view.data()))
            self._draw_grid(gl)
            if self._scene:
                self._draw_meshes(gl, self._scene["meshes"])
                self._draw_selection(gl)

        def _draw_grid(self, gl) -> None:
            span = self.span()
            step = span / 10.0
            half = span * 1.2
            z = 0.0
            if self._scene:
                z = min(0.0, float(self._scene["bounds"]["min"][2]))
            gl.glDisable(0x0B50)  # LIGHTING off for lines
            gl.glColor3f(0.25, 0.25, 0.28)
            gl.glBegin(0x0001)  # LINES
            n = int(half / step)
            for i in range(-n, n + 1):
                gl.glVertex3f(i * step, -half, z)
                gl.glVertex3f(i * step, half, z)
                gl.glVertex3f(-half, i * step, z)
                gl.glVertex3f(half, i * step, z)
            gl.glEnd()
            # Axes: X red, Y green, Z blue.
            gl.glBegin(0x0001)
            gl.glColor3f(0.85, 0.25, 0.25)
            gl.glVertex3f(0.0, 0.0, z)
            gl.glVertex3f(span * 0.6, 0.0, z)
            gl.glColor3f(0.25, 0.75, 0.30)
            gl.glVertex3f(0.0, 0.0, z)
            gl.glVertex3f(0.0, span * 0.6, z)
            gl.glColor3f(0.30, 0.45, 0.9)
            gl.glVertex3f(0.0, 0.0, z)
            gl.glVertex3f(0.0, 0.0, z + span * 0.6)
            gl.glEnd()
            gl.glEnable(0x0B50)

        @staticmethod
        def _draw_indexed_clay(gl, mesh) -> None:
            """One indexed draw for subdivided clay.

            The byte arrays stay retained on the mesh between frames.
            Sending every subdivided corner through Python immediate
            mode would make orbit crawl on an 8 GB PC; this reuses
            the exact arrays built when a worker delta landed.
            """
            gl.glEnableClientState(0x8074)  # VERTEX_ARRAY
            gl.glEnableClientState(0x8075)  # NORMAL_ARRAY
            try:
                gl.glVertexPointer(3, 0x1406, 0, mesh["vertex_bytes"])
                gl.glNormalPointer(0x1406, 0, mesh["normal_bytes"])
                gl.glDrawElements(0x0004, mesh["index_count"],
                                  0x1405, mesh["index_bytes"])
            finally:
                gl.glDisableClientState(0x8074)
                gl.glDisableClientState(0x8075)

        def _draw_meshes(self, gl, meshes) -> None:
            # Opaque first, glass last (blended, no depth writes).
            for glass_pass in (False, True):
                if glass_pass:
                    gl.glEnable(0x0BE2)  # BLEND
                    gl.glBlendFunc(0x0302, 0x0303)  # SRC_ALPHA, ONE_MINUS_SRC_ALPHA
                    gl.glDepthMask(False)
                for mesh in meshes:
                    if (self._visible_parts is not None
                            and mesh["id"] not in self._visible_parts):
                        continue
                    if mesh["glass"] != glass_pass:
                        continue
                    r, g, b = self._color_overrides.get(mesh["id"],
                                                        mesh["color"])
                    if mesh["glow"]:
                        gl.glMaterialfv(0x0408, 0x1600, (r, g, b, 1.0))  # EMISSION
                    else:
                        gl.glMaterialfv(0x0408, 0x1600, (0.0, 0.0, 0.0, 1.0))
                    gl.glColor4f(r, g, b, 0.45 if glass_pass else 1.0)
                    clay = self._live_sculpt_meshes.get(mesh["id"])
                    if clay is not None:
                        self._draw_indexed_clay(gl, clay)
                    elif mesh.get("index_bytes") is not None:
                        # The ordinary tessellation draws from the
                        # same retained arrays as clay: smooth vertex
                        # normals, one indexed draw, so finer round
                        # forms cost the orbit nothing per frame.
                        self._draw_indexed_clay(gl, mesh)
                    else:  # a mesh built without arrays (old code)
                        gl.glBegin(0x0004)  # TRIANGLES
                        normals = mesh.get("normals")
                        for i, (a, bv, c) in enumerate(mesh["tris"]):
                            if normals is not None:
                                nx, ny, nz = normals[i]
                            else:
                                nx, ny, nz = _tri_normal(a, bv, c)
                            gl.glNormal3f(nx, ny, nz)
                            gl.glVertex3f(*a)
                            gl.glVertex3f(*bv)
                            gl.glVertex3f(*c)
                        gl.glEnd()
                if glass_pass:
                    gl.glDepthMask(True)
                    gl.glDisable(0x0BE2)

        def _project(self, location, combined=None):
            if combined is None:
                proj, view = self._matrices()
                combined = proj * view
            point = combined.map(QtGui.QVector3D(
                float(location[0]), float(location[1]), float(location[2])))
            return QtCore.QPointF(
                (point.x() + 1.0) * self.width() / 2.0,
                (1.0 - point.y()) * self.height() / 2.0), point

        def _pixels_per_cm(self, center) -> float:
            """Pixels a centimetre at this depth, from the same
            45 degree lens _matrices draws with."""
            eye = self.camera_position()
            depth = math.sqrt(sum((float(center[i]) - eye[i]) ** 2
                                  for i in range(3))) or 1.0
            return self.height() / (2.0 * depth
                                    * math.tan(math.radians(22.5)))

        def _place_live_pill(self, point, width, height, placed, points):
            """A small pill near its arrow, clear of the other pills.

            Candidates ring the real work point, nearer first and
            preferring the side away from the viewport centre, so a
            label sits off the model where it can. Overlap with a
            pill already placed, or covering another worker point,
            costs far more than moving one ring out. A crowded
            viewport therefore spreads its pills instead of stacking
            them, and the leader line keeps each one tied to its
            arrow.
            """
            directions = ((1, -0.55), (1, 0.55), (-1, -0.55), (-1, 0.55),
                          (0.45, -1), (0.45, 1), (-0.45, -1), (-0.45, 1),
                          (1, 0), (-1, 0), (0, -1), (0, 1))
            outward = (point.x() - self.width() / 2.0,
                       point.y() - self.height() / 2.0)
            best = None
            for gap in (13.0, 28.0, 48.0, 74.0, 106.0, 144.0):
                for dx, dy in directions:
                    length = math.hypot(dx, dy)
                    dx, dy = dx / length, dy / length
                    reach = gap + (abs(dx) * width
                                   + abs(dy) * height) / 2.0
                    rect = QtCore.QRectF(
                        point.x() + dx * reach - width / 2.0,
                        point.y() + dy * reach - height / 2.0,
                        width, height)
                    if (rect.left() < 3 or rect.top() < 3
                            or rect.right() > self.width() - 3
                            or rect.bottom() > self.height() - 3):
                        continue
                    score = gap * 0.7
                    if dx * outward[0] + dy * outward[1] < 0:
                        score += 30.0  # toward the middle of the model
                    for other in placed:
                        hit = rect.adjusted(-4, -3, 4, 3).intersected(other)
                        if not hit.isEmpty():
                            score += 25.0 * hit.width() * hit.height()
                    for other in points:
                        if other is not point and rect.contains(other):
                            score += 6000.0
                    if best is None or score < best[0]:
                        best = (score, rect)
            if best is not None:
                return best[1]
            # A viewport too small for any ring still keeps the pill
            # on screen beside its arrow.
            return QtCore.QRectF(
                min(max(3.0, point.x() + 13.0),
                    max(3.0, self.width() - width - 3.0)),
                min(max(3.0, point.y() - height - 8.0),
                    max(3.0, self.height() - height - 3.0)),
                width, height)

        def _marker_normal(self, row, center):
            """The surface normal under a stroke marker, or None.

            A normal the row carries wins. The editor's rows carry
            none (a stroke remembers only where it landed, and not
            even which part), so the nearest scene triangle to the
            point says which surface that was - the point was picked
            off it. Found once per marker point and cached for this
            scene, so orbiting never rescans a part; the editor
            shows at most one marker, and the cache is dropped whole
            rather than grown past a drag's worth of strokes.
            """
            stored = _usable_normal(row.get("normal"))
            if stored is not None:
                return stored
            if not self._scene:
                return None
            key = (row.get("part_id"),
                   tuple(float(v) for v in center))
            if key not in self._marker_normal_cache:
                if len(self._marker_normal_cache) >= 64:
                    self._marker_normal_cache = {}
                self._marker_normal_cache[key] = _nearest_surface_normal(
                    self._scene["meshes"], center, row.get("part_id"))
            return self._marker_normal_cache[key]

        def _draw_stroke_markers(self, painter) -> None:
            """The chosen stroke, quietly, at its real place.

            The editor clay bends live with the shared sculpt math,
            so the deformation itself shows every stroke; this is
            only a thin ring and centre dot (a thin line for a
            crease) saying which one is chosen. No label: the
            editor list already names it, and text over the clay
            was clutter.

            The ring is the brush cursor's own tangent ring, in the
            surface's plane at the stroke's real radius: a flat
            screen circle here hung full and round over the
            background beside the cursor's honest ellipse whenever
            a stroke sat on a flank. And while the brush cursor's
            centre is within a few pixels of the marker's - the
            press that just placed this stroke, above all - the
            point marker is not drawn at all: the cursor ring and
            dot already say it, and two rings on one spot said it
            twice. It comes back as soon as the cursor moves away
            or off the clay. A crease line is never the cursor's
            ring, so it always stays.
            """
            if not self._stroke_markers:
                return
            painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
            cursor = self.brush_cursor
            cursor_point = None
            if cursor is not None:
                at, clip = self._project(cursor["at_cm"])
                if -1.0 <= clip.z() <= 1.0:  # only a ring really drawn
                    cursor_point = at
            for row in self._stroke_markers:
                center = row.get("at_cm") or row.get("from_cm")
                if not center or len(center) != 3:
                    continue
                point, clip = self._project(center)
                if clip.z() < -1.0 or clip.z() > 1.0:
                    continue
                crease = bool(row.get("from_cm") and row.get("to_cm"))
                if (not crease and cursor_point is not None
                        and math.hypot(point.x() - cursor_point.x(),
                                       point.y() - cursor_point.y())
                        <= 6.0):
                    continue
                chosen = bool(row.get("chosen"))
                color = QtGui.QColor("#f5a623" if chosen else "#e8e4d8")
                color.setAlpha(200 if chosen else 120)
                painter.setPen(QtGui.QPen(
                    color, 1.4 if chosen else 1.0, QtCore.Qt.SolidLine,
                    QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
                painter.setBrush(QtCore.Qt.NoBrush)
                if crease:
                    start, _c = self._project(row["from_cm"])
                    end, _c = self._project(row["to_cm"])
                    painter.drawLine(start, end)
                    point = QtCore.QPointF((start.x() + end.x()) / 2,
                                           (start.y() + end.y()) / 2)
                else:
                    polygon = self._tangent_polygon(
                        center, self._marker_normal(row, center),
                        row.get("radius_cm"))
                    if polygon is not None:
                        painter.drawPolygon(polygon)
                painter.setPen(QtCore.Qt.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(point, 2.0, 2.0)

        def _brush_cursor_polygon(self, cursor):
            """The brush ring on screen (see _tangent_polygon)."""
            return self._tangent_polygon(cursor["at_cm"],
                                         cursor.get("normal"),
                                         cursor["radius_cm"])

        def _tangent_polygon(self, center, normal, radius_cm):
            """A surface ring on screen: a 48-segment circle of the
            real radius, lying in the surface's tangent plane and
            projected point by point, so it foreshortens and sits
            on the clay as the surface turns away instead of
            floating as a flat screen circle. The brush cursor and
            the chosen-stroke marker share this one ring, so the
            two can never disagree about the surface's tilt.

            Never under 4 px of radius, so a fine brush stays
            visible (the one place the ring is bigger than the
            brush), and lifted half a pixel's worth along the
            normal so it reads as on the surface, not in it. The
            normal is turned toward the camera first, since a
            part's winding is not promised to face out; no usable
            normal at all faces the camera, the old flat ring.
            None when part of the ring reaches the near plane
            (zoomed inside a huge brush), where projecting it
            would throw lines across the screen; the centre dot
            still marks the point.
            """
            eye = self.camera_position()
            toward = [eye[i] - float(center[i]) for i in range(3)]
            normal = _usable_normal(normal)
            if normal is None:
                normal = toward
            elif sum(normal[i] * toward[i] for i in range(3)) < 0.0:
                normal = [-v for v in normal]
            per_cm = self._pixels_per_cm(center) or 1.0
            try:
                radius = float(radius_cm)
            except (TypeError, ValueError):
                radius = 0.0
            if not math.isfinite(radius):
                radius = 0.0
            radius = max(radius, 4.0 / per_cm)
            ring = _tangent_ring_cm(center, normal, radius,
                                    offset_cm=0.5 / per_cm)
            ahead = self._view_dir()
            near = max(0.1, self.distance / 100.0)
            if any(sum((p[i] - eye[i]) * ahead[i] for i in range(3)) <= near
                   for p in ring):
                return None
            proj, view = self._matrices()
            combined = proj * view
            return QtGui.QPolygonF(
                [self._project(p, combined)[0] for p in ring])

        def _draw_brush_cursor(self, painter) -> None:
            """One clean ring and centre dot sitting on the clay
            under the mouse, in the surface's own plane at the
            real brush radius. No label. A faint dark edge under
            the amber keeps the ring readable on pale clay without
            making it heavy."""
            cursor = self.brush_cursor
            if cursor is None:
                return
            point, clip = self._project(cursor["at_cm"])
            if clip.z() < -1.0 or clip.z() > 1.0:
                return
            painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
            painter.setBrush(QtCore.Qt.NoBrush)
            amber = QtGui.QColor("#f5a623")
            amber.setAlpha(235)
            polygon = self._brush_cursor_polygon(cursor)
            if polygon is not None:
                edge = QtGui.QColor("#111114")
                edge.setAlpha(110)
                for color, width in ((edge, 3.0), (amber, 1.4)):
                    painter.setPen(QtGui.QPen(
                        color, width, QtCore.Qt.SolidLine,
                        QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
                    painter.drawPolygon(polygon)
            painter.setPen(QtCore.Qt.NoPen)
            painter.setBrush(amber)
            painter.drawEllipse(point, 2.0, 2.0)

        def _draw_live_markers(self, painter) -> None:
            """Coloured cursors for active tasks, at their real locations.

            There is no timer or decorative motion here. If the event
            record has no active spatial task, this draws nothing. A
            location outside the current camera is not clamped to a
            false point; the activity list still names that work.
            Pills say one or two plain words only (Pull, Lighting,
            Camera). The part, place, and whole job stay in Activity,
            so a busy swarm never covers the model with long bars.
            """
            self._live_pill_rects = []
            if not self._live_markers:
                return
            painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
            visible = []
            for marker in self._live_markers:
                location = marker.get("location_cm")
                if not location or len(location) != 3:
                    continue
                point, clip = self._project(location)
                if (clip.z() < -1.0 or clip.z() > 1.0
                        or point.x() < 0 or point.x() > self.width()
                        or point.y() < 0 or point.y() > self.height()):
                    continue
                visible.append((marker, point,
                                QtGui.QColor(str(marker.get("color")
                                                 or "#f5a623"))))
            for _marker, point, color in visible:
                painter.setPen(QtGui.QPen(QtGui.QColor("#111114"), 1.5))
                painter.setBrush(color)
                painter.drawEllipse(point, 4.0, 4.0)
                painter.drawPolygon(QtGui.QPolygonF([
                    point,
                    point + QtCore.QPointF(15, 15),
                    point + QtCore.QPointF(8.5, 15.5),
                    point + QtCore.QPointF(13, 25),
                    point + QtCore.QPointF(7.5, 27),
                    point + QtCore.QPointF(3.5, 17.5),
                    point + QtCore.QPointF(-2, 22),
                ]))
            if not self._live_labels_visible:
                return
            font = painter.font()
            font.setPointSizeF(8.5)
            font.setBold(True)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            points = [point for _m, point, _c in visible]
            placed = []
            for marker, point, color in visible:
                text = str(marker.get("pill") or _pill_label(marker))
                width = metrics.horizontalAdvance(text) + 15.0
                rect = self._place_live_pill(point, width, 18.0,
                                             placed, points)
                placed.append(rect)
                self._live_pill_rects.append((text, QtCore.QRectF(rect)))
                line = QtGui.QColor(color)
                line.setAlpha(140)
                painter.setPen(QtGui.QPen(line, 1.0))
                painter.drawLine(point, QtCore.QPointF(
                    min(max(rect.left(), point.x()), rect.right()),
                    min(max(rect.top(), point.y()), rect.bottom())))
                back = QtGui.QColor("#141419")
                back.setAlpha(232)
                painter.setPen(QtGui.QPen(color, 1.2))
                painter.setBrush(back)
                painter.drawRoundedRect(rect, 9, 9)
                painter.setPen(QtGui.QColor("#e8e4d8"))
                painter.drawText(rect, QtCore.Qt.AlignCenter, text)

        def _draw_selection(self, gl) -> None:
            """The selected part's edges in the identity amber."""
            if not self._scene or not self._selected_part:
                return
            mesh = next((m for m in self._scene["meshes"]
                         if m["id"] == self._selected_part), None)
            if mesh is None or (self._visible_parts is not None
                                and mesh["id"] not in self._visible_parts):
                return
            if mesh["id"] in self._live_sculpt_meshes:
                # No wireframe over live clay, in the editor or in
                # Statue: subdivided clay in LINE mode is a dense
                # amber net that hides the sculpt it is meant to
                # point at. The chosen part is already said by the
                # control that chose it - the editor combo and the
                # brush cursor on its surface.
                return
            r, g, b = _selection_rgb()
            gl.glDisable(0x0B50)  # LIGHTING off for the outline
            gl.glColor3f(r, g, b)
            gl.glPolygonMode(0x0408, 0x0001)  # FRONT_AND_BACK, LINE
            if mesh.get("index_bytes") is not None:
                self._draw_indexed_clay(gl, mesh)
            else:
                gl.glBegin(0x0004)  # TRIANGLES
                for a, bv, c in mesh["tris"]:
                    gl.glVertex3f(*a)
                    gl.glVertex3f(*bv)
                    gl.glVertex3f(*c)
                gl.glEnd()
            gl.glPolygonMode(0x0408, 0x0002)  # FILL
            gl.glEnable(0x0B50)

        # -- mouse -------------------------------------------------------
        def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
            if (self._brush_mode
                    and event.button() == QtCore.Qt.LeftButton):
                self._brush_down = True
                pos = event.position().toPoint()
                hit = self.pick_surface(pos.x(), pos.y(), self._brush_part)
                self._brush_pick_pos = pos
                self._set_brush_cursor(hit)
                self.brushPressed.emit(hit)
                super().mousePressEvent(event)
                return
            self._drag_button = event.button()
            self._drag_pos = event.position().toPoint()
            self._press_pos = event.position().toPoint()
            super().mousePressEvent(event)

        def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
            pos = event.position().toPoint()
            if self._brush_mode and self._brush_down:
                # One pick per move: the ring and the drag share it.
                hit = self.pick_surface(pos.x(), pos.y(), self._brush_part)
                self._brush_pick_pos = pos
                self._set_brush_cursor(hit)
                self.brushDragged.emit(hit)
                super().mouseMoveEvent(event)
                return
            if self._drag_pos is None:
                if self._brush_mode:
                    # The brush ring follows the clay under the
                    # mouse, re-picked only after 4+ px (the same
                    # throttle as hover; a pick walks the part's
                    # triangles in Python). A miss clears the ring.
                    # No hover pick as well: one pick per move, and
                    # the ring is the feedback that matters here.
                    if (self._brush_pick_pos is None
                            or abs(pos.x() - self._brush_pick_pos.x())
                            + abs(pos.y() - self._brush_pick_pos.y()) >= 4):
                        self._brush_pick_pos = pos
                        self._set_brush_cursor(self.pick_surface(
                            pos.x(), pos.y(), self._brush_part))
                    super().mouseMoveEvent(event)
                    return
                # Hover (no button held): re-pick only after 4+ px.
                if (self._last_pick_pos is None
                        or abs(pos.x() - self._last_pick_pos.x())
                        + abs(pos.y() - self._last_pick_pos.y()) >= 4):
                    self._last_pick_pos = pos
                    hovered = self.pick(pos.x(), pos.y())
                    if hovered != self._hovered_part:
                        self._hovered_part = hovered
                        self.partHovered.emit(hovered or "")
                super().mouseMoveEvent(event)
                return
            # Orbit or pan: the camera is moving, so a ring pinned
            # to where the clay was would lie. It returns on the
            # next plain move.
            self._clear_brush_cursor()
            dx, dy = pos.x() - self._drag_pos.x(), pos.y() - self._drag_pos.y()
            self._drag_pos = pos
            if self._drag_button == QtCore.Qt.LeftButton:
                self.azimuth = (self.azimuth - dx * 0.5) % 360.0
                self.elevation = max(-89.0, min(89.0, self.elevation + dy * 0.5))
                self.update()
            elif self._drag_button in (QtCore.Qt.RightButton,
                                       QtCore.Qt.MiddleButton):
                self._pan(dx, dy)
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
            if (self._brush_mode and self._brush_down
                    and event.button() == QtCore.Qt.LeftButton):
                self._brush_down = False
                pos = event.position().toPoint()
                hit = self.pick_surface(pos.x(), pos.y(), self._brush_part)
                self._brush_pick_pos = pos
                self._set_brush_cursor(hit)
                self.brushReleased.emit(hit)
                super().mouseReleaseEvent(event)
                return
            if (event.button() == QtCore.Qt.LeftButton
                    and self._press_pos is not None
                    and self._drag_pos is not None):
                moved = (abs(self._drag_pos.x() - self._press_pos.x())
                         + abs(self._drag_pos.y() - self._press_pos.y()))
                if moved < 4:  # a click, not a drag: pick the part
                    part = self.pick(int(event.position().x()),
                                     int(event.position().y()))
                    if (part is not None and event.modifiers()
                            & QtCore.Qt.ControlModifier):
                        # Ctrl+click: the eyedropper (v1.11, M6) -
                        # copy this part's material, do not select it
                        self.partEyedropper.emit(part)
                    else:
                        self.set_selected_part(part)
                        if part is not None:
                            self.partSelected.emit(part)
            self._drag_button = None
            self._drag_pos = None
            self._press_pos = None
            super().mouseReleaseEvent(event)

        def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
            # Double-click: open the Material Dial for the part
            # (v1.11, M3). A double-click also fires two press/release
            # pairs, so the part is already selected by now.
            if event.button() == QtCore.Qt.LeftButton:
                part = self.pick(int(event.position().x()),
                                 int(event.position().y()))
                if part is not None:
                    self.partDoubleClicked.emit(part)
            super().mouseDoubleClickEvent(event)

        def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
            self._clear_brush_cursor()
            super().leaveEvent(event)

        def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
            # Zooming moves the clay under a still mouse; the ring
            # returns, correctly placed, on the next move.
            self._clear_brush_cursor()
            steps = event.angleDelta().y() / 120.0
            if steps:
                self.distance *= 1.1 ** (-steps)
                self.distance = max(self.span() * 0.15,
                                    min(self.span() * 30.0, self.distance))
                self.update()
            super().wheelEvent(event)


    class _ElidedLabel(QtWidgets.QLabel):
        """A label that shortens cleanly (v1.15, A23): when the full
        text does not fit, it shows an ellipsis instead of cutting
        mid-word with no indication. text() still returns the full
        text; what is painted is the elided form."""

        def __init__(self, text: str = "", parent=None):
            super().__init__(parent)
            self._full_text = text
            super().setText(text)

        def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
            self._full_text = text
            self._apply_elided()

        def text(self) -> str:
            return self._full_text

        def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
            self._apply_elided()
            super().resizeEvent(event)

        def _apply_elided(self) -> None:
            width = self.contentsRect().width()
            if width <= 0:
                return
            elided = self.fontMetrics().elidedText(
                self._full_text, QtCore.Qt.ElideRight, width)
            if super().text() != elided:
                super().setText(elided)


    # ------------------------------------------------------------ main window

    class BenchWindow(QtWidgets.QMainWindow):
        """The Jobs window: home. Bento job cards, the selected-job
        strip, the chat panel, and the status bar. Render, Images,
        Library, and Settings live in their own windows, opened from
        the icon rail or the menu bar."""

        def __init__(self, workspace: str | Path):
            super().__init__()
            from .qtwindows import RenderWindow, restore_geometry

            self.workspace = Path(workspace)
            self.setWindowTitle("SKULLPT - Jobs")
            self.resize(1280, 720)
            self._selected: str | None = None  # nothing selected by default (U6)
            self._pending_runs: dict[str, str] = {}
            self._current_run_id: str | None = None
            self._cards: dict[str, object] = {}
            self._child_windows: dict[str, QtWidgets.QMainWindow] = {}
            self._chat_lock = threading.Lock()
            self._render_window = RenderWindow(self, self.workspace)
            self._child_windows["render"] = self._render_window
            self._build_ui()
            log_startup("jobs window built")
            restore_geometry(self, "JobsWindow")
            if self.width() < 640:
                self.resize(1280, 720)
            self._refresh()
            log_startup("first refresh")
            self._recover_stale()
            self._poll_timer = QtCore.QTimer(self)
            self._poll_timer.timeout.connect(self._poll_runs)
            self._poll_timer.start(500)
            # S4: the setup check is offered once per launch; the
            # user dismissing it lasts until the next launch.
            self._setup_dismissed = False

        @property
        def _viewport(self):
            """The Render window's viewport (kept for the old tests and
            for anything that drives the viewport through the Bench)."""
            return self._render_window.viewport

        # -- layout -----------------------------------------------------
        def _build_ui(self) -> None:
            from .qtdesign import load_icon

            central = QtWidgets.QWidget()
            self.setCentralWidget(central)
            outer = QtWidgets.QHBoxLayout(central)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(0)

            # Icon rail: one button per window (24px bone icons).
            rail = QtWidgets.QVBoxLayout()
            rail.setContentsMargins(4, 8, 4, 8)
            rail.setSpacing(4)
            rail_widget = QtWidgets.QWidget()
            rail_widget.setLayout(rail)
            rail_widget.setFixedWidth(52)
            for name, icon, tip in (
                    ("jobs", "layout-grid", "Jobs"),
                    ("render", "box", "Render"),
                    ("character", "user", "Character Studio"),
                    ("statue", "layers", "Statue Stages"),
                    ("editor", "pencil", "Settings and Brush"),
                    ("images", "image", "Images"),
                    ("library", "library", "Library"),
                    ("recipes", "copy", "Recipes"),
                    ("settings", "settings", "Settings"),
                    ("help", "help-circle", "How to Use")):
                btn = QtWidgets.QToolButton()
                btn.setIcon(load_icon(icon))
                btn.setIconSize(QtCore.QSize(24, 24))
                btn.setToolTip(tip)
                btn.clicked.connect(
                    lambda _checked=False, n=name: self._open_window(n))
                rail.addWidget(btn)
            rail.addStretch(1)
            outer.addWidget(rail_widget)

            # Main area: draft row, bento grid, detail strip.
            main = QtWidgets.QVBoxLayout()
            main.setContentsMargins(8, 8, 8, 8)
            main.setSpacing(8)
            top = QtWidgets.QHBoxLayout()
            title = QtWidgets.QLabel("Jobs")
            title.setObjectName("heading")
            top.addWidget(title)
            self._words = QtWidgets.QLineEdit()
            self._words.setPlaceholderText("Describe what to make")
            self._words.returnPressed.connect(self._draft_job)
            top.addWidget(self._words, 1)
            draft_btn = QtWidgets.QPushButton("Draft it")
            draft_btn.setObjectName("primary")
            draft_btn.clicked.connect(self._draft_job)
            top.addWidget(draft_btn)
            self._example_combo = QtWidgets.QComboBox()
            self._example_combo.setSizeAdjustPolicy(
                QtWidgets.QComboBox.AdjustToContentsOnFirstShow)
            top.addWidget(self._example_combo)
            example_btn = QtWidgets.QPushButton("From example")
            example_btn.clicked.connect(self._job_from_example)
            top.addWidget(example_btn)
            main.addLayout(top)

            # First-run panel: shown when there are no jobs yet.
            self._first_run = QtWidgets.QFrame()
            self._first_run.setObjectName("card")
            first_layout = QtWidgets.QVBoxLayout(self._first_run)
            first_layout.setContentsMargins(16, 16, 16, 16)
            welcome = QtWidgets.QLabel("Welcome to SKULLPT")
            welcome.setObjectName("heading")
            first_layout.addWidget(welcome)
            first_layout.addWidget(QtWidgets.QLabel(
                "SKULLPT turns plain descriptions into 3D assets. "
                "Start here:"))
            try_btn = QtWidgets.QPushButton("Try an example")
            try_btn.setObjectName("primary")
            try_btn.clicked.connect(self._try_example)
            first_layout.addWidget(try_btn)
            first_layout.addWidget(QtWidgets.QLabel(
                "Or type 'make a wooden shop panel' in the chat on the right."))
            how_btn = QtWidgets.QPushButton("How to Use")
            how_btn.setObjectName("ghost")
            how_btn.clicked.connect(lambda: self._open_window("help"))
            first_layout.addWidget(how_btn)
            main.addWidget(self._first_run)

            # Bento grid: job cards plus the engine, renders, and
            # could-not-read tiles.
            self._scroll = QtWidgets.QScrollArea()
            self._scroll.setWidgetResizable(True)
            self._grid_holder = QtWidgets.QWidget()
            self._grid = QtWidgets.QGridLayout(self._grid_holder)
            self._grid.setSpacing(8)
            self._scroll.setWidget(self._grid_holder)
            main.addWidget(self._scroll, 1)
            self._build_tiles()
            main.addLayout(self._build_detail_strip())
            # The chat takes a third of the width (v1.14, A13), not a
            # quarter: at 1366 px the input is 352 px wide, and the
            # full chat hint (317 px) fits instead of clipping.
            outer.addLayout(main, 2)

            # Chat panel.
            outer.addLayout(self._build_chat(), 1)

            self._build_menus()
            self._build_status_bar()

        def _build_tiles(self) -> None:
            from .qtwindows import JobCard  # noqa: F401  (kept for clarity)

            self._engine_tile = QtWidgets.QFrame()
            self._engine_tile.setObjectName("card")
            tile_layout = QtWidgets.QVBoxLayout(self._engine_tile)
            tile_layout.setContentsMargins(10, 8, 10, 8)
            tile_layout.addWidget(QtWidgets.QLabel("Engines"))
            self._engine_tile_text = QtWidgets.QLabel()
            self._engine_tile_text.setObjectName("muted")
            self._engine_tile_text.setWordWrap(True)
            # Pinned to the top (v1.14, A2): the tile stretches to
            # the grid row's height, and a centred label with no
            # stretch below it used to drift out of sight.
            self._engine_tile_text.setAlignment(
                QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
            tile_layout.addWidget(self._engine_tile_text)
            settings_btn = QtWidgets.QPushButton("Open Settings")
            settings_btn.clicked.connect(lambda: self._open_window("settings"))
            tile_layout.addWidget(settings_btn)
            tile_layout.addStretch(1)

            self._renders_tile = QtWidgets.QFrame()
            self._renders_tile.setObjectName("card")
            renders_layout = QtWidgets.QVBoxLayout(self._renders_tile)
            renders_layout.setContentsMargins(10, 8, 10, 8)
            renders_layout.addWidget(QtWidgets.QLabel("Latest render"))
            self._renders_tile_image = QtWidgets.QLabel("No renders yet.")
            self._renders_tile_image.setObjectName("muted")
            # Packed to the top (v1.16, D9), like the Engines tile
            # (A2): the tile stretches to the grid row's height, and
            # without the stretch below, the empty state's lines
            # spread across the full height and read as broken.
            self._renders_tile_image.setAlignment(
                QtCore.Qt.AlignHCenter | QtCore.Qt.AlignTop)
            renders_layout.addWidget(self._renders_tile_image)
            self._renders_tile_text = QtWidgets.QLabel(
                "Build a job to see its renders here.")
            self._renders_tile_text.setObjectName("muted")
            self._renders_tile_text.setWordWrap(True)
            renders_layout.addWidget(self._renders_tile_text)
            renders_layout.addStretch(1)

            self._skipped_tile = QtWidgets.QFrame()
            self._skipped_tile.setObjectName("card")
            skipped_layout = QtWidgets.QVBoxLayout(self._skipped_tile)
            skipped_layout.setContentsMargins(10, 8, 10, 8)
            skipped_layout.addWidget(QtWidgets.QLabel("Could not read"))
            self._skipped_tile_text = QtWidgets.QLabel()
            self._skipped_tile_text.setObjectName("muted")
            self._skipped_tile_text.setWordWrap(True)
            self._skipped_tile_text.setAlignment(
                QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
            skipped_layout.addWidget(self._skipped_tile_text)
            skipped_layout.addStretch(1)

        def _build_detail_strip(self) -> QtWidgets.QLayout:
            from .qtwindows import StagePill

            strip = QtWidgets.QFrame()
            strip.setObjectName("card")
            layout = QtWidgets.QVBoxLayout(strip)
            layout.setContentsMargins(10, 8, 10, 8)
            layout.setSpacing(4)
            top = QtWidgets.QHBoxLayout()
            self._detail_pill = StagePill("draft")
            top.addWidget(self._detail_pill)
            self._job_title = QtWidgets.QLabel("No job selected")
            self._job_title.setStyleSheet("font-weight: 600;")
            self._job_title.setWordWrap(True)
            top.addWidget(self._job_title, 1)
            layout.addLayout(top)
            self._job_summary = QtWidgets.QLabel(
                "Pick a job card above, or draft a new job.")
            self._job_summary.setObjectName("muted")
            self._job_summary.setWordWrap(True)
            # No height cap (v1.14, A14): the strip shows the whole
            # plain summary - the card summary is bounded by
            # construction, so this cannot grow without limit.
            layout.addWidget(self._job_summary)
            self._verdict = QtWidgets.QLabel("")
            self._verdict.setWordWrap(True)
            layout.addWidget(self._verdict)
            btn_row = QtWidgets.QHBoxLayout()
            self._approve_btn = QtWidgets.QPushButton("Approve")
            self._approve_btn.setObjectName("primary")
            self._approve_btn.clicked.connect(lambda: self._do_action("approve"))
            self._build_btn = QtWidgets.QPushButton("Build")
            self._build_btn.clicked.connect(lambda: self._do_action("build"))
            self._file_btn = QtWidgets.QPushButton("File into Library")
            self._file_btn.clicked.connect(lambda: self._do_action("file"))
            self._retry_btn = QtWidgets.QPushButton("Retry")
            self._retry_btn.clicked.connect(lambda: self._do_action("retry"))
            self._report_btn = QtWidgets.QPushButton("Build report")
            self._report_btn.clicked.connect(self._show_build_report)
            self._details_btn = QtWidgets.QPushButton("Details")
            self._details_btn.setToolTip(
                "Read the full description, with every part and number.")
            self._details_btn.clicked.connect(self._show_description)
            btn_row.addWidget(self._approve_btn)
            btn_row.addWidget(self._build_btn)
            btn_row.addWidget(self._file_btn)
            btn_row.addWidget(self._retry_btn)
            btn_row.addWidget(self._report_btn)
            btn_row.addWidget(self._details_btn)
            btn_row.addStretch(1)
            self._duplicate_btn = QtWidgets.QPushButton("Duplicate")
            self._duplicate_btn.clicked.connect(self._duplicate_job)
            self._rename_btn = QtWidgets.QPushButton("Rename")
            self._rename_btn.clicked.connect(self._rename_job)
            self._delete_btn = QtWidgets.QPushButton("Delete")
            self._delete_btn.clicked.connect(self._delete_job)
            btn_row.addWidget(self._duplicate_btn)
            btn_row.addWidget(self._rename_btn)
            btn_row.addWidget(self._delete_btn)
            layout.addLayout(btn_row)
            holder = QtWidgets.QVBoxLayout()
            holder.addWidget(strip)
            return holder

        def _build_chat(self) -> QtWidgets.QLayout:
            layout = QtWidgets.QVBoxLayout()
            layout.setContentsMargins(8, 8, 8, 8)
            layout.setSpacing(8)
            layout.addWidget(QtWidgets.QLabel("Chat"))
            self._chat_log = QtWidgets.QTextEdit()
            self._chat_log.setReadOnly(True)
            layout.addWidget(self._chat_log, 1)
            self._action_row = QtWidgets.QHBoxLayout()
            layout.addLayout(self._action_row)
            row = QtWidgets.QHBoxLayout()
            self._chat_input = QtWidgets.QLineEdit()
            # Short enough to show whole at 1366 px (v1.14, A13):
            # the "..." forms did not fit once the frame and text
            # margins were counted, and "status" was cut to "st...".
            self._chat_input.setPlaceholderText(
                "make / picture of / approve / build / file / status")
            self._chat_input.returnPressed.connect(self._send_chat)
            row.addWidget(self._chat_input, 1)
            send_btn = QtWidgets.QPushButton("Send")
            send_btn.clicked.connect(self._send_chat)
            row.addWidget(send_btn)
            layout.addLayout(row)
            return layout

        def _build_menus(self) -> None:
            menu_bar = self.menuBar()
            file_menu = menu_bar.addMenu("File")
            file_menu.addAction("Open workspace...",
                                self._switch_workspace)
            file_menu.addAction("Back up workspace...",
                                self._backup_workspace)
            file_menu.addAction("Setup check...",
                                lambda: self._open_window("setup"))
            file_menu.addSeparator()
            quit_action = QtGui.QAction("Quit", self)
            quit_action.setShortcut(QtGui.QKeySequence.Quit)
            quit_action.triggered.connect(self.close)
            file_menu.addAction(quit_action)

            jobs_menu = menu_bar.addMenu("Jobs")
            jobs_menu.addAction("New job",
                                lambda: self._words.setFocus())
            jobs_menu.addAction("Mesh from photo", self._mesh_from_photo)
            jobs_menu.addAction("Open an asset", self._open_asset)
            jobs_menu.addAction("Unreal package", self._unreal_package)
            # The demo, from the Bench (v1.15, A35): the fastest way
            # for a new user to see the app work end to end. It used
            # to exist only on the command line.
            jobs_menu.addAction("Run the demo", self._run_demo)
            jobs_menu.addSeparator()
            jobs_menu.addAction("Duplicate job", self._duplicate_job)
            jobs_menu.addAction("Rename job", self._rename_job)
            jobs_menu.addAction("Delete job", self._delete_job)

            # Real menus (v1.15, A34, U38): the window openers live
            # in a Windows menu instead of sitting in the menu bar
            # as buttons mixed in with the menus.
            windows_menu = menu_bar.addMenu("Windows")
            for name, label in (
                    ("jobs", "Jobs"), ("render", "Render"),
                    ("character", "Character Studio"),
                    ("statue", "Statue Stages"),
                    ("editor", "Settings and Brush"),
                    ("images", "Images"), ("library", "Library"),
                    ("recipes", "Recipes"), ("addons", "Blender Add-ons"),
                    ("settings", "Settings")):
                windows_menu.addAction(
                    label, lambda _c=False, n=name: self._open_window(n))

            help_menu = menu_bar.addMenu("Help")
            help_menu.addAction("How to Use",
                                lambda: self._open_window("help"))
            help_menu.addAction("Debug report", self._show_debug_report)
            help_menu.addAction("Check for updates...",
                                self._check_for_updates)
            help_menu.addAction("About SKULLPT", self._show_about)

        def _build_status_bar(self) -> None:
            bar = self.statusBar()
            self._engines_label = _ElidedLabel(str(self.workspace))
            bar.addWidget(self._engines_label, 1)
            self._run_label = QtWidgets.QLabel("Idle")
            bar.addPermanentWidget(self._run_label)
            self._run_progress = QtWidgets.QProgressBar()
            self._run_progress.setFixedWidth(160)
            self._run_progress.setVisible(False)
            bar.addPermanentWidget(self._run_progress)
            self._cancel_btn = QtWidgets.QPushButton("Cancel")
            self._cancel_btn.setVisible(False)
            self._cancel_btn.clicked.connect(self._cancel_current_run)
            bar.addPermanentWidget(self._cancel_btn)
            self._ram_label = QtWidgets.QLabel("RAM free: -")
            bar.addPermanentWidget(self._ram_label)

        def _maybe_show_setup(self) -> None:
            """First-run setup check (v1.8, S4): when something
            required is missing, open the Setup window once. The
            user dismissing it lasts until the next launch. A check
            that cannot run must never break the launch."""
            if getattr(self, "_setup_dismissed", False):
                return
            try:
                missing = bench_mod.missing_setup_items(self.workspace)
            except Exception:
                return
            if missing:
                self._open_window("setup")

        # -- windows ----------------------------------------------------
        def _open_window(self, name: str) -> None:
            from .qtwindows import (AddonsWindow, CharacterWindow, HelpWindow,
                                    ImagesWindow, LibraryWindow, RecipesWindow,
                                    SettingsWindow, SetupWindow, show_window)

            if name == "jobs":
                self.show()
                self.raise_()
                self.activateWindow()
                return
            window = self._child_windows.get(name)
            if window is None:
                if name == "render":
                    window = self._render_window
                elif name == "character":
                    window = CharacterWindow(self, self.workspace)
                elif name == "statue":
                    from .qtstatue import StatueStagesWindow

                    window = StatueStagesWindow(self, self.workspace)
                elif name == "editor":
                    from .qteditor import SceneEditorWindow

                    window = SceneEditorWindow(self, self.workspace)
                elif name == "images":
                    window = ImagesWindow(self, self.workspace)
                elif name == "library":
                    window = LibraryWindow(self, self.workspace)
                elif name == "recipes":
                    window = RecipesWindow(self, self.workspace)
                elif name == "addons":
                    window = AddonsWindow(self, self.workspace)
                elif name == "settings":
                    window = SettingsWindow(self, self.workspace)
                elif name == "setup":
                    window = SetupWindow(self, self.workspace)
                elif name == "help":
                    window = HelpWindow(self)
                else:
                    return
                self._child_windows[name] = window
            if name in ("render", "character", "statue", "editor"):
                window.set_job(self._selected)
            else:
                refresh = getattr(window, "refresh", None)
                if callable(refresh):
                    refresh()
            show_window(window)
            window.raise_()
            window.activateWindow()

        def closeEvent(self, event) -> None:  # noqa: N802 - Qt naming
            from .qtwindows import save_geometry

            save_geometry(self, "JobsWindow")
            for window in list(self._child_windows.values()):
                window.close()
            super().closeEvent(event)

        # -- state ------------------------------------------------------
        def refresh(self) -> None:
            """Public refresh (child windows call this after a change)."""
            self._refresh()

        def select_job(self, name: str | None) -> None:
            """Select a job (or clear the selection with None)."""
            self._selected = name
            self._refresh()

        def _refresh(self) -> None:
            try:
                state = bench_mod.workspace_state(self.workspace)
            except Exception as exc:
                self.statusBar().showMessage(
                    f"could not read workspace: {exc}")
                return
            engines = state["engines"]
            # Ollama + Groq join the quick view (v1.15, A22): the
            # status bar shows everything Settings shows, in the
            # same order. The label elides cleanly when the text
            # outgrows the bar (v1.15, A23).
            self._engines_label.setText(
                "Blender: " + ("ready" if engines["blender"] else "MISSING")
                + "   Image engine: "
                + ("ready" if engines["image_engine"] else "MISSING")
                + "   Image model: "
                + ("ready" if engines["image_model"] else "MISSING")
                + "   Gemini key: "
                + ("set" if engines["gemini_key"] else "not set")
                + "   Groq key: "
                + ("set" if engines.get("groq_key") else "not set")
                + "   Ollama: "
                + ("ready" if engines.get("ollama") else "not ready")
                + "   HF token: "
                + ("set" if engines.get("hf_token") else "not set")
                + "   Character Studio: "
                + ("ready" if engines.get("character_studio") else "not installed"))
            free = governor.free_ram_mb()
            floor = governor.adaptive_min_free_mb()
            self._ram_label.setText(
                f"RAM free: {free} MB (needs {floor} MB free)"
                if free is not None else "RAM free: unknown")
            self._example_combo.blockSignals(True)
            self._example_combo.clear()
            self._example_combo.addItems(state["examples"])
            # Nothing selected by default (v1.15, A24, U6): the combo
            # used to show the first example on launch, which read
            # as if the user had picked it.
            self._example_combo.setCurrentIndex(-1)
            self._example_combo.blockSignals(False)
            jobs = state["jobs"]
            if self._selected and self._selected not in {j["name"] for j in jobs}:
                self._selected = None
            # No auto-select (U6): the selection stays empty until the
            # user picks a job card.
            self._sync_cards(state)
            self._refresh_detail(jobs)
            self._refresh_chat_log()
            if self._render_window.job_name != self._selected:
                self._render_window.set_job(self._selected)
            elif self._render_window.isVisible():
                self._render_window.refresh()

        def _sync_cards(self, state: dict) -> None:
            """Incremental refresh (T17): cards are updated in place
            by job name, so widget identity survives a refresh."""
            from .qtwindows import JobCard

            jobs = state["jobs"]
            names = {j["name"] for j in jobs}
            for name in [n for n in self._cards if n not in names]:
                card = self._cards.pop(name)
                self._grid.removeWidget(card)
                card.hide()
                card.deleteLater()
            for job in jobs:
                card = self._cards.get(job["name"])
                if card is None:
                    card = JobCard(job)
                    card.cardClicked.connect(self._on_card_clicked)
                    card.gateClicked.connect(self._on_gate_clicked)
                    self._cards[job["name"]] = card
                else:
                    card.update_job(job)
                card.set_selected(job["name"] == self._selected)
            # Reflow the grid (same widgets, new positions).
            for card in self._cards.values():
                self._grid.removeWidget(card)
            for tile in (self._engine_tile, self._renders_tile,
                         self._skipped_tile):
                self._grid.removeWidget(tile)
            row = col = 0
            for job in jobs:
                self._grid.addWidget(self._cards[job["name"]], row, col)
                col += 1
                if col >= 3:
                    col = 0
                    row += 1
            self._update_tiles(state, row, col)
            has_jobs = bool(jobs)
            self._first_run.setVisible(not has_jobs)
            self._scroll.setVisible(has_jobs)

        def _update_tiles(self, state: dict, row: int, col: int) -> None:
            engines = state["engines"]
            # All eight, in the status bar's order (v1.16, D7):
            # the tile is the "is everything set up?" glance, and
            # it used to omit Ollama and the Groq key - the two a
            # new user is most likely to still need.
            bits = [
                "Blender " + ("ready" if engines["blender"] else "missing"),
                "Image engine "
                + ("ready" if engines["image_engine"] else "missing"),
                "Image model "
                + ("ready" if engines["image_model"] else "missing"),
                "Gemini key "
                + ("set" if engines["gemini_key"] else "not set"),
                "Groq key "
                + ("set" if engines.get("groq_key") else "not set"),
                "Ollama "
                + ("ready" if engines.get("ollama") else "not ready"),
                "HF token "
                + ("set" if engines.get("hf_token") else "not set"),
                "Character Studio "
                + ("ready" if engines.get("character_studio")
                   else "not installed"),
            ]
            self._engine_tile_text.setText("\n".join(bits))
            latest = None
            for job in reversed(state["jobs"]):
                if job.get("renders"):
                    latest = job
                    break
            if latest is not None:
                path = (self.workspace / "jobs" / latest["name"] / "output"
                        / latest["renders"][0])
                pixmap = QtGui.QPixmap(str(path))
                if not pixmap.isNull():
                    self._renders_tile_image.setPixmap(pixmap.scaled(
                        160, 120, QtCore.Qt.KeepAspectRatio,
                        QtCore.Qt.SmoothTransformation))
                    self._renders_tile_image.setText("")
                self._renders_tile_text.setText(
                    f"From {latest['name']}. Open Render to see the scene.")
            else:
                self._renders_tile_image.setPixmap(QtGui.QPixmap())
                self._renders_tile_image.setText("No renders yet.")
                self._renders_tile_text.setText(
                    "Build a job to see its renders here.")
            skipped = state.get("skipped", [])
            if skipped:
                self._skipped_tile_text.setText("\n".join(
                    f"{entry['where']} / {entry['name']}: {entry['reason']}"
                    for entry in skipped))
            # Tiles go after the cards in the grid flow.
            for tile in (self._engine_tile, self._renders_tile):
                self._grid.addWidget(tile, row, col)
                col += 1
                if col >= 3:
                    col = 0
                    row += 1
            if skipped:
                self._grid.addWidget(self._skipped_tile, row, col)
                self._skipped_tile.setVisible(True)
            else:
                self._skipped_tile.setVisible(False)

        def _refresh_detail(self, jobs: list[dict]) -> None:
            job = next((j for j in jobs if j["name"] == self._selected), None)
            if job is None:
                self._detail_pill.setVisible(False)
                self._job_title.setText("No job selected")
                self._job_summary.setText(
                    "Pick a job card above, or draft a new job.")
                self._verdict.setText("")
                self._approve_btn.setEnabled(False)
                self._build_btn.setEnabled(False)
                self._file_btn.setEnabled(False)
                self._retry_btn.setEnabled(False)
                self._report_btn.setEnabled(False)
                self._details_btn.setEnabled(False)
                self._duplicate_btn.setEnabled(False)
                self._rename_btn.setEnabled(False)
                self._delete_btn.setEnabled(False)
                return
            self._detail_pill.setVisible(True)
            self._detail_pill.set_state(job["state"])
            self._job_title.setText(job["title"])
            # The plain summary, whole (v1.14, A3/A14): no mid-word
            # cut. The full description is one click away (Details),
            # and hovering shows the description's own summary.
            summary = (job.get("card_summary")
                       or job.get("summary") or "")
            self._job_summary.setText(summary)
            self._job_summary.setToolTip(job.get("desc_summary") or summary)
            self._approve_btn.setEnabled(job["state"] == "awaiting_approval")
            self._build_btn.setEnabled(job["state"] == "approved")
            self._file_btn.setEnabled(job["state"] == "awaiting_review")
            self._retry_btn.setEnabled(job["state"] == "failed")
            self._report_btn.setEnabled(job.get("report") is not None)
            self._details_btn.setEnabled(True)
            self._duplicate_btn.setEnabled(True)
            self._rename_btn.setEnabled(job["state"] not in ("building", "checking"))
            self._delete_btn.setEnabled(job["state"] not in ("building", "checking"))
            report = job.get("report")
            if report:
                verdict = ("build passed" if report.get("ok") else "build failed")
                problems = "; ".join(report.get("problems", [])[:3])
                self._verdict.setText(
                    verdict + (f" - {problems}" if problems else ""))
            else:
                self._verdict.setText("")

        def _refresh_chat_log(self) -> None:
            history = bench_mod.chat_history(self.workspace)
            lines = []
            for entry in history[-40:]:
                who = "You" if entry.get("role") == "user" else "Bench"
                lines.append(f"{who}: {entry.get('text', '')}")
            self._chat_log.setPlainText("\n\n".join(lines))
            self._chat_log.verticalScrollBar().setValue(
                self._chat_log.verticalScrollBar().maximum())

        def _recover_stale(self) -> None:
            recovered = bench_mod.recover_stale(self.workspace)
            if recovered:
                self._log("Bench", "Recovered jobs left by a crash: "
                                   + ", ".join(recovered)
                                   + ". They are approved again.")

        # -- interactions ------------------------------------------------
        def _on_card_clicked(self, name: str) -> None:
            self.select_job(name)

        def _on_gate_clicked(self, name: str, action: str) -> None:
            self._selected = name
            if action == "open":
                self._refresh()
                self._open_window("render")
                return
            self._do_action(action, {"job": name})

        def _log(self, who: str, text: str) -> None:
            with self._chat_lock:
                history = bench_mod.chat_history(self.workspace)
                history.append({"role": "user" if who == "You" else "bot",
                                "text": text})
                del history[:-60]
                bench_mod.save_chat_history(self.workspace)
            self._refresh_chat_log()

        def do_action(self, action: str, payload: dict | None = None) -> dict | None:
            """Run one Bench action and refresh. Returns the result
            dict, or None when the action failed (the failure is
            logged in the chat)."""
            job_name = (payload or {}).get("job") or self._selected
            if not job_name and action in ("approve", "build", "file", "retry",
                                           "delete", "rename", "duplicate",
                                           "edit-part", "edit-character",
                                           "unreal-package"):
                self._log("Bench", "No job selected.")
                return None
            try:
                result = bench_mod.act(self.workspace, action,
                                       {"job": job_name, **(payload or {})})
            except Exception as exc:
                self._log("Bench", str(exc))
                return None
            run_id = result.get("run")
            if run_id:
                self._pending_runs[run_id] = f"{action} {job_name or ''}".strip()
                self._log("Bench", f"{action} started"
                                   + (f" for {job_name}" if job_name else "")
                                   + " - I will report back when it finishes.")
            elif result.get("detail"):
                self._log("Bench", result["detail"])
            if result.get("job"):
                self._selected = result["job"]
            self._refresh()
            return result

        def _do_action(self, action: str, payload: dict | None = None) -> dict | None:
            return self.do_action(action, payload)

        def start_reroll(self, batch_dir) -> None:
            """Roll another round into a batch (called by the Images
            window). Runs in the background like every long job."""
            try:
                result = bench_mod.act(self.workspace, "reroll",
                                       {"batch": Path(batch_dir).name})
            except Exception as exc:
                self._log("Bench", str(exc))
                return
            if result.get("run"):
                self._pending_runs[result["run"]] = (
                    f"reroll {Path(batch_dir).name}")
                self._log("Bench", "Rolling another round.")

        def start_vary(self, batch_dir, filename: str) -> None:
            """Make variations of a kept candidate (called by the
            Images window). Runs in the background like every long job."""
            try:
                result = bench_mod.act(self.workspace, "vary",
                                       {"batch": Path(batch_dir).name,
                                        "file": filename})
            except Exception as exc:
                self._log("Bench", str(exc))
                return
            if result.get("run"):
                self._pending_runs[result["run"]] = f"vary {filename}"
                self._log("Bench", f"Making variations of {filename}.")

        # -- workspace switching, backup, updates (v1.6, T29) -----------
        def _switch_workspace(self) -> None:
            """Switch to another workspace folder right now (the
            Settings chooser only sets the default for next launch)."""
            active = [r for r in bench_mod._runs()
                      if r["id"] in self._pending_runs
                      and r["status"] in ("running", "queued")]
            if active:
                QtWidgets.QMessageBox.warning(
                    self, "A run is going",
                    "Wait for the running job to finish before switching "
                    "workspaces.")
                return
            folder = QtWidgets.QFileDialog.getExistingDirectory(
                self, "Open workspace", str(self.workspace))
            if not folder:
                return
            new_ws = Path(folder)
            (new_ws / "jobs").mkdir(parents=True, exist_ok=True)
            (new_ws / "library").mkdir(parents=True, exist_ok=True)
            for window in list(self._child_windows.values()):
                window.close()
            self._child_windows.clear()
            from .qtwindows import RenderWindow

            self._render_window = RenderWindow(self, new_ws)
            self.workspace = new_ws
            self._selected = None
            self._pending_runs.clear()
            self._current_run_id = None
            QtCore.QSettings("BrokeNBored", "SKULLPT").setValue(
                "workspace", str(new_ws))
            self._refresh()
            self._log("Bench", f"Workspace: {new_ws}")

        def _backup_workspace(self) -> None:
            default = str(self.workspace.parent
                          / f"{self.workspace.name}-backup.zip")
            dest, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Back up workspace", default, "Zip files (*.zip)")
            if not dest:
                return
            # The zip runs in the background (v1.10, N33): a big
            # workspace takes a while, and the window must not freeze.
            # The run poller reports it when it lands, like any run.
            def do_backup(cancel, report):
                report(None, "Backing up the workspace")
                return bench_mod.act(self.workspace, "backup",
                                     {"dest": dest})

            run_id = bench_mod._start_run("backup", "workspace backup",
                                          do_backup)
            self._pending_runs[run_id] = "backup"
            self._log("Bench", "Backing up the workspace - running in the "
                               "background.")

        # -------------------------------------------------- ask-first updates
        # (v1.15): a silent check on launch, an ask-first popup when
        # an update exists, a checksum-verified pull, and an
        # ask-first restart. The check and the download run off the
        # UI thread; every decision is the user's.

        def _maybe_check_update_silent(self) -> None:
            """The silent launch check (v1.15): runs once, shortly
            after the window opens. Up to date, or the check fails:
            nothing happens, no popup, no noise."""
            if getattr(self, "_update_check_done", False):
                return
            self._update_check_done = True
            self._start_update_check(silent=True)

        def _check_for_updates(self) -> None:
            """Help, then Check for updates (v1.15): the same flow
            by hand. Up to date, or the check fails, it says so;
            an update exists, it offers the pull."""
            self._start_update_check(silent=False)

        def _start_update_check(self, silent: bool) -> None:
            from . import __version__, update as update_mod
            from .qtwindows import _BackgroundCall

            self._update_check_silent = silent
            if not silent:
                self._update_progress = QtWidgets.QProgressDialog(
                    "Checking for updates...", "", 0, 0, self)
                self._update_progress.setWindowTitle("Checking for updates")
                self._update_progress.setWindowModality(
                    QtCore.Qt.WindowModal)
                self._update_progress.show()
            call = _BackgroundCall(
                lambda: update_mod.check_for_update(__version__))
            call.finished.connect(self._on_update_check_result)
            self._update_check_call = call
            call.start()

        def _on_update_check_result(self, result) -> None:
            from . import __version__

            if getattr(self, "_update_progress", None) is not None:
                self._update_progress.close()
                self._update_progress = None
            silent = getattr(self, "_update_check_silent", True)
            if isinstance(result, Exception):
                if not silent:
                    # Plain words only (v1.17, E4): the raw error
                    # text stays out of the dialog.
                    QtWidgets.QMessageBox.warning(
                        self, "Could not check for updates",
                        "could not reach GitHub - check your "
                        "connection and try again")
                return
            if result.get("error"):
                if not silent:
                    QtWidgets.QMessageBox.warning(
                        self, "Could not check for updates",
                        result["error"])
                return
            if not result.get("update_available"):
                if not silent:
                    QtWidgets.QMessageBox.information(
                        self, "No update",
                        f"You are on the latest release "
                        f"(v{result.get('current', __version__)}).")
                return
            self._offer_update(result)

        def _offer_update(self, result: dict) -> None:
            """The ask-first popup (v1.15): nothing downloads until
            the user says yes. No dismisses for this launch - it
            asks again next launch, with no skip-version state."""
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle("A newer SKULLPT is out")
            box.setText(
                f"SKULLPT v{result['latest']} is out. You are on "
                f"v{result['current']}. Update now?")
            box.setInformativeText(
                "The download is checked against the release checksum "
                "before anything is installed.")
            update_btn = box.addButton(
                "Update now", QtWidgets.QMessageBox.AcceptRole)
            box.addButton("Open release page",
                          QtWidgets.QMessageBox.ActionRole)
            box.addButton("Not now", QtWidgets.QMessageBox.RejectRole)
            box.setDefaultButton(update_btn)
            box.exec()
            clicked = box.clickedButton()
            if clicked is update_btn:
                self._start_update_pull(result)
            elif clicked is not None and clicked.text() == "Open release page":
                QtGui.QDesktopServices.openUrl(
                    QtCore.QUrl(result["url"]))

        def _start_update_pull(self, result: dict) -> None:
            """Download the release zip + sidecar and verify the
            checksum (v1.15). A mismatch, or a release with no
            checksum, installs nothing."""
            from . import updater as updater_mod
            from .qtwindows import _BackgroundCall

            self._update_progress = QtWidgets.QProgressDialog(
                f"Downloading SKULLPT v{result['latest']}...",
                "", 0, 0, self)
            self._update_progress.setWindowTitle("Updating SKULLPT")
            self._update_progress.setWindowModality(QtCore.Qt.WindowModal)
            self._update_progress.show()
            call = _BackgroundCall(
                lambda: updater_mod.download_and_stage(
                    result, updater_mod.install_dir(),
                    workspace=self.workspace))
            call.finished.connect(self._on_update_staged)
            self._update_pull_call = call
            call.start()

        def _on_update_staged(self, result) -> None:
            if getattr(self, "_update_progress", None) is not None:
                self._update_progress.close()
                self._update_progress = None
            if isinstance(result, Exception):
                QtWidgets.QMessageBox.warning(
                    self, "The update was not installed", str(result))
                self._log("Bench", f"Update not installed: {result}")
                return
            self._ask_restart(result["version"])

        def _ask_restart(self, version: str) -> None:
            """The ask-first restart (v1.15): the verified update is
            staged. Yes restarts with the update applied; No leaves
            it waiting, and it applies the next time SKULLPT
            starts (re-verified first)."""
            answer = QtWidgets.QMessageBox.question(
                self, "Update ready",
                f"SKULLPT v{version} is downloaded and verified. "
                "Restart now to complete the update?",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.Yes)
            if answer == QtWidgets.QMessageBox.Yes:
                self._restart_with_update()
                return
            self._log("Bench", f"SKULLPT v{version} is downloaded and "
                               "waiting. It will apply the next time "
                               "SKULLPT starts.")
            QtWidgets.QMessageBox.information(
                self, "Update waiting",
                f"SKULLPT v{version} is downloaded and waiting. It "
                "will apply the next time SKULLPT starts.")

        def _restart_with_update(self) -> None:
            """Hand off to the updater and quit (v1.15): the updater
            waits for this process to exit, swaps the staged code
            in, and relaunches the Bench."""
            from . import updater as updater_mod

            updater_mod.spawn_updater(updater_mod.install_dir(),
                                      os.getpid(), self.workspace)
            QtWidgets.QApplication.instance().quit()

        def _announce_update_outcome(self) -> None:
            """Tell the user what the last update did (v1.15): the
            new version says plainly that it updated, and a failed
            swap says so too, with the reason. A staged update that
            failed re-verification at startup is reported here."""
            from . import updater as updater_mod

            updated, failed = updater_mod.consume_update_marker(
                updater_mod.install_dir())
            pending_error = getattr(self, "_pending_update_error", None)
            if updated:
                self._log("Bench", f"Updated to v{updated}.")
                QtWidgets.QMessageBox.information(
                    self, "Updated", f"Updated to v{updated}.")
            if failed:
                self._log("Bench", f"Update failed: {failed}")
                QtWidgets.QMessageBox.warning(
                    self, "The update did not apply", failed)
            if pending_error:
                self._pending_update_error = None
                self._log("Bench", f"Waiting update dropped: {pending_error}")
                QtWidgets.QMessageBox.warning(
                    self, "The waiting update was dropped", pending_error)

        def _cancel_current_run(self) -> None:
            if self._current_run_id is not None:
                bench_mod.cancel_run(self._current_run_id)

        def _poll_runs(self) -> None:
            from .qtwindows import Toast

            # A queued run is still active (T24): it waits its turn,
            # it has not finished. A cancelling run is still active
            # too (v1.9, N8): its subprocess is being killed, and it
            # must not be popped as finished before the kill lands.
            # Only done/cancelled/error leave the pending list.
            running = [r for r in bench_mod._runs()
                       if r["status"] in ("running", "queued", "cancelling")
                       and r["id"] in self._pending_runs]
            if running:
                run = running[0]
                self._current_run_id = run["id"]
                if run["status"] == "queued":
                    text = run.get("detail") or "waiting its turn"
                    self._run_label.setText(f"queued: {text}")
                    self._run_progress.setVisible(False)
                    self._cancel_btn.setVisible(True)
                elif run["status"] == "cancelling":
                    self._run_label.setText(f"{run['kind']}: Cancelling...")
                    self._run_progress.setVisible(True)
                    self._run_progress.setRange(0, 0)
                    self._cancel_btn.setVisible(False)
                else:
                    text = run.get("progress_text") or run["label"]
                    self._run_label.setText(f"{run['kind']}: {text}")
                    self._run_progress.setVisible(True)
                    if run.get("progress") is not None:
                        self._run_progress.setRange(0, 100)
                        self._run_progress.setValue(int(run["progress"] * 100))
                    else:
                        self._run_progress.setRange(0, 0)
                    self._cancel_btn.setVisible(True)
            else:
                self._current_run_id = None
                self._run_label.setText("Idle")
                self._run_progress.setVisible(False)
                self._cancel_btn.setVisible(False)
            finished = [r for r in bench_mod._runs()
                        if r["id"] in self._pending_runs
                        and r["status"] not in ("running", "queued", "cancelling")]
            if not finished:
                return
            for run in finished:
                label = self._pending_runs.pop(run["id"])
                if run["status"] == "done":
                    self._on_run_done(run, label)
                    Toast.show_toast(self, f"{label}: done.")
                elif run["status"] == "cancelled":
                    self._log("Bench", f"{label}: cancelled.")
                else:
                    self._log("Bench", f"{label}: failed - {run['detail']}")
            self._refresh()
            for name in ("images", "library", "statue"):
                window = self._child_windows.get(name)
                if window is not None and window.isVisible():
                    window.refresh()

        def _on_run_done(self, run: dict, label: str) -> None:
            result = run.get("result") or {}
            kind = run["kind"]
            if kind == "plan" and result.get("job"):
                self._selected = result["job"]
                self._log("Bench", run["detail"])
            elif kind == "chat":
                self._refresh_chat_log()
                self._show_chat_actions(result.get("actions", []))
                # A chat turn can start a background run of its own
                # (an image round, v1.14 A4): track it, so the poller
                # reports it when it finishes instead of going silent.
                if result.get("run"):
                    self._pending_runs[result["run"]] = (
                        result.get("run_label") or "images")
            elif run["detail"]:
                self._log("Bench", f"{label}: done - {run['detail']}")
            else:
                self._log("Bench", f"{label}: done.")

        def _show_chat_actions(self, actions: list[dict]) -> None:
            while self._action_row.count():
                item = self._action_row.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            for action in actions:
                btn = QtWidgets.QPushButton(action["label"])
                btn.clicked.connect(
                    lambda _checked=False, a=action: self._do_action(
                        a["action"], a["payload"]))
                self._action_row.addWidget(btn)

        def _draft_job(self) -> None:
            """Draft from the top row. The planner call runs in the
            background (T18) - the window never freezes."""
            words = self._words.text().strip()
            if not words:
                return
            self._words.clear()

            def do_plan(cancel, report):
                report(None, "Drafting - asking the planner")
                return bench_mod.act(self.workspace, "plan",
                                     {"words": words, "kind": "scene"},
                                     cancel=cancel)

            run_id = bench_mod._start_run("plan", words[:40], do_plan)
            self._pending_runs[run_id] = f"draft {words[:40]}"
            self._log("Bench", f"Drafting {words!r} - running in the background.")

        def _try_example(self) -> None:
            state = bench_mod.workspace_state(self.workspace)
            examples = state.get("examples", [])
            if not examples:
                self._log("Bench", "No examples found.")
                return
            self._example_combo.setCurrentText(examples[0])
            self._job_from_example()

        def _job_from_example(self) -> None:
            name = self._example_combo.currentText()
            if not name:
                # The list starts blank (v1.15, A24): a press with
                # nothing picked says so instead of doing nothing.
                self._log("Bench", "Pick an example from the list first.")
                return
            result = self.do_action("new-example", {"example": name})
            if result is not None and result.get("job"):
                self._selected = result["job"]
                self._refresh()

        def _send_chat(self) -> None:
            """Send a chat message. The reply runs in the background
            (T18) - planning and open conversation both call out to a
            seat, and the window must not freeze while they answer."""
            text = self._chat_input.text().strip()
            if not text:
                return
            self._chat_input.clear()
            with self._chat_lock:
                history = bench_mod.chat_history(self.workspace)
                history.append({"role": "user", "text": text})
                del history[:-60]
                bench_mod.save_chat_history(self.workspace)
            self._refresh_chat_log()
            selected = self._selected

            def do_chat(cancel, report):
                with self._chat_lock:
                    history = bench_mod.chat_history(self.workspace)
                    result = bench_mod.chat_reply(self.workspace, text,
                                                  selected=selected,
                                                  cancel=cancel)
                    history.append({"role": "bot", "text": result["reply"],
                                    "actions": result.get("actions", [])})
                    del history[:-60]
                    bench_mod.save_chat_history(self.workspace)
                    return result

            run_id = bench_mod._start_run("chat", text[:40], do_chat)
            self._pending_runs[run_id] = f"chat {text[:40]}"

        def _run_demo(self) -> None:
            """Jobs, then Run the demo (v1.15, A35): a shop panel
            built end to end and filed into the Library, the same
            demo the command line runs. The build runs in the
            background; the chat logs when it lands."""
            self._log("Bench", "Running the demo - a shop panel, built "
                               "and filed into the Library.")
            self.do_action("demo", {})

        def _mesh_from_photo(self) -> None:
            # Only what validate_photo accepts (v1.10, N38): offering
            # .webp or .bmp here would pick a file the mesh step then
            # refuses.
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Pick a photo to mesh", "",
                "Photos (*.png *.jpg *.jpeg *.gif)")
            if not path:
                return
            self._do_action("cloud-mesh", {"photo": path})

        def _open_asset(self) -> None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Open an existing asset", "",
                "Assets (*.glb *.blend *.obj *.stl *.fbx)")
            if not path:
                return
            self._do_action("ingest", {"file": path})

        def _unreal_package(self) -> None:
            if not self._selected:
                self._log("Bench", "Select a job first.")
                return
            folder = QtWidgets.QFileDialog.getExistingDirectory(
                self, "Choose a folder for the Unreal package", "")
            if not folder:
                return
            self._do_action("unreal-package",
                            {"job": self._selected, "dest": folder})

        def _duplicate_job(self) -> None:
            if self._selected:
                self._do_action("duplicate", {"job": self._selected})

        def _rename_job(self) -> None:
            if not self._selected:
                return
            name, ok = QtWidgets.QInputDialog.getText(
                self, "Rename job", "New name:", text=self._selected)
            if not ok or not name.strip():
                return
            self._do_action("rename", {"job": self._selected,
                                       "name": name.strip()})

        def _delete_job(self) -> None:
            if not self._selected:
                return
            answer = QtWidgets.QMessageBox.question(
                self, "Delete this job?",
                f"Delete {self._selected}? The job folder and its outputs "
                "go away for good.",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No)
            if answer != QtWidgets.QMessageBox.Yes:
                return
            self._do_action("delete", {"job": self._selected})
            self._selected = None
            self._refresh()

        def _show_build_report(self) -> None:
            from .qtwindows import BuildReportDialog

            if self._selected:
                BuildReportDialog(self.workspace, self._selected,
                                  self).exec()

        def _show_description(self) -> None:
            """The full description, on purpose (v1.14, A3): the card
            shows the plain summary; this is where the numbers live."""
            from .qtwindows import DescriptionDialog

            if self._selected:
                DescriptionDialog(self.workspace, self._selected,
                                  self).exec()

        def _show_debug_report(self) -> None:
            from .qtwindows import DebugReportDialog

            DebugReportDialog(self.workspace, self._selected, self).exec()

        def _show_about(self) -> None:
            from . import __version__

            QtWidgets.QMessageBox.about(
                self, "About SKULLPT",
                f"SKULLPT v{__version__}\nA standalone Linux design and asset shell,\n"
                "by Broke n Bored Studio.")



    def main(workspace: str | Path | None = None) -> int:
        """Open the Bench window. Returns the Qt exit code."""
        if not QT_AVAILABLE:
            print("The Bench window needs PySide6, and it is not installed here.")
            print("Fix: double-click Install SKULLPT in the SKULLPT folder -")
            print("it installs PySide6 into the shell's private .venv.")
            print("(Do not `pip install PySide6` - Mint's Python refuses it.)")
            print(f"(import error was: {QT_ERROR})")
            return 2
        import hashlib

        from .qtdesign import apply_theme

        log_startup("main entered")
        if workspace is None:
            workspace = default_workspace()
        workspace = Path(workspace)
        from . import applog

        applog.setup(workspace)
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
        app = QtWidgets.QApplication([])
        app.setApplicationName("SKULLPT Bench")
        apply_theme(app)
        log_startup("theme applied")

        # Single instance (T13): one Bench per workspace. A second
        # launch hands off to the running one instead of opening a
        # second window over the same jobs. The probe runs BEFORE
        # the pending-update check (v1.15): a second launch must
        # never trigger an update swap underneath the running Bench
        # - the updater only waits for the process that spawned it,
        # so without this order a double-click while the Bench is
        # running would swap the code out from under it.
        server_name = ("SKULLPT-" + hashlib.sha256(
            str(workspace.resolve()).encode()).hexdigest()[:16])
        probe = QtNetwork.QLocalSocket()
        probe.connectToServer(server_name)
        if probe.waitForConnected(500):
            probe.write(b"raise")
            probe.waitForBytesWritten(500)
            return 0
        probe.close()
        # A waiting update applies at startup (v1.15): the user said
        # No to restarting last time, so the staged update applies
        # on this launch instead, before the main window opens. The
        # updater swaps it in and relaunches the Bench; this process
        # exits at once. A staged update that fails re-verification
        # is dropped, and the user is told after the window opens.
        from . import updater as updater_mod

        pending_error = None
        pending_result = updater_mod.handle_pending_at_startup(
            updater_mod.install_dir(), workspace)
        if pending_result == "restarting":
            return 0
        if pending_result is not None:
            pending_error = pending_result
        # A crashed Bench leaves its socket behind; clear it first.
        QtNetwork.QLocalServer.removeServer(server_name)
        server = QtNetwork.QLocalServer()
        server.listen(server_name)

        window = BenchWindow(workspace)
        log_startup("window created")

        def _on_new_connection() -> None:
            conn = server.nextPendingConnection()
            if conn is not None:
                conn.waitForReadyRead(500)
                conn.close()
            window.show()
            window.raise_()
            window.activateWindow()

        server.newConnection.connect(_on_new_connection)
        from .qtwindows import show_window

        show_window(window)
        log_startup("window shown")
        # S4: once the window is up, offer the setup check when
        # something required is missing. Once per launch only.
        QtCore.QTimer.singleShot(500, window._maybe_show_setup)
        # v1.15: report what the last update did (or that a waiting
        # update was dropped), then run the silent update check.
        # The check asks nothing when up to date or when it fails.
        window._pending_update_error = pending_error
        QtCore.QTimer.singleShot(200, window._announce_update_outcome)
        QtCore.QTimer.singleShot(1000, window._maybe_check_update_silent)
        return app.exec()

else:

    def main(workspace: str | Path | None = None) -> int:  # type: ignore[no-redef]
        print("The Bench window needs PySide6, and it is not installed here.")
        print("Fix: double-click Install SKULLPT in the SKULLPT folder -")
        print("it installs PySide6 into the shell's private .venv.")
        print("(Do not `pip install PySide6` - Mint's Python refuses it.)")
        print(f"(import error was: {QT_ERROR})")
        return 2
