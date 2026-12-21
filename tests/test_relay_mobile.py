"""Owner pairing, private attachments and offline notifications across real HTTP routes."""

import base64
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp import types
from starlette.testclient import TestClient

from ai_orchestrator.harness.bridge import build_bridge
from ai_orchestrator.harness.files import Attachments, list_files, read_file
from ai_orchestrator.harness.mobile import DEVICE_COOKIE, DeviceStore, notification, validate_subscription
from ai_orchestrator.harness.server import build_app
from tests.test_harness_server import ExampleController


class MobileController(ExampleController):
    async def send_message(self, conversation_id, message, request_id, **options):
        self.calls.append((conversation_id, message, request_id, options))
        return {"status": "queued"}

    def attach_conversation_project(self, conversation_id, project_id):
        return {"id": conversation_id, "project_id": project_id}

    def resolve_approval(self, approval_id, decision):
        self.calls.append((approval_id, decision))
        return {"id": approval_id, "status": decision}


@pytest.fixture
def mobile(tmp_path):
    controller = MobileController()
    path = tmp_path / "private" / "auth-token"
    app = build_app(controller, path, public_url="https://relay.example")
    with TestClient(app, base_url="http://localhost") as local:
        headers = {"Authorization": "Bearer " + path.read_text().strip()}
        # A second client uses the public host but shares the same actual app.
        remote = TestClient(app, base_url="https://relay.example")
        try:
            yield app, local, remote, headers, controller
        finally:
            remote.close()


def pair(local, remote, headers):
    issued = local.post("/api/devices/pairing", json={}, headers=headers).json()
    result = remote.post("/api/pair", json={"code": issued["code"], "name": "Phone"},
                         headers={"Origin": "https://relay.example"})
    assert result.status_code == 200
    return issued, result


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("destination", ["document", pytest.param("empty", id="service-worker-forwarded")])
def test_cross_site_top_level_navigation_opens_only_the_public_app(mobile, method, destination):
    _, local, remote, headers, _ = mobile
    # fetch(event.request) in the installed service worker forwards navigations
    # with Sec-Fetch-Dest: empty while retaining mode=navigate.
    navigation = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": destination}
    for client in (local, remote):
        response = client.request(method, "/", headers=navigation)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert headers["Authorization"][7:] not in response.text
        assert "set-cookie" not in response.headers
        assert client.get("/api/client").status_code == 401
    assert remote.get("/", headers={**navigation, "Origin": "https://evil.example"}).status_code == 403
    assert remote.get("/", headers={**navigation, "Host": "evil.example"}).status_code == 421


@pytest.mark.parametrize("destination", ["document", pytest.param("empty", id="service-worker-forwarded")])
def test_cross_site_navigation_exception_does_not_allow_frames_apis_or_writes(mobile, destination):
    _, local, remote, headers, controller = mobile
    navigation = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": destination}
    assert remote.get("/", headers={**navigation, "Sec-Fetch-Dest": "iframe"}).status_code == 403
    assert remote.get("/", headers={**navigation, "Sec-Fetch-Mode": "cors"}).status_code == 403
    assert remote.get("/api/client", headers=navigation).status_code == 403
    assert local.get("/api/client", headers={**navigation, **headers}).status_code == 403
    assert remote.post("/", headers=navigation).status_code == 403
    assert local.post("/api/tools/harness_send_message", json={
        "conversation_id": "c", "message": "must not run", "request_id": "cross-site",
    }, headers={**navigation, **headers}).status_code == 403
    code = local.post("/api/devices/pairing", json={}, headers=headers).json()["code"]
    payload = {"code": code, "name": "Phone"}
    origin = {"Origin": "https://relay.example"}
    assert remote.post("/api/pair", json=payload, headers={**navigation, **origin}).status_code == 403
    assert remote.post("/api/pair", json=payload, headers=origin).status_code == 200
    assert controller.calls == []


