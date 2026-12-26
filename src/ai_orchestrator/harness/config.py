"""Small global policies and repository contracts, with no project-specific code."""

from __future__ import annotations

import copy
import json
import re
import tomllib
from pathlib import Path
from typing import Any


DEFAULTS: dict[str, Any] = {
    "providers": {
        "agy": {"executable": "agy", "model": "", "effort": "high", "timeout_seconds": None, "idle_timeout_seconds": 900},
        "codex": {"executable": "codex", "model": "", "effort": "medium", "timeout_seconds": None, "idle_timeout_seconds": 900},
        "claude": {"executable": "claude", "model": "", "effort": "high", "timeout_seconds": None, "idle_timeout_seconds": 900},
    },
    "roles": {"coordinator": "agy", "implementer": "claude", "reviewers": ["codex"]},
    # Optional owner-supplied alternatives supplement client discovery. Normal
    # signed-in model choices do not require a separate allowlist here.
    "session_options": {},
    "routing": {
        "allowed_implementers": ["claude", "codex", "agy"],
        "allowed_reviewers": ["codex", "claude", "agy"],
        "required_reviewers": [],
    },
    "policy": {
        "max_repairs": 3,
        "max_parallel_tasks": None,
        "review_simple_changes": False,
        "require_checks": False,
        "check_timeout_seconds": None,
        "quota_retry_seconds": 900,
        "max_units": None,
    },
    "validation": {"checks": [], "discover": True},
    "acceptance": {"gates": []},
    "instructions": {
        "communication": "Use concise, plain British English. Explain the outcome before technical detail. Preserve the user's scope and decisions."
    },
}


class ConfigError(ValueError):
    pass


def merge(base: dict, overlay: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def read_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"Cannot read {path}: {error}") from error


def validate_check(value: dict, default_timeout: int | None = None) -> dict:
    if not isinstance(value, dict):
        raise ConfigError("Each validation check must be an object with an argv list.")
    argv = value.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(v, str) and v and "\0" not in v for v in argv):
        raise ConfigError("Validation argv must be a non-empty list of strings; shell command strings are unsupported.")
    cwd = value.get("cwd", ".")
    if not isinstance(cwd, str) or Path(cwd).is_absolute() or ".." in Path(cwd).parts:
        raise ConfigError("Validation cwd must stay within the task worktree.")
    timeout = value.get("timeout_seconds", default_timeout)
    if timeout is not None and (type(timeout) is not int or timeout < 1):
        raise ConfigError("Validation timeout_seconds must be positive when explicitly configured.")
    environment = value.get("environment", "local")
    if environment != "local":
        raise ConfigError("This controller cannot certify a remote environment from a local check. Configure its explicit acceptance separately.")
    result = {"argv": argv, "cwd": str(Path(cwd)), "timeout_seconds": timeout, "environment": "local"}
    for key in ("expect_stdout", "reject_output"):
        if key in value:
            if not isinstance(value[key], str) or not value[key]:
                raise ConfigError(f"Validation {key} must be a non-empty regular expression.")
            try:
                re.compile(value[key])
            except re.error as error:
                raise ConfigError(f"Invalid validation {key}: {error}") from error
            result[key] = value[key]
    return result


