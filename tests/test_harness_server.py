"""Exercise the actual HTTP/MCP transport and its browser authentication boundary."""

import asyncio
import stat
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.testclient import TestClient

from ai_orchestrator.harness.server import (
    RESOURCE_MIME,
    RESOURCE_URI,
    SESSION_COOKIE,
    build_app,
    load_or_create_token,
)

PRIVATE_TOOLS = {
    "harness_routing_knowledge", "harness_update_routing", "harness_refresh_routing", "harness_refresh_models",
    "harness_pick_folder", "harness_open_project", "harness_create_project",
    "harness_create_chat", "harness_conversation_settings",
    "harness_update_conversation_settings", "harness_update_conversation_title",
}


class ExampleController:
    """The controller is covered separately; these tests keep real MCP machinery."""

    def __init__(self):
        self.started = False
        self.closed = False
        self.calls = []
        self.projects = [{"id": "project-1", "name": "Example", "path": "/tmp/example"}]
        self.saved_messages = []
        self.model_checks = 0

    async def _ensure_models(self):
        self.model_checks += 1

    async def start(self):
        self.started = True

    async def close(self):
        self.closed = True

    def snapshot(self):
        return {"projects": self.projects, "tasks": [], "conversations": [], "event_cursor": 0}

    def register_project(self, path, name=None):
        self.calls.append(("register", path))
        return {"id": "project-2", "path": path, "name": name}

    def list_projects(self):
        return self.projects

    def create_conversation(self, project_id, provider=None, **options):
        if options:
            self.calls.append(("create_chat", project_id, options))
        return {"id": "conversation-1", "project_id": project_id, "provider": provider or "antigravity", **options}

    async def create_project(self, parent_path, name, request_id):
        self.calls.append(("create_project", parent_path, name, request_id))
        return {"id": "new-project", "path": str(Path(parent_path) / name), "name": name, "initial_commit": "abc123"}

    def conversation_settings(self, conversation_id):
        return {"conversation_id": conversation_id, "revision": 1, "settings": {"instructions": ""}}

    def update_conversation_settings(self, conversation_id, settings, expected_revision):
        self.calls.append(("chat_settings", conversation_id, settings, expected_revision))
        return {"conversation_id": conversation_id, "revision": expected_revision + 1, "settings": settings}

    def update_conversation_title(self, conversation_id, title):
        self.calls.append(("rename", conversation_id, title))
        return {"id": conversation_id, "title": title}

    def list_conversations(self, project_id=None):
        return [self.create_conversation(project_id or "project-1")]

    def conversation(self, conversation_id):
        return {"id": conversation_id, "messages": self.saved_messages}

    async def send_message(self, conversation_id, message, request_id):
        self.calls.append(("send", conversation_id, message, request_id))
        self.saved_messages.append({"role": "user", "content": message})
        return {"id": "message-1", "status": "queued", "request_id": request_id}

    async def start_task(self, project_id, goal, units=None, conversation_id=None, request_id=None):
        self.calls.append(("start", project_id, goal))
        return {"id": "task-1", "goal": goal, "status": "queued"}

    def tasks(self, project_id=None):
        return [{"id": "task-1", "project_id": project_id or "project-1", "status": "blocked"}]

    def task(self, task_id):
        return {"id": task_id, "status": "blocked", "error": "Reviewer unavailable", "receipts": []}

    def events(self, after=0, conversation_id=None, task_id=None):
        return [{"id": index, "type": "task.changed"} for index in range(after + 1, 252)]

    async def steer_task(self, task_id, message, request_id):
        return {"id": task_id, "status": "queued"}

    async def cancel_task(self, task_id):
        return {"id": task_id, "status": "cancelled"}

    async def resume_task(self, task_id):
        return {"id": task_id, "status": "queued"}

    async def integrate_task(self, task_id):
        return {"id": task_id, "status": "integrated"}

    def routing_knowledge(self):
        return {"revision": 1, "preferences": {"implementer": "claude", "reviewers": ["codex"]}, "entries": []}

    def update_routing(self, knowledge, expected_revision):
        self.calls.append(("routing", expected_revision, knowledge))
        return {**self.routing_knowledge(), **knowledge, "revision": 2}

    def refresh_routing_evidence(self):
        self.calls.append(("refresh_routing",))
        return {**self.routing_knowledge(), "observations": {"through_receipt_id": 0}}

    async def refresh_models(self, conversation_id=None, project_id=None):
        self.calls.append(("refresh_models", conversation_id, project_id))
        return {"options": {"profiles": [{"provider": "codex", "model_options": [{"id": "model-from-client", "label": "Model from client"}]}]}}