def test_pairing_is_one_use_revocable_and_not_an_mcp_credential(mobile):
    app, local, remote, headers, _ = mobile
    assert remote.get("/api/client").status_code == 401
    issued, response = pair(local, remote, headers)
    assert issued["url"].startswith("https://relay.example/#pair=")
    cookie = response.headers["set-cookie"]
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert headers["Authorization"][7:] not in cookie
    assert remote.get("/api/client").json()["mode"] == "device"
    assert remote.post("/api/tools/harness_open_workspace", json={}, headers={"Origin": "https://relay.example"}).status_code == 200
    assert remote.post("/mcp", json={}).status_code == 401
    replay = remote.post("/api/pair", json={"code": issued["code"], "name": "Replay"}, headers={"Origin": "https://relay.example"})
    assert replay.status_code == 400
    identifier = response.json()["device"]["id"]
    assert local.delete("/api/devices/" + identifier, headers=headers).status_code == 200
    assert remote.get("/api/client").status_code == 401


def test_paired_device_cannot_administer_devices_but_can_sign_itself_out(mobile):
    app, local, remote, headers, _ = mobile
    _, response = pair(local, remote, headers)
    own_id = response.json()["device"]["id"]
    other, _ = app.state.devices.local_browser()
    original_ids = {item["id"] for item in app.state.devices.list()}
    origin = {"Origin": "https://relay.example"}

    assert remote.post("/api/devices/pairing", json={}, headers=origin).status_code == 403
    for identifier in (own_id, other["id"]):
        assert remote.delete("/api/devices/" + identifier, headers=origin).status_code == 403
    assert {item["id"] for item in app.state.devices.list()} == original_ids

    assert remote.delete("/api/session", headers=origin).status_code == 200
    assert remote.get("/api/client").status_code == 401
    assert {item["id"] for item in app.state.devices.list()} == {other["id"]}


@pytest.mark.parametrize("credential", ["bearer", "session"])
def test_owner_keeps_device_administration_after_enabling_push(mobile, credential):
    app, local, _, headers, _ = mobile
    if credential == "session":
        assert local.post("/api/session", headers=headers).status_code == 200
        headers = {}
    browser_headers = {**headers, "Origin": "http://localhost"}
    enabled = local.post("/api/push/subscription", json={"subscription": subscription()}, headers=browser_headers)
    assert enabled.status_code == 200
    device_id = enabled.json()["device_id"]
    assert local.cookies.get(DEVICE_COOKIE)
    client = local.get("/api/client", headers=headers).json()
    assert client["mode"] == "local" and client["device_id"] == device_id
    assert local.post("/api/devices/pairing", json={}, headers=browser_headers).status_code == 200
    other, _ = app.state.devices.local_browser()
    assert local.delete("/api/devices/" + other["id"], headers=browser_headers).status_code == 200
    assert local.get("/api/client", headers=headers).json()["device_id"] == device_id


def test_peer_device_administration_retains_original_caller_authority(mobile, monkeypatch):
    app, local, remote, headers, _ = mobile
    pair(local, remote, headers)
    app.state.nodes.upsert("server", "Server", "http://127.0.0.1:8123", "x" * 48)
    calls = []

    async def request(_client, path, arguments=None, *, method="POST"):
        calls.append((path, method))
        if path == "/api/client":
            return {"authenticated": True, "mode": "local", "device_id": None}
        return {"code": "one-time-code", "revoked": True}

    monkeypatch.setattr("ai_orchestrator.harness.server.NodeClient.request", request)
    # A local owner can administer a paired host through its trusted connection.
    assert local.post("/api/nodes/server/devices/pairing", json={}, headers=headers).status_code == 200
    assert local.delete("/api/nodes/server/devices/other", headers=headers).status_code == 200
    assert calls == [("/api/devices/pairing", "POST"), ("/api/devices/other", "DELETE")]
    assert local.get("/api/nodes/server/client", headers=headers).json()["mode"] == "local"

    # A phone may use that host, but must not inherit its bearer authority.
    assert remote.get("/api/nodes/server/client").json()["mode"] == "device"
    before = list(calls)
    origin = {"Origin": "https://relay.example"}
    assert remote.post("/api/nodes/server/devices/pairing", json={}, headers=origin).status_code == 403
    assert remote.delete("/api/nodes/server/devices/other", headers=origin).status_code == 403
    assert calls == before


