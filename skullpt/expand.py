"""Repeat + mirror expansion - one written part, many placed parts.

A part may carry:
  "repeat": {"count": N, "step_cm": [dx, dy, dz]}
      -> N copies in a row; the first keeps the part's id and position,
         copies are `<id>_2` .. `<id>_N`, each offset by step * (n-1).
  "mirror": {"axis": "x"|"y", "at_cm": A}
      -> one extra copy `<id>_mirrored`, reflected across the plane
         axis = A (the part's own span is accounted for, so a part ending
         exactly at the plane mirrors flush against itself).

Expansion happens everywhere geometry is consumed (render window, Blender
exporter, game-ready gate) so what Joshua sees is what gets built. The
Description File on disk keeps the compact written form; constraints keep
referring to the written (base) part ids.
"""
from __future__ import annotations

import copy


def _offset_cutter(cutter: dict, step, k: int) -> dict:
    """A boolean cutter (v1.19, C2) rides its part's repeat: its
    scene position shifts by the same step as the part itself."""
    clone = copy.deepcopy(cutter)
    pos = clone.get("position_cm")
    if isinstance(pos, list) and len(pos) == 3:
        clone["position_cm"] = [pos[i] + step[i] * k for i in range(3)]
    return clone


def _move_sculpt(strokes, move) -> list[dict]:
    """Brush strokes ride their part: every scene point a stroke
    names moves with the copy, or a repeat would sculpt the air
    where the first part stands."""
    out = []
    for stroke in strokes:
        clone = copy.deepcopy(stroke)
        for key in ("at_cm", "from_cm", "to_cm"):
            pos = clone.get(key)
            if isinstance(pos, list) and len(pos) == 3:
                clone[key] = move(list(pos))
        out.append(clone)
    return out


def _repeat_copies(part: dict) -> list[dict]:
    repeat = part.get("repeat")
    base = {k: v for k, v in part.items() if k != "repeat"}
    if not isinstance(repeat, dict):
        return [base]
    count = int(repeat.get("count", 1))
    step = repeat.get("step_cm", [0, 0, 0])
    out = [base]
    for n in range(2, count + 1):
        clone = copy.deepcopy(base)
        clone["id"] = f"{part['id']}_{n}"
        pos = clone.get("position_cm")
        if isinstance(pos, list) and len(pos) == 3:
            clone["position_cm"] = [pos[i] + step[i] * (n - 1) for i in range(3)]
        path = clone.get("path_cm")
        if isinstance(path, list):
            clone["path_cm"] = [[pt[i] + step[i] * (n - 1) for i in range(3)] for pt in path]
        cuts = clone.get("subtract")
        if isinstance(cuts, list):
            clone["subtract"] = [_offset_cutter(c, step, n - 1) for c in cuts]
        if isinstance(clone.get("sculpt"), list):
            clone["sculpt"] = _move_sculpt(
                clone["sculpt"],
                lambda pos: [pos[i] + step[i] * (n - 1) for i in range(3)])
        out.append(clone)
    return out


def _mirror_cutter(cutter: dict, axis: int, at: float) -> dict:
    """Mirror one boolean cutter across the plane axis = at (C2).
    Box and profile cutters sit by their min corner, so their span
    on the axis counts (the same rule as parts); cylinder cutters
    sit by their centre, so the centre simply reflects. A profile
    cutter mirrored on x also flips its own silhouette."""
    clone = copy.deepcopy(cutter)
    pos = clone.get("position_cm")
    if not (isinstance(pos, list) and len(pos) == 3):
        return clone
    cshape = clone.get("shape")
    if cshape == "cylinder":
        new_pos = list(pos)
        new_pos[axis] = 2 * at - float(pos[axis])
        clone["position_cm"] = new_pos
        return clone
    if cshape == "profile":
        if axis == 0:
            profile = clone.get("profile_cm") or []
            xs = [float(pt[0]) for pt in profile]
            span = (max(xs) - min(xs)) if xs else 0.0
            new_pos = list(pos)
            new_pos[0] = 2 * at - (float(pos[0]) + span)
            clone["position_cm"] = new_pos
            if xs:
                lo, hi = min(xs), max(xs)
                clone["profile_cm"] = [[lo + hi - float(pt[0]), pt[1]]
                                       for pt in profile]
        else:
            width = float(clone.get("width_cm", 0) or 0)
            new_pos = list(pos)
            new_pos[1] = 2 * at - (float(pos[1]) + width)
            clone["position_cm"] = new_pos
        return clone
    # box cutter (and anything else): min corner + size span
    size = clone.get("size_cm")
    span = float(size[axis]) if isinstance(size, list) and len(size) == 3 else 0.0
    new_pos = list(pos)
    new_pos[axis] = 2 * at - (float(pos[axis]) + span)
    clone["position_cm"] = new_pos
    return clone


