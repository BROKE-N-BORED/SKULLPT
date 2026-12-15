"""Settings and Brush: every real setting, edited in the window.

The Qt tests drive the real controls (Add buttons, fields, combos,
the moments table, and mouse clicks on the clay), never hand written
settings, and read the Description File back off disk.
"""
from __future__ import annotations

import copy
import inspect
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skullpt import blender_domains, description as desc_mod
from skullpt import scene_editor as editor_mod
from skullpt import sculpt as sculpt_mod
from skullpt.jobs import GateError, Job

try:
    from PySide6 import QtCore, QtTest, QtWidgets

    from skullpt import qtdesign
    from skullpt.qtbench import pick_mesh_point
    from skullpt.qteditor import SceneEditorWindow

    HAS_QT = True
except ImportError:
    HAS_QT = False


def fixture(**extra):
    desc = {
        "name": "Editor Fixture", "kind": "scene",
        "parts": [
            {"id": "body", "type": "block", "shape": "sphere",
             "position_cm": [-30, -20, 20], "size_cm": [60, 40, 70],
             "material": "#315f7d", "kept_note": "do not touch"},
            {"id": "arm", "type": "block", "shape": "box",
             "position_cm": [35, -8, 55], "size_cm": [55, 14, 14],
             "material": "#7d4a31"},
            {"id": "lamp_a", "type": "lamp", "shape": "sphere",
             "position_cm": [-90, -40, 70], "size_cm": [14, 14, 14]},
        ],
        "cameras": [], "constraints": [], "budget": {"max_tris": 500000},
        "rubric": [], "style": {}, "tags": [],
        "future_block": {"anything": [1, 2, 3]},
    }
    desc.update(extra)
    return desc


EXPECTED = {
    "cameras": {"name", "position_cm", "look_at_cm", "lens_mm",
                "clip_start_cm", "clip_end_cm", "shift_x", "shift_y",
                "focus_distance_cm", "focus_target_cm",
                "aperture_fstop", "turntable_views"},
    "lights": {"name", "role", "type", "position_cm", "target_cm",
               "rotation_deg", "energy", "color", "shadow", "size_cm",
               "size_y_cm", "angle_deg", "blend"},
    "tracks": {"object", "channel", "keys"},
    "bones": {"name", "head_cm", "tail_cm", "parent", "parts"},
    "shader": {"part", "scale", "detail", "roughness"},
    "geometry": {"part", "name", "operation", "levels", "offset_cm",
                 "scale"},
    "constraints": {"object", "type", "name", "target", "influence",
                    "min_cm", "max_cm"},
    "drivers": {"object", "property", "axis", "source", "source_axis",
                "source_property", "factor", "offset_cm", "offset"},
    "uvs": {"part", "method", "angle_deg"},
    "modifiers": {"part", "type", "name", "levels", "axis", "count",
                  "offset_cm", "thickness_cm"},
    "shape_keys": {"part", "name", "offset_cm", "value"},
    "particles": {"part", "name", "type", "count", "frame_start",
                  "frame_end", "lifetime_frames", "size_cm",
                  "length_cm"},
    "rigid_bodies": {"part", "kind", "mass_kg", "friction",
                     "bounciness"},
}


