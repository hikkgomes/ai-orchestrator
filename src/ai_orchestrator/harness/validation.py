"""Host-owned alternatives for discovered checks. Never load runners from a checkout."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from .config import ConfigError, read_toml, validate_check


def routes(data_dir: Path, project: str) -> dict[str, dict]:
    result = {}
    for route in read_toml(data_dir / "validation.toml").get("routes", []):
        if route.get("project") != project:
            continue
        validate_check({"argv": route.get("argv")})
        runner = validate_check({"argv": route.get("runner")})["argv"]
        if (not Path(runner[0]).is_absolute() or not isinstance(route.get("environment"), str)
                or not route["environment"].strip() or route["environment"] == "local"):
            raise ConfigError("A validation runner needs an absolute executable and a distinct environment.")
        if "before_scope" in route or "focused_argv" in route:
            validate_check({"argv": route.get("focused_argv")})
            scope = Path(route.get("before_scope", ""))
            if scope == Path(".") or scope.is_absolute() or ".." in scope.parts:
                raise ConfigError("A focused check needs a repository-relative later scope.")
        if any(other["argv"] == route["argv"] for other in result.values()):
            raise ConfigError("Use one route per project and discovered command.")
        key = hashlib.sha256(json.dumps(route, sort_keys=True).encode()).hexdigest()
        result[key] = route
    return result


def route_checks(task: dict, available: dict[str, dict]) -> list[int]:
    """Keep configured requirements intact. A focused check always has a later full check."""
    validation = task["config"]["validation"]
    changed = set()
    units = task["units"]
    for key, route in available.items():
        if any(c["argv"] == route["argv"] and c["cwd"] == "." for c in validation["checks"]):
            continue
        # A previously worker-only check can run under the controller only
        # when this host independently approves that exact command.
        for index, unit in enumerate(units):
            if index < task["unit_index"] or unit["status"] == "completed":
                continue
            for check in list(unit.get("worker_checks", [])):
                if (check["argv"] == route["argv"] and check["cwd"] == "."
                        and not ({"expect_stdout", "reject_output"} & check.keys())):
                    unit["worker_checks"].remove(check)
                    unit["checks"].append(dict(check, environment=route["environment"], route=key))
                    changed.add(index)
        if not validation.get("discover", True):
            continue
        matches = [(index, check) for index, unit in enumerate(units)
                   if index >= task["unit_index"] and unit["status"] != "completed"
                   for check in unit["checks"] if check.get("focused_for", check["argv"]) == route["argv"] and check["cwd"] == "."
                   and (
                       (check["environment"] == "local" and not check.get("route"))
                       or (check.get("route") and check.get("route") not in available)
                   )
                   and not ({"expect_stdout", "reject_output"} & check.keys())]
        if not matches:
            continue
        boundary = None
        if route.get("before_scope"):
            scope = Path(route["before_scope"])
            boundary = next((i for i, unit in enumerate(units)
                             if scope in map(Path, unit["files"])), None)
        for index, check in matches:
            # Only defer to a check that is actually scheduled. The final tree
            # must also pass the full command, even when later units omit it.
            if boundary is not None and index < boundary and any(i == boundary for i, _ in matches):
                check.pop("route", None)
                check.update(argv=route["focused_argv"], environment="local", focused_for=route["argv"])
            else:
                check.pop("focused_for", None)
                check.update(argv=route["argv"], environment=route["environment"], route=key)
            changed.add(index)
        if not any(c.get("route") == key for c in units[-1]["checks"]):
            full = next(c for _, c in matches if c.get("route") == key)
            units[-1]["checks"].append(full.copy())
            changed.add(len(units) - 1)
    return sorted(changed)


def runner_for(check: dict, available: dict[str, dict]) -> list[str]:
    route = available.get(check["route"])
    if (not route or check["argv"] != route["argv"] or check["environment"] != route["environment"]
            or check["cwd"] != "."):
        raise ConfigError("The saved validation route changed. Restore it before resuming.")
    return route["runner"]


def snapshot(root: Path, tree: str):
    """Send only the candidate tree. Exclude Git history and ignored local state."""
    stream = tempfile.TemporaryFile()
    try:
        subprocess.run(["git", "archive", "--format=tar.gz", tree], cwd=root,
                       stdout=stream, stderr=subprocess.PIPE, timeout=120, check=True)
        stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise
