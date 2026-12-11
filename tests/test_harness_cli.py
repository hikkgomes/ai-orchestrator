"""Client, service and MCP facade boundaries without starting model work."""

import json
import os
import plistlib
import stat
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import anyio
import httpx
import pytest
from click.testing import CliRunner
from mcp import ClientSession, types
from mcp.shared.exceptions import McpError

from ai_orchestrator.harness import bridge, cli, service


TOKEN = "private-local-credential-" + "x" * 32


@pytest.mark.anyio
@pytest.mark.parametrize("field", ["extensions", "experimental"])
async def test_native_folder_picker_uses_advertised_directory_form(tmp_path, field):
    class Host:
        client_params = SimpleNamespace(capabilities=types.ClientCapabilities(**{field: {"openai/elicitation": {"form": {}}}}))

        async def send_request(self, request, result_type, **kwargs):
            value = request.model_dump(by_alias=True, exclude_none=True)
            assert value["method"] == "openai/elicitation/create"
            resource = value["params"]["requestedSchema"]["properties"]["directory"]
            assert resource["x-openai-input"]["userOptions"]["kind"] == "directory"
            assert kwargs["request_read_timeout_seconds"] == timedelta(seconds=150)
            assert kwargs["metadata"].related_request_id == "click-1"
            return result_type(action="accept", content={"directory": tmp_path.as_uri()})

    result = await bridge.native_folder_selection(Host(), "click-1", {"purpose": "open"})
    assert result == {"status": "selected", "path": str(tmp_path.resolve())}


@pytest.mark.anyio
async def test_native_picker_cancel_is_not_a_fallback_and_denial_is_not_bypassed():
    class Host:
        client_params = SimpleNamespace(capabilities=types.ClientCapabilities(extensions={"openai/elicitation": {"form": {}}}))
        response = types.ElicitResult(action="cancel")

        async def send_request(self, *args, **kwargs):
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

    host = Host()
    assert await bridge.native_folder_selection(host, 1, {}) == {"status": "cancelled"}
    host.response = McpError(types.ErrorData(code=-32601, message="Method not found"))
    assert await bridge.native_folder_selection(host, 1, {}) is None
    host.response = McpError(types.ErrorData(code=-32603, message="Permission denied"))
    with pytest.raises(McpError, match="Permission denied"):
        await bridge.native_folder_selection(host, 1, {})
    host.client_params = SimpleNamespace(capabilities=types.ClientCapabilities())
    assert await bridge.native_folder_selection(host, 1, {}) is None


def connection(tmp_path):
    service.write_connection(tmp_path, "127.0.0.1", 8765)
    service.atomic_private_write(tmp_path / "auth-token", TOKEN.encode())
    return tmp_path


class FakeClient:
    url = "http://127.0.0.1:8765"
    token = TOKEN

    def __init__(self):
        self.calls = []
        self.projects = [{"id": "p1", "name": "one", "path": "/projects/one"}]

    def tool(self, name, **arguments):
        self.calls.append((name, arguments))
        if name == "harness_list_projects":
            return {"projects": self.projects}
        if name == "harness_create_conversation":
            return {"id": "c1", "provider": "agy"}
        if name == "harness_send_message":
            return {"conversation_id": "c1", "message_id": 9, "status": "queued"}
        if name == "harness_conversation":
            return {"id": "c1", "provider": "agy", "messages": [
                {"id": 8, "role": "assistant", "status": "completed", "content": "Earlier answer"},
                {"id": 9, "role": "user", "status": "completed", "content": "Hello"},
                {"id": 10, "role": "assistant", "status": "completed", "content": "Direct Gemini reply"},
            ]}
        return {"id": "t1", "status": "queued", "arguments": arguments}

    def request(self, path, arguments=None, *, method="POST"):
        self.calls.append((path, arguments, method))
        return {"status": "ok"}


@pytest.fixture
def fake_client(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(cli, "_client", lambda _: client)
    return client


def test_missing_daemon_is_clear_and_has_no_stack_trace(tmp_path):
    result = CliRunner().invoke(cli.main, ["--data-dir", str(tmp_path), "status"])
    assert result.exit_code == 1
    assert "orch install-service" in result.output
    assert "Traceback" not in result.output


def test_open_uses_fragment_and_does_not_print_private_token(fake_client, monkeypatch):
    opened = []
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: opened.append(url) or True)
    result = CliRunner().invoke(cli.main, [])
    assert result.exit_code == 0, result.output
    assert fake_client.calls == [("/health", None, "GET")]
    parts = urlsplit(opened[0])
    assert parts.fragment == "token=" + TOKEN
    assert parts.query == "" and parts.path == "/"
    assert TOKEN not in result.output


