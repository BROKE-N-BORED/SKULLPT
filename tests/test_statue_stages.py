"""Unreleased statue-stages tests.

The fast cycle fakes only Blender's file-producing seam. Approval,
stage state, checks, critic, Library filing, and recipe graduation
are the real code. A separate verification run proves the same flow
with real Blender renders.
"""
from __future__ import annotations

import base64
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skullpt import bench as bench_mod
from skullpt import blender_export, builder
from skullpt import description as desc_mod
from skullpt import statue_geometry, statue_stages as statue_mod
from skullpt.jobs import Job
from skullpt.viewer import part_box

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
    "/x8AAwMCAO+ip1sAAAAASUVORK5CYII=")


def fixture():
    return {
        "name": "Stage Test Figure",
        "kind": "scene",
        "statue_stages": True,
        "summary": "A generic test figure, not a chosen statue subject.",
        "parts": [
            {"id": "body", "type": "body", "shape": "sphere",
             "position_cm": [-35, -18, 25], "size_cm": [70, 36, 42],
             "material": "#315f7d"},
            {"id": "head", "type": "head", "shape": "sphere",
             "position_cm": [25, -13, 58], "size_cm": [34, 26, 30],
             "material": "#315f7d"},
            {"id": "leg", "type": "leg", "shape": "cylinder",
             "position_cm": [-28, -14, 0], "size_cm": [10, 10, 34],
             "material": "#315f7d",
             "repeat": {"count": 2, "step_cm": [48, 0, 0]}},
            {"id": "crest", "type": "crest", "shape": "shard",
             "stage": "detail", "position_cm": [8, -6, 62],
             "size_cm": [18, 12, 38], "sides": 6,
             "lean_cm": [-7, 0], "material": "#d9e6ea"},
            {"id": "tail", "type": "tail", "shape": "tube",
             "stage": "detail",
             "path_cm": [[-34, 0, 48], [-58, 4, 58], [-72, 0, 82]],
             "radius_cm": 5, "material": "#315f7d"},
            {"id": "surround_shard", "type": "shard", "shape": "shard",
             "stage": "effects", "position_cm": [-72, -38, 0],
             "size_cm": [24, 20, 72], "sides": 7,
             "lean_cm": [-10, -4], "twist_deg": 22,
             "material": "glass"},
            {"id": "surround_swirl", "type": "swirl", "shape": "swirl",
             "stage": "effects", "position_cm": [-82, -58, 0],
             "size_cm": [164, 116, 30], "turns": 1.5,
             "radius_cm": 6, "material": "#7fb6c9"},
        ],
        "constraints": [{"type": "on_ground", "part": "leg"}],
        "cameras": [],
        "budget": {"max_tris": 100000, "preview_px": 320},
        "render": {"engine": "cycles", "resolution_px": 320,
                   "samples": 4, "denoise": False},
        "rubric": ["The finished test figure reads clearly."],
        "style": {"surface": "#20242a", "accent": "#d9e6ea",
                  "text": "#f2ede4"},
        "tags": ["test"],
    }


class _Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "workspace"
        (self.ws / "jobs").mkdir(parents=True)
        (self.ws / "library").mkdir()
        self.exports = []

    def tearDown(self):
        self.tmp.cleanup()

    def job(self, approve=True):
        job = Job.create(self.ws / "jobs", fixture())
        if approve:
            job.approve()
        return job

    def fake_export(self, desc, out_dir, cancel=None, progress=None, **_live):
        self.exports.append(copy.deepcopy(desc))
        out = Path(out_dir)
        slug = blender_export._slug(desc["name"])
        names = [f"{slug}.blend", f"{slug}.glb", f"{slug}.stats.json",
                 f"{slug}.blender.py", f"{slug}.render.py",
                 f"{slug}.build-note.txt", "render-iso-auto.png"]
        names += ["render-" + blender_export._slug(c["name"]) + ".png"
                  for c in desc.get("cameras", [])]
        for name in names:
            path = out / name
            if name.endswith(".png"):
                path.write_bytes(PNG)
            elif name.endswith(".glb"):
                path.write_bytes(b"glTF" + b"\0" * 32)
            elif name.endswith(".blend"):
                path.write_bytes(b"BLENDER" + b"\0" * 32)
            elif name.endswith(".stats.json"):
                path.write_text(json.dumps({"parts": {}, "total_tris": 1}))
            else:
                path.write_text("test\n")
        if progress:
            progress("export", "fake Blender files", 1.0)
        return sorted(set(names))

    def build(self, job, stage):
        with mock.patch.object(blender_export, "export_blender_scene",
                               side_effect=self.fake_export), \
                mock.patch("skullpt.governor.free_ram_mb", return_value=8192):
            return statue_mod.build_stage(job, self.ws, stage)

    def finish(self, job, stage):
        result = self.build(job, stage)
        self.assertTrue(result["ok"], result)
        return statue_mod.keep_stage(job, self.ws, stage)


