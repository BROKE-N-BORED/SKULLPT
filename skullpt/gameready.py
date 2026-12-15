"""The game-ready gate - could this asset actually go into a game?

Runs when a description sets "game_ready": true. The Blender exporter
writes a stats file (real triangle counts + UV presence, measured on the
evaluated meshes) plus LOD and collision exports; this gate judges them:

  - total triangles within the description's budget.max_tris (if set;
    max_triangles is honored as a legacy alias, like the governor)
  - every part carries a UV map
  - LOD1 + LOD2 exports landed
  - a collision export landed (UCX_ boxes, Unreal's naming convention)
  - every part id is a clean engine-safe name (lowercase, digits, _)
  - when parts carry physics blocks (P2-14): the physics stage ran,
    its extras are verified inside the GLB, and a declared
    physics_expect assembly mass is within tolerance

The gate is a report, not a vibe: each line is a fact read from the files
the build actually produced.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .blender_export import _slug
from .expand import expand_parts

NAME_OK = re.compile(r"^[a-z][a-z0-9_]*$")


def run_gate(desc: dict, out_dir: str | Path, outputs: list[str]) -> dict:
    out = Path(out_dir)
    slug = _slug(desc["name"])
    checks: list[dict] = []

    stats = None
    stats_path = out / f"{slug}.stats.json"
    if stats_path.exists():
        try:
            stats = json.loads(stats_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            stats = None
    checks.append({"check": "stats_present", "ok": stats is not None,
                   "detail": f"{slug}.stats.json readable" if stats else "no stats file from the exporter"})

    max_tris = (desc.get("budget") or {}).get("max_tris",
                                              (desc.get("budget") or {}).get("max_triangles"))
    if max_tris is not None:
        total = (stats or {}).get("total_tris")
        ok = total is not None and total <= max_tris
        checks.append({"check": "triangle_budget", "ok": ok,
                       "detail": f"{total} tris vs budget {max_tris}" if total is not None
                                 else "no triangle count to judge"})
    else:
        checks.append({"check": "triangle_budget", "ok": True,
                       "detail": "no max_tris budget set - count not judged"})

    if stats:
        no_uv = [name for name, s in stats.get("parts", {}).items() if not s.get("uv")]
        checks.append({"check": "uv_maps_present", "ok": not no_uv,
                       "detail": f"parts without UVs: {no_uv}" if no_uv else "every part has a UV map"})
    else:
        checks.append({"check": "uv_maps_present", "ok": False, "detail": "no stats to check UVs against"})

    for suffix in ("lod1", "lod2"):
        name = f"{slug}_{suffix}.glb"
        landed = (out / name).exists() and (out / name).stat().st_size > 0
        checks.append({"check": f"{suffix}_export", "ok": landed,
                       "detail": name if landed else f"{name} missing/empty"})

    collision = f"{slug}_collision.glb"
    landed = (out / collision).exists() and (out / collision).stat().st_size > 0
    checks.append({"check": "collision_export", "ok": landed,
                   "detail": collision if landed else f"{collision} missing/empty"})

    bad_names = [p["id"] for p in expand_parts(desc) if not NAME_OK.match(str(p["id"]))]
    checks.append({"check": "engine_safe_names", "ok": not bad_names,
                   "detail": f"ids that are not lowercase_engine_safe: {bad_names}" if bad_names
                             else "all part ids are engine-safe"})

    # Physical properties (P2-14): when any part carries a physics
    # block, the physics stage must have run - its report lists the
    # parts with no physics data (a coverage fact, not a failure:
    # the block is optional per part), the GLB itself is read back
    # to prove the extras landed, and a description that declares
    # physics_expect gets its assembly mass judged for real.
    physics_summary = None
    if any(isinstance(p.get("physics"), dict) for p in expand_parts(desc)):
        from . import physics as physics_mod

        stage = None
        report_path = out / f"{slug}.physics.json"
        if report_path.exists():
            try:
                stage = json.loads(report_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                stage = None
        if stage is None:
            checks.append({"check": "physics_stage", "ok": False,
                           "detail": "parts carry physics blocks but no "
                                     f"{slug}.physics.json landed - the "
                                     "physics stage did not run"})
        else:
            physics_summary = stage.get("assembly")
            no_data = stage.get("no_physics", [])
            checks.append({"check": "physics_coverage", "ok": True,
                           "detail": f"parts with no physics data: {no_data}" if no_data
                                     else "every part carries physics data"})
            landed = physics_mod.read_glb_extras(out / f"{slug}.glb") \
                if (out / f"{slug}.glb").exists() else {}
            missing_extras = [pid for pid in stage.get("parts", {})
                              if "physics" not in (landed.get(pid) or {})]
            checks.append({"check": "physics_extras", "ok": not missing_extras,
                           "detail": f"parts whose GLB node carries no physics extras: {missing_extras}"
                                     if missing_extras
                                     else "physics extras verified in the GLB"})
            expect = desc.get("physics_expect") or {}
            if expect.get("total_mass_kg"):
                total = (stage.get("assembly") or {}).get("total_mass_kg")
                tol_pct = float(expect.get("tolerance_pct", 10))
                ok = total is not None and \
                    abs(total - expect["total_mass_kg"]) <= \
                    expect["total_mass_kg"] * tol_pct / 100.0
                checks.append({"check": "assembly_mass", "ok": ok,
                               "detail": f"assembly {total} kg vs expected "
                                         f"{expect['total_mass_kg']} kg "
                                         f"+/-{tol_pct:g}%"})

    result = {"ok": all(c["ok"] for c in checks), "checks": checks,
              "total_tris": (stats or {}).get("total_tris")}
    if physics_summary is not None:
        result["physics"] = physics_summary
    return result
