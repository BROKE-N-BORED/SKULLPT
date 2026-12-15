"""Live visible work: real events, real markers, no theatre."""
from __future__ import annotations

import base64
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from skullpt import bench as bench_mod
from skullpt import blender_export, governor, live_work, subproc
from skullpt import statue_stages as statue_mod
from skullpt.jobs import Job
from skullpt.live import SeatCancelled

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
    "/x8AAwMCAO+ip1sAAAAASUVORK5CYII=")


def fixture():
    return {
        "name": "Live Work Test Assembly",
        "kind": "scene",
        "statue_stages": True,
        "summary": "A generic verification assembly.",
        "parts": [
            {"id": "frame", "type": "frame", "shape": "box",
             "position_cm": [-50, -10, 0], "size_cm": [100, 20, 70],
             "material": "#315f7d",
             "subtract": [{"shape": "box",
                           "position_cm": [-15, -14, 15],
                           "size_cm": [30, 28, 35]}]},
            {"id": "top", "type": "top", "shape": "cylinder",
             "position_cm": [-25, -25, 70], "size_cm": [50, 50, 14],
             "material": "#315f7d"},
            {"id": "trim", "type": "trim", "shape": "shard",
             "stage": "detail", "position_cm": [35, -8, 70],
             "size_cm": [16, 16, 42], "sides": 6,
             "material": "#d9e6ea"},
            {"id": "surround", "type": "swirl", "shape": "swirl",
             "stage": "effects", "position_cm": [-85, -60, 0],
             "size_cm": [170, 120, 24], "turns": 1.25,
             "radius_cm": 5, "material": "#7fb6c9"},
        ],
        "constraints": [], "cameras": [],
        "budget": {"max_tris": 100000, "preview_px": 320},
        "render": {"engine": "cycles", "resolution_px": 320,
                   "samples": 4, "denoise": False},
        "rubric": ["The test assembly reads clearly."],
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

    def tearDown(self):
        self.tmp.cleanup()

    def job(self):
        job = Job.create(self.ws / "jobs", fixture())
        job.approve()
        return job

    def emit_task(self, sink, context, task, event, phase=None):
        sink({**context, "event": event, "lane": task["lane"],
              "task_id": task["id"], "task_kind": task["kind"],
              "label": task["label"], "part_id": task["part_id"],
              "location_cm": task["location_cm"],
              "spatial": task["spatial"], "phase": phase,
              "detail": "", "source": "test-blender-seam",
              "source_sequence": None, "source_time": time.time(),
              "data": {}})

    def fake_export(self, desc, out_dir, cancel=None, progress=None,
                    live_context=None, live_tasks=None, event_sink=None):
        # This fakes only Blender's file seam. It emits through the
        # same sink the real stdout parser uses, in planned order.
        for task in live_tasks or []:
            if task["id"] in ("physics", "machine-checks",
                              "game-ready", "critic"):
                continue
            self.emit_task(event_sink, live_context, task, "task_started",
                           "geometry" if task["kind"] == "part" else None)
            if task["kind"] == "part":
                self.emit_task(event_sink, live_context, task,
                               "task_progress", "material")
            self.emit_task(event_sink, live_context, task, "task_completed")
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
        return sorted(set(names))

    def build(self, job, stage, side_effect=None):
        with mock.patch.object(
                blender_export, "export_blender_scene",
                side_effect=side_effect or self.fake_export), \
                mock.patch("skullpt.governor.free_ram_mb", return_value=8192):
            return statue_mod.build_stage(job, self.ws, stage)


class PillLabelTests(unittest.TestCase):
    def test_pills_are_one_or_two_plain_words(self):
        cases = [
            # The exact long bar Joshua corrected, by phase and lane.
            ({"lane": "sculpt-pull-form-4", "kind": "sculpt",
              "phase": "pull", "part_id": "clay_body_3",
              "label": "Sculpt pull on clay_body_3"}, "Pull"),
            ({"lane": "sculpt-crease-form", "kind": "process"}, "Crease"),
            ({"lane": "sculpt-merge-form-2", "kind": "sculpt"},
             "Clay merge"),
            ({"lane": "lighting-key-sun", "kind": "lighting"}, "Lighting"),
            ({"lane": "camera-close-up-2", "kind": "camera"}, "Camera"),
            ({"lane": "rigging-arm-bone-1", "kind": "rigging"}, "Rigging"),
            ({"lane": "geometry-nodes-body-1",
              "kind": "geometry-nodes"}, "Geo nodes"),
            ({"lane": "detail-left-3", "kind": "part",
              "phase": "geometry"}, "Detail"),
            ({"lane": "presentation", "kind": "part",
              "phase": "geometry"}, "Display"),
            ({"lane": "render-front", "kind": "render",
              "phase": "rendering"}, "Render"),
            ({"lane": "brand-new-domain-thing-9"}, "Brand new"),
        ]
        for row, wanted in cases:
            self.assertEqual(live_work.pill_label(row), wanted, row)
            self.assertLessEqual(len(wanted.split()), 2)
        for wanted in live_work.PILL_LABELS.values():
            self.assertLessEqual(len(wanted.split()), 2, wanted)

    def test_marker_keeps_full_detail_beside_the_short_pill(self):
        path = Path(tempfile.mkdtemp()) / "events.jsonl"
        recorder = live_work.EventRecorder(path, "j", "anatomy", 1)
        task = live_work.task(
            "sculpt:clay_body_3:4", "sculpt",
            "Sculpt pull on clay_body_3", "sculpt-pull-form-4",
            part_id="clay_body_3", location_cm=[1, 2, 3], spatial=True)
        recorder.emit("stage_started")
        recorder.queue_tasks([task])
        recorder.emit("task_started", task_id=task["id"], phase="pull")
        marker = live_work.reconstruct(
            live_work.read_events(path))["markers"][0]
        self.assertEqual(marker["pill"], "Pull")
        self.assertEqual(marker["label"], "Sculpt pull on clay_body_3")
        self.assertEqual(marker["worker"], "Sculpt pull form 4")


class EventRecordTests(_Case):
    def test_schema_order_mapping_and_no_fake_marker(self):
        path = Path(self.tmp.name) / "events.jsonl"
        recorder = live_work.EventRecorder(path, "job-a", "anatomy", 2)
        part = live_work.task(
            "part:frame", "part", "Build part frame",
            "blender_geometry", part_id="frame",
            location_cm=[0, 0, 35], spatial=True)
        checks = live_work.task(
            "machine-checks", "checks", "Run machine checks",
            "skullpt_checks")
        recorder.emit("stage_started")
        recorder.queue_tasks([part, checks])
        self.assertEqual(live_work.reconstruct(
            live_work.read_events(path))["markers"], [])
        recorder.emit("task_started", task_id="part:frame", phase="geometry")
        state = live_work.reconstruct(live_work.read_events(path))
        self.assertEqual(state["built_parts"], [])
        self.assertEqual(len(state["markers"]), 1)
        self.assertEqual(state["markers"][0]["part_id"], "frame")
        self.assertEqual(state["markers"][0]["location_cm"], [0.0, 0.0, 35.0])
        self.assertEqual(state["markers"][0]["worker"], "Blender geometry")
        recorder.emit("task_progress", task_id="part:frame", phase="material")
        recorder.emit("task_completed", task_id="part:frame")
        recorder.emit("task_started", task_id="machine-checks")
        state = live_work.reconstruct(live_work.read_events(path))
        self.assertEqual(state["built_parts"], ["frame"])
        self.assertEqual(state["markers"], [])  # checks have no fake place
        self.assertEqual(state["active"][0]["id"], "machine-checks")
        events = live_work.read_events(path)
        self.assertEqual([row["sequence"] for row in events],
                         list(range(1, len(events) + 1)))
        for row in events:
            self.assertEqual((row["job"], row["stage"], row["attempt"]),
                             ("job-a", "anatomy", 2))
            self.assertEqual(row["schema"], 1)
            self.assertIn("timestamp", row)
            self.assertIn("elapsed_ms", row)

    def test_streaming_arrives_before_process_exit_and_is_not_throttled(self):
        row = {"job": "j", "stage": "anatomy", "attempt": 1,
               "event": "task_started", "task_id": "part:frame",
               "label": "Build part frame", "lane": "blender_geometry"}
        script = (
            "import json,time;"
            f"print('SKULLPT_EVENT '+json.dumps({row!r}),flush=True);"
            # Long sleep + generous first-line bound: interpreter
            # startup on a loaded shared VM alone can pass 0.25s
            # (0.283s seen 2026-12-15), and startup is not the
            # product. Buffering until exit still fails both bounds.
            "time.sleep(1.2);print('done',flush=True)")
        received = []
        started = time.monotonic()
        rc, _out = subproc.run_cancellable(
            [sys.executable, "-c", script], timeout=5,
            on_line=lambda line: received.append((time.monotonic(), line)))
        finished = time.monotonic()
        self.assertEqual(rc, 0)
        self.assertIsNotNone(live_work.parse_stream_line(received[0][1]))
        self.assertLess(received[0][0] - started, 0.8)
        self.assertGreater(finished - received[0][0], 0.25)

        seen = []
        stream = blender_export._BlenderStream(
            lambda *_args: None, 1, event_sink=seen.append)
        line = live_work.EVENT_PREFIX + json.dumps(row)
        stream.build_line(line)
        stream.build_line(line)  # inside the progress throttle window
        self.assertEqual(len(seen), 2)

    def test_stage_plans_suppress_work_and_name_real_tasks(self):
        anatomy_desc = statue_mod.stage_description(fixture(), "anatomy")
        anatomy = blender_export.live_work_plan(anatomy_desc, self.ws)
        self.assertEqual([t["part_id"] for t in anatomy if t["kind"] == "part"],
                         ["frame", "top"])
        self.assertTrue(all(p["material"] == statue_mod.CLAY
                            for p in anatomy_desc["parts"]))
        self.assertIn("cuts:frame", [t["id"] for t in anatomy])
        effects = blender_export.live_work_plan(
            statue_mod.stage_description(fixture(), "effects"), self.ws)
        self.assertIn("Build effects part surround",
                      [t["label"] for t in effects])
        presentation = blender_export.live_work_plan(
            statue_mod.stage_description(fixture(), "presentation"), self.ws)
        ids = [t["id"] for t in presentation]
        self.assertIn("part:statue_display_base", ids)
        self.assertIn("camera:Front", ids)
        self.assertIn("render:render-close-up.png", ids)
        self.assertLess(ids.index("part:frame"), ids.index("render-engine"))

    def test_generated_scripts_flush_exact_context_events(self):
        desc = statue_mod.stage_description(fixture(), "anatomy")
        tasks = blender_export.live_work_plan(desc, self.ws)
        context = {"job": "job-a", "stage": "anatomy", "attempt": 3}
        build = blender_export.generate_script(
            desc, self.ws, "x", live_context=context, live_tasks=tasks)
        render = blender_export.generate_render_script(
            desc, self.ws, "x", live_context=context, live_tasks=tasks)
        compile(build, "build", "exec")
        compile(render, "render", "exec")
        self.assertIn('print("SKULLPT_EVENT "', build)
        self.assertIn("flush=True", build)
        self.assertIn('phase="material"', build)
        self.assertIn('"task_completed", "part:" + part["id"]', build)
        self.assertIn('"task_started", "render:" + cam["file"]', render)
        self.assertIn("'attempt': 3", build)

    def test_build_record_persists_and_filing_is_real_work(self):
        job = self.job()
        result = None
        for stage in statue_mod.STAGE_IDS:
            built = self.build(job, stage)
            self.assertTrue(built["ok"], built)
            result = statue_mod.keep_stage(job, self.ws, stage)
        self.assertEqual(job.state, "filed")
        state = statue_mod.load_state(job)
        attempt = state["stages"]["presentation"]["attempts"][0]
        events = live_work.read_events(job.dir / attempt["events"])
        rebuilt = live_work.reconstruct(events)
        self.assertEqual(rebuilt["stage_status"], "completed")
        self.assertEqual(rebuilt["active"], [])
        self.assertIn("statue_display_base", rebuilt["built_parts"])
        by_id = {row["id"]: row for row in rebuilt["tasks"]}
        self.assertEqual(by_id["machine-checks"]["status"], "done")
        self.assertEqual(by_id["critic"]["status"], "done")
        self.assertEqual(by_id["library-filing"]["status"], "done")
        self.assertEqual(result["library"], state["library"])
        # Reopening the recorder continues the same sequence.
        recorder = live_work.EventRecorder(
            job.dir / attempt["events"], job.dir.name, "presentation", 1)
        row = recorder.emit("stage_completed", detail="Record checked.")
        self.assertEqual(row["sequence"], len(events) + 1)

    def test_cancel_and_failure_leave_exact_partial_state(self):
        for exc, terminal, task_status in (
                (governor.Cancelled("stop"), "cancelled", "cancelled"),
                (RuntimeError("mesh broke"), "failed", "failed")):
            with self.subTest(terminal=terminal):
                job = self.job()

                def broken(desc, out_dir, cancel=None, progress=None,
                           live_context=None, live_tasks=None,
                           event_sink=None, exc=exc):
                    by_id = {t["id"]: t for t in live_tasks}
                    for task_id in ("part:frame", "part:top"):
                        self.emit_task(event_sink, live_context,
                                       by_id[task_id], "task_started")
                        if task_id == "part:frame":
                            self.emit_task(event_sink, live_context,
                                           by_id[task_id], "task_completed")
                    raise exc

                if terminal == "cancelled":
                    with self.assertRaises(governor.Cancelled):
                        self.build(job, "anatomy", broken)
                else:
                    self.assertFalse(self.build(job, "anatomy", broken)["ok"])
                attempt = statue_mod.load_state(job)["stages"]["anatomy"]["attempts"][0]
                state = live_work.reconstruct(
                    live_work.read_events(job.dir / attempt["events"]))
                self.assertEqual(state["stage_status"], terminal)
                self.assertEqual(state["built_parts"], ["frame"])
                self.assertEqual(state["markers"], [])
                self.assertEqual(state["active"], [])
                by_id = {row["id"]: row for row in state["tasks"]}
                self.assertEqual(by_id["part:top"]["status"], task_status)
                self.assertEqual(job.state, "approved")

    def test_critic_cancel_is_cancelled_not_failed(self):
        job = self.job()
        with mock.patch.object(statue_mod, "_critique",
                               side_effect=SeatCancelled("stop")):
            with self.assertRaises(SeatCancelled):
                self.build(job, "anatomy")
        attempt = statue_mod.load_state(job)["stages"]["anatomy"]["attempts"][0]
        state = live_work.reconstruct(
            live_work.read_events(job.dir / attempt["events"]))
        self.assertEqual(state["stage_status"], "cancelled")
        self.assertEqual(state["markers"], [])
        by_id = {row["id"]: row for row in state["tasks"]}
        self.assertEqual(by_id["critic"]["status"], "cancelled")


try:
    from PySide6 import QtTest, QtWidgets

    from skullpt import qtdesign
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
class WindowLiveWorkTests(_Case):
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
        QtTest.QTest.qWait(60)
        self.app.processEvents()
        self.addCleanup(window.close)
        return window

    def test_live_reveal_orbit_resume_and_fit(self):
        job = self.job()
        window = self.window()
        window.set_job(job.dir.name)
        self.app.processEvents()
        self.assertEqual([window._view_tabs.tabText(i) for i in range(2)],
                         ["Live work", "Final render"])
        self.assertEqual(window._viewport.visible_part_ids, set())
        self.assertEqual(window._viewport.live_markers, [])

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
            "parts": ["frame", "top"], "snapshot": None, "outputs": [],
        }
        state["stages"]["anatomy"].update(
            status="building", attempts=[attempt], error=None)
        statue_mod._save_state(job, state)
        job.transition("building")
        tasks = statue_mod._live_tasks(stage_desc, "anatomy", folder)
        recorder = live_work.EventRecorder(
            folder / live_work.EVENT_FILE, job.dir.name, "anatomy", 1)
        recorder.emit("stage_started")
        recorder.queue_tasks(tasks)
        recorder.emit("task_started", task_id="part:frame", phase="geometry")
        recorder.emit("task_completed", task_id="part:frame")
        recorder.emit("task_started", task_id="part:top", phase="material")

        window._live_poll_signature = None
        window._poll_live_work()
        self.app.processEvents()
        self.assertEqual(window._viewport.visible_part_ids, {"frame"})
        self.assertEqual(window._viewport.live_markers[0]["part_id"], "top")
        self.assertIn("1 working", window._activity_summary.text())
        self.assertGreater(window._activity.count(), 8)

        window._viewport.azimuth = 12.0
        window._viewport.elevation = 41.0
        recorder.emit("task_completed", task_id="part:top")
        recorder.emit("task_started", task_id="machine-checks")
        window._poll_live_work()
        self.assertEqual(window._viewport.azimuth, 12.0)
        self.assertEqual(window._viewport.elevation, 41.0)
        self.assertEqual(window._viewport.visible_part_ids, {"frame", "top"})
        self.assertEqual(window._viewport.live_markers, [])

        # A fresh window reconstructs the same truthful state.
        window.close()
        reopened = self.window()
        reopened.set_job(job.dir.name)
        self.app.processEvents()
        self.assertEqual(reopened._viewport.visible_part_ids, {"frame", "top"})
        self.assertIn("machine checks", reopened._activity_summary.text().lower())
        self.assertEqual(reopened.findChildren(QtWidgets.QScrollArea), [])
        for widget in (reopened._view_tabs, reopened._activity,
                       reopened._primary_btn, reopened._status):
            self.assertLessEqual(
                widget.mapTo(reopened, widget.rect().bottomRight()).y(),
                reopened.height())
            self.assertLessEqual(
                widget.mapTo(reopened, widget.rect().bottomRight()).x(),
                reopened.width())


if __name__ == "__main__":
    unittest.main()
