"""Stdio MCP facade over the persistent daemon, with no model relay."""

from __future__ import annotations

import asyncio
import base64
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import McpError
from mcp.shared.message import ServerMessageMetadata

from .projects import decode_folder_selection, directory_form
from .service import read_connection


EMBEDDED_ATTACHMENT_LIMIT = 700 * 1024
EMBEDDED_ATTACHMENT_BASE64_LIMIT = ((EMBEDDED_ATTACHMENT_LIMIT + 2) // 3) * 4


def owner_tools() -> list[types.Tool]:
    """Local app controls. They never enter the remotely exposed MCP catalogue."""
    definitions = [
        ("harness_routing_knowledge", "Read Relay's routing knowledge and provider guidance.", {}, [], False),
        ("harness_update_routing", "Save owner-edited routing preferences and guidance for future work.", {
            "expected_revision": {"type": "integer", "minimum": 1},
            "preferences": {"type": "object"},
            "entries": {"type": "array", "items": {"type": "object"}},
        }, ["expected_revision"], True),
        ("harness_refresh_routing", "Refresh local run evidence without inventing provider rankings.", {}, [], True),
        ("harness_refresh_models", "Refresh model and reasoning choices from the owner's configured signed-in clients.", {
            "conversation_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "project_id": {"type": "string", "minLength": 1, "maxLength": 256},
        }, [], True),
        ("harness_pick_folder", "Let the user choose a project folder on their Mac.", {
            "purpose": {"type": "string", "enum": ["open", "parent"]},
            "initial_path": {"type": "string"},
        }, [], False),
        ("harness_open_project", "Open an existing Git project chosen by the local user.", {
            "path": {"type": "string", "minLength": 1}, "name": {"type": "string"},
        }, ["path"], True),
        ("harness_create_project", "Create a new empty local Git project and its initial commit.", {
            "parent_path": {"type": "string", "minLength": 1},
            "name": {"type": "string", "minLength": 1, "maxLength": 256},
            "request_id": {"type": "string", "minLength": 1, "maxLength": 128},
        }, ["parent_path", "name", "request_id"], True),
        ("harness_create_chat", "Start a chat with its own settings. Retry with the same request ID.", {
            "project_id": {"type": ["string", "null"], "minLength": 1},
            "request_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "title": {"type": "string"}, "settings": {"type": "object"},
        }, ["request_id"], True),
        ("harness_attach_conversation_project", "Attach a project to this chat while retaining its conversation.", {
            "conversation_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "project_id": {"type": "string", "minLength": 1, "maxLength": 256},
        }, ["conversation_id", "project_id"], True),
        ("harness_search_conversations", "Search full saved conversation text, titles and projects.", {
            "query": {"type": "string"},
        }, ["query"], False),
        ("harness_retry_message", "Retry the latest permission-blocked message without changing permissions or duplicating the request.", {
            "conversation_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "message_id": {"type": "integer", "minimum": 1},
        }, ["conversation_id", "message_id"], True),
        ("harness_resolve_approval", "Allow or deny the exact pending action once. Does not grant future permissions.", {
            "approval_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "decision": {"type": "string", "enum": ["allow", "deny"]},
        }, ["approval_id", "decision"], True),
        ("harness_upload_attachment", "Attach a file up to 700 KiB from the embedded app. The standalone app and mobile site support larger files.", {
            "name": {"type": "string", "minLength": 1, "maxLength": 255},
            "data": {"type": "string", "contentEncoding": "base64", "maxLength": EMBEDDED_ATTACHMENT_BASE64_LIMIT},
            "content_type": {"type": "string", "maxLength": 255, "default": "application/octet-stream"},
        }, ["name", "data"], True),
        ("harness_task_diff", "Read the current changes in this task's isolated working tree.", {
            "task_id": {"type": "string", "minLength": 1, "maxLength": 256},
        }, ["task_id"], False),
        ("harness_project_files", "List files under a registered project folder.", {
            "project_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "path": {"type": "string", "default": ""},
        }, ["project_id"], False),
        ("harness_project_file", "Read one file within a registered project.", {
            "project_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "path": {"type": "string", "minLength": 1},
        }, ["project_id", "path"], False),
        ("harness_conversation_settings", "Read this chat's agent choices and instructions.", {
            "conversation_id": {"type": "string", "minLength": 1},
        }, ["conversation_id"], False),
        ("harness_update_conversation_settings", "Save agent choices and instructions for this chat only.", {
            "conversation_id": {"type": "string", "minLength": 1},
            "settings": {"type": "object"},
            "expected_revision": {"type": "integer", "minimum": 1},
        }, ["conversation_id", "settings", "expected_revision"], True),
        ("harness_update_conversation_title", "Rename this saved chat.", {
            "conversation_id": {"type": "string", "minLength": 1},
            "title": {"type": "string", "minLength": 1, "maxLength": 256},
        }, ["conversation_id", "title"], True),
    ]
    return [types.Tool(
        name=name, description=description,
        inputSchema={"type": "object", "properties": properties, "required": required, "additionalProperties": False},
        annotations=types.ToolAnnotations(
            readOnlyHint=not writes, destructiveHint=False,
            idempotentHint=not writes and name != "harness_pick_folder", openWorldHint=name == "harness_refresh_models",
        ),
        _meta={"ui": {"visibility": ["app"]}},
    ) for name, description, properties, required, writes in definitions]


async def owner_action(data_dir: Path, name: str, arguments: dict) -> types.CallToolResult:
    if name == "harness_upload_attachment" and isinstance(arguments.get("data"), str) and len(arguments["data"]) > EMBEDDED_ATTACHMENT_BASE64_LIMIT:
        return types.CallToolResult(content=[types.TextContent(type="text", text="The embedded Relay app accepts attachments up to 700 KiB. Use the standalone app or mobile site for a larger file.")], isError=True)
    url, token = read_connection(data_dir)
    timeout = 180 if name == "harness_pick_folder" else 90 if name in {"harness_create_project", "harness_refresh_models", "harness_create_chat", "harness_conversation_settings", "harness_update_conversation_settings"} else 45
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, timeout=timeout, trust_env=False) as http:
        response = await http.post(url + "/api/tools/" + name, json=arguments)
    payload = response.json()
    if not response.is_success:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=payload.get("error", "Relay could not save this change."))],
            isError=True,
        )
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(payload))],
        structuredContent=payload, isError=False,
    )