def test_local_api_attaches_auth_without_proxy_environment(tmp_path, monkeypatch):
    seen = []
    original = httpx.Client

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"projects": []})

    def client_factory(**kwargs):
        assert kwargs["trust_env"] is False
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(cli.httpx, "Client", client_factory)
    result = cli.ApiClient(connection(tmp_path)).tool("harness_list_projects")
    assert result == {"projects": []}
    assert str(seen[0].url) == "http://127.0.0.1:8765/api/tools/harness_list_projects"
    assert seen[0].headers["Authorization"] == "Bearer " + TOKEN
    assert seen[0].content == b"{}"


@pytest.mark.parametrize("status,payload", [(500, []), (502, "not-json")])
def test_malformed_daemon_error_is_safe(tmp_path, monkeypatch, status, payload):
    original = httpx.Client
    def handler(request):
        return httpx.Response(status, json=payload) if isinstance(payload, list) else httpx.Response(status, text=payload)
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    with pytest.raises(service.ServiceError, match="invalid"):
        cli.ApiClient(connection(tmp_path)).tool("harness_task", task_id="t1")


def test_start_uses_daemon_and_exact_plan(fake_client, tmp_path):
    units = [{"title": "First", "goal": "Fix bug", "checks": [["python", "-m", "pytest"]]}]
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"units": units}))
    result = CliRunner().invoke(cli.main, ["run", "Fix bug", "--project", "one", "--plan", str(plan), "--request-id", "same-request"])
    assert result.exit_code == 0, result.output
    assert fake_client.calls[-1] == ("harness_start_task", {"project_id": "p1", "goal": "Fix bug", "units": units, "request_id": "same-request"})
    plan.write_text("{}")
    before = len(fake_client.calls)
    result = CliRunner().invoke(cli.main, ["run", "Fix bug", "--plan", str(plan)])
    assert result.exit_code == 1 and "non-empty" in result.output
    assert len(fake_client.calls) == before


def test_project_selection_rejects_ambiguous_names(fake_client):
    fake_client.projects.append({"id": "p2", "name": "one", "path": "/projects/two"})
    with pytest.raises(service.ServiceError, match="ambiguous"):
        cli._project(fake_client, "one")
    assert cli._project(fake_client, "p2") == "p2"
    assert cli._project(fake_client, "/projects/one") == "p1"


@pytest.mark.parametrize("command,tool", [("cancel", "harness_cancel_task"), ("resume", "harness_resume_task"), ("integrate", "harness_integrate_task"), ("task", "harness_task")])
def test_task_commands_only_dispatch_to_shared_daemon(fake_client, command, tool):
    result = CliRunner().invoke(cli.main, [command, "exact-task"])
    assert result.exit_code == 0, result.output
    assert fake_client.calls == [(tool, {"task_id": "exact-task"})]


def test_steer_and_event_cursor_are_preserved(fake_client):
    result = CliRunner().invoke(cli.main, ["steer", "t1", "Keep original goal", "--request-id", "steer-1"])
    assert result.exit_code == 0, result.output
    assert fake_client.calls[-1] == ("harness_steer_task", {"task_id": "t1", "message": "Keep original goal", "request_id": "steer-1"})
    result = CliRunner().invoke(cli.main, ["events", "--after", "31", "--task", "t1", "--conversation", "c1"])
    assert result.exit_code == 0, result.output
    assert fake_client.calls[-1] == ("harness_events", {"after": 31, "task_id": "t1", "conversation_id": "c1"})


def test_chat_uses_exact_conversation_and_prints_direct_reply(fake_client):
    result = CliRunner().invoke(cli.main, ["chat", "--conversation", "c1", "Hello"])
    assert result.exit_code == 0, result.output
    assert "Direct Gemini reply" in result.output and "Earlier answer" not in result.output
    assert all(call[0] != "harness_create_conversation" for call in fake_client.calls)
    sent = next(args for name, args in fake_client.calls if name == "harness_send_message")
    assert sent["conversation_id"] == "c1" and sent["message"] == "Hello" and sent["request_id"]