def test_pairing_and_paired_writes_reject_cross_site_requests(mobile):
    _, local, remote, headers, controller = mobile
    code = local.post("/api/devices/pairing", json={}, headers=headers).json()["code"]
    payload = {"code": code, "name": "Phone"}
    assert remote.post("/api/pair", json=payload).status_code == 403
    assert remote.post("/api/pair", json=payload, headers={"Origin": "https://evil.example"}).status_code == 403
    assert remote.post("/api/pair", json=payload, headers={"Origin": "https://relay.example"}).status_code == 200
    payload = {"conversation_id": "c", "message": "hello", "request_id": "r"}
    assert remote.post("/api/tools/harness_send_message", json=payload).status_code == 403
    assert remote.post("/api/tools/harness_send_message", json=payload, headers={"Origin": "https://evil.example"}).status_code == 403
    assert controller.calls == []


def test_https_pairing_through_http_tunnel_sets_secure_cookie(mobile):
    app, local, _, headers, _ = mobile
    code = local.post("/api/devices/pairing", json={}, headers=headers).json()["code"]
    tunnel = TestClient(app, base_url="http://relay.example")
    try:
        response = tunnel.post("/api/pair", json={"code": code, "name": "Phone"}, headers={
            "Origin": "https://relay.example", "X-Forwarded-Proto": "https", "CF-Connecting-IP": "192.0.2.1",
        })
        assert response.status_code == 200
        assert "Secure" in response.headers["set-cookie"]
    finally:
        tunnel.close()


def test_expired_pairing_and_failed_attempts_do_not_roll_back_rate_limit(tmp_path):
    store = DeviceStore(tmp_path)
    code = store.pairing(None)["code"]
    with store.db() as db:
        db.execute("UPDATE pairing SET expires=?", (time.time() - 1,))
    with pytest.raises(ValueError, match="expired"):
        store.pair(code, "Phone", "client")
    for _ in range(9):
        with pytest.raises(ValueError, match="invalid"):
            store.pair("bad", "Phone", "client")
    valid = store.pairing(None)["code"]
    with pytest.raises(ValueError, match="Too many"):
        store.pair(valid, "Phone", "client")
    assert store.pair(valid, "Phone", "another-client")[0]["name"] == "Phone"


def test_pair_credentials_are_hashed_and_public_devices_exclude_subscriptions(tmp_path):
    store = DeviceStore(tmp_path)
    device, token = store.pair(store.pairing(None)["code"], "Phone", "client")
    with store.db() as db:
        row = dict(db.execute("SELECT * FROM devices").fetchone())
    assert token not in json.dumps(row)
    assert "token_hash" not in store.list()[0]
    assert store.authenticate(token)["id"] == device["id"]
    with store.db() as db:
        db.execute("UPDATE devices SET expires=0")
    assert store.authenticate(token) is None


@pytest.mark.parametrize("message", ["", " \t\n", "  Use this\nunchanged\t"])
def test_paired_phone_can_upload_then_send_only_resolved_file_references(mobile, message):
    _, local, remote, headers, controller = mobile
    pair(local, remote, headers)
    origin = {"Origin": "https://relay.example"}
    response = remote.post("/api/attachments", json={"name": "notes.md", "data": base64.b64encode(b"Read this").decode(), "content_type": "text/markdown"}, headers=origin)
    assert response.status_code == 201
    item = response.json()
    assert "path" not in item
    content = remote.get(item["url"])
    assert content.content == b"Read this"
    assert "attachment;" in content.headers["content-disposition"]
    payload = {"conversation_id": "c", "message": message, "request_id": "r",
               "attachments": [item], "prompt_overrides": {"routing": {"planning": "never"}}}
    assert remote.post("/api/tools/harness_send_message", json=payload, headers=origin).status_code == 200
    saved = controller.calls[-1]
    assert saved[:3] == ("c", message, "r")
    assert saved[3]["prompt_overrides"] == payload["prompt_overrides"]
    attachment_path = saved[3]["attachments"][0]["path"]
    assert saved[3]["attachments"] == [{**item, "path": attachment_path}]
    assert Path(attachment_path).read_text() == "Read this"
    payload["attachments"] = [{"id": item["id"], "path": "/etc/passwd"}]
    assert remote.post("/api/tools/harness_send_message", json=payload, headers=origin).status_code == 400
    assert len(controller.calls) == 1


