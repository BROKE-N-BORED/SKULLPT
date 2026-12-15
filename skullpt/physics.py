"""Parts as physical objects (P2-14) - mass from the assembled mesh.

Joshua's build philosophy (2026-11-30): a car is built 1:1 like a
real car - every piece modelled with its correct shape AND its real
physical properties (material, density, mass), then ASSEMBLED; the
car's mass, centre of gravity and inertia should be read off the
assembly. Until this module, a SKULLPT part's `material` was purely
visual (colour/roughness) and no part anywhere had a mass.

A part may now carry an optional `physics` block:

    "physics": {
      "material_class": "steel",          # a key of DENSITIES_KG_M3
      "density_kg_m3": 7850,              # optional override
      "mass_kg": 12.5,                    # optional hard override
      "form": "solid" | "shell",          # default "solid"
      "wall_mm": 1.0,                     # shells only, required there
      "mount": {"parent": "body_main",    # another WRITTEN part id
                "at": [x, y, z]},         # scene cm attach point
      "role": "wheel",                    # optional free-form tag
      "damage": {...},                    # optional declared data
      "aging": {...}                      # optional declared data
    }

Two optional declared-data sub-blocks ride along untouched:
`damage` (how the part behaves when the car gets hurt - crush
class, physical gauge, strength class, failure mode, repair
class) and `aging` (how it weathers - corrosion exposure,
fatigue class, service notes). SKULLPT does not compute anything
from them; validation only insists they are objects, and the
computed record carries them verbatim into the GLB extras and
the .physics.json report, so a consumer (the game) can read a
part's damage/aging behaviour without SKULLPT. What goes inside
them is the description author's engineering data - authored,
never measured - and a job's notes should say so.

Mass comes from the BUILT mesh, measured by the Blender exporter
into the stats file (volume, surface area, centroid per part):

  - solid:  mass = mesh volume x density
  - shell:  mass = surface area x wall thickness x density, so a
            body panel is a skin, never a solid steel ingot
  - mass_kg override wins outright (for parts whose modelled shape
    is a crude stand-in for the real thing - a seat, a radiator).

The physics stage (run by the builder after the exporters, next to
the game-ready gate) computes every expanded part's record, writes
it into the main GLB as node extras - `extras.physics` - so any
consumer can read mass/centroid/material without SKULLPT, and
writes a `<slug>.physics.json` report next to the GLB: per-part
records, the list of parts with NO physics data, and the assembly
totals (total mass, CG, per-axle split from the parts roled
"wheel"). Centroids are in SKULLPT scene metres (the frame the
description is written in: x along the build, y across, z up);
SKULLPT GLBs bake world coordinates into the geometry with nodes
at the origin, so the centroid is unambiguous in that frame.

Mounts are validated on the WRITTEN parts (existence + cycles) by
description.validate. Repeat/mirror copies inherit the block; when
a copy's declared parent has a copy of its own with the same
expansion suffix (`_2`, `_mirrored`), the resolved parent is that
copy - see resolve_mounts. The `at` point is carried as written
(it is the base part's attach point; mirroring it is a consumer's
geometry job, and mass/CG never read it).
"""
from __future__ import annotations

import json
import struct
from pathlib import Path

from .expand import expand_parts

# Material-class densities, kg/m^3. The car classes come from the
# chief-designer review (section 7.2.1); the rest are standard
# handbook values for the materials a build plausibly names.
DENSITIES_KG_M3 = {
    "steel": 7850.0,
    "cast_iron": 7200.0,
    "aluminium": 2700.0,
    "magnesium": 1740.0,
    "copper": 8960.0,
    "glass": 2500.0,
    "carbon_fibre": 1600.0,
    "fibreglass": 1900.0,
    "rubber": 1150.0,
    "plastic": 1050.0,
    "leather": 900.0,
    "interior_trim": 350.0,   # seats/dash/console: foam+frame+cover mix
    "wood": 700.0,
    "fuel": 740.0,
    "oil": 880.0,
    "coolant": 1070.0,
}

