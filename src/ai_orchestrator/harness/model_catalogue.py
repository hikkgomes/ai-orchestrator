"""Bounded model discovery through the signed-in subscription clients.

No prompts or model turns are submitted. Persisted lists are advisory until the
current process checks the client again; source and freshness stay explicit.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from .providers import ProviderSpec, _auth_preflight, _stop_group, provider_environment

_TIMEOUT = 25
_MAX_OUTPUT = 4 * 1024 * 1024
_NAMES = {"codex": "Codex", "claude": "Claude", "agy": "Gemini"}
_EFFORT_LABELS = {"": "Use model default", "low": "Low", "medium": "Medium", "high": "High", "xhigh": "Extra high", "max": "Maximum", "ultra": "Ultra"}


class CatalogueError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, *, limit: int = 1000) -> str:
    return value[:limit] if isinstance(value, str) and "\0" not in value else ""


def _efforts(values: list[str]) -> list[dict[str, str]]:
    valid = [value for value in values if isinstance(value, str) and len(value) <= 100 and "\0" not in value]
    return [{"value": value, "label": _EFFORT_LABELS.get(value, value)} for value in dict.fromkeys(valid)]


def parse_codex_models(rows: Any) -> list[dict]:
    if not isinstance(rows, list):
        raise CatalogueError("Codex did not return a model list.")
    models = []
    for row in rows:
        if not isinstance(row, dict) or row.get("hidden") is True:
            continue
        identifier = _text(row.get("model") or row.get("id"), limit=200)
        if not identifier:
            continue
        levels = row.get("supportedReasoningEfforts", [])
        efforts = _efforts([entry.get("reasoningEffort") for entry in levels if isinstance(entry, dict)]) if isinstance(levels, list) else []
        if not efforts:
            efforts = _efforts([""])
        default = _text(row.get("defaultReasoningEffort"), limit=100)
        if default not in {entry["value"] for entry in efforts}:
            default = ""
            efforts = [*_efforts([""]), *efforts]
        models.append({"id": identifier, "label": _text(row.get("displayName"), limit=200) or identifier, "description": _text(row.get("description")), "efforts": efforts, "default_effort": default, "availability": "available", "is_default": row.get("isDefault") is True})
    return _unique(models)


def parse_claude_models(rows: Any) -> list[dict]:
    if not isinstance(rows, list):
        raise CatalogueError("Claude did not return a model list.")
    models = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        identifier = _text(row.get("value"), limit=200)
        if not identifier:
            continue
        description = _text(row.get("description"))
        label = _text(row.get("displayName"), limit=200) or identifier
        resolved = _text(row.get("resolvedModel"), limit=200)
        # Some client versions put the version in the description, others use
        # displayName and leave only marketing copy in the description.
        first = description.split(" · ", 1)[0].strip()
        if identifier != "default" and not re.search(r"\d", label):
            family = re.sub(r"^Claude\s+", "", label, flags=re.IGNORECASE)
            if re.fullmatch(r"(?:Claude\s+)?" + re.escape(family) + r"\s+\d+(?:\.\d+)*", first, flags=re.IGNORECASE):
                label = first
            elif resolved and resolved != label:
                label += " · " + resolved
        levels = row.get("supportedEffortLevels", [])
        # The SDK does not declare a default effort. Omitting --effort uses the
        # client's own default rather than guessing one from another model.
        efforts = _efforts(["", *levels]) if isinstance(levels, list) and row.get("supportsEffort") else _efforts([""])
        models.append({"id": identifier, "resolved_model": resolved, "label": label, "description": description, "efforts": efforts, "default_effort": "", "availability": "available", "is_default": identifier == "default"})
    for model in models:
        if model["id"] == "default" and model["resolved_model"]:
            resolved_label = next((entry["label"] for entry in models if entry["id"] != "default" and entry["resolved_model"] == model["resolved_model"]), model["resolved_model"])
            if resolved_label.casefold() not in model["label"].casefold():
                model["label"] += " · " + resolved_label
    return _unique(models)


def parse_agy_models(output: str) -> list[dict]:
    models = []
    for line in output.splitlines():
        identifier, separator, label = line.partition("\t")
        if not separator or not identifier.strip() or any(character.isspace() for character in identifier.strip()):
            continue
        identifier = _text(identifier.strip(), limit=200)
        if not identifier:
            continue
        models.append({"id": identifier, "label": _text(label.strip(), limit=200) or identifier, "description": "Listed by the signed-in Google client. Reasoning is included in this model variant.", "efforts": [{"value": "", "label": "Use model variant"}], "default_effort": "", "effort_mode": "model_variant", "availability": "available", "is_default": False})
    return _unique(models)


def _unique(models: list[dict]) -> list[dict]:
    result = list({model["id"]: model for model in models}.values())
    if not result:
        raise CatalogueError("The client returned no selectable models.")
    return result


def _valid_models(models: Any) -> bool:
    return isinstance(models, list) and bool(models) and all(
        isinstance(model, dict) and isinstance(model.get("id"), str)
        and isinstance(model.get("label"), str) and isinstance(model.get("efforts"), list)
        and all(isinstance(effort, dict) and isinstance(effort.get("value"), str) and isinstance(effort.get("label"), str) for effort in model["efforts"])
        for model in models
    )


async def _discard(stream: asyncio.StreamReader) -> None:
    # Do not let a verbose client block on stderr, or persist diagnostic secrets.
    while await stream.read(65536):
        pass


@asynccontextmanager
async def _client(arguments: list[str]):
    process = await asyncio.create_subprocess_exec(
        *arguments, cwd=Path.home(), env=provider_environment(),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=os.name == "posix", limit=_MAX_OUTPUT,
    )
    drain = asyncio.create_task(_discard(process.stderr))
    try:
        yield process
    finally:
        if process.stdin:
            process.stdin.close()
        try:
            await _stop_group(process)
        finally:
            drain.cancel()
            await asyncio.gather(drain, return_exceptions=True)


async def _send(process, value: dict) -> None:
    process.stdin.write((json.dumps(value) + "\n").encode())
    await process.stdin.drain()


async def _rpc(process, identifier: int, method: str, params: dict) -> dict:
    await _send(process, {"id": identifier, "method": method, "params": params})
    consumed = 0
    while line := await process.stdout.readline():
        consumed += len(line)
        if consumed > _MAX_OUTPUT:
            raise CatalogueError("The client returned an oversized model response.")
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if not isinstance(value, dict):
            continue
        if value.get("id") == identifier:
            if "error" in value:
                raise CatalogueError("The client rejected its model catalogue request.")
            result = value.get("result")
            if not isinstance(result, dict):
                raise CatalogueError("The client returned an invalid catalogue response.")
            return result
        if "id" in value and "method" in value:
            await _send(process, {"id": value["id"], "error": {"code": -32601, "message": "Model discovery does not grant requests or run tools."}})
    raise CatalogueError("The client ended before returning its model catalogue.")


async def read_codex_limits(executable: str) -> dict:
    """Read official subscription windows without submitting model work."""
    async with asyncio.timeout(_TIMEOUT):
        async with _client([executable, "-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"', "app-server", "--stdio"]) as process:
            await _rpc(process, 1, "initialize", {"clientInfo": {"name": "relay-subscription-check", "version": "1"}, "capabilities": {"experimentalApi": True}})
            await _send(process, {"method": "initialized"})
            return await _rpc(process, 2, "account/rateLimits/read", {"excludeResetCreditDetails": True, "supportsLunaReserve": False})


async def discover_provider(provider: str, spec: dict) -> dict:
    """Use official metadata operations, never a user prompt or paid API."""
    executable = spec["executable"]
    async with asyncio.timeout(_TIMEOUT):
        # A local model registry alone is not proof of a subscription login.
        # These status operations never submit a prompt or expose credentials.
        if provider in {"codex", "claude"}:
            await _auth_preflight(ProviderSpec(provider, executable), Path.home(), provider_environment(), None)
        if provider == "codex":
            async with _client([executable, "-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"', "app-server", "--stdio"]) as process:
                await _rpc(process, 1, "initialize", {"clientInfo": {"name": "relay-model-discovery", "version": "1"}, "capabilities": {"experimentalApi": True}})
                await _send(process, {"method": "initialized"})
                models: list[dict] = []
                cursor = None
                for page in range(20):
                    result = await _rpc(process, page + 2, "model/list", {"includeHidden": False, **({"cursor": cursor} if cursor else {})})
                    models.extend(result.get("data", []))
                    cursor = result.get("nextCursor")
                    if not cursor:
                        break
                else:
                    raise CatalogueError("Codex's model catalogue exceeded its page limit.")
                return {"source": "Codex app-server model/list", "models": parse_codex_models(models)}
        if provider == "claude":
            arguments = [executable, "--print", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--no-session-persistence", "--safe-mode", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--tools", ""]
            async with _client(arguments) as process:
                await _send(process, {"type": "control_request", "request_id": "relay-model-discovery", "request": {"subtype": "initialize", "hooks": {}}})
                consumed = 0
                while line := await process.stdout.readline():
                    consumed += len(line)
                    if consumed > _MAX_OUTPUT:
                        raise CatalogueError("Claude returned an oversized model response.")
                    try:
                        value = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(value, dict) or value.get("type") != "control_response":
                        continue
                    response = value.get("response", {})
                    if response.get("request_id") != "relay-model-discovery":
                        continue
                    if response.get("subtype") != "success":
                        raise CatalogueError("Claude could not initialise model discovery. Check the selected account's sign-in.")
                    body = response.get("response", {})
                    return {"source": "Claude Code SDK initialise", "models": parse_claude_models(body.get("models"))}
                raise CatalogueError("Claude ended before returning its model catalogue.")
        if provider == "agy":
            async with _client([executable, "models"]) as process:
                process.stdin.close()
                output = await process.stdout.read(_MAX_OUTPUT + 1)
                if len(output) > _MAX_OUTPUT:
                    raise CatalogueError("Google returned an oversized model response.")
                await process.wait()
                if process.returncode:
                    raise CatalogueError("Google could not list models. Check the signed-in Antigravity account.")
                return {"source": "Google Antigravity models", "models": parse_agy_models(output.decode(errors="replace"))}
        raise CatalogueError("This provider has no supported model catalogue operation.")


def _stat(path: Path) -> list | None:
    try:
        info = path.stat()
        return [str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]
    except OSError:
        return None


def client_signature(provider: str, spec: dict) -> str:
    """Detect client/login-location changes without reading any credentials."""
    executable = spec.get("executable", "")
    resolved = Path(shutil.which(executable) or executable).expanduser().resolve()
    home = Path.home()
    locations = {
        "codex": [home / ".codex/auth.json", home / ".codex/config.toml"],
        "claude": [home / ".claude/.credentials.json", home / "Library/Application Support/Claude/.claude-profiles-id"],
        "agy": [home / ".gemini/google_accounts.json", home / ".gemini/oauth_creds.json", home / ".gemini/antigravity-cli/settings.json"],
    }.get(provider, [])
    if provider == "claude":
        # Account-routing wrappers keep separate official client directories.
        # Watch sign-in changes within a profile as well as profile selection;
        # stat metadata is sufficient and credential contents stay unread.
        profiles = home / ".local/share/claude-cli-profiles"
        locations.extend([profiles, *sorted(profiles.glob("*/.credentials.json"))])
    payload = [provider, str(home), executable, str(resolved), _stat(Path(executable)), _stat(resolved), *[_stat(path) for path in locations]]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _configured_model(identifier: str, effort: str, message: str) -> dict:
    return {"id": identifier, "label": identifier or "Client default", "description": message, "efforts": _efforts([effort]), "default_effort": effort, "availability": "configured", "is_default": False}


def configured_catalogue(config: dict) -> dict:
    """Synchronous truthful defaults for tests and before first discovery."""
    result = {"updated_at": None, "providers": {}}
    for provider, spec in config["providers"].items():
        result["providers"][provider] = {"status": "unavailable", "message": "The client model list has not been checked. Refresh models to load available choices.", "source": "Owner configuration", "checked_at": None, "models": [_configured_model(spec["model"], spec["effort"], "Configured by the owner; availability has not been verified.")]}
    return result


Discoverer = Callable[[str, dict], Awaitable[dict]]


class ModelCatalogue:
    def __init__(self, data_dir: Path, *, discoverer: Discoverer | None = None, ttl_seconds: float = 300):
        self.path = Path(data_dir) / "model-catalogue.json"
        self.discoverer = discoverer or discover_provider
        self.ttl_seconds = ttl_seconds
        self._lock = asyncio.Lock()
        self._entries: dict[str, dict] = {}
        self._validated: set[str] = set()
        self._attempts: dict[str, float] = {}
        try:
            saved = json.loads(self.path.read_text())
            if saved.get("version") == 1 and isinstance(saved.get("providers"), dict):
                for provider, entry in saved["providers"].items():
                    if provider in _NAMES and isinstance(entry, dict) and (_valid_models(entry.get("models")) or entry.get("models") == []):
                        self._entries[provider] = entry
        except (OSError, ValueError, AttributeError):
            pass

    def snapshot(self, config: dict) -> dict:
        result = configured_catalogue(config)
        checked = []
        for provider, spec in config["providers"].items():
            saved = self._entries.get(provider)
            if saved and saved.get("signature") == client_signature(provider, spec):
                entry = copy.deepcopy(saved)
                entry.pop("signature", None)
                fresh = provider in self._validated and entry.get("status") == "ready" and time.monotonic() - self._attempts.get(provider, 0) <= self.ttl_seconds
                if not fresh and entry.get("models"):
                    entry["status"] = "stale"
                    entry["message"] = entry.get("message") or "These model choices need a fresh check. Refresh models before selecting them."
                    for model in entry["models"]:
                        model["availability"] = "unavailable"
                result["providers"][provider] = entry
            entry = result["providers"][provider]
            if entry.get("checked_at"):
                checked.append(entry["checked_at"])
            current = next((model for model in entry["models"] if model.get("id") == spec["model"]), None)
            if not current or current.get("availability") != "available":
                preserved_label = current.get("label") if isinstance(current, dict) and current.get("label") else None
                entry["models"] = [model for model in entry["models"] if model.get("id") != spec["model"]]
                configured = _configured_model(spec["model"], spec["effort"], "Configured by the owner; availability has not been verified in this check.")
                if preserved_label:
                    configured["label"] = preserved_label
                entry["models"].insert(0, configured)
            elif current.get("effort_mode") == "model_variant" and spec["effort"]:
                current["efforts"].append({"value": spec["effort"], "label": _EFFORT_LABELS.get(spec["effort"], spec["effort"]) + " (configured)"})
            # Keep explicit owner-approved alternatives usable, labelled as such;
            # a successful vendor list remains authoritative for known models.
            alternatives = config.get("session_options", {}).get(provider, {})
            for identifier in alternatives.get("models", []):
                if not any(model.get("id") == identifier for model in entry["models"]):
                    model = _configured_model(identifier, spec["effort"], "Explicit owner option; the current client list does not verify its availability.")
                    model["efforts"] = _efforts([spec["effort"], *alternatives.get("efforts", [])])
                    entry["models"].append(model)
        result["updated_at"] = max(checked) if checked else None
        return result

    def _provider_needs_refresh(self, provider: str, spec: dict) -> bool:
        entry = self._entries.get(provider)
        if not entry or entry.get("signature") != client_signature(provider, spec):
            return True
        if provider not in self._attempts:
            return True
        elapsed = time.monotonic() - self._attempts[provider]
        if provider not in self._validated and elapsed >= 30:
            return True
        if elapsed > self.ttl_seconds:
            return True
        return False

    def _needs_refresh(self, config: dict) -> bool:
        return any(self._provider_needs_refresh(provider, spec) for provider, spec in config["providers"].items())

    async def ensure(self, config: dict) -> dict:
        return await self._refresh(config, force=False)

    async def refresh(self, config: dict) -> dict:
        return await self._refresh(config, force=True)

    async def _refresh(self, config: dict, *, force: bool) -> dict:
        async with self._lock:
            targets = list(config["providers"].items()) if force else [
                (provider, spec) for provider, spec in config["providers"].items()
                if self._provider_needs_refresh(provider, spec)
            ]
            if not targets:
                return self.snapshot(config)

            async def one(provider: str, spec: dict) -> None:
                started_signature = client_signature(provider, spec)
                try:
                    async with asyncio.timeout(_TIMEOUT + 5):
                        discovered = await self.discoverer(provider, copy.deepcopy(spec))
                    models = discovered.get("models") if isinstance(discovered, dict) else None
                    if not _valid_models(models):
                        raise CatalogueError("The client returned an invalid selectable model list.")
                    signature = client_signature(provider, spec)
                    if signature != started_signature:
                        raise CatalogueError("The selected client or account changed during discovery. Refresh models to check the current account.")
                    self._entries[provider] = {"status": "ready", "message": "", "source": _text(discovered.get("source")) or _NAMES[provider], "checked_at": _now(), "models": copy.deepcopy(models), "signature": signature}
                    self._validated.add(provider)
                    self._attempts[provider] = time.monotonic()
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    self._validated.discard(provider)
                    old = self._entries.get(provider, {})
                    old_models = old.get("models", []) if old.get("signature") == started_signature else []
                    message = str(error) if isinstance(error, CatalogueError) else f"{_NAMES[provider]} model discovery timed out." if isinstance(error, TimeoutError) else f"{_NAMES[provider]} could not list models. Check the client installation and selected account, then refresh."
                    self._entries[provider] = {"status": "stale" if old_models else "unavailable", "message": message, "source": old.get("source", "Owner configuration"), "checked_at": old.get("checked_at"), "models": copy.deepcopy(old_models), "signature": started_signature}
                    self._attempts[provider] = time.monotonic()

            await asyncio.gather(*(one(provider, spec) for provider, spec in targets))
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            descriptor, temporary = tempfile.mkstemp(prefix=".model-catalogue-", dir=self.path.parent)
            try:
                with os.fdopen(descriptor, "w") as stream:
                    json.dump({"version": 1, "providers": self._entries}, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
            finally:
                Path(temporary).unlink(missing_ok=True)
            return self.snapshot(config)