def test_connection_storage_is_private_and_rejects_remote_address(tmp_path):
    connection(tmp_path)
    assert service.read_connection(tmp_path) == ("http://127.0.0.1:8765", TOKEN)
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "server.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "auth-token").stat().st_mode) == 0o600
    assert TOKEN not in (tmp_path / "server.json").read_text()
    (tmp_path / "server.json").write_text(json.dumps({"host": "remote.example", "port": 443}))
    with pytest.raises(service.ServiceError, match="not configured"):
        service.read_connection(tmp_path)
    with pytest.raises(service.ServiceError, match="loopback"):
        service.write_connection(tmp_path, "0.0.0.0", 8765)


@pytest.fixture
def mac_account(tmp_path, monkeypatch):
    home = tmp_path / "account"
    home.mkdir()
    monkeypatch.setattr(service.sys, "platform", "darwin")
    monkeypatch.setattr(service, "_account_home", lambda: (home, "account"))
    monkeypatch.setenv("HOME", str(tmp_path / "connector-sandbox"))
    return home


def test_launchagent_uses_real_home_and_selected_claude_wrapper(mac_account, tmp_path):
    data = tmp_path / "data"
    path, settings = service.launch_agent(data, config_path=data / "custom.toml", port=9988, public_url="https://harness.example")
    assert path == mac_account / "Library/LaunchAgents" / (service.LABEL + ".plist")
    assert settings["ProgramArguments"] == [sys.executable, "-m", "ai_orchestrator.harness.cli", "--data-dir", str(data), "--config", str(data / "custom.toml"), "serve", "--host", "127.0.0.1", "--port", "9988", "--public-url", "https://harness.example"]
    env = settings["EnvironmentVariables"]
    assert env["HOME"] == str(mac_account) and env["USER"] == "account"
    assert env["PATH"].split(":")[0] == str(mac_account / ".config/claude-account-routing/bin")
    assert not any("KEY" in key or "TOKEN" in key for key in env)
    assert settings["StandardErrorPath"] == str(data / "logs/daemon.stderr.log")


def test_service_install_is_idempotent_and_removal_retains_state(mac_account, tmp_path, monkeypatch):
    calls = []
    loaded = False
    def launchctl(*args, check=True):
        nonlocal loaded
        calls.append(args)
        code = 0
        if args[0] == "print":
            code = 0 if loaded else 1
        elif args[0] == "bootstrap":
            loaded = True
        elif args[0] == "bootout":
            loaded = False
        return subprocess.CompletedProcess(args, code, "", "")
    monkeypatch.setattr(service, "_launchctl", launchctl)
    data = tmp_path / "data"
    path = service.install_service(data)
    assert path.exists() and loaded
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE((data / "logs/daemon.stdout.log").stat().st_mode) == 0o600
    (data / "preserved-state").write_text("durable")
    calls.clear()
    service.install_service(data)
    assert calls == [("print", f"gui/{os.getuid()}/{service.LABEL}")]
    service.uninstall_service()
    assert not path.exists() and not loaded
    assert (data / "preserved-state").read_text() == "durable"
    assert calls[-1] == ("bootout", f"gui/{os.getuid()}/{service.LABEL}")


def test_service_does_not_replace_unrelated_launchagent(mac_account, tmp_path, monkeypatch):
    path, _ = service.launch_agent(tmp_path / "data")
    path.parent.mkdir(parents=True)
    original = plistlib.dumps({"Label": "unrelated.service"})
    path.write_bytes(original)
    monkeypatch.setattr(service, "_launchctl", lambda *a, **k: pytest.fail("must not touch launchctl"))
    with pytest.raises(service.ServiceError, match="another service"):
        service.install_service(tmp_path / "data")
    with pytest.raises(service.ServiceError, match="another service"):
        service.uninstall_service()
    assert path.read_bytes() == original


