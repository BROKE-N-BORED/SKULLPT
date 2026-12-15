"""Real clay tools for Description File parts.

A part may carry ``sculpt``: a list of brush strokes in scene
centimetres. Pull and push move the surface out or in along its
normals, carve cuts a broader bowl, crease presses a narrow line,
smooth relaxes vertices toward their neighbours, and detail adds
deterministic surface displacement. Every stroke is measured
against the same subdivided clay mesh and the deltas are summed in
description order, which is what lets duplicate sculpt workers take
different places of one body at the same time without two processes
ever writing one mesh: each worker writes only its own delta file,
and one merge worker applies them deterministically.

This module is the one implementation. The Blender script embeds
these same functions, so a sequential build, a swarm worker, and
the tests all move vertices by the same maths.
"""
from __future__ import annotations

import inspect
import math

TOOLS = ("pull", "push", "carve", "crease", "smooth", "detail")
DEFAULT_RESOLUTION = 3


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_vec3(value) -> bool:
    return (isinstance(value, list) and len(value) == 3
            and all(_is_number(v) for v in value))


def validate_sculpt(part: dict, where: str) -> list[str]:
    """Problems with one part's sculpt strokes, in plain words."""
    problems = []
    resolution = part.get("sculpt_resolution")
    if resolution is not None and (
            not isinstance(resolution, int)
            or isinstance(resolution, bool)
            or not 0 <= resolution <= 4):
        problems.append(
            f"{where} sculpt_resolution must be a whole number from 0 to 4")
    strokes = part.get("sculpt")
    if strokes is None:
        return problems
    if not isinstance(strokes, list):
        return problems + [f"{where} sculpt must be a list of brush strokes"]
    for i, stroke in enumerate(strokes):
        at = f"{where} sculpt[{i}]"
        if not isinstance(stroke, dict):
            problems.append(f"{at} must be an object")
            continue
        tool = stroke.get("tool")
        if tool not in TOOLS:
            problems.append(f"{at} tool must be one of {TOOLS}, got {tool!r}")
            continue
        if tool == "crease":
            for key in ("from_cm", "to_cm"):
                if not _is_vec3(stroke.get(key)):
                    problems.append(f"{at} {key} must be [x, y, z] numbers")
        elif not _is_vec3(stroke.get("at_cm")):
            problems.append(f"{at} at_cm must be [x, y, z] numbers")
        radius = stroke.get("radius_cm")
        if not _is_number(radius) or radius <= 0:
            problems.append(f"{at} radius_cm must be a positive number")
        if tool == "smooth":
            amount = stroke.get("amount", 0.5)
            if not _is_number(amount) or not 0 < amount <= 1:
                problems.append(f"{at} amount must be above 0 and at most 1")
        else:
            strength = stroke.get("strength_cm")
            if not _is_number(strength) or strength <= 0:
                problems.append(
                    f"{at} strength_cm must be a positive number")
        scale = stroke.get("scale_cm")
        if scale is not None and (not _is_number(scale) or scale <= 0):
            problems.append(f"{at} scale_cm must be a positive number")
    return problems


def stroke_center_cm(stroke: dict) -> list[float]:
    if stroke.get("tool") == "crease":
        a, b = stroke["from_cm"], stroke["to_cm"]
        return [(float(a[i]) + float(b[i])) / 2 for i in range(3)]
    return [float(v) for v in stroke["at_cm"]]


def _distance(a, b):
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))


def _segment_distance(point, a, b):
    ab = [b[i] - a[i] for i in range(3)]
    length2 = sum(v * v for v in ab)
    if length2 <= 0:
        return _distance(point, a)
    t = sum((point[i] - a[i]) * ab[i] for i in range(3)) / length2
    t = max(0.0, min(1.0, t))
    return _distance(point, [a[i] + ab[i] * t for i in range(3)])


def _falloff(tool, distance, radius):
    if distance >= radius:
        return 0.0
    t = 1.0 - distance / radius
    if tool == "carve":
        return math.sqrt(t)          # broad bowl, steep rim
    if tool == "crease":
        return t ** 3                # narrow pressed line
    return t * t * (3.0 - 2.0 * t)   # soft clay brush


def _detail_noise(point_cm, scale_cm):
    # Deterministic surface grain: the same clay always gets the
    # same detail, on any PC, with no random seed to lose.
    x, y, z = (v / scale_cm for v in point_cm)
    return (math.sin(x * 2.1 + math.sin(y * 1.7) * 1.3)
            + math.sin(y * 2.7 + math.sin(z * 1.9) * 1.1)
            + math.sin(z * 2.3 + math.sin(x * 1.3) * 1.5)) / 3.0


def sculpt_delta(vertices, normals, neighbours, stroke):
    """Vertex deltas for one stroke.

    Vertices and deltas are world metres, as Blender holds them;
    the stroke itself is authored in scene centimetres. Only
    vertices inside the brush appear in the result.
    """
    tool = stroke["tool"]
    radius = float(stroke["radius_cm"]) / 100.0
    deltas = {}
    for index, vertex in enumerate(vertices):
        if tool == "crease":
            distance = _segment_distance(
                vertex,
                [v / 100.0 for v in stroke["from_cm"]],
                [v / 100.0 for v in stroke["to_cm"]])
        else:
            distance = _distance(
                vertex, [v / 100.0 for v in stroke["at_cm"]])
        weight = _falloff(tool, distance, radius)
        if weight <= 0.0:
            continue
        if tool == "smooth":
            near = neighbours[index] if index < len(neighbours) else []
            if not near:
                continue
            amount = float(stroke.get("amount", 0.5)) * weight
            delta = [
                (sum(vertices[j][i] for j in near) / len(near)
                 - vertex[i]) * amount for i in range(3)]
        else:
            strength = float(stroke["strength_cm"]) / 100.0 * weight
            if tool in ("push", "carve", "crease"):
                strength = -strength
            elif tool == "detail":
                scale = float(stroke.get("scale_cm")
                              or float(stroke["radius_cm"]) / 3.0)
                strength *= _detail_noise(
                    [v * 100.0 for v in vertex], scale)
            normal = normals[index]
            length = math.sqrt(sum(v * v for v in normal)) or 1.0
            delta = [normal[i] / length * strength for i in range(3)]
        if any(abs(v) > 1e-12 for v in delta):
            deltas[index] = delta
    return deltas


def template_source() -> str:
    """These same pure functions, for the generated Blender script."""
    functions = (_distance, _segment_distance, _falloff,
                 _detail_noise, sculpt_delta)
    return "\n".join(inspect.getsource(fn) for fn in functions)