class SchemaAndGeometryTests(_Case):
    def test_old_description_meaning_is_unchanged(self):
        desc = fixture()
        desc.pop("statue_stages")
        for part in desc["parts"]:
            part.pop("stage", None)
        self.assertEqual(desc_mod.validate(desc), [])
        self.assertTrue(all(statue_mod.part_stage(p) == "anatomy"
                            for p in desc["parts"]))
        self.assertFalse(statue_mod.is_statue_description(desc))

    def test_stage_and_shape_validation(self):
        desc = fixture()
        desc["parts"][0]["stage"] = "paint"
        desc["parts"][5]["sides"] = 2
        desc["parts"][6]["turns"] = 0
        problems = " ".join(desc_mod.validate(desc))
        self.assertIn("stage must be", problems)
        self.assertIn("sides must be", problems)
        self.assertIn("turns must be", problems)
        desc = fixture(); desc["kind"] = "graphic"
        self.assertIn("only for kind 'scene'",
                      " ".join(desc_mod.validate(desc)))

    def test_shard_and_swirl_are_real_shared_meshes(self):
        desc = fixture()
        for part in desc["parts"][5:]:
            mesh = statue_geometry.custom_mesh(
                part["position_cm"], part["size_cm"], part)
            self.assertGreater(len(mesh["verts_cm"]), 10)
            self.assertEqual(desc_mod.estimate_triangles(part),
                             statue_geometry.triangle_count(mesh))
        payload = blender_export.build_payload(desc, self.ws, "test")
        by_id = {p["id"]: p for p in payload["parts"]}
        self.assertIsNotNone(by_id["surround_shard"]["custom_mesh"])
        self.assertIsNotNone(by_id["surround_swirl"]["custom_mesh"])
        script = blender_export.generate_script(desc, self.ws, "test")
        self.assertIn("def build_custom(part):", script)
        self.assertIn('shape in ("shard", "swirl")', script)

    def test_preview_draws_custom_mesh_not_box(self):
        from skullpt.qtbench import mesh_for_box

        part = fixture()["parts"][6]
        mesh = mesh_for_box(part_box(part, 0), part)
        expected = statue_geometry.triangle_count(
            statue_geometry.custom_mesh(
                part["position_cm"], part["size_cm"], part))
        self.assertEqual(len(mesh["tris"]), expected)
        self.assertGreater(expected, 12)

    def test_stage_descriptions_suppress_the_right_work(self):
        desc = fixture()
        anatomy = statue_mod.stage_description(desc, "anatomy")
        detail = statue_mod.stage_description(desc, "detail")
        effects = statue_mod.stage_description(desc, "effects")
        color = statue_mod.stage_description(desc, "color")
        presentation = statue_mod.stage_description(desc, "presentation")
        self.assertEqual({p["id"] for p in anatomy["parts"]},
                         {"body", "head", "leg"})
        self.assertIn("crest", {p["id"] for p in detail["parts"]})
        self.assertNotIn("surround_swirl",
                         {p["id"] for p in detail["parts"]})
        self.assertIn("surround_swirl",
                      {p["id"] for p in effects["parts"]})
        for clay in (anatomy, detail, effects):
            self.assertTrue(all(p["material"] == statue_mod.CLAY
                                and p["texture"] == "none"
                                for p in clay["parts"]))
            self.assertEqual(clay["cameras"][0]["name"], "Stage view")
        self.assertIn("#315f7d", {p["material"] for p in color["parts"]})
        self.assertNotIn("statue_display_base",
                         {p["id"] for p in color["parts"]})
        self.assertIn("statue_display_base",
                      {p["id"] for p in presentation["parts"]})
        self.assertEqual([c["name"] for c in presentation["cameras"]],
                         ["Front", "Side", "Back", "Close-up"])


