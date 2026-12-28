"""Authenticated local HTTP and MCP interfaces for the persistent controller."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import secrets
import socket
import stat
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError, validate_call
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from .projects import choose_folder
from .files import Attachments, MAX_UPLOAD_BODY, SAFE_IMAGES, list_files, read_file, task_diff
from .mobile import DEVICE_COOKIE, DEVICE_LIFETIME, DeviceStore, PushService, monitor_notifications
from .remote_nodes import NodeClient, NodeError, NodeRegistry

RESOURCE_URI = "ui://harness/workspace/v1.html"
RESOURCE_MIME = "text/html;profile=mcp-app"
SESSION_COOKIE = "harness_session"
SESSION_LIFETIME = 12 * 60 * 60
MAX_BODY = 1024 * 1024
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

Identifier = Annotated[str, Field(min_length=1, max_length=256)]
Message = Annotated[str, Field(min_length=1)]
RequestId = Annotated[str, Field(min_length=1, max_length=128)]
TokenVerifier = Callable[[str], Awaitable[bool]]


def load_or_create_token(path: Path) -> str:
    """Keep the bearer credential outside the repo and outside served HTML."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
            raise ValueError("The harness token must be a regular private file.")
        os.chmod(path, 0o600)
    else:
        with os.fdopen(fd, "w") as stream:
            stream.write(secrets.token_urlsafe(48) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
    token = path.read_text().strip()
    if len(token) < 32 or any(char.isspace() for char in token):
        raise ValueError("The harness token file contains an invalid credential.")
    return token


def _session_cookie(token: str) -> str:
    payload = f"{int(time.time()) + SESSION_LIFETIME}.{secrets.token_urlsafe(24)}"
    signature = hmac.new(token.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def _session_expiry(cookie: str, token: str) -> int | None:
    try:
        expires, nonce, signature = cookie.split(".")
        payload = f"{expires}.{nonce}"
        expected = hmac.new(token.encode(), payload.encode(), hashlib.sha256).hexdigest()
        expiry = int(expires)
        return expiry if expiry > time.time() and hmac.compare_digest(signature, expected) else None
    except (ValueError, TypeError):
        return None


def _valid_session(cookie: str, token: str) -> bool:
    return _session_expiry(cookie, token) is not None


def _hostname(value: str) -> str | None:
    try:
        parsed = urlsplit("//" + value)
        if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            return None
        _ = parsed.port
        return parsed.hostname
    except ValueError:
        return None


class HarnessAccess:
    """Authenticate MCP independently of browser cookies; reject cross-origin writes."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        token: str,
        allowed_hosts: list[str],
        allowed_origins: list[str],
        token_verifier: TokenVerifier | None = None,
        public_paths: set[str] | None = None,
        resource_metadata_url: str | None = None,
        devices: DeviceStore | None = None,
    ) -> None:
        self.app = app
        self.token = token
        self.allowed_hosts = frozenset(allowed_hosts)
        self.allowed_origins = frozenset(allowed_origins)
        self.token_verifier = token_verifier
        self.public_paths = public_paths or set()
        self.resource_metadata_url = resource_metadata_url
        self.devices = devices

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        host_header = request.headers.get("host", "")
        hostname = _hostname(host_header)
        if hostname not in self.allowed_hosts:
            await JSONResponse({"error": "Host is not allowed."}, 421)(scope, receive, send)
            return
        path = request.url.path
        upload = (
            path == "/api/attachments"
            or path == "/api/tools/harness_upload_attachment"
            or (path.startswith("/api/nodes/") and path.endswith("/attachments"))
        )
        body_limit = MAX_UPLOAD_BODY if upload else MAX_BODY
        try:
            length = int(request.headers.get("content-length", "0"))
            if length < 0:
                raise ValueError
            if length > body_limit:
                await JSONResponse({"error": "Request exceeds this endpoint's size limit."}, 413)(scope, receive, send)
                return
        except ValueError:
            await JSONResponse({"error": "Invalid content length."}, 400)(scope, receive, send)
            return
        # Check actual streamed bytes too. Content-Length is absent on chunked
        # requests and cannot protect the public SDK OAuth handlers on its own.
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > body_limit:
                await JSONResponse({"error": "Request exceeds this endpoint's size limit."}, 413)(scope, receive, send)
                return
            if not message.get("more_body", False):
                break
        original_receive = receive
        delivered = False

        async def replay_body():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await original_receive()

        receive = replay_body
        if path in self.public_paths:
            # OAuth clients use cross-site redirects and token exchanges. These
            # routes use the SDK's OAuth validation, never browser session auth.
            await self.app(scope, receive, send)
            return
        origin = request.headers.get("origin")
        same_origin = f"{scope.get('scheme', 'http')}://{host_header}"
        if origin is not None and origin != same_origin and origin not in self.allowed_origins:
            await JSONResponse({"error": "Origin is not allowed."}, 403)(scope, receive, send)
            return
        # A link from another site may open the public app shell. Its private
        # APIs still require authentication and reject cross-site requests.
        # A service worker forwarding navigation may report destination=empty.
        public_navigation = (
            path == "/" and request.method in {"GET", "HEAD"}
            and request.headers.get("sec-fetch-mode") == "navigate"
            and request.headers.get("sec-fetch-dest") in {"document", "empty"}
        )
        if request.headers.get("sec-fetch-site") == "cross-site" and not public_navigation:
            await JSONResponse({"error": "Cross-site requests are not allowed."}, 403)(scope, receive, send)
            return

        if path in {"/", "/health", "/manifest.webmanifest", "/service-worker.js", "/icon.svg", "/icon-192.png", "/icon-512.png"} and request.method in {"GET", "HEAD"}:
            await self.app(scope, receive, send)
            return

        if path == "/api/pair" and request.method == "POST":
            # Cloudflare connects to our loopback-only listener over HTTP. The
            # exact configured HTTPS origin is authoritative; never trust an
            # arbitrary forwarded-proto header to create a secure context.
            public_https = f"https://{host_header}" in self.allowed_origins
            if origin is None or (hostname not in LOCAL_HOSTS and scope.get("scheme") != "https" and not public_https):
                await JSONResponse({"error": "Pair from the secure Relay page."}, 403)(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return

        authorization = request.headers.get("authorization", "")
        bearer = authorization[7:] if authorization.startswith("Bearer ") else ""
        local_bearer = hostname in LOCAL_HOSTS and bool(bearer) and hmac.compare_digest(bearer, self.token)
        authorised = local_bearer
        if path == "/mcp" and not authorised and bearer and self.token_verifier is not None:
            authorised = await self.token_verifier(bearer)

        # A browser session cannot be reused as MCP authentication.
        session_expiry = _session_expiry(request.cookies.get(SESSION_COOKIE, ""), self.token) if hostname in LOCAL_HOSTS and path.startswith("/api/") else None
        browser_session = session_expiry is not None
        device = self.devices.authenticate(request.cookies.get(DEVICE_COOKIE, "")) if self.devices and path.startswith("/api/") else None
        if not authorised and not browser_session and not device:
            await JSONResponse(
                {"error": "Unlock this workspace to continue."},
                403 if bearer and hostname not in LOCAL_HOSTS and path != "/mcp" else 401,
                headers={"WWW-Authenticate": (
                    f'Bearer resource_metadata="{self.resource_metadata_url}"'
                    if self.resource_metadata_url and hostname not in LOCAL_HOSTS
                    else 'Bearer realm="ai-harness"'
                )},
            )(scope, receive, send)
            return
        if path.startswith("/api/") and request.method not in {"GET", "HEAD", "OPTIONS"}:
            if not local_bearer and origin is None:
                await JSONResponse({"error": "A same-origin browser request is required."}, 403)(
                    scope, receive, send
                )
                return
        if (path.startswith("/api/oauth/") or (path == "/api/session" and request.method == "POST")) and hostname not in LOCAL_HOSTS:
            await JSONResponse({"error": "This action is available on the local computer only."}, 403)(
                scope, receive, send
            )
            return
        if path.startswith("/api/oauth/") and not (local_bearer or browser_session):
            await JSONResponse({"error": "This action requires a local owner session."}, 403)(
                scope, receive, send
            )
            return
        if path == "/api/session" and request.method == "POST" and not local_bearer:
            await JSONResponse({"error": "Use the local harness credential to unlock."}, 401)(
                scope, receive, send
            )
            return
        scope.setdefault("state", {})["harness_local_bearer"] = local_bearer
        # A local owner can also have a revocable device cookie for push. That
        # cookie must neither reduce owner access nor grant it to a paired phone.
        scope["state"]["harness_owner"] = bool(local_bearer or browser_session)
        scope["state"]["harness_device"] = device
        peer = request.headers.get("x-relay-peer") == "1"
        if peer and (not local_bearer or path.startswith("/api/nodes")):
            await JSONResponse({"error": "Relay peers cannot chain host connections."}, 403)(scope, receive, send)
            return
        scope["state"]["harness_peer"] = peer
        should_refresh_session = (
            browser_session
            and session_expiry is not None
            and path != "/api/session"
            and session_expiry - time.time() < SESSION_LIFETIME / 2
        )
        if not should_refresh_session:
            await self.app(scope, receive, send)
            return
        refreshed = _session_cookie(self.token)
        secure_attr = "; Secure" if scope.get("scheme") == "https" else ""
        cookie_header = f"{SESSION_COOKIE}={refreshed}; Max-Age={SESSION_LIFETIME}; Path=/api; HttpOnly; SameSite=strict{secure_attr}".encode()

        async def send_with_refresh(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"set-cookie", cookie_header))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_refresh)


def build_app(
    controller: Any,
    token_path: Path,
    *,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
    token_verifier: TokenVerifier | None = None,
    public_url: str | None = None,
) -> Starlette:
    """Build the daemon ASGI app. Its lifespan owns controller and MCP sessions."""
    token = load_or_create_token(token_path)
    data_dir = Path(token_path).parent
    devices = DeviceStore(data_dir)
    attachment_store = Attachments(data_dir)
    nodes = NodeRegistry(data_dir)
    push = PushService(devices, public_url)
    shutdown_event = asyncio.Event()
    oauth = None
    oauth_routes: list[Route] = []
    if public_url:
        from .oauth import HarnessOAuth
        oauth = HarnessOAuth(Path(token_path).parent / "oauth.sqlite3", public_url)
        oauth_routes = oauth.routes()
        token_verifier = oauth.verify
    hosts = list(LOCAL_HOSTS) + list(allowed_hosts or [])
    if oauth:
        hosts.append(urlsplit(oauth.issuer).hostname)
    origins = list(allowed_origins or [])
    if oauth:
        origins.append(oauth.issuer)
    mcp = FastMCP(
        "Relay",
        instructions=(
            "Manage the user's registered coding projects and durable multi-provider tasks. "
            "Read task evidence before reporting completion. A queued or blocked job is not complete. "
            "Starting, steering, resuming and cancelling work change persistent state. "
            "Use the user's current conversation as intent; the controller owns execution and reviews."
        ),
        stateless_http=True,
        json_response=True,
        streamable_http_path="/mcp",
        max_request_body_size=MAX_BODY,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[f"{host}:*" if ":" not in host else f"[{host}]:*" for host in hosts] + hosts,
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", *origins],
        ),
    )
    dispatch: dict[str, Callable[..., Any]] = {}

    def tool(*, writes: bool = False, meta: dict[str, Any] | None = None, idempotent: bool = True, title: str | None = None):
        def register(fn: Callable[..., Any]):
            dispatch[fn.__name__] = validate_call(fn)
            mcp.add_tool(
                fn,
                name=fn.__name__,
                title=title,
                annotations=ToolAnnotations(
                    readOnlyHint=not writes,
                    destructiveHint=writes,
                    idempotentHint=idempotent,
                    openWorldHint=writes,
                ),
                meta=meta,
                structured_output=True,
            )
            return fn
        return register

    @tool(title="Relay", meta={
        "ui": {"resourceUri": RESOURCE_URI},
        "openai/ui": {"entrypoints": [{"type": "global"}, {"type": "thread"}]},
    })
    async def harness_open_workspace() -> dict[str, Any]:
        """Open the persistent Gemini workspace and current project/task status."""
        return controller.snapshot()

    @tool()
    async def harness_list_projects() -> dict[str, Any]:
        """List registered local coding projects. Does not read arbitrary paths."""
        return {"projects": controller.list_projects()}

    @tool(writes=True, idempotent=False)
    async def harness_create_conversation(project_id: Identifier | None = None, provider: str | None = None) -> dict[str, Any]:
        """Create a coordinator conversation, optionally attached to a registered project."""
        return controller.create_conversation(project_id, provider)

    @tool()
    async def harness_list_conversations(project_id: str | None = None) -> dict[str, Any]:
        """List saved conversations so any interface can resume the same work."""
        return {"conversations": controller.list_conversations(project_id)}

    @tool()
    async def harness_conversation(conversation_id: Identifier) -> dict[str, Any]:
        """Read the authoritative coordinator conversation and chronological messages."""
        return controller.conversation(conversation_id)

    @tool(writes=True)
    async def harness_send_message(
        conversation_id: Identifier, message: str, request_id: RequestId,
        prompt_overrides: dict[str, Any] | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Queue text or uploaded attachments to the coordinator. Reuse request_id only when retrying that message."""
        options = {}
        if prompt_overrides is not None:
            options["prompt_overrides"] = prompt_overrides
        if attachments is not None:
            options["attachments"] = attachment_store.references(attachments)
        if not message.strip() and not options.get("attachments"):
            raise ValueError("A message or attachment is required.")
        return await controller.send_message(conversation_id, message, request_id, **options)

    @tool(writes=True)
    async def harness_start_task(
        project_id: Identifier,
        goal: Message,
        units: list[dict[str, Any]] | None = None,
        conversation_id: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Start authorised repository work with required implementation, checks and review stages."""
        return await controller.start_task(project_id, goal, units, conversation_id, request_id)

    @tool()
    async def harness_list_tasks(project_id: str | None = None) -> dict[str, Any]:
        """List durable tasks, including running, blocked and completed work."""
        return {"tasks": controller.tasks(project_id)}

    @tool()
    async def harness_task(task_id: Identifier) -> dict[str, Any]:
        """Read task increments, provider receipts, check results and blocking reasons."""
        return controller.task(task_id)

    @tool()
    async def harness_events(
        after: Annotated[int, Field(ge=0)] = 0,
        conversation_id: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """Read up to 200 persisted events after a cursor; polling never launches new work."""
        events = controller.events(after, conversation_id, task_id)
        page = events[:200]
        return {
            "events": page,
            "next_cursor": page[-1]["id"] if page else after,
            "has_more": len(events) > len(page),
        }

    @tool(writes=True)
    async def harness_steer_task(task_id: Identifier, message: Message, request_id: RequestId) -> dict[str, Any]:
        """Add the user's steering to an existing task without discarding its goal or evidence."""
        return await controller.steer_task(task_id, message, request_id)

    @tool(writes=True)
    async def harness_cancel_task(task_id: Identifier) -> dict[str, Any]:
        """Stop a task's actual worker processes and retain its recoverable changes."""
        return await controller.cancel_task(task_id)

    @tool(writes=True)
    async def harness_resume_task(task_id: Identifier) -> dict[str, Any]:
        """Resume interrupted or blocked work using saved state and revalidated evidence."""
        return await controller.resume_task(task_id)

    @tool(writes=True)
    async def harness_integrate_task(task_id: Identifier) -> dict[str, Any]:
        """Apply reviewed commits to the unchanged, clean original branch, without squashing or pushing."""
        return await controller.integrate_task(task_id)

    # Routing preferences can change future worker instructions. Keep owner
    # management off the public MCP surface, including for valid OAuth clients.
    # The local stdio bridge advertises these actions only to its embedded app.
    async def harness_routing_knowledge() -> dict[str, Any]:
        return controller.routing_knowledge()

    async def harness_update_routing(
        expected_revision: Annotated[int, Field(ge=1)],
        preferences: dict[str, Any] | None = None,
        entries: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        knowledge = {}
        if preferences is not None:
            knowledge["preferences"] = preferences
        if entries is not None:
            knowledge["entries"] = entries
        return controller.update_routing(knowledge, expected_revision)

    async def harness_refresh_routing() -> dict[str, Any]:
        return controller.refresh_routing_evidence()

    async def harness_refresh_models(
        conversation_id: Identifier | None = None,
        project_id: Identifier | None = None,
    ) -> dict[str, Any]:
        return await controller.refresh_models(conversation_id=conversation_id, project_id=project_id)

    async def harness_pick_folder(
        purpose: Literal["open", "parent"] = "open",
        initial_path: str | None = None,
    ) -> dict[str, Any]:
        return await choose_folder(initial_path=initial_path, purpose=purpose)

    async def harness_open_project(path: Message, name: str | None = None) -> dict[str, Any]:
        return controller.register_project(path, name)

    async def harness_create_project(parent_path: Message, name: Identifier, request_id: RequestId) -> dict[str, Any]:
        return await controller.create_project(parent_path, name, request_id)

    async def harness_create_chat(
        request_id: RequestId,
        project_id: Identifier | None = None,
        title: str | None = None,
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        await controller._ensure_models()
        return controller.create_conversation(project_id, title=title, settings=settings, request_id=request_id)

    async def harness_conversation_settings(conversation_id: Identifier) -> dict[str, Any]:
        return controller.conversation_settings(conversation_id)

    async def harness_update_conversation_settings(
        conversation_id: Identifier,
        settings: dict[str, Any],
        expected_revision: Annotated[int, Field(ge=1)],
    ) -> dict[str, Any]:
        await controller._ensure_models()
        return controller.update_conversation_settings(conversation_id, settings, expected_revision)

    async def harness_update_conversation_title(conversation_id: Identifier, title: Identifier) -> dict[str, Any]:
        return controller.update_conversation_title(conversation_id, title)

    async def harness_attach_conversation_project(conversation_id: Identifier, project_id: Identifier) -> dict[str, Any]:
        return controller.attach_conversation_project(conversation_id, project_id)

    async def harness_upload_attachment(name: Identifier, data: str, content_type: str = "application/octet-stream") -> dict[str, Any]:
        return attachment_store.upload(name, data, content_type)

    async def harness_search_conversations(query: str) -> dict[str, Any]:
        return {"results": controller.search_conversations(query)}

    async def harness_retry_message(conversation_id: Identifier, message_id: Annotated[int, Field(ge=1)]) -> dict[str, Any]:
        return await controller.retry_message(conversation_id, message_id)

    async def harness_resolve_approval(approval_id: Identifier, decision: Literal["allow", "deny"]) -> dict[str, Any]:
        return controller.resolve_approval(approval_id, decision)

    async def harness_task_diff(task_id: Identifier) -> dict[str, Any]:
        task = controller.task(task_id)
        return await asyncio.to_thread(task_diff, task)

    async def harness_project_files(project_id: Identifier, path: str = "") -> dict[str, Any]:
        return list_files(controller, project_id, path)

    async def harness_project_file(project_id: Identifier, path: str) -> dict[str, Any]:
        return read_file(controller, project_id, path)

    for action in (
        harness_routing_knowledge, harness_update_routing, harness_refresh_routing, harness_refresh_models,
        harness_pick_folder, harness_open_project, harness_create_project,
        harness_create_chat, harness_conversation_settings,
        harness_update_conversation_settings, harness_update_conversation_title,
        harness_attach_conversation_project, harness_upload_attachment,
        harness_resolve_approval, harness_retry_message,
        harness_task_diff, harness_project_files, harness_project_file, harness_search_conversations,
    ):
        dispatch[action.__name__] = validate_call(action)

    web_path = Path(__file__).parent / "web" / "panel.html"

    @mcp.resource(
        RESOURCE_URI,
        name="harness-workspace",
        title="Relay",
        mime_type=RESOURCE_MIME,
        meta={"ui": {"prefersBorder": False, "csp": {"connectDomains": [], "resourceDomains": []}}},
    )
    def workspace_html() -> str:
        """The identical bundled interface works in the host and local browser."""
        return web_path.read_text(encoding="utf-8")

    async def home(_request: Request) -> Response:
        return HTMLResponse(
            workspace_html(),
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                    "connect-src 'self'; img-src 'self' data: blob:; worker-src 'self'; manifest-src 'self'; "
                    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
                ),
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )

    async def health(_request: Request) -> Response:
        return JSONResponse({"status": "ok", "service": "ai-harness", "public_url": public_url,
                             "platform": sys.platform, "name": socket.gethostname().split(".")[0]})

    async def browser_session(request: Request) -> Response:
        response = JSONResponse({"authenticated": request.method != "DELETE", "remote_connections": oauth is not None})
        response.headers["Cache-Control"] = "no-store"
        if request.method == "POST":
            response.set_cookie(
                SESSION_COOKIE,
                _session_cookie(token),
                max_age=SESSION_LIFETIME,
                path="/api",
                secure=request.url.scheme == "https",
                httponly=True,
                samesite="strict",
            )
        elif request.method == "DELETE":
            response.delete_cookie(SESSION_COOKIE, path="/api", httponly=True, samesite="strict")
            device = getattr(request.state, "harness_device", None)
            if device:
                devices.revoke(device["id"])
            response.delete_cookie(DEVICE_COOKIE, path="/api", httponly=True, samesite="strict")
        return response

    async def read_json(request: Request, limit: int = MAX_BODY) -> dict[str, Any]:
        if request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/json":
            raise ValueError("Send an application/json request.")
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > limit:
                raise ValueError("Request exceeds this endpoint's size limit.")
        value = json.loads(body)
        if not isinstance(value, dict):
            raise ValueError("Tool arguments must be a JSON object.")
        return value

    async def browser_tool(request: Request) -> Response:
        name = request.path_params["name"]
        if name not in dispatch:
            return JSONResponse({"error": "Unknown harness tool."}, 404)
        if name == "harness_pick_folder" and (not getattr(request.state, "harness_owner", False) or getattr(request.state, "harness_peer", False)):
            return JSONResponse({"error": "Folder selection dialogs are only available on the local computer. Enter the path directly instead."}, 403)
        try:
            limit = MAX_UPLOAD_BODY if name == "harness_upload_attachment" else MAX_BODY
            arguments = await read_json(request, limit)
            result = await dispatch[name](**arguments)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (ValueError, TypeError, KeyError, ValidationError) as error:
            return JSONResponse({"error": str(error)}, 400)
        except Exception as error:
            return JSONResponse({"error": str(error)}, 500)

    async def register_project(request: Request) -> Response:
        try:
            arguments = await read_json(request)
            if set(arguments) - {"path", "name"}:
                raise ValueError("Only path and optional name are accepted.")
            path = arguments.get("path")
            if not isinstance(path, str) or not path.strip():
                raise ValueError("Enter an absolute repository path.")
            name = arguments.get("name")
            if name is not None and not isinstance(name, str):
                raise ValueError("Project name must be text.")
            return JSONResponse(controller.register_project(path, name))
        except (ValueError, TypeError, KeyError) as error:
            return JSONResponse({"error": str(error)}, 400)

    def private_json(value: Any, status: int = 200) -> JSONResponse:
        return JSONResponse(value, status, headers={"Cache-Control": "no-store"})

    def set_device_cookie(response: Response, request: Request, credential: str):
        response.set_cookie(DEVICE_COOKIE, credential, max_age=DEVICE_LIFETIME, path="/api",
                            secure=request.url.hostname not in LOCAL_HOSTS or request.url.scheme == "https",
                            httponly=True, samesite="strict")

    async def client_info(request: Request) -> Response:
        device = getattr(request.state, "harness_device", None)
        return private_json({"authenticated": True, "mode": "local" if request.state.harness_owner else "device",
                             "device_id": device["id"] if device else None, "public_url": public_url,
                             "push_public_key": push.public_key, "node_id": "local", "platform": sys.platform,
                             "name": socket.gethostname().split(".")[0]})

    async def pair_device(request: Request) -> Response:
        try:
            values = await read_json(request)
            if set(values) - {"code", "name"}:
                raise ValueError("Only the pairing code and device name are accepted.")
            address = request.client.host if request.client else "unknown"
            # The tunnel may connect from loopback for every remote device.
            # Use its validated client header only for rate limiting, never auth.
            address = request.headers.get("cf-connecting-ip", address)
            device, credential = devices.pair(values.get("code", ""), values.get("name", "Phone"), address)
            response = private_json({"authenticated": True, "device": device})
            set_device_cookie(response, request, credential)
            return response
        except (ValueError, TypeError) as error:
            return private_json({"error": str(error)}, 400)

    async def list_devices(_request: Request) -> Response:
        return private_json({"devices": devices.list()})

    async def create_pairing(request: Request) -> Response:
        if not request.state.harness_owner:
            return private_json({"error": "Manage paired devices from the local owner app."}, 403)
        return private_json(devices.pairing(public_url))

    async def revoke_device(request: Request) -> Response:
        if not request.state.harness_owner:
            return private_json({"error": "Manage paired devices from the local owner app."}, 403)
        devices.revoke(request.path_params["device_id"])
        return private_json({"revoked": True})

    async def push_subscription(request: Request) -> Response:
        try:
            device = getattr(request.state, "harness_device", None)
            credential = None
            if request.method == "DELETE":
                if device:
                    devices.subscribe(device["id"], None)
                return private_json({"subscribed": False})
            values = await read_json(request)
            if set(values) != {"subscription"}:
                raise ValueError("Send a browser push subscription.")
            from .mobile import validate_subscription
            validate_subscription(values["subscription"])
            if not device:
                # This endpoint has already authenticated the local owner. Issue
                # a revocable browser identity, never the daemon bearer token.
                device, credential = devices.local_browser()
            devices.subscribe(device["id"], values["subscription"])
            response = private_json({"subscribed": True, "device_id": device["id"]})
            if credential:
                set_device_cookie(response, request, credential)
            return response
        except (ValueError, TypeError, KeyError) as error:
            return private_json({"error": str(error)}, 400)

    async def test_push(request: Request) -> Response:
        device = getattr(request.state, "harness_device", None)
        if not device:
            return private_json({"error": "Enable notifications on this device first."}, 400)
        try:
            await push.test(device["id"])
            return private_json({"sent": True})
        except Exception as error:
            # Provider errors can contain private subscription URLs.
            return private_json({"error": "The browser push service did not accept the notification. Re-enable notifications and try again.",
                                 "kind": type(error).__name__}, 502)

    async def native_notifications(request: Request) -> Response:
        device = getattr(request.state, "harness_device", None)
        if not device:
            return private_json({"error": "Pair the Android app first."}, 403)
        identifier = device["id"]
        try:
            if request.method != "GET":
                enabled = request.method == "POST"
                devices.native_enable(identifier, enabled)
                return private_json({"enabled": enabled})
            wait = int(request.query_params.get("wait", "0"))
            if not 0 <= wait <= 25:
                raise ValueError("Notification wait must be between zero and 25 seconds.")
            deadline = time.monotonic() + wait
            while True:
                batch = devices.native_pending(identifier)
                if batch is None:
                    return private_json({"enabled": False, "notifications": []}, 409)
                if batch or shutdown_event.is_set() or time.monotonic() >= deadline or await request.is_disconnected():
                    return private_json({"enabled": True, "notifications": batch})
                try:
                    await asyncio.wait_for(shutdown_event.wait(), timeout=min(1, max(0, deadline - time.monotonic())))
                except asyncio.TimeoutError:
                    pass
        except (ValueError, TypeError) as error:
            return private_json({"error": str(error)}, 400)

    async def native_notification_ack(request: Request) -> Response:
        device = getattr(request.state, "harness_device", None)
        if not device:
            return private_json({"error": "Pair the Android app first."}, 403)
        try:
            values = await read_json(request, limit=4096)
            if set(values) != {"ids"}:
                raise ValueError("Send only the notification receipt IDs.")
            devices.native_ack(device["id"], values["ids"])
            return private_json({"acknowledged": True})
        except (ValueError, TypeError) as error:
            return private_json({"error": str(error)}, 400)

    async def native_notification_test(request: Request) -> Response:
        device = getattr(request.state, "harness_device", None)
        if not device:
            return private_json({"error": "Pair the Android app first."}, 403)
        try:
            devices.native_test(device["id"])
            return private_json({"queued": True})
        except ValueError as error:
            return private_json({"error": str(error)}, 400)

    async def list_nodes(_request: Request) -> Response:
        async def status(entry):
            try:
                result = await NodeClient(nodes.get(entry["id"]), timeout=3).health()
            except NodeError as error:
                return {**entry, "online": False, "error": str(error)}
            health = result.pop("health", {})
            return {**result, "public_url": health.get("public_url"), "platform": health.get("platform")}
        peers = await asyncio.gather(*(status(entry) for entry in nodes.list()))
        return private_json({"nodes": [{"id": "local", "name": socket.gethostname().split(".")[0],
                                         "enabled": True, "online": True, "local": True,
                                         "public_url": public_url, "platform": sys.platform}, *peers]})

    async def upload_attachment(request: Request) -> Response:
        try:
            values = await read_json(request, MAX_UPLOAD_BODY)
            if set(values) - {"name", "data", "content_type"}:
                raise ValueError("Send a filename, content type and base64 data.")
            result = attachment_store.upload(values.get("name", ""), values.get("data", ""), values.get("content_type", "application/octet-stream"))
            return private_json(result, 201)
        except (ValueError, TypeError) as error:
            return private_json({"error": str(error)}, 400)

    async def download_attachment(request: Request) -> Response:
        try:
            item = attachment_store.resolve(request.path_params["attachment_id"])
            image = item["content_type"] in SAFE_IMAGES
            return FileResponse(item["path"], media_type=item["content_type"] if image else "application/octet-stream",
                                filename=item["name"], content_disposition_type="inline" if image else "attachment",
                                headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                                         "Content-Security-Policy": "default-src 'none'; sandbox"})
        except ValueError as error:
            return private_json({"error": str(error)}, 404)

    async def peer_request(request: Request) -> Response:
        try:
            identifier, path = request.path_params["node_id"], request.path_params["peer_path"]
            if (request.method in {"POST", "DELETE"} and (path == "devices" or path.startswith("devices/"))
                    and not request.state.harness_owner):
                # The peer sees our bearer credential. Check the original caller
                # before forwarding so a paired device cannot inherit that power.
                return private_json({"error": "Manage paired devices from the local owner app."}, 403)
            client = NodeClient(nodes.get(identifier), timeout=90)
            if path.startswith("tools/") and request.method == "POST":
                name = path.split("/", 1)[1]
                if name not in dispatch:
                    return private_json({"error": "Unknown Relay tool."}, 404)
                result = await client.tool(name, await read_json(request))
            elif path == "attachments" and request.method == "POST":
                result = await client.request("/api/attachments", await read_json(request, MAX_UPLOAD_BODY))
                result["url"] = f"/api/nodes/{identifier}/attachments/{result['id']}/content"
            elif path.startswith("attachments/") and path.endswith("/content") and request.method == "GET":
                data, media_type, filename = await client.download("/api/" + path)
                image = media_type.split(";", 1)[0] in SAFE_IMAGES
                from urllib.parse import quote
                return Response(data, media_type=media_type if image else "application/octet-stream", headers={
                    "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "default-src 'none'; sandbox",
                    "Content-Disposition": ("inline" if image else "attachment") + "; filename*=UTF-8''" + quote(filename or "attachment"),
                })
            elif (path in {"client", "devices"} and request.method == "GET") or (path == "devices/pairing" and request.method == "POST") or (path.startswith("devices/") and request.method == "DELETE" and len(path.split("/")) == 2):
                result = await client.request("/api/" + path, {} if request.method == "POST" else None, method=request.method)
                if path == "client" and not request.state.harness_owner:
                    result = {**result, "mode": "device", "device_id": None}
            else:
                return private_json({"error": "This action is unavailable through a Relay peer."}, 403)
            return private_json(result)
        except (ValueError, TypeError, KeyError) as error:
            return private_json({"error": str(error)}, 400)
        except NodeError as error:
            return private_json({"error": str(error)}, 502)

    async def pwa_asset(request: Request) -> Response:
        filename = request.url.path.lstrip("/")
        types = {"manifest.webmanifest": "application/manifest+json", "service-worker.js": "text/javascript",
                 "icon.svg": "image/svg+xml", "icon-192.png": "image/png", "icon-512.png": "image/png"}
        if filename not in types:
            return Response(status_code=404)
        source = web_path.parent / filename
        if not source.is_file():
            return Response(status_code=404)
        return FileResponse(source, media_type=types[filename], headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/", "X-Content-Type-Options": "nosniff"})

    mcp_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        monitor = None
        try:
            await controller.start()
            monitor = asyncio.create_task(monitor_notifications(controller, nodes, push))
            async with mcp.session_manager.run():
                yield
        finally:
            shutdown_event.set()
            if monitor is not None:
                monitor.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await monitor
            await controller.close()

    app = Starlette(
        routes=[
            Route("/", home, methods=["GET"]),
            Route("/health", health, methods=["GET"]),
            Route("/api/session", browser_session, methods=["GET", "POST", "DELETE"]),
            Route("/api/projects/register", register_project, methods=["POST"]),
            Route("/api/tools/{name}", browser_tool, methods=["POST"]),
            Route("/api/client", client_info, methods=["GET"]),
            Route("/api/pair", pair_device, methods=["POST"]),
            Route("/api/devices", list_devices, methods=["GET"]),
            Route("/api/devices/pairing", create_pairing, methods=["POST"]),
            Route("/api/devices/{device_id}", revoke_device, methods=["DELETE"]),
            Route("/api/push/subscription", push_subscription, methods=["POST", "DELETE"]),
            Route("/api/push/test", test_push, methods=["POST"]),
            Route("/api/native/notifications", native_notifications, methods=["GET", "POST", "DELETE"]),
            Route("/api/native/notifications/ack", native_notification_ack, methods=["POST"]),
            Route("/api/native/notifications/test", native_notification_test, methods=["POST"]),
            Route("/api/nodes", list_nodes, methods=["GET"]),
            Route("/api/nodes/{node_id}/{peer_path:path}", peer_request, methods=["GET", "POST", "DELETE"]),
            Route("/api/attachments", upload_attachment, methods=["POST"]),
            Route("/api/attachments/{attachment_id}/content", download_attachment, methods=["GET"]),
            *[Route("/" + filename, pwa_asset, methods=["GET"]) for filename in ("manifest.webmanifest", "service-worker.js", "icon.svg", "icon-192.png", "icon-512.png")],
            *oauth_routes,
            *mcp_app.routes,
        ],
        lifespan=lifespan,
    )
    app.add_middleware(
        HarnessAccess,
        token=token,
        allowed_hosts=hosts,
        allowed_origins=origins,
        token_verifier=token_verifier,
        public_paths={route.path for route in oauth_routes if not route.path.startswith("/api/")},
        resource_metadata_url=(oauth.issuer + "/.well-known/oauth-protected-resource/mcp") if oauth else None,
        devices=devices,
    )
    app.state.mcp = mcp
    app.state.controller = controller
    app.state.token_path = token_path
    app.state.oauth = oauth
    app.state.devices = devices
    app.state.push = push
    app.state.nodes = nodes
    return app