@pytest.mark.parametrize("message", ["", " \t\n"])
@pytest.mark.parametrize("options", [{}, {"attachments": None}, {"attachments": []},
                                     {"attachments": [{"id": "f" * 32}]}])
def test_empty_message_requires_a_valid_uploaded_attachment(mobile, message, options):
    _, local, remote, headers, controller = mobile
    pair(local, remote, headers)
    response = remote.post("/api/tools/harness_send_message", json={
        "conversation_id": "c", "message": message, "request_id": "empty", **options,
    }, headers={"Origin": "https://relay.example"})
    assert response.status_code == 400
    assert controller.calls == []


@pytest.mark.asyncio
async def test_bridge_advertises_attachment_only_messages_without_redundant_text_caps(mobile, tmp_path):
    app, _, _, _, _ = mobile

    class Daemon:
        async def list_tools(self, cursor=None):
            return types.ListToolsResult(tools=await app.state.mcp.list_tools())

    @asynccontextmanager
    async def session_factory(data_dir):
        yield Daemon()

    bridge = build_bridge(tmp_path, session_factory=session_factory)
    response = await bridge.request_handlers[types.ListToolsRequest](types.ListToolsRequest(method="tools/list"))
    schemas = {tool.name: tool.inputSchema for tool in response.root.tools}
    message = schemas["harness_send_message"]["properties"]["message"]
    assert message["type"] == "string" and message.get("minLength", 0) == 0
    assert "maxLength" not in message
    assert "message" in schemas["harness_send_message"]["required"]
    goal = schemas["harness_start_task"]["properties"]["goal"]
    assert goal["minLength"] == 1 and "maxLength" not in goal


def test_projectless_chat_and_late_project_attachment_reach_runtime(mobile):
    _, local, _, headers, _ = mobile
    created = local.post("/api/tools/harness_create_chat", json={"request_id": "chat"}, headers=headers)
    assert created.status_code == 200 and created.json()["project_id"] is None
    attached = local.post("/api/tools/harness_attach_conversation_project", json={"conversation_id": "c", "project_id": "p"}, headers=headers)
    assert attached.json() == {"id": "c", "project_id": "p"}


def test_paired_phone_can_resolve_a_live_one_time_approval(mobile):
    _, local, remote, headers, controller = mobile
    pair(local, remote, headers)
    response = remote.post("/api/tools/harness_resolve_approval", json={
        "approval_id": "approval-1", "decision": "allow",
    }, headers={"Origin": "https://relay.example"})
    assert response.status_code == 200
    assert response.json() == {"id": "approval-1", "status": "allow"}
    assert controller.calls == [("approval-1", "allow")]


def test_peer_cannot_chain_connections_or_use_device_cookie_as_peer(mobile):
    _, local, remote, headers, _ = mobile
    assert local.get("/api/nodes", headers={**headers, "X-Relay-Peer": "1"}).status_code == 403
    assert local.post("/api/nodes/server/devices/pairing", json={}, headers={**headers, "X-Relay-Peer": "1"}).status_code == 403
    assert local.post("/api/tools/harness_open_workspace", json={}, headers={**headers, "X-Relay-Peer": "1"}).status_code == 200
    pair(local, remote, headers)
    assert remote.get("/api/client", headers={"X-Relay-Peer": "1"}).status_code == 403


def test_attachment_metadata_filename_and_symlink_cannot_escape_storage(tmp_path):
    store = Attachments(tmp_path)
    record = store.upload("../metadata.json", base64.b64encode(b"content").decode(), "text/html")
    path = Path(store.resolve(record["id"])["path"])
    assert path.name == "metadata.json" and path.read_text() == "content"
    outside = tmp_path / "outside"
    outside.write_text("secret")
    path.unlink()
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="changed"):
        store.resolve(record["id"])
    with pytest.raises(ValueError, match="Unknown"):
        store.resolve("../outside")


