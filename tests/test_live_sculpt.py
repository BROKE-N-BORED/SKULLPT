"""Live clay comes from landed sculpt worker artifacts only."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from skullpt import blender_export, live_sculpt, live_work
from skullpt import statue_stages as statue_mod
from skullpt.jobs import Job

BASE_VERTICES = [[-0.3, -0.25, 0.0], [0.3, -0.25, 0.0],
                 [0.0, 0.25, 0.0], [0.0, 0.0, 0.95]]
BASE_FACES = [[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]]


def write_base(attempt, lane, part_id="body", vertices=None, faces=None):
    vertices = BASE_VERTICES if vertices is None else vertices
    faces = BASE_FACES if faces is None else faces
    digest = live_sculpt.base_digest(vertices, faces)
    path = attempt / "swarm" / lane / live_sculpt.base_filename(part_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": 1, "kind": "sculpt_base", "part_id": part_id,
        "base_sha256": digest, "vertices_m": vertices,
        "faces": faces}), encoding="utf-8")
    return digest


def write_stroke(attempt, lane, index, deltas, digest, part_id="body",
                 tool="pull"):
    path = (attempt / "swarm" / lane
            / live_sculpt.stroke_filename(part_id, index))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": 1, "kind": "sculpt_stroke",
        "task_id": f"sculpt:{part_id}:{index}", "lane": lane,
        "part_id": part_id, "index": index, "tool": tool,
        "base_sha256": digest,
        "deltas": {str(key): value for key, value in deltas.items()}}),
        encoding="utf-8")
    return path


def task(index, lane, status="done", part_id="body"):
    return {"id": f"sculpt:{part_id}:{index}", "kind": "sculpt",
            "part_id": part_id, "lane": lane, "status": status}


def clay_desc():
    return {
        "name": "Live Sculpt Test Assembly", "kind": "scene",
        "statue_stages": True,
        "summary": "A generic verification assembly.",
        "parts": [{
            "id": "body", "type": "block", "shape": "sphere",
            "position_cm": [-30, -25, 0], "size_cm": [60, 50, 95],
            "material": "#315f7d", "sculpt_resolution": 2,
            "sculpt": [
                {"tool": "pull", "at_cm": [0, 0, 95],
                 "radius_cm": 20, "strength_cm": 8},
                {"tool": "push", "at_cm": [-25, -15, 30],
                 "radius_cm": 18, "strength_cm": 6},
            ]}],
        "constraints": [], "cameras": [],
        "budget": {"max_tris": 100000, "preview_px": 320},
        "render": {"engine": "cycles", "resolution_px": 320,
                   "samples": 4, "denoise": False},
        "rubric": ["The test assembly reads clearly."],
        "style": {"surface": "#20242a", "accent": "#d9e6ea",
                  "text": "#f2ede4"},
        "tags": ["test"],
    }


class LiveSculptArtifactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.attempt = Path(self.tmp.name) / "attempt-1"
        self.attempt.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_finished_strokes_bend_clay_in_description_order(self):
        # Two duplicate workers, different places.  The second
        # stroke finishes first in the state list; accepted deltas
        # still sum in authored order against Blender numbering.
        digest = write_base(self.attempt, "sculpt-pull-form")
        self.assertEqual(
            digest, write_base(self.attempt, "sculpt-push-form"))
        write_stroke(self.attempt, "sculpt-pull-form", 0,
                     {3: [0.10, 0.0, 0.02]}, digest)
        write_stroke(self.attempt, "sculpt-push-form", 1,
                     {0: [0.0, -0.08, 0.0], 3: [-0.02, 0.0, 0.0]},
                     digest, tool="push")
        cache = live_sculpt.LiveSculptCache()

        active = {"tasks": [task(0, "sculpt-pull-form", "active"),
                            task(1, "sculpt-push-form", "queued")]}
        self.assertEqual(cache.meshes(self.attempt, active), {})

        one = {"tasks": [task(1, "sculpt-push-form"),
                         task(0, "sculpt-pull-form", "active")]}
        mesh = cache.meshes(self.attempt, one)["body"]
        self.assertEqual(mesh["applied_strokes"], (1,))
        self.assertEqual(mesh["vertices_cm"][3], [-2.0, 0.0, 95.0])
        self.assertEqual(mesh["vertices_cm"][0], [-30.0, -33.0, 0.0])

        both = {"tasks": [task(1, "sculpt-push-form"),
                          task(0, "sculpt-pull-form"),
                          {"id": "sculpt-merge:body", "kind": "sculpt",
                           "part_id": "body", "lane": "sculpt-merge-form",
                           "status": "done"}]}
        mesh = cache.meshes(self.attempt, both)["body"]
        self.assertEqual(mesh["applied_strokes"], (0, 1))
        self.assertEqual(mesh["applied_lanes"],
                         ("sculpt-pull-form", "sculpt-push-form"))
        self.assertEqual(mesh["vertices_cm"][3], [8.0, 0.0, 97.0])
        self.assertEqual(mesh["changed_vertices"], 2)
        self.assertEqual(mesh["index_count"], 12)
        # Render rows duplicate a creased vertex per normal (this
        # tetrahedron creases everywhere); the clay vertices
        # themselves stay Blender's four, above.
        rows = len(mesh["render_vertices"])
        self.assertEqual(len(mesh["vertex_bytes"]), rows * 3 * 4)
        self.assertEqual(len(mesh["normal_bytes"]), rows * 3 * 4)
        self.assertEqual({tuple(row) for row in mesh["render_vertices"]},
                         {tuple(row) for row in mesh["vertices_cm"]})
        self.assertEqual(len(mesh["index_bytes"]), 12 * 4)
        # Same landed files reuse the same mesh and GL arrays.
        self.assertIs(cache.meshes(self.attempt, both)["body"], mesh)

        # Cancel keeps finished clay and drops unfinished work.
        cancelled = {"tasks": [task(0, "sculpt-pull-form"),
                               task(1, "sculpt-push-form", "cancelled")]}
        mesh = cache.meshes(self.attempt, cancelled)["body"]
        self.assertEqual(mesh["applied_strokes"], (0,))
        # A worker retry removes its artifact before relaunch; the
        # preview must not keep the old deformation.
        (self.attempt / "swarm" / "sculpt-pull-form"
         / live_sculpt.stroke_filename("body", 0)).unlink()
        self.assertEqual(cache.meshes(self.attempt, cancelled), {})
        self.assertTrue(cache.problems)

    def test_conflicting_or_damaged_clay_is_refused(self):
        digest = write_base(self.attempt, "sculpt-pull-form")
        moved = [list(row) for row in BASE_VERTICES]
        moved[3][0] = 0.01
        other = write_base(self.attempt, "sculpt-push-form",
                           vertices=moved)
        write_stroke(self.attempt, "sculpt-pull-form", 0,
                     {3: [0.1, 0.0, 0.0]}, digest)
        write_stroke(self.attempt, "sculpt-push-form", 1,
                     {0: [0.0, -0.1, 0.0]}, other, tool="push")
        cache = live_sculpt.LiveSculptCache()
        state = {"tasks": [task(0, "sculpt-pull-form"),
                           task(1, "sculpt-push-form")]}
        self.assertEqual(cache.meshes(self.attempt, state), {})
        self.assertIn("different clay bases", cache.problems[0])

        path = (self.attempt / "swarm" / "sculpt-pull-form"
                / live_sculpt.stroke_filename("body", 0))
        path.write_text("{damaged", encoding="utf-8")
        self.assertEqual(cache.meshes(
            self.attempt,
            {"tasks": [task(0, "sculpt-pull-form")]}), {})

    def test_worker_outputs_and_script_land_before_completion(self):
        payload = blender_export.build_payload(
            clay_desc(), self.attempt, "live-sculpt-test")
        groups = [group for group in blender_export.swarm_groups(payload)
                  if group["mode"] == "sculpt"]
        self.assertEqual(len(groups), 2)
        for group in groups:
            outputs = blender_export._worker_outputs(group)
            self.assertEqual(outputs[0], f"{group['lane']}.sculpt.json")
            self.assertIn(live_sculpt.base_filename("body"), outputs)
            for stroke in group["sculpt_strokes"]:
                self.assertIn(live_sculpt.stroke_filename(
                    "body", stroke["index"]), outputs)

        script = blender_export.generate_script(
            clay_desc(), self.attempt, "live-sculpt-test")
        compile(script, "build", "exec")
        sculpt = script[script.index('if MODE == "sculpt":'):]
        sculpt = sculpt[:sculpt.index('if MODE == "sculpt_merge":')]
        self.assertLess(sculpt.index("_land_sculpt_base"),
                        sculpt.index('task_started", _task'))
        self.assertLess(sculpt.index("_land_sculpt_stroke"),
                        sculpt.index('task_completed", _task'))
        self.assertIn("os.replace(tmp, path)", script)
        self.assertIn('"live-sculpt"', script)


try:
    from PySide6 import QtTest, QtWidgets

    from skullpt import bench as bench_mod, qtdesign
    from skullpt.qtstatue import StatueStagesWindow

    HAS_QT = True
except ImportError:
    HAS_QT = False


class _FakeBench:
    def __init__(self, workspace):
        self.workspace = workspace

    def do_action(self, action, payload):
        return bench_mod.act(self.workspace, action, payload)

    def _open_window(self, name):
        pass


@unittest.skipUnless(HAS_QT, "PySide6 not installed")
class LiveSculptWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = (QtWidgets.QApplication.instance()
                   or QtWidgets.QApplication([]))
        qtdesign.apply_theme(cls.app)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "workspace"
        (self.ws / "jobs").mkdir(parents=True)
        (self.ws / "library").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def window(self):
        window = StatueStagesWindow(_FakeBench(self.ws), self.ws)
        window.resize(1366, 768)
        window.show()
        self.app.processEvents()
        QtTest.QTest.qWait(60)
        self.app.processEvents()
        self.addCleanup(window.close)
        return window

    def test_poll_bends_clay_keeps_orbit_labels_and_reopen_state(self):
        job = Job.create(self.ws / "jobs", clay_desc())
        job.approve()
        desc = job.load_description()
        stage_desc = statue_mod.stage_description(desc, "anatomy")
        folder = job.dir / "statue-stages" / "anatomy" / "attempt-1"
        folder.mkdir(parents=True)
        (folder / "stage-description.json").write_text(
            json.dumps(stage_desc), encoding="utf-8")
        state = statue_mod.load_state(job)
        attempt = {
            "number": 1, "status": "building",
            "folder": str(folder.relative_to(job.dir)),
            "events": str((folder / live_work.EVENT_FILE).relative_to(job.dir)),
            "parts": ["body"], "snapshot": None, "outputs": [],
        }
        state["stages"]["anatomy"].update(
            status="building", attempts=[attempt], error=None)
        statue_mod._save_state(job, state)
        job.transition("building")
        tasks = statue_mod._live_tasks(stage_desc, "anatomy", folder)
        strokes = [row for row in tasks
                   if row["id"].startswith("sculpt:body:")]
        self.assertEqual(len(strokes), 2)
        for row in strokes:
            index = int(row["id"].rsplit(":", 1)[1])
            digest = write_base(folder, row["lane"])
            write_stroke(
                folder, row["lane"], index,
                {3: [0.10, 0.0, 0.0]} if index == 0
                else {0: [0.0, -0.08, 0.0]},
                digest, tool="pull" if index == 0 else "push")

        recorder = live_work.EventRecorder(
            folder / live_work.EVENT_FILE, job.dir.name, "anatomy", 1)
        recorder.emit("stage_started")
        recorder.queue_tasks(tasks)
        recorder.emit("task_started", task_id="part:body")
        recorder.emit("task_completed", task_id="part:body")
        recorder.emit("task_started", task_id="sculpt:body:0", phase="pull")

        window = self.window()
        window.set_job(job.dir.name)
        self.app.processEvents()
        self.assertEqual(window._viewport.live_sculpt_meshes, {})
        self.assertEqual(len(window._viewport.live_markers), 1)

        recorder.emit("task_completed", task_id="sculpt:body:0")
        recorder.emit("task_started", task_id="sculpt:body:1", phase="push")
        window._poll_live_work()
        mesh = window._viewport.live_sculpt_meshes["body"]
        self.assertEqual(mesh["applied_strokes"], (0,))
        self.assertEqual(mesh["vertices_cm"][3], [10.0, 0.0, 95.0])
        self.assertEqual(window._viewport.live_markers[0]["task_id"],
                         "sculpt:body:1")
        window._labels_btn.click()
        self.assertFalse(window._viewport.live_labels_visible)
        self.assertEqual(len(window._viewport.live_markers), 1)
        window._labels_btn.click()
        self.assertTrue(window._viewport.live_labels_visible)

        window._viewport.azimuth = 17.0
        window._viewport.elevation = 43.0
        recorder.emit("task_completed", task_id="sculpt:body:1")
        recorder.emit("task_started", task_id="machine-checks")
        window._poll_live_work()
        self.assertEqual((window._viewport.azimuth,
                          window._viewport.elevation), (17.0, 43.0))
        self.assertEqual(
            window._viewport.live_sculpt_meshes["body"]["applied_strokes"],
            (0, 1))

        recorder.finish_active("task_cancelled", "The stage was cancelled.")
        recorder.emit("stage_cancelled", detail="The stage was cancelled.")
        window.close()
        reopened = self.window()
        reopened.set_job(job.dir.name)
        self.app.processEvents()
        self.assertEqual(reopened._viewport.live_markers, [])
        self.assertEqual(
            reopened._viewport.live_sculpt_meshes["body"]["applied_strokes"],
            (0, 1))
        self.assertEqual(
            reopened._viewport.live_sculpt_meshes["body"]["vertices_cm"][0],
            [-30.0, -33.0, 0.0])


if __name__ == "__main__":
    unittest.main()