class PipelineTests(_Case):
    def test_locking_persistence_and_resume(self):
        job = self.job()
        with self.assertRaisesRegex(statue_mod.StatueStageError, "locked"):
            self.build(job, "detail")
        result = self.build(job, "anatomy")
        self.assertTrue(result["ok"], result)
        reopened = Job(job.dir)
        state = statue_mod.load_state(reopened)
        self.assertEqual(statue_mod.current_stage(state), "anatomy")
        self.assertEqual(state["stages"]["anatomy"]["status"],
                         "awaiting_verdict")
        snapshot = reopened.dir / state["stages"]["anatomy"]["attempts"][0]["snapshot"]
        self.assertTrue(snapshot.exists())
        self.assertEqual(reopened.state, "approved")

    def test_redo_preserves_attempts_and_marks_downstream_stale(self):
        job = self.job()
        for stage in ("anatomy", "detail", "effects"):
            self.finish(job, stage)
        old = statue_mod.load_state(job)
        old_snapshot = job.dir / old["stages"]["detail"]["attempts"][0]["snapshot"]
        statue_mod.redo_stage(job, "detail")
        state = statue_mod.load_state(job)
        self.assertEqual(state["stages"]["anatomy"]["status"], "kept")
        self.assertEqual(state["stages"]["detail"]["status"], "ready")
        self.assertEqual(state["stages"]["effects"]["status"], "stale")
        self.assertEqual(statue_mod.display_status(state, "effects"),
                         "stale_locked")
        self.assertTrue(old_snapshot.exists())
        self.finish(job, "detail")
        state = statue_mod.load_state(job)
        self.assertEqual(len(state["stages"]["detail"]["attempts"]), 2)
        self.assertEqual(state["stages"]["detail"]["kept_attempt"], 2)
        self.assertEqual(statue_mod.current_stage(state), "effects")

    def test_description_change_marks_work_stale_without_deleting_it(self):
        job = self.job()
        self.finish(job, "anatomy")
        snapshot = job.dir / statue_mod.load_state(job)["stages"]["anatomy"]["attempts"][0]["snapshot"]
        job.edit_part("body", {"size_cm": [72, 36, 42]})
        self.assertEqual(job.state, "awaiting_approval")
        job.approve()
        state = statue_mod.load_state(job)
        self.assertEqual(state["stages"]["anatomy"]["status"], "stale")
        self.assertIsNone(state["stages"]["anatomy"]["kept_attempt"])
        self.assertTrue(snapshot.exists())

    def test_full_cycle_files_presentation_and_snapshots(self):
        job = self.job()
        result = None
        for stage in statue_mod.STAGE_IDS:
            result = self.finish(job, stage)
        self.assertEqual(job.state, "filed")
        library = Path(result["library"])
        report = json.loads((library / "build-report.json").read_text())
        renders = report["statue_stages"]["presentation_renders"]
        self.assertEqual(set(renders), set(statue_mod.PRESENTATION_RENDERS))
        for name in renders.values():
            self.assertTrue((library / name).exists(), name)
        self.assertEqual(set(report["statue_stages"]["snapshots"]),
                         set(statue_mod.STAGE_IDS))
        for name in report["statue_stages"]["snapshots"].values():
            self.assertTrue((library / name).exists(), name)
        self.assertTrue((library / "description.json").exists())
        self.assertTrue(list((self.ws / "recipes").glob("*.recipe.json")))

    def test_ordinary_build_cannot_skip_stage_verdicts(self):
        job = self.job()
        result = builder.build_job(job, self.ws)
        self.assertFalse(result["ok"])
        self.assertEqual(result["stage"], "statue_stages")
        self.assertEqual(job.state, "approved")

    def test_imported_mesh_limit_is_plain(self):
        desc = fixture()
        desc["mesh"] = {"file": "thing.glb", "format": "glb"}
        with self.assertRaisesRegex(statue_mod.StatueStageError,
                                    "cannot split"):
            statue_mod.stage_description(desc, "anatomy")

    def test_bench_setup_keep_redo_and_background_build(self):
        desc = fixture()
        desc.pop("statue_stages")
        for part in desc["parts"]:
            part.pop("stage", None)
        job = Job.create(self.ws / "jobs", desc)
        result = bench_mod.act(self.ws, "statue-setup", {
            "job": job.dir.name, "enabled": True,
            "assignments": {"crest": "detail", "tail": "detail",
                            "surround_shard": "effects",
                            "surround_swirl": "effects"}})
        self.assertTrue(result["ok"])
        job = Job(job.dir); job.approve()
        with mock.patch.object(bench_mod, "_start_run",
                               return_value="run-test") as start:
            queued = bench_mod.act(self.ws, "statue-build", {
                "job": job.dir.name, "stage": "anatomy"})
        self.assertEqual(queued["run"], "run-test")
        self.assertEqual(start.call_args.kwargs["queue"],
                         f"heavy:{self.ws}")
        self.build(job, "anatomy")
        self.assertTrue(bench_mod.act(self.ws, "statue-keep", {
            "job": job.dir.name, "stage": "anatomy"})["ok"])
        self.assertTrue(bench_mod.act(self.ws, "statue-redo", {
            "job": job.dir.name, "stage": "anatomy"})["ok"])