FORMS = ("solid", "shell")


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_physics_block(phys, where: str) -> list[str]:
    """Problems with ONE part's physics block (the per-part half of
    validation; mount-parent existence and cycles need the whole
    part set and live in validate_mounts)."""
    problems: list[str] = []
    if not isinstance(phys, dict):
        return [f"{where}.physics must be an object"]
    cls = phys.get("material_class")
    if cls is not None and cls not in DENSITIES_KG_M3:
        problems.append(
            f"{where}.physics.material_class must be one of "
            f"{tuple(DENSITIES_KG_M3)}, got {cls!r}")
    density = phys.get("density_kg_m3")
    if density is not None and (not _is_num(density) or density <= 0):
        problems.append(
            f"{where}.physics.density_kg_m3 must be a positive number")
    mass = phys.get("mass_kg")
    if mass is not None and (not _is_num(mass) or mass < 0):
        problems.append(
            f"{where}.physics.mass_kg must be a non-negative number")
    if cls is None and density is None and mass is None:
        problems.append(
            f"{where}.physics needs a material_class (or a "
            "density_kg_m3 / mass_kg override) - without one there "
            "is no density to compute mass from")
    form = phys.get("form", "solid")
    if form not in FORMS:
        problems.append(
            f"{where}.physics.form must be one of {FORMS}, got {form!r}")
    wall = phys.get("wall_mm")
    if wall is not None and (not _is_num(wall) or wall <= 0):
        problems.append(
            f"{where}.physics.wall_mm must be a positive number, "
            f"got {wall!r}")
    if form == "shell" and wall is None:
        problems.append(
            f"{where}.physics is a shell but has no wall_mm - a "
            "shell's mass is its surface area times its wall")
    if form == "solid" and wall is not None:
        problems.append(
            f"{where}.physics.wall_mm only applies to shell parts - "
            "a solid part's mass comes from its mesh volume")
    mount = phys.get("mount")
    if mount is not None:
        if not isinstance(mount, dict):
            problems.append(f"{where}.physics.mount must be an object")
        else:
            parent = mount.get("parent")
            if not isinstance(parent, str) or not parent.strip():
                problems.append(
                    f"{where}.physics.mount.parent must be the id "
                    "of the part this one mounts on")
            at = mount.get("at")
            if at is not None and not (
                    isinstance(at, list) and len(at) == 3
                    and all(_is_num(v) for v in at)):
                problems.append(
                    f"{where}.physics.mount.at must be [x, y, z] "
                    "numbers (the scene-cm attach point)")
    role = phys.get("role")
    if role is not None and not isinstance(role, str):
        problems.append(f"{where}.physics.role must be a string")
    for key in ("damage", "aging"):
        block = phys.get(key)
        if block is not None and not isinstance(block, dict):
            problems.append(
                f"{where}.physics.{key} must be an object "
                "(declared damage/aging data, carried verbatim)")
    return problems


def validate_mounts(parts: list[dict]) -> list[str]:
    """The whole-set half of physics validation: every mount parent
    is a written part id, and the mount graph has no cycles (a part
    cannot hold itself up, directly or through a chain)."""
    problems: list[str] = []
    ids = {p.get("id") for p in parts if isinstance(p, dict)}
    parents: dict[str, str] = {}
    for i, part in enumerate(parts):
        if not isinstance(part, dict):
            continue
        phys = part.get("physics")
        if not isinstance(phys, dict):
            continue
        mount = phys.get("mount")
        if not isinstance(mount, dict):
            continue
        parent = mount.get("parent")
        if not isinstance(parent, str):
            continue  # validate_physics_block already said so
        pid = part.get("id")
        if parent not in ids:
            problems.append(
                f"parts[{i}] ({pid!r}) physics.mount.parent "
                f"{parent!r} is not a part in this description")
        elif parent == pid:
            problems.append(
                f"parts[{i}] ({pid!r}) physics.mount mounts the "
                "part on itself - a mount cycle of one")
        else:
            parents[pid] = parent
    # Cycle walk: follow each chain; meeting a node twice in one
    # chain is a cycle. Chains that run into a missing parent were
    # already reported above and simply end.
    for start in parents:
        seen: set[str] = set()
        node = start
        while node in parents:
            if node in seen:
                problems.append(
                    f"physics.mount cycle: {' -> '.join([*seen, node])} "
                    "- parts cannot hold each other up in a loop")
                break
            seen.add(node)
            node = parents[node]
    return problems


