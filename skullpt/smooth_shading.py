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


def render_arrays(vertices, triangles, angle_deg: float) -> dict:
    """Indexed GL client arrays with smooth vertex normals.

    ``vertices`` are [x, y, z] rows and ``triangles`` index triples
    into them.  Degenerate triangles (a sphere pole quad's empty
    half) draw nothing and are dropped.  The result carries the
    retained byte arrays the viewport draws from, plus the render
    vertices and normals themselves so tests can read the shading
    without a GL context.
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

    incident: list[list[int]] = [[] for _ in vertices]
    for face, corners in enumerate(faces):
        for vertex in corners:
            incident[vertex].append(face)

    # cos of the crease angle; angle 0 must split even coplanar
    # neighbours only when they are not the same plane, so a shard's
    # flat facets stay flat without splitting one quad's diagonal.
    limit = math.cos(math.radians(angle_deg)) if angle_deg > 0 else 0.999999
    render_vertices: list = []
    render_normals: list = []
    corner_at: dict[tuple[int, int], int] = {}  # (vertex, face) -> row
    for vertex, touching in enumerate(incident):
        clusters: list[list] = []  # [sum x, sum y, sum z, [faces]]
        for face in touching:
            unit = units[face]
            for cluster in clusters:
                sx, sy, sz = cluster[0], cluster[1], cluster[2]
                length = math.sqrt(sx * sx + sy * sy + sz * sz) or 1.0
                if (unit[0] * sx + unit[1] * sy + unit[2] * sz) / length >= limit:
                    cluster[0] += crosses[face][0]
                    cluster[1] += crosses[face][1]
                    cluster[2] += crosses[face][2]
                    cluster[3].append(face)
                    break
            else:
                clusters.append([crosses[face][0], crosses[face][1],
                                 crosses[face][2], [face]])
        for sx, sy, sz, members in clusters:
            length = math.sqrt(sx * sx + sy * sy + sz * sz)
            normal = ((sx / length, sy / length, sz / length) if length
                      else (0.0, 0.0, 1.0))
            row = len(render_vertices)
            render_vertices.append(tuple(vertices[vertex]))
            render_normals.append(normal)
            for face in members:
                corner_at[(vertex, face)] = row

    indices = array("I")
    for face, corners in enumerate(faces):
        for vertex in corners:
            indices.append(corner_at[(vertex, face)])
    return {
        "render_vertices": render_vertices,
        "render_normals": render_normals,
        "vertex_bytes": array(
            "f", (item for row in render_vertices for item in row)).tobytes(),
        "normal_bytes": array(
            "f", (item for row in render_normals for item in row)).tobytes(),
        "index_bytes": indices.tobytes(),
        "index_count": len(indices),
    }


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
