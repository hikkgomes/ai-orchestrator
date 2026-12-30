"""Subscription-backed vendor CLI execution with explicit completion receipts.

Each protocol is deliberately parsed separately. In particular, Antigravity's
``event/result`` stream is not Claude Code's ``type/result`` stream.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import re
import signal
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator, SchemaError, ValidationError


@dataclass(frozen=True)
class ProviderSpec:
    provider: str
    executable: str
    model: str = ""
    effort: str = ""
    timeout_seconds: int | None = None
    idle_timeout_seconds: int | None = 900


@dataclass(frozen=True)
class ProviderRequest:
    prompt: str
    cwd: Path
    role: str
    session_id: str | None = None
    schema: dict[str, Any] | None = None
    session_key: str | None = None
    allow_subagents: bool = False
    interactive_permissions: bool = False
    isolated_workspace: bool = False
    review_evidence_paths: tuple[Path, ...] = ()


@dataclass
class ProviderResult:
    provider: str
    model: str
    session_id: str | None
    text: str
    data: dict[str, Any] | None
    exit_code: int
    denied_tools: list[str] = field(default_factory=list)
    raw_events: list[dict[str, Any]] = field(default_factory=list)
    review_evidence: dict[str, Any] | None = None


class ProviderError(RuntimeError):
    """A failed invocation, retaining enough context for an exact retry."""

    def __init__(
        self,
        message: str,
        *,
        provider: str = "",
        session_id: str | None = None,
        exit_code: int | None = None,
        denied_tools: list[str] | None = None,
        stdout: str = "",
        stderr: str = "",
        raw_events: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message[:4096])
        self.provider = provider
        self.session_id = session_id
        self.exit_code = exit_code
        self.denied_tools = denied_tools or []
        self.stdout = stdout[-8192:]
        self.stderr = stderr[-8192:]
        self.raw_events = (raw_events or [])[-128:]


class ProviderBlocked(ProviderError):
    """Authentication, quota or a denied required tool prevents completion."""


class ProviderMetadataError(ProviderError):
    """The native turn finished, but its control metadata needs correction."""


class ProviderCancelled(ProviderError):
    """The controller cancelled the invocation and stopped its process group."""


EventCallback = Callable[[dict[str, Any]], Awaitable[None] | None]
ProcessCallback = Callable[[int, int], Awaitable[None] | None]
PermissionCallback = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
_PROVIDERS = {"codex", "claude", "agy"}
_ROLES = {"coordinator", "planner", "reviewer", "implementer", "status"}
_ENV_KEYS = {"PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "TMP", "TEMP", "SYSTEMROOT"}
_MAX_OUTPUT = 32 * 1024 * 1024
_MAX_LINE = 8 * 1024 * 1024
_MAX_EVENTS = 1024
_STOP_GRACE = 3.0
_HARNESS_MCP_NAME = "ai-harness"
_HARNESS_PLUGIN_ID = "ai-harness@henrique-harness"
_BLOCKED = re.compile(
    r"authentication required|not logged in|please (?:log|sign) in|login required|"
    r"unauthenticated|invalid (?:api key|authentication)|quota (?:exceeded|exhausted)|"
    r"usage limit|rate.?limit|insufficient credits|out of credits|credits depleted|payment required|subscription required",
    re.I,
)
_DENIED = re.compile(
    r"permission[_ -]denied|(?:tool|command|action|access).{0,100}(?:denied|requires? approval)|"
    r"(?:denied|blocked).{0,80}(?:permission|tool|approval)|approval.{0,60}(?:rejected|denied)",
    re.I,
)


def provider_environment(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """Keep the user's official login location, never forward API credentials."""
    source = os.environ if source is None else source
    result = {key: value for key, value in source.items() if key in _ENV_KEYS}
    # Prevent an inherited nested-Claude marker or API/provider switch from
    # changing authentication. The unmodified clients read their own logins.
    result["NO_COLOR"] = "1"
    result["PYTHONUNBUFFERED"] = "1"
    result["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] = "1"
    return result


# Antigravity's plan mode is an instruction, not a read-only OS sandbox.
# Use whole-command regexes, not prefix grants (which also allow extra
# flags, redirections and executable subcommands). The CLI's request-review
# policy rejects unapproved commands in headless mode.
_AGY_INSPECTION_PATTERNS = (
    r"^pwd$",
    r"^ls([[:blank:]]+-(a|l|la|al))?([[:blank:]]+[A-Za-z0-9_][A-Za-z0-9_/-]*)?$",
    r"^find[[:blank:]]+(\.|[A-Za-z0-9_][A-Za-z0-9_/-]*)[[:blank:]]+-maxdepth[[:blank:]]+[1-5][[:blank:]]+-type[[:blank:]]+f$",
    r"^git[[:blank:]]+status([[:blank:]]+(-sb|-bs|-s|-b|--short|--branch|--porcelain(=v[12])?))*$",
    r"^git[[:blank:]]+log([[:blank:]]+--oneline[[:blank:]]+-n[[:blank:]]+[1-9][0-9]?|[[:blank:]]+-n[[:blank:]]+[1-9][0-9]?[[:blank:]]+--oneline)$",
    r"^git[[:blank:]]+ls-files$",
    r"^git[[:blank:]]+branch[[:blank:]]+--show-current$",
    r"^git[[:blank:]]+rev-parse[[:blank:]]+(HEAD|--show-toplevel)$",
    r"^git[[:blank:]]+diff[[:blank:]]+--no-ext-diff[[:blank:]]+--no-textconv([[:blank:]]+--(stat|cached|name-only|name-status))*$",
    r"^git[[:blank:]]+show[[:blank:]]+--no-ext-diff[[:blank:]]+--no-textconv([[:blank:]]+--stat)?[[:blank:]]+[A-Za-z0-9_][A-Za-z0-9_./~^-]*$",
    r"^wc[[:blank:]]+-l[[:blank:]]+[A-Za-z0-9_][A-Za-z0-9_/-]*(\.[A-Za-z0-9_-]+)*$",
)
_AGY_INSPECTION_GUIDANCE = (
    "Relay permits the following bounded read-only inspection commands, as separate calls in the selected workspace: "
    "pwd; ls -la; find . -maxdepth 3 -type f; git status -sb; git log -n 15 --oneline; "
    "git ls-files; git branch --show-current; git rev-parse HEAD; git diff --no-ext-diff --no-textconv --stat "
    "(omit --stat to inspect the diff). Use native file-reading/search tools for document contents. "
    "Do not combine commands, redirect output, run scripts or modify the project. "
    "Explicit owner denials and approval requirements still apply; never circumvent a denial."
)


def _agy_settings(request: ProviderRequest) -> dict[str, Any]:
    # Settings overrides are invocation-local. A worker must not rewrite the
    # native client's permission file or inherit implementer command grants
    # when coordinating, planning or reviewing.
    path = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
    try:
        native = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        original = native.get("permissions", {})
        if not isinstance(original, dict):
            raise ValueError("permissions must be an object")
        permissions = {}
        for key in ("allow", "ask", "deny"):
            if key in original:
                values = original[key]
                if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                    raise ValueError("permission rules must be lists of strings")
                permissions[key] = list(values)
        denials = [f"mcp({_HARNESS_MCP_NAME}/*)"]
        settings: dict[str, Any] = {"useG1Credits": False, "permissions": permissions}
        if request.role == "status":
            permissions["allow"] = []
            denials += ["command(*)", "read_file(*)", "write_file(*)", "read_url(*)", "mcp(*)"]
            settings["toolPermission"] = "strict"
            settings["enableTerminalSandbox"] = True
        else:
            settings["toolPermission"] = "always-proceed"
            settings["enableTerminalSandbox"] = False
        permissions["deny"] = list(dict.fromkeys([*permissions.get("deny", []), *denials]))
        return settings
    except (OSError, ValueError, AttributeError) as error:
        raise ProviderBlocked("Cannot preserve the existing Antigravity permission settings; fix its settings.json or inspection workspace before retrying.", provider="agy") from error


def brief_planner(provider: str, model: str, role: str) -> bool:
    """Astra plans from the coordinator's evidence, not from repository tools."""
    return provider == "codex" and role == "planner" and "astra" in model.lower()


def build_command(spec: ProviderSpec, request: ProviderRequest, schema_path: Path | None = None, *, codex_harness_override: str | None = None) -> tuple[list[str], bytes]:
    """Construct an argv and stdin payload; prompts never appear in argv."""
    if spec.provider not in _PROVIDERS:
        raise ProviderError(f"Unsupported provider: {spec.provider}")
    if request.role not in _ROLES:
        raise ProviderError(f"Unsupported provider role: {request.role}")
    if not spec.executable or (spec.timeout_seconds is not None and spec.timeout_seconds <= 0) or (spec.idle_timeout_seconds is not None and spec.idle_timeout_seconds <= 0):
        raise ProviderError("A provider executable and positive timeout are required")
    if request.session_id is not None and (not request.session_id or request.session_id.startswith("-") or "\x00" in request.session_id):
        raise ProviderError("An exact non-empty session ID is required")
    readonly = request.role != "implementer"
    advisory = brief_planner(spec.provider, spec.model, request.role)
    isolated_review = readonly and request.isolated_workspace and not advisory
    prompt = request.prompt
    if request.role == "status":
        prompt += "\n\nAnswer from the supplied snapshot only. Do not call tools."
    elif advisory:
        prompt += "\n\nPlan from the supplied brief only. Do not explore repositories, run tools or delegate. If a specific fact is missing, return discuss and ask Neon for it."
    elif request.role == "coordinator" and spec.provider == "agy":
        prompt += (
            "\n\nDelegate tracked project code edits to task workers in isolated worktrees. "
            "Use inspection commands (such as git status -sb, git log -n 15 --oneline, git diff) to read state, "
            "and run explicit user-requested housekeeping, temp-file/Docker cleanup, disk checks, or Git remote commands directly yourself."
        )
    elif readonly:
        prompt += "\n\nRead-only: inspect and run permitted checks without editing files."

    evidence_dirs: list[str] = []
    if request.review_evidence_paths and not advisory and request.role != "status":
        for path in request.review_evidence_paths:
            parent = str(path.resolve(strict=True).parent)
            if parent not in evidence_dirs:
                evidence_dirs.append(parent)

    if spec.provider == "codex":
        args = [spec.executable, "--no-daemon"]
        if readonly or not request.allow_subagents:
            args += ["--disable", "multi_agent", "--disable", "multi_agent_v2"]
        if advisory or request.role == "status":
            # Invocation-local settings only; ordinary native Codex and reviewers
            # retain their tools. Empty MCP table and disabled plugins also
            # prevent indirect tool access and recursive orchestration.
            args += ["--disable", "shell_tool", "--disable", "plugins", "--disable", "remote_plugin",
                     "-c", "mcp_servers={}", "-c", 'web_search="disabled"']
        args += ["exec", "--sandbox", "read-only" if readonly and not isolated_review else "workspace-write", "-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"']
        for directory in evidence_dirs:
            args += ["--add-dir", directory]
        # A local plugin gets a qualified server namespace. Disable its stable
        # catalog identity for this worker only; keep all other plugins intact.
        if not advisory and request.role != "status":
            args += ["-c", f'plugins."{_HARNESS_PLUGIN_ID}".enabled=false']
        if not advisory and request.role != "status" and codex_harness_override is not None:
            args += ["-c", codex_harness_override]
        if request.session_id:
            args += ["resume", request.session_id]
        args += ["--json", "--skip-git-repo-check"]
        if spec.model:
            args += ["--model", spec.model]
        if spec.effort:
            args += ["-c", "model_reasoning_effort=" + json.dumps(spec.effort)]
        if request.schema is not None:
            if schema_path is None:
                raise ProviderError("Codex structured output requires a schema file")
            args += ["--output-schema", str(schema_path)]
        args += ["-"]
        return args, prompt.encode()

    if spec.provider == "claude":
        selected_tools = ("Read,Glob,Grep,Bash,WebSearch,WebFetch,Skill" if isolated_review else
                          "Read,Glob,Grep,WebSearch,WebFetch,Skill") if readonly else "Read,Glob,Grep,Edit,Write,Bash,WebSearch,WebFetch,Skill"
        if not readonly and request.allow_subagents:
            selected_tools += ",Agent"
        args = [spec.executable, "--print", "--output-format", "stream-json", "--verbose", "--permission-mode", "plan" if readonly and not isolated_review else "auto", "--tools", selected_tools, "--disallowedTools", f"mcp__{_HARNESS_MCP_NAME}__*"]
        for directory in evidence_dirs:
            args += ["--add-dir", directory]
        if request.role == "status":
            args[args.index("--tools") + 1] = ""
            args += ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands", "--no-session-persistence"]
        if request.interactive_permissions:
            args += ["--input-format", "stream-json", "--permission-prompt-tool", "stdio"]
        else:
            args += ["--permission-prompts", "none"]
        if request.session_id:
            args += ["--resume", request.session_id]
        if spec.model:
            args += ["--model", spec.model]
        if spec.effort:
            args += ["--effort", spec.effort]
        if request.schema is not None:
            args += ["--json-schema", json.dumps(request.schema, separators=(",", ":"))]
        if request.interactive_permissions:
            payload = {"type": "user", "message": {"role": "user", "content": prompt}, "parent_tool_use_id": None, "session_id": "default", "client_composed": True}
            return args, (json.dumps(payload, separators=(",", ":")) + "\n").encode()
        return args, prompt.encode()

    # Antigravity supports NDJSON prompts on stdin. Passing '-' to --print is
    # not its stdin protocol and would send a literal dash to the model.
    settings = _agy_settings(request)
    args = [spec.executable, "--input-format", "stream-json", "--output-format", "stream-json", "--mode", "plan" if request.role == "status" else "auto", "--settings", json.dumps(settings, separators=(",", ":"))]
    if request.role == "status":
        args += ["--sandbox", "--disable-slash-commands"]
    else:
        args.append("--dangerously-skip-permissions")
        if readonly and request.role != "coordinator":
            if isolated_review:
                prompt += "\n\nInspect and verify in this isolated task workspace. Do not change implementation files."
            else:
                prompt += "\n\n" + _AGY_INSPECTION_GUIDANCE
    if request.session_id:
        args += ["--conversation", request.session_id]
    if spec.model:
        args += ["--model", spec.model]
    if spec.effort:
        args += ["--effort", spec.effort]
    if request.schema is not None:
        args += ["--json-schema", json.dumps(request.schema, separators=(",", ":"))]
    payload = {"event": "user", "message": {"content": prompt}}
    return args, (json.dumps(payload, separators=(",", ":")) + "\n").encode()


class _Receipt:
    def __init__(self, spec: ProviderSpec, request: ProviderRequest) -> None:
        self.spec = spec
        self.request = request
        self.session_id = request.session_id
        self.model = spec.model
        self.events: list[dict[str, Any]] = []
        self.denied: list[str] = []
        self.errors: list[str] = []
        self.transient_errors: list[str] = []
        self.text = ""
        self.terminal: dict[str, Any] | None = None
        self.completed = False
        self.data: Any = None

    def add(self, event: dict[str, Any]) -> None:
        self.events.append(event)
        if len(self.events) > _MAX_EVENTS:
            del self.events[0]
        if self.spec.provider == "codex":
            kind = event.get("type")
            if kind == "thread.started":
                self._session(event.get("thread_id"))
            elif kind == "turn.failed":
                self.errors.append(_error_text(event.get("error") or event.get("message") or event))
            elif kind == "error":
                # Codex emits transient {"type": "error", "message": "Reconnecting..."}
                # during stream drops before recovering and emitting turn.completed.
                self.transient_errors.append(_error_text(event.get("error") or event.get("message") or event))
            elif kind == "turn.completed":
                self.completed = True
                self._set_terminal(event)
            item = event.get("item")
            if isinstance(item, dict):
                if kind == "item.completed" and item.get("type") == "agent_message":
                    self.text = str(item.get("text", ""))
                if item.get("error"):
                    self._tool_error(item.get("type", "tool"), item["error"])
                if item.get("type") == "command_execution" and item.get("status") == "failed":
                    message = str(item.get("aggregated_output", ""))
                    if _DENIED.search(message):
                        self.denied.append(message[:512])
            return

        if self.spec.provider == "claude":
            kind = event.get("type")
            self._session(event.get("session_id"))
            if kind == "system" and event.get("subtype") == "init":
                if isinstance(event.get("model"), str):
                    self.model = event["model"]
            if kind == "system" and event.get("subtype") == "permission_denied":
                self.denied.append(str(event.get("tool_name") or event.get("message") or "tool permission denied")[:512])
            if kind == "result":
                self._set_terminal(event)
                self.completed = event.get("subtype") == "success" and event.get("is_error") is not True
                self.text = str(event.get("result", ""))
                self.data = event.get("structured_output")
                self._denials(event.get("permission_denials"))
                if not self.completed:
                    self.errors.append(_error_text(event.get("errors") or event.get("result") or event.get("subtype")))
            return

        kind = event.get("event")
        self._session(event.get("conversation_id"))
        if kind == "init":
            init = event.get("init", {})
            if isinstance(init, dict) and isinstance(init.get("model"), str):
                self.model = init["model"]
        if kind == "step_update":
            update = event.get("step_update", {})
            if isinstance(update, dict):
                self._session(update.get("conversation_id"))
                info = update.get("tool_info")
                if isinstance(info, dict) and info.get("error"):
                    self._tool_error(str(info.get("name") or update.get("tool_name") or "tool"), info["error"])
        if kind == "result":
            result = event.get("result")
            if not isinstance(result, dict):
                self.errors.append("Antigravity result envelope is missing")
                return
            self._set_terminal(result)
            self._session(result.get("conversation_id"))
            self.completed = result.get("status") == "SUCCESS" and not result.get("error")
            self.text = str(result.get("response", ""))
            self.data = result.get("structured_output")
            self._denials(result.get("permission_denials"))
            if not self.completed:
                self.errors.append(_error_text(result.get("error") or result.get("status")))

    def _set_terminal(self, event: dict[str, Any]) -> None:
        if self.terminal is not None:
            self.errors.append("Unexpected duplicate terminal result for one request")
        self.terminal = event

    def _session(self, value: Any) -> None:
        if not isinstance(value, str) or not value:
            return
        if self.session_id is not None and value != self.session_id:
            self.errors.append("Provider returned a different session instead of resuming the requested session")
        self.session_id = value

    def _denials(self, value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                self.denied.append(_error_text(item)[:512])

    def _tool_error(self, name: str, value: Any) -> None:
        message = _error_text(value)
        if _DENIED.search(message):
            self.denied.append(f"{name}: {message}"[:512])

    def finish(self, exit_code: int, stderr: str, stdout: str = "") -> ProviderResult:
        # A soft-denied tool can still be followed by status=SUCCESS and exit 0.
        for line in stderr.splitlines():
            if _DENIED.search(line):
                self.denied.append(line[:512])
        self.denied = list(dict.fromkeys(self.denied))
        detail = dict(provider=self.spec.provider, session_id=self.session_id, exit_code=exit_code, denied_tools=self.denied, stderr=stderr, stdout=stdout or self.text, raw_events=self.events)
        if self.denied and (exit_code or self.errors or not self.completed or self.request.schema is None):
            raise ProviderBlocked("Required tool access was denied: " + "; ".join(self.denied)[:1800], **detail)
        if exit_code or self.errors or not self.completed:
            reason = "; ".join(self.errors or self.transient_errors) or stderr.strip()[-1800:] or "Provider exited without a successful terminal result"
            cls = ProviderBlocked if _BLOCKED.search(reason) else ProviderError
            error = cls(reason, **detail)
            if self.spec.provider == "codex" and re.search(r"workspace.{0,80}(?:out of credits|credits depleted)", reason, re.I):
                error.quota_scope = "provider"
            elif self.spec.provider in {"claude", "agy"} and cls is ProviderBlocked and re.search(
                r"usage limit|quota (?:exceeded|exhausted)|out of credits|credits depleted|5-?hour|weekly limit|account limit",
                reason,
                re.I,
            ) and not re.search(r"model[- ]specific|this model only", reason, re.I):
                error.quota_scope = "provider"
            raise error
        if not self.session_id:
            raise ProviderError("Provider completed without an attributable session ID", **detail)
        if self.request.schema is not None:
            if self.spec.provider == "codex":
                try:
                    self.data = json.loads(self.text)
                except (ValueError, TypeError) as exc:
                    raise ProviderMetadataError("Codex final message is not valid structured JSON", **detail) from exc
            elif self.data is None and self.text.strip().startswith("{"):
                with contextlib.suppress(ValueError, TypeError):
                    parsed = json.loads(self.text)
                    if isinstance(parsed, dict):
                        self.data = parsed
            if not isinstance(self.data, dict):
                raise ProviderMetadataError("Provider did not return the required structured output object", **detail)
            try:
                Draft202012Validator(self.request.schema).validate(self.data)
            except ValidationError as exc:
                path = ".".join(str(p) for p in exc.absolute_path)
                raise ProviderMetadataError(f"Structured output failed validation at {path or '<root>'}: {exc.message}", **detail) from exc
        elif not self.text.strip():
            raise ProviderError("Provider completed without a response", **detail)
        if self.denied and self.data and (self.data.get("status") == "blocked" or self.data.get("verdict") == "blocked" or self.data.get("limitations")):
            raise ProviderBlocked("Required tool access was denied: " + "; ".join(self.denied)[:1800], **detail)
        return ProviderResult(self.spec.provider, self.model, self.session_id, self.text, self.data, exit_code, self.denied, self.events)


def native_usage(provider: str, events: list[dict[str, Any]]) -> dict[str, int] | None:
    """Keep terminal token counts in the vendor's own accounting units.

    Counts are per native invocation, potentially including delegated work.
    Cached-input and reasoning counters have vendor-specific semantics.
    Missing telemetry is unknown, not zero; never estimate subscription cost.
    """
    fields = {
        "input_tokens", "output_tokens", "total_tokens", "cached_input_tokens",
        "cache_read_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
        "cache_write_tokens", "thinking_tokens", "reasoning_tokens", "reasoning_output_tokens",
    }
    for event in reversed(events):
        if provider == "codex" and event.get("type") in {"turn.completed", "turn.failed"}:
            terminal = event
        elif provider == "claude" and event.get("type") == "result":
            terminal = event
        elif provider == "agy" and event.get("event") == "result":
            terminal = event.get("result")
        else:
            continue
        usage = terminal.get("usage") if isinstance(terminal, dict) else None
        if not isinstance(usage, dict):
            return None
        counts = {key: value for key, value in usage.items()
                  if key in fields and type(value) is int and value >= 0}
        return counts or None
    return None


def _error_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)[:4096]


async def _callback(callback: Callable[..., Any] | None, *args: Any) -> None:
    if callback is not None:
        result = callback(*args)
        if inspect.isawaitable(result):
            await result


async def _group_has_live_members(pgid: int) -> bool | None:
    """Resolve Darwin's transient EPERM for an already empty process group."""
    try:
        probe = await asyncio.create_subprocess_exec("/bin/ps", "-axo", "pgid=,stat=", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return None
    try:
        output, _ = await asyncio.wait_for(probe.communicate(), 3)
    except asyncio.TimeoutError:
        probe.kill()
        await probe.wait()
        return None
    if probe.returncode:
        return None
    for line in output.decode(errors="replace").splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] == str(pgid) and not fields[1].startswith("Z"):
            return True
    return False


async def _stop_group(process: asyncio.subprocess.Process) -> None:
    """Terminate the invocation group, including descendants retaining pipes."""
    if os.name == "posix":
        async def send(sig: signal.Signals) -> None:
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                return
            except PermissionError as error:
                # On macOS a just-terminated Codex helper can leave a dying
                # group that returns EPERM instead of ESRCH. Accept only an
                # exited parent and an independently confirmed empty group.
                if process.returncode is not None and await _group_has_live_members(process.pid) is False:
                    return
                raise ProviderBlocked(f"The operating system denied stopping provider process group {process.pid}; worker termination is unconfirmed.") from error
        await send(signal.SIGTERM)
        try:
            await asyncio.wait_for(process.wait(), _STOP_GRACE)
        except asyncio.TimeoutError:
            pass
        # Children may survive after their parent exits. Kill the group even if
        # process.returncode is already set; this group belongs to this launch.
        await send(signal.SIGKILL)
    elif process.returncode is None:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), _STOP_GRACE)
        except asyncio.TimeoutError:
            process.kill()
    try:
        await asyncio.wait_for(process.wait(), _STOP_GRACE)
    except asyncio.TimeoutError:
        pass