async def native_folder_selection(session, request_id, arguments: dict) -> dict | None:
    """Use the advertised host picker; cancellation never opens another dialog."""
    parameters = session.client_params
    capabilities = parameters.capabilities.model_dump(by_alias=True) if parameters else {}
    supported = any(
        isinstance(capabilities.get(field), dict)
        and isinstance(capabilities[field].get("openai/elicitation"), dict)
        and "form" in capabilities[field]["openai/elicitation"]
        and capabilities[field]["openai/elicitation"]["form"] is not False
        and capabilities[field]["openai/elicitation"]["form"] is not None
        for field in ("extensions", "experimental")
    )
    if not supported:
        return None
    if set(arguments) - {"purpose", "initial_path"}:
        raise ValueError("Only the folder purpose and starting location are accepted.")
    purpose = arguments.get("purpose", "open")
    if purpose not in {"open", "parent"}:
        raise ValueError("Choose a project folder or a parent folder.")
    try:
        result = await session.send_request(
            types.Request(method="openai/elicitation/create", params=types.ElicitRequestFormParams(**directory_form(purpose))),
            types.ElicitResult,
            request_read_timeout_seconds=timedelta(seconds=150),
            metadata=ServerMessageMetadata(related_request_id=request_id),
        )
    except McpError as error:
        if error.error.code == -32601:
            return None
        raise
    return decode_folder_selection(result)


@asynccontextmanager
async def daemon_session(data_dir: Path):
    """Reconnect per operation so daemon restarts do not strand the stdio host."""
    url, token = read_connection(data_dir)
    async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, timeout=45, trust_env=False) as http:
        async with streamable_http_client(url + "/mcp", http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


def build_bridge(data_dir: Path, *, session_factory=daemon_session, owner_handler=owner_action) -> Server:
    icon = types.Icon(
        src="data:image/png;base64," + base64.b64encode((Path(__file__).parent / "web" / "relay.png").read_bytes()).decode("ascii"),
        mimeType="image/png", sizes=["256x256"],
    )
    server = Server("Relay", version="1.3.0", icons=[icon], instructions="Use the persistent harness tools for registered projects. Required worker, review and check results are recorded by the controller; a started or blocked task is not completed.")
    local_tools = owner_tools()
    local_names = {tool.name for tool in local_tools}

    @server.list_tools()
    async def list_tools(request: types.ListToolsRequest) -> types.ListToolsResult:
        async with session_factory(data_dir) as session:
            cursor = request.params.cursor if request.params else None
            result = await session.list_tools(cursor=cursor)
            if cursor is None:
                result = result.model_copy(update={"tools": [*result.tools, *local_tools]})
            return result

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict) -> types.CallToolResult:
        if name == "harness_pick_folder":
            context = server.request_context
            picked = await native_folder_selection(context.session, context.request_id, arguments)
            if picked is not None:
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=json.dumps(picked))],
                    structuredContent=picked, isError=False,
                )
        if name in local_names:
            return await owner_handler(data_dir, name, arguments)
        async with session_factory(data_dir) as session:
            # Returning the native result preserves structuredContent, UI metadata
            # and isError. Serialising it to text would break MCP Apps.
            return await session.call_tool(name, arguments)

    @server.list_resources()
    async def list_resources(request: types.ListResourcesRequest) -> types.ListResourcesResult:
        async with session_factory(data_dir) as session:
            return await session.list_resources(cursor=request.params.cursor if request.params else None)

    # This SDK's templates decorator still accepts only a zero-argument list.
    # Forward the typed result to retain pagination and metadata.
    async def list_resource_templates(request: types.ListResourceTemplatesRequest) -> types.ServerResult:
        async with session_factory(data_dir) as session:
            return types.ServerResult(await session.list_resource_templates(cursor=request.params.cursor if request.params else None))
    server.request_handlers[types.ListResourceTemplatesRequest] = list_resource_templates

    # The low-level read_resource decorator rebuilds resource responses. Forward
    # the protocol object directly to preserve resource-level and result _meta.
    async def read_resource(request: types.ReadResourceRequest) -> types.ServerResult:
        async with session_factory(data_dir) as session:
            return types.ServerResult(await session.read_resource(request.params.uri))
    server.request_handlers[types.ReadResourceRequest] = read_resource
    return server


async def serve_stdio(data_dir: Path) -> None:
    server = build_bridge(data_dir)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main(data_dir: Path) -> None:
    asyncio.run(serve_stdio(data_dir))
