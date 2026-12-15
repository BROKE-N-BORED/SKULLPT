"""Cameras, lighting, and every Blender domain lead (v1.20).

Planning and validation are the real code. Blender itself is proven
by the sandbox verification run, which builds this same shape of
job with real Blender and reads the .blend back.
"""
from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from skullpt import blender_domains as domains
from skullpt import blender_export, description as desc_mod
from skullpt import statue_stages as statue_mod


def desc(**extra):
    base = {
        "name": "Domain Test Assembly", "kind": "scene",
        "statue_stages": True,
        "parts": [
            {"id": "body", "type": "block", "shape": "sphere",
             "position_cm": [-30, -20, 20], "size_cm": [60, 40, 70],
             "material": "#315f7d", "sculpt_resolution": 2,
             "sculpt": [{"tool": "pull", "at_cm": [0, -20, 60],
                         "radius_cm": 25, "strength_cm": 8}]},
            {"id": "arm", "type": "block", "shape": "box",
             "position_cm": [35, -8, 55], "size_cm": [55, 14, 14],
             "material": "#7d4a31", "stage": "detail"},
            {"id": "lamp_a", "type": "lamp", "shape": "sphere",
             "position_cm": [-90, -40, 70], "size_cm": [14, 14, 14],
             "stage": "effects", "light": {"energy": 5}},
            {"id": "lamp_b", "type": "lamp", "shape": "sphere",
             "position_cm": [90, 30, 70], "size_cm": [14, 14, 14],
             "stage": "effects"},
        ],
        "cameras": [
            {"name": "Wide", "position_cm": [0, -320, 130],
             "look_at_cm": [0, 0, 55], "lens_mm": 24,
             "clip_start_cm": 10, "clip_end_cm": 5000},
            {"name": "Close", "position_cm": [-90, -170, 100],
             "look_at_cm": [0, 0, 60], "lens_mm": 85,
             "focus_target_cm": [0, 0, 60], "aperture_fstop": 2.8,
             "shift_x": 0.05, "turntable_views": 4},
        ],
        "lighting": {
            "exposure": -0.4,
            "world": {"color": "#10151d", "strength": 0.35},
            "fog": {"color": "#8fa3b8", "density": 0.008},
            "lights": [
                {"name": "Key", "role": "key", "type": "area",
                 "position_cm": [-180, -160, 220],
                 "target_cm": [0, 0, 55], "energy": 90,
                 "color": "#ffe2c0", "size_cm": 140, "shadow": True},
                {"name": "Fill", "role": "fill", "type": "point",
                 "position_cm": [190, -140, 110], "energy": 18,
                 "shadow": False},
                {"name": "Rim", "role": "rim", "type": "spot",
                 "position_cm": [60, 210, 200],
                 "target_cm": [0, 0, 70], "energy": 160,
                 "angle_deg": 35, "blend": 0.4, "color": "#9fd0ff"},
            ],
        },
        "blender": {
            "animation": {"fps": 24, "frame_start": 1, "frame_end": 48,
                          "tracks": [
                              {"object": "arm", "channel": "rotation",
                               "keys": [{"frame": 1, "value": [0, 0, 0]},
                                        {"frame": 48,
                                         "value": [0, 0, 35]}]},
                              {"object": "body", "channel": "scale",
                               "keys": [{"frame": 1, "value": [1, 1, 1]},
                                        {"frame": 48,
                                         "value": [1.05, 1.05, 1.05]}]}]},
            "rigging": {"name": "Rig", "bones": [
                {"name": "root", "head_cm": [0, 0, 0],
                 "tail_cm": [0, 0, 55], "parts": ["body"]},
                {"name": "arm_bone", "head_cm": [35, 0, 62],
                 "tail_cm": [90, 0, 62], "parent": "root",
                 "parts": ["arm"]}]},
            "wiring": {
                "shader": [{"part": "body", "scale": 7,
                            "roughness": [0.2, 0.9]}],
                "geometry": [{"part": "arm", "operation": "subdivide",
                              "levels": 1}],
                "constraints": [{"object": "arm",
                                 "type": "limit_location",
                                 "min_cm": [-200, -200, 0],
                                 "max_cm": [200, 200, 300]}],
                "drivers": [{"object": "lamp_b", "property": "location",
                             "axis": "z", "source": "body",
                             "source_axis": "z", "factor": 1.0,
                             "offset_cm": 30}]},
            "uvs": [{"part": "body", "method": "smart"}],
            "modifiers": [{"part": "arm", "type": "subdivision",
                           "levels": 1}],
            "shape_keys": [{"part": "body", "name": "lift",
                            "offset_cm": [0, 0, 10], "value": 0.4}],
            "particles": [{"part": "body", "count": 40,
                           "type": "hair", "length_cm": 8}],
            "rigid_bodies": [{"part": "arm", "kind": "passive",
                              "friction": 0.6}],
            "compositing": {"glare_threshold": 1.0, "denoise": True},
            "color_management": {"view_transform": "Standard",
                                 "gamma": 1.0},
        },
        "constraints": [], "budget": {"max_tris": 500000},
        "render": {"engine": "cycles", "resolution_px": 400,
                   "samples": 8, "denoise": False},
        "style": {"surface": "#20242a"}, "rubric": ["Reads clearly."],
    }
    base.update(extra)
    return base


class DomainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def groups(self, value=None):
        return blender_export.swarm_groups(blender_export.build_payload(
            value or desc(), self.out, "x"))

    def test_valid_and_summary_plain(self):
        self.assertEqual(desc_mod.validate(desc()), [])
        text = desc_mod.summarize(desc())
        self.assertIn("lens_mm=85", text)
        self.assertIn("Lighting: Key (key)", text)
        self.assertIn("animation, rigging, wiring", text)

    def test_every_lead_in_registry_workers_only_for_work(self):
        keys = [x["key"] for x in domains.COORDINATORS]
        for key in ("modifiers", "uvs", "wiring", "geometry-nodes",
                    "lighting", "camera", "animation", "rigging",
                    "constraints", "drivers", "shape-keys", "physics",
                    "particles", "compositing", "color-management",
                    "render", "checks"):
            self.assertIn(key, keys)
        plan = blender_export.coordinator_plan(self.groups())
        self.assertEqual(plan["main_coordinator"], "main")
        working = {x["coordinator"] for x in plan["settings"]}
        self.assertTrue({"animation", "rigging", "wiring",
                         "geometry-nodes", "constraints", "drivers",
                         "uvs", "modifiers", "shape-keys", "particles",
                         "physics", "compositing", "color-management",
                         "lighting", "camera", "sculpt"} <= working)
        self.assertIn("mesh", plan["idle_coordinators"])
        plain = desc()
        plain.pop("blender")
        plain.pop("lighting")
        modes = {g["mode"] for g in self.groups(plain)}
        self.assertNotIn("scene_work", modes)
        self.assertNotIn("scene_apply", modes)

    def test_one_worker_per_light_camera_bone_channel(self):
        groups = self.groups()
        lights = [g for g in groups if g["mode"] == "lighting"]
        self.assertEqual([g["lights"][0]["name"] for g in lights],
                         ["Key", "Fill", "Rim", "lamp_a light",
                          "lamp_b light"])
        cameras = [g["cameras"][0]["name"] for g in groups
                   if g["mode"] == "camera"]
        self.assertEqual(cameras, ["Wide", "Close",
                                   "Close turntable 2",
                                   "Close turntable 3",
                                   "Close turntable 4", "Iso (auto)"])
        work = [g for g in groups if g["mode"] == "scene_work"]
        self.assertEqual(
            len([g for g in work if g["role"] == "rigging"]), 2)
        self.assertEqual(
            len([g for g in work if g["role"] == "animation"]), 3)
        self.assertTrue(all(g["depends_on"] == ["assembly"]
                            for g in work))
        apply = [g for g in groups if g["mode"] == "scene_apply"]
        self.assertEqual(len(apply), 1)
        self.assertEqual(apply[0]["depends_on"],
                         [g["lane"] for g in work])
        measure = [g for g in groups if g["mode"] == "measure"][0]
        self.assertEqual(measure["depends_on"],
                         ["assembly-scene-settings"])
        # Render workers stay one per camera, turntable included.
        tasks = blender_export.live_work_plan(desc(), self.out)
        renders = [t for t in tasks if t["kind"] == "render"]
        self.assertEqual(len(renders), 6)
        light_tasks = [t for t in tasks if t["id"].startswith("light:")]
        self.assertTrue(all(t["spatial"] for t in light_tasks))

    def test_old_jobs_keep_sun_and_lamps_without_blowout(self):
        plain = desc()
        plain.pop("blender")
        plain.pop("lighting")
        plain["cameras"] = [{"name": "Front",
                             "position_cm": [0, -200, 80],
                             "look_at_cm": [0, 0, 50]}]
        payload = blender_export.build_payload(plain, self.out, "x")
        self.assertEqual([x["name"] for x in payload["lights"]],
                         ["Sun", "lamp_a light", "lamp_b light"])
        self.assertEqual(payload["lights"][0]["energy"], 2.2)
        self.assertEqual(payload["lights"][1]["energy"], 5)
        self.assertEqual(payload["lights"][2]["energy"],
                         domains.GLOW_ENERGY)
        self.assertLess(domains.GLOW_ENERGY, 60)
        self.assertEqual(payload["cameras"][0]["name"], "Front")
        self.assertNotIn("lens_mm", payload["cameras"][0])

    def test_validation_refuses_bad_settings(self):
        bad = desc()
        bad["cameras"][0]["lens_mm"] = -4
        bad["cameras"][0]["clip_end_cm"] = 5
        bad["lighting"]["lights"][0]["type"] = "laser"
        bad["blender"]["rigging"]["bones"][0]["parts"] = ["ghost"]
        bad["blender"]["animation"]["tracks"][0]["keys"] = [
            {"frame": 1, "value": [0, 0, 0]}]
        problems = " ".join(desc_mod.validate(bad))
        for word in ("lens_mm", "clip_end_cm", "lights[0].type", "ghost", "keys"):
            self.assertIn(word, problems)

    def test_statue_stages_preserve_and_filter(self):
        anatomy = statue_mod.stage_description(desc(), "anatomy")
        self.assertEqual(anatomy["lighting"], desc()["lighting"])
        self.assertEqual(anatomy["cameras"][0]["name"], "Stage view")
        self.assertEqual(anatomy["blender"]["wiring"]["shader"], [])
        self.assertTrue(all(
            x["object"] == "body"
            for x in anatomy["blender"]["animation"]["tracks"]))
        presentation = statue_mod.stage_description(
            desc(), "presentation")
        names = [c["name"] for c in presentation["cameras"]]
        self.assertEqual(names[:2], ["Wide", "Close"])
        self.assertTrue({"Front", "Side", "Back", "Close-up"}
                        <= set(names))
        self.assertEqual(presentation["cameras"][1]["lens_mm"], 85)
        self.assertEqual(presentation["lighting"]["exposure"], -0.4)

    def test_sequential_script_carries_same_work(self):
        script = blender_export.generate_script(desc(), self.out, "x")
        compile(script, "build.py", "exec")
        for word in ("_apply_light", "_apply_camera",
                     "_apply_scene_work", "arm_bone", "SKULLPT fog"):
            self.assertIn(word, script)
        self.assertNotIn("lamp.data.energy = 60", script)


if __name__ == "__main__":
    unittest.main()
