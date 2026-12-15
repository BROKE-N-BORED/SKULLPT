"""SKULLPT v1.19 tests: car-body shapes (C1-C5).

Ordered by Joshua 2026-11-30 after the v2 Mustang job proved the
old vocabulary could not say "car": boxes and ellipsoids only, no
side silhouette, no cuts. C1 adds the profile extrusion (a 2D side
silhouette swept along the width, with an optional taper), C2
boolean subtract (cutters cut out of their part - wheel arches,
grille openings), C3 makes bevel_cm reach every shape instead of
only box/extrude, C4 adds the wedge prism, and C5 keeps the
triangle estimates and the repeat/mirror expansion honest for the
new vocabulary (cutters ride their part; a mirrored profile flips
its silhouette; a mirrored wedge swaps its high edge).

Backend tests run everywhere. The real-Blender cycle runs only
where a Blender binary is found (DESIGNSHELL_BLENDER included).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from skullpt import blender_export, description as desc_mod  # noqa: E402
from skullpt import expand as expand_mod  # noqa: E402
from skullpt import viewer as viewer_mod  # noqa: E402


def _desc(parts, **kw):
    base = {"name": "T", "kind": "scene", "parts": parts}
    base.update(kw)
    return base


PROFILE = [[0, 8], [120, 8], [150, 30], [140, 52], [60, 58], [10, 40]]


def _profile_part(**kw):
    part = {"id": "body", "type": "body shell", "shape": "profile",
            "profile_cm": [list(p) for p in PROFILE],
            "size_cm": [150, 120, 58], "position_cm": [0, 0, 0]}
    part.update(kw)
    return part


# ------------------------------------------------------------ version


class VersionTests(unittest.TestCase):
    """v1.19 everywhere."""

    def test_version_is_119(self):
        from skullpt import __version__

        self.assertEqual(__version__, "1.19")
        self.assertIn("v1.19", (ROOT / "README.md").read_text())
        self.assertIn("## v1.19", (ROOT / "CHANGELOG.md").read_text())
        self.assertIn("v1.19", (ROOT / "DESIGN.md").read_text())

    def test_changelog_names_the_round(self):
        text = (ROOT / "CHANGELOG.md").read_text()
        section = text.split("## v1.19", 1)[1].split("## v1.18", 1)[0]
        for item in ("C1", "C2", "C3", "C4", "C5"):
            self.assertIn(item, section)


# ------------------------------------------------- C1: profile shape


class ProfileValidationTests(unittest.TestCase):
    def test_good_profile_validates(self):
        self.assertEqual(desc_mod.validate(_desc([_profile_part()])), [])

    def test_profile_needs_at_least_three_points(self):
        part = _profile_part(profile_cm=[[0, 0], [10, 10]])
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("profile_cm" in p for p in problems))

    def test_profile_points_are_pairs_of_numbers(self):
        part = _profile_part(profile_cm=[[0, 0], [10, "x"], [5, 9]])
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("profile_cm" in p for p in problems))

    def test_taper_must_be_two_positive_numbers(self):
        for bad in ([1.0], [1.0, 0], [1.0, -0.5], "wide"):
            part = _profile_part(taper=bad)
            problems = desc_mod.validate(_desc([part]))
            self.assertTrue(any("taper" in p for p in problems), bad)
        ok = _profile_part(taper=[1.0, 0.85])
        self.assertEqual(desc_mod.validate(_desc([ok])), [])


class WedgeValidationTests(unittest.TestCase):
    def test_wedge_validates_with_size_only(self):
        part = {"id": "splitter", "type": "splitter", "shape": "wedge",
                "size_cm": [30, 140, 6], "position_cm": [400, 20, 4]}
        self.assertEqual(desc_mod.validate(_desc([part])), [])

    def test_flip_x_must_be_a_bool(self):
        part = {"id": "ramp", "type": "ramp", "shape": "wedge",
                "size_cm": [30, 50, 8], "position_cm": [0, 0, 0],
                "flip_x": "yes"}
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("flip_x" in p for p in problems))


# ------------------------------------------------- C2: boolean cuts


class SubtractValidationTests(unittest.TestCase):
    def test_good_cutters_validate(self):
        part = _profile_part(subtract=[
            {"shape": "cylinder", "position_cm": [40, 60, 30],
             "radius_cm": 34, "depth_cm": 130, "axis": "y"},
            {"shape": "box", "position_cm": [140, 40, 20],
             "size_cm": [12, 40, 18]},
            {"shape": "profile", "position_cm": [10, -5, 0],
             "profile_cm": [[0, 0], [30, 0], [30, 20], [0, 20]],
             "width_cm": 130},
        ])
        self.assertEqual(desc_mod.validate(_desc([part])), [])

    def test_unknown_cutter_shape_rejected(self):
        part = _profile_part(subtract=[{"shape": "cone",
                                        "position_cm": [0, 0, 0]}])
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("subtract[0].shape" in p for p in problems))

    def test_cylinder_cutter_needs_radius_depth_and_known_axis(self):
        part = _profile_part(subtract=[
            {"shape": "cylinder", "position_cm": [0, 0, 0], "axis": "w"}])
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("radius_cm" in p for p in problems))
        self.assertTrue(any("depth_cm" in p for p in problems))
        self.assertTrue(any("axis" in p for p in problems))

    def test_box_cutter_needs_size(self):
        part = _profile_part(subtract=[{"shape": "box",
                                        "position_cm": [0, 0, 0]}])
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("size_cm" in p for p in problems))

    def test_profile_cutter_needs_profile_and_width(self):
        part = _profile_part(subtract=[{"shape": "profile",
                                        "position_cm": [0, 0, 0]}])
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("profile_cm" in p for p in problems))
        self.assertTrue(any("width_cm" in p for p in problems))

    def test_subtract_must_be_a_list(self):
        part = _profile_part(subtract={"shape": "box"})
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("subtract must be a list" in p for p in problems))


# ------------------------------------------------- C5: estimates


class EstimateTests(unittest.TestCase):
    def test_profile_estimate_is_4n_minus_4(self):
        self.assertEqual(desc_mod.estimate_triangles(_profile_part()),
                         4 * len(PROFILE) - 4)

    def test_wedge_estimate_is_8(self):
        part = {"id": "w", "type": "x", "shape": "wedge",
                "size_cm": [10, 10, 10], "position_cm": [0, 0, 0]}
        self.assertEqual(desc_mod.estimate_triangles(part), 8)

    def test_description_total_counts_new_shapes(self):
        desc = _desc([_profile_part(),
                      {"id": "w", "type": "x", "shape": "wedge",
                       "size_cm": [10, 10, 10], "position_cm": [0, 0, 0]}])
        self.assertEqual(desc_mod.estimate_description_triangles(desc),
                         4 * len(PROFILE) - 4 + 8)


# ------------------------------------------------- C5: expansion


class ExpansionTests(unittest.TestCase):
    def test_repeat_offsets_cutters_with_the_part(self):
        part = _profile_part(
            repeat={"count": 2, "step_cm": [200, 0, 0]},
            subtract=[{"shape": "cylinder", "position_cm": [40, 60, 30],
                       "radius_cm": 34, "depth_cm": 130, "axis": "y"}])
        copies = expand_mod.expand_part(part)
        self.assertEqual(len(copies), 2)
        self.assertEqual(copies[1]["subtract"][0]["position_cm"],
                         [240, 60, 30])

    def test_mirror_reflects_a_cylinder_cutter_centre(self):
        part = _profile_part(
            mirror={"axis": "y", "at_cm": 96},
            subtract=[{"shape": "cylinder", "position_cm": [40, 60, 30],
                       "radius_cm": 34, "depth_cm": 130, "axis": "y"}])
        copies = expand_mod.expand_part(part)
        mirrored = [c for c in copies if c["id"].endswith("_mirrored")]
        self.assertEqual(len(mirrored), 1)
        self.assertEqual(mirrored[0]["subtract"][0]["position_cm"],
                         [40, 2 * 96 - 60, 30])

    def test_mirror_flips_a_profile_silhouette_on_x_only(self):
        part = _profile_part(mirror={"axis": "x", "at_cm": 300})
        copies = expand_mod.expand_part(part)
        mirrored = [c for c in copies if c["id"].endswith("_mirrored")][0]
        xs = [p[0] for p in mirrored["profile_cm"]]
        self.assertEqual(sorted(xs),
                         sorted(150 - p[0] for p in PROFILE))
        part_y = _profile_part(mirror={"axis": "y", "at_cm": 96})
        mirrored_y = [c for c in expand_mod.expand_part(part_y)
                      if c["id"].endswith("_mirrored")][0]
        self.assertEqual(mirrored_y["profile_cm"],
                         [list(p) for p in PROFILE])

    def test_mirror_toggles_wedge_flip_on_x(self):
        part = {"id": "ramp", "type": "ramp", "shape": "wedge",
                "size_cm": [30, 50, 8], "position_cm": [0, 0, 0],
                "mirror": {"axis": "x", "at_cm": 100}}
        copies = expand_mod.expand_part(part)
        mirrored = [c for c in copies if c["id"].endswith("_mirrored")][0]
        self.assertTrue(mirrored["flip_x"])


# ------------------------------------------------- payload + script


class PayloadScriptTests(unittest.TestCase):
    def setUp(self):
        self.desc = _desc([
            _profile_part(taper=[1.0, 0.9], subtract=[
                {"shape": "cylinder", "position_cm": [40, 60, 30],
                 "radius_cm": 34, "depth_cm": 130, "axis": "y"}]),
            {"id": "splitter", "type": "splitter", "shape": "wedge",
             "size_cm": [30, 140, 6], "position_cm": [140, -10, 2],
             "flip_x": True},
        ])
        self.script = blender_export.generate_script(
            self.desc, Path("/tmp/o"), "t")

    def test_script_compiles(self):
        compile(self.script, "gen", "exec")

    def test_new_builders_and_boolean_pass_present(self):
        for token in ("build_profile", "build_wedge", "BOOLEAN",
                      "DS_CUTS", '"EXACT"'):
            self.assertIn(token, self.script)

    def test_payload_carries_taper_flip_and_cutters(self):
        self.assertIn("'taper': [1.0, 0.9]", self.script)
        self.assertIn("'flip_x': True", self.script)
        self.assertIn("'radius_cm': 34", self.script)


class ViewportPreviewTests(unittest.TestCase):
    """The Render window preview draws the new shapes too (C1/C4)."""

    def test_profile_preview_bounds_follow_the_silhouette(self):
        from skullpt import qtbench

        box = viewer_mod.part_box(_profile_part(), 0)
        mesh = qtbench.mesh_for_box(box, {"id": "body"})
        self.assertEqual(mesh["bounds"]["max"][0], 150.0)
        self.assertEqual(mesh["bounds"]["max"][2], 58.0)
        self.assertGreater(len(mesh["tris"]), 12)

    def test_wedge_preview_is_a_prism(self):
        from skullpt import qtbench

        part = {"id": "w", "type": "x", "shape": "wedge",
                "size_cm": [30, 50, 8], "position_cm": [0, 0, 0]}
        box = viewer_mod.part_box(part, 0)
        mesh = qtbench.mesh_for_box(box, {"id": "w"})
        self.assertEqual(len(mesh["tris"]), 8)


# ------------------------------------------------- end to end


@unittest.skipUnless(blender_export.find_blender()
                     and not os.environ.get("DESIGNSHELL_SKIP_E2E"),
                     "Blender not installed on this machine (or e2e skipped)")
class CarBodyEndToEndTests(unittest.TestCase):
    def _build(self, tmp, desc):
        outputs = blender_export.export_blender_scene(desc, Path(tmp))
        stats = json.loads((Path(tmp) / "t.stats.json").read_text())
        return outputs, stats

    def test_profile_wedge_and_arch_cut_build_for_real(self):
        body = _profile_part(subtract=[
            {"shape": "cylinder", "position_cm": [45, 60, 8],
             "radius_cm": 30, "depth_cm": 130, "axis": "y"}])
        wedge = {"id": "splitter", "type": "splitter", "shape": "wedge",
                 "size_cm": [30, 140, 6], "position_cm": [140, -10, 2]}
        uncut = _profile_part()
        with tempfile.TemporaryDirectory() as tmp:
            outputs, stats = self._build(tmp, _desc([body, wedge]))
            self.assertIn("t.glb", outputs)
            # the wedge is exactly its 8 triangles
            self.assertEqual(stats["parts"]["splitter"]["tris"], 8)
            cut_tris = stats["parts"]["body"]["tris"]
            # no cutter object survives into the stats
            self.assertFalse(any(k.startswith("__cut_")
                                 for k in stats["parts"]))
        with tempfile.TemporaryDirectory() as tmp:
            _, plain = self._build(tmp, _desc([uncut]))
            plain_tris = plain["parts"]["body"]["tris"]
        # the uncut prism is exactly the estimate; the arch cut adds
        # the hole's inner wall, so the cut body has more triangles
        self.assertEqual(plain_tris, 4 * len(PROFILE) - 4)
        self.assertGreater(cut_tris, plain_tris + 30)

    def test_bevel_now_reaches_a_cylinder(self):
        plain = {"id": "can", "type": "can", "shape": "cylinder",
                 "size_cm": [20, 20, 30], "position_cm": [0, 0, 0]}
        beveled = dict(plain, bevel_cm=1.5)
        with tempfile.TemporaryDirectory() as tmp:
            _, stats_plain = self._build(tmp, _desc([plain]))
        with tempfile.TemporaryDirectory() as tmp:
            _, stats_bev = self._build(tmp, _desc([beveled]))
        self.assertGreater(stats_bev["parts"]["can"]["tris"],
                           stats_plain["parts"]["can"]["tris"])


if __name__ == "__main__":
    unittest.main()