def density_of(phys: dict) -> float | None:
    """The density a physics block resolves to: explicit override,
    else the material class table, else None (mass override only)."""
    if _is_num(phys.get("density_kg_m3")):
        return float(phys["density_kg_m3"])
    cls = phys.get("material_class")
    if cls in DENSITIES_KG_M3:
        return DENSITIES_KG_M3[cls]
    return None


def compute_part_physics(phys: dict, geom: dict) -> dict:
    """One expanded part's physical record from its block and its
    measured mesh geometry ({volume_m3, area_m2, centroid_m} from
    the exporter's stats)."""
    density = density_of(phys)
    form = phys.get("form", "solid")
    volume = float(geom.get("volume_m3", 0.0))
    area = float(geom.get("area_m2", 0.0))
    record = {
        "material_class": phys.get("material_class"),
        "density_kg_m3": density,
        "form": form,
        "mesh_volume_m3": round(volume, 6),
        "surface_area_m2": round(area, 6),
        "centroid_m": [round(float(v), 4) for v in geom.get("centroid_m", [0, 0, 0])],
    }
    if phys.get("wall_mm") is not None:
        record["wall_mm"] = phys["wall_mm"]
    if _is_num(phys.get("mass_kg")):
        record["mass_kg"] = round(float(phys["mass_kg"]), 4)
        record["mass_method"] = "override"
        record["effective_volume_m3"] = (
            round(record["mass_kg"] / density, 6) if density else None)
    elif form == "shell":
        eff = area * float(phys["wall_mm"]) / 1000.0
        record["effective_volume_m3"] = round(eff, 6)
        record["mass_kg"] = round(eff * density, 4) if density else None
        record["mass_method"] = "shell"
    else:
        record["effective_volume_m3"] = round(volume, 6)
        record["mass_kg"] = round(volume * density, 4) if density else None
        record["mass_method"] = "solid"
    if phys.get("role") is not None:
        record["role"] = phys["role"]
    for key in ("damage", "aging"):
        if isinstance(phys.get(key), dict):
            record[key] = phys[key]
    return record


def _copy_suffix(expanded_id: str, written_ids: set[str]) -> str:
    """The expansion suffix an expanded id carries relative to its
    written part ('_mirrored', '_2', '_2_mirrored'), or '' for the
    base part itself. The written id is the longest written id the
    expanded id starts with - expansion only ever appends."""
    if expanded_id in written_ids:
        return ""
    base = ""
    for wid in written_ids:
        if expanded_id.startswith(wid + "_") and len(wid) > len(base):
            base = wid
    return expanded_id[len(base):] if base else ""


def resolve_mounts(expanded_parts: list[dict],
                   written_ids: set[str]) -> dict[str, dict]:
    """{expanded_id: mount} with each mount's parent resolved to the
    expanded part it actually attaches to: a repeat/mirror copy
    mounts on the corresponding copy of its parent when that copy
    exists (a mirrored wheel hangs on the mirrored hub), else on
    the named parent itself."""
    ids = {p["id"] for p in expanded_parts}
    out: dict[str, dict] = {}
    for part in expanded_parts:
        phys = part.get("physics")
        if not isinstance(phys, dict) or not isinstance(phys.get("mount"), dict):
            continue
        mount = phys["mount"]
        parent = mount.get("parent")
        suffix = _copy_suffix(part["id"], written_ids)
        resolved = parent
        if suffix and f"{parent}{suffix}" in ids:
            resolved = f"{parent}{suffix}"
        entry = {"parent": resolved}
        if mount.get("at") is not None:
            entry["at"] = mount["at"]
        if resolved != parent:
            entry["declared_parent"] = parent
        out[part["id"]] = entry
    return out