async def _auth_preflight(spec: ProviderSpec, cwd: Path, env: dict[str, str], cancel_event: asyncio.Event | None) -> None:
    """Use vendor status commands without reading or copying login secrets."""
    if spec.provider == "agy":
        return  # Its official account client has no separate auth-status verb.
    args = [spec.executable, "login", "status"] if spec.provider == "codex" else [spec.executable, "auth", "status", "--json"]
    process = await asyncio.create_subprocess_exec(*args, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=os.name == "posix")
    communicate = asyncio.create_task(process.communicate())
    cancelled = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
    try:
        waiters = [communicate, *([cancelled] if cancelled else [])]
        done, _ = await asyncio.wait(waiters, timeout=15, return_when=asyncio.FIRST_COMPLETED)
        if cancelled in done:
            raise ProviderCancelled("Cancelled before provider authentication check completed", provider=spec.provider)
        if communicate not in done:
            raise ProviderBlocked("Provider authentication check timed out", provider=spec.provider)
        stdout, stderr = communicate.result()
        if spec.provider == "codex":
            authenticated = process.returncode == 0 and "logged in using chatgpt" in (stdout + stderr).decode(errors="replace").lower()
        else:
            try:
                data = json.loads(stdout)
                authenticated = process.returncode == 0 and data.get("loggedIn") is True and data.get("authMethod") == "claude.ai"
            except (ValueError, AttributeError):
                authenticated = False
        if not authenticated:
            error = ProviderBlocked(f"{spec.provider} must be signed in through its own subscription login. No API billing fallback was attempted.", provider=spec.provider, exit_code=process.returncode)
            error.login_unavailable = True
            raise error
    finally:
        if process.returncode is None:
            await _stop_group(process)
        if not communicate.done():
            communicate.cancel()
        if cancelled is not None:
            cancelled.cancel()
        await asyncio.gather(communicate, *([cancelled] if cancelled else []), return_exceptions=True)


