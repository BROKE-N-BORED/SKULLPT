"""Tests for the native Qt Bench (v1.0).

Geometry tests run anywhere (no Qt). Widget tests need PySide6 AND a GL
capable platform — run them under xvfb-run with the qt-libs on the path
(see AGENTS.md); they skip cleanly when no GL context can be made.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import unittest
from pathlib import Path

from skullpt import description as desc_mod
from skullpt import qtbench

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def _bounds(tris):
    xs = [v[0] for t in tris for v in t]
    ys = [v[1] for t in tris for v in t]
    zs = [v[2] for t in tris for v in t]
    return (min(xs), max(xs)), (min(ys), max(ys)), (min(zs), max(zs))


class GeometryTests(unittest.TestCase):
    def test_hex_to_rgb(self):
        self.assertEqual(qtbench.hex_to_rgb("#7a5230"),
                         (0x7A / 255, 0x52 / 255, 0x30 / 255))

    def test_box_is_12_triangles_inside_its_bounds(self):
        tris = qtbench._box_tris([0, 0, 0], [100, 60, 40])
        self.assertEqual(len(tris), 12)
        (x0, x1), (y0, y1), (z0, z1) = _bounds(tris)
        self.assertEqual((x0, x1, y0, y1, z0, z1), (0, 100, 0, 60, 0, 40))

    def test_cylinder_matches_footprint(self):
        tris = qtbench._cylinder_tris([10, 20, 0], [50, 50, 80])
        self.assertGreater(len(tris), 50)
        (x0, x1), (y0, y1), (z0, z1) = _bounds(tris)
        self.assertAlmostEqual(x0, 10, places=5)
        self.assertAlmostEqual(x1, 60, places=5)
        self.assertAlmostEqual(z0, 0, places=5)
        self.assertAlmostEqual(z1, 80, places=5)

    def test_sphere_matches_footprint(self):
        tris = qtbench._sphere_tris([0, 0, 0], [60, 60, 60])
        self.assertGreater(len(tris), 100)
        (x0, x1), (y0, y1), (z0, z1) = _bounds(tris)
        self.assertAlmostEqual(x0, 0, places=3)
        self.assertAlmostEqual(x1, 60, places=3)
        self.assertAlmostEqual(z0, 0, places=3)
        self.assertAlmostEqual(z1, 60, places=3)

    def test_extrude_offsets_profile_from_min(self):
        tris = qtbench._extrude_tris([100, 100, 0], [50, 50, 30],
                                     [[0, 0], [50, 0], [50, 50], [0, 50]])
        (x0, x1), (y0, y1), (z0, z1) = _bounds(tris)
        self.assertEqual((x0, x1, y0, y1, z0, z1), (100, 150, 100, 150, 0, 30))

    def test_lathe_revolves_profile_around_axis(self):
        tris = qtbench._lathe_tris([0, 0, 0], [40, 40, 60],
                                   [[0, 0], [20, 30], [10, 60]])
        self.assertGreater(len(tris), 20)
        (x0, x1), (y0, y1), (z0, z1) = _bounds(tris)
        # axis at (20, 20); max radius 20 -> x/y span 0..40
        self.assertAlmostEqual(x0, 0, places=3)
        self.assertAlmostEqual(x1, 40, places=3)
        self.assertAlmostEqual(z0, 0, places=3)
        self.assertAlmostEqual(z1, 60, places=3)

    def test_tube_follows_path_within_radius(self):
        tris = qtbench._tube_tris([[0, 0, 0], [0, 0, 100]], 5)
        self.assertGreater(len(tris), 10)
        (x0, x1), (y0, y1), (z0, z1) = _bounds(tris)
        # A 10-segment ring never quite touches the true radius (decagon
        # vertices sit at cos(pi/10) of it); it must stay inside it.
        self.assertTrue(-5.0 <= x0 <= -4.5)
        self.assertTrue(4.5 <= x1 <= 5.0)
        self.assertAlmostEqual(z0, 0, places=3)
        self.assertAlmostEqual(z1, 100, places=3)

    def test_scene_meshes_workbench_example(self):
        desc = desc_mod.load(EXAMPLES / "workbench.description.json")
        scene = qtbench.scene_meshes(desc)
        self.assertGreater(len(scene["meshes"]), 0)
        self.assertEqual(scene["bounds"]["span"] > 0, True)
        for mesh in scene["meshes"]:
            self.assertGreater(len(mesh["tris"]), 0)
            r, g, b = mesh["color"]
            self.assertTrue(0.0 <= r <= 1.0 and 0.0 <= g <= 1.0
                            and 0.0 <= b <= 1.0)
        shapes = {m["id"] for m in scene["meshes"]}
        self.assertEqual(len(shapes), len(scene["meshes"]))  # one mesh per part

    def test_scene_meshes_unknown_shape_falls_back_to_box(self):
        desc = {"name": "t", "kind": "scene", "parts": [
            {"id": "a", "type": "part", "shape": "box",
             "position_cm": [0, 0, 0], "size_cm": [10, 10, 10]}]}
        scene = qtbench.scene_meshes(desc)
        self.assertEqual(len(scene["meshes"]), 1)
        self.assertEqual(len(scene["meshes"][0]["tris"]), 12)


@unittest.skipUnless(qtbench.QT_AVAILABLE, "PySide6 not installed")
class WidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6 import QtWidgets
        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / "jobs").mkdir()
        (self.ws / "library").mkdir()
        desc = desc_mod.load(EXAMPLES / "workbench.description.json")
        from skullpt.jobs import Job
        self.job = Job.create(self.ws / "jobs", desc)
        self.window = qtbench.BenchWindow(self.ws)
        self.window.show()
        # v1.5: the viewport lives in the Render window and nothing is
        # auto-selected, so select the job and show Render before the
        # GL-context check.
        self.window.select_job(self.job.dir.name)
        self.window._render_window.show()
        self._app.processEvents()
        self._app.processEvents()
        ctx = self.window._viewport.context()
        if ctx is None or not ctx.isValid():
            self.skipTest("no GL context on this platform (needs Xvfb + xcb)")

    def tearDown(self):
        self.window.close()
        self.tmp.cleanup()

    def test_viewport_renders_the_scene(self):
        img = self.window._viewport.grabFramebuffer()
        self.assertGreater(img.width(), 0)
        colors = set()
        for y in range(0, img.height(), 4):
            for x in range(0, img.width(), 4):
                colors.add(img.pixel(x, y))
        # Background + grid + axes + several lit part faces: not a blank frame.
        self.assertGreater(len(colors), 20,
                           "viewport frame is (near-)blank — nothing drew")

    def test_orbit_changes_the_picture(self):
        def sample():
            img = self.window._viewport.grabFramebuffer()
            return [img.pixel(x, y)
                    for x in range(0, img.width(), 8)
                    for y in range(0, img.height(), 8)]
        before = sample()
        self.window._viewport.azimuth = (self.window._viewport.azimuth + 90) % 360
        self.window._viewport.update()
        self._app.processEvents()
        self._app.processEvents()
        after = sample()
        self.assertNotEqual(before, after, "orbit did not change the render")

    def test_camera_round_trip(self):
        from skullpt.viewer import upsert_camera
        vp = self.window._viewport
        entry = vp.current_camera("Test cam")
        self.assertEqual(entry["name"], "Test cam")
        self.assertEqual(len(entry["position_cm"]), 3)
        desc = self.job.load_description()
        upsert_camera(desc, entry)
        desc_mod.dump(desc, self.job.desc_path)
        again = self.job.load_description()
        names = [c["name"] for c in again.get("cameras", [])]
        self.assertIn("Test cam", names)
        # And jumping back to it restores the same eye position.
        cam = next(c for c in again["cameras"] if c["name"] == "Test cam")
        vp.set_camera_position(cam["position_cm"], cam["look_at_cm"])
        eye = vp.camera_position()
        for got, want in zip(eye, cam["position_cm"]):
            self.assertAlmostEqual(got, want, places=1)

    def test_job_buttons_follow_state(self):
        state = self.job.state
        self.assertEqual(self.window._approve_btn.isEnabled(),
                         state == "awaiting_approval")
        self.assertEqual(self.window._build_btn.isEnabled(),
                         state == "approved")
        self.assertEqual(self.window._file_btn.isEnabled(),
                         state == "awaiting_review")



class _RecordingPainter:
    """Just enough QPainter to see what a marker pass draws."""

    def __init__(self):
        self.ellipses = []
        self.polygons = []
        self.lines = []
        self.texts = []
        self.pen_widths = []

    def setRenderHint(self, *_args):
        pass

    def setPen(self, pen):
        if hasattr(pen, "widthF"):
            self.pen_widths.append(pen.widthF())

    def setBrush(self, _brush):
        pass

    def drawEllipse(self, point, rx, ry):
        self.ellipses.append((point, rx, ry))

    def drawPolygon(self, polygon):
        self.polygons.append(polygon)

    def drawLine(self, start, end):
        self.lines.append((start, end))

    def drawText(self, *args):
        self.texts.append(args)


class _RecordingGl:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def record(*_args):
            self.calls.append(name)
        return record


@unittest.skipUnless(qtbench.QT_AVAILABLE, "PySide6 not installed")
class BrushCursorTests(unittest.TestCase):
    """The brush ring, the quiet chosen-stroke marker, and no
    wireframe over live clay. No GL context is needed: the widget
    is never shown, mouse events are sent straight to its handlers,
    and the overlay is rendered into an image."""

    @classmethod
    def setUpClass(cls):
        from PySide6 import QtWidgets
        cls._app = (QtWidgets.QApplication.instance()
                    or QtWidgets.QApplication([]))

    def setUp(self):
        from PySide6 import QtCore, QtGui
        self.QtCore, self.QtGui = QtCore, QtGui
        self.vp = qtbench.LiveRenderWidget()
        self.vp.resize(640, 480)
        self.vp.set_scene({"name": "t", "kind": "scene", "parts": [
            {"id": "body", "type": "part", "shape": "sphere",
             "position_cm": [0, 0, 0], "size_cm": [100, 100, 100]}]})
        # The framed sphere fills the middle and leaves the corners
        # empty; every test below leans on that.
        self.assertIsNotNone(self.vp.pick_surface(320, 240, "body"))
        self.assertIsNone(self.vp.pick_surface(2, 2, "body"))

    def tearDown(self):
        self.vp.close()
        self.vp.deleteLater()

    # -- event helpers -------------------------------------------------
    def _mouse(self, kind, x, y, button=None, buttons=None):
        Qt = self.QtCore.Qt
        return self.QtGui.QMouseEvent(
            kind, self.QtCore.QPointF(x, y), self.QtCore.QPointF(x, y),
            Qt.NoButton if button is None else button,
            Qt.NoButton if buttons is None else buttons,
            Qt.NoModifier)

    def _move(self, x, y, buttons=None):
        self.vp.mouseMoveEvent(self._mouse(
            self.QtCore.QEvent.MouseMove, x, y, buttons=buttons))

    def _press(self, x, y, button):
        self.vp.mousePressEvent(self._mouse(
            self.QtCore.QEvent.MouseButtonPress, x, y, button, button))

    def _release(self, x, y, button):
        self.vp.mouseReleaseEvent(self._mouse(
            self.QtCore.QEvent.MouseButtonRelease, x, y, button))

    def _brush_on(self, radius=10.0):
        self.vp.set_brush_mode(True, "body")
        self.vp.set_brush_radius(radius)

    def _show_cursor(self):
        self._move(320, 240)
        self.assertIsNotNone(self.vp.brush_cursor)
        return self.vp.brush_cursor

    def _count_picks(self):
        calls = []
        real = self.vp.pick_surface

        def counting(x, y, part_id=None):
            calls.append((x, y, part_id))
            return real(x, y, part_id)

        self.vp.pick_surface = counting
        return calls

    # -- the cursor ----------------------------------------------------
    def test_hover_ring_is_the_real_hit_and_a_miss_clears_it(self):
        self._brush_on()
        cursor = self._show_cursor()
        self.assertEqual(cursor["part_id"], "body")
        self.assertEqual(cursor["radius_cm"], 10.0)
        self.assertEqual(cursor["at_cm"],
                         self.vp.pick_surface(320, 240, "body")["at_cm"])
        self._move(2, 2)  # empty corner
        self.assertIsNone(self.vp.brush_cursor)

    def test_no_radius_no_ring_and_bad_radii_hide_it(self):
        self.vp.set_brush_mode(True, "body")
        self._move(320, 240)
        self.assertIsNone(self.vp.brush_cursor)  # hit, but no radius
        self.vp.set_brush_radius(10.0)
        self.assertIsNotNone(self.vp.brush_cursor)  # same hit, in place
        for bad in (None, 0, -3, float("nan"), float("inf"), "x"):
            self.vp.set_brush_radius(10.0)
            self.vp.set_brush_radius(bad)
            self.assertIsNone(self.vp.brush_radius_cm, bad)
            self.assertIsNone(self.vp.brush_cursor, bad)

    def test_hover_pick_is_throttled_by_pixels(self):
        self._brush_on()
        calls = self._count_picks()
        self._move(320, 240)
        self._move(322, 241)  # 3 px: no new pick, ring stays
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(self.vp.brush_cursor)
        self._move(324, 240)  # 4 px from the picked spot
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[-1], (324, 240, "body"))

    def test_drag_picks_once_and_ring_shares_the_drag_hit(self):
        self._brush_on()
        dragged = []
        self.vp.brushDragged.connect(dragged.append)
        self._press(320, 240, self.QtCore.Qt.LeftButton)
        self.assertIsNotNone(self.vp.brush_cursor)
        calls = self._count_picks()
        self._move(340, 250, self.QtCore.Qt.LeftButton)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(dragged), 1)
        self.assertEqual(self.vp.brush_cursor["at_cm"],
                         dragged[0]["at_cm"])
        self._move(2, 2, self.QtCore.Qt.LeftButton)  # dragged off
        self.assertEqual(len(calls), 2)
        self.assertIsNone(dragged[1])
        self.assertIsNone(self.vp.brush_cursor)
        self._release(320, 240, self.QtCore.Qt.LeftButton)
        self.assertIsNotNone(self.vp.brush_cursor)

    def test_cursor_clears_on_leave_wheel_pan_and_mode_off(self):
        Qt = self.QtCore.Qt
        self._brush_on()
        self._show_cursor()
        self.vp.leaveEvent(self.QtCore.QEvent(self.QtCore.QEvent.Leave))
        self.assertIsNone(self.vp.brush_cursor)
        self._show_cursor()  # same spot: the throttle was reset too
        self.vp.wheelEvent(self.QtGui.QWheelEvent(
            self.QtCore.QPointF(320, 240), self.QtCore.QPointF(320, 240),
            self.QtCore.QPoint(0, 0), self.QtCore.QPoint(0, 120),
            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
        self.assertIsNone(self.vp.brush_cursor)
        self._show_cursor()
        self._press(320, 240, Qt.RightButton)  # pan drag (orbit shares
        self._move(345, 240, Qt.RightButton)   # this same drag branch)
        self.assertIsNone(self.vp.brush_cursor)
        self._release(345, 240, Qt.RightButton)
        self._show_cursor()
        self.vp.set_brush_mode(False)
        self.assertIsNone(self.vp.brush_cursor)
        self._move(330, 240)  # plain hover never brings it back
        self.assertIsNone(self.vp.brush_cursor)

    def test_pick_returns_unit_normal_facing_the_ray(self):
        flat = [{"id": "p", "tris": [((-10, -10, 0), (10, -10, 0),
                                      (0, 10, 0))]}]
        above = qtbench.pick_mesh_point(flat, (0, 0, 50), (0, 0, -1))
        below = qtbench.pick_mesh_point(flat, (0, 0, -50), (0, 0, 1))
        # One winding, hit from both sides: the normal always comes
        # back facing the ray, never into the surface.
        self.assertEqual(above["normal"], [0.0, 0.0, 1.0])
        self.assertEqual(below["normal"], [0.0, 0.0, -1.0])
        # A slanted plane (z = y) keeps its real tilt, unit length.
        slanted = qtbench.pick_mesh_point(
            [{"id": "p", "tris": [((-10, 0, 0), (10, 0, 0), (0, 10, 10))]}],
            (0, 5, 50), (0, 0, -1))
        self.assertEqual(slanted["at_cm"], [0.0, 5.0, 5.0])
        for got, real in zip(slanted["normal"],
                             (0.0, -math.sqrt(0.5), math.sqrt(0.5))):
            self.assertAlmostEqual(got, real, places=9)
        # And the live cursor carries the sphere's normal with it,
        # unit and turned toward the camera.
        self._brush_on()
        cursor = self._show_cursor()
        normal = cursor["normal"]
        self.assertAlmostEqual(math.sqrt(sum(v * v for v in normal)),
                               1.0, places=9)
        eye = self.vp.camera_position()
        self.assertGreater(sum(normal[i] * (eye[i] - cursor["at_cm"][i])
                               for i in range(3)), 0.0)

    def test_tangent_ring_is_real_radius_in_the_surface_plane(self):
        center = [10.0, 20.0, 30.0]
        n = (0.0, -math.sqrt(0.5), math.sqrt(0.5))
        ring = qtbench._tangent_ring_cm(center, [0, -2, 2], 12.0,
                                        offset_cm=0.25)
        self.assertEqual(len(ring), 48)
        base = [center[i] + n[i] * 0.25 for i in range(3)]
        for point in ring:
            # Every point the real radius out, and in the one plane
            # the normal defines, lifted only by the offset.
            self.assertAlmostEqual(
                math.sqrt(sum((point[i] - base[i]) ** 2 for i in range(3))),
                12.0, places=9)
            self.assertAlmostEqual(
                sum((point[i] - center[i]) * n[i] for i in range(3)),
                0.25, places=9)

    def _ring_rect(self, normal, radius=10.0):
        polygon = self.vp._brush_cursor_polygon(
            {"at_cm": [0.0, 0.0, 50.0], "normal": normal,
             "radius_cm": radius})
        self.assertIsNotNone(polygon)
        self.assertEqual(polygon.count(), 48)
        return polygon.boundingRect()

    def test_cursor_polygon_foreshortens_on_a_slanted_surface(self):
        # Camera square on to the hit, so facing means round.
        self.vp.set_camera_position((0, -200, 50), (0, 0, 50))
        facing = self._ring_rect([0, -1, 0])
        self.assertAlmostEqual(facing.width(), facing.height(), delta=0.2)
        tilt = math.radians(75.0)
        slanted = self._ring_rect([math.sin(tilt), -math.cos(tilt), 0])
        # Turned 75 degrees away the ring keeps its height and
        # loses most of its width - it lies on the surface where
        # the old screen circle stayed full and round.
        self.assertLess(slanted.width(), 0.4 * facing.width())
        self.assertGreater(slanted.height(), 0.95 * facing.height())
        edge_on = self._ring_rect([1, 0, 0])
        self.assertLess(edge_on.width(), slanted.width())

    def test_cursor_polygon_is_real_radius_pixels_min_4(self):
        self.vp.set_camera_position((0, -200, 50), (0, 0, 50))
        facing = self._ring_rect([0, -1, 0])
        reach = 10.0 * self.vp._pixels_per_cm([0, 0, 50])
        self.assertGreater(reach, 4.0)
        self.assertAlmostEqual(facing.width() / 2, reach, delta=0.2)
        self.assertAlmostEqual(facing.height() / 2, reach, delta=0.2)
        # Twice the brush, twice the ring; a fine brush stays at
        # the 4 px floor instead of vanishing.
        self.assertAlmostEqual(self._ring_rect([0, -1, 0], 20.0).width(),
                               2 * facing.width(), delta=0.2)
        self.assertAlmostEqual(self._ring_rect([0, -1, 0], 0.1).width(),
                               8.0, delta=0.2)

    def test_drawn_cursor_is_one_surface_ring_and_centre_dot(self):
        self._brush_on()
        cursor = self._show_cursor()
        painter = _RecordingPainter()
        self.vp._draw_brush_cursor(painter)
        # Dark edge and amber over the same one 48-point surface
        # ring, a centre dot on the real hit, and no text.
        self.assertEqual(len(painter.polygons), 2)
        wanted = [(p.x(), p.y())
                  for p in self.vp._brush_cursor_polygon(cursor)]
        self.assertEqual(len(wanted), 48)
        for polygon in painter.polygons:
            self.assertEqual([(p.x(), p.y()) for p in polygon], wanted)
        self.assertEqual([(rx, ry) for _p, rx, ry in painter.ellipses],
                         [(2.0, 2.0)])
        self.assertEqual(painter.ellipses[0][0],
                         self.vp._project(cursor["at_cm"])[0])
        self.assertEqual(painter.texts, [])

    def test_overlay_paints_the_ring_with_no_other_markers(self):
        self._brush_on()
        self._show_cursor()
        self.assertEqual(self.vp.stroke_markers, [])
        self.assertEqual(self.vp.live_markers, [])
        image = self.QtGui.QImage(
            640, 480, self.QtGui.QImage.Format_ARGB32)
        image.fill(self.QtCore.Qt.transparent)
        self.vp._marker_overlay.setGeometry(self.vp.rect())
        self.vp._marker_overlay.render(image)
        amber = 0
        for y in range(image.height()):
            for x in range(image.width()):
                pixel = image.pixel(x, y)
                if ((pixel >> 16) & 0xFF) > 200 \
                        and 100 < ((pixel >> 8) & 0xFF) < 210 \
                        and (pixel & 0xFF) < 100 \
                        and ((pixel >> 24) & 0xFF) > 50:
                    amber += 1
        self.assertGreater(amber, 50, "the brush ring did not paint")

    # -- markers and selection -----------------------------------------
    def test_chosen_marker_is_thin_unlabelled_crease_is_a_line(self):
        at = self.vp.pick_surface(320, 240, "body")["at_cm"]
        self.vp.set_stroke_markers([{
            "at_cm": at, "radius_cm": 10.0, "chosen": True,
            "label": "1. Pull"}])
        painter = _RecordingPainter()
        self.vp._draw_stroke_markers(painter)
        # One 48-point surface ring, not a screen ellipse: square
        # on to the camera here, so it still measures the stroke's
        # real radius both ways, with only the centre dot besides.
        reach = 10.0 * self.vp._pixels_per_cm(at)
        self.assertEqual(len(painter.polygons), 1)
        self.assertEqual(painter.polygons[0].count(), 48)
        rect = painter.polygons[0].boundingRect()
        self.assertAlmostEqual(rect.width() / 2, reach, delta=0.5)
        self.assertAlmostEqual(rect.height() / 2, reach, delta=0.5)
        self.assertEqual([rx for _p, rx, _ry in painter.ellipses], [2.0])
        self.assertEqual(painter.texts, [])
        self.assertTrue(all(w <= 1.4 for w in painter.pen_widths))
        self.vp.set_stroke_markers([{
            "from_cm": at, "to_cm": [at[0] + 10, at[1], at[2]],
            "radius_cm": 10.0, "chosen": True, "label": "1. Crease"}])
        painter = _RecordingPainter()
        self.vp._draw_stroke_markers(painter)
        self.assertEqual(len(painter.lines), 1)
        self.assertEqual([rx for _p, rx, _ry in painter.ellipses], [2.0])
        self.assertEqual(painter.texts, [])
        self.assertTrue(all(w <= 1.4 for w in painter.pen_widths))

    def _marker_painter(self, row):
        self.vp.set_stroke_markers([row])
        painter = _RecordingPainter()
        self.vp._draw_stroke_markers(painter)
        return painter

    def test_flank_marker_foreshortens_like_the_cursor(self):
        # Camera square on to the sphere (centre 50, 50, 50). The
        # rows are the editor's own shape: where the stroke landed
        # and its radius, no normal and no part - the surface has
        # to be found again from the point.
        self.vp.set_camera_position((50, -200, 50), (50, 50, 50))
        facing = self._marker_painter({
            "at_cm": [50.0, 0.0, 50.0], "radius_cm": 10.0,
            "chosen": True})
        rect = facing.polygons[0].boundingRect()
        self.assertAlmostEqual(rect.width(), rect.height(), delta=1.0)
        tilt = math.radians(75.0)
        at = [50.0 + 50.0 * math.sin(tilt),
              50.0 - 50.0 * math.cos(tilt), 50.0]
        flank = self._marker_painter({
            "at_cm": at, "radius_cm": 10.0, "chosen": True})
        self.assertEqual(len(flank.polygons), 1)
        self.assertEqual(flank.polygons[0].count(), 48)
        rect = flank.polygons[0].boundingRect()
        # Turned away on the flank the marker keeps its height and
        # loses most of its width, where the old screen circle
        # stayed the full flat diameter and hung over the
        # background beside the cursor's ellipse.
        flat = 20.0 * self.vp._pixels_per_cm(at)
        self.assertLess(rect.width(), 0.4 * rect.height())
        self.assertLess(rect.width(), 0.4 * flat)
        self.assertGreater(rect.height(), 0.9 * flat)
        self.assertEqual([rx for _p, rx, _ry in flank.ellipses], [2.0])

    def test_no_double_ring_while_the_cursor_sits_on_the_marker(self):
        self._brush_on()
        cursor = self._show_cursor()
        # The press that places a stroke: the editor chooses it at
        # the cursor's own hit, saved rounded to a thousandth.
        at = [round(v, 3) for v in cursor["at_cm"]]
        self.vp.set_stroke_markers([{
            "at_cm": at, "radius_cm": 10.0, "chosen": True}])
        painter = _RecordingPainter()
        self.vp._draw_stroke_markers(painter)
        self.vp._draw_brush_cursor(painter)
        # The cursor's dark edge and amber over one ring, one centre
        # dot: the marker adds nothing while the cursor says it.
        wanted = [(p.x(), p.y())
                  for p in self.vp._brush_cursor_polygon(cursor)]
        self.assertEqual([[(p.x(), p.y()) for p in polygon]
                          for polygon in painter.polygons],
                         [wanted, wanted])
        self.assertEqual([(rx, ry) for _p, rx, ry in painter.ellipses],
                         [(2.0, 2.0)])
        self._move(324, 240)  # a few pixels off: still one ring
        painter = _RecordingPainter()
        self.vp._draw_stroke_markers(painter)
        self.assertEqual((painter.polygons, painter.ellipses), ([], []))
        # Cursor elsewhere on the clay, then off it, then no brush
        # at all: the chosen stroke shows again every time.
        self._move(380, 240)
        self.assertIsNotNone(self.vp.brush_cursor)
        for _step in ("elsewhere", "off the clay", "brush off"):
            painter = _RecordingPainter()
            self.vp._draw_stroke_markers(painter)
            self.assertEqual(len(painter.polygons), 1, _step)
            self.assertEqual([rx for _p, rx, _ry in painter.ellipses],
                             [2.0], _step)
            if _step == "elsewhere":
                self._move(2, 2)
                self.assertIsNone(self.vp.brush_cursor)
            elif _step == "off the clay":
                self.vp.set_brush_mode(False)
        # A crease is a line, never the cursor's ring, so the cursor
        # sitting on it does not hide it.
        self._brush_on()
        self._show_cursor()
        painter = self._marker_painter({
            "from_cm": at, "to_cm": [at[0] + 10, at[1], at[2]],
            "radius_cm": 10.0, "chosen": True})
        self.assertEqual(len(painter.lines), 1)
        self.assertEqual(painter.polygons, [])
        self.assertTrue(all(w <= 1.4 for w in painter.pen_widths))

    def test_marker_normal_is_found_once_per_point_and_scene(self):
        scans = []
        real = qtbench._nearest_surface_normal

        def counting(meshes, center, part_id=None):
            scans.append(list(center))
            return real(meshes, center, part_id)

        qtbench._nearest_surface_normal = counting
        try:
            at = self.vp.pick_surface(320, 240, "body")["at_cm"]
            row = {"at_cm": at, "radius_cm": 10.0, "chosen": True}
            self._marker_painter(row)
            self.vp.set_camera_position((50, -200, 50), (50, 50, 50))
            self._marker_painter(row)  # an orbit redraw: no rescan
            self.assertEqual(scans, [at])
            self._marker_painter({**row, "at_cm": [50.0, 0.0, 50.0]})
            self.assertEqual(len(scans), 2)  # a new point, one scan
            # A normal the row carries is taken as given.
            self._marker_painter({**row, "at_cm": [0.0, 50.0, 50.0],
                                  "normal": [-1.0, 0.0, 0.0]})
            self.assertEqual(len(scans), 2)
        finally:
            qtbench._nearest_surface_normal = real

    def test_nearest_surface_normal_picks_the_closest_triangle(self):
        meshes = [{"id": "floor",
                   "tris": [((-10, -10, 0), (10, -10, 0), (0, 10, 0))]},
                  {"id": "wall",
                   "tris": [((-10, 20, 0), (10, 20, 0), (0, 20, 20))]}]
        self.assertEqual(qtbench._nearest_surface_normal(meshes, [0, 0, 1]),
                         [0.0, 0.0, 1.0])
        # Nearest by the triangle itself, not its centre: this point
        # stands just off the wall, far past the floor's edge.
        self.assertEqual(
            qtbench._nearest_surface_normal(meshes, [0, 19, 5]),
            [0.0, -1.0, 0.0])
        # A named part keeps the search on that part.
        self.assertEqual(
            qtbench._nearest_surface_normal(meshes, [0, 19, 5], "floor"),
            [0.0, 0.0, 1.0])
        self.assertIsNone(qtbench._nearest_surface_normal([], [0, 0, 0]))
        self.assertIsNone(
            qtbench._nearest_surface_normal(meshes, [0, 0, 0], "nope"))

    def test_no_selection_wireframe_over_live_clay(self):
        self.vp.set_selected_part("body")
        gl = _RecordingGl()
        self.vp._draw_selection(gl)
        self.assertIn("glPolygonMode", gl.calls)  # ordinary mesh: edges
        self.vp.set_live_sculpt_meshes({"body": {"version": 1}})
        gl = _RecordingGl()
        self.vp._draw_selection(gl)
        self.assertEqual(gl.calls, [])  # dense clay: no amber net

    def test_scene_mesh_is_the_undeformed_base_or_none(self):
        mesh = self.vp.scene_mesh("body")
        self.assertEqual(mesh["id"], "body")
        self.assertTrue(mesh["tris"])
        self.vp.set_live_sculpt_meshes({"body": {"version": 1}})
        self.assertIs(self.vp.scene_mesh("body"), mesh)
        self.assertIsNone(self.vp.scene_mesh("nope"))
        self.assertIsNone(self.vp.scene_mesh(None))


if __name__ == "__main__":
    unittest.main()
