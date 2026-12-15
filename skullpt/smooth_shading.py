"""Smooth, angle-aware viewport shading (the Blender-sculpt look).

The viewport used to give every triangle one flat normal, so a clay
body read as a grid of blocky facets however dense the mesh was.
Blender's sculpt viewport instead interpolates one normal per
vertex across a surface and only breaks that interpolation where
the surface really creases.  This module is that rule, once, for
both viewport paths: the ordinary description tessellation and the
exact live clay a sculpt worker landed.

Faces meeting at a vertex share a normal (their area-weighted
average) while they lie within the shape's crease angle of each
other; a face turned further away starts its own normal, and the
vertex is duplicated in the render arrays so both normals survive.
A sphere therefore shades as one continuous surface, a box keeps
six crisp faces, a cylinder keeps crisp rims over a smooth wall,
and a shard - faceted on purpose - stays flat.  Only shading
changes here: every render vertex is a mesh vertex, moved by
nothing, so the live-clay preview still matches Blender's vertices
exactly.
"""
from __future__ import annotations

import math
from array import array

# Crease angles by authored shape.  Round forms smooth across any
# bend their tessellation or a brush stroke makes, but a cylinder
# rim or a lathe step (90 degrees) still breaks.  Mechanical forms
# only smooth the gentle bends of a many-point profile.  A shard is
# a crystal: 0 keeps every facet.  Anything unnamed (an imported
# GLB, clay landed before the base artifact carried its shape)
# takes Blender's own smooth-by-angle neighbourhood.
CREASE_ANGLES = {
    "sphere": 65.0, "cylinder": 65.0, "lathe": 65.0, "tube": 65.0,
    "swirl": 65.0, "character": 65.0,
    "box": 30.0, "extrude": 30.0, "profile": 30.0, "wedge": 30.0,
    "shard": 0.0,
}
DEFAULT_ANGLE = 40.0


def angle_for_shape(shape) -> float:
    return CREASE_ANGLES.get(str(shape or ""), DEFAULT_ANGLE)


def render_topology(vertices, triangles, angle_deg: float) -> dict:
    """The crease decisions for one mesh, made once.

    Which triangles draw, which faces share a normal at each vertex
    (the clustering under ``angle_deg``), the duplicated render
    rows those clusters need, and the index bytes.  None of that
    depends on where a brush stroke later moves the vertices, and
    clustering a dense clay is the expensive part of shading it, so
    a caller deforming one mesh again and again keeps this and
    hands it to :func:`arrays_for_topology` per deform.  The creases
    are then the reference mesh's creases -- for clay, the authored
    ones: a mechanical edge stays crisp however a stroke bends the
    surface beside it, instead of a crease flickering in and out as
    a drag crosses the angle.  Reuse it only for vertices in the
    same order.

    Degenerate triangles in the reference (a sphere pole quad's
    empty half) draw nothing and are dropped here.
    """
    faces = []          # (a, b, c) that really draw
    crosses = []        # unnormalised face normal: direction x area
    units = []
    for a, b, c in triangles:
        va, vb, vc = vertices[a], vertices[b], vertices[c]
        ux, uy, uz = vb[0] - va[0], vb[1] - va[1], vb[2] - va[2]
        vx, vy, vz = vc[0] - va[0], vc[1] - va[1], vc[2] - va[2]
        nx, ny, nz = (uy * vz - uz * vy, uz * vx - ux * vz,
                      ux * vy - uy * vx)
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length < 1e-12:
            continue
        faces.append((a, b, c))
        crosses.append((nx, ny, nz))
        units.append((nx / length, ny / length, nz / length))

    incident: list[list] = [[] for _ in vertices]
    for face, corners in enumerate(faces):
        for corner, vertex in enumerate(corners):
            incident[vertex].append((face, corner))

    # cos of the crease angle; angle 0 must split even coplanar
    # neighbours only when they are not the same plane, so a shard's
    # flat facets stay flat without splitting one quad's diagonal.
    limit = math.cos(math.radians(angle_deg)) if angle_deg > 0 else 0.999999
    sources: list = []  # the mesh vertex each render row copies
    rows = [0] * (len(faces) * 3)       # face * 3 + corner -> row
    for vertex, touching in enumerate(incident):
        clusters: list[list] = []  # [sum x, sum y, sum z, [corners]]
        for face, corner in touching:
            unit = units[face]
            for cluster in clusters:
                sx, sy, sz = cluster[0], cluster[1], cluster[2]
                length = math.sqrt(sx * sx + sy * sy + sz * sz) or 1.0
                if (unit[0] * sx + unit[1] * sy + unit[2] * sz) / length >= limit:
                    cluster[0] += crosses[face][0]
                    cluster[1] += crosses[face][1]
                    cluster[2] += crosses[face][2]
                    cluster[3].append((face, corner))
                    break
            else:
                clusters.append([crosses[face][0], crosses[face][1],
                                 crosses[face][2], [(face, corner)]])
        for _sx, _sy, _sz, members in clusters:
            row = len(sources)
            sources.append(vertex)
            for face, corner in members:
                rows[face * 3 + corner] = row

    return {
        # Per drawn triangle: its mesh vertices, then the render
        # row each corner's normal lands on.  One flat tuple per
        # triangle is what makes the per-deform pass a single loop.
        "corners": tuple(
            (a, b, c, rows[face * 3], rows[face * 3 + 1],
             rows[face * 3 + 2])
            for face, (a, b, c) in enumerate(faces)),
        "sources": tuple(sources),
        "index_bytes": array("I", rows).tobytes(),
        "index_count": len(rows),
    }


