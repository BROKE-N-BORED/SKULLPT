"""The statue-stages pipeline.

One approved scene description is built in five visible passes:
Anatomy, Detail, Effects, Color, and Presentation. A stage cannot
start until the stage before it was kept. Every attempt gets its own
folder beside the job, so redoing work never overwrites the render
that was judged. Keeping Presentation files the final model, the
turntable renders, and every kept stage snapshot into the Library.

This is not a second builder. It uses the plan gate, render settings,
Resource Governor, Blender scene exporter, machine checks, critic,
physics, game-ready gate, Library, and recipe graduation already in
SKULLPT. The critic reports here but never patches the description:
the person judging the stage is the gate.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

from . import description as desc_mod
from . import blender_domains as domains_mod
from . import governor, live_work
from .critic import CriticNotConfigured, get_critic
from .expand import expand_parts
from .governor import stamp
from .live import SeatCancelled
from .viewer import scene_data

STATE_FILE = "statue-stages.json"
STAGES = (
    {
        "id": "anatomy",
        "name": "Anatomy",
        "judge": "Judge the form and proportions only. Detail, effects, and color are off.",
        "rubric": "The clay form and proportions read clearly without detail, effects, or color.",
    },
    {
        "id": "detail",
        "name": "Detail",
        "judge": "Judge the full subject geometry. It is still clay, with no surround effects.",
        "rubric": "The full subject geometry is present and still reads as one clay form.",
    },
    {
        "id": "effects",
        "name": "Effects",
        "judge": "Judge the surround pieces around the subject. Everything is still clay.",
        "rubric": "The surround effects support the subject without hiding its form.",
    },
    {
        "id": "color",
        "name": "Color",
        "judge": "Judge the real materials and color. The display base is not added yet.",
        "rubric": "The real materials and color read clearly on the subject and effects.",
    },
    {
        "id": "presentation",
        "name": "Presentation",
        "judge": "Judge the display base and turntable views before this is filed.",
        "rubric": "The display base and front, side, back, and close-up views present the finished piece clearly.",
    },
)
STAGE_IDS = tuple(stage["id"] for stage in STAGES)
_STAGE_BY_ID = {stage["id"]: stage for stage in STAGES}
_INCLUDED = {
    "anatomy": {"anatomy"},
    "detail": {"anatomy", "detail"},
    "effects": {"anatomy", "detail", "effects"},
    "color": {"anatomy", "detail", "effects"},
    "presentation": {"anatomy", "detail", "effects"},
}
CLAY = "#8a8d90"
CLAY_SURFACE = "#2b2d30"
PRESENTATION_RENDERS = (
    "render-front.png", "render-side.png",
    "render-back.png", "render-close-up.png",
)


class StatueStageError(RuntimeError):
    """A plain stage refusal with a next step in its message."""


def stage_info(stage: str) -> dict:
    try:
        return _STAGE_BY_ID[stage]
    except KeyError:
        raise StatueStageError(
            f"Unknown statue stage {stage!r}. Choose Anatomy, Detail, "
            "Effects, Color, or Presentation.") from None


def is_statue_description(desc: dict) -> bool:
    return desc.get("kind") == "scene" and desc.get("statue_stages") is True


def part_stage(part: dict) -> str:
    stage = part.get("stage", "anatomy")
    return stage if stage in desc_mod.PART_STAGES else "anatomy"


def description_hash(desc: dict) -> str:
    raw = json.dumps(desc, sort_keys=True, separators=(",", ":"),
                     ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _new_state(desc: dict) -> dict:
    return {
        "version": 1,
        "description_sha256": description_hash(desc),
        "stages": {
            stage: {
                "status": "ready" if stage == "anatomy" else "locked",
                "kept_attempt": None,
                "attempts": [],
                "error": None,
            }
            for stage in STAGE_IDS
        },
        "library": None,
    }


def _save_state(job, state: dict) -> Path:
    path = job.dir / STATE_FILE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def load_state(job, *, create: bool = True) -> dict:
    """Load and reconcile stage state with the current description.

    A changed description does not erase attempts. Stages with work
    become stale and lose their kept mark, because those renders no
    longer prove the description now on disk.
    """
    desc = job.load_description()
    if not is_statue_description(desc):
        raise StatueStageError(
            "Statue stages are not on for this job. Open Part stages, "
            "assign the parts, and save them first.")
    path = job.dir / STATE_FILE
    if not path.exists():
        state = _new_state(desc)
        if create:
            _save_state(job, state)
        return state
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StatueStageError(
            f"The statue stage record is damaged: {path}. The job and "
            "its renders are still there; repair or remove that record "
            "before building another stage.") from exc
    if not isinstance(state, dict) or not isinstance(state.get("stages"), dict):
        raise StatueStageError(
            f"The statue stage record is damaged: {path}. The job and "
            "its renders are still there; repair or remove that record "
            "before building another stage.")
    fresh = _new_state(desc)
    for stage in STAGE_IDS:
        row = state["stages"].get(stage)
        if not isinstance(row, dict):
            state["stages"][stage] = fresh["stages"][stage]
        else:
            row.setdefault("status", fresh["stages"][stage]["status"])
            row.setdefault("kept_attempt", None)
            row.setdefault("attempts", [])
            row.setdefault("error", None)
    current_hash = description_hash(desc)
    if state.get("description_sha256") != current_hash:
        state["description_sha256"] = current_hash
        state["description_changed"] = stamp()
        state["library"] = None
        for stage in STAGE_IDS:
            row = state["stages"][stage]
            row["kept_attempt"] = None
            row["error"] = None
            if row.get("attempts"):
                row["status"] = "stale"
            else:
                row["status"] = "ready" if stage == "anatomy" else "locked"
        _save_state(job, state)
        job.log("statue_stages_stale", reason="description changed")
    return state


def current_stage(state: dict) -> str | None:
    for stage in STAGE_IDS:
        if state["stages"][stage].get("status") != "kept":
            return stage
    return None


def previous_kept(state: dict, stage: str) -> bool:
    index = STAGE_IDS.index(stage)
    return all(state["stages"][name].get("status") == "kept"
               for name in STAGE_IDS[:index])


def display_status(state: dict, stage: str) -> str:
    row = state["stages"][stage]
    status = row.get("status", "locked")
    if status != "kept" and not previous_kept(state, stage):
        return "stale_locked" if status == "stale" else "locked"
    return status


def latest_attempt(state: dict, stage: str) -> dict | None:
    attempts = state["stages"][stage].get("attempts") or []
    return attempts[-1] if attempts else None


def kept_attempt(state: dict, stage: str) -> dict | None:
    row = state["stages"][stage]
    number = row.get("kept_attempt")
    return next((a for a in row.get("attempts", [])
                 if a.get("number") == number), None)


def _require_scene_parts(desc: dict) -> None:
    if (desc.get("mesh") or {}).get("file") or (desc.get("cloud_mesh") or {}).get("glb"):
        raise StatueStageError(
            "Statue stages cannot split an imported or cloud mesh into "
            "anatomy, detail, and effects yet. Use a scene built from "
            "description parts, or build this mesh the normal way.")


def _bounds(desc: dict) -> dict:
    return scene_data(desc)["bounds"]


def _stage_camera(desc: dict) -> dict:
    bounds = _bounds(desc)
    center = bounds["center"]
    span = max(bounds["span"], 1.0)
    return {
        "name": "Stage view",
        "position_cm": [center[0] - span * 1.35,
                        center[1] - span * 1.85,
                        center[2] + span * 0.9],
        "look_at_cm": list(center),
    }


def _presentation_cameras(desc: dict) -> list[dict]:
    bounds = _bounds(desc)
    lo, hi, center = bounds["min"], bounds["max"], bounds["center"]
    span = max(bounds["span"], 1.0)
    distance = span * 1.75
    eye_z = center[2] + span * 0.18
    return [
        {"name": "Front",
         "position_cm": [center[0], lo[1] - distance, eye_z],
         "look_at_cm": list(center)},
        {"name": "Side",
         "position_cm": [hi[0] + distance, center[1], eye_z],
         "look_at_cm": list(center)},
        {"name": "Back",
         "position_cm": [center[0], hi[1] + distance, eye_z],
         "look_at_cm": list(center)},
        {"name": "Close-up",
         "position_cm": [center[0] - span * 0.62,
                         lo[1] - span * 0.72,
                         center[2] + span * 0.48],
         "look_at_cm": [center[0], center[1],
                        center[2] + span * 0.12]},
    ]


def _unique_id(desc: dict, wanted: str) -> str:
    known = {part.get("id") for part in expand_parts(desc)}
    if wanted not in known:
        return wanted
    number = 2
    while f"{wanted}_{number}" in known:
        number += 1
    return f"{wanted}_{number}"


def _add_display_base(desc: dict) -> list[str]:
    bounds = _bounds(desc)
    lo, hi, center = bounds["min"], bounds["max"], bounds["center"]
    span = max(hi[0] - lo[0], hi[1] - lo[1], 1.0)
    diameter = span * 1.18
    height = max(4.0, min(18.0, span * 0.07))
    top = lo[2]
    base_id = _unique_id(desc, "statue_display_base")
    desc["parts"].append({
        "id": base_id,
        "type": "display_base",
        "shape": "cylinder",
        "position_cm": [center[0] - diameter / 2,
                        center[1] - diameter / 2,
                        top - height],
        "size_cm": [diameter, diameter, height],
        "material": "#242528",
        "texture": "none",
        "bevel_cm": min(1.2, height * 0.18),
    })
    rim_id = _unique_id(desc, "statue_display_rim")
    rim_diameter = diameter * 0.92
    rim_height = max(1.0, height * 0.22)
    desc["parts"].append({
        "id": rim_id,
        "type": "display_base",
        "shape": "cylinder",
        "position_cm": [center[0] - rim_diameter / 2,
                        center[1] - rim_diameter / 2,
                        top - rim_height],
        "size_cm": [rim_diameter, rim_diameter, rim_height],
        "material": "#34363a",
        "texture": "none",
        "bevel_cm": min(0.6, rim_height * 0.25),
    })
    return [base_id, rim_id]


def stage_description(desc: dict, stage: str) -> dict:
    """The exact in-memory description one stage builds."""
    stage_info(stage)
    if not is_statue_description(desc):
        raise StatueStageError(
            "Statue stages are not on for this job. Open Part stages, "
            "assign the parts, and save them first.")
    _require_scene_parts(desc)
    full_camera = _stage_camera(desc)
    out = copy.deepcopy(desc)
    included = _INCLUDED[stage]
    out["parts"] = [part for part in out.get("parts", [])
                    if part_stage(part) in included]
    if not out["parts"]:
        raise StatueStageError(
            f"{stage_info(stage)['name']} has no parts to build. Open "
            "Part stages and assign at least one anatomy part.")
    known = {part.get("id") for part in out["parts"]}
    out["constraints"] = [
        con for con in out.get("constraints", []) or []
        if all(con.get(key) in known
               for key in ("part", "on", "inside")
               if con.get(key) is not None)
    ]
    # LODs and collision belong to the finished presentation, not
    # every clay judgement render.
    if stage != "presentation":
        out["game_ready"] = False
    if stage in ("anatomy", "detail", "effects"):
        for part in out["parts"]:
            part["material"] = CLAY
            part["texture"] = "none"
        style = dict(out.get("style") or {})
        style["surface"] = CLAY_SURFACE
        out["style"] = style
    if stage == "presentation":
        _add_display_base(out)
        # His own cameras first, with their lens, focus, clip,
        # shift and turntable settings, then the standard views
        # that do not collide with a written name. The cameras lead
        # makes a worker for every view that exists.
        written = list(out.get("cameras") or [])
        taken = {c.get("name") for c in
                 domains_mod.expand_cameras(written)}
        out["cameras"] = written + [
            c for c in _presentation_cameras(out)
            if c["name"] not in taken]
    else:
        # One fixed view from the full description makes the five
        # snapshots comparable instead of reframing every pass.
        out["cameras"] = [full_camera]
    # Lighting rides through every stage. Other Blender settings
    # keep only the work this stage has the objects for.
    domains_mod.filter_stage(
        out, clay=stage in ("anatomy", "detail", "effects"))
    problems = desc_mod.validate(out)
    if problems:
        raise StatueStageError(
            "This stage description is not valid: " + "; ".join(problems))
    return out


def _critique(job, workspace: Path, desc: dict, stage: str,
              preview_paths: list[str], cancel=None) -> dict:
    """Existing critic, report only. It never patches a stage."""
    from . import live, settings as settings_mod
    from .seats import load_seats

    seats_path = workspace / "seats.json"
    seats = load_seats(seats_path if seats_path.exists() else None)
    critic_desc = copy.deepcopy(desc)
    rubric = [stage_info(stage)["rubric"]]
    if stage in ("color", "presentation"):
        rubric.extend(desc.get("rubric", []) or [])
    critic_desc["rubric"] = rubric
    seat = seats.get("critic", {})
    prefer = "gemini" if live.key_available(seat, workspace) else "offline"
    critic = get_critic(seats, prefer=prefer, workspace=workspace)
    reference_png = None
    if settings_mod.critic_reference_enabled(workspace, desc):
        ref_path = settings_mod.reference_image_path(desc)
        if ref_path is not None:
            reference_png = ref_path.read_bytes()
    try:
        result = critic.critique(
            critic_desc, preview_paths, reference_png=reference_png,
            cancel=cancel)
    except CriticNotConfigured as exc:
        result = get_critic(seats).critique(critic_desc, preview_paths)
        result["note"] += f" (vision critic unavailable: {exc})"
    result["stage"] = stage
    result["patches_applied"] = False
    return result


def _attempt_dir(job, stage: str, row: dict) -> tuple[int, Path]:
    number = max([int(a.get("number", 0)) for a in row.get("attempts", [])]
                 or [0]) + 1
    while True:
        path = job.dir / "statue-stages" / stage / f"attempt-{number}"
        if not path.exists():
            return number, path
        number += 1


def _live_tasks(stage_desc: dict, stage: str, attempt_dir: Path) -> list[dict]:
    """Blender's exact plan plus the host work after Blender exits."""
    from . import blender_export

    tasks = blender_export.live_work_plan(stage_desc, attempt_dir)
    renders = [t["id"] for t in tasks if t["kind"] == "render"]
    before_checks = list(renders)
    if stage == "presentation":
        tasks.append(live_work.task(
            "physics", "physics", "Check part physics and mass", "physics",
            depends_on=["measure", "export-glb", *renders]))
        before_checks.append("physics")
    tasks.append(live_work.task(
        "machine-checks", "checks", "Run machine checks", "checks",
        depends_on=before_checks))
    before_critic = ["machine-checks"]
    if stage == "presentation" and stage_desc.get("game_ready"):
        tasks.append(live_work.task(
            "game-ready", "checks", "Run the game-ready gate", "game-ready",
            depends_on=["machine-checks", "physics"]))
        before_critic.append("game-ready")
    tasks.append(live_work.task(
        "critic", "critic", "Ask the critic to check the stage", "critic",
        depends_on=before_critic))
    return tasks


