"""The Builder - runs one approved job through the loop.

Order of operations (the blueprint, in code):
  plan gate -> governor budget gate -> heavy-job lock -> exporters
  -> machine checks -> critic -> build report.
Repairs are patches and re-runs by the caller; this skeleton runs the
loop once and reports honestly, it does not loop silently.
"""
from __future__ import annotations

from pathlib import Path

from . import checks as checks_mod
from . import description as desc_mod
from . import exporters, governor
from .critic import CriticNotConfigured, get_critic
from .jobs import Job
from .live import SeatCancelled
from .seats import load_seats

MAX_VISION_ROUNDS = 2


def _run_critic(job: Job, desc: dict, outputs: list[str], seats: dict,
                preview_paths: list[str], workspace: Path | None = None,
                cancel=None, progress=None):
    """Critic pass, with the vision patch loop when a live critic is seated.

    The Gemini critic runs only when its key is set (environment or
    the workspace's key file, v1.8); otherwise the offline critic
    answers and says so. When the vision critic returns
    machine-appliable patches, they are applied as parameter changes,
    the Blender exporter re-runs, and the critic looks again - at most
    MAX_VISION_ROUNDS rounds (blueprint cap).
    Returns (critique, rounds) where rounds records every patch applied.
    `cancel` is a threading.Event checked before each patch round and
    passed to the vision call itself (v1.10, N50); a set event raises
    governor.Cancelled between rounds or SeatCancelled mid-call.
    """
    from . import live

    critic_seat = seats.get("critic", {})
    prefer = "gemini" if live.key_available(critic_seat, workspace) else "offline"
    critic = get_critic(seats, prefer=prefer, workspace=workspace)

    # Reference comparison (Joshua's toggle): when the workspace switch
    # (or the job's own say-so) allows it and the job has a chosen
    # reference image on record, the vision critic judges the render
    # against that picture too. Resolution lives in settings.py.
    reference_png = None
    if workspace is not None:
        from . import settings as settings_mod
        if settings_mod.critic_reference_enabled(workspace, desc):
            ref_path = settings_mod.reference_image_path(desc)
            if ref_path is not None:
                reference_png = ref_path.read_bytes()

    try:
        critique = critic.critique(desc, preview_paths, reference_png=reference_png,
                                   cancel=cancel)
    except CriticNotConfigured as exc:
        critique = get_critic(seats).critique(desc, preview_paths)
        critique["note"] += f" (vision critic unavailable: {exc})"
        return critique, []
    if reference_png is not None and not critique.get("vision"):
        critique["note"] += " (reference comparison is on, but the offline critic cannot see pictures)"

    rounds: list[dict] = []
    if critique.get("vision") and desc.get("kind") != "scene":
        # The vision patch loop only knows how to patch scene parts
        # (v1.9, N15): a character's sliders are not parts, so the
        # critic's fixes are reported, not applied. Say so plainly
        # instead of silently skipping the loop.
        critique["note"] += (" (the vision patch loop applies to scenes "
                             "only - these fixes are reported, not applied)")
    if not critique.get("vision") or desc.get("kind") != "scene":
        return critique, rounds
    snapshot_saved = False
    for round_no in range(1, MAX_VISION_ROUNDS + 1):
        if cancel is not None and cancel.is_set():
            raise governor.Cancelled("build cancelled during the critic loop")
        patches = live.extract_patches(critique.get("fixes", []))
        if not patches:
            break
        applied = live.apply_patches(desc, patches)
        if not applied:
            break
        if not snapshot_saved:
            # The patches rewrite the approved description in place -
            # freeze what was there first, so it can be recovered.
            job.snapshot_description("description.before-vision-patch.json")
            snapshot_saved = True
        desc_mod.dump(desc, job.desc_path)
        job.log("vision_patch", round=round_no, applied=applied)
        rounds.append({"round": round_no, "applied": applied})
        if progress is not None:
            progress("critic", f"vision patch round {round_no} - rebuilding")
        fn = exporters.EXPORTERS["blender_scene"]
        refreshed = fn(desc, job.output_dir, cancel=cancel, progress=progress)
        for name in refreshed:
            if name not in outputs:
                outputs.append(name)
        preview_paths = [str(job.output_dir / o) for o in outputs
                         if o.endswith((".svg", ".html", ".png"))]
        try:
            critique = critic.critique(desc, preview_paths, reference_png=reference_png,
                                       cancel=cancel)
        except CriticNotConfigured:
            break
    return critique, rounds


