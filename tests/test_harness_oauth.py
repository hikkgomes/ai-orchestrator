"""Use the MCP SDK's real OAuth HTTP handlers, including PKCE and consent."""

import asyncio
import base64
import hashlib
import json
import sqlite3
import stat
import time
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from ai_orchestrator.harness.oauth import HarnessOAuth, SCOPE
from ai_orchestrator.harness.server import build_app
from ai_orchestrator.harness.server import MAX_BODY

ORIGIN = "https://harness.example"
CALLBACK = "https://oauth-redirect.googleusercontent.com/r/harness-test"
VERIFIER = "a-valid-random-pkce-verifier-for-test-" + "x" * 32


class EmptyController:
    async def start(self):
        pass

    async def close(self):
        pass

    def list_projects(self):
        return [{"id": "example", "name": "Example"}]


def register(client, redirect=CALLBACK, auth_method="none"):
    return client.post("/register", json={
        "client_name": "Gemini test",
        "redirect_uris": [redirect],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": auth_method,
        "scope": SCOPE,
    })


def authorise(client, client_id, resource=ORIGIN + "/mcp"):
    challenge = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
    return client.get("/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK,
        "code_challenge": challenge, "code_challenge_method": "S256",
        "scope": SCOPE, "resource": resource, "state": "preserve-me",
    }, follow_redirects=False)


def approve_and_code(client, auth_response, local_headers):
    request_id = parse_qs(urlsplit(auth_response.headers["location"]).query)["request_id"][0]
    assert client.get("/oauth/status", params={"request_id": request_id}).json()["status"] == "pending"
    pending = client.get("/api/oauth/requests", headers=local_headers).json()["requests"]
    assert any(request["id"] == request_id for request in pending)
    assert client.post(f"/api/oauth/requests/{request_id}/approve", headers=local_headers).status_code == 200
    result = client.get("/oauth/status", params={"request_id": request_id}).json()
    callback = urlsplit(result["redirect_url"])
    assert callback.hostname == "oauth-redirect.googleusercontent.com"
    assert parse_qs(callback.query)["state"] == ["preserve-me"]
    assert client.get("/oauth/status", params={"request_id": request_id}).json()["status"] == "delivered"
    return parse_qs(callback.query)["code"][0]


def exchange(client, client_id, code, verifier=VERIFIER):
    return client.post("/token", data={
        "grant_type": "authorization_code", "client_id": client_id, "code": code,
        "redirect_uri": CALLBACK, "code_verifier": verifier,
    })