try:
    from PySide6 import QtCore, QtTest, QtWidgets

    from skullpt import qtdesign
    from skullpt.qtstatue import StatueStagesWindow

    HAS_QT = True
except ImportError:
    HAS_QT = False


class _FakeBench:
    def __init__(self, workspace):
        self.workspace = workspace
        self.opened = []

    def do_action(self, action, payload):
        return bench_mod.act(self.workspace, action, payload)

    def _open_window(self, name):
        self.opened.append(name)


@unittest.skipUnless(HAS_QT, "PySide6 not installed")
class WindowTests(_Case):
    @classmethod
    def setUpClass(cls):
        cls.app = (QtWidgets.QApplication.instance()
                   or QtWidgets.QApplication([]))
        qtdesign.apply_theme(cls.app)

    def window(self):
        window = StatueStagesWindow(_FakeBench(self.ws), self.ws)
        window.resize(1366, 768)
        window.show()
        self.app.processEvents()
        QtTest.QTest.qWait(80)
        self.app.processEvents()
        self.addCleanup(window.close)
        return window

    def test_nothing_selected_and_rail_is_clear(self):
        self.job()
        window = self.window()
        self.assertEqual(window._jobs.currentRow(), -1)
        self.assertEqual(window._tabs.count(), 2)
        self.assertEqual([window._tabs.tabText(i) for i in range(2)],
                         ["Stages", "Part stages"])
        self.assertEqual(len(window._stage_buttons), 5)
        self.assertFalse(any(b.isChecked()
                             for b in window._stage_buttons.values()))

    def test_open_locked_waiting_and_part_tabs_fit(self):
        job = self.job()
        window = self.window()
        window.set_job(job.dir.name)
        self.app.processEvents()
        self.assertIn("Open", window._stage_buttons["anatomy"].text())
        self.assertFalse(window._stage_buttons["detail"].isEnabled())
        self.assertEqual(window._primary_btn.text(), "Build Anatomy")
        self.build(job, "anatomy")
        window.refresh(); self.app.processEvents()
        self.assertIn("Judge this",
                      window._stage_buttons["anatomy"].text())
        self.assertEqual(window._primary_btn.text(), "Keep Anatomy")
        self.assertTrue(window._redo_btn.isVisible())
        self.assertFalse(window._image.pixmap().isNull())
        window._tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(window._parts.rowCount(), len(fixture()["parts"]))
        self.assertEqual(window._assignment_combos["crest"].currentData(),
                         "detail")
        # No page scroll pile: the only scrollable surface is the
        # natural parts table, and every main control is inside.
        self.assertEqual(window.findChildren(QtWidgets.QScrollArea), [])
        for widget in (window._tabs, window._status,
                       window._save_parts_btn):
            self.assertTrue(window.rect().contains(
                widget.mapTo(window, widget.rect().topLeft())))
            self.assertLessEqual(
                widget.mapTo(window, widget.rect().bottomRight()).y(),
                window.height())


if __name__ == "__main__":
    unittest.main()