async def _codex_subscription_preflight(spec: ProviderSpec, cancel_event: asyncio.Event | None, on_event: EventCallback | None) -> None:
    # This client has no per-turn credit toggle. Require explicit permission
    # for included usage and an explicitly absent credit pool before launch.
    from .model_catalogue import read_codex_limits
    check = asyncio.create_task(read_codex_limits(spec.executable))
    cancelled = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
    try:
        done, _ = await asyncio.wait([check, *([cancelled] if cancelled else [])], return_when=asyncio.FIRST_COMPLETED)
        if cancelled in done:
            raise ProviderCancelled("Cancelled while checking Codex subscription quota", provider="codex")
        try:
            response = check.result()
        except Exception as error:
            raise ProviderBlocked("Cannot verify Codex subscription limits. No model work was started.", provider="codex") from error
        if response.get("ordinaryUsageAllowed") is not True:
            error = ProviderBlocked("Codex ordinary subscription quota is unavailable or exhausted. Credits, reserve allowances and earned resets were not used.", provider="codex")
            account = response.get("rateLimits")
            if isinstance(account, dict):
                if any(isinstance(account.get(name), dict) for name in ("primary", "secondary")):
                    await _callback(on_event, {"type": "subscription.quota", "provider": "codex", "windows": [{key: value for key, value in account.items() if key in {"limitId", "primary", "secondary", "spendControlReached", "rateLimitReachedType"}}]})
                exhausted = [account.get(name) for name in ("primary", "secondary")
                             if isinstance(account.get(name), dict)
                             and isinstance(account[name].get("usedPercent"), (int, float))
                             and account[name]["usedPercent"] >= 100]
                resets = [window["resetsAt"] for window in exhausted if isinstance(window.get("resetsAt"), (int, float))]
                if resets:
                    error.retry_at_epoch = max(resets)
                if exhausted or account.get("spendControlReached") is True or account.get("rateLimitReachedType"):
                    error.quota_scope = "provider"
            raise error
        account_limits = response.get("rateLimits")
        if not isinstance(account_limits, dict):
            raise ProviderBlocked("Codex returned invalid subscription quota metadata. No model work was started.", provider="codex")
        snapshots = [account_limits]
        buckets = response.get("rateLimitsByLimitId") or {}
        if not isinstance(buckets, dict):
            raise ProviderBlocked("Codex returned invalid subscription quota metadata. No model work was started.", provider="codex")
        for key, snapshot in buckets.items():
            if key == spec.model or (isinstance(snapshot, dict) and snapshot.get("normalModelSlug") == spec.model and spec.model):
                snapshots.append(snapshot)
        snapshots = [snapshot for snapshot in snapshots if isinstance(snapshot, dict)]
        credits = account_limits.get("credits")
        if not isinstance(credits, dict) or credits.get("hasCredits") is not False or credits.get("unlimited") is not False:
            error = ProviderBlocked("Codex credit spending cannot be excluded for this signed-in account. Relay has not started model work; native Codex is unchanged.", provider="codex")
            error.billing_required = True
            raise error
        if not snapshots or not any(isinstance(snapshot.get(window), dict) for snapshot in snapshots for window in ("primary", "secondary")):
            raise ProviderBlocked("Codex did not report an included subscription quota window. No model work was started.", provider="codex")
        exhausted = []
        for snapshot in snapshots:
            windows = [snapshot.get(name) for name in ("primary", "secondary")]
            for window in windows:
                if isinstance(window, dict) and isinstance(window.get("usedPercent"), (int, float)) and window["usedPercent"] >= 100:
                    exhausted.append(window)
            if snapshot.get("spendControlReached") is True or snapshot.get("rateLimitReachedType"):
                exhausted.append({})
        await _callback(on_event, {"type": "subscription.quota", "provider": "codex", "windows": [{key: value for key, value in snapshot.items() if key in {"limitId", "primary", "secondary", "spendControlReached", "rateLimitReachedType"}} for snapshot in snapshots]})
        if exhausted:
            error = ProviderBlocked("Codex included subscription usage limit reached. Credits and earned quota resets were not used.", provider="codex")
            if (
                any(isinstance(account_limits.get(name), dict) and isinstance(account_limits[name].get("usedPercent"), (int, float))
                    and account_limits[name]["usedPercent"] >= 100 for name in ("primary", "secondary"))
                or account_limits.get("spendControlReached") is True
                or bool(account_limits.get("rateLimitReachedType"))
            ):
                error.quota_scope = "provider"
            resets = [window["resetsAt"] for window in exhausted if isinstance(window.get("resetsAt"), (int, float))]
            if resets:
                error.retry_at_epoch = max(resets)
            raise error
    finally:
        if not check.done():
            check.cancel()
        if cancelled:
            cancelled.cancel()
        await asyncio.gather(check, *([cancelled] if cancelled else []), return_exceptions=True)


