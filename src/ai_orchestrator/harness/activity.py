"""User-visible activity from actual native-client events."""

from __future__ import annotations

import re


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
                    return tool_label(part.get("name", "")), None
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
                    return tool_label(info.get("name") or update.get("tool_name") or ""), None
        if kind == "result":
            return "Finalising the response", None
    return None, None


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
            del call["recent"][:-5]