def test_oauth_discovery_local_consent_pkce_replay_refresh_and_revocation(tmp_path):
    token_path = tmp_path / "private-token"
    app = build_app(EmptyController(), token_path, public_url=ORIGIN)
    local_token = token_path.read_text().strip()
    local_headers = {"Host": "127.0.0.1", "Authorization": f"Bearer {local_token}"}
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        metadata = client.get("/.well-known/oauth-authorization-server")
        assert metadata.status_code == 200
        assert metadata.json()["issuer"].rstrip("/") == ORIGIN
        assert "S256" in metadata.json()["code_challenge_methods_supported"]
        resource = client.get("/.well-known/oauth-protected-resource/mcp")
        assert resource.json()["resource"] == ORIGIN + "/mcp"
        unauthorised = client.post("/mcp", json={})
        assert unauthorised.status_code == 401
        assert "resource_metadata" in unauthorised.headers["www-authenticate"]
        # A local master token must not unlock an externally forwarded host.
        assert client.post("/mcp", json={}, headers={"Authorization": f"Bearer {local_token}"}).status_code == 401
        # The installable phone app exposes its static shell, never owner data.
        shell = client.get("/")
        assert shell.status_code == 200
        assert local_token not in shell.text
        assert client.get("/api/client").status_code == 401
        assert client.post("/api/tools/harness_open_workspace", json={}).status_code == 401
        assert client.get("/api/oauth/requests", headers={"Authorization": f"Bearer {local_token}"}).status_code == 403
        registered = register(client)
        assert registered.status_code == 201, registered.text
        client_id = registered.json()["client_id"]
        auth = authorise(client, client_id)
        assert auth.status_code in {302, 303}, auth.text
        request_id = parse_qs(urlsplit(auth.headers["location"]).query)["request_id"][0]
        assert client.post(f"/api/oauth/requests/{request_id}/approve").status_code == 401
        assert client.get("/oauth/status", params={"request_id": request_id}).json()["status"] == "pending"
        code = approve_and_code(client, auth, local_headers)
        assert exchange(client, client_id, code, "wrong-verifier").status_code == 400
        tokens = exchange(client, client_id, code)
        assert tokens.status_code == 200, tokens.text
        credentials = tokens.json()
        assert credentials["scope"] == SCOPE
        mcp_headers = {"Authorization": f"Bearer {credentials['access_token']}", "Accept": "application/json, text/event-stream"}
        protocol = client.post("/mcp", headers=mcp_headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "Gemini test", "version": "1"}},
        })
        assert protocol.status_code == 200, protocol.text
        assert protocol.json()["result"]["protocolVersion"] == "2025-11-25"
        project_call = client.post("/mcp", headers=mcp_headers, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "harness_list_projects", "arguments": {}},
        })
        assert project_call.status_code == 200, project_call.text
        assert project_call.json()["result"]["structuredContent"]["projects"][0]["id"] == "example"
        assert exchange(client, client_id, code).status_code == 400
        assert asyncio.run(app.state.oauth.verify(credentials["access_token"]))
        # Bearer material is absent from the durable SQLite bytes.
        stored = (tmp_path / "oauth.sqlite3").read_bytes()
        assert credentials["access_token"].encode() not in stored
        assert credentials["refresh_token"].encode() not in stored
        assert code.encode() not in stored
        assert stat.S_IMODE((tmp_path / "oauth.sqlite3").stat().st_mode) == 0o600
        # State survives reconstruction and is audience-bound.
        reloaded = HarnessOAuth(tmp_path / "oauth.sqlite3", ORIGIN)
        assert asyncio.run(reloaded.verify(credentials["access_token"]))
        different_audience = HarnessOAuth(tmp_path / "oauth.sqlite3", "https://different.example")
        assert not asyncio.run(different_audience.verify(credentials["access_token"]))
        refreshed = client.post("/token", data={
            "grant_type": "refresh_token", "client_id": client_id,
            "refresh_token": credentials["refresh_token"],
        })
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()["refresh_token"] == credentials["refresh_token"]
        assert refreshed.json()["access_token"] != credentials["access_token"]
        assert not asyncio.run(app.state.oauth.verify(credentials["access_token"]))
        assert asyncio.run(app.state.oauth.verify(refreshed.json()["access_token"]))
        revoked = client.post("/revoke", data={
            "token": credentials["refresh_token"], "token_type_hint": "refresh_token", "client_id": client_id,
        })
        assert revoked.status_code == 200
        assert not asyncio.run(app.state.oauth.verify(refreshed.json()["access_token"]))
        assert client.post("/token", data={
            "grant_type": "refresh_token", "client_id": client_id, "refresh_token": credentials["refresh_token"],
        }).status_code == 400


