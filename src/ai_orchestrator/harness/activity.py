"""User-visible activity from actual native-client events."""

from __future__ import annotations

import re
from datetime import datetime, timezone


def tool_label(name: str) -> str:
    name = str(name).lower()
    if name in {"read", "read_file", "view_file", "view_file_outline"}:
        return "Reading project files"
    if name in {"glob", "grep", "find_by_name", "grep_search", "list_dir", "list_directory", "search_files"}:
        return "Searching project files"
    if name in {"bash", "run_command", "command_execution", "shell", "terminal"}:
        return "Running a command"
    if name in {"edit", "write", "write_file", "replace_file_content", "multi_replace_file_content", "file_change", "apply_patch"}:
        return "Updating files"
    if name in {"web_search", "websearch", "search_web", "read_url", "webfetch", "browse_web", "read_url_content"}:
        return "Retrieving external information"
    if name in {"agent", "collab_tool_call", "spawn_agent", "wait"}:
        return "Coordinating a delegated task"
    if name.startswith("mcp__") or name == "mcp_tool_call":
        return "Using a connected tool"
    return "Using a native tool"


_SECRET_HINT = re.compile(r"(?:token|secret|password|passwd|api[_-]?key|authorization|bearer|cookie|private[_-]?key)", re.I)


def _short_path(raw: str) -> str:
    parts = [p for p in str(raw).replace("\\", "/").split("/") if p]
    if not parts:
        return ""
    return "/".join(parts[-2:]) if len(parts) > 1 else parts[-1]


def _tool_detail(name: str, payload: object) -> str:
    base = tool_label(name)
    if not isinstance(payload, dict):
        return base
    lower = str(name).lower()
    if lower in {"read", "read_file", "view_file", "view_file_outline"}:
        path = payload.get("file_path") or payload.get("path") or payload.get("AbsolutePath")
        short = _short_path(path) if isinstance(path, str) else ""
        return f"Reading {short}" if short else base
    if lower in {"edit", "write", "write_file", "replace_file_content", "multi_replace_file_content"}:
        path = payload.get("file_path") or payload.get("path") or payload.get("TargetFile")
        short = _short_path(path) if isinstance(path, str) else ""
        return f"Updating {short}" if short else base
    if lower in {"glob", "grep", "find_by_name", "grep_search", "search_files"}:
        pattern = payload.get("pattern") or payload.get("Query") or payload.get("Pattern")
        if isinstance(pattern, str) and pattern.strip() and not _SECRET_HINT.search(pattern):
            text = " ".join(pattern.split())[:52]
            return f"Searching: {text}"
        return base
    if lower in {"bash", "run_command", "command_execution", "shell", "terminal"}:
        cmd = payload.get("command") or payload.get("CommandLine")
        if isinstance(cmd, str) and cmd.strip() and not _SECRET_HINT.search(cmd):
            first = " ".join(cmd.strip().splitlines()[0].split())
            if len(first) > 72:
                first = first[:71].rstrip() + "…"
            return f"Running: {first}"
        return base
    return base


def activity_event(provider: str, event: dict) -> tuple[str | None, str | None]:
    """Return a display label and an observed model ID, if reported."""
    kind = event.get("type") or event.get("event")
    if kind == "subscription.quota":
        return "Checked included subscription usage", None
    if provider == "codex":
        item = event.get("item")
        if isinstance(item, dict):
            item_type = item.get("type")
            if item_type in {"command_execution", "file_change", "web_search", "mcp_tool_call", "collab_tool_call"} and kind in {"item.started", "item.completed"}:
                if kind == "item.completed":
                    if item_type == "command_execution" and isinstance(item.get("exit_code"), int):
                        return "Command finished (exit %d)" % item["exit_code"], None
                    return "Tool returned a result", None
                if item_type == "command_execution" and isinstance(item.get("command"), str):
                    return _tool_detail(item_type, {"command": item["command"]}), None
                if item_type == "file_change" and isinstance(item.get("changes"), list) and item["changes"]:
                    first = item["changes"][0]
                    path = first.get("path") if isinstance(first, dict) else None
                    if isinstance(path, str):
                        return _tool_detail("edit", {"path": path}), None
                return tool_label(item_type), None
            if item_type == "agent_message" and kind == "item.completed":
                return "Received a response", None
        if kind == "thread.started":
            return "Native session connected", None
        if kind == "turn.completed":
            return "Finalising the response", None
        if kind in {"turn.failed", "error"}:
            return "Provider reported an error", None
    elif provider == "claude":
        if kind == "system" and event.get("subtype") == "init":
            return "Native session connected", event.get("model")
        message = event.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), list):
            for part in message["content"]:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "tool_use":
                    return _tool_detail(part.get("name", ""), part.get("input")), None
                if part.get("type") == "tool_result":
                    return "Tool returned a result", None
                if part.get("type") == "text" and kind == "assistant":
                    return "Received response output", None
        if kind == "result":
            return "Finalising the response", None
    elif provider == "agy":
        if kind == "init":
            init = event.get("init") or {}
            return "Native session connected", init.get("model") if isinstance(init, dict) else None
        if kind == "step_update":
            update = event.get("step_update") or {}
            if isinstance(update, dict):
                info = update.get("tool_info")
                if isinstance(info, dict):
                    if info.get("error"):
                        return "Tool reported an error", None
                    if info.get("output") is not None:
                        return "Tool returned a result", None
                    return _tool_detail(info.get("name") or update.get("tool_name") or "", info.get("input")), None
        if kind == "result":
            return "Finalising the response", None
    return None, None



