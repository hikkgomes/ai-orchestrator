"""Explicitly paired Relay hosts. Provider credentials and sessions stay on their host."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from filelock import FileLock

from .service import ServiceError, atomic_private_write, private_directory


MAX_PEER_JSON = 8 * 1024 * 1024


class NodeError(ServiceError):
    pass


def _origin(value: str) -> str:
    if not isinstance(value, str) or any(char.isspace() or ord(char) < 32 for char in value):
        raise NodeError("Give the Relay host a loopback address.")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as error:
        raise NodeError("The Relay address has an invalid port.") from error
    if (parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment
            or parsed.path not in {"", "/"} or not parsed.hostname
            or (port is not None and not 1 <= port <= 65535)):
        raise NodeError("Use a Relay HTTP(S) origin without credentials, a path or a query.")
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}:
        raise NodeError("Pair Relay hosts through a loopback-only SSH tunnel. Public URLs use device authentication.")
    return value.rstrip("/")


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", value) or value == "local":
        raise NodeError("Choose a host ID of lowercase letters, digits, hyphens or underscores; 'local' is reserved.")
    return value


@dataclass(frozen=True)
class RemoteNode:
    id: str
    name: str
    url: str
    token: str
    enabled: bool = True

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "url": self.url, "enabled": self.enabled}


class NodeRegistry:
    """Owner-managed peer configuration, separate from model routing settings."""

    def __init__(self, data_dir: Path):
        self.directory = private_directory(data_dir)
        self.path = self.directory / "nodes.json"
        self.lock = FileLock(self.directory / "nodes.lock")

    def _read(self) -> dict[str, RemoteNode]:
        if self.path.is_symlink():
            raise NodeError("Relay host settings must be a regular file.")
        if not self.path.exists():
            return {}
        try:
            content = json.loads(self.path.read_text())
            if not isinstance(content, dict) or content.get("version") != 1 or not isinstance(content.get("nodes"), list):
                raise ValueError("unsupported format")
            result = {}
            for entry in content["nodes"]:
                node = self._validate(**entry)
                if node.id in result:
                    raise ValueError("duplicate host")
                result[node.id] = node
            return result
        except (ValueError, KeyError, TypeError) as error:
            raise NodeError("Relay host settings are invalid; existing settings were not changed.") from error

    @staticmethod
    def _validate(id: str, name: str, url: str, token: str, enabled: bool = True) -> RemoteNode:
        if not isinstance(name, str) or not name.strip() or len(name) > 80 or any(ord(char) < 32 for char in name):
            raise NodeError("Give the Relay host a name of at most 80 characters.")
        if not isinstance(token, str) or not 32 <= len(token) <= 4096 or any(not 33 <= ord(char) <= 126 for char in token):
            raise NodeError("The Relay pairing credential is invalid.")
        if type(enabled) is not bool:
            raise NodeError("Host enabled must be true or false.")
        return RemoteNode(_identifier(id), name.strip(), _origin(url), token, enabled)

    def list(self) -> list[dict]:
        with self.lock:
            return [node.public() for node in self._read().values()]

    def get(self, node_id: str) -> RemoteNode:
        _identifier(node_id)
        with self.lock:
            node = self._read().get(node_id)
        if node is None:
            raise NodeError("That Relay host is not registered.")
        return node

    def upsert(self, node_id: str, name: str, url: str, token: str | None = None, enabled: bool = True) -> dict:
        with self.lock:
            nodes = self._read()
            previous = nodes.get(node_id)
            if token is None and previous is not None:
                token = previous.token
            node = self._validate(node_id, name, url, token, enabled)
            nodes[node.id] = node
            self._write(nodes)
        return node.public()

    def remove(self, node_id: str) -> bool:
        _identifier(node_id)
        with self.lock:
            nodes = self._read()
            removed = nodes.pop(node_id, None)
            if removed is not None:
                self._write(nodes)
        return removed is not None

    def _write(self, nodes: dict[str, RemoteNode]) -> None:
        value = {"version": 1, "nodes": [vars(node) for node in nodes.values()]}
        atomic_private_write(self.path, (json.dumps(value, indent=2) + "\n").encode())


class NodeClient:
    def __init__(self, node: RemoteNode, *, timeout: float = 45):
        self.node = NodeRegistry._validate(node.id, node.name, node.url, node.token, node.enabled)
        self.timeout = timeout

    async def request(self, path: str, arguments: dict | None = None, *, method: str = "POST") -> dict:
        if not self.node.enabled:
            raise NodeError(f"{self.node.name} is disabled.")
        parts = urlsplit(path)
        if (parts.scheme or parts.netloc or parts.fragment or not path.startswith("/")
                or ".." in parts.path.split("/") or "%" in parts.path
                or not (parts.path == "/health" or parts.path.startswith("/api/"))
                or method not in {"GET", "POST", "DELETE"}):
            raise NodeError("Unsupported Relay peer request.")
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout, trust_env=False, follow_redirects=False,
                headers={"Authorization": "Bearer " + self.node.token, "X-Relay-Peer": "1"},
            ) as client:
                async with client.stream(method, self.node.url + path, json=arguments if method != "GET" else None) as response:
                    if response.is_redirect:
                        raise NodeError(f"{self.node.name} redirected the connection. Check its configured address.")
                    payload = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(payload) + len(chunk) > MAX_PEER_JSON:
                            raise NodeError(f"{self.node.name} returned more than Relay's 8 MiB response limit. Its work remains on that host.")
                        payload.extend(chunk)
        except httpx.HTTPError as error:
            raise NodeError(f"{self.node.name} is offline or unreachable. Its work remains on that host.") from error
        try:
            result = json.loads(payload)
        except ValueError as error:
            raise NodeError(f"{self.node.name} returned an invalid response.") from error
        if not isinstance(result, dict):
            raise NodeError(f"{self.node.name} returned an invalid result.")
        if not response.is_success:
            detail = str(result.get("error") or f"HTTP {response.status_code}")
            raise NodeError(f"{self.node.name}: {detail.replace(self.node.token, '[redacted]')[:1000]}")
        return result

    async def tool(self, name: str, arguments: dict) -> dict:
        if not re.fullmatch(r"harness_[a-z0-9_]+", name):
            raise NodeError("Unknown Relay tool name.")
        return await self.request("/api/tools/" + name, arguments)

    async def health(self) -> dict:
        try:
            health = await self.request("/health", method="GET")
            return {**self.node.public(), "online": True, "health": health}
        except NodeError as error:
            return {**self.node.public(), "online": False, "detail": str(error)}

    async def download(self, path: str) -> tuple[bytes, str, str | None]:
        """Fetch only an attachment, without leaking the peer credential on redirect."""
        if not self.node.enabled:
            raise NodeError(f"{self.node.name} is disabled.")
        if not re.fullmatch(r"/api/attachments/[a-zA-Z0-9_-]+/content", path):
            raise NodeError("Unsupported Relay attachment path.")
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout, trust_env=False, follow_redirects=False,
                headers={"Authorization": "Bearer " + self.node.token, "X-Relay-Peer": "1"},
            ) as client:
                async with client.stream("GET", self.node.url + path) as response:
                    if not response.is_success:
                        raise NodeError(f"{self.node.name} could not provide the attachment (HTTP {response.status_code}).")
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > 20 * 1024 * 1024:
                            raise NodeError("The attachment exceeds Relay's 20 MiB transfer limit.")
                        chunks.append(chunk)
                    disposition = Message()
                    disposition["content-disposition"] = response.headers.get("content-disposition", "")
                    filename = disposition.get_filename()
                    return b"".join(chunks), response.headers.get("content-type", "application/octet-stream"), Path(filename).name if filename else None
        except httpx.HTTPError as error:
            raise NodeError(f"{self.node.name} is offline or unreachable. Its files remain on that host.") from error
