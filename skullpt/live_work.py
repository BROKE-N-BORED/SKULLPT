"""Truthful live-work events for statue stage builds.

The backend appends one JSON object per line to the attempt folder as
work is queued, started, completed, cancelled, or failed. Blender
prints the same structured shape on stdout while it is still running;
the host records each line as soon as the subprocess reader receives
it. The Qt window only reconstructs this record. It never invents a
worker, a cursor, or a completed part.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

EVENT_PREFIX = "SKULLPT_EVENT "
EVENT_FILE = "live-events.jsonl"
SCHEMA = 1

LANES = {
    "skullpt": {"label": "SKULLPT", "color": "#e8e4d8"},
    "blender_geometry": {"label": "Blender geometry", "color": "#f5a623"},
    "blender_render": {"label": "Blender render", "color": "#35c4d8"},
    "skullpt_checks": {"label": "SKULLPT checks", "color": "#63d68a"},
    "critic": {"label": "Critic", "color": "#b58cff"},
    "library": {"label": "Library", "color": "#ff7eb6"},
    "form": {"label": "Form", "color": "#f5a623"},
    "detail": {"label": "Detail", "color": "#63d68a"},
    "effects": {"label": "Effects", "color": "#35c4d8"},
    "presentation": {"label": "Presentation", "color": "#ff7eb6"},
    "bevel": {"label": "Bevel and edges", "color": "#ffd166"},
    "sculpt": {"label": "Sculpt", "color": "#ff9e64"},
    "color": {"label": "Color", "color": "#ff8a5c"},
    "materials": {"label": "Materials", "color": "#c792ea"},
    "textures": {"label": "Textures and surface", "color": "#7ee0c3"},
    "cuts": {"label": "Cuts and openings", "color": "#ff6b6b"},
    "lighting": {"label": "Lighting", "color": "#ffe08a"},
    "camera": {"label": "Camera", "color": "#b58cff"},
    "cameras": {"label": "Cameras", "color": "#b58cff"},
    "mesh": {"label": "Imported mesh", "color": "#f5a623"},
    "collision": {"label": "Collision", "color": "#8ce8a8"},
    "assembly": {"label": "Assembly", "color": "#e8e4d8"},
    "measure": {"label": "Measure", "color": "#a8d8ea"},
    "lod1": {"label": "LOD 1", "color": "#6fe0ee"},
    "lod2": {"label": "LOD 2", "color": "#4fb8d8"},
    "model-export": {"label": "Model export", "color": "#e8c88a"},
    "render": {"label": "Render", "color": "#35c4d8"},
    "physics": {"label": "Physics and mass", "color": "#9be15d"},
    "checks": {"label": "Machine checks", "color": "#63d68a"},
    "game-ready": {"label": "Game-ready gate", "color": "#7ed6a5"},
    "lod": {"label": "LOD", "color": "#6fe0ee"},
    "main": {"label": "Main coordinator", "color": "#e8e4d8"},
    "modifiers": {"label": "Modifiers", "color": "#ffd166"},
    "uvs": {"label": "UVs", "color": "#7ee0c3"},
    "wiring": {"label": "Shader wiring", "color": "#c792ea"},
    "geometry-nodes": {"label": "Geometry nodes", "color": "#6fe0ee"},
    "animation": {"label": "Animation", "color": "#ff9e64"},
    "rigging": {"label": "Rigging", "color": "#ff7eb6"},
    "constraints": {"label": "Constraints", "color": "#a8d8ea"},
    "drivers": {"label": "Drivers", "color": "#8ce8a8"},
    "shape-keys": {"label": "Shape keys", "color": "#ffb86b"},
    "particles": {"label": "Particles", "color": "#f2e57e"},
    "compositing": {"label": "Compositing", "color": "#b58cff"},
    "color-management": {"label": "Color management",
                         "color": "#e8c88a"},
}
# Longest first, so model-export and game-ready win over any shorter
# prefix. Duplicate lanes are role-region-number (form-left-1,
# bevel-form-left-1, camera-front, render-front): the role keeps its
# colour family and each duplicate gets its own shade.
_LANE_ROLES = tuple(sorted(LANES, key=len, reverse=True))

_TASK_STATUS = {
    "task_queued": "queued",
    "task_started": "active",
    "task_progress": "active",
    "task_completed": "done",
    "task_failed": "failed",
    "task_cancelled": "cancelled",
    "task_skipped": "skipped",
}
_TERMINAL_STAGE = {
    "stage_completed": "completed",
    "stage_failed": "failed",
    "stage_cancelled": "cancelled",
}


def _lane_role(lane: str) -> str | None:
    for role in _LANE_ROLES:
        if lane == role or lane.startswith(role + "-"):
            return role
    return None


def coordinator_for_lane(lane: str | None) -> str:
    """The setting coordinator one worker reports to.

    The hierarchy is deliberately simple: one main coordinator for
    the job, one coordinator for each setting that has work, and
    the workers that setting actually needs.
    """
    lane = str(lane or "skullpt")
    if lane in ("lod1", "lod2"):
        return "lod"
    if lane == "blender_render":
        return "render"
    if lane == "skullpt_checks":
        return "checks"
    if lane == "cameras":
        return "camera"
    return _lane_role(lane) or lane


def coordinator_label(coordinator: str | None) -> str:
    coordinator = str(coordinator or "skullpt")
    if coordinator == "sculpt":
        return "Sculpting"
    if coordinator == "camera":
        return "Cameras"
    return LANES.get(coordinator, {}).get(
        "label", coordinator.replace("-", " ").replace("_", " "))


def lane_label(lane: str | None) -> str:
    lane = str(lane or "SKULLPT")
    if lane in LANES:
        return LANES[lane]["label"]
    role = _lane_role(lane)
    if role is None:
        return lane.replace("-", " ").replace("_", " ")
    rest = lane[len(role):].strip("-")
    words = rest.replace("-", " ").replace("_", " ")
    return f"{LANES[role]['label']} {words}".strip()


# What a worker pill may say: one or two plain words, never the part,
# place, duplicate number, or whole job. That full detail stays in
# Activity. Keys are lane roles, task kinds, and scene domains.
PILL_LABELS = {
    "skullpt": "SKULLPT", "main": "Coordinator",
    "blender_geometry": "Geometry", "geometry": "Geometry",
    "blender_render": "Render", "skullpt_checks": "Checks",
    "form": "Form", "detail": "Detail", "effects": "Effects",
    "presentation": "Display", "sculpt": "Sculpting",
    "bevel": "Bevel", "color": "Color", "materials": "Materials",
    "material": "Materials", "textures": "Textures",
    "texture": "Textures", "cuts": "Cuts", "lighting": "Lighting",
    "camera": "Camera", "cameras": "Camera", "mesh": "Mesh",
    "collision": "Collision", "assembly": "Assembly",
    "measure": "Measure", "lod": "LOD", "lod1": "LOD 1",
    "lod2": "LOD 2", "model-export": "Export", "export": "Export",
    "render": "Render", "physics": "Physics", "checks": "Checks",
    "game-ready": "Game ready", "modifiers": "Modifiers",
    "uvs": "UVs", "wiring": "Wiring",
    "geometry-nodes": "Geo nodes", "animation": "Animation",
    "rigging": "Rigging", "constraints": "Constraints",
    "drivers": "Drivers", "shape-keys": "Shape keys",
    "particles": "Particles", "compositing": "Compositing",
    "color-management": "Color mgmt", "critic": "Critic",
    "library": "Library", "environment": "Lighting",
    "scene": "Settings", "part": "Form",
}
_SCULPT_TOOLS = ("pull", "push", "carve", "crease", "smooth", "detail")
_PHASE_PILLS = {
    "sculpt merge": "Clay merge", "boolean cuts": "Cuts",
    "merging worker scenes": "Assembly", "scene settings": "Settings",
    "rendering": "Render", "material": "Materials",
}


def pill_label(row: dict) -> str:
    """The short pill for one active task, from its real identity.

    A sculpt worker names its tool (Pull, Crease), whether the tool
    arrives as the task phase or inside its lane before Blender has
    reported a phase. Every other worker names its setting. Unknown
    future work still gets at most two words, so a new lane can
    never bring the long bars back.
    """
    lane = str(row.get("lane") or "")
    phase = str(row.get("phase") or "").strip().lower()
    if phase in _SCULPT_TOOLS:
        return phase.capitalize()
    if phase in _PHASE_PILLS:
        return _PHASE_PILLS[phase]
    if lane.startswith("sculpt-merge"):
        return "Clay merge"
    if lane.startswith("sculpt-"):
        tool = lane.split("-", 2)[1]
        if tool in _SCULPT_TOOLS:
            return tool.capitalize()
    if phase in PILL_LABELS and phase != "geometry":
        # Geometry is the phase of every part task; its lane says
        # the plainer stage word (Form, Detail, Effects, Display).
        return PILL_LABELS[phase]
    for key in (row.get("kind"), _lane_role(lane),
                row.get("coordinator"), coordinator_for_lane(lane)):
        if str(key or "") in PILL_LABELS:
            # A geometry part task keeps its stage word (Detail,
            # Effects, Display) from the lane, not generic Form.
            if key == "part" and _lane_role(lane) in PILL_LABELS:
                continue
            return PILL_LABELS[str(key)]
    words = lane.replace("-", " ").replace("_", " ").split()
    words = [w for w in words if not w.isdigit()][:2]
    return " ".join(words).capitalize() if words else "Worker"


def lane_color(lane: str | None) -> str:
    lane = str(lane or "")
    if lane in LANES:
        return LANES[lane]["color"]
    role = _lane_role(lane)
    if role is None:
        return "#e8e4d8"
    base = LANES[role]["color"]
    # A stable shade per duplicate: the same lane always draws the
    # same colour after reopening, and neighbours in one role do
    # not share one. The shift stays small enough to read as the
    # role family on the dark viewport.
    seed = 0
    for ch in lane:
        seed = (seed * 31 + ord(ch)) % 997
    factor = 0.72 + (seed % 9) * 0.07
    channels = []
    for i in (1, 3, 5):
        value = int(base[i:i + 2], 16)
        if factor > 1.0:
            value = round(value + (255 - value) * (factor - 1.0))
        else:
            value = round(value * factor)
        channels.append(max(0, min(255, value)))
    return "#%02x%02x%02x" % tuple(channels)


def task(task_id: str, kind: str, label: str, lane: str, *,
         part_id: str | None = None, location_cm=None,
         spatial: bool = False, depends_on=None,
         coordinator: str | None = None) -> dict:
    """One planned unit of real backend work."""
    return {
        "id": str(task_id),
        "kind": str(kind),
        "label": str(label),
        "lane": str(lane),
        "part_id": part_id,
        "location_cm": ([float(v) for v in location_cm]
                        if location_cm is not None else None),
        "spatial": bool(spatial and location_cm is not None),
        "depends_on": list(depends_on or []),
        "coordinator": coordinator or coordinator_for_lane(lane),
    }


def read_events(path: str | Path) -> list[dict]:
    """Read complete JSON lines, ignoring a partial final line.

    A build may be appending while the window reads. The recorder
    writes each event in one append and flushes it, but tolerating a
    partial tail keeps a crash or a raced read from hiding all the
    truthful work before it.
    """
    path = Path(path)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    events = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("event"):
            events.append(row)
    return sorted(events, key=lambda row: int(row.get("sequence") or 0))


def parse_stream_line(line: str) -> dict | None:
    """Parse one structured Blender stdout line, or return None."""
    text = line.strip()
    if not text.startswith(EVENT_PREFIX):
        return None
    try:
        row = json.loads(text[len(EVENT_PREFIX):])
    except ValueError:
        return None
    return row if isinstance(row, dict) and row.get("event") else None


def reconstruct(events: list[dict]) -> dict:
    """Rebuild the exact UI state from an attempt event record.

    A part is built only after its part task completed. A marker is
    returned only for a spatial task whose latest state is active,
    and never after the stage reached a terminal event.
    """
    tasks: dict[str, dict] = {}
    order: list[str] = []
    stage_status = "not_started"
    stage_detail = ""
    for row in events:
        event = str(row.get("event") or "")
        if event == "stage_started":
            stage_status = "running"
            stage_detail = str(row.get("detail") or "")
        elif event in _TERMINAL_STAGE:
            stage_status = _TERMINAL_STAGE[event]
            stage_detail = str(row.get("detail") or "")
        if event == "task_started" and stage_status == "completed":
            # Library filing is real work after Presentation is judged.
            stage_status = "running"
        task_id = row.get("task_id")
        if not task_id or event not in _TASK_STATUS:
            continue
        task_id = str(task_id)
        if task_id not in tasks:
            tasks[task_id] = {
                "id": task_id,
                "kind": row.get("task_kind") or "task",
                "label": row.get("label") or task_id,
                "lane": row.get("lane") or "skullpt",
                "part_id": row.get("part_id"),
                "location_cm": row.get("location_cm"),
                "spatial": bool(row.get("spatial")),
                "status": "queued",
                "phase": None,
                "detail": "",
                "started_time": None,
                "finished_time": None,
                "starts": 0, "pid": None,
                "depends_on": list(row.get("depends_on") or []),
                "coordinator": (row.get("coordinator")
                                or coordinator_for_lane(row.get("lane"))),
            }
            order.append(task_id)
        item = tasks[task_id]
        # Task identity is repeated on every event. Keep the first
        # complete definition, but fill a field if an older or
        # partial record did not carry it.
        for field, key in (("kind", "task_kind"), ("label", "label"),
                           ("lane", "lane"), ("part_id", "part_id"),
                           ("location_cm", "location_cm")):
            if item.get(field) in (None, "", "task") and row.get(key) is not None:
                item[field] = row[key]
        item["spatial"] = bool(item.get("spatial") or row.get("spatial"))
        item["status"] = _TASK_STATUS[event]
        if isinstance(row.get("data"), dict) and row["data"].get("pid"):
            item["pid"] = row["data"]["pid"]
        if row.get("phase") is not None:
            item["phase"] = row["phase"]
        if row.get("detail"):
            item["detail"] = str(row["detail"])
        if event == "task_started":
            item["starts"] += 1
            item["started_time"] = row.get("time")
            item["finished_time"] = None
        elif event in ("task_completed", "task_failed",
                       "task_cancelled", "task_skipped"):
            item["finished_time"] = row.get("time")

    rows = [tasks[task_id] for task_id in order]
    terminal = stage_status in ("completed", "failed", "cancelled")
    active = [] if terminal else [row for row in rows
                                  if row["status"] == "active"]
    markers = []
    for row in active:
        if row.get("spatial") and row.get("location_cm") is not None:
            markers.append({
                "task_id": row["id"],
                "part_id": row.get("part_id"),
                "lane": row["lane"],
                "worker": lane_label(row["lane"]),
                "pill": pill_label(row),
                "label": row["label"],
                "phase": row.get("phase"),
                "location_cm": list(row["location_cm"]),
                "color": lane_color(row["lane"]), "pid": row.get("pid"),
            })
    counts = {name: sum(1 for row in rows if row["status"] == name)
              for name in ("queued", "active", "done", "failed",
                           "cancelled", "skipped")}
    if terminal:
        counts["active"] = 0
    return {
        "stage_status": stage_status,
        "stage_detail": stage_detail,
        "tasks": rows,
        "active": active,
        "markers": markers,
        "built_parts": [row["part_id"] for row in rows
                        if row["kind"] == "part"
                        and row["status"] == "done"
                        and row.get("part_id")],
        "counts": counts,
        "last_event": events[-1] if events else None,
        "event_count": len(events),
        "roles": _roles(rows, terminal),
        "settings": _settings(rows, terminal),
        "main_coordinator": "main",
    }


def _roles(rows, terminal):
    roles = {}
    for row in rows:
        role = roles.setdefault(row["lane"], {
            "lane": row["lane"], "label": lane_label(row["lane"]),
            "color": lane_color(row["lane"]), "tasks": [],
            "active": None, "counts": {}})
        role["tasks"].append(row)
    for role in roles.values():
        role["counts"] = {name: sum(1 for r in role["tasks"]
                                    if r["status"] == name)
                          for name in ("queued", "active", "done",
                                       "failed", "cancelled", "skipped")}
        if terminal:
            role["counts"]["active"] = 0
        else:
            role["active"] = next((r for r in role["tasks"]
                                   if r["status"] == "active"), None)
    return list(roles.values())


def _settings(rows, terminal):
    """Setting coordinators, each with its workers, in plan order."""
    settings = {}
    for row in rows:
        name = row.get("coordinator") or coordinator_for_lane(row["lane"])
        setting = settings.setdefault(name, {
            "coordinator": name, "label": coordinator_label(name),
            "color": lane_color(name), "workers": [], "tasks": [],
            "counts": {}})
        setting["tasks"].append(row)
        if row["lane"] not in [w["lane"] for w in setting["workers"]]:
            setting["workers"].append({
                "lane": row["lane"], "label": lane_label(row["lane"]),
                "color": lane_color(row["lane"]), "tasks": []})
        next(w for w in setting["workers"]
             if w["lane"] == row["lane"])["tasks"].append(row)
    for setting in settings.values():
        setting["counts"] = {
            name: sum(1 for r in setting["tasks"] if r["status"] == name)
            for name in ("queued", "active", "done", "failed",
                         "cancelled", "skipped")}
        if terminal:
            setting["counts"]["active"] = 0
    return list(settings.values())


class EventRecorder:
    """Append-only recorder for one exact job, stage, and attempt."""

    def __init__(self, path: str | Path, job: str, stage: str,
                 attempt: int):
        self.path = Path(path)
        self.job = str(job)
        self.stage = str(stage)
        self.attempt = int(attempt)
        self._lock = threading.Lock()
        existing = read_events(self.path)
        self._sequence = max(
            [int(row.get("sequence") or 0) for row in existing] or [0])
        self._started = (float(existing[0]["time"])
                         if existing and existing[0].get("time")
                         else time.time())
        self._tasks: dict[str, dict] = {}
        for row in reconstruct(existing)["tasks"]:
            self._tasks[row["id"]] = {
                key: row.get(key) for key in
                ("id", "kind", "label", "lane", "part_id",
                 "location_cm", "spatial", "depends_on", "coordinator")
            }

    @property
    def context(self) -> dict:
        return {"job": self.job, "stage": self.stage,
                "attempt": self.attempt}

    def register_tasks(self, tasks: list[dict]) -> None:
        for item in tasks:
            self._tasks[str(item["id"])] = dict(item)

    def emit(self, event: str, *, task_id: str | None = None,
             task_def: dict | None = None, lane: str | None = None,
             phase: str | None = None, detail: str | None = None,
             source: str = "skullpt", source_sequence=None,
             source_time=None, data: dict | None = None) -> dict:
        if task_def is not None:
            self.register_tasks([task_def])
            task_id = str(task_def["id"])
        item = self._tasks.get(str(task_id), {}) if task_id else {}
        with self._lock:
            self._sequence += 1
            now = time.time()
            row = {
                "schema": SCHEMA,
                "sequence": self._sequence,
                "time": now,
                "timestamp": datetime.fromtimestamp(
                    now, timezone.utc).isoformat(),
                "elapsed_ms": round((now - self._started) * 1000.0, 3),
                "job": self.job,
                "stage": self.stage,
                "attempt": self.attempt,
                "event": str(event),
                "lane": lane or item.get("lane") or "skullpt",
                "task_id": str(task_id) if task_id else None,
                "task_kind": item.get("kind"),
                "label": item.get("label"),
                "status": _TASK_STATUS.get(
                    str(event), _TERMINAL_STAGE.get(str(event))),
                "part_id": item.get("part_id"),
                "location_cm": item.get("location_cm"),
                "spatial": bool(item.get("spatial")),
                "depends_on": list(item.get("depends_on") or []),
                "coordinator": (item.get("coordinator")
                                or coordinator_for_lane(
                                    lane or item.get("lane"))),
                "phase": phase,
                "detail": str(detail or ""),
                "source": str(source),
                "source_sequence": source_sequence,
                "source_time": source_time,
                "data": data or {},
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, separators=(",", ":")) + "\n")
                handle.flush()
                # Do not fsync every part: the real Blender proof showed
                # that made the host fall seconds behind a fast build.
                # A flush is visible to the window at once; terminal
                # records get the durable sync.
                if str(event).startswith("stage_"):
                    os.fsync(handle.fileno())
            return row

    def queue_tasks(self, tasks: list[dict]) -> None:
        known = {row["id"] for row in reconstruct(read_events(self.path))["tasks"]}
        self.register_tasks(tasks)
        for item in tasks:
            if str(item["id"]) not in known:
                self.emit("task_queued", task_def=item)

    def record_external(self, raw: dict) -> dict | None:
        """Record a Blender event only if it names this exact attempt."""
        if (str(raw.get("job")) != self.job
                or str(raw.get("stage")) != self.stage
                or int(raw.get("attempt") or 0) != self.attempt):
            return None
        task_id = raw.get("task_id")
        if task_id and str(task_id) not in self._tasks:
            # The script repeats the task definition, so a record can
            # still be reconstructed if a future exporter adds a task
            # the host did not plan. It is not invented here.
            self.register_tasks([{
                "id": str(task_id),
                "kind": raw.get("task_kind") or "task",
                "label": raw.get("label") or str(task_id),
                "lane": raw.get("lane") or "skullpt",
                "part_id": raw.get("part_id"),
                "location_cm": raw.get("location_cm"),
                "spatial": bool(raw.get("spatial")),
            }])
        return self.emit(
            str(raw["event"]), task_id=str(task_id) if task_id else None,
            lane=raw.get("lane"), phase=raw.get("phase"),
            detail=raw.get("detail"), source=str(raw.get("source") or "blender"),
            source_sequence=raw.get("source_sequence"),
            source_time=raw.get("source_time"),
            data=raw.get("data") if isinstance(raw.get("data"), dict) else {})

    def finish_active(self, event: str, detail: str) -> None:
        """Close genuinely active tasks when their process stops."""
        state = reconstruct(read_events(self.path))
        for item in state["active"]:
            self.emit(event, task_id=item["id"], detail=detail)