def _run_host_worker(kind: str, attempt_dir: Path, desc: dict,
                     outputs: list[str], cancel=None):
    """One lightweight worker process with its own swarm folder."""
    from . import subproc

    folder = attempt_dir / "swarm" / kind
    folder.mkdir(parents=True, exist_ok=True)
    request = folder / "request.json"
    result = folder / "result.json"
    result.unlink(missing_ok=True)
    request.write_text(json.dumps({
        "kind": kind, "description": desc, "out_dir": str(attempt_dir),
        "outputs": list(outputs)}, indent=2), encoding="utf-8")
    env = dict(os.environ)
    root = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"]
                                if env.get("PYTHONPATH") else "")
    _rc, log = subproc.run_cancellable(
        [sys.executable, "-m", "skullpt.swarm_worker",
         str(request), str(result)],
        timeout=600, cancel=cancel, env=env)
    if not result.exists():
        tail = "\n".join(log.strip().splitlines()[-8:])
        raise RuntimeError(
            f"the {kind} worker did not finish. Last lines:\n{tail}")
    payload = json.loads(result.read_text(encoding="utf-8"))
    (folder / "manifest.json").write_text(json.dumps({
        "lane": kind, "role": kind, "mode": kind,
        "pid": payload.get("pid"), "outputs": ["result.json"],
    }, indent=2), encoding="utf-8")
    return payload.get("result")

