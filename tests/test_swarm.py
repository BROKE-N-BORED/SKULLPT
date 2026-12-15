"""Corrected swarm: a worker per setting, duplicates by place.

Blender itself is faked only at the ``_run_blender`` process seam.
Planning, the dependency graph, RAM reservations, per-worker
folders and manifests, retry, cancel, assembly order, render
workers, and event reconstruction are all the real code. The fake
blocks like a real Blender process (barriers and sleeps) and records
timestamps, so overlap is measured, never assumed from call order.
"""
from __future__ import annotations

import ast
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from skullpt import bench as bench_mod
from skullpt import (blender_export, governor, live_sculpt, live_work,
                     sculpt as sculpt_mod)
from skullpt import description as desc_mod
from skullpt.expand import expand_parts
from skullpt import statue_stages as statue_mod
from skullpt.jobs import Job


def _part(part_id, index, stage=None, ptype="block", subtract=False,
          **extra):
    part = {"id": part_id, "type": ptype, "shape": "box",
            "position_cm": [index * 30 - 90, -10, (index % 3) * 25],
            "size_cm": [20, 20, 40], "material": "#315f7d"}
    if stage:
        part["stage"] = stage
    if subtract:
        part["subtract"] = [{"shape": "box",
                             "position_cm": [index * 30 - 85, -14, 10],
                             "size_cm": [10, 28, 15]}]
    part.update(extra)
    return part


def swarm_desc(parts=None, cameras=None, **extra):
    if parts is None:
        parts = [
            _part("frame", 0, subtract=True),
            _part("top", 1),
            _part("trim", 2, stage="detail"),
            _part("surround", 3, stage="effects"),
        ]
    desc = {
        "name": "Swarm Test Assembly",
        "kind": "scene",
        "statue_stages": True,
        "summary": "A generic swarm verification assembly.",
        "parts": parts,
        "constraints": [],
        "cameras": ([{"name": "Front", "position_cm": [0, -220, 60],
                      "look_at_cm": [0, 0, 20]}]
                    if cameras is None else cameras),
        "budget": {"max_tris": 100000, "preview_px": 320},
        "render": {"engine": "cycles", "resolution_px": 320,
                   "samples": 4, "denoise": False},
        "rubric": ["The test assembly reads clearly."],
        "style": {"surface": "#20242a", "accent": "#d9e6ea",
                  "text": "#f2ede4"},
        "tags": ["test"],
    }
    desc.update(extra)
    return desc


def rich_desc():
    """Every real Blender domain in one stage description."""
    return swarm_desc(parts=[
        _part("frame", 0, subtract=True, bevel_cm=1.0),
        _part("plank", 1, material="wood"),
        _part("recipe", 2, material={"family": "wood",
                                     "style": "walnut"}),
        _part("lamp", 3, stage="detail", ptype="lamp"),
        _part("surround", 4, stage="effects"),
        _part("base", 5, ptype="display_base"),
    ], game_ready=True)