def test_doctor_checks_configured_executables_without_model_calls(tmp_path, fake_client, monkeypatch):
    from ai_orchestrator.harness import providers
    invocations = []
    def run(argv, **kwargs):
        invocations.append(argv)
        assert argv[-1] == "--version"
        assert "OPENAI_API_KEY" not in kwargs["env"]
        return subprocess.CompletedProcess(argv, 0, "client 1.5.23\n", "")
    async def preflight(spec, cwd, env, cancel):
        invocations.append([spec.executable, "official-auth-status"])
        if spec.provider == "claude":
            raise providers.ProviderBlocked("Selected Claude profile is signed out.")
    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr(cli.shutil, "which", lambda exe, path=None: exe)
    monkeypatch.setattr(providers, "_auth_preflight", preflight)
    monkeypatch.setenv("OPENAI_API_KEY", "must-never-be-forwarded")
    config = tmp_path / "custom.toml"
    config.write_text('[providers.claude]\nexecutable="/selected/profile-wrapper"\n')
    result = CliRunner().invoke(cli.main, ["--config", str(config), "doctor", "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["providers"]["agy"]["authentication"]["status"] == "not_probed"
    assert report["providers"]["codex"]["authentication"]["status"] == "subscription"
    assert report["providers"]["claude"]["authentication"]["status"] == "blocked"
    assert ["/selected/profile-wrapper", "official-auth-status"] in invocations
    assert ["agy", "official-auth-status"] not in invocations
    assert report["daemon"]["status"] == "running"
    assert TOKEN not in result.output and "must-never-be-forwarded" not in result.output


def test_doctor_reports_missing_client_without_attempting_execution(monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: pytest.fail("must not execute missing client"))
    result = cli._provider_diagnostic("claude", {"executable": "/absent/claude"})
    assert result["available"] is False
    assert result["authentication"]["status"] == "unavailable"


@pytest.mark.asyncio
async def test_mcp_bridge_preserves_protocol_and_ui_metadata_over_real_session(tmp_path):
    calls = []
    ui = {"ui": {"resourceUri": "ui://harness/workspace/v1.html"}, "openai/ui": {"entrypoints": [{"type": "global"}]}}
    tool = types.Tool(name="harness_open_workspace", inputSchema={"type": "object"}, _meta=ui)
    text = types.TextResourceContents(uri="ui://harness/workspace/v1.html", mimeType="text/html;profile=mcp-app", text="<html>Workspace</html>", _meta={"ui": {"prefersBorder": True}})

    class Remote:
        async def list_tools(self, cursor=None):
            calls.append(("list_tools", cursor))
            message_tool = types.Tool(name="harness_send_message", inputSchema={"type": "object"})
            return types.ListToolsResult(tools=[tool, message_tool], nextCursor="tools-next", _meta={"source": "daemon"})

        async def call_tool(self, name, arguments):
            calls.append(("call_tool", name, arguments))
            return types.CallToolResult(content=[types.TextContent(type="text", text="queued")], structuredContent={"status": "queued", "task_id": "t1"}, _meta={"receipt": "original"}, isError=False)

        async def list_resources(self, cursor=None):
            calls.append(("list_resources", cursor))
            return types.ListResourcesResult(resources=[types.Resource(uri=text.uri, name="Harness", mimeType=text.mimeType, _meta=ui)], nextCursor="resources-next", _meta={"preserved": True})

        async def list_resource_templates(self, cursor=None):
            calls.append(("list_templates", cursor))
            return types.ListResourceTemplatesResult(resourceTemplates=[], nextCursor="templates-next", _meta={"preserved": True})

        async def read_resource(self, uri):
            calls.append(("read_resource", str(uri)))
            return types.ReadResourceResult(contents=[text], _meta={"result": "resource metadata"})

    @asynccontextmanager
    async def factory(data_dir):
        assert data_dir == tmp_path
        yield Remote()

    async def owner_handler(data_dir, name, arguments):
        assert data_dir == tmp_path
        calls.append(("owner", name, arguments))
        return types.CallToolResult(content=[], structuredContent={"revision": 2}, isError=False)

    server = bridge.build_bridge(tmp_path, session_factory=factory, owner_handler=owner_handler)
    client_write, server_read = anyio.create_memory_object_stream(10)
    server_write, client_read = anyio.create_memory_object_stream(10)
    async with anyio.create_task_group() as group:
        group.start_soon(server.run, server_read, server_write, server.create_initialization_options())
        async with ClientSession(client_read, client_write) as session:
            init = await session.initialize()
            assert init.capabilities.resources and init.capabilities.tools
            tools = await session.list_tools(cursor="tools-start")
            assert tools.tools[0].meta == ui and tools.nextCursor == "tools-next"
            assert tools.meta == {"source": "daemon"}
            initial_tools = await session.list_tools()
            owner_tools = {item.name: item for item in initial_tools.tools if item.meta == {"ui": {"visibility": ["app"]}}}
            assert set(owner_tools) == {
                "harness_routing_knowledge", "harness_update_routing", "harness_refresh_routing", "harness_refresh_models",
                "harness_pick_folder", "harness_open_project", "harness_create_project",
                "harness_create_chat", "harness_conversation_settings",
                "harness_update_conversation_settings", "harness_update_conversation_title",
                "harness_attach_conversation_project", "harness_upload_attachment", "harness_task_diff",
                "harness_project_files", "harness_project_file", "harness_search_conversations",
                "harness_resolve_approval", "harness_retry_message",
            }
            assert all(item.meta == {"ui": {"visibility": ["app"]}} for item in owner_tools.values())
            assert owner_tools["harness_routing_knowledge"].annotations.readOnlyHint is True
            assert owner_tools["harness_update_routing"].annotations.readOnlyHint is False
            assert "project_id" not in owner_tools["harness_create_chat"].inputSchema["required"]
            assert owner_tools["harness_task_diff"].annotations.readOnlyHint is True
            updated = await session.call_tool("harness_update_routing", {"expected_revision": 1, "entries": []})
            assert updated.structuredContent == {"revision": 2}
            assert ("owner", "harness_update_routing", {"expected_revision": 1, "entries": []}) in calls
            assert not any(call[0] == "call_tool" and call[1] == "harness_update_routing" for call in calls)
            for name, arguments in (
                ("harness_pick_folder", {"purpose": "open"}),
                ("harness_refresh_models", {"conversation_id": "c1", "project_id": "p1"}),
                ("harness_create_project", {"parent_path": "/tmp", "name": "test", "request_id": "r1"}),
                ("harness_create_chat", {"project_id": "p1", "request_id": "c1", "settings": {"instructions": "Short"}}),
                ("harness_update_conversation_settings", {"conversation_id": "c1", "expected_revision": 1, "settings": {}}),
                ("harness_attach_conversation_project", {"conversation_id": "c1", "project_id": "p1"}),
                ("harness_resolve_approval", {"approval_id": "approval-1", "decision": "allow"}),
                ("harness_retry_message", {"conversation_id": "c1", "message_id": 1}),
                ("harness_upload_attachment", {"name": "spec.txt", "data": "c3BlYw==", "content_type": "text/plain"}),
                ("harness_task_diff", {"task_id": "t1"}),
                ("harness_project_files", {"project_id": "p1"}),
                ("harness_search_conversations", {"query": "older message"}),
                ("harness_project_file", {"project_id": "p1", "path": "README.md"}),
            ):
                await session.call_tool(name, arguments)
                assert ("owner", name, arguments) in calls
                assert not any(call[0] == "call_tool" and call[1] == name for call in calls)
            result = await session.call_tool("harness_open_workspace", {"project_id": "p1"})
            assert result.structuredContent == {"status": "queued", "task_id": "t1"}
            assert result.meta == {"receipt": "original"} and result.isError is False
            message_arguments = {"conversation_id": "c1", "message": "Use this spec", "request_id": "message-1", "prompt_overrides": {"planner": "codex"}, "attachments": [{"id": "attachment-1"}]}
            await session.call_tool("harness_send_message", message_arguments)
            assert ("call_tool", "harness_send_message", message_arguments) in calls
            resources = await session.list_resources(cursor="resources-start")
            assert resources.resources[0].meta == ui and resources.nextCursor == "resources-next"
            templates = await session.list_resource_templates(cursor="templates-start")
            assert templates.meta == {"preserved": True} and templates.nextCursor == "templates-next"
            read = await session.read_resource(text.uri)
            assert read.meta == {"result": "resource metadata"}
            assert read.contents[0].meta == text.meta and read.contents[0].text == text.text
        group.cancel_scope.cancel()
    assert ("list_tools", "tools-start") in calls
    assert ("list_resources", "resources-start") in calls
    assert ("list_templates", "templates-start") in calls
    assert ("call_tool", "harness_open_workspace", {"project_id": "p1"}) in calls


@pytest.mark.anyio
async def test_embedded_attachment_limit_is_clear_without_changing_http_body_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(bridge, "read_connection", lambda _: pytest.fail("oversized attachment must not reach the daemon"))
    result = await bridge.owner_action(tmp_path, "harness_upload_attachment", {"name": "large.png", "data": "A" * (bridge.EMBEDDED_ATTACHMENT_BASE64_LIMIT + 1)})
    assert result.isError is True
    assert "700 KiB" in result.content[0].text
    assert "standalone" in result.content[0].text
