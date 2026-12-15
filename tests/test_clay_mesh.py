"""The shared clay: Blender's subdivided mesh, built in pure Python.

The counts and bounds here are the ones measured against real
Blender in the 2026-12-15 clay probe (every shape at levels 2, 3
and 4 matched to about a micron once the exporter named
``use_limit_surface`` and ``quality``).  These tests keep the
production module on that mesh: the same base topologies, the limit
step and local bounds rescale for round clay, bilinear mechanical
clay, strokes replayed through the one sculpt implementation, and
the viewport dict the editor draws.  Mostly level 2, so the suite
stays quick; one level-3 sphere guards the editor's usual clay.
"""
from __future__ import annotations

import copy
import math
import unittest
from unittest import mock

from skullpt import clay_mesh, sculpt, smooth_shading
from skullpt.statue_geometry import custom_mesh


def part(shape, levels=2, **extra):
    row = {"id": shape, "shape": shape, "min": [0, 0, 0],
           "size": [70, 45, 100], "profile": None, "path": None,
           "sculpt_resolution": levels}
    row.update(extra)
    return row


def sphere(levels=2):
    return part("sphere", levels, min=[10, 20, 30], size=[80, 50, 120])


def cases(levels=2):
    """The probe's cases: non-uniform, in payload fields and units."""
    rows = [
        sphere(levels),
        part("cylinder", levels, min=[-30, 5, 0], size=[60, 90, 110]),
        part("lathe", levels, min=[100, 0, 10], size=[68, 68, 105],
             profile=[[18, 0], [30, 15], [22, 45], [34, 80], [12, 105]]),
        part("tube", levels, size=[100, 110, 140], radius=9,
             path=[[0, 0, 0], [40, 10, 30], [70, 50, 45],
                   [60, 90, 100], [100, 110, 140]]),
        part("swirl", levels, min=[-50, -20, 5], size=[90, 65, 130]),
        part("box", levels),
        part("extrude", levels, min=[5, 5, 5], size=[85, 60, 90],
             profile=[[0, 10], [25, 0], [70, 5], [85, 35], [55, 60],
                      [10, 55]]),
        part("profile", levels, size=[90, 55, 45], taper=[0.8, 1.1],
             profile=[[0, 0], [90, 0], [85, 25], [50, 45], [15, 40],
                      [0, 20]]),
        part("wedge", levels, min=[10, 0, 0], size=[80, 40, 50]),
        part("shard", levels, min=[20, -30, 0], size=[55, 40, 140]),
    ]
    sources = {
        "shard": {"shape": "shard", "sides": 6, "lean_cm": [12, -7],
                  "twist_deg": 18},
        "swirl": {"shape": "swirl", "turns": 1.5, "radius_cm": 7,
                  "clockwise": False},
    }
    for row in rows:
        if row["shape"] in sources:
            row["custom_mesh"] = custom_mesh(
                row["min"], row["size"], sources[row["shape"]])
    return rows


def bounds_cm(base):
    verts = base["vertices_m"]
    return ([min(v[i] for v in verts) * 100 for i in range(3)],
            [max(v[i] for v in verts) * 100 for i in range(3)])


PULL = {"tool": "pull", "at_cm": [50, 45, 150], "radius_cm": 20,
        "strength_cm": 5}


class ClayBaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sphere2 = clay_mesh.clay_base(sphere(2))
        cls.bases = {row["shape"]: clay_mesh.clay_base(row)
                     for row in cases(2)}

    def test_every_shape_builds_blenders_level_2_counts(self):
        expected = {"sphere": 4418, "cylinder": 578, "lathe": 1762,
                    "tube": 680, "swirl": 5042, "box": 98,
                    "extrude": 146, "profile": 146, "wedge": 74,
                    "shard": 194}
        for shape, count in expected.items():
            base = self.bases[shape]
            self.assertIsNotNone(base, shape)
            self.assertEqual(len(base["vertices_m"]), count, shape)
            self.assertEqual(len(base["normals"]), count, shape)
            self.assertEqual(len(base["neighbours"]), count, shape)
            self.assertTrue(all(len(face) == 4 for face in base["faces"]),
                            shape)
            self.assertEqual(base["shape"], shape)
            self.assertEqual(base["levels"], 2)

    def test_level_3_sphere_and_box_counts(self):
        self.assertEqual(
            len(clay_mesh.clay_base(sphere(3))["vertices_m"]), 17666)
        self.assertEqual(
            len(clay_mesh.clay_base(part("box", 3))["vertices_m"]), 386)
        self.assertEqual(
            len(clay_mesh.clay_base(cases(3)[1])["vertices_m"]), 2306)

    def test_level_0_is_the_unsubdivided_mesh(self):
        body = clay_mesh.clay_base(sphere(0))
        # Two single poles and 11 rings of 24; pole triangles and quads.
        self.assertEqual(len(body["vertices_m"]), 266)
        self.assertEqual(len(body["faces"]), 288)
        self.assertEqual(sum(len(f) == 3 for f in body["faces"]), 48)
        cylinder = clay_mesh.clay_base(cases(0)[1])
        # 24-gon caps with no centre vertex, never a fan.
        self.assertEqual(len(cylinder["vertices_m"]), 48)
        self.assertEqual(sorted(len(f) for f in cylinder["faces"])[-2:],
                         [24, 24])
        self.assertEqual(
            len(clay_mesh.clay_base(part("box", 0))["vertices_m"]), 8)

    def test_round_clay_keeps_its_authored_bounds(self):
        # The limit surface pulls inside the size; the local rescale
        # puts the authored bounds back, exactly as the exporter does.
        for shape, low, high in (
                ("sphere", [10, 20, 30], [90, 70, 150]),
                ("cylinder", [-30, 5, 0], [30, 95, 110]),
                ("lathe", [100, 0, 10], [168, 68, 115])):
            got_low, got_high = bounds_cm(self.bases[shape])
            for got, want in zip(got_low + got_high, low + high):
                self.assertAlmostEqual(got, want, places=6, msg=shape)

    def test_mechanical_box_edges_stay_edges(self):
        base = clay_mesh.clay_base(part("box", 3))
        low, high = bounds_cm(base)
        self.assertEqual(low, [0.0, 0.0, 0.0])
        self.assertEqual(high, [70.0, 45.0, 100.0])
        verts = base["vertices_m"]
        # Bilinear: every vertex still lies on a box face, and the
        # eight corners are still corners -- no limit step rounded or
        # shifted anything.
        for v in verts:
            self.assertTrue(any(abs(v[i] - edge) < 1e-9 for i, edge in
                                ((0, 0.0), (0, 0.7), (1, 0.0), (1, 0.45),
                                 (2, 0.0), (2, 1.0))))
        for corner in ((x, y, z) for x in (0.0, 0.7) for y in (0.0, 0.45)
                       for z in (0.0, 1.0)):
            self.assertIn(corner, verts)

    def test_normals_are_unit_and_neighbours_symmetric(self):
        base = self.sphere2
        for normal in base["normals"]:
            self.assertAlmostEqual(
                math.sqrt(sum(v * v for v in normal)), 1.0, places=9)
        top = max(range(len(base["vertices_m"])),
                  key=lambda i: base["vertices_m"][i][2])
        self.assertGreater(base["normals"][top][2], 0.999)
        for at, near in enumerate(base["neighbours"]):
            for other in near:
                self.assertIn(at, base["neighbours"][other])

    def test_unsupported_parts_are_none_plainly(self):
        self.assertIsNone(clay_mesh.clay_base(
            part("box", type="imported")))          # a measured GLB box
        self.assertIsNone(clay_mesh.clay_base(part("character")))
        self.assertIsNone(clay_mesh.clay_base(sphere(5)))
        self.assertIsNone(clay_mesh.clay_base(
            part("lathe", profile=[[10, 0], ["wide", 50]])))
        self.assertIsNone(clay_mesh.clay_base(
            part("shard", custom_mesh={"verts_cm": [[0, 0, 0]],
                                       "faces": [[0, 1, 2]]})))
        self.assertIsNone(clay_mesh.clay_base({"id": "x", "shape": "box"}))

    def test_exporter_fallbacks_and_defaults(self):
        # No profile, no path, no custom mesh: the plain cube Blender
        # builds, round or mechanical by the shape name.
        for shape in ("lathe", "tube", "swirl", "extrude", "shard"):
            base = clay_mesh.clay_base(part(shape, 2))
            self.assertEqual(len(base["vertices_m"]), 98, shape)
        row = sphere(2)
        del row["sculpt_resolution"]
        self.assertEqual(clay_mesh.clay_base(row, levels=1)["levels"], 1)
        self.assertEqual(sculpt.DEFAULT_RESOLUTION, 3)

    def test_unset_fineness_is_the_default_however_it_arrives(self):
        # The editor's default state ("Not set, build uses 3") used
        # to reach clay_base as sculpt_resolution None and be refused
        # outright, so a part nobody had set a fineness on got no
        # live clay at all.  Absent and None are the same base, whole
        # dict and identity included -- a box, so level 3 stays cheap.
        absent = part("box")
        del absent["sculpt_resolution"]
        unset = part("box", None)
        self.assertIsNone(unset["sculpt_resolution"])
        base = clay_mesh.clay_base(unset)
        self.assertIsNotNone(base)
        self.assertEqual(base["levels"], sculpt.DEFAULT_RESOLUTION)
        self.assertEqual(base, clay_mesh.clay_base(absent))
        # A set-but-wrong fineness is still refused plainly.
        self.assertIsNone(clay_mesh.clay_base(part("box", 5)))
        self.assertIsNone(clay_mesh.clay_base(part("box", "3")))

    def test_exporter_names_the_two_matching_settings(self):
        from skullpt import blender_export
        tail = blender_export._BUILD_TEMPLATE_TAIL
        clay = tail[tail.index("def _subdivide_clay"):]
        clay = clay[:clay.index("def _clay_arrays")]
        self.assertIn("subdiv.use_limit_surface = round_clay", clay)
        self.assertIn("subdiv.quality = max(3, levels)", clay)


class ClayStrokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = clay_mesh.clay_base(sphere(2))
        cls.top = max(range(len(cls.base["vertices_m"])),
                      key=lambda i: cls.base["vertices_m"][i][2])

    def test_every_tool_deforms_the_clay(self):
        strokes = {
            "pull": PULL,
            "push": {**PULL, "tool": "push"},
            "carve": {**PULL, "tool": "carve"},
            "crease": {"tool": "crease", "from_cm": [30, 45, 140],
                       "to_cm": [70, 45, 140], "radius_cm": 12,
                       "strength_cm": 4},
            "smooth": {"tool": "smooth", "at_cm": [50, 45, 150],
                       "radius_cm": 20, "amount": 0.5},
            "detail": {"tool": "detail", "at_cm": [50, 45, 150],
                       "radius_cm": 25, "strength_cm": 2},
        }
        self.assertEqual(tuple(strokes), sculpt.TOOLS)
        for tool, stroke in strokes.items():
            got = clay_mesh.apply_strokes(self.base, [stroke])
            self.assertGreater(got["changed_vertices"], 0, tool)
            self.assertGreater(got["max_displacement_cm"], 0, tool)
            self.assertEqual(got["applied_strokes"], (0,), tool)
            self.assertEqual(got["applied_count"], 1, tool)
            self.assertEqual(len(got["vertices_cm"]),
                             len(self.base["vertices_m"]), tool)
        # Pull lifts the pole the authored strength; push presses it in.
        pulled = clay_mesh.apply_strokes(self.base, [PULL])
        self.assertAlmostEqual(
            pulled["vertices_cm"][self.top][2], 155.0, places=6)
        pushed = clay_mesh.apply_strokes(
            self.base, [{**PULL, "tool": "push"}])
        self.assertAlmostEqual(
            pushed["vertices_cm"][self.top][2], 145.0, places=6)

    def test_strokes_sum_against_the_base_in_order(self):
        # The same stroke twice moves the pole twice as far: each is
        # measured on the undeformed clay, never on the other's
        # surface, which is what the Blender merge does.
        got = clay_mesh.apply_strokes(self.base, [PULL, dict(PULL)])
        self.assertAlmostEqual(got["vertices_cm"][self.top][2], 160.0,
                               places=6)
        self.assertEqual(got["applied_strokes"], (0, 1))

    def test_invalid_strokes_are_skipped(self):
        bad = [{"tool": "melt", "at_cm": [50, 45, 150], "radius_cm": 20,
                "strength_cm": 5},
               {"tool": "pull", "at_cm": [50, 45], "radius_cm": 20,
                "strength_cm": 5},
               {"tool": "pull", "at_cm": [50, 45, 150], "radius_cm": -1,
                "strength_cm": 5},
               "not a stroke"]
        got = clay_mesh.apply_strokes(self.base, bad + [PULL])
        self.assertEqual(got["applied_strokes"], (4,))
        self.assertEqual(got["applied_count"], 1)
        alone = clay_mesh.apply_strokes(self.base, [PULL])
        self.assertEqual(got["vertices_cm"], alone["vertices_cm"])
        empty = clay_mesh.apply_strokes(self.base, bad)
        self.assertEqual(empty["changed_vertices"], 0)
        self.assertEqual(empty["max_displacement_cm"], 0.0)

    def test_delta_cache_recomputes_only_the_edited_stroke(self):
        cache = {}
        with mock.patch.object(sculpt, "sculpt_delta",
                               wraps=sculpt.sculpt_delta) as delta:
            first = clay_mesh.apply_strokes(self.base, [PULL], cache)
            again = clay_mesh.apply_strokes(
                self.base, [copy.deepcopy(PULL)], cache)
            self.assertEqual(delta.call_count, 1)
            edited = clay_mesh.apply_strokes(
                self.base, [{**PULL, "strength_cm": 6}], cache)
            self.assertEqual(delta.call_count, 2)
        self.assertEqual(first["vertices_cm"], again["vertices_cm"])
        self.assertEqual(len(cache), 2)
        self.assertTrue(all(isinstance(key, str) for key in cache))
        self.assertAlmostEqual(edited["vertices_cm"][self.top][2], 156.0,
                               places=6)
        # A cached replay is the uncached clay, vertex for vertex.
        self.assertEqual(
            clay_mesh.apply_strokes(self.base, [PULL], cache)["vertices_cm"],
            clay_mesh.apply_strokes(self.base, [PULL])["vertices_cm"])

    def test_version_is_deterministic_and_moves_with_the_clay(self):
        other = {**PULL, "at_cm": [50, 45, 30]}
        version = clay_mesh.mesh_version(self.base, [PULL, other])
        rebuilt = clay_mesh.clay_base(sphere(2))
        self.assertEqual(rebuilt["identity"], self.base["identity"])
        self.assertEqual(
            clay_mesh.mesh_version(rebuilt, copy.deepcopy([PULL, other])),
            version)
        self.assertNotEqual(                    # edited stroke
            clay_mesh.mesh_version(
                self.base, [{**PULL, "strength_cm": 6}, other]), version)
        self.assertNotEqual(                    # removed stroke
            clay_mesh.mesh_version(self.base, [PULL]), version)
        self.assertNotEqual(                    # reordered strokes
            clay_mesh.mesh_version(self.base, [other, PULL]), version)
        self.assertNotEqual(                    # another level
            clay_mesh.mesh_version(clay_mesh.clay_base(sphere(1)),
                                   [PULL, other]), version)
        self.assertNotEqual(                    # moved part
            clay_mesh.clay_base(
                part("sphere", 2, min=[11, 20, 30],
                     size=[80, 50, 120]))["identity"],
            self.base["identity"])


class ViewportMeshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = clay_mesh.clay_base(sphere(2))

    def test_mesh_dict_is_the_viewport_shape(self):
        mesh = clay_mesh.viewport_mesh(self.base, [PULL])
        self.assertEqual(mesh["id"], "sphere")
        self.assertEqual(mesh["shape"], "sphere")
        self.assertEqual(mesh["levels"], 2)
        self.assertEqual(mesh["faces"], self.base["faces"])
        self.assertEqual(mesh["applied_strokes"], (0,))
        self.assertGreater(mesh["changed_vertices"], 0)
        self.assertAlmostEqual(mesh["max_displacement_cm"], 5.0, places=6)
        self.assertAlmostEqual(mesh["bounds"]["max"][2], 155.0, places=6)
        self.assertEqual(mesh["version"],
                         clay_mesh.mesh_version(self.base, [PULL]))
        # Smooth shading, retained arrays, fan triangles.
        self.assertEqual(len(mesh["render_vertices"]),
                         len(mesh["vertices_cm"]))
        self.assertEqual(len(mesh["vertex_bytes"]),
                         len(mesh["render_vertices"]) * 12)
        self.assertEqual(len(mesh["normal_bytes"]),
                         len(mesh["render_normals"]) * 12)
        self.assertEqual(mesh["index_count"], len(self.base["faces"]) * 6)
        self.assertEqual(len(mesh["index_bytes"]), mesh["index_count"] * 4)

    def test_unbrushed_clay_and_a_callers_version(self):
        mesh = clay_mesh.viewport_mesh(self.base, version="mine")
        self.assertEqual(mesh["version"], "mine")
        self.assertEqual(mesh["applied_strokes"], ())
        self.assertEqual(mesh["changed_vertices"], 0)
        self.assertEqual(mesh["max_displacement_cm"], 0.0)
        for got, want in zip(mesh["bounds"]["min"] + mesh["bounds"]["max"],
                             [10, 20, 30, 90, 70, 150]):
            self.assertAlmostEqual(got, want, places=6)

    def test_box_clay_keeps_its_crease_in_the_arrays(self):
        mesh = clay_mesh.viewport_mesh(clay_mesh.clay_base(part("box", 2)))
        # Creased vertices duplicate in the render arrays only; the
        # clay vertices themselves are untouched.
        self.assertGreater(len(mesh["render_vertices"]),
                           len(mesh["vertices_cm"]))
        self.assertEqual(len(mesh["vertices_cm"]), 98)

    def test_cached_topology_deform_equals_a_fresh_rebuild(self):
        # The crease clustering is done once per base identity; a
        # stroke after that recomputes only positions and normals.
        # For a stroke that crosses no crease angle that must be the
        # fresh render_arrays of the deformed clay, not an
        # approximation of it.
        clay_mesh._RENDER_TOPOLOGIES.clear()
        with mock.patch.object(smooth_shading, "render_topology",
                               wraps=smooth_shading.render_topology) as made:
            clay_mesh.viewport_mesh(self.base)
            mesh = clay_mesh.viewport_mesh(self.base, [PULL])
            again = clay_mesh.viewport_mesh(
                self.base, [{**PULL, "strength_cm": 7}])
            self.assertEqual(made.call_count, 1)
        self.assertGreater(mesh["changed_vertices"], 0)
        self.assertNotEqual(again["vertices_cm"], mesh["vertices_cm"])
        triangles = [(face[0], face[i], face[i + 1])
                     for face in self.base["faces"]
                     for i in range(1, len(face) - 1)]
        fresh = smooth_shading.render_arrays(
            mesh["vertices_cm"], triangles,
            smooth_shading.angle_for_shape("sphere"))
        self.assertEqual(mesh["render_vertices"],
                         fresh["render_vertices"])
        self.assertEqual(mesh["index_bytes"], fresh["index_bytes"])
        self.assertEqual(mesh["index_count"], fresh["index_count"])
        self.assertEqual(mesh["vertex_bytes"], fresh["vertex_bytes"])
        self.assertEqual(len(mesh["render_normals"]),
                         len(fresh["render_normals"]))
        worst = max(abs(got[axis] - want[axis])
                    for got, want in zip(mesh["render_normals"],
                                         fresh["render_normals"])
                    for axis in range(3))
        self.assertLessEqual(worst, 1e-9)

    def test_a_stroke_keeps_mechanical_edges_and_shard_facets(self):
        def split_rows(mesh):
            # Render rows at one place carrying different normals:
            # a crease that survived the deform.
            grouped = {}
            for vertex, normal in zip(mesh["render_vertices"],
                                      mesh["render_normals"]):
                grouped.setdefault(vertex, set()).add(normal)
            return [normals for normals in grouped.values()
                    if len(normals) > 1]

        box = clay_mesh.clay_base(part("box", 2))
        clay_mesh.viewport_mesh(box)            # prime the topology
        bent = clay_mesh.viewport_mesh(box, [
            {"tool": "pull", "at_cm": [0, 0, 100], "radius_cm": 25,
             "strength_cm": 4}])
        self.assertGreater(bent["changed_vertices"], 0)
        self.assertGreater(len(bent["render_vertices"]),
                           len(bent["vertices_cm"]))
        self.assertTrue(split_rows(bent))

        shard = clay_mesh.clay_base(cases(2)[-1])
        top = [v * 100 for v in max(shard["vertices_m"],
                                    key=lambda v: v[2])]
        bent = clay_mesh.viewport_mesh(shard, [
            {"tool": "pull", "at_cm": top, "radius_cm": 30,
             "strength_cm": 4}])
        self.assertGreater(bent["changed_vertices"], 0)
        # Angle 0, shaded fresh: the bent triangles split into
        # facets of their own, so a stroked shard has more render
        # rows than the same shard unbrushed, never fewer.
        self.assertGreater(
            len(bent["render_vertices"]),
            len(clay_mesh.viewport_mesh(shard)["render_vertices"]))
        self.assertTrue(split_rows(bent))


if __name__ == "__main__":
    unittest.main()
