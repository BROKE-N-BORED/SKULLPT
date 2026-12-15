"""Parts-physics tests (P2-14): the optional per-part `physics`
block - material-class densities, solid/shell mass from the built
mesh, assembly mounts - plus the physics stage that writes mass,
centroid and material into the exported GLB as node extras and
reports the assembly's total mass, CG and axle split.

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
from skullpt import gameready, physics as phys_mod  # noqa: E402


def _desc(parts, **kw):
    base = {"name": "T", "kind": "scene", "parts": parts}
    base.update(kw)
    return base


def _part(pid, **kw):
    part = {"id": pid, "type": "prop", "shape": "box",
            "size_cm": [10, 10, 10], "position_cm": [0, 0, 0]}
    part.update(kw)
    return part


def _phys(**kw):
    base = {"material_class": "steel"}
    base.update(kw)
    return base


# ------------------------------------------------------- density table


class DensityTableTests(unittest.TestCase):
    def test_review_classes_carry_the_review_densities(self):
        # section 7.2.1 of the chief-designer review, kg/m^3
        table = phys_mod.DENSITIES_KG_M3
        for cls, density in (("steel", 7850), ("cast_iron", 7200),
                             ("aluminium", 2700), ("glass", 2500),
                             ("carbon_fibre", 1600), ("rubber", 1150),
                             ("plastic", 1050)):
            self.assertEqual(table[cls], density, cls)


# ---------------------------------------------------------- validation


class PhysicsValidationTests(unittest.TestCase):
    def test_no_physics_block_is_valid(self):
        self.assertEqual(desc_mod.validate(_desc([_part("a")])), [])

    def test_good_block_is_valid(self):
        part = _part("a", physics=_phys(form="shell", wall_mm=1.0))
        self.assertEqual(desc_mod.validate(_desc([part])), [])

    def test_damage_and_aging_objects_are_valid(self):
        part = _part("a", physics=_phys(
            form="shell", wall_mm=1.0,
            damage={"crush_class": "survival_cell", "gauge_mm": 2.0},
            aging={"corrosion_zone": "cabin_dry"}))
        self.assertEqual(desc_mod.validate(_desc([part])), [])

    def test_damage_that_is_not_an_object_is_a_problem(self):
        part = _part("a", physics=_phys(
            form="shell", wall_mm=1.0, damage="crumples"))
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("damage" in p for p in problems), problems)

    def test_aging_that_is_not_an_object_is_a_problem(self):
        part = _part("a", physics=_phys(
            form="shell", wall_mm=1.0, aging=["rust"]))
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("aging" in p for p in problems), problems)

    def test_unknown_material_class_is_a_problem(self):
        part = _part("a", physics=_phys(material_class="unobtanium"))
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("material_class" in p for p in problems),
                        problems)

    def test_negative_wall_is_a_problem(self):
        part = _part("a", physics=_phys(form="shell", wall_mm=-1.0))
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("wall_mm" in p for p in problems), problems)

    def test_shell_needs_a_wall(self):
        part = _part("a", physics=_phys(form="shell"))
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("wall_mm" in p for p in problems), problems)

    def test_wall_on_a_solid_is_a_problem(self):
        part = _part("a", physics=_phys(wall_mm=1.0))
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("wall_mm" in p for p in problems), problems)

    def test_block_with_no_density_source_is_a_problem(self):
        part = _part("a", physics={"form": "solid"})
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("material_class" in p for p in problems),
                        problems)

    def test_density_override_needs_no_class(self):
        part = _part("a", physics={"density_kg_m3": 5000})
        self.assertEqual(desc_mod.validate(_desc([part])), [])

    def test_mass_override_needs_no_class(self):
        part = _part("a", physics={"mass_kg": 3.5})
        self.assertEqual(desc_mod.validate(_desc([part])), [])

    def test_mount_to_a_missing_part_is_a_problem(self):
        part = _part("a", physics=_phys(mount={"parent": "ghost",
                                               "at": [0, 0, 0]}))
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("mount.parent" in p for p in problems),
                        problems)

    def test_mount_to_self_is_a_cycle(self):
        part = _part("a", physics=_phys(mount={"parent": "a"}))
        problems = desc_mod.validate(_desc([part]))
        self.assertTrue(any("itself" in p or "cycle" in p
                            for p in problems), problems)

    def test_mount_cycle_of_two_is_a_problem(self):
        a = _part("a", physics=_phys(mount={"parent": "b"}))
        b = _part("b", physics=_phys(mount={"parent": "a"}))
        problems = desc_mod.validate(_desc([a, b]))
        self.assertTrue(any("cycle" in p for p in problems), problems)

    def test_mount_cycle_of_three_is_a_problem(self):
        parts = [_part(pid, physics=_phys(mount={"parent": parent}))
                 for pid, parent in (("a", "c"), ("b", "a"), ("c", "b"))]
        problems = desc_mod.validate(_desc(parts))
        self.assertTrue(any("cycle" in p for p in problems), problems)

    def test_mount_chain_is_valid(self):
        parts = [_part("body"),
                 _part("hub", physics=_phys(mount={"parent": "body"})),
                 _part("wheel", physics=_phys(mount={"parent": "hub"}))]
        self.assertEqual(desc_mod.validate(_desc(parts)), [])

    def test_mount_at_must_be_a_vec3(self):
        body = _part("body")
        part = _part("a", physics=_phys(mount={"parent": "body",
                                               "at": [1, 2]}))
        problems = desc_mod.validate(_desc([body, part]))
        self.assertTrue(any("mount.at" in p for p in problems), problems)


# ----------------------------------------------------- mass from geometry


class ComputeTests(unittest.TestCase):
    def test_steel_cube_100mm_is_785kg(self):
        # the known-geometry case: a 100 mm steel cube is
        # 0.001 m^3 x 7850 kg/m^3 = 7.85 kg
        record = phys_mod.compute_part_physics(
            _phys(), {"volume_m3": 0.001, "area_m2": 0.06,
                      "centroid_m": [0.05, 0.05, 0.05]})
        self.assertAlmostEqual(record["mass_kg"], 7.85, places=3)
        self.assertEqual(record["mass_method"], "solid")
        self.assertEqual(record["centroid_m"], [0.05, 0.05, 0.05])

    def test_shell_panel_mass_is_area_times_wall(self):
        # 0.5 m^2 of 2 mm steel skin: 0.5 x 0.002 x 7850 = 7.85 kg -
        # and NOT the 39+ kg the panel's bounding volume would give
        record = phys_mod.compute_part_physics(
            _phys(form="shell", wall_mm=2.0),
            {"volume_m3": 0.005, "area_m2": 0.5,
             "centroid_m": [0, 0, 0]})
        self.assertAlmostEqual(record["mass_kg"], 7.85, places=3)
        self.assertEqual(record["mass_method"], "shell")
        self.assertAlmostEqual(record["effective_volume_m3"], 0.001,
                               places=6)

    def test_damage_and_aging_ride_into_the_record(self):
        # declared data is carried verbatim - the game reads a
        # part's crush class and corrosion zone off the record
        phys = _phys(form="shell", wall_mm=2.0,
                     damage={"crush_class": "front_crush",
                             "gauge_mm": 2.0},
                     aging={"corrosion_zone": "splash_zone"})
        record = phys_mod.compute_part_physics(
            phys, {"volume_m3": 0.005, "area_m2": 0.5,
                   "centroid_m": [0, 0, 0]})
        self.assertEqual(record["damage"]["crush_class"], "front_crush")
        self.assertEqual(record["aging"]["corrosion_zone"], "splash_zone")
        self.assertIn("front_crush", phys_mod.summary_line(phys))

    def test_no_damage_block_means_no_damage_key(self):
        record = phys_mod.compute_part_physics(
            _phys(), {"volume_m3": 0.001, "area_m2": 0.06,
                      "centroid_m": [0, 0, 0]})
        self.assertNotIn("damage", record)
        self.assertNotIn("aging", record)

    def test_mass_override_wins_over_geometry(self):
        record = phys_mod.compute_part_physics(
            _phys(mass_kg=3.25),
            {"volume_m3": 0.001, "area_m2": 0.06, "centroid_m": [0, 0, 0]})
        self.assertEqual(record["mass_kg"], 3.25)
        self.assertEqual(record["mass_method"], "override")

    def test_density_override_beats_the_table(self):
        record = phys_mod.compute_part_physics(
            {"density_kg_m3": 1000},
            {"volume_m3": 0.002, "area_m2": 0.1, "centroid_m": [0, 0, 0]})
        self.assertAlmostEqual(record["mass_kg"], 2.0, places=3)

    def test_parts_without_physics_are_listed_not_dropped(self):
        desc = _desc([_part("with", physics=_phys()), _part("without")])
        stats = {"parts": {"with": {"volume_m3": 0.001, "area_m2": 0.06,
                                    "centroid_m": [0, 0, 0]}}}
        computed = phys_mod.compute_physics(desc, stats)
        self.assertEqual(computed["no_physics"], ["without"])
        self.assertIn("with", computed["parts"])

    def test_physics_without_geometry_is_listed(self):
        desc = _desc([_part("with", physics=_phys())])
        computed = phys_mod.compute_physics(desc, {"parts": {}})
        self.assertEqual(computed["missing_geometry"], ["with"])
        self.assertEqual(computed["parts"], {})

    def test_mirror_copy_mounts_on_the_mirror_copy(self):
        wheel = _part("wheel_l", physics=_phys(
            mount={"parent": "hub_l", "at": [1, 2, 3]}),
            mirror={"axis": "y", "at_cm": 0})
        hub = _part("hub_l", physics=_phys(),
                    mirror={"axis": "y", "at_cm": 0})
        desc = _desc([hub, wheel])
        stats = {"parts": {pid: {"volume_m3": 0.001, "area_m2": 0.06,
                                 "centroid_m": [0, 0, 0]}
                           for pid in ("hub_l", "hub_l_mirrored",
                                       "wheel_l", "wheel_l_mirrored")}}
        computed = phys_mod.compute_physics(desc, stats)
        mount = computed["parts"]["wheel_l_mirrored"]["mount"]
        self.assertEqual(mount["parent"], "hub_l_mirrored")
        self.assertEqual(mount["declared_parent"], "hub_l")
        self.assertEqual(computed["parts"]["wheel_l"]["mount"]["parent"],
                         "hub_l")


# ------------------------------------------------------------ assembly


class AssemblyTests(unittest.TestCase):
    def _computed(self):
        return {"no_physics": [], "missing_geometry": [], "parts": {
            "wheel_f": {"mass_kg": 10.0, "centroid_m": [1.0, 0.0, 0.3],
                        "role": "wheel"},
            "wheel_r": {"mass_kg": 10.0, "centroid_m": [-1.0, 0.0, 0.3],
                        "role": "wheel"},
            "body": {"mass_kg": 80.0, "centroid_m": [0.1, 0.0, 0.5]},
        }}

    def test_total_and_cg(self):
        report = phys_mod.assembly_report(self._computed())
        self.assertEqual(report["total_mass_kg"], 100.0)
        # (10*1 + 10*(-1) + 80*0.1) / 100 = 0.08
        self.assertAlmostEqual(report["cg_m"][0], 0.08, places=4)
        self.assertAlmostEqual(report["cg_height_m"],
                               (10 * 0.3 + 10 * 0.3 + 80 * 0.5) / 100,
                               places=4)

    def test_axle_split_follows_the_cg(self):
        report = phys_mod.assembly_report(self._computed())
        axles = report["axles"]
        self.assertEqual(axles["wheelbase_m"], 2.0)
        # CG at 0.08 between rear -1 and front +1: (0.08+1)/2 = 0.54
        self.assertAlmostEqual(axles["front_mass_fraction"], 0.54,
                               places=4)
        self.assertAlmostEqual(axles["front_mass_kg"], 54.0, places=2)


# ------------------------------------------------------------ GLB extras


class GlbExtrasTests(unittest.TestCase):
    def _tiny_glb(self, path: Path):
        doc = {"asset": {"version": "2.0"},
               "nodes": [{"name": "cube", "mesh": 0},
                         {"name": "plain", "mesh": 0}],
               "meshes": [{"primitives": []}]}
        path.write_bytes(phys_mod._write_glb(doc, b"\x00" * 16))

    def test_extras_roundtrip_without_blender(self):
        with tempfile.TemporaryDirectory() as tmp:
            glb = Path(tmp) / "t.glb"
            self._tiny_glb(glb)
            computed = {"parts": {"cube": {
                "mass_kg": 7.85, "material_class": "steel",
                "centroid_m": [0.05, 0.05, 0.05]}}}
            landed = phys_mod.inject_glb_extras(glb, computed)
            self.assertEqual(landed, ["cube"])
            extras = phys_mod.read_glb_extras(glb)
            self.assertEqual(extras["cube"]["physics"]["mass_kg"], 7.85)
            self.assertNotIn("plain", extras)
            # the binary chunk survives the rewrite byte for byte
            _, bin_chunk = phys_mod._read_glb_json(glb.read_bytes())
            self.assertEqual(bin_chunk, b"\x00" * 16)

    def test_stage_is_none_without_physics(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(
                phys_mod.run_physics_stage(_desc([_part("a")]), tmp))


# ------------------------------------------------- end to end (Blender)


@unittest.skipUnless(blender_export.find_blender()
                     and not os.environ.get("DESIGNSHELL_SKIP_E2E"),
                     "Blender not installed on this machine (or e2e skipped)")
class PhysicsEndToEndTests(unittest.TestCase):
    def test_cube_and_panel_build_measure_and_land_in_the_glb(self):
        # a 10 cm steel cube (type floor: no default bevel, so the
        # measured volume is the exact 0.001 m^3) and a flat steel
        # shell panel whose mass must come from area x wall
        cube = {"id": "cube", "type": "floor", "shape": "box",
                "size_cm": [10, 10, 10], "position_cm": [0, 0, 0],
                "physics": {"material_class": "steel"}}
        panel = {"id": "panel", "type": "floor", "shape": "box",
                 "size_cm": [100, 50, 1], "position_cm": [30, 0, 0],
                 "physics": {"material_class": "steel", "form": "shell",
                             "wall_mm": 2.0}}
        desc = _desc([cube, panel], game_ready=True)
        with tempfile.TemporaryDirectory() as tmp:
            outputs = blender_export.export_blender_scene(desc, Path(tmp))
            self.assertIn("t.glb", outputs)
            stats = json.loads((Path(tmp) / "t.stats.json").read_text())
            self.assertAlmostEqual(stats["parts"]["cube"]["volume_m3"],
                                   0.001, places=5)
            report = phys_mod.run_physics_stage(desc, Path(tmp))
            self.assertIsNotNone(report)
            cube_rec = report["parts"]["cube"]
            self.assertAlmostEqual(cube_rec["mass_kg"], 7.85, places=2)
            self.assertEqual(cube_rec["centroid_m"], [0.05, 0.05, 0.05])
            panel_rec = report["parts"]["panel"]
            # panel surface: 2*(1*0.5 + 1*0.01 + 0.5*0.01) = 1.03 m^2
            # x 2 mm x 7850 = 16.171 kg
            self.assertAlmostEqual(panel_rec["mass_kg"], 16.171,
                                   delta=0.35)
            self.assertAlmostEqual(report["assembly"]["total_mass_kg"],
                                   7.85 + 16.171, delta=0.4)
            extras = phys_mod.read_glb_extras(Path(tmp) / "t.glb")
            self.assertAlmostEqual(extras["cube"]["physics"]["mass_kg"],
                                   7.85, places=2)
            self.assertIn("panel", extras)
            gate = gameready.run_gate(desc, Path(tmp), outputs)
            checks = {c["check"]: c for c in gate["checks"]}
            self.assertTrue(checks["physics_extras"]["ok"],
                            gate["checks"])
            self.assertTrue(checks["physics_coverage"]["ok"],
                            gate["checks"])
            self.assertEqual(gate["physics"]["total_mass_kg"],
                             report["assembly"]["total_mass_kg"])


if __name__ == "__main__":
    unittest.main()