def _run_physics_stage(desc: dict, job: Job, outputs: list[str]) -> dict | None:
    """The P2-14 physics stage, shared by the first check pass and
    the vision-loop re-check: compute part masses from the built
    meshes, inject the GLB extras, file the physics report. Adds
    the report's file name to `outputs` when it lands. Returns the
    report dict, or None when no part carries a physics block (or
    no GLB was produced to carry one)."""
    if not any(o.endswith(".glb") for o in outputs):
        return None
    from . import physics as physics_mod
    from .blender_export import _slug

    report = physics_mod.run_physics_stage(desc, job.output_dir)
    if report is None:
        return None
    name = f"{_slug(desc['name'])}.physics.json"
    if name not in outputs:
        outputs.append(name)
    job.log("physics_stage",
            total_mass_kg=report["assembly"].get("total_mass_kg"),
            parts=len(report["parts"]),
            no_physics=len(report["no_physics"]))
    return report


def material_report(desc: dict) -> dict:
    """The per-part material lines for a build report (v1.11, M2):
    {part_id: {breadcrumb, nodes, tier, displacement}} for every
    part with an object material. Empty when the description has
    none. The node counts are predicted at the build's tier (v1.13,
    M13), read from the description's resolved "render" block."""
    from . import materials as materials_mod

    tier = str((desc.get("render") or {}).get("tier", "balanced"))
    if tier not in materials_mod.TIERS:
        tier = materials_mod.DEFAULT_TIER
    out = {}
    for part in desc.get("parts", []):
        material = part.get("material")
        if isinstance(material, dict):
            out[part["id"]] = {
                "breadcrumb": materials_mod.breadcrumb(material),
                "nodes": materials_mod.node_count(material, tier),
                "tier": tier,
                "displacement": bool(material.get("displacement", False)),
            }
    return out


def check_displacement_gate(desc: dict, free_mb: int | None = None) -> tuple[list[str], str | None]:
    """The displacement CPU gate (v1.13, M14): true displacement
    subdivides parts 16x, so it needs RAM headroom above the
    governor's floor. When free RAM is below floor + margin and any
    part has displacement on, the flag is stripped from the
    IN-MEMORY description (the file keeps the user's setting) and
    the build proceeds with bump instead. Returns (stripped part
    ids, note) - the note is None when nothing was stripped.
    `free_mb` is a test seam; when omitted the machine is read."""
    from . import materials as materials_mod

    displaced = [p["id"] for p in desc.get("parts", [])
                 if isinstance(p.get("material"), dict)
                 and p["material"].get("displacement")]
    if not displaced:
        return [], None
    if free_mb is None:
        free_mb = governor.free_ram_mb()
    floor = governor.adaptive_min_free_mb()
    needed = floor + materials_mod.DISPLACEMENT_RAM_MARGIN_MB
    if free_mb >= needed:
        return [], None
    for part in desc.get("parts", []):
        material = part.get("material")
        if isinstance(material, dict) and material.get("displacement"):
            material["displacement"] = False
    note = ("True displacement was turned off for this build: only "
            f"{free_mb} MB of RAM was free, and displacement needs "
            f"{needed} MB free to run safely. The parts were built "
            "with bump instead, and the setting is still on in the "
            "description - build again when more memory is free.")
    return displaced, note