def compute_physics(desc: dict, stats: dict) -> dict:
    """All physical records for a built description.

    `stats` is the exporter's stats dict ({parts: {object_name:
    {tris, uv, volume_m3, area_m2, centroid_m}}}). Returns
    {parts: {expanded_id: record}, no_physics: [expanded_id...],
     missing_geometry: [expanded_id...]} - a part with a physics
    block but no measured geometry is listed, never silently
    dropped, and gets no record."""
    expanded = expand_parts(desc)
    written_ids = {p["id"] for p in desc.get("parts", [])
                   if isinstance(p, dict) and p.get("id")}
    mounts = resolve_mounts(expanded, written_ids)
    measured = (stats or {}).get("parts", {})
    parts: dict[str, dict] = {}
    no_physics: list[str] = []
    missing_geometry: list[str] = []
    for part in expanded:
        pid = part["id"]
        phys = part.get("physics")
        if not isinstance(phys, dict):
            no_physics.append(pid)
            continue
        geom = measured.get(pid)
        if geom is None or "volume_m3" not in geom:
            missing_geometry.append(pid)
            continue
        record = compute_part_physics(phys, geom)
        if pid in mounts:
            record["mount"] = mounts[pid]
        parts[pid] = record
    return {"parts": parts, "no_physics": no_physics,
            "missing_geometry": missing_geometry}


def assembly_report(computed: dict) -> dict:
    """Assembly totals from the computed records: total mass, the
    mass-weighted centre of gravity (scene metres), and the
    per-axle split. Axles come from the parts roled 'wheel': the
    front axle line is the mean x of the wheel centroids ahead of
    the CG, the rear line the mean behind it, and the front mass
    fraction is where the CG falls between the two lines - the
    standard static axle-load split."""
    parts = computed["parts"]
    total = sum(r["mass_kg"] for r in parts.values() if r["mass_kg"])
    report: dict = {
        "total_mass_kg": round(total, 2),
        "parts_with_physics": len(parts),
        "parts_without_physics": len(computed["no_physics"]),
    }
    if total <= 0:
        report["cg_m"] = None
        return report
    cg = [sum(r["mass_kg"] * r["centroid_m"][i] for r in parts.values()
              if r["mass_kg"]) / total for i in range(3)]
    report["cg_m"] = [round(v, 4) for v in cg]
    report["cg_height_m"] = round(cg[2], 4)
    wheels = [r for r in parts.values() if r.get("role") == "wheel"]
    if len(wheels) >= 2:
        xs = sorted(r["centroid_m"][0] for r in wheels)
        front = [x for x in xs if x > cg[0]]
        rear = [x for x in xs if x <= cg[0]]
        if front and rear:
            x_front = sum(front) / len(front)
            x_rear = sum(rear) / len(rear)
            if abs(x_front - x_rear) > 1e-6:
                frac_front = (cg[0] - x_rear) / (x_front - x_rear)
                report["axles"] = {
                    "front_x_m": round(x_front, 4),
                    "rear_x_m": round(x_rear, 4),
                    "wheelbase_m": round(abs(x_front - x_rear), 4),
                    "front_mass_fraction": round(frac_front, 4),
                    "rear_mass_fraction": round(1.0 - frac_front, 4),
                    "front_mass_kg": round(total * frac_front, 2),
                    "rear_mass_kg": round(total * (1.0 - frac_front), 2),
                }
    return report


# ------------------------------------------------------------ GLB extras

def _read_glb_json(data: bytes) -> tuple[dict, bytes]:
    """(json, binary chunk) of a GLB byte string."""
    if data[:4] != b"glTF":
        raise ValueError("not a GLB file (bad magic)")
    json_len = struct.unpack("<I", data[12:16])[0]
    doc = json.loads(data[20:20 + json_len])
    rest = data[20 + json_len:]
    bin_chunk = b""
    if len(rest) >= 8:
        bin_len = struct.unpack("<I", rest[:4])[0]
        bin_chunk = rest[8:8 + bin_len]
    return doc, bin_chunk