def _mirror_copy(part: dict) -> dict | None:
    mirror = part.get("mirror")
    if not isinstance(mirror, dict):
        return None
    axis = 0 if mirror.get("axis") == "x" else 1
    at = float(mirror.get("at_cm", 0))
    clone = copy.deepcopy({k: v for k, v in part.items() if k != "mirror"})
    clone["id"] = f"{part['id']}_mirrored"
    pos = clone.get("position_cm")
    size = clone.get("size_cm")
    if isinstance(pos, list) and len(pos) == 3:
        span = float(size[axis]) if isinstance(size, list) and len(size) == 3 else 0.0
        new_pos = list(pos)
        new_pos[axis] = 2 * at - (float(pos[axis]) + span)
        clone["position_cm"] = new_pos
    path = clone.get("path_cm")
    if isinstance(path, list):
        clone["path_cm"] = [
            [2 * at - pt[axis] if i == axis else pt[i] for i in range(3)] for pt in path]
    profile = clone.get("profile_cm")
    if clone.get("shape") == "extrude" and isinstance(profile, list) \
            and isinstance(size, list) and len(size) == 3:
        # profile points are relative to the part's min corner; mirroring
        # flips them inside the part's own span so the shape mirrors too
        span = float(size[axis])
        clone["profile_cm"] = [
            [span - pt[axis] if i == axis else pt[i] for i in range(2)] for pt in profile]
    if clone.get("shape") == "profile" and isinstance(profile, list):
        # Side-profile parts (v1.19, C1): the silhouette lives in the
        # x/z plane and the sweep runs along y, so a y mirror leaves
        # the profile alone (the position reflection above already
        # moved the part); an x mirror flips the silhouette inside
        # its own x span.
        if axis == 0 and isinstance(size, list) and len(size) == 3:
            span = float(size[0])
            clone["profile_cm"] = [[span - float(pt[0]), pt[1]] for pt in profile]
    if clone.get("shape") == "wedge" and axis == 0:
        # A wedge (C4) mirrored front-to-back swaps its high edge.
        clone["flip_x"] = not clone.get("flip_x", False)
    if clone.get("shape") == "shard":
        lean = clone.get("lean_cm")
        if isinstance(lean, list) and len(lean) == 2:
            lean = list(lean)
            lean[axis] = -float(lean[axis])
            clone["lean_cm"] = lean
        if clone.get("twist_deg") is not None:
            clone["twist_deg"] = -float(clone["twist_deg"])
    if clone.get("shape") == "swirl":
        clone["clockwise"] = not clone.get("clockwise", False)
    cuts = clone.get("subtract")
    if isinstance(cuts, list):
        clone["subtract"] = [_mirror_cutter(c, axis, at) for c in cuts]
    if isinstance(clone.get("sculpt"), list):
        def _reflect(pos):
            pos[axis] = 2 * at - float(pos[axis])
            return pos
        clone["sculpt"] = _move_sculpt(clone["sculpt"], _reflect)
    return clone


def expand_part(part: dict) -> list[dict]:
    """All concrete parts one written part produces (repeat, then mirror)."""
    out: list[dict] = []
    for clone in _repeat_copies(part):
        plain = {k: v for k, v in clone.items() if k != "mirror"}
        out.append(plain)
        mirrored = _mirror_copy(clone)
        if mirrored is not None:
            out.append(mirrored)
    return out


def expand_parts(desc: dict) -> list[dict]:
    out: list[dict] = []
    for part in desc.get("parts", []):
        out.extend(expand_part(part))
    return out


def expanded(desc: dict) -> dict:
    """A copy of the description with parts replaced by their expansion."""
    clone = copy.deepcopy(desc)
    clone["parts"] = expand_parts(desc)
    return clone