def build_stage(job, workspace: str | Path, stage: str,
                cancel=None, progress=None) -> dict:
    """Build one unlocked stage and leave it awaiting a verdict."""
    from . import blender_export, settings as settings_mod
    from .builder import check_displacement_gate

    workspace = Path(workspace)
    info = stage_info(stage)
    job.require_approved()
    desc = job.load_description()
    state = load_state(job)
    row = state["stages"][stage]
    if not previous_kept(state, stage):
        before = STAGE_IDS[STAGE_IDS.index(stage) - 1]
        raise StatueStageError(
            f"{info['name']} is locked. Keep "
            f"{stage_info(before)['name']} first.")
    if row.get("status") == "kept":
        raise StatueStageError(
            f"{info['name']} is already kept. Choose Redo {info['name']} "
            "if you want another attempt; the kept render will stay on disk.")
    if row.get("status") == "awaiting_verdict":
        raise StatueStageError(
            f"{info['name']} is waiting for your verdict. Keep it, or "
            "choose Redo before building another attempt.")

    stage_desc = stage_description(desc, stage)
    render = settings_mod.resolve_render_settings(workspace, stage_desc)
    stage_desc["render"] = render
    budget_problems = governor.check_budget(stage_desc)
    if budget_problems:
        message = ("This stage is over the description budget: "
                   + "; ".join(budget_problems)
                   + ". Lower the geometry or raise the budget, then approve again.")
        row["status"] = "error"; row["error"] = message
        _save_state(job, state)
        return {"ok": False, "stage": stage, "problems": [message],
                "detail": message}
    notes = []
    _stripped, disp_note = check_displacement_gate(stage_desc)
    if disp_note:
        notes.append(disp_note)

    number, attempt_dir = _attempt_dir(job, stage, row)
    attempt_dir.mkdir(parents=True)
    desc_mod.dump(stage_desc, attempt_dir / "stage-description.json")
    attempt = {
        "number": number,
        "status": "building",
        "built": stamp(),
        "folder": str(attempt_dir.relative_to(job.dir)),
        "description_sha256": description_hash(desc),
        "parts": [part.get("id") for part in expand_parts(stage_desc)],
        "written_parts": [part.get("id") for part in stage_desc["parts"]],
        "render": render,
        "notes": notes,
        "outputs": [],
        "snapshot": None,
        "events": str((attempt_dir / live_work.EVENT_FILE).relative_to(job.dir)),
    }
    tasks = _live_tasks(stage_desc, stage, attempt_dir)
    recorder = live_work.EventRecorder(
        attempt_dir / live_work.EVENT_FILE, job.dir.name, stage, number)
    recorder.emit("stage_started", detail=f"{info['name']} started.")
    recorder.queue_tasks(tasks)
    row["attempts"].append(attempt)
    row["status"] = "building"
    row["error"] = None
    _save_state(job, state)
    job.transition("building", statue_stage=stage, attempt=number)
    lock = governor.HeavyJobLock(workspace / ".heavy.lock")
    try:
        if progress is not None:
            progress("export", f"building {info['name']} in Blender", 0.0)
        with lock:
            if cancel is not None and cancel.is_set():
                raise governor.Cancelled(f"{info['name']} cancelled")
            outputs = blender_export.export_blender_scene(
                stage_desc, attempt_dir, cancel=cancel, progress=progress,
                live_context=recorder.context, live_tasks=tasks,
                event_sink=recorder.record_external)
            lock.recheck()
    except governor.Cancelled:
        recorder.finish_active("task_cancelled", "The stage was cancelled.")
        recorder.emit("stage_cancelled", detail="The stage was cancelled.")
        attempt["status"] = "cancelled"
        row["status"] = "ready"
        row["error"] = None
        _save_state(job, state)
        job.log("statue_stage_cancelled", stage=stage, attempt=number)
        job.transition("approved")
        raise
    except governor.GovernorError as exc:
        recorder.finish_active("task_failed", str(exc))
        recorder.emit("stage_failed", detail=str(exc))
        attempt["status"] = "refused"
        attempt["error"] = str(exc)
        row["status"] = "error"; row["error"] = str(exc)
        _save_state(job, state)
        job.log("statue_stage_refused", stage=stage, reason=str(exc))
        job.transition("approved")
        return {"ok": False, "stage": stage, "problems": [str(exc)],
                "detail": str(exc)}
    except Exception as exc:
        message = (f"{info['name']} did not build: {exc} "
                   "Fix that problem, then build this stage again.")
        recorder.finish_active("task_failed", message)
        recorder.emit("stage_failed", detail=message)
        attempt["status"] = "failed"; attempt["error"] = message
        row["status"] = "error"; row["error"] = message
        _save_state(job, state)
        job.log("statue_stage_failed", stage=stage, reason=message)
        job.transition("approved")
        return {"ok": False, "stage": stage, "problems": [message],
                "detail": message}

    if cancel is not None and cancel.is_set():
        recorder.finish_active("task_cancelled", "The stage was cancelled.")
        recorder.emit("stage_cancelled", detail="The stage was cancelled.")
        attempt["status"] = "cancelled"
        row["status"] = "ready"
        _save_state(job, state)
        job.transition("approved")
        raise governor.Cancelled(f"{info['name']} cancelled")

    job.transition("checking", statue_stage=stage, attempt=number)
    try:
        if progress is not None:
            progress("check", f"checking {info['name']}")
        outputs = list(outputs)
        physics_report = None
        if stage == "presentation":
            from .blender_export import _slug

            recorder.emit("task_started", task_id="physics")
            physics_report = _run_host_worker(
                "physics", attempt_dir, stage_desc, outputs, cancel=cancel)
            if physics_report is not None:
                name = f"{_slug(stage_desc['name'])}.physics.json"
                if name not in outputs:
                    outputs.append(name)
            recorder.emit("task_completed", task_id="physics")
        recorder.emit("task_started", task_id="machine-checks")
        checks = _run_host_worker(
            "checks", attempt_dir, stage_desc, outputs, cancel=cancel)
        snapshot_name = ("render-front.png" if stage == "presentation"
                         else "render-stage-view.png")
        required = list(PRESENTATION_RENDERS) if stage == "presentation" else [snapshot_name]
        missing = [name for name in required
                   if not (attempt_dir / name).exists()
                   or (attempt_dir / name).stat().st_size == 0]
        if missing:
            checks["checks"].append({
                "check": "statue_stage_renders", "ok": False,
                "detail": f"missing/empty: {missing}"})
            checks["ok"] = False
        else:
            checks["checks"].append({
                "check": "statue_stage_renders", "ok": True,
                "detail": f"{len(required)} required render(s) landed"})
        recorder.emit(
            "task_completed" if checks.get("ok") else "task_failed",
            task_id="machine-checks",
            detail=("Machine checks passed." if checks.get("ok")
                    else "Machine checks need attention."))
        gate = None
        if stage == "presentation" and stage_desc.get("game_ready"):
            recorder.emit("task_started", task_id="game-ready")
            gate = _run_host_worker(
                "game-ready", attempt_dir, stage_desc, outputs,
                cancel=cancel)
            recorder.emit(
                "task_completed" if gate.get("ok") else "task_failed",
                task_id="game-ready",
                detail=("Game-ready gate passed." if gate.get("ok")
                        else "Game-ready gate needs attention."))
        preview_paths = [str(attempt_dir / name) for name in outputs
                         if name.endswith(".png")]
        if progress is not None:
            progress("critic", f"the critic is checking {info['name']}")
        recorder.emit("task_started", task_id="critic")
        critique = _critique(job, workspace, stage_desc, stage,
                             preview_paths, cancel=cancel)
        recorder.emit("task_completed", task_id="critic")
    except (governor.Cancelled, SeatCancelled):
        recorder.finish_active("task_cancelled", "The stage was cancelled.")
        recorder.emit("stage_cancelled", detail="The stage was cancelled.")
        attempt["status"] = "cancelled"
        row["status"] = "ready"
        _save_state(job, state)
        job.transition("approved")
        raise
    except Exception as exc:
        message = (f"{info['name']} built, but its checks did not finish: "
                   f"{exc} Build this stage again after fixing that problem.")
        recorder.finish_active("task_failed", message)
        recorder.emit("stage_failed", detail=message)
        attempt["status"] = "failed"; attempt["error"] = message
        attempt["outputs"] = outputs
        row["status"] = "error"; row["error"] = message
        _save_state(job, state)
        job.transition("approved")
        return {"ok": False, "stage": stage, "problems": [message],
                "detail": message}

    attempt.update({
        "outputs": outputs,
        "snapshot": str((attempt_dir / snapshot_name).relative_to(job.dir)),
        "machine_checks": checks,
        "critique": critique,
        "game_ready_gate": gate,
        "physics": physics_report,
    })
    ok = bool(checks.get("ok")) and (gate is None or bool(gate.get("ok")))
    if not ok:
        failed = [c.get("detail") for c in checks.get("checks", [])
                  if not c.get("ok")]
        if gate is not None and not gate.get("ok"):
            failed.extend(c.get("detail") for c in gate.get("checks", [])
                          if not c.get("ok"))
        message = (f"{info['name']} did not pass its checks: "
                   + "; ".join(str(item) for item in failed)
                   + ". The attempt is saved; fix the problem and build it again.")
        recorder.emit("stage_failed", detail=message)
        attempt["status"] = "failed"; attempt["error"] = message
        row["status"] = "error"; row["error"] = message
        _save_state(job, state)
        job.transition("approved")
        return {"ok": False, "stage": stage, "problems": [message],
                "detail": message, "attempt": attempt}

    recorder.emit("stage_completed",
                  detail=f"{info['name']} is ready to judge.")
    attempt["status"] = "awaiting_verdict"
    row["status"] = "awaiting_verdict"
    row["error"] = None
    _save_state(job, state)
    job.log("statue_stage_built", stage=stage, attempt=number,
            snapshot=attempt["snapshot"])
    job.transition("approved")
    return {
        "ok": True, "stage": stage, "attempt": attempt,
        "detail": f"{info['name']} is ready to judge.",
    }