async def _codex_harness_override(spec: ProviderSpec, cwd: Path, env: dict[str, str], cancel_event: asyncio.Event | None) -> str | None:
    """Disable only this server with a complete, invocation-local transport.

    ``mcp get`` also reports plugin servers absent from config.toml. An enabled-
    only table shadows their transport and fails during bootstrap. Retain the
    required locator, without copying arguments, environment or auth headers.
    """
    process = await asyncio.create_subprocess_exec(spec.executable, "mcp", "get", _HARNESS_MCP_NAME, "--json", cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=os.name == "posix")
    communicate = asyncio.create_task(process.communicate())
    cancelled = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
    try:
        done, _ = await asyncio.wait([communicate, *([cancelled] if cancelled else [])], timeout=15, return_when=asyncio.FIRST_COMPLETED)
        if cancelled in done:
            raise ProviderCancelled("Cancelled while checking the worker tool boundary", provider=spec.provider)
        if communicate not in done:
            raise ProviderBlocked("Codex tool configuration check timed out", provider=spec.provider)
        stdout, stderr = communicate.result()
        if process.returncode == 0:
            try:
                value = json.loads(stdout)
                if isinstance(value, dict) and value.get("name") == _HARNESS_MCP_NAME:
                    transport = value.get("transport")
                    if isinstance(transport, dict):
                        key = {"stdio": "command", "streamable_http": "url"}.get(transport.get("type"))
                        locator = transport.get(key) if key else None
                        if isinstance(locator, str) and locator.strip() and "\x00" not in locator:
                            if key == "url":
                                url = urlsplit(locator)
                                # A disabled connector needs no credentials;
                                # never promote URL credentials into argv.
                                if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
                                    raise ValueError("Unsupported private MCP URL")
                            return f"mcp_servers.{_HARNESS_MCP_NAME}={{enabled=false,{key}=" + json.dumps(locator, ensure_ascii=False) + "}"
            except (ValueError, TypeError):
                pass
        elif f"No MCP server named '{_HARNESS_MCP_NAME}' found" in (stdout + stderr).decode(errors="replace"):
            return None
        raise ProviderBlocked("Cannot verify Codex's harness MCP configuration. Worker launch was stopped to avoid recursive delegation.", provider=spec.provider)
    finally:
        if process.returncode is None:
            await _stop_group(process)
        if not communicate.done():
            communicate.cancel()
        if cancelled is not None:
            cancelled.cancel()
        await asyncio.gather(communicate, *([cancelled] if cancelled else []), return_exceptions=True)