def _write_glb(doc: dict, bin_chunk: bytes) -> bytes:
    raw = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    raw += b" " * ((4 - len(raw) % 4) % 4)
    total = 12 + 8 + len(raw) + (8 + len(bin_chunk) if bin_chunk else 0)
    out = [b"glTF", struct.pack("<II", 2, total),
           struct.pack("<I", len(raw)), b"JSON", raw]
    if bin_chunk:
        out += [struct.pack("<I", len(bin_chunk)), b"BIN\x00", bin_chunk]
    return b"".join(out)


def read_glb_extras(path: str | Path) -> dict[str, dict]:
    """{node_name: extras} read back from a GLB - the consumer's
    view, used by the gate and the tests to prove what landed."""
    doc, _ = _read_glb_json(Path(path).read_bytes())
    return {n["name"]: n.get("extras") for n in doc.get("nodes", [])
            if n.get("name") and n.get("extras")}


def inject_glb_extras(path: str | Path, computed: dict) -> list[str]:
    """Write each computed record into its GLB node's extras as
    `extras.physics`. Returns the node names that got extras.
    Nodes are matched by name (SKULLPT names every object after
    its expanded part id)."""
    glb = Path(path)
    doc, bin_chunk = _read_glb_json(glb.read_bytes())
    landed: list[str] = []
    for node in doc.get("nodes", []):
        record = computed["parts"].get(node.get("name"))
        if record is None:
            continue
        extras = dict(node.get("extras") or {})
        extras["physics"] = record
        node["extras"] = extras
        landed.append(node["name"])
    if landed:
        glb.write_bytes(_write_glb(doc, bin_chunk))
    return landed


# ------------------------------------------------------------ the stage

def run_physics_stage(desc: dict, out_dir: str | Path) -> dict | None:
    """The build's physics stage: compute the records from the
    exporter's stats, inject them into the main GLB, and write the
    `<slug>.physics.json` report. Returns the report dict, or None
    when no part carries a physics block (nothing to compute -
    older descriptions build exactly as before)."""
    from .blender_export import _slug

    expanded = expand_parts(desc)
    if not any(isinstance(p.get("physics"), dict) for p in expanded):
        return None
    out = Path(out_dir)
    slug = _slug(desc["name"])
    stats_path = out / f"{slug}.stats.json"
    stats = None
    if stats_path.exists():
        try:
            stats = json.loads(stats_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            stats = None
    computed = compute_physics(desc, stats or {})
    report: dict = {
        "parts": computed["parts"],
        "no_physics": computed["no_physics"],
        "missing_geometry": computed["missing_geometry"],
        "assembly": assembly_report(computed),
    }
    glb_path = out / f"{slug}.glb"
    report["extras_injected"] = (
        inject_glb_extras(glb_path, computed) if glb_path.exists() else [])
    (out / f"{slug}.physics.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def summary_line(phys: dict) -> str:
    """A compact one-line rendering of a physics block for the
    plain-English description summary (the plan gate's reader
    should not have to parse a raw dict)."""
    bits = []
    cls = phys.get("material_class") or "?"
    if phys.get("mass_kg") is not None:
        bits.append(f"{phys['mass_kg']} kg (override)")
    elif phys.get("form", "solid") == "shell":
        bits.append(f"{cls} shell {phys.get('wall_mm')}mm")
    else:
        bits.append(f"{cls} solid")
    mount = phys.get("mount")
    if isinstance(mount, dict) and mount.get("parent"):
        bits.append(f"on {mount['parent']}")
    if phys.get("role"):
        bits.append(f"role {phys['role']}")
    damage = phys.get("damage")
    if isinstance(damage, dict) and damage.get("crush_class"):
        bits.append(f"crush {damage['crush_class']}")
    return "physics: " + ", ".join(bits)