def arrays_for_topology(vertices, topology: dict) -> dict:
    """Render arrays for ``vertices`` under a kept topology.

    Only what a deform actually moves is recomputed: the render
    positions (each row copies its mesh vertex, moved by nothing
    here) and the normals, the same area-weighted average of each
    cluster's face crosses :func:`render_arrays` makes, summed in
    face order in one pass over the triangles.  A triangle a deform
    flattens contributes its near-zero cross and draws nothing; the
    index bytes are the topology's, unchanged.
    """
    sources = topology["sources"]
    count = len(sources)
    sum_x = [0.0] * count
    sum_y = [0.0] * count
    sum_z = [0.0] * count
    for a, b, c, row_a, row_b, row_c in topology["corners"]:
        va, vb, vc = vertices[a], vertices[b], vertices[c]
        ux, uy, uz = vb[0] - va[0], vb[1] - va[1], vb[2] - va[2]
        vx, vy, vz = vc[0] - va[0], vc[1] - va[1], vc[2] - va[2]
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        sum_x[row_a] += nx
        sum_y[row_a] += ny
        sum_z[row_a] += nz
        sum_x[row_b] += nx
        sum_y[row_b] += ny
        sum_z[row_b] += nz
        sum_x[row_c] += nx
        sum_y[row_c] += ny
        sum_z[row_c] += nz

    render_normals = []
    flat_normals = []
    for sx, sy, sz in zip(sum_x, sum_y, sum_z):
        length = math.sqrt(sx * sx + sy * sy + sz * sz)
        if length:
            normal = (sx / length, sy / length, sz / length)
        else:
            normal = (0.0, 0.0, 1.0)
        render_normals.append(normal)
        flat_normals.extend(normal)
    render_vertices = [tuple(vertices[vertex]) for vertex in sources]
    return {
        "render_vertices": render_vertices,
        "render_normals": render_normals,
        "vertex_bytes": array(
            "f", [item for row in render_vertices
                  for item in row]).tobytes(),
        "normal_bytes": array("f", flat_normals).tobytes(),
        "index_bytes": topology["index_bytes"],
        "index_count": topology["index_count"],
    }


def render_arrays(vertices, triangles, angle_deg: float) -> dict:
    """Indexed GL client arrays with smooth vertex normals.

    ``vertices`` are [x, y, z] rows and ``triangles`` index triples
    into them.  Degenerate triangles (a sphere pole quad's empty
    half) draw nothing and are dropped.  The result carries the
    retained byte arrays the viewport draws from, plus the render
    vertices and normals themselves so tests can read the shading
    without a GL context.  One call, creases decided on these very
    vertices; a mesh deformed repeatedly keeps a
    :func:`render_topology` instead.
    """
    return arrays_for_topology(
        vertices, render_topology(vertices, triangles, angle_deg))


def arrays_for_triangles(triangles, angle_deg: float) -> dict:
    """Render arrays for a triangle soup, welding shared corners.

    The description tessellation builds loose triangles; corners at
    the same place are the same surface point, so they weld before
    normals are averaged - otherwise no face would ever meet its
    neighbour and every triangle would stay flat.
    """
    vertices: list = []
    rows: dict[tuple, int] = {}
    indexed = []
    for triangle in triangles:
        corners = []
        for point in triangle:
            key = tuple(round(float(item), 4) for item in point)
            row = rows.get(key)
            if row is None:
                row = len(vertices)
                rows[key] = row
                vertices.append(tuple(float(item) for item in point))
            corners.append(row)
        indexed.append(tuple(corners))
    return render_arrays(vertices, indexed, angle_deg)
