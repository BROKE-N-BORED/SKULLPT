"""Exact live clay for the Statue Stages viewport.

A sculpt worker subdivides its clay in Blender, so the ordinary
viewport tessellation does not share its vertex numbering.  The
worker therefore lands two kinds of small, atomic artifacts in its
own folder before it reports a stroke complete:

* the subdivided clay it measured, in world metres, with Blender's
  vertex order and faces; and
* one file per finished stroke, carrying the same vertex deltas the
  deterministic merge worker later applies.

This module is deliberately not a second sculpt implementation.  It
never reads brush settings and never recomputes a stroke.  A stroke
is shown only when the attempt event record says its task is done
and that worker's delta artifact is present and valid.  Active,
queued, cancelled, failed, missing, corrupt, or conflicting work
does not bend the preview.

Duplicate workers can finish in any order.  Accepted deltas are
always summed in description stroke order against one hash-checked
clay base, exactly as the merge does.  Parsed bases and strokes are
cached by file stamp, and the viewport receives indexed float
arrays rather than a Python triangle per corner, so orbiting a
subdivided part does not rebuild or resend its geometry every frame.
"""
from __future__ import annotations

import hashlib
import json
import math
from array import array
from pathlib import Path

from . import smooth_shading

SCHEMA = 1
ARTIFACT_DIR = "live-sculpt"


def part_key(part_id: str) -> str:
    """A filename-safe identity for any authored part id."""
    return hashlib.sha256(str(part_id).encode("utf-8")).hexdigest()


def base_filename(part_id: str) -> str:
    return f"{ARTIFACT_DIR}/base-{part_key(part_id)}.json"


def stroke_filename(part_id: str, index: int) -> str:
    return f"{ARTIFACT_DIR}/stroke-{part_key(part_id)}-{int(index)}.json"


def base_digest(vertices_m, faces) -> str:
    """The hash the Blender worker records for one clay base."""
    payload = {"vertices_m": vertices_m, "faces": faces}
    text = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _number(value) -> bool:
    return (isinstance(value, (int, float))
            and not isinstance(value, bool) and math.isfinite(value))


def _vec3(value) -> bool:
    return (isinstance(value, list) and len(value) == 3
            and all(_number(item) for item in value))


def _safe_lane(lane: str) -> bool:
    return (bool(lane) and lane not in (".", "..")
            and Path(lane).name == lane and "\\" not in lane)


def _stroke_tasks(state: dict) -> list[dict]:
    """Finished stroke tasks only, never merge or active work."""
    rows = []
    for task in state.get("tasks") or []:
        if task.get("status") != "done" or task.get("kind") != "sculpt":
            continue
        part_id = task.get("part_id")
        task_id = str(task.get("id") or "")
        lane = str(task.get("lane") or "")
        if not part_id or not _safe_lane(lane):
            continue
        prefix = f"sculpt:{part_id}:"
        if not task_id.startswith(prefix):
            continue
        try:
            index = int(task_id[len(prefix):])
        except ValueError:
            continue
        if index >= 0:
            rows.append({"task_id": task_id, "part_id": str(part_id),
                         "index": index, "lane": lane})
    return rows