def many_desc(count=36):
    parts = []
    for i in range(count):
        stage = (None if i < count // 3 else
                 "detail" if i < 2 * count // 3 else "effects")
        parts.append(_part(f"part{i:02d}", i, stage=stage))
    return swarm_desc(parts=parts)


def script_payload(path):
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("D = "):
            return ast.literal_eval(line[4:])
    raise AssertionError(f"no payload line in {path}")


class FakeBlender:
    """A blocking stand-in for one Blender process per call."""

    def __init__(self, delays=None, barrier=None, barrier_lanes=(),
                 bad_attempts=(), partial_attempts=(), on_worker=None):
        self.delays = dict(delays or {})
        self.barrier = barrier
        self.barrier_lanes = set(barrier_lanes)
        self.bad_attempts = set(bad_attempts)
        self.partial_attempts = set(partial_attempts)
        self.on_worker = on_worker
        self.calls = []
        self._counts = {}
        self._active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def __call__(self, exe, script_path, engine, timeout=1200,
                 cancel=None, on_line=None):
        script_path = Path(script_path)
        lane = script_path.parent.name
        payload = script_payload(script_path)
        with self._lock:
            self._counts[lane] = self._counts.get(lane, 0) + 1
            attempt = self._counts[lane]
            self._active += 1
            self.max_active = max(self.max_active, self._active)
            call = {"lane": lane, "attempt": attempt, "script": script_path,
                    "engine": engine, "payload": payload,
                    "start": time.monotonic(), "end": None}
            self.calls.append(call)
        try:
            if lane == "assembly":
                root = script_path.parent.parent
                call["manifests_at_start"] = sorted(
                    p.parent.name for p in root.glob("*/manifest.json"))
            if self.on_worker is not None:
                self.on_worker(lane, attempt, cancel)
            if self.barrier is not None and lane in self.barrier_lanes:
                self.barrier.wait(timeout=10)
            time.sleep(self.delays.get(lane, 0.0))
            if (lane, attempt) in self.bad_attempts:
                return f"{lane} broke on attempt {attempt}"
            folder = script_path.parent
            if script_path.name.endswith(".render.py"):
                for cam in payload["cameras"]:
                    (Path(payload["out"]) / cam["file"]).write_bytes(
                        b"\x89PNG" + b"\0" * 32)
                return f"{lane} render log"
            mode = payload["swarm_mode"]
            outputs = {
                "measure": [f"{lane}.stats.json"],
                "lod1": ["lod1_lod1.glb", "lod1.stats.json"],
                "lod2": ["lod2_lod2.glb", "lod2.stats.json"],
                "collision": ["collision_collision.glb",
                              "collision.stats.json"],
                "export": [f"{lane}.glb", f"{lane}.stats.json"],
                "sculpt": ([f"{lane}.sculpt.json", f"{lane}.stats.json"]
                           + [live_sculpt.base_filename(part["id"])
                              for part in payload["parts"]]
                           + [live_sculpt.stroke_filename(
                               stroke["part_id"], stroke["index"])
                              for stroke in payload["sculpt_strokes"]]),
                "scene_work": [f"{lane}.scene.json",
                               f"{lane}.stats.json"],
                "scene_apply": [f"{lane}.blend", f"{lane}.scene.json",
                                f"{lane}.stats.json"],
            }.get(mode, [f"{lane}.blend", f"{lane}.stats.json"])
            if (lane, attempt) in self.partial_attempts:
                outputs = outputs[:1]
            for name in outputs:
                (folder / name).parent.mkdir(parents=True, exist_ok=True)
                if name.endswith(".stats.json"):
                    (folder / name).write_text(json.dumps({
                        "parts": {}, "total_tris": 1, "mode": mode,
                        "materials": ({f"mat-{lane}": {"nodes": 3}}
                                      if mode == "materials" else {}),
                        "wear_nodes": 32 if mode == "materials" else 0}),
                        encoding="utf-8")
                else:
                    (folder / name).write_bytes(
                        (b"BLENDER" if name.endswith(".blend")
                         else b"glTF") + lane.encode() + b"\0" * 32)
            return f"{lane} log attempt {attempt}"
        finally:
            with self._lock:
                call["end"] = time.monotonic()
                self._active -= 1

    def lanes(self, lane=None):
        return [c for c in self.calls if lane is None or c["lane"] == lane]


class _SwarmCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "out"
        self.out.mkdir(parents=True)
        self.host_events = []

    def tearDown(self):
        self.tmp.cleanup()

    def groups(self, desc):
        return blender_export.swarm_groups(
            blender_export.build_payload(desc, self.out, "x"))

    def run_swarm(self, desc=None, fake=None, budget=10000, cancel=None):
        desc = desc or swarm_desc()
        fake = fake or FakeBlender()
        tasks = blender_export.live_work_plan(desc, self.out)
        with mock.patch.object(blender_export, "_run_blender", fake), \
                mock.patch.object(blender_export, "swarm_ram_budget_mb",
                                  return_value=budget):
            log = blender_export._run_swarm(
                "blender", desc, self.out, "swarm-test-assembly",
                self.out / "swarm-test-assembly.blender.py",
                cancel=cancel,
                live_context={"job": "job-a", "stage": "effects",
                              "attempt": 1},
                live_tasks=tasks,
                host_event=lambda event, task_id=None, detail=None,
                phase=None: self.host_events.append(
                    (event, task_id, detail)))
        return log, fake, tasks


class SettingMapTests(_SwarmCase):
    def test_every_real_domain_gets_its_own_worker(self):
        groups = self.groups(rich_desc())
        modes = [g["mode"] for g in groups]
        for mode in ("geometry", "bevel", "color", "materials",
                     "textures", "cuts", "lighting", "camera",
                     "collision", "assembly", "measure", "lod1",
                     "lod2", "export"):
            self.assertIn(mode, modes, mode)
        roles = {g["role"] for g in groups if g["mode"] == "geometry"}
        self.assertEqual(roles, {"form", "detail", "effects",
                                 "presentation"})
        # One camera worker each, never cameras and lighting together.
        self.assertEqual(
            sorted(c["name"] for g in groups if g["mode"] == "camera"
                   for c in g["cameras"]), ["Front", "Iso (auto)"])
        # One worker per light: the sun and the lamp are separate
        # duplicate workers under the lighting lead.
        lighting = [g for g in groups if g["mode"] == "lighting"]
        self.assertEqual([g["lights"][0]["name"] for g in lighting],
                         ["Sun", "lamp light"])
        self.assertTrue(lighting[0]["sun"])
        self.assertEqual([p["id"] for p in lighting[1]["parts"]],
                         ["lamp"])
        # The recipe part is materials work, the wood string is
        # texture work, and neither worker touches the other's part.
        self.assertEqual(
            [p["id"] for g in groups if g["mode"] == "materials"
             for p in g["parts"]], ["recipe"])
        self.assertEqual(
            [p["id"] for g in groups if g["mode"] == "textures"
             for p in g["parts"]], ["plank"])
        self.assertIn("render engine, resolution, samples and denoise",
                      blender_export.SWARM_SETTING_MAP)
        tasks = blender_export.live_work_plan(rich_desc(), self.out)
        lanes = {t["lane"] for t in tasks}
        self.assertTrue({"render-front", "render-iso-auto"} <= lanes)

    def test_no_worker_for_work_that_does_not_exist(self):
        desc = swarm_desc(parts=[_part(
            "orb", 0, shape="sphere", bevel_cm=0, texture="none")])
        modes = {g["mode"] for g in self.groups(desc)}
        self.assertTrue(modes.isdisjoint(
            {"bevel", "materials", "textures", "cuts", "collision",
             "lod1", "lod2", "mesh"}))
        self.assertTrue({"geometry", "color", "lighting", "camera",
                         "assembly", "measure", "export"} <= modes)

    def test_host_domains_have_named_lanes_and_dependencies(self):
        desc = rich_desc()
        tasks = statue_mod._live_tasks(desc, "presentation", self.out)
        by_id = {t["id"]: t for t in tasks}
        self.assertEqual(by_id["physics"]["lane"], "physics")
        self.assertEqual(by_id["machine-checks"]["lane"], "checks")
        self.assertEqual(by_id["game-ready"]["lane"], "game-ready")
        self.assertEqual(by_id["critic"]["lane"], "critic")
        self.assertIn("physics", by_id["machine-checks"]["depends_on"])
        self.assertFalse(any(by_id[i]["spatial"] for i in
                             ("physics", "machine-checks", "critic")))

    def test_chain_keeps_sequential_order_per_part(self):
        tasks = blender_export.live_work_plan(rich_desc(), self.out)
        by_id = {t["id"]: t for t in tasks}
        self.assertIn("part:frame", by_id["bevel:frame"]["depends_on"])
        self.assertIn("bevel:frame", by_id["color:frame"]["depends_on"])
        self.assertIn("color:frame", by_id["cuts:frame"]["depends_on"])
        self.assertIn("color:recipe",
                      by_id["material:recipe"]["depends_on"])
        self.assertIn("color:plank", by_id["texture:plank"]["depends_on"])
        self.assertEqual(by_id["measure"]["lane"], "measure")
        self.assertIn("save-blend", by_id["export-lod1"]["depends_on"])
        # Collision boxes need no cluster, so they can run beside them.
        self.assertEqual(by_id["worker:collision"]["depends_on"], [])


class DuplicateTests(_SwarmCase):
    def test_duplicates_scale_by_place_with_no_ceiling(self):
        groups = self.groups(many_desc(36))
        geometry = [g for g in groups if g["mode"] == "geometry"]
        self.assertGreaterEqual(len(geometry), 12)
        for role in ("form", "detail", "effects"):
            mine = [g for g in geometry if g["role"] == role]
            self.assertGreaterEqual(len(mine), 4, role)
            self.assertTrue(all(len(g["parts"]) <= 3 for g in mine))
        owned = [p["id"] for g in geometry for p in g["parts"]]
        self.assertEqual(sorted(owned),
                         [f"part{i:02d}" for i in range(36)])
        self.assertEqual(len(owned), len(set(owned)))
        # Place words, own shades, and a duplicate chain per cluster.
        labels = [live_work.lane_label(g["lane"]) for g in geometry]
        self.assertTrue(any("left" in x or "low" in x or "front" in x
                            for x in labels), labels)
        self.assertTrue(any("right" in x or "high" in x or "back" in x
                            for x in labels), labels)
        self.assertGreater(len({live_work.lane_color(g["lane"])
                                for g in geometry}), 6)
        lanes = {g["lane"] for g in groups}
        for group in geometry:
            self.assertIn(f"color-{group['lane']}", lanes)
        # Twice the parts, more workers: no fixed two, no cap of three.
        bigger = [g for g in self.groups(many_desc(72))
                  if g["mode"] == "geometry"]
        self.assertGreater(len(bigger), len(geometry))


class RamGateTests(_SwarmCase):
    def test_measured_ram_formula_and_no_ceiling(self):
        cap = blender_export.swarm_worker_cap
        self.assertEqual(blender_export.swarm_ram_budget_mb(2273), 1761)
        self.assertEqual(cap(available_mb=2273, cores=4), 8)
        self.assertEqual(cap(available_mb=2273, cores=1), 8)
        self.assertEqual(cap(available_mb=712), 1)
        self.assertGreater(cap(available_mb=65536, cores=4), 100)
        with mock.patch.object(governor, "free_ram_mb", return_value=None):
            self.assertEqual(cap(), 2)

    def test_reservations_are_the_backpressure(self):
        fake = FakeBlender(delays={})
        desc = many_desc(18)
        # Hold every worker briefly so the gate, not speed, decides.
        fake.delays = {g["lane"]: 0.03 for g in self.groups(desc)}
        self.run_swarm(desc=desc, fake=fake, budget=400)
        self.assertLessEqual(fake.max_active, 2)
        record = json.loads((self.out / "swarm" / "swarm.json")
                            .read_text(encoding="utf-8"))
        self.assertLessEqual(record["max_reserved_mb"], 400)
        self.assertEqual(record["ram_budget_mb"], 400)


class ConcurrencyTests(_SwarmCase):
    def test_eight_workers_actually_overlap(self):
        desc = many_desc(36)
        geometry = [g["lane"] for g in self.groups(desc)
                    if g["mode"] == "geometry"][:8]
        fake = FakeBlender(barrier=threading.Barrier(8),
                           barrier_lanes=geometry)
        _log, fake, _tasks = self.run_swarm(desc=desc, fake=fake,
                                            budget=1761)
        self.assertGreaterEqual(fake.max_active, 8)
        calls = [fake.lanes(lane)[0] for lane in geometry]
        # All eight were inside Blender at one shared moment.
        self.assertLess(max(c["start"] for c in calls),
                        min(c["end"] for c in calls))
        record = json.loads((self.out / "swarm" / "swarm.json")
                            .read_text(encoding="utf-8"))
        self.assertGreaterEqual(record["max_workers_at_once"], 8)
        self.assertEqual(record["worker_cap"], 8)

    def test_dependents_wait_for_the_scene_they_load(self):
        desc = rich_desc()
        groups = self.groups(desc)
        fake = FakeBlender(delays={g["lane"]: 0.02 for g in groups})
        self.run_swarm(desc=desc, fake=fake)
        by_lane = {c["lane"]: c for c in fake.calls}
        for group in groups:
            for dep in group["depends_on"]:
                self.assertLessEqual(
                    by_lane[dep]["end"], by_lane[group["lane"]]["start"] + 0.01,
                    f"{group['lane']} started before {dep}")
        assembly = fake.lanes("assembly")[0]
        for dep in next(g for g in groups
                        if g["lane"] == "assembly")["depends_on"]:
            self.assertIn(dep, assembly["manifests_at_start"])


class ArtifactTests(_SwarmCase):
    def test_per_worker_artifacts_manifests_and_final_files(self):
        desc = rich_desc()
        groups = self.groups(desc)
        log, _fake, _tasks = self.run_swarm(desc=desc)
        root = self.out / "swarm"
        for group in groups:
            lane = group["lane"]
            with self.subTest(lane=lane):
                folder = root / lane
                manifest = json.loads((folder / "manifest.json")
                                      .read_text(encoding="utf-8"))
                self.assertEqual(manifest["mode"], group["mode"])
                self.assertEqual(manifest["depends_on"],
                                 group["depends_on"])
                self.assertTrue(all((folder / n).stat().st_size
                                    for n in manifest["outputs"]))
                payload = script_payload(folder / f"{lane}.blender.py")
                self.assertEqual(payload["swarm_mode"], group["mode"])
                self.assertEqual(payload["out"], str(folder))
                self.assertEqual([p["id"] for p in payload["parts"]],
                                 [p["id"] for p in group["parts"]])
                self.assertEqual(
                    [Path(p).parent.name for p in payload["append_blends"]],
                    group["input_lanes"])
                self.assertEqual(
                    {t["lane"] for t in payload["live_tasks"].values()},
                    {lane})
        for name in ("swarm-test-assembly.blend",
                     "swarm-test-assembly.glb",
                     "swarm-test-assembly.stats.json",
                     "swarm-test-assembly_lod1.glb",
                     "swarm-test-assembly_lod2.glb",
                     "swarm-test-assembly_collision.glb",
                     "swarm-test-assembly.blender.py"):
            self.assertTrue((self.out / name).stat().st_size, name)
        measure = script_payload(root / "measure" / "measure.blender.py")
        self.assertTrue(measure["mat_stats"])
        self.assertEqual(measure["wear_nodes"], 32)
        self.assertIn("assembly log", log)

    def test_assembly_order_is_plan_order_not_finish_order(self):
        desc = many_desc(18)
        groups = self.groups(desc)
        first = groups[0]["lane"]
        fake = FakeBlender(delays={first: 0.25})
        self.run_swarm(desc=desc, fake=fake)
        finished = [c["lane"] for c in
                    sorted(fake.calls, key=lambda c: c["end"])]
        self.assertNotEqual(finished[:len(groups)],
                            [g["lane"] for g in groups])
        assembly_group = next(g for g in groups if g["lane"] == "assembly")
        payload = script_payload(
            self.out / "swarm" / "assembly" / "assembly.blender.py")
        self.assertEqual(
            [Path(p).parent.name for p in payload["append_blends"]],
            assembly_group["input_lanes"])
        record = json.loads((self.out / "swarm" / "swarm.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual([w["lane"] for w in record["workers"]],
                         [g["lane"] for g in groups])

    def test_render_workers_one_per_camera(self):
        desc = swarm_desc(cameras=[
            {"name": name, "position_cm": [0, -200, 50],
             "look_at_cm": [0, 0, 20]}
            for name in ("Front", "Side", "Back")])
        tasks = blender_export.live_work_plan(desc, self.out)
        fake = FakeBlender(
            barrier=threading.Barrier(3),
            barrier_lanes={"render-front", "render-side", "render-back"})
        with mock.patch.object(blender_export, "_run_blender", fake), \
                mock.patch.object(blender_export, "swarm_ram_budget_mb",
                                  return_value=10000):
            blender_export._run_render_swarm(
                "blender", desc, self.out, "swarm-test-assembly",
                "CYCLES", 60, live_context={"job": "j", "stage": "s",
                                            "attempt": 1},
                live_tasks=tasks,
                host_event=lambda *a, **k: None)
        self.assertGreaterEqual(fake.max_active, 3)
        self.assertEqual(len(fake.calls), 4)  # three named plus iso
        for call in fake.calls:
            self.assertEqual(len(call["payload"]["cameras"]), 1)
            self.assertTrue(call["payload"]["render_threads"])
            self.assertTrue((self.out / "swarm" / call["lane"]
                             / "manifest.json").exists())

    def test_host_worker_is_a_separate_process(self):
        (self.out / "a.png").write_bytes(b"\x89PNG" + b"\0" * 8)
        result = statue_mod._run_host_worker(
            "checks", self.out, swarm_desc(), ["a.png"])
        self.assertIn("checks", result)
        manifest = json.loads((self.out / "swarm" / "checks"
                               / "manifest.json").read_text())
        self.assertNotEqual(manifest["pid"], os.getpid())


class FailureAndCancelTests(_SwarmCase):
    def test_failed_worker_retries_once_and_succeeds(self):
        desc = swarm_desc()
        lane = next(g["lane"] for g in self.groups(desc)
                    if g["mode"] == "color")
        fake = FakeBlender(partial_attempts={(lane, 1)})
        self.run_swarm(desc=desc, fake=fake)
        self.assertEqual(len(fake.lanes(lane)), 2)
        manifest = json.loads((self.out / "swarm" / lane / "manifest.json")
                              .read_text(encoding="utf-8"))
        self.assertEqual(manifest["attempt"], 2)

    def test_permanent_failure_isolated_and_dependents_never_start(self):
        desc = many_desc(18)
        groups = self.groups(desc)
        lane = next(g["lane"] for g in groups if g["mode"] == "color")
        fake = FakeBlender(bad_attempts={(lane, 1), (lane, 2)})
        with self.assertRaises(RuntimeError) as caught:
            self.run_swarm(desc=desc, fake=fake)
        self.assertIn("did not finish after one retry",
                      str(caught.exception))
        self.assertEqual(fake.lanes("assembly"), [])
        self.assertEqual(fake.lanes("measure"), [])
        others = [g["lane"] for g in groups if g["mode"] == "geometry"
                  and g["lane"] not in lane]
        self.assertTrue(any((self.out / "swarm" / x / "manifest.json")
                            .exists() for x in others))
        self.assertFalse((self.out / "swarm" / "swarm.json").exists())

    def test_cancel_before_and_mid_run(self):
        cancel = threading.Event()
        cancel.set()
        fake = FakeBlender()
        with self.assertRaises(governor.Cancelled):
            self.run_swarm(fake=fake, cancel=cancel)
        self.assertEqual(fake.calls, [])

        cancel = threading.Event()

        def stop(lane, attempt, _cancel):
            cancel.set()
            raise governor.Cancelled("swarm cancelled")

        fake = FakeBlender(on_worker=stop)
        with self.assertRaises(governor.Cancelled):
            self.run_swarm(fake=fake, budget=200, cancel=cancel)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.lanes("assembly"), [])


def clay_desc():
    """One clay body sculpted in different places, plus a detail part."""
    strokes = [
        {"tool": "pull", "at_cm": [20, 0, 60], "radius_cm": 18,
         "strength_cm": 6},
        {"tool": "push", "at_cm": [-20, 0, 40], "radius_cm": 15,
         "strength_cm": 4},
        {"tool": "carve", "at_cm": [0, -20, 30], "radius_cm": 14,
         "strength_cm": 5},
        {"tool": "crease", "from_cm": [-15, -18, 70],
         "to_cm": [15, -18, 70], "radius_cm": 6, "strength_cm": 3},
        {"tool": "smooth", "at_cm": [0, 0, 80], "radius_cm": 25,
         "amount": 0.6},
        {"tool": "detail", "at_cm": [0, -15, 50], "radius_cm": 30,
         "strength_cm": 1.2, "scale_cm": 6},
        {"tool": "pull", "at_cm": [-25, 10, 75], "radius_cm": 12,
         "strength_cm": 5},
        {"tool": "pull", "at_cm": [25, 10, 15], "radius_cm": 12,
         "strength_cm": 5},
        {"tool": "pull", "at_cm": [0, 20, 50], "radius_cm": 12,
         "strength_cm": 5},
        {"tool": "pull", "at_cm": [10, -20, 85], "radius_cm": 12,
         "strength_cm": 5},
    ]
    return swarm_desc(parts=[
        _part("body", 0, shape="sphere", position_cm=[-30, -25, 0],
              size_cm=[60, 50, 95], sculpt=strokes,
              sculpt_resolution=2, texture="none"),
        _part("crest", 1, stage="detail", shape="sphere",
              position_cm=[-12, -10, 90], size_cm=[24, 20, 30],
              sculpt=[{"tool": "pull", "at_cm": [0, 0, 120],
                       "radius_cm": 14, "strength_cm": 7}],
              sculpt_resolution=2, texture="none"),
    ])


class SculptTests(_SwarmCase):
    def test_each_clay_tool_moves_vertices(self):
        # A small patch of clay: centre vertex raised, neighbours
        # around it, normals pointing out of the surface.
        verts = [(0, 0, 0.10), (0.10, 0, 0), (-0.10, 0, 0),
                 (0, 0.10, 0), (0, -0.10, 0), (0.30, 0, 0)]
        normals = [(0, 0, 1)] * len(verts)
        near = [[1, 2, 3, 4], [0], [0], [0], [0], []]
        def delta(stroke):
            return sculpt_mod.sculpt_delta(verts, normals, near, stroke)
        base = {"at_cm": [0, 0, 10], "radius_cm": 20, "strength_cm": 5}
        self.assertGreater(delta({**base, "tool": "pull"})[0][2], 0.04)
        self.assertLess(delta({**base, "tool": "push"})[0][2], -0.04)
        carve = delta({**base, "tool": "carve"})
        push = delta({**base, "tool": "push"})
        self.assertLess(carve[0][2], 0)
        # Carve is a broader bowl than the soft push brush.
        self.assertLess(carve[1][2], push[1][2])
        crease = delta({"tool": "crease", "from_cm": [-20, 0, 10],
                        "to_cm": [20, 0, 10], "radius_cm": 8,
                        "strength_cm": 3})
        self.assertLess(crease[0][2], -0.02)
        self.assertNotIn(3, crease)  # off the line, untouched
        smooth = delta({"tool": "smooth", "at_cm": [0, 0, 10],
                        "radius_cm": 20, "amount": 0.8})
        self.assertLess(smooth[0][2], -0.05)  # spike relaxes down
        detail = delta({**base, "tool": "detail", "strength_cm": 2,
                        "scale_cm": 5})
        self.assertTrue(detail)
        self.assertEqual(detail, delta({**base, "tool": "detail",
                                        "strength_cm": 2, "scale_cm": 5}))
        self.assertNotIn(5, delta({**base, "tool": "pull"}))

    def test_schema_expansion_and_budget(self):
        self.assertEqual(desc_mod.validate(clay_desc()), [])
        bad = clay_desc()
        bad["parts"][0]["sculpt"] = [{"tool": "melt", "at_cm": [0, 0, 0],
                                      "radius_cm": 5, "strength_cm": 1}]
        self.assertTrue(any("tool" in x for x in desc_mod.validate(bad)))
        desc = swarm_desc(parts=[_part(
            "orb", 0, shape="sphere",
            sculpt=[{"tool": "pull", "at_cm": [0, 0, 20],
                     "radius_cm": 10, "strength_cm": 3}],
            sculpt_resolution=2,
            repeat={"count": 2, "step_cm": [50, 0, 0]})])
        copies = expand_parts(desc)
        self.assertEqual(copies[1]["sculpt"][0]["at_cm"], [50, 0, 20])
        plain = dict(copies[0]); plain.pop("sculpt")
        self.assertEqual(desc_mod.estimate_triangles(copies[0]),
                         desc_mod.estimate_triangles(plain) * 16)

    def test_one_body_many_sculpt_workers_one_merge(self):
        groups = self.groups(clay_desc())
        sculpt = [g for g in groups if g["mode"] == "sculpt"]
        self.assertGreaterEqual(len(sculpt), 7)
        self.assertEqual({x["stroke"]["tool"] for g in sculpt
                          for x in g["sculpt_strokes"]},
                         set(sculpt_mod.TOOLS))
        strokes = [(x["part_id"], x["index"]) for g in sculpt
                   for x in g["sculpt_strokes"]]
        self.assertEqual(len(strokes), len(set(strokes)))
        merges = [g for g in groups if g["mode"] == "sculpt_merge"]
        self.assertEqual(len(merges), 2)  # body cluster, crest cluster
        body = next(g for g in merges
                    if [p["id"] for p in g["parts"]] == ["body"])
        self.assertTrue(set(body["depends_on"]) <=
                        {g["lane"] for g in sculpt})
        self.assertEqual(body["sculpt_delta_lanes"], body["depends_on"])
        self.assertEqual(body["input_lanes"], ["form"])
        # Sculpt workers write deltas, never the shared mesh.
        for group in sculpt:
            self.assertEqual(
                blender_export._worker_outputs(group)[0],
                f"{group['lane']}.sculpt.json")
        # Same model, same plan, every time.
        self.assertEqual(
            [(g["lane"], g["depends_on"]) for g in groups],
            [(g["lane"], g["depends_on"])
             for g in self.groups(clay_desc())])
        tasks = blender_export.live_work_plan(clay_desc(), self.out)
        sculpt_tasks = [t for t in tasks if t["kind"] == "sculpt"]
        self.assertTrue(all(t["coordinator"] == "sculpt"
                            for t in sculpt_tasks))
        self.assertTrue(any(t["spatial"] for t in sculpt_tasks))

    def test_no_sculpt_settings_no_invented_sculpting(self):
        modes = {g["mode"] for g in self.groups(swarm_desc())}
        self.assertNotIn("sculpt", modes)
        self.assertNotIn("sculpt_merge", modes)


class CoordinatorTests(_SwarmCase):
    def test_small_job_small_swarm_big_job_bigger(self):
        small = self.groups(swarm_desc(parts=[_part("orb", 0,
                                                    shape="sphere")]))
        big = self.groups(many_desc(36))
        clay = self.groups(clay_desc())
        self.assertLess(len(small), 10)
        self.assertGreater(len(big), len(small) * 4)
        self.assertNotIn("sculpt",
                         {g["coordinator"] for g in small})
        self.assertIn("sculpt", {g["coordinator"] for g in clay})
        plan = blender_export.coordinator_plan(big)
        self.assertEqual(plan["main_coordinator"], "main")
        by_name = {x["coordinator"]: x for x in plan["settings"]}
        self.assertGreaterEqual(len(by_name["form"]["workers"]), 4)
        self.assertGreaterEqual(len(by_name["color"]["workers"]), 12)
        self.assertEqual(by_name["camera"]["label"], "Cameras")
        every = [lane for x in plan["settings"] for lane in x["workers"]]
        self.assertEqual(sorted(every), sorted(g["lane"] for g in big))

    def test_hierarchy_survives_events(self):
        desc = clay_desc()
        tasks = blender_export.live_work_plan(desc, self.out)
        path = self.out / live_work.EVENT_FILE
        recorder = live_work.EventRecorder(path, "job-a", "anatomy", 1)
        recorder.emit("stage_started")
        recorder.queue_tasks(tasks)
        state = live_work.reconstruct(live_work.read_events(path))
        self.assertEqual(state["main_coordinator"], "main")
        settings = {x["coordinator"]: x for x in state["settings"]}
        self.assertIn("sculpt", settings)
        self.assertEqual(settings["sculpt"]["label"], "Sculpting")
        self.assertGreaterEqual(len(settings["sculpt"]["workers"]), 7)
        self.assertTrue(all(w["tasks"] for x in state["settings"]
                            for w in x["workers"]))


class MarkerMappingTests(_SwarmCase):
    def test_eight_workers_each_get_their_own_arrow(self):
        desc = many_desc(36)
        tasks = blender_export.live_work_plan(desc, self.out)
        groups = self.groups(desc)
        lanes = [g["lane"] for g in groups if g["mode"] == "geometry"][:8]
        path = self.out / live_work.EVENT_FILE
        recorder = live_work.EventRecorder(path, "job-a", "effects", 1)
        recorder.emit("stage_started")
        recorder.queue_tasks(tasks)
        for i, lane in enumerate(lanes):
            recorder.emit("task_started", task_id=f"worker:{lane}",
                           data={"pid": 4100 + i})
        state = live_work.reconstruct(live_work.read_events(path))
        self.assertEqual(len(state["markers"]), 8)
        self.assertEqual({m["lane"] for m in state["markers"]}, set(lanes))
        self.assertEqual(len({m["pid"] for m in state["markers"]}), 8)
        self.assertGreater(len({m["color"] for m in state["markers"]}), 4)
        recorder.emit("stage_failed", detail="A worker stopped.")
        state = live_work.reconstruct(live_work.read_events(path))
        self.assertEqual(state["markers"], [])


try:
    from PySide6 import QtCore, QtGui, QtTest, QtWidgets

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
class WindowSwarmTests(unittest.TestCase):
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

    def test_many_arrows_labels_toggle_and_fit(self):
        desc = swarm_desc(parts=[_part(f"block{i:02d}", i)
                                 for i in range(24)], cameras=[])
        job = Job.create(self.ws / "jobs", desc)
        job.approve()
        window = StatueStagesWindow(_FakeBench(self.ws), self.ws)
        window.resize(1366, 768)
        window.show()
        self.app.processEvents()
        QtTest.QTest.qWait(60)
        self.app.processEvents()
        self.addCleanup(window.close)
        window.set_job(job.dir.name)
        self.app.processEvents()

        stage_desc = statue_mod.stage_description(
            job.load_description(), "anatomy")
        folder = job.dir / "statue-stages" / "anatomy" / "attempt-1"
        folder.mkdir(parents=True)
        (folder / "stage-description.json").write_text(
            json.dumps(stage_desc), encoding="utf-8")
        state = statue_mod.load_state(job)
        attempt = {
            "number": 1, "status": "building",
            "folder": str(folder.relative_to(job.dir)),
            "events": str((folder / live_work.EVENT_FILE)
                          .relative_to(job.dir)),
            "parts": [f"block{i:02d}" for i in range(24)],
            "snapshot": None, "outputs": [],
        }
        state["stages"]["anatomy"].update(
            status="building", attempts=[attempt], error=None)
        statue_mod._save_state(job, state)
        job.transition("building")
        tasks = statue_mod._live_tasks(stage_desc, "anatomy", folder)
        groups = blender_export.swarm_groups(
            blender_export.build_payload(stage_desc, folder, "x"))
        lanes = [g["lane"] for g in groups if g["mode"] == "geometry"][:8]
        self.assertEqual(len(lanes), 8)
        recorder = live_work.EventRecorder(
            folder / live_work.EVENT_FILE, job.dir.name, "anatomy", 1)
        recorder.emit("stage_started")
        recorder.queue_tasks(tasks)
        for i, lane in enumerate(lanes):
            recorder.emit("task_started", task_id=f"worker:{lane}",
                           data={"pid": 5100 + i})

        window._live_poll_signature = None
        window._poll_live_work()
        self.app.processEvents()
        self.assertEqual(len(window._viewport.live_markers), 8)
        self.assertIn("8 working", window._activity_summary.text())
        rows = [window._activity.item(i).text()
                for i in range(window._activity.count())]
        self.assertTrue(rows[0].startswith("Main coordinator"), rows[:3])
        self.assertTrue(any("Form coordinator" in r for r in rows), rows[:6])
        for lane in lanes[:3]:
            self.assertTrue(any(live_work.lane_label(lane) in r
                                for r in rows), lane)

        def painted_pixels():
            image = QtGui.QImage(window._viewport.size(),
                                 QtGui.QImage.Format_ARGB32)
            image.fill(QtCore.Qt.transparent)
            painter = QtGui.QPainter(image)
            window._viewport._draw_live_markers(painter)
            painter.end()
            return sum(1 for y in range(image.height())
                       for x in range(image.width())
                       if image.pixelColor(x, y).alpha() > 0)

        with_labels = painted_pixels()
        self.assertGreater(with_labels, 0)
        pills = list(window._viewport._live_pill_rects)
        self.assertTrue(pills)
        for text, rect in pills:
            self.assertLessEqual(len(text.split()), 2, text)
            self.assertNotIn("block", text)  # no part names in pills
            self.assertLessEqual(rect.height(), 18)
            self.assertLess(rect.width(), 110)
        for i, (_t, rect) in enumerate(pills):
            for _t2, other in pills[i + 1:]:
                self.assertTrue(rect.intersected(other).isEmpty(),
                                (rect, other))
        window._labels_btn.click()
        self.assertFalse(window._viewport.live_labels_visible)
        self.assertEqual(window._labels_btn.text(), "Show worker labels")
        self.assertEqual(len(window._viewport.live_markers), 8)
        without = painted_pixels()
        self.assertGreater(without, 0)       # arrows stay
        self.assertLess(without, with_labels)  # pills are gone
        window._labels_btn.click()
        self.assertTrue(window._viewport.live_labels_visible)
        self.assertEqual(window._labels_btn.text(), "Hide worker labels")

        self.assertEqual(window.findChildren(QtWidgets.QScrollArea), [])
        for widget in (window._view_tabs, window._activity,
                       window._labels_btn, window._primary_btn,
                       window._status):
            corner = widget.mapTo(window, widget.rect().bottomRight())
            self.assertLessEqual(corner.y(), window.height())
            self.assertLessEqual(corner.x(), window.width())


if __name__ == "__main__":
    unittest.main()
