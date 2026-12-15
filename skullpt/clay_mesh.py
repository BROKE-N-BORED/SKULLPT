"""The clay mesh, in pure Python: Blender's subdivided clay, shared.

The editor used to need a Blender worker before it could show a brush
stroke on the real clay.  It does not: the clay Blender builds is a
deterministic mesh, and this module builds the same one.  Measured
against real Blender (2026-12-15 clay probe) every shape at levels
2, 3 and 4 matches to about a micron -- float32 noise -- with vertex
normals to a small fraction of a degree, provided the exporter's
``_subdivide_clay`` names two modifier settings instead of taking
Blender's defaults, which it now does:

* ``use_limit_surface`` only for round clay.  Round clay is N rounds
  of Catmull-Clark and then every vertex moved to its limit point;
  textbook Catmull-Clark alone is up to centimetres inside that
  surface.  Mechanical SIMPLE clay stays bilinear, because the
  limit step would shift the interior vertices of a triangle or
  n-gon cap inside its own plane.
* ``quality = max(3, levels)``, because the default quality 3 caps
  patch isolation and leaves a level-4 sphere or cylinder off the
  true limit surface near its poles and cap centres.

Vertex *sets* match Blender's, vertex *indices* do not, and must not
be relied on: Blender's order within each subdivision group follows
its own BMesh enumeration, a Blender-version detail.  That is why
strokes are stored and replayed as strokes, never as deltas by
vertex index.  :func:`apply_strokes` recomputes each stroke with
``skullpt.sculpt.sculpt_delta`` -- the one brush implementation, the
same functions the Blender script embeds -- on this module's base,
exactly as the exporter recomputes it on Blender's.

Input is one payload-style part dict, the fields
``blender_export.build_payload`` produces and the generated Blender
script consumes (not a raw Description File part):

* ``id`` -- the part id;
* ``min``, ``size`` -- scene centimetres (the footprint box);
* ``shape`` -- box, cylinder, sphere, extrude, lathe, tube, profile,
  wedge, shard or swirl (absent means box, as in the payload);
* ``profile`` -- centimetre points, shape-specific meaning
  (``profile_cm`` in the description): [x, y] extrude, [x, z]
  profile, [radius, z] lathe; None when the shape has none;
* ``path`` -- absolute centimetre [x, y, z] points for a tube
  (``path_cm``), with ``radius`` in centimetres (``radius_cm``);
* ``taper`` -- the profile sweep's [near, far] ring scales, or None;
* ``flip_x`` -- the wedge's high-edge flip;
* ``custom_mesh`` -- the exact ``statue_geometry`` mesh for a shard
  or swirl (``verts_cm`` / ``faces``), never re-derived here;
* ``sculpt_resolution`` -- whole number 0 to 4 (absent or None --
  the editor's "Not set" -- takes ``sculpt.DEFAULT_RESOLUTION``);
* ``type`` -- read only to refuse ``imported`` parts, whose boxes are
  measurements of a real mesh file, not clay anyone built.

The dispatch is the exporter's, fallbacks included: an extrude,
profile or lathe with no profile, a tube with no path, and a shard
or swirl with no custom mesh all build the plain cube Blender
builds, and round-versus-mechanical still follows the shape name.
Anything this module cannot build the way Blender builds it -- an
imported part, an unknown shape, a malformed profile or mesh, a
resolution outside 0 to 4 -- returns None plainly.

No numpy, no bpy, no Qt.  A level-3 sphere base costs about a second
to build, normals included, so callers cache the base per part and
replay strokes on it; the base rows are tuples, safe to keep and
share.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import OrderedDict

from . import sculpt, smooth_shading

ROUND_CLAY = ("sphere", "cylinder", "lathe", "tube", "swirl")
SHAPES = ("box", "cylinder", "sphere", "extrude", "lathe", "tube",
          "profile", "wedge", "shard", "swirl")


# --------------------------------------------------------------------------
# Input rows
# --------------------------------------------------------------------------

def _number(value) -> bool:
    return (isinstance(value, (int, float))
            and not isinstance(value, bool) and math.isfinite(value))


def _row(value, width):
    """One [x, y] / [x, y, z] row of finite numbers, as floats, or None."""
    if (isinstance(value, (list, tuple)) and len(value) == width
            and all(_number(item) for item in value)):
        return [float(item) for item in value]
    return None


def _rows(value, width, least):
    if not isinstance(value, (list, tuple)) or len(value) < least:
        return None
    rows = [_row(item, width) for item in value]
    return rows if all(row is not None for row in rows) else None


# --------------------------------------------------------------------------
# Topology
# --------------------------------------------------------------------------

def _topology(nverts, faces):
    """Edges (first-seen order), edge->faces, vertex->faces,
    vertex->edges, face->edges."""
    edge_index = {}
    edges = []
    edge_faces = []
    vert_faces = [[] for _ in range(nverts)]
    vert_edges = [[] for _ in range(nverts)]
    face_edges = []
    for fi, face in enumerate(faces):
        fe = []
        k = len(face)
        for i in range(k):
            a, b = face[i], face[(i + 1) % k]
            vert_faces[a].append(fi)
            key = (a, b) if a < b else (b, a)
            ei = edge_index.get(key)
            if ei is None:
                ei = len(edges)
                edge_index[key] = ei
                edges.append(key)
                edge_faces.append([])
                vert_edges[key[0]].append(ei)
                vert_edges[key[1]].append(ei)
            edge_faces[ei].append(fi)
            fe.append(ei)
        face_edges.append(fe)
    return edges, edge_faces, vert_faces, vert_edges, face_edges


def _other(edge, vertex):
    return edge[0] if edge[1] == vertex else edge[1]


# --------------------------------------------------------------------------
# Subdivision
# --------------------------------------------------------------------------

def _subdivide_once(verts, faces, round_clay):
    """One Catmull-Clark (round) or SIMPLE bilinear step.

    Handles n-gons, triangles, poles of any valence and open
    boundaries; every output face is a quad.  Catmull-Clark masks,
    as Blender's subdivision implements them for these topologies:

    * face point   centroid of the face, any size
    * edge point   interior: (a + b + f1 + f2) / 4; boundary: midpoint
    * vertex point interior, n incident faces:
                   (F + 2R + (n-3)V) / n, F = mean of incident face
                   points, R = mean of incident edge midpoints.  This
                   is the form that stays correct for triangles and
                   n-gons (a 24-gon cylinder cap, a 24-valence sphere
                   pole), because the face points carry the face size.
                   Boundary (exactly 2 boundary edges, corners
                   included -- Blender smooths every boundary):
                   3/4 V + 1/8 each boundary neighbour.

    SIMPLE is centroid / midpoint / vertex unchanged.  Non-manifold
    input (an edge with 3+ faces, a vertex with 1 or 3+ boundary
    edges) is not what any builder here produces; such a vertex or
    edge is kept sharp rather than guessed at.
    """
    edges, edge_faces, vert_faces, vert_edges, face_edges = _topology(
        len(verts), faces)

    face_pts = []
    for face in faces:
        k = len(face)
        face_pts.append(tuple(sum(verts[i][c] for i in face) / k
                              for c in range(3)))

    edge_pts = []
    for ei, (a, b) in enumerate(edges):
        va, vb = verts[a], verts[b]
        fl = edge_faces[ei]
        if round_clay and len(fl) == 2:
            f1, f2 = face_pts[fl[0]], face_pts[fl[1]]
            edge_pts.append(tuple((va[c] + vb[c] + f1[c] + f2[c]) * 0.25
                                  for c in range(3)))
        else:
            edge_pts.append(tuple((va[c] + vb[c]) * 0.5 for c in range(3)))

    if not round_clay:
        vert_pts = list(verts)          # bilinear: vertices stay put
    else:
        vert_pts = []
        for vi, v in enumerate(verts):
            ve = vert_edges[vi]
            boundary = [ei for ei in ve if len(edge_faces[ei]) == 1]
            if len(boundary) == 2:
                n1 = verts[_other(edges[boundary[0]], vi)]
                n2 = verts[_other(edges[boundary[1]], vi)]
                vert_pts.append(tuple(0.75 * v[c] + 0.125 * (n1[c] + n2[c])
                                      for c in range(3)))
                continue
            fl = vert_faces[vi]
            n = len(fl)
            if boundary or not n or len(ve) != n:
                vert_pts.append(v)      # junction / non-manifold: sharp
                continue
            out = []
            for c in range(3):
                f_mean = sum(face_pts[fi][c] for fi in fl) / n
                r_mean = sum((verts[edges[ei][0]][c]
                              + verts[edges[ei][1]][c]) * 0.5
                             for ei in ve) / n
                out.append((f_mean + 2.0 * r_mean + (n - 3) * v[c]) / n)
            vert_pts.append(tuple(out))

    nv, ne = len(verts), len(edges)
    new_faces = []
    for fi, face in enumerate(faces):
        fe = face_edges[fi]
        fpt = nv + ne + fi
        for i in range(len(face)):
            # quad at corner i: vertex, edge after it, face, edge before
            new_faces.append((face[i], nv + fe[i], fpt, nv + fe[i - 1]))
    return vert_pts + edge_pts + face_pts, new_faces


def _subdivide(verts, faces, levels, round_clay):
    for _ in range(levels):
        verts, faces = _subdivide_once(verts, faces, round_clay)
    return verts, faces


def _limit_positions(verts, faces):
    """Move every vertex to its Catmull-Clark limit point.

    Requires the all-quad mesh one subdivision step produces.  An
    interior vertex of valence n takes
    ``(n^2 V + 4 * sum(edge neighbours) + sum(face diagonals)) /
    (n^2 + 5n)``; a boundary vertex takes ``(4V + b1 + b2) / 6``,
    the cubic B-spline curve limit a smoothed boundary is.  Anything
    else (a non-manifold junction, an isolated vertex) stays put.
    """
    edges, edge_faces, vert_faces, vert_edges, _ = _topology(
        len(verts), faces)
    out = []
    for vi, v in enumerate(verts):
        ve = vert_edges[vi]
        boundary = [ei for ei in ve if len(edge_faces[ei]) == 1]
        if len(boundary) == 2:
            ns = [verts[_other(edges[ei], vi)] for ei in boundary]
            out.append(tuple((4.0 * v[c] + ns[0][c] + ns[1][c]) / 6.0
                             for c in range(3)))
            continue
        fl = vert_faces[vi]
        n = len(fl)
        if boundary or not n or len(ve) != n or any(
                len(faces[fi]) != 4 for fi in fl):
            out.append(v)
            continue
        neigh = [verts[_other(edges[ei], vi)] for ei in ve]
        diag = []
        for fi in fl:
            face = faces[fi]
            diag.append(verts[face[(face.index(vi) + 2) % 4]])
        den = float(n * n + 5 * n)
        out.append(tuple(
            (n * n * v[c] + 4.0 * sum(p[c] for p in neigh)
             + sum(p[c] for p in diag)) / den for c in range(3)))
    return out


def _corners(nverts, faces):
    """Vertices in one face with two boundary edges (a lone quad's)."""
    _, edge_faces, vert_faces, vert_edges, _ = _topology(nverts, faces)
    return [i for i in range(nverts)
            if len(vert_faces[i]) == 1
            and sum(len(edge_faces[e]) == 1 for e in vert_edges[i]) == 2]


def _subdivide_clay(verts, faces, levels, round_clay):
    """Subdivision the way the exporter's clay modifier lands it.

    Round clay is plain Catmull-Clark, then the limit step, with one
    measured exception: a corner (one incident face) is not put at
    its true limit point.  Blender leaves it where ``quality``
    rounds of plain subdivision put it, and the exporter sets
    quality to ``max(3, levels)``.  No round clay here has a corner
    (sphere, cylinder, lathe and swirl are closed; tube and r=0
    lathe boundary vertices all sit in two faces), but the rule is
    cheap and keeps the match honest.  Mechanical clay takes no
    limit step at all: the exporter turns it off, so SIMPLE caps
    stay bilinear.
    """
    out, out_faces = _subdivide(verts, faces, levels, round_clay)
    if not round_clay or not levels:
        return out, out_faces
    out = list(_limit_positions(out, out_faces))
    corners = _corners(len(verts), faces)
    if corners:
        # Vertex-vertices keep their base indices through every step.
        isolated, _ = _subdivide(verts, faces, max(3, levels), round_clay)
        for i in corners:
            out[i] = isolated[i]
    return out, out_faces


# --------------------------------------------------------------------------
# Normals / neighbours (what sculpt.sculpt_delta consumes)
# --------------------------------------------------------------------------

def _vertex_normals(verts, faces):
    """Blender's smooth vertex normals: angle-weighted face normals.

    Measured, not guessed: area weighting is tens of degrees wrong
    on a cylinder rim, so a brush along an area-weighted normal
    would push degrees away from where Blender pushes.
    """
    acc = [[0.0, 0.0, 0.0] for _ in verts]
    for face in faces:
        k = len(face)
        nx = ny = nz = 0.0              # Newell face normal
        for i in range(k):
            a, b = verts[face[i]], verts[face[(i + 1) % k]]
            nx += (a[1] - b[1]) * (a[2] + b[2])
            ny += (a[2] - b[2]) * (a[0] + b[0])
            nz += (a[0] - b[0]) * (a[1] + b[1])
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if not length:
            continue
        ux, uy, uz = nx / length, ny / length, nz / length
        for i in range(k):
            v = verts[face[i]]

            def distinct(step, i=i, v=v):
                # An r=0 lathe pole is a ring of coincident vertices,
                # so a corner's face neighbour can sit exactly on top
                # of it.  Blender still gives that corner the sector
                # angle: it looks past the zero-length edge to the
                # next distinct vertex of the face.  Skipping the
                # face instead leaves pole normals far wrong.
                q = verts[face[(i + step) % k]]
                if q != v:
                    return q
                for s in range(2, k):
                    q = verts[face[(i + step * s) % k]]
                    if math.dist(q, v) > 1e-12:
                        return q
                return v

            a = [distinct(-1)[c] - v[c] for c in range(3)]
            b = [distinct(1)[c] - v[c] for c in range(3)]
            la = math.sqrt(sum(c * c for c in a))
            lb = math.sqrt(sum(c * c for c in b))
            if not la or not lb:
                continue
            cos = max(-1.0, min(1.0, sum(a[c] * b[c] for c in range(3))
                                / (la * lb)))
            w = math.acos(cos)
            row = acc[face[i]]
            row[0] += ux * w
            row[1] += uy * w
            row[2] += uz * w
    out = []
    for a in acc:
        length = math.sqrt(sum(c * c for c in a))
        out.append(tuple(c / length for c in a) if length
                   else (0.0, 0.0, 1.0))
    return out


def _neighbours(nverts, faces):
    edges, _, _, _, _ = _topology(nverts, faces)
    near = [[] for _ in range(nverts)]
    for a, b in edges:
        near[a].append(b)
        near[b].append(a)
    return [tuple(row) for row in near]


# --------------------------------------------------------------------------
# Base topologies -- Blender-equivalent, metres, LOCAL coordinates
# --------------------------------------------------------------------------
# Sphere, cylinder and box are Blender primitives at the part centre
# with the scale applied, so their local vertices are centred on the
# origin and the caller adds the centre back.  Everything else is
# built by the exporter's own builders straight into scene
# coordinates with the object at the origin.  The difference matters:
# the clay bounds are measured and rescaled in local space.

def _uv_sphere(hx, hy, hz, segments=24, rings=12):
    """Blender's UV sphere, 24 segments, 12 rings: 266 vertices (two
    single poles of valence 24, no seam duplicate), 48 pole triangles
    and 240 quads."""
    verts = [(0.0, 0.0, hz)]
    for k in range(1, rings):
        phi = k * math.pi / rings
        sp, cp = math.sin(phi), math.cos(phi)
        for s in range(segments):
            t = 2 * math.pi * s / segments
            verts.append((hx * sp * math.cos(t), hy * sp * math.sin(t),
                          hz * cp))
    bottom = len(verts)
    verts.append((0.0, 0.0, -hz))
    faces = []
    for s in range(segments):                       # top fan
        j = (s + 1) % segments
        faces.append((0, 1 + s, 1 + j))
    for k in range(rings - 2):                      # quad bands
        a0, b0 = 1 + k * segments, 1 + (k + 1) * segments
        for s in range(segments):
            j = (s + 1) % segments
            faces.append((a0 + s, b0 + s, b0 + j, a0 + j))
    last = 1 + (rings - 2) * segments
    for s in range(segments):                       # bottom fan
        j = (s + 1) % segments
        faces.append((bottom, last + j, last + s))
    return verts, faces


def _cylinder(hx, hy, hz, segments=24):
    """Blender's 24-vertex cylinder with its defaults: 48 vertices,
    24 side quads and two 24-gon caps -- there is no cap centre
    vertex, and a fan cap would be a different mesh."""
    verts = []
    for z in (-hz, hz):
        for s in range(segments):
            t = 2 * math.pi * s / segments
            verts.append((hx * math.cos(t), hy * math.sin(t), z))
    faces = [tuple(range(segments - 1, -1, -1)),
             tuple(range(segments, 2 * segments))]
    for s in range(segments):
        j = (s + 1) % segments
        faces.append((s, j, segments + j, segments + s))
    return verts, faces


def _cube(hx, hy, hz):
    verts = [(x, y, z) for x in (-hx, hx) for y in (-hy, hy)
             for z in (-hz, hz)]
    faces = [(0, 1, 3, 2), (2, 3, 7, 6), (6, 7, 5, 4),
             (4, 5, 1, 0), (2, 6, 4, 0), (7, 3, 1, 5)]
    return verts, faces


def _extrude(profile_cm, mn, sz):
    profile = [(pt[0] / 100.0, pt[1] / 100.0) for pt in profile_cm]
    n = len(profile)
    z0, z1 = mn[2], mn[2] + sz[2]
    verts = [(mn[0] + x, mn[1] + y, z0) for x, y in profile]
    verts += [(mn[0] + x, mn[1] + y, z1) for x, y in profile]
    faces = [tuple(range(n - 1, -1, -1)), tuple(range(n, 2 * n))]
    for i in range(n):
        j = (i + 1) % n
        faces.append((i, j, n + j, n + i))
    return verts, faces


def _profile(profile_cm, taper, mn, sz):
    prof = [(pt[0] / 100.0, pt[1] / 100.0) for pt in profile_cm]
    area = 0.0
    for i in range(len(prof)):
        x0, z0 = prof[i]
        x1, z1 = prof[(i + 1) % len(prof)]
        area += x0 * z1 - x1 * z0
    if area < 0:
        prof = prof[::-1]
    taper = taper or [1.0, 1.0]
    cx = sum(p[0] for p in prof) / len(prof)
    cz = sum(p[1] for p in prof) / len(prof)

    def ring(scale, y):
        return [(mn[0] + cx + (x - cx) * scale, y,
                 mn[2] + cz + (z - cz) * scale) for x, z in prof]

    n = len(prof)
    verts = ring(float(taper[0]), mn[1]) + ring(float(taper[1]),
                                                mn[1] + sz[1])
    faces = [tuple(range(n)), tuple(range(2 * n - 1, n - 1, -1))]
    for i in range(n):
        j = (i + 1) % n
        faces.append((i, n + i, n + j, j))
    return verts, faces


def _wedge(flip_x, mn, sz):
    # A 3-point profile extrusion, so it shares the profile builder's
    # winding exactly, as it does in the exporter.
    if flip_x:
        prof = [[0.0, 0.0], [sz[0] * 100.0, 0.0], [0.0, sz[2] * 100.0]]
    else:
        prof = [[0.0, 0.0], [sz[0] * 100.0, 0.0],
                [sz[0] * 100.0, sz[2] * 100.0]]
    return _profile(prof, [1.0, 1.0], mn, sz)


def _lathe(profile_cm, mn, sz):
    """20 segments; a cap fan only when the end radius is above a
    millimetre.  An r=0 end is therefore 20 coincident vertices
    joined by zero-length boundary edges -- not a pole, and never
    welded here, or the clay stops matching Blender's."""
    cx, cy, z0 = mn[0] + sz[0] / 2, mn[1] + sz[1] / 2, mn[2]
    profile = [(pt[0] / 100.0, pt[1] / 100.0) for pt in profile_cm]
    seg = 20
    verts = []
    rings = len(profile)
    for r, pz in profile:
        for s in range(seg):
            t = 2 * math.pi * s / seg
            verts.append((cx + r * math.cos(t), cy + r * math.sin(t),
                          z0 + pz))
    faces = []
    for ri in range(rings - 1):
        for s in range(seg):
            j = (s + 1) % seg
            a, b = ri * seg + s, ri * seg + j
            c, d = (ri + 1) * seg + j, (ri + 1) * seg + s
            faces.append((a, b, c, d))
    if profile[0][0] > 0.001:
        ci = len(verts)
        verts.append((cx, cy, z0 + profile[0][1]))
        for s in range(seg):
            faces.append((ci, (s + 1) % seg, s))
    if profile[-1][0] > 0.001:
        ci = len(verts)
        base = (rings - 1) * seg
        verts.append((cx, cy, z0 + profile[-1][1]))
        for s in range(seg):
            faces.append((ci, base + s, base + (s + 1) % seg))
    return verts, faces


def _vsub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _vcross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _vnorm(a):
    length = math.sqrt(sum(v * v for v in a)) or 1.0
    return (a[0] / length, a[1] / length, a[2] / length)


def _tube(path_cm, radius_cm):
    """10 segments, open ends -- the only round clay with a real
    boundary, and the smoothed boundary shrinks its end rings before
    the bounds rescale stretches the part back.  That is Blender's
    clay, not a bug here."""
    path = [tuple(v / 100.0 for v in pt) for pt in path_cm]
    r = radius_cm / 100.0
    seg = 10
    verts = []
    n = len(path)
    for i, p in enumerate(path):
        p0 = path[max(0, i - 1)]
        p1 = path[min(n - 1, i + 1)]
        d = _vnorm(_vsub(p1, p0))
        up = (1.0, 0.0, 0.0) if abs(d[2]) > 0.9 else (0.0, 0.0, 1.0)
        side = _vnorm(_vcross(d, up))
        upv = _vcross(side, d)
        for s in range(seg):
            t = 2 * math.pi * s / seg
            off = tuple(r * (math.cos(t) * side[k] + math.sin(t) * upv[k])
                        for k in range(3))
            verts.append((p[0] + off[0], p[1] + off[1], p[2] + off[2]))
    faces = []
    for i in range(n - 1):
        for s in range(seg):
            j = (s + 1) % seg
            a, b = i * seg + s, i * seg + j
            c, d2 = (i + 1) * seg + j, (i + 1) * seg + s
            faces.append((a, b, c, d2))
    return verts, faces


def _custom(mesh):
    """The exact centimetre mesh statue_geometry generated, or None
    when the rows are not a mesh this module can subdivide."""
    if not isinstance(mesh, dict):
        return None
    verts_cm = _rows(mesh.get("verts_cm"), 3, 1)
    raw_faces = mesh.get("faces")
    if verts_cm is None or not isinstance(raw_faces, (list, tuple)) \
            or not raw_faces:
        return None
    faces = []
    for face in raw_faces:
        if (not isinstance(face, (list, tuple)) or len(face) < 3
                or not all(isinstance(i, int) and not isinstance(i, bool)
                           and 0 <= i < len(verts_cm) for i in face)):
            return None
        faces.append(tuple(face))
    return ([tuple(v / 100.0 for v in point) for point in verts_cm], faces)


def _base_topology(part, shape, mn, sz):
    """(local verts, faces, world offset), the exporter's dispatch,
    or None for a truthy profile, path or mesh that is malformed.

    Blender sets a primitive's dimensions to ``max(sz, 0.01)`` per
    axis and applies the scale, so its half extents are simply that
    over two, whatever radius or depth it was created with.
    """
    center = tuple(mn[i] + sz[i] / 2 for i in range(3))
    half = [max(sz[i], 0.01) / 2 for i in range(3)]
    origin = (0.0, 0.0, 0.0)
    if shape in ("extrude", "profile", "lathe") and part.get("profile"):
        profile = _rows(part["profile"], 2, 2 if shape == "lathe" else 3)
        if profile is None:
            return None
        if shape == "extrude":
            return (*_extrude(profile, mn, sz), origin)
        if shape == "lathe":
            return (*_lathe(profile, mn, sz), origin)
        taper = part.get("taper")
        if taper:
            taper = _row(taper, 2)
            if taper is None:
                return None
        return (*_profile(profile, taper, mn, sz), origin)
    if shape == "wedge":
        return (*_wedge(bool(part.get("flip_x")), mn, sz), origin)
    if shape == "tube" and part.get("path"):
        path = _rows(part["path"], 3, 2)
        radius = part.get("radius") or 2
        if path is None or not _number(radius):
            return None
        return (*_tube(path, float(radius)), origin)
    if shape in ("shard", "swirl") and part.get("custom_mesh"):
        mesh = _custom(part["custom_mesh"])
        return (*mesh, origin) if mesh is not None else None
    if shape == "cylinder":
        return (*_cylinder(*half), center)
    if shape == "sphere":
        return (*_uv_sphere(*half), center)
    return (*_cube(*half), center)


# --------------------------------------------------------------------------
# The shared clay
# --------------------------------------------------------------------------

def _bounds(verts):
    return ([min(v[i] for v in verts) for i in range(3)],
            [max(v[i] for v in verts) for i in range(3)])


def _digest(value) -> str:
    text = json.dumps(value, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clay_base(part: dict, levels=None) -> dict | None:
    """One part's subdivided clay, ready to brush, or None.

    ``part`` is a payload-style part dict (see the module docstring);
    ``levels`` overrides its ``sculpt_resolution`` when given.  The
    base carries ``id``, ``shape``, ``levels``, ``vertices_m`` (world
    metres, as Blender holds them), ``faces``, angle-weighted
    ``normals``, ``neighbours``, and ``identity`` -- a digest of the
    part, its exact base topology and the level, so any geometry or
    resolution change is a different base.  Rows are tuples: cache
    the base per part and replay strokes on it.

    Round clay is rescaled per axis, in local coordinates, back to
    its pre-subdivision bounds after the limit step, because the
    authored size is the truth.  Mechanical clay is not rescaled.
    Level 0 is the unsubdivided mesh, no limit step, no rescale.
    """
    if not isinstance(part, dict) or part.get("type") == "imported":
        return None
    shape = part.get("shape", "box")
    if shape not in SHAPES:
        return None
    if levels is None:
        levels = part.get("sculpt_resolution")
    if levels is None:
        # Unset is unset, however it arrives: a description that
        # never carried the field and a payload that carries it as
        # None (the editor's "Not set, build uses 3") are the same
        # clay the build makes, never a refusal.
        levels = sculpt.DEFAULT_RESOLUTION
    if (not isinstance(levels, int) or isinstance(levels, bool)
            or not 0 <= levels <= 4):
        return None
    low, size = _row(part.get("min"), 3), _row(part.get("size"), 3)
    if low is None or size is None:
        return None
    mn = [v / 100.0 for v in low]
    sz = [v / 100.0 for v in size]
    topology = _base_topology(part, shape, mn, sz)
    if topology is None:
        return None
    verts, faces, offset = topology
    if not verts or not faces:
        return None
    part_id = str(part.get("id") or "")
    # The base topology is small (a few hundred vertices at most), so
    # the identity can be the geometry itself, fallbacks included,
    # rather than a list of fields that might drift from the dispatch.
    identity = _digest({"id": part_id, "shape": shape, "levels": levels,
                        "verts": verts, "faces": faces, "offset": offset})
    if levels:
        round_clay = shape in ROUND_CLAY
        before = _bounds(verts) if round_clay else None
        verts, faces = _subdivide_clay(verts, faces, levels, round_clay)
        if before is not None:
            lo, hi = _bounds(verts)
            verts = [tuple(
                before[0][i] + (v[i] - lo[i])
                * (before[1][i] - before[0][i]) / (hi[i] - lo[i])
                if hi[i] - lo[i] > 1e-9 else v[i] for i in range(3))
                for v in verts]
    verts = tuple(tuple(v[i] + offset[i] for i in range(3)) for v in verts)
    faces = tuple(tuple(face) for face in faces)
    # A primitive's scale is applied and every other object sits at
    # the origin, so local normals are the world normals Blender's
    # clay arrays carry.
    return {
        "id": part_id,
        "shape": shape,
        "levels": levels,
        "vertices_m": verts,
        "faces": faces,
        "normals": tuple(_vertex_normals(verts, faces)),
        "neighbours": tuple(_neighbours(len(verts), faces)),
        "identity": identity,
    }


def _frozen(value):
    """Canonical JSON for one stroke, or None when it is not JSON."""
    try:
        return json.dumps(value, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError):
        return None


def apply_strokes(base: dict, strokes, delta_cache: dict | None = None) -> dict:
    """Deform one clay base with brush strokes, in description order.

    Every stroke is measured against the undeformed base with
    ``sculpt.sculpt_delta`` and the deltas are summed in order,
    exactly as the Blender build and its merge worker do it -- a
    second stroke never sees the first stroke's surface.  A stroke
    ``sculpt.validate_sculpt`` refuses is skipped, never half-applied
    and never an exception in the editor.

    ``delta_cache``, when given, is a dict this function fills with
    one stroke's deltas per frozen stroke JSON, so editing one stroke
    of many recomputes only that stroke.  Deltas are vertex indices
    into one base, so a cache belongs to one base: drop it whenever
    the base identity changes.

    Returns ``vertices_cm`` (scene centimetres, lists the caller may
    keep), ``changed_vertices`` (vertices any stroke touched),
    ``max_displacement_cm`` (the furthest net move),
    ``applied_strokes`` (the description indices that applied) and
    ``applied_count``.
    """
    total: dict[int, list] = {}
    applied = []
    for index, stroke in enumerate(strokes or []):
        if sculpt.validate_sculpt({"sculpt": [stroke]}, "part"):
            continue
        key = _frozen(stroke) if delta_cache is not None else None
        deltas = delta_cache.get(key) if key is not None else None
        if deltas is None:
            deltas = {at: tuple(delta) for at, delta in sculpt.sculpt_delta(
                base["vertices_m"], base["normals"], base["neighbours"],
                stroke).items()}
            if key is not None:
                delta_cache[key] = deltas
        for at, delta in deltas.items():
            row = total.setdefault(at, [0.0, 0.0, 0.0])
            row[0] += delta[0]
            row[1] += delta[1]
            row[2] += delta[2]
        applied.append(index)
    vertices = [[item * 100.0 for item in vertex]
                for vertex in base["vertices_m"]]
    max_displacement = 0.0
    for at, delta in total.items():
        vertex = vertices[at]
        vertex[0] += delta[0] * 100.0
        vertex[1] += delta[1] * 100.0
        vertex[2] += delta[2] * 100.0
        max_displacement = max(
            max_displacement,
            math.sqrt(sum((item * 100.0) ** 2 for item in delta)))
    return {
        "vertices_cm": vertices,
        "changed_vertices": len(total),
        "max_displacement_cm": max_displacement,
        "applied_strokes": tuple(applied),
        "applied_count": len(applied),
    }


def _base_identity(base: dict) -> str:
    identity = base.get("identity")
    if isinstance(identity, str) and identity:
        return identity
    # A base built by hand rather than clay_base: its geometry is
    # still an honest identity, just a larger one to hash.
    return _digest({"id": base.get("id", ""), "shape": base.get("shape", ""),
                    "levels": base.get("levels"),
                    "verts": base["vertices_m"], "faces": base["faces"]})


def mesh_version(base: dict, strokes) -> str:
    """A deterministic version for one base and its strokes, in order.

    Editing, removing, adding or reordering a stroke changes it, and
    so does any geometry or level change, because those are a
    different base identity.  The same clay always versions the same,
    on any PC, with no clock or counter to lose.
    """
    frozen = _frozen(list(strokes or []))
    if frozen is None:
        frozen = repr(list(strokes or []))
    return hashlib.sha256(
        (_base_identity(base) + "\n" + frozen).encode("utf-8")).hexdigest()


# Render topologies by (base identity, crease angle), most recent
# last.  Clustering a dense clay's creases was most of a warm stroke
# sync, and no stroke changes which faces meet where, so it is done
# once per base.  Bounded, because a level-3 topology is tens of
# thousands of triangles and the editor only bends a few parts at a
# time; an evicted base simply clusters again on its next stroke.
_RENDER_TOPOLOGIES: OrderedDict = OrderedDict()
_RENDER_TOPOLOGY_LIMIT = 8


def _fan_triangles(base: dict) -> list:
    return [(face[0], face[i], face[i + 1])
            for face in base["faces"] for i in range(1, len(face) - 1)]


def _render_topology(base: dict, angle: float) -> dict:
    """One base's smooth-shading topology, cached by its identity.

    Creases are decided on the undeformed clay, in centimetres, so
    the authored edges are the ones that stay crisp and a drag never
    flickers a crease in or out as it crosses the angle.  A base
    with no identity string -- built by hand, not by
    :func:`clay_base` -- is clustered uncached rather than hashed
    whole on every stroke.
    """
    identity = base.get("identity")
    key = (identity, angle) if isinstance(identity, str) and identity \
        else None
    if key is not None:
        topology = _RENDER_TOPOLOGIES.get(key)
        if topology is not None:
            _RENDER_TOPOLOGIES.move_to_end(key)
            return topology
    topology = smooth_shading.render_topology(
        [[item * 100.0 for item in vertex]
         for vertex in base["vertices_m"]], _fan_triangles(base), angle)
    if key is not None:
        _RENDER_TOPOLOGIES[key] = topology
        while len(_RENDER_TOPOLOGIES) > _RENDER_TOPOLOGY_LIMIT:
            _RENDER_TOPOLOGIES.popitem(last=False)
    return topology


def _render_arrays(base: dict, vertices) -> dict:
    angle = smooth_shading.angle_for_shape(base.get("shape"))
    if angle <= 0:
        # A shard: angle 0 means every triangle a stroke bends out
        # of its facet's plane is a facet of its own, so there is no
        # authored cluster to reuse -- and a shard's clay is a few
        # hundred vertices, not the dense round clay the cache is
        # for.  Shade the deformed vertices fresh, facets and all.
        return smooth_shading.render_arrays(
            vertices, _fan_triangles(base), angle)
    return smooth_shading.arrays_for_topology(
        vertices, _render_topology(base, angle))


def viewport_mesh(base: dict, strokes=(), delta_cache: dict | None = None,
                  version=None) -> dict:
    """The deformed clay as one viewport mesh dict.

    The same shape the live sculpt cache hands the viewport: ``id``,
    ``vertices_cm``, ``faces``, centimetre ``bounds``,
    ``applied_strokes``, ``changed_vertices``,
    ``max_displacement_cm``, ``version``, and the smooth-shading
    render arrays (``render_vertices``, ``render_normals``,
    ``vertex_bytes``, ``normal_bytes``, ``index_bytes``,
    ``index_count``) under the shape's crease rule, plus ``shape``
    and ``levels``.  Faces triangulate as a fan, as the landed clay
    does.  ``version`` is the caller's when given, else
    :func:`mesh_version` for this base and these strokes.

    The render topology (crease duplication and index bytes) is
    cached per base identity; a stroke recomputes only the render
    positions and the area-weighted normals.  A faceted shard is
    shaded fresh (see :func:`_render_arrays`).
    """
    strokes = list(strokes or [])
    deformed = apply_strokes(base, strokes, delta_cache)
    vertices = deformed["vertices_cm"]
    arrays = _render_arrays(base, vertices)
    columns = list(zip(*vertices))
    return {
        "id": base.get("id", ""),
        "shape": base.get("shape", ""),
        "levels": base.get("levels"),
        "vertices_cm": vertices,
        "faces": base["faces"],
        "bounds": {
            "min": [min(column) for column in columns],
            "max": [max(column) for column in columns],
        },
        "applied_strokes": deformed["applied_strokes"],
        "changed_vertices": deformed["changed_vertices"],
        "max_displacement_cm": deformed["max_displacement_cm"],
        "version": mesh_version(base, strokes) if version is None else version,
        # Retained bytes are the GL client arrays.  Keeping them on
        # the mesh is essential: OpenGL reads these addresses during
        # the draw, and orbit frames reuse them unchanged.
        **arrays,
    }
