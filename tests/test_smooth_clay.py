"""Clay shades like a sculpt, not a facet grid.

Joshua's 2026-12-15 correction: the clay bodies were "way to
blocky" against the smooth Blender sculpt video he showed.  Three
causes, three guards here: flat per-triangle viewport normals,
coarse round tessellation, and SIMPLE clay subdivision keeping
every original facet planar in Blender.
"""
from __future__ import annotations

import json
import math
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

from skullpt import blender_export, live_sculpt, qtbench, smooth_shading
from skullpt.viewer import part_box
from tests.test_live_sculpt import clay_desc, task, write_stroke


def mesh(shape, size=(50, 50, 80), **extra):
    part = {"id": "p", "type": "x", "shape": shape,
            "position_cm": [0, 0, 0], "size_cm": list(size), **extra}
    return qtbench.mesh_for_box(part_box(part, 0), part)


def normals_by_position(row):
    grouped = defaultdict(list)
    for vertex, normal in zip(row["render_vertices"],
                              row["render_normals"]):
        grouped[tuple(round(v, 3) for v in vertex)].append(normal)
    return grouped


class ViewportShadingTests(unittest.TestCase):
    def test_sphere_is_one_continuous_surface(self):
        body = mesh("sphere", (60, 60, 60))
        grouped = normals_by_position(body)
        # No split vertices anywhere: shading interpolates across
        # every edge, so no facet can take its own flat value.
        self.assertTrue(all(len(rows) == 1 for rows in grouped.values()))
        # Normals point out of the surface, not out of a facet.
        for vertex, normal in zip(body["render_vertices"],
                                  body["render_normals"]):
            out = [vertex[i] - 30.0 for i in range(3)]
            length = math.sqrt(sum(v * v for v in out))
            dot = sum(out[i] / length * normal[i] for i in range(3))
            self.assertGreater(dot, 0.999)
        # A silhouette finer than the old 24 segments.
        self.assertGreater(len(body["tris"]), 2000)
        self.assertEqual(body["bounds"]["min"], [0.0, 0.0, 0.0])
        self.assertEqual(body["bounds"]["max"], [60.0, 60.0, 60.0])

    def test_box_keeps_six_crisp_faces(self):
        body = mesh("box")
        self.assertEqual(len(body["render_vertices"]), 24)
        for normal in body["render_normals"]:
            self.assertEqual(sorted(abs(v) for v in normal),
                             [0.0, 0.0, 1.0])

    def test_cylinder_wall_smooth_rims_crisp(self):
        grouped = normals_by_position(mesh("cylinder"))
        rim = [rows for at, rows in grouped.items()
               if at[2] in (0.0, 80.0) and len(rows) == 2]
        self.assertEqual(len(rim), 96)  # every rim vertex, two normals
        for rows in rim:
            self.assertTrue(any(abs(n[2]) == 1.0 for n in rows))

    def test_shard_stays_faceted_on_purpose(self):
        body = mesh("shard", (40, 40, 90))
        grouped = normals_by_position(body)
        self.assertTrue(any(len(rows) > 2 for rows in grouped.values()))
        self.assertEqual(smooth_shading.angle_for_shape("shard"), 0.0)

    def test_render_vertices_are_the_mesh_vertices(self):
        # Shading only: nothing is moved, added, or smoothed away.
        body = mesh("sphere")
        drawn = {tuple(round(v, 4) for v in vertex)
                 for tri in body["tris"] for vertex in tri}
        self.assertEqual({tuple(round(v, 4) for v in vertex)
                          for vertex in body["render_vertices"]}, drawn)
        self.assertEqual(len(body["vertex_bytes"]),
                         len(body["render_vertices"]) * 12)
        self.assertEqual(body["index_count"] % 3, 0)


class BlenderClayTests(unittest.TestCase):
    def test_round_clay_is_catmull_clark_mechanical_stays_simple(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = blender_export.generate_script(
                clay_desc(), Path(tmp), "smooth-clay-test")
        compile(script, "build", "exec")
        clay = script[script.index("def _subdivide_clay"):]
        clay = clay[:clay.index("def _clay_arrays")]
        self.assertIn('"CATMULL_CLARK" if round_clay else "SIMPLE"', clay)
        for shape in ("sphere", "cylinder", "lathe", "tube", "swirl"):
            self.assertIn(f'"{shape}"', clay)
        self.assertNotIn('"box"', clay.split("round_clay =")[1]
                         .split(")")[0])
        # Authored bounds survive Catmull-Clark shrinkage.
        self.assertIn("before[1][i] - before[0][i]", clay)
        # The base artifact names its shape for the crease rule.
        self.assertIn('"shape": part.get("shape", "")', script)

    def test_live_box_clay_creases_and_old_bases_still_load(self):
        vertices = [[x, y, z] for z in (0.0, 0.5)
                    for y in (0.0, 0.5) for x in (0.0, 0.5)]
        faces = [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4],
                 [2, 6, 7, 3], [1, 3, 7, 5], [0, 4, 6, 2]]
        with tempfile.TemporaryDirectory() as tmp:
            for shape in ("box", None):
                attempt = Path(tmp) / (shape or "old")
                digest = live_sculpt.base_digest(vertices, faces)
                path = (attempt / "swarm" / "sculpt-pull-form"
                        / live_sculpt.base_filename("body"))
                path.parent.mkdir(parents=True)
                row = {"schema": 1, "kind": "sculpt_base",
                       "part_id": "body", "base_sha256": digest,
                       "vertices_m": vertices, "faces": faces}
                if shape:
                    row["shape"] = shape
                path.write_text(json.dumps(row), encoding="utf-8")
                write_stroke(attempt, "sculpt-pull-form", 0,
                             {7: [0.0, 0.0, 0.05]}, digest)
                clay = live_sculpt.LiveSculptCache().meshes(
                    attempt, {"tasks": [task(0, "sculpt-pull-form")]})
                body = clay["body"]
                # Blender's vertices, exactly, stroke included.
                self.assertEqual(body["vertices_cm"][7], [50.0, 50.0, 55.0])
                self.assertEqual(len(body["vertices_cm"]), 8)
                # Corners crease: more render rows than clay vertices.
                self.assertGreater(len(body["render_vertices"]), 8)


if __name__ == "__main__":
    unittest.main()
