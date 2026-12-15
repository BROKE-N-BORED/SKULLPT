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
}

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


def lane_label(lane: str | None) -> str:
    return LANES.get(str(lane or ""), {}).get("label", str(lane or "SKULLPT"))


def lane_color(lane: str | None) -> str:
    return LANES.get(str(lane or ""), {}).get("color", "#e8e4d8")


def task(task_id: str, kind: str, label: str, lane: str, *,
         part_id: str | None = None, location_cm=None,
         spatial: bool = False) -> dict:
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
                "starts": 0,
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
                "label": row["label"],
                "phase": row.get("phase"),
                "location_cm": list(row["location_cm"]),
                "color": lane_color(row["lane"]),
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
    }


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
                 "location_cm", "spatial")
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