def build_job(job: Job, workspace: Path, seats_path=None,
              cancel=None, progress=None) -> dict:
    """Run one approved job through the loop.

    `cancel`, when given, is a threading.Event checked between
    exporters and before the critic pass; a set event raises
    governor.Cancelled and the job goes back to `approved` (the
    description is still approved - the build just did not finish).
    The exporters get the same event, so a set event also kills the
    Blender process at once (v1.9, N8) instead of waiting for it.
    `progress`, when given, is called with (stage, detail) as the
    build moves through export, check, and critic, and with
    (stage, detail, fraction) - fraction relative to the stage, 0.0
    to 1.0 - as Blender's output streams in (v1.9, N9).
    """
    job.require_approved()  # the Plan Gate - nothing builds unapproved
    desc = job.load_description()
    if desc.get("kind") == "scene" and desc.get("statue_stages") is True:
        # A statue job has five judged gates. The ordinary one-shot
        # build would skip every verdict, so refuse without failing
        # the approved job.
        message = ("This job uses statue stages. Open Statue Stages "
                   "and build the open stage there.")
        return {"ok": False, "stage": "statue_stages",
                "problems": [message]}
    from . import applog

    applog.get_logger().info("build started: %s", job.dir.name)

    # Render settings (T25): the job's own block wins, then the
    # workspace defaults, then the code defaults. Stamped onto the
    # in-memory description only - the file keeps the user's own
    # partial block, and the resolved values ride into the build
    # report so the user can see what was actually used.
    from . import settings as settings_mod
    render = settings_mod.resolve_render_settings(workspace, desc)
    desc["render"] = render

    budget_problems = governor.check_budget(desc)
    if budget_problems:
        job.fail("budget: " + "; ".join(budget_problems))
        applog.get_logger().info("build refused (budget): %s", job.dir.name)
        return {"ok": False, "stage": "budget", "problems": budget_problems}

    # Displacement CPU gate (v1.13, M14): after the budget gate (which
    # counts displaced geometry), before the lock. A stripped build
    # is logged on the job so the note survives even if the build
    # later fails, and recorded in the build report's notes.
    notes: list[str] = []
    stripped, disp_note = check_displacement_gate(desc)
    if disp_note is not None:
        job.log("displacement_skipped", parts=stripped, note=disp_note)
        applog.get_logger().info("displacement skipped for %s: %s",
                                 job.dir.name, ", ".join(stripped))
        notes.append(disp_note)

    # A kind with no exporters (project - no studio yet; character got
    # its studio in v1.7) used to "build successfully" with zero
    # outputs. Fail loudly instead, before the lock is even taken.
    kind_exporters = exporters.DEFAULT_EXPORTERS.get(desc["kind"], ())
    if not kind_exporters:
        reason = (f"no exporter for kind {desc['kind']!r} yet - "
                  "nothing was built, so there is nothing to check")
        job.fail(reason)
        applog.get_logger().info("build refused (no exporter): %s", job.dir.name)
        return {"ok": False, "stage": "exporters", "problems": [reason]}

    lock = governor.HeavyJobLock(workspace / ".heavy.lock")
    job.transition("building")
    outputs: list[str] = []
    used_recipes: list[str] = []
    try:
        with lock:
            for name in kind_exporters:
                if cancel is not None and cancel.is_set():
                    raise governor.Cancelled("build cancelled")
                if progress is not None:
                    progress("export", f"running the {name} exporter", 0.0)
                fn = exporters.EXPORTERS[name]
                outputs.extend(fn(desc, job.output_dir, cancel=cancel, progress=progress))
                job.log("export", exporter=name)
                # The RAM floor is checked at acquire time; re-check
                # between exporters so a build that grows past it is
                # stopped rather than allowed to thrash the machine.
                lock.recheck()
            used_recipes = sorted({p["type"] for p in desc["parts"]})
    except governor.Cancelled:
        # The user stopped the run - like a governor refusal, the job
        # stays approved and can be built again when wanted.
        job.log("cancelled")
        job.transition("approved")
        raise
    except governor.GovernorError as exc:
        # A governor REFUSAL is not a build failure - nothing ran (or
        # nothing finished), so the job stays approved and can be
        # retried when the machine is free. (Marking it failed here
        # used to strand approved jobs in a dead state no approval
        # could rescue.)
        job.log("governor_refused", reason=str(exc))
        job.transition("approved")
        return {"ok": False, "stage": "governor", "problems": [str(exc)]}
    except Exception as exc:  # exporter blew up - record it, don't hide it
        job.fail(f"export: {type(exc).__name__}: {exc}")
        applog.get_logger().error("build failed (export): %s: %s",
                                  job.dir.name, exc)
        return {"ok": False, "stage": "export", "problems": [str(exc)]}

    if cancel is not None and cancel.is_set():
        job.log("cancelled")
        job.transition("approved")
        raise governor.Cancelled("build cancelled")

    job.transition("checking")
    if progress is not None:
        progress("check", "running the machine checks")
    try:
        report_checks = checks_mod.run_machine_checks(desc, job.output_dir, outputs)

        # Physics stage (P2-14): parts with physics blocks get their
        # mass/CG computed from the built meshes, written into the
        # GLB as node extras, and reported - before the gate, which
        # verifies the extras landed. Runs whenever a GLB landed and
        # any part carries a block; None when none do.
        physics_report = _run_physics_stage(desc, job, outputs)

        gate = None
        if desc.get("game_ready") and any(o.endswith(".glb") for o in outputs):
            from . import gameready
            gate = gameready.run_gate(desc, job.output_dir, outputs)
            job.log("game_ready_gate", ok=gate["ok"], total_tris=gate.get("total_tris"))

        seats = load_seats(seats_path)
        preview_paths = [str(job.output_dir / o) for o in outputs
                         if o.endswith((".svg", ".html", ".png"))]
        if progress is not None:
            progress("critic", "the critic is looking at the renders")
        critique, vision_rounds = _run_critic(job, desc, outputs, seats, preview_paths,
                                              workspace=workspace,
                                              cancel=cancel, progress=progress)
    except (governor.Cancelled, SeatCancelled):
        # Cancelled mid-check or mid-critic: the job goes back to
        # approved, like a cancelled export - never stranded in
        # "checking" with no way back. A SeatCancelled from the vision
        # call is a cancellation too (v1.10, N50).
        job.log("cancelled")
        job.transition("approved")
        raise
    if vision_rounds:
        # patches changed the description -> facts must be re-checked
        report_checks = checks_mod.run_machine_checks(desc, job.output_dir, outputs)
        physics_report = _run_physics_stage(desc, job, outputs)
        if desc.get("game_ready") and any(o.endswith(".glb") for o in outputs):
            from . import gameready
            gate = gameready.run_gate(desc, job.output_dir, outputs)
    if vision_rounds and stripped:
        # The vision patch loop dumps the in-memory description to
        # the file - and the in-memory copy had displacement stripped
        # by the CPU gate. The strip is a build-time decision, not a
        # settings change: restore the user's setting in the file.
        saved = job.load_description()
        for part in saved.get("parts", []):
            if part.get("id") in stripped \
                    and isinstance(part.get("material"), dict):
                part["material"]["displacement"] = True
        desc_mod.dump(saved, job.desc_path)
    overall_ok = report_checks["ok"] and (gate is None or gate["ok"])
    report = {
        "ok": overall_ok,
        "outputs": outputs,
        "recipes": used_recipes,
        "render": render,
        "machine_checks": report_checks,
        "critique": critique,
    }
    if notes:
        report["notes"] = notes
    materials = material_report(desc)
    if materials:
        report["materials"] = materials
    if physics_report is not None:
        report["physics"] = physics_report
    if gate is not None:
        report["game_ready"] = gate
    if vision_rounds:
        report["vision_loop"] = vision_rounds
    job.log("checked", ok=overall_ok)
    applog.get_logger().info("build %s: %s",
                             "passed" if overall_ok else "failed", job.dir.name)
    if overall_ok:
        job.transition("awaiting_review")
    elif not report_checks["ok"]:
        job.fail("machine checks failed")
    else:
        job.fail("game-ready gate failed")
    return report