def validate(config: dict) -> dict:
    if not isinstance(config.get("providers"), dict):
        raise ConfigError("providers must be a table.")
    for provider, spec in config["providers"].items():
        if provider not in {"agy", "codex", "claude"}:
            raise ConfigError(f"Unsupported subscription client: {provider}.")
        if not isinstance(spec, dict) or not isinstance(spec.get("executable"), str) or not spec["executable"]:
            raise ConfigError(f"Provider {provider} needs an executable.")
        if spec.get("timeout_seconds") is not None and (type(spec["timeout_seconds"]) is not int or spec["timeout_seconds"] < 1):
            raise ConfigError(f"Provider {provider} needs a positive timeout_seconds.")
        if spec.get("idle_timeout_seconds") is not None and (type(spec["idle_timeout_seconds"]) is not int or spec["idle_timeout_seconds"] < 1):
            raise ConfigError(f"Provider {provider} needs a positive idle_timeout_seconds.")
        for field in ("model", "effort"):
            if not isinstance(spec.get(field), str) or "\0" in spec[field]:
                raise ConfigError(f"Provider {provider} needs a string {field}.")
    options = config.get("session_options", {})
    if not isinstance(options, dict) or set(options) - set(config["providers"]):
        raise ConfigError("session_options must name configured providers.")
    for provider, choices in options.items():
        if not isinstance(choices, dict) or set(choices) - {"models", "efforts"}:
            raise ConfigError(f"session_options.{provider} supports only models and efforts.")
        for field, values in choices.items():
            if not isinstance(values, list) or len(values) > 40 or not all(isinstance(value, str) and len(value) <= 200 and "\0" not in value for value in values):
                raise ConfigError(f"session_options.{provider}.{field} must list owner-approved strings.")
    roles = config["roles"]
    for role in ("coordinator", "implementer"):
        if roles.get(role) not in config["providers"]:
            raise ConfigError(f"Unknown provider for {role}.")
    reviewers = roles.get("reviewers")
    if not isinstance(reviewers, list) or not all(v in config["providers"] for v in reviewers):
        raise ConfigError("roles.reviewers must list configured providers.")
    if roles["implementer"] in reviewers:
        raise ConfigError("A required independent reviewer cannot be the implementation provider.")
    routing = config["routing"]
    if not isinstance(routing, dict):
        raise ConfigError("routing must be a table.")
    for key in ("allowed_implementers", "allowed_reviewers", "required_reviewers"):
        values = routing.get(key)
        if not isinstance(values, list) or not all(isinstance(value, str) and value in config["providers"] for value in values):
            raise ConfigError(f"routing.{key} must list configured providers.")
        if key != "required_reviewers" and not values:
            raise ConfigError(f"routing.{key} must not be empty.")
        routing[key] = list(dict.fromkeys(values))
    if any(provider not in routing["allowed_reviewers"] for provider in routing["required_reviewers"]):
        raise ConfigError("Every routing.required_reviewers provider must also be allowed to review.")
    for key, minimum, maximum in (("max_repairs", 0, 20), ("quota_retry_seconds", 60, 86400)):
        value = config["policy"].get(key)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ConfigError(f"policy.{key} must be between {minimum} and {maximum}.")
    for key in ("max_units", "max_parallel_tasks", "check_timeout_seconds"):
        value = config["policy"].get(key)
        if value is not None and (type(value) is not int or value < 1):
            raise ConfigError(f"policy.{key} must be a positive integer when explicitly configured.")
    for key in ("review_simple_changes", "require_checks"):
        if not isinstance(config["policy"].get(key), bool):
            raise ConfigError(f"policy.{key} must be a boolean.")
    config["validation"]["checks"] = [validate_check(c, config["policy"]["check_timeout_seconds"]) for c in config["validation"].get("checks", [])]
    gates = config["acceptance"].get("gates", [])
    if not isinstance(gates, list):
        raise ConfigError("acceptance.gates must be a list of named environment requirements.")
    normalised_gates = []
    for gate in gates:
        if not isinstance(gate, dict) or not isinstance(gate.get("name"), str) or not gate["name"].strip() or not isinstance(gate.get("environment"), str) or not gate["environment"].strip():
            raise ConfigError("Each acceptance gate requires a name and environment.")
        normalised_gates.append({"name": gate["name"].strip(), "environment": gate["environment"].strip(), "description": str(gate.get("description", "")), "required": bool(gate.get("required", True))})
    config["acceptance"]["gates"] = normalised_gates
    return config


def load_config(path: Path | None, project: Path | None = None) -> dict:
    result = merge(DEFAULTS, read_toml(path) if path else {})
    if project is not None:
        overlay = read_toml(project / ".harness.toml")
        forbidden = set(overlay) - {"roles", "routing", "policy", "validation", "instructions", "acceptance"}
        if forbidden:
            raise ConfigError("Repository contracts cannot replace executables or global transport settings: " + ", ".join(sorted(forbidden)))
        result = merge(result, overlay)
    return validate(result)