class LiveSculptCache:
    """Attempt-local artifact cache and exact preview mesh builder."""

    def __init__(self):
        self._files: dict[Path, tuple[tuple, object]] = {}
        self._meshes: dict[str, tuple[tuple, dict]] = {}
        self.problems: list[str] = []

    def clear(self) -> None:
        self._files.clear()
        self._meshes.clear()
        self.problems = []

    def _read(self, path: Path, validate):
        try:
            stat = path.stat()
        except OSError:
            self._files.pop(path, None)
            return None, None
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = self._files.get(path)
        if cached is not None and cached[0] == stamp:
            return cached[1], stamp
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            value = validate(raw) if isinstance(raw, dict) else None
        except (OSError, ValueError, TypeError, KeyError):
            value = None
        self._files[path] = (stamp, value)
        return value, stamp

    @staticmethod
    def _valid_stroke(raw: dict, task: dict):
        if (raw.get("schema") != SCHEMA
                or raw.get("kind") != "sculpt_stroke"
                or raw.get("task_id") != task["task_id"]
                or raw.get("part_id") != task["part_id"]
                or raw.get("index") != task["index"]
                or raw.get("lane") != task["lane"]
                or not isinstance(raw.get("base_sha256"), str)
                or len(raw["base_sha256"]) != 64
                or not isinstance(raw.get("deltas"), dict)):
            return None
        deltas = {}
        for key, delta in raw["deltas"].items():
            try:
                index = int(key)
            except (TypeError, ValueError):
                return None
            if str(index) != str(key) or index < 0 or not _vec3(delta):
                return None
            deltas[index] = tuple(float(item) for item in delta)
        return {
            "part_id": task["part_id"], "index": task["index"],
            "lane": task["lane"], "tool": str(raw.get("tool") or ""),
            "base_sha256": raw["base_sha256"], "deltas": deltas,
        }

    @staticmethod
    def _valid_base(raw: dict, part_id: str, digest: str):
        vertices = raw.get("vertices_m")
        faces = raw.get("faces")
        if (raw.get("schema") != SCHEMA
                or raw.get("kind") != "sculpt_base"
                or raw.get("part_id") != part_id
                or raw.get("base_sha256") != digest
                or not isinstance(vertices, list) or not vertices
                or not isinstance(faces, list) or not faces
                or not all(_vec3(vertex) for vertex in vertices)):
            return None
        clean_faces = []
        for face in faces:
            if (not isinstance(face, list) or len(face) < 3
                    or not all(isinstance(item, int)
                               and not isinstance(item, bool)
                               and 0 <= item < len(vertices)
                               for item in face)):
                return None
            clean_faces.append(tuple(face))
        # Hash the authored JSON values, not a rebuilt approximation.
        # This is the same compact payload the Blender worker hashed.
        if base_digest(vertices, faces) != digest:
            return None
        indices = array("I")
        for face in clean_faces:
            for item in range(1, len(face) - 1):
                indices.extend((face[0], face[item], face[item + 1]))
        return {
            "vertices_m": tuple(tuple(float(item) for item in vertex)
                                for vertex in vertices),
            "faces": tuple(clean_faces),
            "indices": indices,
            "base_sha256": digest,
            # The authored shape names the crease rule (round clay
            # continuous, a sculpted box crisp).  Bases landed
            # before the field existed take the default angle.
            "shape": str(raw.get("shape") or ""),
        }

    def meshes(self, attempt_dir: str | Path, state: dict) -> dict[str, dict]:
        """Exact meshes for parts with at least one finished stroke.

        The event state is the gate.  Files left by an active or
        cancelled stroke are not even opened unless another finished
        task names that exact stroke.
        """
        attempt = Path(attempt_dir)
        grouped: dict[str, list[dict]] = {}
        problems = []
        for task in _stroke_tasks(state):
            path = (attempt / "swarm" / task["lane"]
                    / stroke_filename(task["part_id"], task["index"]))
            stroke, stamp = self._read(
                path, lambda raw, task=task: self._valid_stroke(raw, task))
            if stroke is None:
                problems.append(
                    f"{task['task_id']} has no valid landed delta artifact")
                continue
            grouped.setdefault(task["part_id"], []).append(
                {**stroke, "stamp": stamp})

        result = {}
        for part_id, strokes in grouped.items():
            strokes.sort(key=lambda row: row["index"])
            if len({row["index"] for row in strokes}) != len(strokes):
                problems.append(f"{part_id} has duplicate sculpt strokes")
                continue
            digests = {row["base_sha256"] for row in strokes}
            if len(digests) != 1:
                problems.append(
                    f"{part_id} sculpt workers measured different clay bases")
                continue
            digest = strokes[0]["base_sha256"]
            base = None
            # Every duplicate measured the same hashed clay.  Load
            # one base, not one large copy per worker; another lane
            # is tried only if the first copy is missing or damaged.
            for lane in dict.fromkeys(row["lane"] for row in strokes):
                path = attempt / "swarm" / lane / base_filename(part_id)
                base, _stamp = self._read(
                    path,
                    lambda raw, part_id=part_id, digest=digest:
                    self._valid_base(raw, part_id, digest))
                if base is not None:
                    break
            if base is None:
                problems.append(f"{part_id} has no valid landed clay base")
                continue
            if any(index >= len(base["vertices_m"])
                   for row in strokes for index in row["deltas"]):
                problems.append(f"{part_id} has a delta outside its clay")
                continue
            version = (digest, tuple(
                (row["index"], row["lane"], row["stamp"]) for row in strokes))
            cached = self._meshes.get(part_id)
            if cached is None or cached[0] != version:
                mesh = self._build(part_id, base, strokes, version)
                self._meshes[part_id] = (version, mesh)
            else:
                mesh = cached[1]
            result[part_id] = mesh

        # A retry that removes artifacts, a cancelled task, or a
        # different attempt must not leave yesterday's clay behind.
        self._meshes = {part: self._meshes[part] for part in result}
        self.problems = problems
        return result

    @staticmethod
    def _build(part_id: str, base: dict, strokes: list[dict],
               version: tuple) -> dict:
        vertices = [[item * 100.0 for item in vertex]
                    for vertex in base["vertices_m"]]
        changed = set()
        for stroke in strokes:  # description order, not finish order
            for index, delta in stroke["deltas"].items():
                vertex = vertices[index]
                vertex[0] += delta[0] * 100.0
                vertex[1] += delta[1] * 100.0
                vertex[2] += delta[2] * 100.0
                changed.add(index)

        # Smooth vertex normals with the shape's crease rule, the
        # same shading the ordinary viewport uses.  Vertices are
        # Blender's, untouched; a creased vertex is only duplicated
        # in the render arrays so both of its normals survive.
        indices = base["indices"]
        arrays = smooth_shading.render_arrays(
            vertices,
            [(indices[at], indices[at + 1], indices[at + 2])
             for at in range(0, len(indices), 3)],
            smooth_shading.angle_for_shape(base.get("shape")))

        max_displacement = 0.0
        for index in changed:
            original = base["vertices_m"][index]
            max_displacement = max(max_displacement, math.sqrt(sum(
                (vertices[index][axis] - original[axis] * 100.0) ** 2
                for axis in range(3))))
        return {
            "id": part_id,
            "vertices_cm": vertices,
            "faces": base["faces"],
            "bounds": {
                "min": [min(vertex[axis] for vertex in vertices)
                        for axis in range(3)],
                "max": [max(vertex[axis] for vertex in vertices)
                        for axis in range(3)],
            },
            "applied_strokes": tuple(row["index"] for row in strokes),
            "applied_lanes": tuple(row["lane"] for row in strokes),
            "base_sha256": base["base_sha256"],
            "changed_vertices": len(changed),
            "max_displacement_cm": max_displacement,
            "version": version,
            # Retained bytes are the GL client arrays.  Keeping them
            # on the mesh is essential: OpenGL reads these addresses
            # during the draw, and orbit frames reuse them unchanged.
            **arrays,
        }
