"""Live brush clay in Settings and Brush.

These drive the real editor controls and mouse path, then read the
clay the viewport was actually handed.  The fixture clay is fineness
2, so the subdivided bases stay cheap while every stroke still runs
the shared sculpt maths on the real clay mesh.
"""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from skullpt.jobs import Job

try:
    from PySide6 import QtCore, QtTest, QtWidgets

    from skullpt import qtdesign
    from skullpt.qteditor import SceneEditorWindow

    HAS_QT = True
except ImportError:
    HAS_QT = False


def fixture():
    return {
        "name": "Live Brush Fixture", "kind": "scene",
        "parts": [
            {"id": "body", "type": "block", "shape": "sphere",
             "position_cm": [-30, -20, 20], "size_cm": [60, 40, 70],
             "material": "#315f7d", "sculpt_resolution": 2},
            {"id": "arm", "type": "block", "shape": "box",
             "position_cm": [35, -8, 55], "size_cm": [55, 14, 14],
             "material": "#7d4a31", "sculpt_resolution": 2},
        ],
        "cameras": [], "constraints": [], "budget": {"max_tris": 500000},
        "rubric": [], "style": {}, "tags": [],
    }


class _Bench:
    def refresh(self):
        pass


@unittest.skipUnless(HAS_QT, "PySide6 not installed")
class LiveBrushTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = (QtWidgets.QApplication.instance()
                    or QtWidgets.QApplication([]))
        qtdesign.apply_theme(cls._app)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._windows = []

    def tearDown(self):
        for window in self._windows:
            window.close()
        self._app.processEvents()

    # -- driving the real window ---------------------------------------
    def open_job(self, desc=None):
        workspace = Path(self.tmp.name) / f"workspace{len(self._windows)}"
        (workspace / "jobs").mkdir(parents=True)
        Job.create(workspace / "jobs", desc or fixture())
        window = SceneEditorWindow(_Bench(), workspace)
        self._windows.append(window)
        window._jobs.setCurrentRow(0)
        window.resize(1366, 768)
        window.show()
        self._app.processEvents()
        QtTest.QTest.qWait(60)
        self._app.processEvents()
        return window

    def prepare(self, w, part="body", tool="pull",
                radius="12", strength="3"):
        w._brush_part.setCurrentIndex(w._brush_part.findData(part))
        w._tool_buttons[tool].click()
        if radius is not None:
            w._brush_numbers["radius_cm"].setText(radius)
        if strength is not None:
            w._brush_numbers["strength_cm"].setText(strength)
        if not w._paint_btn.isChecked():
            w._paint_btn.click()
        self.assertTrue(w._viewport.brush_mode)
        return w

    def clay_pixels(self, w, part="body"):
        view = w._viewport
        # Coarse grid on purpose: each pick walks the part's
        # triangles in Python, and a handful of real pixels is all
        # these tests need.
        hits = [(x, y)
                for y in range(20, view.height() - 20, 20)
                for x in range(20, view.width() - 20, 20)
                if view.pick_surface(x, y, part)]
        self.assertGreaterEqual(
            len(hits), 9, f"{part} is not on screen to click")
        return hits

    def click(self, w, pixel):
        QtTest.QTest.mouseClick(w._viewport, QtCore.Qt.LeftButton,
                                QtCore.Qt.NoModifier,
                                QtCore.QPoint(*pixel))
        self._app.processEvents()

    def clay(self, w, part="body"):
        meshes = w._viewport.live_sculpt_meshes
        self.assertIn(part, meshes, f"no live clay for {part}")
        return meshes[part]

    def assert_bent(self, mesh):
        self.assertGreater(mesh["changed_vertices"], 0)
        self.assertGreater(mesh["max_displacement_cm"], 0)
        self.assertTrue(mesh["applied_strokes"])

    def assert_unbent(self, mesh):
        self.assertEqual(mesh["changed_vertices"], 0)
        self.assertEqual(mesh["max_displacement_cm"], 0)
        self.assertEqual(mesh["applied_strokes"], ())

    def set_stroke_field(self, w, key, text):
        edit = w._stroke_form.control(key)
        edit.setText(str(text))
        edit.editingFinished.emit()
        self._app.processEvents()

    # -- the clay itself -------------------------------------------------
    def test_pull_click_bends_the_clay_in_the_editor(self):
        w = self.prepare(self.open_job())
        before = self.clay(w)
        self.assertEqual(before["levels"], 2)
        self.assert_unbent(before)

        pixels = self.clay_pixels(w)
        self.click(w, pixels[len(pixels) // 2])

        self.assertEqual(len(w._desc["parts"][0]["sculpt"]), 1)
        after = self.clay(w)
        self.assert_bent(after)
        self.assertEqual(after["applied_strokes"], (0,))
        # A 3 cm pull, felt through its falloff, never more than asked.
        self.assertGreater(after["max_displacement_cm"], 0.5)
        self.assertLessEqual(after["max_displacement_cm"], 3.0 + 1e-9)
        self.assertNotEqual(after["version"], before["version"])
        self.assertNotEqual(after["vertices_cm"], before["vertices_cm"])
        # The unsculpted, unchosen part needs no clay mesh at all.
        self.assertNotIn("arm", w._viewport.live_sculpt_meshes)

    def test_default_fineness_pick_produces_live_clay(self):
        # Nobody set a fineness: the combo reads "Not set, build
        # uses 3".  That used to reach the clay as a None resolution
        # and be refused, so the default state had no live clay at
        # all.  A box on purpose -- default fineness 3 on a sphere
        # is 17k vertices and every pick walks its triangles in
        # Python, and the unset path is the same code either way.
        desc = fixture()
        desc["parts"] = desc["parts"][:1]
        desc["parts"][0]["shape"] = "box"
        del desc["parts"][0]["sculpt_resolution"]
        w = self.prepare(self.open_job(desc))

        self.assertNotIn("sculpt_resolution", w._desc["parts"][0])
        self.assertIsNone(w._fineness.currentData())
        before = self.clay(w)
        self.assertEqual(before["levels"], 3)
        self.assert_unbent(before)

        pixels = self.clay_pixels(w)
        self.click(w, pixels[len(pixels) // 2])
        self.assertEqual(len(w._desc["parts"][0]["sculpt"]), 1)
        after = self.clay(w)
        self.assertEqual(after["levels"], 3)
        self.assert_bent(after)

    def test_only_the_chosen_stroke_keeps_a_marker(self):
        w = self.prepare(self.open_job())
        pixels = self.clay_pixels(w)
        for at in (len(pixels) // 4, len(pixels) // 2,
                   3 * len(pixels) // 4):
            self.click(w, pixels[at])
            # However many strokes land, the bent clay shows them;
            # rings never pile up over it.
            self.assertLessEqual(len(w._viewport.stroke_markers), 1)

        strokes = w._desc["parts"][0]["sculpt"]
        self.assertEqual(len(strokes), 3)
        self.assert_bent(self.clay(w))
        self.assertEqual(self.clay(w)["applied_strokes"], (0, 1, 2))
        markers = w._viewport.stroke_markers
        self.assertEqual(len(markers), 1)
        self.assertTrue(markers[0]["chosen"])
        self.assertEqual(markers[0]["at_cm"], strokes[-1]["at_cm"])

        w._stroke_rows.setCurrentRow(0)
        self.assertEqual(len(w._viewport.stroke_markers), 1)
        self.assertEqual(w._viewport.stroke_markers[0]["at_cm"],
                         strokes[0]["at_cm"])
        w._stroke_rows.setCurrentRow(-1)
        self.assertEqual(w._viewport.stroke_markers, [])

    def test_brush_defaults_are_sized_to_the_part(self):
        w = self.open_job()
        # Body is 60 by 40 by 70 cm: middle size 60, reach 15% of it.
        w._brush_part.setCurrentIndex(w._brush_part.findData("body"))
        radius = float(w._brush_numbers["radius_cm"].text())
        self.assertNotEqual(radius, 20)
        self.assertAlmostEqual(radius, 60 * 0.15)
        self.assertAlmostEqual(
            float(w._brush_numbers["strength_cm"].text()), 2.7)
        self.assertAlmostEqual(w._viewport.brush_radius_cm, radius)

        # The thin arm gets a thin brush, not the body's reach.
        w._brush_part.setCurrentIndex(w._brush_part.findData("arm"))
        arm_radius = float(w._brush_numbers["radius_cm"].text())
        self.assertAlmostEqual(arm_radius, 14 * 0.15)
        self.assertLess(arm_radius, radius / 3)
        self.assertAlmostEqual(w._viewport.brush_radius_cm, arm_radius)

    def test_undo_puts_the_clay_back(self):
        w = self.prepare(self.open_job())
        before = self.clay(w)
        pixels = self.clay_pixels(w)
        self.click(w, pixels[len(pixels) // 2])
        bent = self.clay(w)
        self.assert_bent(bent)

        w.undo()
        self._app.processEvents()
        self.assertNotIn("sculpt", w._desc["parts"][0])
        restored = self.clay(w)  # still chosen, so its clay stays up
        self.assert_unbent(restored)
        self.assertEqual(restored["version"], before["version"])
        self.assertNotEqual(restored["version"], bent["version"])
        self.assertEqual(restored["vertices_cm"], before["vertices_cm"])
        self.assertEqual(w._viewport.stroke_markers, [])

    def test_stroke_form_edit_and_remove_rebend_the_clay(self):
        w = self.prepare(self.open_job())
        pixels = self.clay_pixels(w)
        self.click(w, pixels[len(pixels) // 2])
        bent = self.clay(w)
        self.assert_bent(bent)
        self.assertEqual(w._stroke_rows.currentRow(), 0)

        # Twice the clay movement in the form, twice the bend.
        self.set_stroke_field(w, "strength_cm", "6")
        stronger = self.clay(w)
        self.assertEqual(w._desc["parts"][0]["sculpt"][0]["strength_cm"], 6)
        self.assertNotEqual(stronger["version"], bent["version"])
        self.assertAlmostEqual(
            stronger["max_displacement_cm"],
            bent["max_displacement_cm"] * 2, places=6)
        self.assertEqual(stronger["changed_vertices"],
                         bent["changed_vertices"])

        with mock.patch.object(
                QtWidgets.QMessageBox, "question",
                return_value=QtWidgets.QMessageBox.Yes):
            w._remove_stroke_btn.click()
        self._app.processEvents()
        self.assertEqual(w._desc["parts"][0]["sculpt"], [])
        self.assert_unbent(self.clay(w))
        self.assertNotEqual(self.clay(w)["version"], stronger["version"])
        self.assertEqual(w._viewport.stroke_markers, [])

    def test_crease_presses_during_the_drag_then_is_kept(self):
        w = self.prepare(self.open_job(), tool="crease",
                         radius="10", strength="3")
        before = self.clay(w)
        pixels = self.clay_pixels(w)
        start = pixels[int(len(pixels) * 0.35)]
        end = pixels[int(len(pixels) * 0.65)]
        a = w._viewport.pick_surface(*start, "body")["at_cm"]
        b = w._viewport.pick_surface(*end, "body")["at_cm"]
        self.assertGreater(
            math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3))), 5)

        QtTest.QTest.mousePress(w._viewport, QtCore.Qt.LeftButton,
                                QtCore.Qt.NoModifier,
                                QtCore.QPoint(*start))
        QtTest.QTest.mouseMove(w._viewport, QtCore.QPoint(*end))
        self._app.processEvents()
        # In the air: one temporary stroke bends the clay, and the
        # description has nothing written yet.
        self.assertIsNotNone(w._clay_temp)
        self.assertEqual(w._clay_temp["tool"], "crease")
        self.assertNotIn("sculpt", w._desc["parts"][0])
        dragging = self.clay(w)
        self.assert_bent(dragging)
        self.assertNotEqual(dragging["version"], before["version"])

        QtTest.QTest.mouseRelease(w._viewport, QtCore.Qt.LeftButton,
                                  QtCore.Qt.NoModifier,
                                  QtCore.QPoint(*end))
        self._app.processEvents()
        self.assertIsNone(w._clay_temp)
        strokes = w._desc["parts"][0]["sculpt"]
        self.assertEqual(len(strokes), 1)
        self.assertEqual(strokes[0]["tool"], "crease")
        kept = self.clay(w)
        self.assert_bent(kept)
        # Released where the drag already was, so the kept bend is
        # the bend that was on screen, not a second guess at it.
        self.assertEqual(kept["version"], dragging["version"])
        self.assertEqual(kept["vertices_cm"], dragging["vertices_cm"])

    def test_repeat_copy_bends_with_the_part(self):
        desc = fixture()
        desc["parts"][0]["repeat"] = {"count": 2, "step_cm": [115, 0, 0]}
        # Keep the arm clear of the copy, so only the repeat is in play.
        desc["parts"] = desc["parts"][:1]
        w = self.prepare(self.open_job(desc))
        self.assert_unbent(self.clay(w, "body"))
        self.assert_unbent(self.clay(w, "body_2"))

        pixels = self.clay_pixels(w)
        self.click(w, pixels[len(pixels) // 2])

        first, copy_mesh = self.clay(w, "body"), self.clay(w, "body_2")
        self.assert_bent(first)
        self.assert_bent(copy_mesh)
        # The same stroke, moved the way the build moves it: the copy
        # bends by the same vertices and the same furthest move.
        self.assertEqual(copy_mesh["changed_vertices"],
                         first["changed_vertices"])
        self.assertAlmostEqual(copy_mesh["max_displacement_cm"],
                               first["max_displacement_cm"], places=6)
        self.assertAlmostEqual(
            copy_mesh["bounds"]["min"][0] - first["bounds"]["min"][0],
            115, places=6)

    def test_invalid_mid_edit_stroke_skips_instead_of_crashing(self):
        w = self.prepare(self.open_job())
        pixels = self.clay_pixels(w)
        self.click(w, pixels[len(pixels) // 2])
        bent = self.clay(w)
        self.assert_bent(bent)

        # Half-edited by number: a reach below zero is not a stroke
        # the build would take, so the clay simply does not apply it.
        self.set_stroke_field(w, "radius_cm", "-5")
        skipped = self.clay(w)
        self.assert_unbent(skipped)
        self.assertNotEqual(skipped["version"], bent["version"])
        self.assertFalse(w.save())  # and saving still refuses it

        # Fixing the number bends the same clay again, in place.
        self.set_stroke_field(w, "radius_cm", "12")
        fixed = self.clay(w)
        self.assert_bent(fixed)
        self.assertEqual(fixed["version"], bent["version"])
        self.assertEqual(fixed["vertices_cm"], bent["vertices_cm"])

        # A stroke with its place cleared mid-edit is skipped too.
        place = w._stroke_form.control("at_cm").edits
        for edit in place:
            edit.setText("")
        place[0].editingFinished.emit()
        self._app.processEvents()
        self.assert_unbent(self.clay(w))
        w.undo()
        self.assert_bent(self.clay(w))


if __name__ == "__main__":
    unittest.main()