def redo_stage(job, stage: str) -> dict:
    """Reopen one stage without deleting it or anything after it."""
    info = stage_info(stage)
    if job.state in ("building", "checking"):
        raise StatueStageError("A stage is building. Wait for it or cancel it first.")
    if job.state == "filed":
        raise StatueStageError(
            "This statue is filed in the Library. Duplicate the job to make another version.")
    state = load_state(job)
    if not previous_kept(state, stage):
        raise StatueStageError(
            f"{info['name']} is locked. Finish the stage before it first.")
    row = state["stages"][stage]
    if row.get("status") not in ("kept", "awaiting_verdict", "error", "stale"):
        raise StatueStageError(
            f"{info['name']} has no finished attempt to redo. Build it first.")
    row["status"] = "ready"
    row["kept_attempt"] = None
    row["error"] = None
    for later in STAGE_IDS[STAGE_IDS.index(stage) + 1:]:
        later_row = state["stages"][later]
        later_row["kept_attempt"] = None
        later_row["error"] = None
        later_row["status"] = "stale" if later_row.get("attempts") else "locked"
    state["library"] = None
    _save_state(job, state)
    job.log("statue_stage_redo", stage=stage)
    return {"ok": True, "stage": stage, "state": state,
            "detail": f"{info['name']} is open again. Earlier kept stages and every old attempt stayed on disk."}


def _copy_unique(src: Path, dest: Path) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    candidate = dest
    number = 2
    while candidate.exists():
        candidate = dest.with_name(f"{dest.stem}-{number}{dest.suffix}")
        number += 1
    shutil.copy2(src, candidate)
    return candidate.name


def _file_presentation(job, workspace: Path, state: dict) -> dict:
    from .graduate import graduate_recipe
    from .library import Library

    desc = job.load_description()
    presentation = kept_attempt(state, "presentation")
    if presentation is None:
        raise StatueStageError("Presentation has no kept attempt to file.")
    attempt_dir = job.dir / presentation["folder"]
    outputs: list[str] = []
    copied: dict[str, str] = {}
    for name in presentation.get("outputs", []):
        src = attempt_dir / name
        if src.exists() and src.is_file():
            copied_name = _copy_unique(
                src, job.output_dir /
                f"statue-presentation-attempt-{presentation['number']}-{name}")
            copied[name] = copied_name
            outputs.append(copied_name)
    snapshots = {}
    for stage in STAGE_IDS:
        attempt = kept_attempt(state, stage)
        if attempt and attempt.get("snapshot"):
            src = job.dir / attempt["snapshot"]
            if src.exists():
                name = _copy_unique(
                    src, job.output_dir /
                    f"statue-{stage}-attempt-{attempt['number']}.png")
                snapshots[stage] = name
                if name not in outputs:
                    outputs.append(name)
    state_name = _copy_unique(
        job.dir / STATE_FILE,
        job.output_dir /
        f"statue-stages-attempt-{presentation['number']}.json")
    outputs.append(state_name)
    report = {
        "ok": True,
        "outputs": outputs,
        "recipes": sorted({part.get("type") for part in desc.get("parts", [])}),
        "render": presentation.get("render"),
        "machine_checks": presentation.get("machine_checks"),
        "critique": presentation.get("critique"),
        "game_ready_gate": presentation.get("game_ready_gate"),
        "physics": presentation.get("physics"),
        "statue_stages": {
            "state_file": state_name,
            "snapshots": snapshots,
            "presentation_renders": {
                name: copied.get(name) for name in PRESENTATION_RENDERS},
            "kept_attempts": {
                stage: state["stages"][stage].get("kept_attempt")
                for stage in STAGE_IDS},
        },
        "notes": presentation.get("notes", []),
    }
    report_path = job.dir / "build-report.json"
    if report_path.exists():
        _copy_unique(report_path, job.dir / "build-report.before-statue.json")
    report_path.write_text(json.dumps(report, indent=2) + "\n",
                           encoding="utf-8")
    job.transition("awaiting_review", statue_stage="presentation")
    thumbnail = copied.get("render-front.png") or snapshots.get("presentation")
    dest = Library(workspace / "library").file_job(
        job, report, thumbnail=thumbnail)
    graduate_recipe(workspace, job, report)
    state["library"] = str(dest)
    _save_state(job, state)
    return {"report": report, "library": str(dest), "thumbnail": thumbnail}


