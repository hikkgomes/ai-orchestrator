"""Private OAuth grants with SDK protocol handling and local owner consent."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import secrets
import sqlite3
import stat
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.server.auth.routes import create_auth_routes, create_protected_resource_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

SCOPE = "harness:control"
ACCESS_LIFETIME = 60 * 60
REFRESH_LIFETIME = 90 * 24 * 60 * 60
CONSENT_LIFETIME = 10 * 60
CODE_LIFETIME = 60
GOOGLE_CALLBACK_HOSTS = frozenset({
    "oauth-redirect.googleusercontent.com",
    "oauth-redirect-sandbox.googleusercontent.com",
    "oauth-redirect-test.googleusercontent.com",
})


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _redirect(uri: str, values: dict[str, str | None]) -> str:
    parsed = urlsplit(uri)
    query = [(key, value) for key, value in parse_qsl(parsed.query) if key not in values]
    query.extend((key, value) for key, value in values.items() if value is not None)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ""))


class _SDKFormCompatibility:
    """Normalise two optional form fields for mcp 1.29/1.30 OAuth handlers.

    The SDK requires client_id in the form even for HTTP Basic and requires the
    optional client_secret key at revocation. It still performs all credential,
    PKCE and grant validation after this transport-only normalisation.
    """

    def __init__(self, app: ASGIApp, *, revoke: bool):
        self.app = app
        self.revoke = revoke

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
            await self.app(scope, receive, send)
            return
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > 1024 * 1024:
                await JSONResponse({"error": "invalid_request"}, 413)(scope, receive, send)
                return
        try:
            pairs = parse_qsl(body.decode(), keep_blank_values=True)
        except UnicodeDecodeError:
            await JSONResponse({"error": "invalid_request"}, 400)(scope, receive, send)
            return
        fields = dict(pairs)
        if len(pairs) != len(fields):
            await JSONResponse({"error": "invalid_request", "error_description": "Duplicate OAuth fields."}, 400)(scope, receive, send)
            return
        authorization = request.headers.get("authorization", "")
        if "client_id" not in fields and authorization.startswith("Basic "):
            try:
                credentials = base64.b64decode(authorization[6:], validate=True).decode()
                if ":" in credentials:
                    fields["client_id"] = unquote(credentials.split(":", 1)[0])
            except (ValueError, UnicodeDecodeError, binascii.Error):
                pass  # The SDK returns the authentication error.
        if self.revoke:
            fields.setdefault("client_secret", "")
        normalised = urlencode(fields).encode()
        new_scope = dict(scope)
        new_scope["headers"] = [
            (key, value) for key, value in scope["headers"] if key.lower() != b"content-length"
        ] + [(b"content-length", str(len(normalised)).encode())]
        delivered = False

        async def receive_form():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": normalised, "more_body": False}
            return await receive()

        await self.app(new_scope, receive_form, send)


class HarnessOAuth:
    """OAuthAuthorizationServerProvider implementation for one local owner.

    The MCP SDK validates redirect matching, client credentials and PKCE. This
    provider records explicit owner grants and consumes codes transactionally.
    """

    def __init__(self, path: Path, public_url: str, *, allow_loopback_redirects: bool = False):
        parsed = urlsplit(public_url)
        if (
            parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
        ):
            raise ValueError("The public URL must be an HTTPS origin without a path or credentials.")
        self.issuer = public_url.rstrip("/")
        self.resource = self.issuer + "/mcp"
        self.path = Path(path)
        self.allow_loopback_redirects = allow_loopback_redirects
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if self.path.is_symlink() or not stat.S_ISREG(self.path.stat().st_mode):
                raise ValueError("OAuth state must be stored in a regular private file.")
            os.chmod(self.path, 0o600)
        else:
            os.close(fd)
        with self._database() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS clients (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS consents (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, expires REAL NOT NULL, status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS codes (digest TEXT PRIMARY KEY, payload TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS grants (
                    id TEXT PRIMARY KEY, client_id TEXT NOT NULL, resource TEXT NOT NULL, scopes TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tokens (
                    digest TEXT PRIMARY KEY, kind TEXT NOT NULL, grant_id TEXT NOT NULL,
                    payload TEXT NOT NULL, expires REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS token_grant ON tokens (grant_id);
            """)

    @contextmanager
    def _database(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._database() as db:
            row = db.execute("SELECT payload FROM clients WHERE id = ?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row["payload"]) if row else None

    def _valid_redirect(self, uri: str) -> bool:
        parsed = urlsplit(uri)
        if parsed.username or parsed.password or parsed.fragment:
            return False
        try:
            port = parsed.port
        except ValueError:
            return False
        if self.allow_loopback_redirects and parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
            return parsed.scheme == "http"
        return (
            parsed.scheme == "https"
            and port in {None, 443}
            and parsed.hostname in GOOGLE_CALLBACK_HOSTS
            and parsed.path.startswith(("/r/", "/a/"))
        )

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.client_id or not client_info.redirect_uris:
            raise RegistrationError("invalid_client_metadata", "A client ID and redirect URI are required.")
        payload = client_info.model_dump_json()
        if (
            len(payload.encode()) > 16384
            or len(client_info.client_name or "") > 200
            or len(client_info.redirect_uris) > 10
            or any(len(str(uri)) > 2048 for uri in client_info.redirect_uris)
        ):
            raise RegistrationError("invalid_client_metadata", "Client metadata exceeds this private server's limits.")
        if any(not self._valid_redirect(str(uri)) for uri in client_info.redirect_uris):
            raise RegistrationError("invalid_redirect_uri", "Use an official Google OAuth callback URL.")
        if client_info.scope and set(client_info.scope.split()) - {SCOPE}:
            raise RegistrationError("invalid_client_metadata", "Unsupported scope.")
        with self._database() as db:
            if db.execute("SELECT COUNT(*) FROM clients").fetchone()[0] >= 1000:
                raise RegistrationError("invalid_client_metadata", "The private server's client limit was reached.")
            db.execute("INSERT INTO clients VALUES (?, ?)", (client_info.client_id, payload))

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource != self.resource:
            raise AuthorizeError("invalid_request", "The requested resource is not this harness.")
        if not self._valid_redirect(str(params.redirect_uri)):
            raise AuthorizeError("invalid_request", "The callback URL is not allowed.")
        scopes = params.scopes or [SCOPE]
        if set(scopes) != {SCOPE}:
            raise AuthorizeError("invalid_scope", "Request the harness:control scope.")
        request_id = secrets.token_urlsafe(32)
        payload = {
            "client_id": client.client_id,
            "client_name": client.client_name or "Gemini",
            "params": params.model_dump(mode="json"),
            "created_at": int(time.time()),
            "verification_code": secrets.token_hex(3).upper(),
        }
        with self._database() as db:
            db.execute("DELETE FROM consents WHERE expires < ?", (time.time(),))
            db.execute("DELETE FROM codes WHERE expires < ?", (time.time(),))
            if db.execute("SELECT COUNT(*) FROM consents").fetchone()[0] >= 100:
                raise AuthorizeError("temporarily_unavailable", "Too many pending connection requests.")
            db.execute("INSERT INTO consents VALUES (?, ?, ?, 'pending')", (
                request_id, json.dumps(payload), time.time() + CONSENT_LIFETIME,
            ))
        return self.issuer + "/oauth/consent?request_id=" + request_id

    def pending(self) -> list[dict[str, Any]]:
        with self._database() as db:
            rows = db.execute(
                "SELECT id, payload, expires FROM consents WHERE status = 'pending' AND expires > ? ORDER BY expires",
                (time.time(),),
            ).fetchall()
        return [{
            "id": row["id"],
            "client_name": (payload := json.loads(row["payload"]))["client_name"],
            "verification_code": payload["verification_code"],
            "redirect_host": urlsplit(payload["params"]["redirect_uri"]).hostname,
            "redirect_uri": payload["params"]["redirect_uri"],
            "scopes": [SCOPE],
            "resource": self.resource,
            "created_at": payload["created_at"],
            "expires_at": row["expires"],
        } for row in rows]

    def decide(self, request_id: str, allow: bool) -> dict[str, Any]:
        with self._database() as db:
            changed = db.execute(
                "UPDATE consents SET status = ? WHERE id = ? AND status = 'pending' AND expires > ?",
                ("approved" if allow else "denied", request_id, time.time()),
            ).rowcount
        if not changed:
            raise ValueError("The connection request expired or has already been handled.")
        return {"status": "approved" if allow else "denied"}

    def consent_status(self, request_id: str) -> dict[str, Any]:
        # Codes are returned once to the initiating browser; only hashes persist.
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM consents WHERE id = ?", (request_id,)).fetchone()
            if not row or row["expires"] <= time.time():
                return {"status": "expired"}
            payload = json.loads(row["payload"])
            params = AuthorizationParams.model_validate(payload["params"])
            if row["status"] == "approved":
                code = secrets.token_urlsafe(48)
                authorization = AuthorizationCode(
                    code=code, scopes=[SCOPE], expires_at=time.time() + CODE_LIFETIME,
                    client_id=payload["client_id"], code_challenge=params.code_challenge,
                    redirect_uri=params.redirect_uri,
                    redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                    resource=self.resource, subject="local-owner",
                )
                db.execute("INSERT INTO codes VALUES (?, ?, ?)", (
                    _digest(code), authorization.model_dump_json(exclude={"code"}), authorization.expires_at,
                ))
                db.execute("UPDATE consents SET status = 'delivered' WHERE id = ?", (request_id,))
                return {"status": "approved", "redirect_url": _redirect(str(params.redirect_uri), {"code": code, "state": params.state})}
            if row["status"] == "denied":
                db.execute("UPDATE consents SET status = 'delivered' WHERE id = ?", (request_id,))
                return {"status": "denied", "redirect_url": _redirect(str(params.redirect_uri), {"error": "access_denied", "state": params.state})}
            return {"status": row["status"], "client_name": payload["client_name"], "verification_code": payload["verification_code"]}

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        with self._database() as db:
            row = db.execute("SELECT payload, expires FROM codes WHERE digest = ?", (_digest(authorization_code),)).fetchone()
        if not row or row["expires"] <= time.time():
            return None
        value = json.loads(row["payload"])
        if value["client_id"] != client.client_id or value["resource"] != self.resource:
            return None
        return AuthorizationCode(code=authorization_code, **value)

    def _issue_access(self, db: sqlite3.Connection, grant_id: str, client_id: str, scopes: list[str]) -> str:
        token = secrets.token_urlsafe(48)
        expires = int(time.time()) + ACCESS_LIFETIME
        payload = {"client_id": client_id, "scopes": scopes, "resource": self.resource, "subject": "local-owner"}
        db.execute("INSERT INTO tokens VALUES (?, 'access', ?, ?, ?)", (_digest(token), grant_id, json.dumps(payload), expires))
        return token

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            deleted = db.execute(
                "DELETE FROM codes WHERE digest = ? AND expires > ?", (_digest(authorization_code.code), time.time())
            ).rowcount
            if deleted != 1 or authorization_code.client_id != client.client_id or authorization_code.resource != self.resource:
                raise TokenError("invalid_grant", "The authorisation code is invalid or was already used.")
            grant_id = secrets.token_urlsafe(32)
            db.execute("INSERT INTO grants VALUES (?, ?, ?, ?)", (grant_id, client.client_id, self.resource, json.dumps(authorization_code.scopes)))
            refresh = secrets.token_urlsafe(48)
            payload = {"client_id": client.client_id, "scopes": authorization_code.scopes, "resource": self.resource, "subject": "local-owner"}
            db.execute("INSERT INTO tokens VALUES (?, 'refresh', ?, ?, ?)", (
                _digest(refresh), grant_id, json.dumps(payload), int(time.time()) + REFRESH_LIFETIME,
            ))
            access = self._issue_access(db, grant_id, client.client_id, authorization_code.scopes)
        return OAuthToken(access_token=access, refresh_token=refresh, expires_in=ACCESS_LIFETIME, scope=" ".join(authorization_code.scopes))

    def _token_record(self, token: str, kind: str) -> dict[str, Any] | None:
        with self._database() as db:
            row = db.execute(
                "SELECT t.* FROM tokens t JOIN grants g ON g.id=t.grant_id WHERE t.digest=? AND t.kind=? AND t.expires>? AND g.resource=?",
                (_digest(token), kind, time.time(), self.resource),
            ).fetchone()
        if not row:
            return None
        value = json.loads(row["payload"])
        if value.get("resource") != self.resource or set(value.get("scopes", [])) != {SCOPE}:
            return None
        return {**value, "expires_at": int(row["expires"]), "grant_id": row["grant_id"]}

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        value = self._token_record(refresh_token, "refresh")
        if not value or value["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=value["client_id"], scopes=value["scopes"], expires_at=value["expires_at"], subject=value["subject"])

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        if set(scopes) != {SCOPE}:
            raise TokenError("invalid_scope", "The requested scope is not granted.")
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT t.* FROM tokens t JOIN grants g ON g.id=t.grant_id WHERE t.digest=? AND t.kind='refresh' AND t.expires>? AND g.client_id=? AND g.resource=?",
                (_digest(refresh_token.token), time.time(), client.client_id, self.resource),
            ).fetchone()
            if not row:
                raise TokenError("invalid_grant", "The refresh grant expired or was revoked.")
            # Google Persistent Linking requires a stable refresh token. Access
            # tokens rotate; revocation always removes the entire paired grant.
            db.execute("UPDATE tokens SET expires=? WHERE digest=?", (int(time.time()) + REFRESH_LIFETIME, _digest(refresh_token.token)))
            db.execute("DELETE FROM tokens WHERE grant_id=? AND kind='access'", (row["grant_id"],))
            access = self._issue_access(db, row["grant_id"], client.client_id, scopes)
        return OAuthToken(access_token=access, refresh_token=refresh_token.token, expires_in=ACCESS_LIFETIME, scope=" ".join(scopes))

    async def load_access_token(self, token: str) -> AccessToken | None:
        value = self._token_record(token, "access")
        if not value:
            return None
        value.pop("grant_id")
        return AccessToken(token=token, **value)

    async def verify(self, token: str) -> bool:
        return await self.load_access_token(token) is not None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT grant_id FROM tokens WHERE digest=?", (_digest(token.token),)).fetchone()
            if row:
                db.execute("DELETE FROM tokens WHERE grant_id=?", (row["grant_id"],))
                db.execute("DELETE FROM grants WHERE id=?", (row["grant_id"],))

    def routes(self) -> list[Route]:
        sdk_routes = create_auth_routes(
            self,
            AnyHttpUrl(self.issuer),
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE],
            ),
            revocation_options=RevocationOptions(enabled=True),
        )
        sdk_routes += create_protected_resource_routes(
            AnyHttpUrl(self.resource), [AnyHttpUrl(self.issuer)], scopes_supported=[SCOPE], resource_name="AI Harness",
        )
        sdk_routes = [
            Route(route.path, _SDKFormCompatibility(route.app, revoke=route.path == "/revoke"), methods=list(route.methods))
            if route.path in {"/token", "/revoke"} else route
            for route in sdk_routes
        ]

        async def consent(_request: Request) -> Response:
            return HTMLResponse(CONSENT_HTML, headers={
                "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            })

        async def status(request: Request) -> Response:
            result = self.consent_status(request.query_params.get("request_id", ""))
            return JSONResponse(result, headers={"Cache-Control": "no-store"})

        async def pending(request: Request) -> Response:
            if not getattr(request.state, "harness_owner", False):
                return JSONResponse({"error": "Local owner session required."}, 403)
            return JSONResponse({"requests": self.pending()}, headers={"Cache-Control": "no-store"})

        async def decision(request: Request) -> Response:
            if not getattr(request.state, "harness_owner", False):
                return JSONResponse({"error": "Local owner session required."}, 403)
            if request.path_params["decision"] not in {"approve", "deny"}:
                return JSONResponse({"error": "Unknown consent action."}, 404)
            try:
                result = self.decide(request.path_params["request_id"], request.path_params["decision"] == "approve")
            except ValueError as error:
                return JSONResponse({"error": str(error)}, 400)
            return JSONResponse(result)

        return [
            *sdk_routes,
            Route("/oauth/consent", consent, methods=["GET"]),
            Route("/oauth/status", status, methods=["GET"]),
            Route("/api/oauth/requests", pending, methods=["GET"]),
            Route("/api/oauth/requests/{request_id}/{decision}", decision, methods=["POST"]),
        ]


CONSENT_HTML = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Connect AI Harness</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f2f4f0;color:#17231c;font:15px/1.6 system-ui,sans-serif}.card{max-width:430px;margin:24px;padding:34px;background:white;border:1px solid #dde3dc;border-radius:16px}h1{font-size:23px;margin:0 0 12px}p{color:#667267}small{color:#667267}strong{color:#256342}</style>
<div class="card"><h1>Approve on your computer</h1><p id="status">Open your local AI Harness workspace and approve the request with this matching code. Keep this page open.</p><p><strong id="verification" style="font:700 28px monospace;letter-spacing:5px">…</strong></p><small>The connection can read your registered projects and run, steer or stop coding tasks. It cannot register new local folders.</small></div>
<script>const id=new URLSearchParams(location.search).get('request_id');const status=document.getElementById('status');let stopped=false;async function poll(){if(stopped)return;try{const response=await fetch('/oauth/status?request_id='+encodeURIComponent(id||''),{cache:'no-store'});const result=await response.json();if(result.verification_code)document.getElementById('verification').textContent=result.verification_code;if(result.redirect_url){stopped=true;location.replace(result.redirect_url);return}if(result.status==='expired'||result.status==='delivered'){stopped=true;status.textContent='This connection request has expired or was already completed. Return to Gemini and start the connection again.';return}}catch{status.textContent='Waiting to reconnect to your computer…'}setTimeout(poll,1500)}poll();</script></html>"""
