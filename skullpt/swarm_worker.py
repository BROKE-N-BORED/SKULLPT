"""Lightweight swarm workers that need no Blender.

Physics and mass, machine checks, and the game-ready gate each run
as their own small Python process with their own request and result
files under the attempt's swarm folder. The critic stays a host lane
because it may hold a live seat and its cancel token, and Library
filing stays a host lane because it moves the job's own state; both
are named plainly in Activity and neither gets a model arrow.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def run(request: dict) -> dict:
    kind = request["kind"]
    desc = request["description"]
    out_dir = Path(request["out_dir"])
    outputs = list(request.get("outputs") or [])
    if kind == "physics":
        from . import physics as physics_mod
        return {"result": physics_mod.run_physics_stage(desc, out_dir)}
    if kind == "checks":
        from . import checks as checks_mod
        return {"result": checks_mod.run_machine_checks(
            desc, out_dir, outputs)}
    if kind == "game-ready":
        from . import gameready
        return {"result": gameready.run_gate(desc, out_dir, outputs)}
    raise RuntimeError(f"unknown swarm worker {kind!r}")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    request_path, result_path = Path(argv[0]), Path(argv[1])
    request = json.loads(request_path.read_text(encoding="utf-8"))
    payload = run(request)
    payload["pid"] = os.getpid()
    payload["kind"] = request["kind"]
    tmp = result_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(result_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