class SchemaTests(unittest.TestCase):
    def test_every_real_field_has_a_control_and_none_are_fake(self):
        source = (inspect.getsource(blender_domains)
                  + inspect.getsource(sculpt_mod)
                  + inspect.getsource(desc_mod))
        for key, wanted in EXPECTED.items():
            fields = {f.key for f in
                      editor_mod.COLLECTIONS[key]["fields"]}
            self.assertEqual(fields, wanted, key)
            for name in fields:
                self.assertIn(f'"{name}"', source, f"{key}.{name}")
        blocks = {
            "timeline": (editor_mod.TIMELINE_FIELDS,
                         {"fps", "frame_start", "frame_end"}),
            "room": (editor_mod.ROOM_FIELDS,
                     {"exposure", "default_sun"}),
            "world": (editor_mod.WORLD_FIELDS, {"color", "strength"}),
            "fog": (editor_mod.FOG_FIELDS, {"color", "density"}),
            "lamp": (editor_mod.LAMP_FIELDS,
                     {"energy", "color", "shadow", "size_cm", "role"}),
            "compositing": (editor_mod.COMPOSITING_FIELDS,
                            {"denoise", "glare_threshold"}),
            "color": (editor_mod.COLOR_FIELDS,
                      {"view_transform", "look", "gamma"}),
            "stroke": (editor_mod.STROKE_FIELDS,
                       {"tool", "at_cm", "from_cm", "to_cm",
                        "radius_cm", "strength_cm", "amount",
                        "scale_cm"}),
        }
        for name, (fields, wanted) in blocks.items():
            self.assertEqual({f.key for f in fields}, wanted, name)
            for field in fields:
                self.assertIn(f'"{field.key}"', source,
                              f"{name}.{field.key}")

    def test_new_items_are_valid_together(self):
        desc = fixture()
        for key in editor_mod.COLLECTIONS:
            editor_mod.collection(desc, key, create=True).append(
                editor_mod.new_item(desc, key))
        self.assertEqual(desc_mod.validate(desc), [])
        self.assertEqual(desc["future_block"], {"anything": [1, 2, 3]})

    def test_object_pool_matches_validation(self):
        desc = fixture(cameras=[{
            "name": "Wide", "position_cm": [0, -300, 100],
            "look_at_cm": [0, 0, 50], "turntable_views": 4}])
        names = editor_mod.object_names(desc)
        for name in ("body", "Wide", "Wide turntable 2", "Iso (auto)",
                     "Sun", "lamp_a light"):
            self.assertIn(name, names)

    def test_plain_problems_use_window_words(self):
        text = editor_mod.plain_problem(
            "cameras[0].lens_mm must be a positive number")
        self.assertIn("Camera 1", text)
        self.assertIn("Lens", text)
        self.assertNotIn("cameras[0]", text)
        self.assertNotIn("lens_mm", text)


class SaveGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        self.job = Job.create(self.ws, fixture())

    def tearDown(self):
        self.tmp.cleanup()

    def test_snapshot_atomic_reapproval_and_unknown_fields(self):
        self.job.approve()
        edited = self.job.load_description()
        edited["lighting"] = {"exposure": -0.4}
        self.assertEqual(self.job.edit_scene_settings(edited),
                         "awaiting_approval")
        on_disk = json.loads(self.job.desc_path.read_text())
        self.assertEqual(on_disk["future_block"], {"anything": [1, 2, 3]})
        self.assertEqual(on_disk["parts"][0]["kept_note"], "do not touch")
        snapshot = self.job.dir / "description.before-settings-edit.json"
        self.assertTrue(snapshot.exists())
        self.assertNotIn("lighting", json.loads(snapshot.read_text()))
        self.assertFalse(
            (self.job.dir / "description.json.tmp").exists())

    def test_unchanged_writes_nothing_and_bad_edits_refuse(self):
        before = self.job.desc_path.read_bytes()
        self.job.edit_scene_settings(self.job.load_description())
        self.assertEqual(self.job.desc_path.read_bytes(), before)
        edited = self.job.load_description()
        edited["parts"] = edited["parts"][:1]
        with self.assertRaises(ValueError):
            self.job.edit_scene_settings(edited)
        edited = self.job.load_description()
        edited["cameras"] = [{"name": "Bad", "position_cm": [0, 0, 0],
                              "look_at_cm": [0, 0, 1], "lens_mm": -4}]
        with self.assertRaises(desc_mod.DescriptionError):
            self.job.edit_scene_settings(edited)
        self.assertEqual(self.job.desc_path.read_bytes(), before)

    def test_building_and_filed_jobs_refuse(self):
        self.job.approve()
        self.job.transition("building")
        with self.assertRaises(GateError):
            self.job.edit_scene_settings(self.job.load_description())


class _Bench:
    def __init__(self):
        self.refreshed = 0

    def refresh(self):
        self.refreshed += 1