def keep_stage(job, workspace: str | Path, stage: str) -> dict:
    """Keep the judged attempt; Presentation also files the Library."""
    workspace = Path(workspace)
    info = stage_info(stage)
    if job.state in ("building", "checking"):
        raise StatueStageError("A stage is building. Wait for its render first.")
    state = load_state(job)
    row = state["stages"][stage]
    if not previous_kept(state, stage):
        raise StatueStageError(f"{info['name']} is locked. Finish the stage before it first.")
    if row.get("status") != "awaiting_verdict":
        raise StatueStageError(
            f"{info['name']} is not waiting for a verdict. Build it first.")
    attempt = latest_attempt(state, stage)
    if not attempt or attempt.get("status") != "awaiting_verdict":
        raise StatueStageError(
            f"{info['name']} has no finished render to keep. Build it again.")
    attempt["status"] = "kept"
    attempt["kept"] = stamp()
    if stage == "presentation" and not attempt.get("events"):
        attempt["events"] = str(
            (job.dir / attempt["folder"] / live_work.EVENT_FILE)
            .relative_to(job.dir))
    row["status"] = "kept"
    row["kept_attempt"] = attempt["number"]
    row["error"] = None
    index = STAGE_IDS.index(stage)
    if index + 1 < len(STAGE_IDS):
        next_row = state["stages"][STAGE_IDS[index + 1]]
        if next_row.get("status") in ("locked", "stale"):
            # Stale work remains visible as stale, but it is now the
            # one open stage and can be built again.
            if next_row.get("status") == "locked":
                next_row["status"] = "ready"
    _save_state(job, state)
    job.log("statue_stage_kept", stage=stage, attempt=attempt["number"])
    result = {"ok": True, "stage": stage, "state": state,
              "detail": f"{info['name']} kept."}
    if stage == "presentation":
        recorder = live_work.EventRecorder(
            job.dir / attempt["events"], job.dir.name, stage,
            attempt["number"])
        filing = live_work.task(
            "library-filing", "filing", "File the statue in the Library",
            "library")
        recorder.queue_tasks([filing])
        recorder.emit("task_started", task_id="library-filing")
        try:
            filed = _file_presentation(job, workspace, state)
        except Exception as exc:
            recorder.emit("task_failed", task_id="library-filing",
                          detail=str(exc))
            raise
        recorder.emit("task_completed", task_id="library-filing",
                      detail="Filed in the Library.")
        recorder.emit("stage_completed", detail="Filed in the Library.")
        result.update(filed)
        result["detail"] = (
            "Presentation kept and filed into the Library with the "
            "front, side, back, and close-up renders.")
    elif index + 1 < len(STAGE_IDS):
        result["detail"] += f" {stage_info(STAGE_IDS[index + 1])['name']} is open."
    return result


def summary(job) -> dict | None:
    """Small Bench/UI summary, or None for an ordinary job."""
    desc = job.load_description()
    if not is_statue_description(desc):
        return None
    state = load_state(job)
    return {
        "current": current_stage(state),
        "stages": {
            stage: {
                "status": display_status(state, stage),
                "kept_attempt": state["stages"][stage].get("kept_attempt"),
                "attempts": len(state["stages"][stage].get("attempts", [])),
                "snapshot": (latest_attempt(state, stage) or {}).get("snapshot"),
                "error": state["stages"][stage].get("error"),
            }
            for stage in STAGE_IDS
        },
        "library": state.get("library"),
    }