def test_project_browser_rejects_traversal_git_data_and_external_symlinks(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("print('hello')")
    (tmp_path / "outside").write_text("private")
    (repo / "escape").symlink_to(tmp_path / "outside")
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("private")
    (repo / "git-alias").symlink_to(repo / ".git", target_is_directory=True)
    controller = ExampleController()
    controller.projects = [{"id": "p", "path": str(repo)}]
    assert [item["name"] for item in list_files(controller, "p")["entries"]] == ["app.py"]
    assert read_file(controller, "p", "app.py")["content"] == "print('hello')"
    for path in ("../outside", "escape", ".git/config", "git-alias/config", str(tmp_path / "outside")):
        with pytest.raises(ValueError):
            read_file(controller, "p", path)


def subscription(host="fcm.googleapis.com"):
    return {"endpoint": "https://" + host + "/private-push-url", "keys": {
        "p256dh": base64.urlsafe_b64encode(b"\x04" + b"a" * 64).decode(),
        "auth": base64.urlsafe_b64encode(b"a" * 16).decode(),
    }}


def test_push_endpoints_reject_arbitrary_servers_and_broken_encryption_keys():
    validate_subscription(subscription())
    for host in ("127.0.0.1", "fcm.googleapis.com.evil.example", "example.com", "169.254.169.254"):
        with pytest.raises(ValueError):
            validate_subscription(subscription(host))
    bad = subscription()
    bad["keys"]["auth"] = "bad"
    with pytest.raises(ValueError):
        validate_subscription(bad)


def test_notification_outbox_is_durable_deduplicated_and_contains_no_worker_text(tmp_path):
    store = DeviceStore(tmp_path)
    device, _ = store.pair(store.pairing(None)["code"], "Phone", "client")
    store.subscribe(device["id"], subscription())
    event = {"id": 12, "type": "task.status", "task_id": "t", "conversation_id": "c",
             "data": {"status": "waiting_for_approval", "error": "private task text"}}
    payload = notification(event, "server")
    assert payload["title"] == "Approval needed" and "private task text" not in json.dumps(payload)
    store.record_events("server", 12, [(12, payload)])
    store.record_events("server", 12, [(12, payload)])
    reopened = DeviceStore(tmp_path)
    assert reopened.cursor("server") == 12
    with reopened.db() as db:
        assert db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1
    reopened.revoke(device["id"])
    with reopened.db() as db:
        assert db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0


def test_native_notification_inbox_is_authenticated_durable_and_device_scoped(mobile):
    app, local, remote, headers, _ = mobile
    origin = {"Origin": "https://relay.example"}
    endpoint = "/api/native/notifications"
    assert remote.get(endpoint).status_code == 401
    assert local.post(endpoint, headers=headers).status_code == 403
    _, response = pair(local, remote, headers)
    identifier = response.json()["device"]["id"]
    assert remote.get(endpoint).status_code == 409
    assert remote.post(endpoint, headers={"Origin": "https://evil.example"}).status_code == 403
    assert remote.post(endpoint, headers=origin).json() == {"enabled": True}
    assert remote.post(endpoint + "/test", headers=origin).json() == {"queued": True}
    first = remote.get(endpoint).json()["notifications"]
    assert len(first) == 1 and first[0]["alert"]["title"] == "Relay"
    assert remote.get(endpoint).json()["notifications"] == first
    other, token = app.state.devices.pair(app.state.devices.pairing(None)["code"], "Other", "another-client")
    app.state.devices.native_enable(other["id"], True)
    app.state.devices.native_test(other["id"])
    other_id = app.state.devices.native_pending(other["id"])[0]["id"]
    assert remote.post(endpoint + "/ack", json={"ids": [other_id]}, headers=origin).status_code == 200
    assert app.state.devices.native_pending(other["id"])[0]["id"] == other_id
    assert remote.post(endpoint + "/ack", json={"ids": [True]}, headers=origin).status_code == 400
    assert remote.post(endpoint + "/ack", json={"ids": [first[0]["id"]]}, headers=origin).json() == {"acknowledged": True}
    assert remote.get(endpoint).json()["notifications"] == []
    app.state.devices.native_test(identifier)
    # Reconnect/enable is idempotent and keeps offline alerts.
    assert remote.post(endpoint, headers=origin).status_code == 200
    assert len(remote.get(endpoint).json()["notifications"]) == 1
    assert local.delete("/api/devices/" + identifier, headers=headers).status_code == 200
    assert remote.get(endpoint).status_code == 401
    with app.state.devices.db() as db:
        assert db.execute("SELECT COUNT(*) FROM native_inbox WHERE device=?", (identifier,)).fetchone()[0] == 0


def test_native_and_browser_notifications_share_event_collection_without_duplicate_transport(tmp_path):
    store = DeviceStore(tmp_path)
    native, _ = store.pair(store.pairing(None)["code"], "Android", "native")
    browser, _ = store.pair(store.pairing(None)["code"], "Browser", "browser")
    store.native_enable(native["id"], True)
    store.subscribe(browser["id"], subscription())
    payload = notification({"type": "task.status", "task_id": "t", "conversation_id": "c",
                            "data": {"status": "waiting_for_approval", "error": "private text"}}, "server")
    store.record_events("server", 12, [(12, payload)])
    reopened = DeviceStore(tmp_path)
    pending = reopened.native_pending(native["id"])
    assert len(pending) == 1
    assert pending[0]["alert"]["title"] == "Approval needed"
    assert "private text" not in json.dumps(pending)
    assert pending[0]["alert"]["url"] == "/#node=server&conversation=c&task=t"
    with reopened.db() as db:
        assert [row[0] for row in db.execute("SELECT device FROM outbox")] == [browser["id"]]
    reopened.native_ack(native["id"], [pending[0]["id"]])
    reopened.record_events("server", 12, [(12, payload)])
    assert reopened.native_pending(native["id"]) == []
    reopened.record_events("server", 13, [(13, payload)])
    assert len(reopened.native_pending(native["id"])) == 1
    reopened.native_enable(native["id"], True)
    assert len(reopened.native_pending(native["id"])) == 1
    reopened.subscribe(native["id"], subscription())
    assert reopened.native_pending(native["id"]) is None
    with reopened.db() as db:
        assert db.execute("SELECT COUNT(*) FROM native_inbox").fetchone()[0] == 0
    reopened.native_enable(native["id"], True)
    reopened.record_events("server", 14, [(14, payload)])
    with reopened.db() as db:
        assert db.execute("SELECT COUNT(*) FROM outbox WHERE device=?", (native["id"],)).fetchone()[0] == 0
        db.execute("UPDATE native_inbox SET created=0 WHERE device=?", (native["id"],))
    assert reopened.native_pending(native["id"]) == []
    reopened.native_test(native["id"])
    reopened.native_enable(native["id"], False)
    assert reopened.native_pending(native["id"]) is None


def test_native_inbox_migrates_existing_device_storage(tmp_path):
    import sqlite3
    path = tmp_path / "devices.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE devices (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL,
            created REAL NOT NULL, last_seen REAL NOT NULL, expires REAL NOT NULL, subscription TEXT
        )""")
    store = DeviceStore(tmp_path)
    device, token = store.pair(store.pairing(None)["code"], "Galaxy", "native")
    store.native_enable(device["id"], True)
    store.native_test(device["id"])
    assert store.authenticate(token)["id"] == device["id"]
    assert store.list()[0]["notifications"]
    assert len(store.native_pending(device["id"])) == 1


def test_native_blocker_and_approval_have_distinct_stable_receipts(tmp_path):
    store = DeviceStore(tmp_path)
    device, _ = store.pair(store.pairing(None)['code'], 'Android', 'native')
    store.native_enable(device['id'], True)
    def alert(event_id, status):
        return notification({'id': event_id, 'type': 'task.status', 'task_id': 't',
                             'conversation_id': 'c', 'data': {'status': status}}, 'server')
    blocker, approval = alert(1, 'blocked'), alert(2, 'waiting_for_approval')
    assert blocker['tag'] == approval['tag']
    store.record_events('server', 1, [(1, blocker)])
    store.record_events('server', 2, [(2, approval)])
    pending = store.native_pending(device['id'])
    assert len(pending) == 2 and pending[0]['id'] != pending[1]['id']
    assert [r['alert']['title'] for r in pending] == ['Relay needs attention', 'Approval needed']
    reopened = DeviceStore(tmp_path)
    assert reopened.native_pending(device['id']) == pending
    reopened.native_ack(device['id'], [pending[0]['id']])
    reopened.record_events('server', 2, [(2, approval)])
    assert reopened.native_pending(device['id']) == pending[1:]