@unittest.skipUnless(HAS_QT, "PySide6 not installed")
class EditorWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = (QtWidgets.QApplication.instance()
                    or QtWidgets.QApplication([]))
        qtdesign.apply_theme(cls._app)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "workspace"
        (self.ws / "jobs").mkdir(parents=True)
        self.job = Job.create(self.ws / "jobs", fixture())
        self.bench = _Bench()
        self.window = SceneEditorWindow(self.bench, self.ws)

    def tearDown(self):
        self.window.close()
        self._app.processEvents()
        self.tmp.cleanup()

    # -- driving the real controls -------------------------------------
    def open_job(self):
        self.window._jobs.setCurrentRow(0)
        self._app.processEvents()
        return self.window

    def set_text(self, form, key, text):
        control = form.control(key)
        edit = getattr(control, "edit", control)
        edit.setText(str(text))
        edit.editingFinished.emit()

    def set_place(self, form, key, values):
        edits = form.control(key).edits
        for edit, value in zip(edits, values):
            edit.setText(str(value))
        edits[0].editingFinished.emit()

    def set_combo(self, form, key, value):
        combo = form.control(key)
        index = combo.findData(value)
        self.assertGreaterEqual(index, 0, f"{key} has no {value!r}")
        combo.setCurrentIndex(index)

    def add(self, key):
        editor = self.window._editors[key]
        editor.add_btn.click()
        self._app.processEvents()
        return editor

    def test_nothing_selected_and_tabs_fit_the_screen(self):
        w = self.window
        self.assertEqual(w._jobs.currentRow(), -1)
        self.assertIsNone(w._desc)
        self.open_job()
        self.assertEqual(w._brush_part.currentIndex(), -1)
        self.assertFalse(any(b.isChecked()
                             for b in w._tool_buttons.values()))
        for editor in w._editors.values():
            self.assertEqual(editor.rows.currentRow(), -1)
        self.assertEqual(
            [w._tabs.tabText(i) for i in range(w._tabs.count())],
            ["Brush", "Cameras", "Lighting", "Animation", "Bones",
             "Wiring", "Parts", "Finish"])
        w.resize(1366, 768)
        w.show()
        self._app.processEvents()
        self.assertLessEqual(w.width(), 1366)
        self.assertLessEqual(w.height(), 768)
        for scroll in w.findChildren(QtWidgets.QScrollArea):
            self.assertEqual(
                scroll.horizontalScrollBarPolicy(),
                QtCore.Qt.ScrollBarAlwaysOff)

    def test_visible_words_are_plain(self):
        w = self.open_job()
        texts = []
        for kind in (QtWidgets.QLabel, QtWidgets.QPushButton,
                     QtWidgets.QTabWidget):
            for widget in w.findChildren(kind):
                if isinstance(widget, QtWidgets.QTabWidget):
                    texts.extend(widget.tabText(i)
                                  for i in range(widget.count()))
                else:
                    texts.append(widget.text())
        for text in texts:
            self.assertNotIn("&", text, text)
            self.assertNotIn("—", text, text)

    def test_every_domain_through_the_controls_and_round_trip(self):
        w = self.open_job()
        camera = self.add("cameras").form
        self.set_text(camera, "name", "Close")
        self.set_place(camera, "position_cm", [-90, -170, 100])
        self.set_place(camera, "look_at_cm", [0, 0, 60])
        for key, value in (("lens_mm", 85), ("clip_start_cm", 10),
                           ("clip_end_cm", 5000), ("shift_x", "0.05"),
                           ("shift_y", "-0.02"),
                           ("aperture_fstop", "2.8"),
                           ("turntable_views", 4)):
            self.set_text(camera, key, value)
        self.set_place(camera, "focus_target_cm", [0, 0, 60])

        light = self.add("lights").form
        self.set_text(light, "name", "Key")
        self.set_text(light, "role", "key")
        self.set_combo(light, "type", "area")
        self.set_place(light, "position_cm", [-180, -160, 220])
        self.set_place(light, "target_cm", [0, 0, 55])
        self.set_text(light, "energy", 90)
        self.set_text(light, "color", "#ffe2c0")
        self.set_combo(light, "shadow", True)
        self.set_text(light, "size_cm", 140)
        self.set_text(light, "size_y_cm", 80)

        self.set_text(w._room_form, "exposure", "-0.4")
        self.set_combo(w._room_form, "default_sun", False)
        self.set_text(w._world_form, "color", "#10151d")
        self.set_text(w._world_form, "strength", "0.35")
        self.set_text(w._fog_form, "color", "#8fa3b8")
        self.set_text(w._fog_form, "density", "0.008")
        w._glow_mode.setCurrentIndex(w._glow_mode.findData(True))
        self.set_text(w._glow_form, "energy", 6)
        w._reload_room()
        w._lamp_rows.setCurrentRow(0)
        w._lamp_mode.setCurrentIndex(w._lamp_mode.findData(True))
        self.set_text(w._lamp_form, "energy", 5)

        self.set_text(w._timeline_form, "fps", 24)
        self.set_text(w._timeline_form, "frame_start", 1)
        self.set_text(w._timeline_form, "frame_end", 48)
        track = self.add("tracks").form
        self.set_combo(track, "object", "arm")
        table = track.control("keys").table
        table.item(1, 3).setText("35")
        self.assertEqual(table.rowCount(), 2)

        self.set_text(w._rig_form, "name", "Rig")
        bone = self.add("bones")
        self.set_text(bone.form, "name", "root")
        rows = bone.form.control("parts")
        for index in range(rows.count()):
            if rows.item(index).text() == "body":
                rows.item(index).setCheckState(QtCore.Qt.Checked)
        second = self.add("bones").form
        self.set_text(second, "name", "arm_bone")
        self.set_combo(second, "parent", "root")

        shader = self.add("shader").form
        self.set_place(shader, "roughness", ["0.2", "0.9"])
        geometry = self.add("geometry").form
        self.set_combo(geometry, "part", "arm")
        rule = self.add("constraints").form
        self.set_combo(rule, "object", "arm")
        self.set_place(rule, "min_cm", [-200, -200, 0])
        self.set_place(rule, "max_cm", [200, 200, 300])
        driver = self.add("drivers").form
        self.set_combo(driver, "object", "lamp_a")
        self.set_combo(driver, "source", "body")
        self.set_text(driver, "offset_cm", 30)
        self.add("uvs")
        modifier = self.add("modifiers").form
        self.set_combo(modifier, "part", "arm")
        shape = self.add("shape_keys").form
        self.set_text(shape, "name", "lift")
        self.set_place(shape, "offset_cm", [0, 0, 10])
        self.set_text(shape, "value", "0.4")
        particles = self.add("particles").form
        self.set_combo(particles, "type", "hair")
        self.set_text(particles, "length_cm", 8)
        rigid = self.add("rigid_bodies").form
        self.set_combo(rigid, "part", "arm")
        self.set_combo(rigid, "kind", "passive")
        self.set_text(rigid, "friction", "0.6")
        self.set_combo(w._compositing_form, "denoise", True)
        self.set_text(w._compositing_form, "glare_threshold", 1)
        color = w._color_form.control("view_transform")
        color.setEditText("Standard")
        color.lineEdit().editingFinished.emit()
        self.set_text(w._color_form, "gamma", 1)

        self.assertEqual(desc_mod.validate(w._desc), [])
        self.assertTrue(w.save(), w._status.text())
        on_disk = json.loads(self.job.desc_path.read_text())
        self.assertEqual(on_disk, w._desc)
        self.assertEqual(on_disk["future_block"], {"anything": [1, 2, 3]})
        self.assertEqual(on_disk["parts"][0]["kept_note"], "do not touch")
        self.assertEqual(on_disk["parts"][2]["light"], {"energy": 5})
        self.assertEqual(
            on_disk["blender"]["animation"]["tracks"][0]["keys"][1],
            {"frame": 48, "value": [0, 0, 35]})
        self.assertEqual(
            on_disk["blender"]["rigging"]["bones"][0]["parts"], ["body"])

        # Reopen: the same settings, in the same controls, and a
        # save with no changes writes the same description.
        again = SceneEditorWindow(self.bench, self.ws)
        try:
            again._jobs.setCurrentRow(0)
            self.assertEqual(again._desc, on_disk)
            again._editors["cameras"].rows.setCurrentRow(0)
            self.assertEqual(
                again._editors["cameras"].form.control("lens_mm").text(),
                "85")
            self.assertTrue(again.save())
            self.assertEqual(
                json.loads(self.job.desc_path.read_text()), on_disk)
        finally:
            again.close()

    def test_bad_value_says_plain_words_and_saves_nothing(self):
        w = self.open_job()
        before = self.job.desc_path.read_bytes()
        camera = self.add("cameras").form
        self.set_text(camera, "lens_mm", -4)
        self.assertFalse(w.save())
        self.assertIn("Camera 1", w._status.text())
        self.assertIn("Lens", w._status.text())
        self.assertNotIn("lens_mm", w._status.text())
        self.assertEqual(self.job.desc_path.read_bytes(), before)
        self.set_text(camera, "lens_mm", "wide please")
        self.assertFalse(w.save())
        self.assertIn("needs a number", w._status.text())

    def test_undo_and_remove(self):
        w = self.open_job()
        self.add("cameras")
        self.assertEqual(len(w._desc["cameras"]), 1)
        w.undo()
        self.assertEqual(w._desc["cameras"], [])
        editor = self.add("cameras")
        with mock.patch.object(
                QtWidgets.QMessageBox, "question",
                return_value=QtWidgets.QMessageBox.No):
            editor.remove()
        self.assertEqual(len(w._desc["cameras"]), 1)
        with mock.patch.object(
                QtWidgets.QMessageBox, "question",
                return_value=QtWidgets.QMessageBox.Yes):
            editor.remove()
        self.assertEqual(w._desc["cameras"], [])
        w.undo()
        self.assertEqual(len(w._desc["cameras"]), 1)

    def test_surface_picking_is_the_drawn_triangle(self):
        meshes = [{"id": "flat", "bounds": {"min": [0, 0, 0],
                                            "max": [10, 10, 0]},
                   "tris": [((0, 0, 0), (10, 0, 0), (0, 10, 0))]}]
        hit = pick_mesh_point(meshes, (2, 2, 50), (0, 0, -1))
        self.assertEqual(hit["part_id"], "flat")
        self.assertEqual(hit["at_cm"], [2, 2, 0.0])
        self.assertIsNone(pick_mesh_point(
            meshes, (2, 2, 50), (0, 0, -1), part_id="other"))

    def _clay_pixel(self, w, skip=0):
        view = w._viewport
        hits = []
        for y in range(20, view.height() - 20, 6):
            for x in range(20, view.width() - 20, 6):
                if view.pick_surface(x, y, "body"):
                    hits.append((x, y))
        self.assertTrue(hits, "the clay is not on screen to click")
        return hits[len(hits) // 2 + skip]

    def test_brush_click_drag_crease_and_save(self):
        w = self.open_job()
        w.resize(1366, 768)
        w.show()
        self._app.processEvents()
        QtTest.QTest.qWait(120)
        self._app.processEvents()
        w._brush_part.setCurrentIndex(w._brush_part.findData("body"))
        w._fineness.setCurrentIndex(w._fineness.findData(2))
        w._tool_buttons["pull"].click()
        w._brush_numbers["radius_cm"].setText("18")
        w._brush_numbers["strength_cm"].setText("7")
        w._paint_btn.click()
        self.assertTrue(w._viewport.brush_mode)
        x, y = self._clay_pixel(w)
        wanted = w._viewport.pick_surface(x, y, "body")["at_cm"]
        QtTest.QTest.mouseClick(w._viewport, QtCore.Qt.LeftButton,
                                QtCore.Qt.NoModifier,
                                QtCore.QPoint(x, y))
        strokes = w._desc["parts"][0]["sculpt"]
        self.assertEqual(len(strokes), 1)
        self.assertEqual(strokes[0]["tool"], "pull")
        self.assertEqual(strokes[0]["radius_cm"], 18)
        for got, real in zip(strokes[0]["at_cm"], wanted):
            self.assertAlmostEqual(got, real, places=2)
        self.assertEqual(len(w._viewport.stroke_markers), 1)

        # A crease from one real surface point to another.
        w._tool_buttons["crease"].click()
        x2, y2 = self._clay_pixel(w, skip=40)
        QtTest.QTest.mousePress(w._viewport, QtCore.Qt.LeftButton,
                                QtCore.Qt.NoModifier, QtCore.QPoint(x, y))
        QtTest.QTest.mouseRelease(w._viewport, QtCore.Qt.LeftButton,
                                  QtCore.Qt.NoModifier,
                                  QtCore.QPoint(x2, y2))
        self.assertEqual(len(strokes), 2)
        self.assertEqual(strokes[1]["tool"], "crease")
        self.assertIn("from_cm", strokes[1])
        self.assertIn("to_cm", strokes[1])

        # Every other brush, through the same click path.
        for tool in ("push", "carve", "smooth", "detail"):
            w._tool_buttons[tool].click()
            QtTest.QTest.mouseClick(w._viewport, QtCore.Qt.LeftButton,
                                    QtCore.Qt.NoModifier,
                                    QtCore.QPoint(x, y))
        self.assertEqual([s["tool"] for s in strokes],
                         ["pull", "crease", "push", "carve",
                          "smooth", "detail"])
        self.assertEqual(w._desc["parts"][0]["sculpt_resolution"], 2)
        self.assertEqual(desc_mod.validate(w._desc), [])
        self.assertTrue(w.save(), w._status.text())
        on_disk = json.loads(self.job.desc_path.read_text())
        self.assertEqual(on_disk["parts"][0]["sculpt"], strokes)

    def test_status_stays_current_across_picks_edits_and_save(self):
        w = self.window
        self.assertEqual(w._status.text(), "Choose a job to begin.")
        w = self.open_job()
        self.assertEqual(
            w._status.text(),
            "Editor Fixture: Brush. No part picked yet. Saved.")
        w.resize(1366, 768)
        w.show()
        self._app.processEvents()
        QtTest.QTest.qWait(120)
        self._app.processEvents()
        w._brush_part.setCurrentIndex(w._brush_part.findData("body"))
        self.assertIn("body picked, no stroke picked. Saved.",
                      w._status.text())
        w._tool_buttons["pull"].click()
        self.assertIn("body picked, Pull brush, no stroke picked.",
                      w._status.text())
        w._paint_btn.click()
        x, y = self._clay_pixel(w)
        QtTest.QTest.mouseClick(w._viewport, QtCore.Qt.LeftButton,
                                QtCore.Qt.NoModifier,
                                QtCore.QPoint(x, y))
        self.assertIn("stroke 1. Pull picked. Changed, not saved yet.",
                      w._status.text())
        self.assertNotIn("Nothing is selected", w._status.text())
        w._paint_btn.click()

        w._tabs.setCurrentIndex(1)
        self.assertIn("Cameras. No camera picked yet. "
                      "Changed, not saved yet.", w._status.text())
        camera = self.add("cameras")
        self.assertIn("Cameras. Camera picked.", w._status.text())
        self.set_text(camera.form, "name", "Close")
        self.assertIn("Cameras. Close picked. Changed, not saved yet.",
                      w._status.text())
        camera.rows.setCurrentRow(-1)
        self.assertIn("No camera picked yet.", w._status.text())
        camera.rows.setCurrentRow(0)
        self.assertIn("Close picked.", w._status.text())

        w._tabs.setCurrentIndex(2)
        w._tabs.currentWidget().setCurrentIndex(1)
        self.assertIn("Lighting, Room and lamps. "
                      "No lamp part picked yet.", w._status.text())
        w._lamp_rows.setCurrentRow(0)
        self.assertIn("lamp_a picked.", w._status.text())

        self.assertTrue(w.save(), w._status.text())
        self.assertIn("Lighting, Room and lamps. lamp_a picked. Saved.",
                      w._status.text())
        self.assertNotIn("Changed, not saved", w._status.text())
        w._tabs.setCurrentIndex(0)
        self.assertIn("Brush. body picked, Pull brush, "
                      "stroke 1. Pull picked. Saved.", w._status.text())

    def test_bench_rail_and_menu_open_the_editor(self):
        from skullpt.qtbench import BenchWindow

        bench = BenchWindow(self.ws)
        try:
            bench._open_window("editor")
            opened = bench._child_windows["editor"]
            self.assertIsInstance(opened, SceneEditorWindow)
            self.assertTrue(opened.isVisible())
            self.assertEqual(opened._jobs.currentRow(), -1)
        finally:
            bench.close()

    def test_a_missed_click_places_nothing(self):
        w = self.open_job()
        w.resize(1366, 768)
        w.show()
        self._app.processEvents()
        w._brush_part.setCurrentIndex(w._brush_part.findData("body"))
        w._tool_buttons["pull"].click()
        w._paint_btn.click()
        QtTest.QTest.mouseClick(w._viewport, QtCore.Qt.LeftButton,
                                QtCore.Qt.NoModifier, QtCore.QPoint(2, 2))
        self.assertNotIn("sculpt", w._desc["parts"][0])
        self.assertIn("missed", w._status.text())


if __name__ == "__main__":
    unittest.main()