def test_oauth_rejects_unapproved_callbacks_resource_scope_and_expiry(tmp_path):
    token_path = tmp_path / "private-token"
    app = build_app(EmptyController(), token_path, public_url=ORIGIN)
    local_headers = {"Host": "127.0.0.1", "Authorization": f"Bearer {token_path.read_text().strip()}"}
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        for callback in [
            "https://evil.example/r/client", "http://oauth-redirect.googleusercontent.com/r/client",
            "https://oauth-redirect.googleusercontent.com.evil.example/r/client",
            "https://oauth-redirect.googleusercontent.com/not-a-callback",
            "http://localhost/callback",
        ]:
            assert register(client, callback).status_code == 400
        client_id = register(client).json()["client_id"]
        wrong_resource = authorise(client, client_id, "https://different.example/mcp")
        assert wrong_resource.status_code == 400 or "error=" in wrong_resource.headers.get("location", "")
        assert app.state.oauth.pending() == []
        auth = authorise(client, client_id)
        code = approve_and_code(client, auth, local_headers)
        with sqlite3.connect(tmp_path / "oauth.sqlite3") as db:
            db.execute("UPDATE codes SET expires=?", (time.time() - 1,))
        assert exchange(client, client_id, code).status_code == 400
        code = approve_and_code(client, authorise(client, client_id), local_headers)
        credentials = exchange(client, client_id, code).json()
        escalation = client.post("/token", data={
            "grant_type": "refresh_token", "client_id": client_id, "refresh_token": credentials["refresh_token"],
            "scope": SCOPE + " administrator",
        })
        assert escalation.status_code == 400
        with sqlite3.connect(tmp_path / "oauth.sqlite3") as db:
            db.execute("UPDATE tokens SET expires=?", (time.time() - 1,))
        assert not asyncio.run(app.state.oauth.verify(credentials["access_token"]))
        assert client.post("/token", data={
            "grant_type": "refresh_token", "client_id": client_id, "refresh_token": credentials["refresh_token"],
        }).status_code == 400


def test_owner_can_deny_without_creating_a_grant(tmp_path):
    token_path = tmp_path / "private-token"
    app = build_app(EmptyController(), token_path, public_url=ORIGIN)
    local_headers = {"Host": "localhost", "Authorization": f"Bearer {token_path.read_text().strip()}"}
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        client_id = register(client).json()["client_id"]
        auth = authorise(client, client_id)
        request_id = parse_qs(urlsplit(auth.headers["location"]).query)["request_id"][0]
        assert client.post(f"/api/oauth/requests/{request_id}/deny", headers=local_headers).status_code == 200
        result = client.get("/oauth/status", params={"request_id": request_id}).json()
        assert parse_qs(urlsplit(result["redirect_url"]).query)["error"] == ["access_denied"]
        with sqlite3.connect(tmp_path / "oauth.sqlite3") as db:
            assert db.execute("SELECT COUNT(*) FROM grants").fetchone()[0] == 0


def test_basic_client_auth_works_without_duplicating_credentials_in_form(tmp_path):
    token_path = tmp_path / "private-token"
    app = build_app(EmptyController(), token_path, public_url=ORIGIN)
    local_headers = {"Host": "localhost", "Authorization": f"Bearer {token_path.read_text().strip()}"}
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        registered = register(client, auth_method="client_secret_basic").json()
        client_id = registered["client_id"]
        code = approve_and_code(client, authorise(client, client_id), local_headers)
        basic = base64.b64encode(f"{client_id}:{registered['client_secret']}".encode()).decode()
        headers = {"Authorization": f"Basic {basic}"}
        token = client.post("/token", headers=headers, data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK, "code_verifier": VERIFIER,
        })
        assert token.status_code == 200, token.text
        credentials = token.json()
        revoked = client.post("/revoke", headers=headers, data={"token": credentials["refresh_token"]})
        assert revoked.status_code == 200, revoked.text
        assert not asyncio.run(app.state.oauth.verify(credentials["access_token"]))


def test_public_registration_bounds_streamed_body_and_stored_metadata(tmp_path):
    app = build_app(EmptyController(), tmp_path / "private-token", public_url=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as client:
        large_body = json.dumps({
            "client_name": "x" * (MAX_BODY + 1), "redirect_uris": [CALLBACK],
        }).encode()
        chunks = (large_body[offset:offset + 4096] for offset in range(0, len(large_body), 4096))
        response = client.post("/register", content=chunks, headers={"Content-Type": "application/json"})
        assert "content-length" not in response.request.headers
        assert response.status_code == 413
        response = client.post("/register", json={"client_name": "x" * 201, "redirect_uris": [CALLBACK]})
        assert response.status_code == 400
        response = client.post("/register", json={
            "client_name": "Short name", "redirect_uris": [CALLBACK],
            "contacts": ["x" * 16384],
        })
        assert response.status_code == 400
        with sqlite3.connect(tmp_path / "oauth.sqlite3") as db:
            assert db.execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 0