@pytest.fixture
def harness(tmp_path):
    controller = ExampleController()
    token_path = tmp_path / "private" / "auth-token"
    app = build_app(controller, token_path)
    token = token_path.read_text().strip()
    with TestClient(app, base_url="http://localhost") as client:
        yield client, token, controller, token_path
    assert controller.closed


def test_private_token_and_public_shell_have_no_credentials(harness):
    client, token, controller, token_path = harness
    assert controller.started
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert load_or_create_token(token_path) == token
    response = client.get("/")
    assert response.status_code == 200
    assert token not in response.text
    assert "Relay" in response.text
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert client.post("/api/tools/harness_open_workspace", json={}).status_code == 401
    assert client.post("/mcp", json={}).status_code == 401


def test_browser_session_requires_local_token_and_mcp_does_not_accept_cookie(harness):
    client, token, _, _ = harness
    response = client.post("/api/session", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api" in cookie
    assert token not in cookie
    assert client.get("/api/session").status_code == 200
    assert client.post("/api/tools/harness_open_workspace", json={}).status_code == 403
    response = client.post(
        "/api/tools/harness_open_workspace", json={}, headers={"Origin": "http://localhost"}
    )
    assert response.status_code == 200 and response.json()["projects"][0]["id"] == "project-1"
    assert client.post("/mcp", json={}).status_code == 401
    assert client.delete("/api/session", headers={"Origin": "http://localhost"}).status_code == 200
    assert client.get("/api/session").status_code == 401


def test_host_and_origin_boundaries_apply_even_with_valid_token(harness):
    client, token, controller, _ = harness
    bearer = {"Authorization": f"Bearer {token}"}
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 421
    assert client.get("/", headers={"Host": "localhost.evil.example"}).status_code == 421
    assert client.get("/", headers={"Host": "localhost@evil.example"}).status_code == 421
    response = client.post(
        "/api/tools/harness_send_message",
        json={"conversation_id": "c", "message": "edit code", "request_id": "request"},
        headers={**bearer, "Origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert not controller.calls
    assert client.get("/health", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_local_api_validates_arguments_and_bounds_event_pages(harness):
    client, token, controller, _ = harness
    bearer = {"Authorization": f"Bearer {token}"}
    response = client.post(
        "/api/tools/harness_send_message", json={"conversation_id": "c", "message": "hello"}, headers=bearer
    )
    assert response.status_code == 400
    assert not controller.calls
    response = client.post(
        "/api/tools/harness_send_message",
        json={"conversation_id": "c", "message": "hello", "request_id": "r-1"}, headers=bearer,
    )
    assert response.json()["status"] == "queued"
    assert controller.calls == [("send", "c", "hello", "r-1")]
    response = client.post("/api/tools/harness_events", json={}, headers=bearer)
    assert len(response.json()["events"]) == 200
    assert response.json()["next_cursor"] == 200
    assert response.json()["has_more"] is True
    response = client.post("/api/tools/harness_events", json={"after": 200}, headers=bearer)
    assert len(response.json()["events"]) == 51
    assert response.json()["next_cursor"] == 251
    assert response.json()["has_more"] is False
    assert client.post("/api/tools/not_a_tool", json={}, headers=bearer).status_code == 404
    assert client.post("/api/tools/harness_events", json=[], headers=bearer).status_code == 400


def test_remote_host_cannot_register_a_local_path_or_get_browser_cookie(tmp_path):
    controller = ExampleController()
    token_path = tmp_path / "token"
    app = build_app(controller, token_path, allowed_hosts=["harness.example"])
    bearer = {"Authorization": f"Bearer {token_path.read_text().strip()}"}
    with TestClient(app, base_url="https://harness.example") as client:
        assert client.post("/api/session", headers=bearer).status_code == 403
        assert client.post("/api/projects/register", json={"path": "/tmp/repo"}, headers=bearer).status_code == 403
        for name in PRIVATE_TOOLS:
            assert client.post("/api/tools/" + name, json={}, headers=bearer).status_code == 403
        assert not controller.calls


def test_invalid_or_symlink_token_fails_closed(tmp_path):
    path = tmp_path / "token"
    path.write_text("short")
    with pytest.raises(ValueError, match="invalid credential"):
        load_or_create_token(path)
    alias = tmp_path / "alias"
    alias.symlink_to(path)
    with pytest.raises(ValueError, match="regular private file"):
        load_or_create_token(alias)


def test_oauth_credentials_cannot_be_used_for_local_administration(tmp_path):
    controller = ExampleController()

    async def verifier(value):
        return value == "valid-oauth-access-token"

    app = build_app(controller, tmp_path / "token", token_verifier=verifier)
    headers = {"Authorization": "Bearer valid-oauth-access-token", "Origin": "http://localhost"}
    with TestClient(app, base_url="http://localhost") as client:
        assert client.post("/api/projects/register", json={"path": "/tmp/private"}, headers=headers).status_code == 401
        assert client.post("/api/session", headers=headers).status_code == 401
        assert client.post("/api/tools/harness_open_workspace", json={}, headers=headers).status_code == 401
        assert client.post("/api/tools/harness_update_routing", json={"expected_revision": 1}, headers=headers).status_code == 401
        for name in PRIVATE_TOOLS:
            assert client.post("/api/tools/" + name, json={}, headers=headers).status_code == 401
        assert client.post("/api/oauth/requests/pending/approve", headers=headers).status_code == 401
        assert controller.calls == []


def test_routing_management_is_available_to_the_local_owner(harness):
    client, token, controller, _ = harness
    headers = {"Authorization": f"Bearer {token}"}
    result = client.post("/api/tools/harness_routing_knowledge", json={}, headers=headers)
    assert result.status_code == 200 and result.json()["revision"] == 1
    invalid = client.post("/api/tools/harness_update_routing", json={"preferences": {}}, headers=headers)
    assert invalid.status_code == 400 and controller.calls == []
    result = client.post("/api/tools/harness_update_routing", json={
        "expected_revision": 1,
        "preferences": {"implementer": "codex", "reviewers": ["claude"]},
    }, headers=headers)
    assert result.status_code == 200 and result.json()["revision"] == 2
    assert controller.calls == [("routing", 1, {"preferences": {"implementer": "codex", "reviewers": ["claude"]}})]
    result = client.post("/api/tools/harness_refresh_routing", json={}, headers=headers)
    assert result.status_code == 200
    assert controller.calls[-1] == ("refresh_routing",)


def test_model_refresh_accepts_context_but_never_client_configuration(harness):
    client, token, controller, _ = harness
    headers = {"Authorization": f"Bearer {token}"}
    endpoint = "/api/tools/harness_refresh_models"
    for payload in ({"project_id": ""}, {"executable": "/tmp/untrusted-client"}, {"credentials": "not-accepted"}):
        assert client.post(endpoint, json=payload, headers=headers).status_code == 400
    assert controller.calls == []
    response = client.post(endpoint, json={"project_id": "p1"}, headers=headers)
    assert response.status_code == 200
    assert response.json()["options"]["profiles"][0]["model_options"][0]["id"] == "model-from-client"
    assert controller.calls[-1] == ("refresh_models", None, "p1")
    response = client.post(endpoint, json={"conversation_id": "c1", "project_id": "p1"}, headers=headers)
    assert response.status_code == 200
    assert controller.calls[-1] == ("refresh_models", "c1", "p1")


def test_private_chat_and_project_controls_use_the_same_owner_boundary(harness, monkeypatch):
    client, token, controller, _ = harness
    headers = {"Authorization": f"Bearer {token}"}
    selected = []

    async def picker(**kwargs):
        selected.append(kwargs)
        return {"status": "cancelled"}

    monkeypatch.setattr("ai_orchestrator.harness.server.choose_folder", picker)
    def call(name, args):
        return client.post("/api/tools/" + name, json=args, headers=headers)

    assert call("harness_pick_folder", {"purpose": "delete"}).status_code == 400
    assert not selected
    assert call("harness_pick_folder", {"purpose": "open"}).json() == {"status": "cancelled"}
    assert selected == [{"initial_path": None, "purpose": "open"}]
    assert call("harness_open_project", {"path": "/tmp/chosen", "name": "Chosen"}).json()["path"] == "/tmp/chosen"
    assert call("harness_create_project", {"parent_path": "/tmp", "name": "New"}).status_code == 400
    created = call("harness_create_project", {"parent_path": "/tmp", "name": "New", "request_id": "new-folder"})
    assert created.status_code == 200 and created.json()["initial_commit"] == "abc123"
    assert controller.calls[-1] == ("create_project", "/tmp", "New", "new-folder")

    settings = {"routing": {"mode": "manual", "implementer": "claude", "reviewers": ["codex"]}, "instructions": "Use short replies"}
    created = call("harness_create_chat", {"project_id": "p1", "settings": settings, "request_id": "chat-once"})
    assert created.status_code == 200 and created.json()["settings"] == settings
    assert controller.calls[-1] == ("create_chat", "p1", {"title": None, "settings": settings, "request_id": "chat-once"})
    assert call("harness_conversation_settings", {"conversation_id": "c1"}).json()["revision"] == 1
    assert call("harness_update_conversation_settings", {"conversation_id": "c1", "settings": settings}).status_code == 400
    updated = call("harness_update_conversation_settings", {"conversation_id": "c1", "settings": settings, "expected_revision": 1})
    assert updated.json()["revision"] == 2
    assert controller.calls[-1] == ("chat_settings", "c1", settings, 1)
    # Reading settings returns cached choices immediately. Writes refresh before
    # validating pins; the UI has a separate asynchronous refresh operation.
    assert controller.model_checks == 2
    renamed = call("harness_update_conversation_title", {"conversation_id": "c1", "title": "Export invoices"})
    assert renamed.json()["title"] == "Export invoices"
    assert call("harness_open_project", {"path": "/tmp/chosen", "shell": "unexpected"}).status_code == 400


def test_actual_mcp_handshake_tools_resource_and_calls(tmp_path):
    async def run():
        controller = ExampleController()
        token_path = tmp_path / "mcp-token"
        app = build_app(controller, token_path)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost",
                headers={"Authorization": f"Bearer {token_path.read_text().strip()}"},
            ) as http_client:
                async with streamable_http_client("http://localhost/mcp", http_client=http_client) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        initial = await session.initialize()
                        assert initial.serverInfo.name == "Relay"
                        listed = await session.list_tools()
                        tools = {tool.name: tool for tool in listed.tools}
                        assert "harness_register_project" not in tools
                        for private in PRIVATE_TOOLS:
                            assert private not in tools
                            denied = await session.call_tool(private, {"expected_revision": 1} if private == "harness_update_routing" else {})
                            assert denied.isError
                        assert controller.calls == []
                        assert tools["harness_task"].annotations.readOnlyHint is True
                        assert tools["harness_start_task"].annotations.destructiveHint is True
                        assert tools["harness_start_task"].annotations.readOnlyHint is False
                        meta = tools["harness_open_workspace"].meta
                        assert meta["ui"]["resourceUri"] == RESOURCE_URI
                        assert meta["openai/ui"]["entrypoints"] == [{"type": "global"}, {"type": "thread"}]
                        opened = await session.call_tool("harness_open_workspace", {})
                        assert opened.structuredContent["projects"][0]["id"] == "project-1"
                        resource = await session.read_resource(RESOURCE_URI)
                        assert resource.contents[0].mimeType == RESOURCE_MIME
                        assert "Relay" in resource.contents[0].text
                        assert token_path.read_text().strip() not in resource.contents[0].text
                        queued = await session.call_tool("harness_send_message", {
                            "conversation_id": "c-1", "message": "Continue this project", "request_id": "r-1"
                        })
                        assert not queued.isError
                        assert queued.structuredContent["status"] == "queued"
                        messages = await session.call_tool("harness_conversation", {"conversation_id": "c-1"})
                        assert messages.structuredContent["messages"][0]["content"] == "Continue this project"
                        invalid = await session.call_tool("harness_events", {"after": -1})
                        assert invalid.isError
        assert controller.started and controller.closed
    asyncio.run(run())
