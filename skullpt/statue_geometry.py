"""Real surround geometry for statue stages.

The shard and swirl shapes are generated here once, in centimetres.
The Blender exporter embeds these vertices and faces, the native
viewport preview draws the same mesh, and the budget estimate counts
the same faces. That keeps a shard from becoming a box in one place
and a different shape somewhere else.
"""
from __future__ import annotations

import math


def _number(value, default: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(default)


def shard_mesh(min_cm, size_cm, part: dict) -> dict:
    """A faceted, tapered shard with a leaning point.

    ``position_cm`` is the footprint's minimum corner and ``size_cm``
    is its width, depth, and height. The base is an irregular ring,
    the middle ring is smaller and twisted, and the point can lean
    with ``lean_cm: [x, y]``. ``sides`` defaults to six.
    """
    sides = part.get("sides", 6)
    if not isinstance(sides, int) or isinstance(sides, bool) or sides < 3:
        sides = 6
    lean = part.get("lean_cm", [0, 0])
    if not (isinstance(lean, list) and len(lean) == 2):
        lean = [0, 0]
    lean_x = _number(lean[0], 0)
    lean_y = _number(lean[1], 0)
    twist = math.radians(_number(part.get("twist_deg", 18), 18))

    x0, y0, z0 = (float(v) for v in min_cm)
    width, depth, height = (max(0.01, float(v)) for v in size_cm)
    cx, cy = x0 + width / 2, y0 + depth / 2
    verts: list[list[float]] = []
    uvs: list[list[float]] = []

    # A deterministic irregular ring: the same description always
    # builds the same shard, but the facets do not read as a plain
    # cone. The factors stay inside the declared footprint.
    for ring, (scale, z, ox, oy, turn) in enumerate((
            (1.0, z0, 0.0, 0.0, 0.0),
            (0.58, z0 + height * 0.58, lean_x * 0.45, lean_y * 0.45, twist))):
        for i in range(sides):
            angle = -math.pi / 2 + turn + 2 * math.pi * i / sides
            factor = 0.82 + 0.18 * math.cos(i * 2.4 + ring * 0.7)
            verts.append([
                cx + ox + width / 2 * scale * factor * math.cos(angle),
                cy + oy + depth / 2 * scale * factor * math.sin(angle),
                z,
            ])
            uvs.append([i / sides, ring * 0.58])
    apex = len(verts)
    verts.append([cx + lean_x, cy + lean_y, z0 + height])
    uvs.append([0.5, 1.0])

    faces: list[list[int]] = [list(range(sides - 1, -1, -1))]
    for i in range(sides):
        j = (i + 1) % sides
        faces.append([i, j, sides + j, sides + i])
        faces.append([sides + i, sides + j, apex])
    return {"verts_cm": verts, "faces": faces, "uvs": uvs}


def _sub(a, b):
    return tuple(a[i] - b[i] for i in range(3))


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _norm(a):
    length = math.sqrt(sum(v * v for v in a)) or 1.0
    return tuple(v / length for v in a)


def swirl_steps(turns: float) -> int:
    return max(16, int(math.ceil(abs(turns) * 20)))


def swirl_mesh(min_cm, size_cm, part: dict) -> dict:
    """A tapered spiral mass, like sculpted water or energy.

    The footprint comes from ``position_cm`` and ``size_cm``. The
    path starts wide and low, curls inward, rises through the part's
    height, and tapers toward the tip. ``turns`` defaults to 1.5,
    ``radius_cm`` is the starting tube radius, and ``clockwise``
    reverses the curl.
    """
    x0, y0, z0 = (float(v) for v in min_cm)
    width, depth, height = (max(0.01, float(v)) for v in size_cm)
    turns = _number(part.get("turns", 1.5), 1.5)
    if turns <= 0:
        turns = 1.5
    radius = _number(part.get("radius_cm", 4), 4)
    if radius <= 0:
        radius = 4.0
    direction = -1.0 if part.get("clockwise") else 1.0
    cx, cy = x0 + width / 2, y0 + depth / 2
    rx = max(0.01, width / 2 - radius)
    ry = max(0.01, depth / 2 - radius)
    z_low = z0 + min(radius, height / 2)
    z_high = z0 + max(height / 2, height - radius * 0.45)
    steps = swirl_steps(turns)
    path = []
    for i in range(steps + 1):
        t = i / steps
        angle = -math.pi / 2 + direction * turns * 2 * math.pi * t
        # Ease the inward pull so the outside sweep stays broad and
        # the raised tip curls in instead of shrinking evenly.
        factor = 1.0 - 0.82 * (t ** 1.25)
        path.append((
            cx + rx * factor * math.cos(angle),
            cy + ry * factor * math.sin(angle),
            z_low + (z_high - z_low) * (t ** 1.15),
        ))

    segments = 10
    verts: list[list[float]] = []
    uvs: list[list[float]] = []
    for i, point in enumerate(path):
        before = path[max(0, i - 1)]
        after = path[min(steps, i + 1)]
        tangent = _norm(_sub(after, before))
        up = (1.0, 0.0, 0.0) if abs(tangent[2]) > 0.9 else (0.0, 0.0, 1.0)
        side = _norm(_cross(tangent, up))
        upv = _cross(side, tangent)
        t = i / steps
        ring_radius = radius * (1.0 - 0.58 * t)
        for s in range(segments):
            angle = 2 * math.pi * s / segments
            verts.append([
                point[k] + ring_radius * (
                    math.cos(angle) * side[k] + math.sin(angle) * upv[k])
                for k in range(3)
            ])
            uvs.append([s / segments, t])

    faces: list[list[int]] = []
    for i in range(steps):
        for s in range(segments):
            j = (s + 1) % segments
            faces.append([i * segments + s, i * segments + j,
                          (i + 1) * segments + j,
                          (i + 1) * segments + s])
    start = len(verts)
    verts.append(list(path[0])); uvs.append([0.5, 0.0])
    end = len(verts)
    verts.append(list(path[-1])); uvs.append([0.5, 1.0])
    last = steps * segments
    for s in range(segments):
        j = (s + 1) % segments
        faces.append([start, j, s])
        faces.append([end, last + s, last + j])
    return {"verts_cm": verts, "faces": faces, "uvs": uvs}


def custom_mesh(min_cm, size_cm, part: dict) -> dict | None:
    shape = part.get("shape")
    if shape == "shard":
        return shard_mesh(min_cm, size_cm, part)
    if shape == "swirl":
        return swirl_mesh(min_cm, size_cm, part)
    return None


def triangle_count(mesh: dict) -> int:
    return sum(max(0, len(face) - 2) for face in mesh.get("faces", []))