async def invoke(
    spec: ProviderSpec,
    request: ProviderRequest,
    *,
    cancel_event: asyncio.Event | None = None,
    on_process: ProcessCallback | None = None,
    on_event: EventCallback | None = None,
    on_permission: PermissionCallback | None = None,
) -> ProviderResult:
    """Run one attributable turn. Failed and interrupted work is never retried here."""
    cwd = Path(request.cwd).expanduser().resolve(strict=True)
    if not cwd.is_dir():
        raise ProviderError("Provider working directory is not a directory")
    if cancel_event is not None and cancel_event.is_set():
        raise ProviderCancelled("Provider invocation cancelled before launch", provider=spec.provider, session_id=request.session_id)
    if request.schema is not None:
        try:
            Draft202012Validator.check_schema(request.schema)
        except SchemaError as exc:
            raise ProviderError(f"Invalid output schema: {exc.message}") from exc
    env = provider_environment()
    if spec.provider == "agy" and request.role != "implementer":
        # Prevent even read-only Git operations from refreshing the index,
        # launching a pager, fsmonitor hook or configured signature helper.
        env.update(GIT_OPTIONAL_LOCKS="0", GIT_PAGER="cat", GIT_CONFIG_COUNT="4",
                   GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false",
                   GIT_CONFIG_KEY_1="core.hooksPath", GIT_CONFIG_VALUE_1=os.devnull,
                   GIT_CONFIG_KEY_2="log.showSignature", GIT_CONFIG_VALUE_2="false",
                   GIT_CONFIG_KEY_3="status.submoduleSummary", GIT_CONFIG_VALUE_3="false")
    duplex = spec.provider == "claude" and request.interactive_permissions
    if duplex:
        if on_permission is None:
            raise ProviderError("Interactive Claude permissions require an approval callback.")
        env["CLAUDE_CODE_SDK_READS_SESSION_STATE"] = "1"
    receipt = _Receipt(spec, request)
    stdout_tail = bytearray()
    stderr_tail = bytearray()
    process: asyncio.subprocess.Process | None = None
    child_tasks: list[asyncio.Task[Any]] = []
    try:
        with tempfile.TemporaryDirectory(prefix="ai-harness-schema-") as temporary:
            schema_path = Path(temporary) / "response.json"
            if request.schema is not None:
                schema_path.write_text(json.dumps(request.schema), encoding="utf-8")
            args, payload = build_command(spec, request, schema_path)
            await _auth_preflight(spec, cwd, env, cancel_event)
            if spec.provider == "codex":
                await _codex_subscription_preflight(spec, cancel_event, on_event)
                if request.role != "status" and not brief_planner(spec.provider, spec.model, request.role):
                    override = await _codex_harness_override(spec, cwd, env, cancel_event)
                    args, payload = build_command(spec, request, schema_path, codex_harness_override=override)
            if cancel_event is not None and cancel_event.is_set():
                raise ProviderCancelled("Provider invocation cancelled before launch", provider=spec.provider, session_id=request.session_id)
            process = await asyncio.create_subprocess_exec(*args, cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=os.name == "posix", limit=_MAX_LINE)
            await _callback(on_process, process.pid, process.pid)
            assert process.stdin is not None and process.stdout is not None and process.stderr is not None

            writer_lock = asyncio.Lock()
            permission_changed = asyncio.Event()
            permissions: dict[str, asyncio.Task] = {}
            protocol_failure = asyncio.get_running_loop().create_future()
            initialised = asyncio.get_running_loop().create_future()
            init_id = "relay-init-" + uuid.uuid4().hex
            session_state = None
            agent_tasks: set[str] = set()

            async def write_event(event: dict) -> None:
                async with writer_lock:
                    process.stdin.write((json.dumps(event, separators=(",", ":")) + "\n").encode())
                    await process.stdin.drain()

            def close_completed_input() -> None:
                if not duplex or receipt.terminal is None or permissions:
                    return
                if not receipt.completed or (not agent_tasks and session_state in {None, "idle"}):
                    process.stdin.close()

            async def write_prompt() -> None:
                try:
                    if duplex:
                        await write_event({"type": "control_request", "request_id": init_id, "request": {"subtype": "initialize", "hooks": None}})
                        try:
                            await asyncio.wait_for(asyncio.shield(initialised), timeout=60)
                        except asyncio.TimeoutError as error:
                            raise ProviderError("Claude control initialisation timed out", provider=spec.provider) from error
                    async with writer_lock:
                        process.stdin.write(payload)
                        await process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    if duplex and not receipt.completed:
                        raise ProviderError("Claude closed its input before the controlled turn completed", provider=spec.provider)
                finally:
                    if not duplex:
                        process.stdin.close()

            async def permission_reply(request_id: str, permission: dict) -> None:
                try:
                    decision = await on_permission({**permission, "request_id": request_id})
                    if decision.get("behavior") == "allow":
                        # The host can allow precisely this input, never broaden
                        # native permission rules or silently change arguments.
                        if set(decision) != {"behavior", "updatedInput"} or decision["updatedInput"] != permission.get("input", {}):
                            raise ProviderError("An approval may only allow the exact requested tool input")
                    elif decision.get("behavior") == "deny":
                        if set(decision) - {"behavior", "message"}:
                            raise ProviderError("A denial cannot change native permission settings")
                    else:
                        raise ProviderError("Unknown permission decision")
                    await write_event({"type": "control_response", "response": {"subtype": "success", "request_id": request_id, "response": decision}})
                    await _callback(on_event, {"type": "permission_response", "request_id": request_id, "behavior": decision["behavior"]})
                except asyncio.CancelledError:
                    # Native cancellation abandons this request. A late host
                    # answer must never be written to a different tool call.
                    raise
                except Exception as error:
                    if not protocol_failure.done():
                        protocol_failure.set_result(error)
                finally:
                    permissions.pop(request_id, None)
                    permission_changed.set()
                    close_completed_input()

            async def read_stdout() -> None:
                nonlocal session_state, last_activity, terminal_at
                total = 0
                try:
                    while True:
                        try:
                            line = await process.stdout.readline()
                        except (ValueError, asyncio.LimitOverrunError) as exc:
                            raise ProviderError("Provider stream line exceeded its 8 MiB capture bound") from exc
                        if not line:
                            break
                        last_activity = asyncio.get_running_loop().time()
                        total += len(line)
                        if total > _MAX_OUTPUT:
                            raise ProviderError("Provider output exceeded the configured 32 MiB capture bound")
                        stdout_tail.extend(line)
                        if len(stdout_tail) > 8192:
                            del stdout_tail[:-8192]
                        if not line.strip():
                            continue
                        try:
                            event = json.loads(line)
                        except (ValueError, UnicodeDecodeError) as exc:
                            raise ProviderError("Provider emitted invalid JSON on its structured output stream") from exc
                        if not isinstance(event, dict):
                            raise ProviderError("Provider stream event is not a JSON object")
                        if duplex:
                            kind = event.get("type")
                            if kind == "control_response":
                                response = event.get("response", {})
                                if response.get("request_id") == init_id and not initialised.done():
                                    if response.get("subtype") == "success":
                                        initialised.set_result(response.get("response", {}))
                                    else:
                                        initialised.set_exception(ProviderError("Claude rejected control initialisation: " + str(response.get("error", "unknown error"))))
                            elif kind == "control_request":
                                request_id = event.get("request_id")
                                permission = event.get("request", {})
                                if not isinstance(request_id, str) or not isinstance(permission, dict):
                                    raise ProviderError("Malformed native control request")
                                if request_id in permissions:
                                    raise ProviderError("Duplicate native permission request ID")
                                if permission.get("subtype") == "can_use_tool" and isinstance(permission.get("tool_name"), str) and isinstance(permission.get("input"), dict):
                                    job = asyncio.create_task(permission_reply(request_id, permission))
                                    permissions[request_id] = job
                                    child_tasks.append(job)
                                    permission_changed.set()
                                else:
                                    await write_event({"type": "control_response", "response": {"subtype": "error", "request_id": request_id, "error": "Unsupported control request: " + str(permission.get("subtype", "unknown"))}})
                            elif kind == "control_cancel_request":
                                job = permissions.get(event.get("request_id"))
                                if job:
                                    job.cancel()
                                    await asyncio.gather(job, return_exceptions=True)
                            elif kind == "system":
                                subtype = event.get("subtype")
                                if subtype == "session_state_changed":
                                    session_state = event.get("state")
                                elif subtype == "task_started" and event.get("task_type") in {"local_agent", "local_workflow"}:
                                    task_key = event.get("task_id")
                                    if isinstance(task_key, str) and task_key:
                                        agent_tasks.add(task_key)
                                elif subtype == "task_notification" or (subtype == "task_updated" and event.get("patch", {}).get("status") in {"completed", "failed", "stopped", "killed"}):
                                    agent_tasks.discard(event.get("task_id"))
                        receipt.add(event)
                        if receipt.terminal is not None and terminal_at is None:
                            terminal_at = asyncio.get_running_loop().time()
                            terminal_seen.set()
                        await _callback(on_event, event)
                        close_completed_input()
                finally:
                    if duplex and not initialised.done():
                        initialised.set_exception(ProviderError("Claude exited before control initialisation completed"))
                    for job in list(permissions.values()):
                        job.cancel()

            async def read_stderr() -> None:
                while chunk := await process.stderr.read(8192):
                    stderr_tail.extend(chunk)
                    if len(stderr_tail) > 8192:
                        del stderr_tail[:-8192]

            last_activity = asyncio.get_running_loop().time()
            terminal_at: float | None = None
            terminal_seen = asyncio.Event()
            post_terminal_grace = 15.0
            child_tasks = [asyncio.create_task(write_prompt()), asyncio.create_task(read_stdout()), asyncio.create_task(read_stderr()), asyncio.create_task(process.wait())]
            running = asyncio.gather(*child_tasks)
            cancelled = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
            changed = asyncio.create_task(permission_changed.wait()) if duplex else None
            terminal_watcher: asyncio.Task[Any] | None = asyncio.create_task(terminal_seen.wait())
            remaining = float(spec.timeout_seconds) if spec.timeout_seconds is not None else None
            forced_post_terminal = False
            try:
                while True:
                    waiting_for_owner = bool(permissions)
                    started = asyncio.get_running_loop().time()
                    wall_wait = None if waiting_for_owner or remaining is None else max(0.0, remaining)
                    idle_wait = None if waiting_for_owner or spec.idle_timeout_seconds is None else max(0.0, spec.idle_timeout_seconds - (started - last_activity))
                    done_wait = None if waiting_for_owner or terminal_at is None else max(0.0, post_terminal_grace - (started - terminal_at))
                    waits = [w for w in (wall_wait, idle_wait, done_wait) if w is not None]
                    wait_timeout = min(waits) if waits else None
                    wait_set = [running, protocol_failure, *([cancelled] if cancelled else []), *([changed] if changed else []), *([terminal_watcher] if terminal_watcher else [])]
                    done, _ = await asyncio.wait(wait_set, timeout=wait_timeout, return_when=asyncio.FIRST_COMPLETED)
                    now_t = asyncio.get_running_loop().time()
                    if not waiting_for_owner and remaining is not None:
                        remaining -= now_t - started
                    if cancelled in done:
                        raise ProviderCancelled("Provider invocation cancelled", provider=spec.provider, session_id=receipt.session_id)
                    if protocol_failure in done:
                        raise ProviderError("Claude permission transport failed: " + str(protocol_failure.result()), provider=spec.provider, session_id=receipt.session_id)
                    if running in done:
                        await running
                        break
                    if terminal_watcher in done:
                        terminal_watcher = None
                        continue
                    if changed in done:
                        permission_changed.clear()
                        last_activity = now_t
                        changed = asyncio.create_task(permission_changed.wait())
                        continue
                    if terminal_at is not None and not waiting_for_owner and now_t - terminal_at >= post_terminal_grace:
                        if duplex:
                            with contextlib.suppress(Exception):
                                process.stdin.close()
                        forced_post_terminal = True
                        break
                    if remaining is not None and remaining <= 0:
                        raise ProviderError(f"Provider exceeded its {spec.timeout_seconds}s time limit", provider=spec.provider, session_id=receipt.session_id)
                    if spec.idle_timeout_seconds is not None and now_t - last_activity >= spec.idle_timeout_seconds:
                        raise ProviderError(f"Provider produced no output for {spec.idle_timeout_seconds}s (stream stalled)", provider=spec.provider, session_id=receipt.session_id)
            finally:
                for watcher in (cancelled, changed, terminal_watcher):
                    if watcher is not None:
                        watcher.cancel()
                await asyncio.gather(*[watcher for watcher in (cancelled, changed, terminal_watcher) if watcher is not None], return_exceptions=True)
                if not running.done():
                    await _stop_group(process)
                    running.cancel()
                await asyncio.gather(running, return_exceptions=True)
                if initialised.done() and not initialised.cancelled():
                    initialised.exception()
                elif not initialised.done():
                    initialised.cancel()
            exit_code = 0 if (forced_post_terminal and receipt.completed) else (process.returncode if process.returncode is not None else (0 if receipt.completed else 1))
            return receipt.finish(exit_code, stderr_tail.decode(errors="replace"), stdout_tail.decode(errors="replace"))
    except asyncio.CancelledError:
        if process is not None:
            await asyncio.shield(_stop_group(process))
        raise
    except ProviderError as exc:
        exc.provider = exc.provider or spec.provider
        exc.session_id = exc.session_id or receipt.session_id
        exc.raw_events = receipt.events[-128:]
        exc.stderr = exc.stderr or stderr_tail.decode(errors="replace")
        exc.stdout = exc.stdout or stdout_tail.decode(errors="replace")
        raise
    except OSError as exc:
        raise ProviderBlocked(f"Cannot start {spec.provider}: {exc}", provider=spec.provider, session_id=receipt.session_id) from exc
    finally:
        cleanup_error = None
        if process is not None:
            try:
                await _stop_group(process)
            except ProviderError as error:
                error.provider = spec.provider
                error.session_id = receipt.session_id
                error.raw_events = receipt.events[-128:]
                error.stdout = stdout_tail.decode(errors="replace")
                error.stderr = stderr_tail.decode(errors="replace")
                cleanup_error = error
        for task in child_tasks:
            if not task.done():
                task.cancel()
        if child_tasks:
            await asyncio.gather(*child_tasks, return_exceptions=True)
        if cleanup_error is not None:
            raise cleanup_error