def discover_checks(project: Path, config: dict, environment_root: Path | None = None) -> list[dict]:
    checks: list[dict] = copy.deepcopy(config["validation"]["checks"])
    if not config["validation"].get("discover", True):
        return checks

    def add_discovered(value: dict):
        # Owner-specified assertions and limits take precedence over a discovered duplicate.
        if not any(check["argv"] == value["argv"] and check["cwd"] == value["cwd"] for check in checks):
            checks.append(value)
    package_path = project / "package.json"
    if package_path.exists():
        try:
            package = json.loads(package_path.read_text())
        except (OSError, ValueError) as error:
            raise ConfigError(f"Cannot read package.json: {error}") from error
        scripts = package.get("scripts", {})
        manager = "pnpm" if (project / "pnpm-lock.yaml").exists() else "yarn" if (project / "yarn.lock").exists() else "npm"
        for name in ("typecheck", "lint", "test"):
            command = scripts.get(name)
            if isinstance(command, str) and command.strip() and "no test specified" not in command and "--watch" not in command:
                add_discovered(validate_check({"argv": [manager, "run", name]}, config["policy"]["check_timeout_seconds"]))
    pyproject = read_toml(project / "pyproject.toml")
    if "pytest" in pyproject.get("tool", {}):
        interpreter = (environment_root or project) / ".venv" / "bin" / "python"
        # A task worktree normally has no environment. Select the project's existing interpreter explicitly.
        executable = str(interpreter) if interpreter.is_file() else "python3"
        add_discovered(validate_check({"argv": [executable, "-m", "pytest", "-q"]}, config["policy"]["check_timeout_seconds"]))
    # Recognise native build systems and repository-defined targets. Only
    # inspect manifests here; never run code to discover checks.
    commands = []
    if (project / "Cargo.toml").is_file():
        cargo = ["cargo", "check"]
        if (project / "Cargo.lock").is_file():
            cargo.append("--locked")
        commands.append(cargo)
    if (project / "go.mod").is_file():
        commands.append(["go", "test", "./..."])
    if (project / "Makefile").is_file():
        makefile = (project / "Makefile").read_text(encoding="utf-8", errors="replace")
        for target in ("check", "test"):
            if re.search(r"(?m)^" + target + r"[ \t]*:(?!=)", makefile):
                commands.append(["make", target])
    if (project / "pom.xml").is_file():
        commands.append(["./mvnw" if (project / "mvnw").is_file() else "mvn", "test"])
    if (project / "gradlew").is_file() and any((project / n).is_file() for n in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")):
        commands.append(["./gradlew", "test"])
    if (project / "Package.swift").is_file():
        commands.append(["swift", "test"])
    if any(project.glob("*.sln")) or any(project.glob("*.csproj")):
        commands.append(["dotnet", "test"])
    for argv in commands:
        add_discovered(validate_check({"argv": argv}, config["policy"]["check_timeout_seconds"]))
    return checks


def authorised_check(proposal: dict, approved: list[dict], default_timeout: int | None = None) -> dict:
    """Select an owner-approved check without accepting model-supplied overrides.

    This is a command trust boundary, not a filesystem sandbox. A permitted test
    runner still executes project code with the service user's OS permissions.
    """
    requested = validate_check(proposal, default_timeout)
    for check in approved:
        if check["argv"] == requested["argv"] and check["cwd"] == requested["cwd"]:
            return copy.deepcopy(check)
    description = json.dumps({"argv": requested["argv"], "cwd": requested["cwd"]}, ensure_ascii=False)
    raise ConfigError(
        "Validation command is not authorised: " + description[:3000] + ". "
        "Add the command to [[validation.checks]] in .harness.toml or the owner-managed global configuration before retrying. "
        "Only configured checks and commands discovered in the existing trusted project tooling are permitted."
    )


def instructions(project: Path) -> str:
    """Return repository instructions without a controller-imposed length cap."""
    sections = []
    for filename in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", ".harness.toml"):
        path = project / filename
        if path.is_file():
            sections.append(f"FILE {filename}\n" + path.read_text(encoding="utf-8", errors="replace"))
    return "\n\n".join(sections)