def activity_detail(provider: str, event: dict) -> str | None:
    """Retain a short visible worker update, never reasoning or tool output."""
    kind = event.get("type") or event.get("event")
    if provider == "codex" and kind == "item.completed":
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "agent_message":
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                return text.strip()[:600]
    if provider == "claude" and kind == "assistant":
        message = event.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), list):
            for part in message["content"]:
                if isinstance(part, dict) and part.get("type") == "text":
                    text = part.get("text")
                    if isinstance(text, str) and text.strip():
                        return text.strip()[:600]
    return None


def record_activity(call: dict, label: str | None, timestamp: str, model: str | None = None) -> None:
    call["last_update_at"] = timestamp
    call["updates"] += 1
    # Model IDs are protocol metadata; reject arbitrary free-form strings.
    if isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9._:/-]+", model):
        call["observed_model"] = model
    if label:
        call["label"] = label
        if call["recent"] and call["recent"][-1]["label"] == label:
            call["recent"][-1]["count"] += 1
            call["recent"][-1]["at"] = timestamp
        else:
            call["recent"].append({"label": label, "at": timestamp, "count": 1})
            # A brief visible activity summary, not a limit on worker execution.
            del call["recent"][:-8]


# Recognise standalone status enquiries for the independent read-only turn.
# Compound instructions and substantive follow-ups remain conversational turns.
_SUBJECT = r"(?:it|this(?: thing| task| work)?|the (?:current )?(?:task|work|implementation|job|process|agent|worker)|you|we|they|neon|gemini|astra|sol|sonnet|opus|fable|terra)"
_PROGRESS_QUESTIONS = (
    r"(?:any (?:progress|updates?)|(?:current )?(?:task )?(?:status|progress)(?: update)?|(?:a )?(?:status|progress) update)",
    rf"how (?:is|are|has) {_SUBJECT} (?:going|doing|progressing|coming along|been doing)",
    rf"how far along (?:is|are) {_SUBJECT}",
    rf"what (?:is|are) {_SUBJECT} (?:actually |currently )?doing(?: right now| now)?",
    r"what (?:exactly )?(?:is|has been) (?:being )?done(?: so far| right now| now)?",
    r"what (?:is happening|has happened)(?: right now| so far| now)",
    r"what (?:is|remains) (?:left|remaining)(?: to do| to be done)?",
    r"what (?:is|are) (?:the )?(?:current )?(?:status|progress|blockers?|remaining work)(?: of (?:this|the current|the) task)?",
    r"how much (?:work )?is left(?: to do)?",
    rf"(?:is|are) {_SUBJECT} (?:still )?(?:running|working|going|active|stuck|blocked|paused|finished|done|complete)",
    rf"(?:has|have|did) {_SUBJECT} (?:stop(?:ped)?|finish(?:ed)?|stall(?:ed)?|pause(?:d)?|complete(?:d)?)",
    rf"why (?:is|are) {_SUBJECT} (?:blocked|paused|stuck)",
    rf"why did {_SUBJECT} stop(?: though)?",
    rf"why (?:is|are) {_SUBJECT} taking so long",
    r"what (?:the (?:fuck|hell) )?(?:is|are) (?:actually |currently )?going on(?: right now| now)?",
    r"qu[eé] (?:est[aá] (?:pasando|ocurriendo)|pasa)(?: (?:ahora|ahora mismo))?",
    r"(?:o )?qu[eê] (?:est[aá] (?:acontecendo|a acontecer)|t[aá] acontecendo)(?: agora)?",
)


def progress_enquiry(message: str) -> bool:
    """Recognise only clear status questions, never an action mixed with one."""
    text = " ".join(message.lower().replace("’", "'").split())
    text = re.sub(r"\b(how|what|it)'s\b", r"\1 is", text)
    # The previously recommended explicit read-only qualifier is optional.
    text = re.sub(r"\s+this is a read-only (?:status|progress) (?:enquiry|inquiry)\.?(?:\s+do not steer, interrupt or change the ongoing work\.?)?$", "", text)
    text = re.sub(r"^(?:(?:hey|hi|hello|neon|gemini|relay)[,!: ]+)+", "", text)
    text = re.sub(r"^(?:(?:can|could|would) you (?:please )?)?(?:give|show|tell) me (?:an? |the )?", "", text)
    text = re.sub(r"^(?:please |just )+", "", text)
    text = re.sub(r"[, ]+please[?.!]*$", "", text)
    text = text.removeprefix("¿").strip().rstrip(" ?.!")
    # Only the complete remaining utterance may match. Do not discard other
    # clauses such as "and then resume it" or a user's approval.
    return any(re.fullmatch(pattern, text) for pattern in _PROGRESS_QUESTIONS)


def activity_age(timestamp: str, as_of: str) -> str:
    """Describe elapsed time, not inferred CPU activity or sleep."""
    try:
        event = datetime.fromisoformat(timestamp).astimezone(timezone.utc)
        minutes = max(0, int((datetime.fromisoformat(as_of) - event).total_seconds() // 60))
    except (TypeError, ValueError):
        return timestamp or "time not recorded"
    elapsed = "less than a minute ago" if not minutes else f"{minutes} min ago" if minutes < 60 else f"{minutes // 60}h {minutes % 60:02d}m ago"
    return f"{elapsed} ({event:%d %b, %H:%M} UTC)"
