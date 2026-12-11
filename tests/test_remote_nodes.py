"""Private host pairing and exact, bounded peer transport."""

import json
import stat

import httpx
import pytest
from click.testing import CliRunner

from ai_orchestrator.harness import cli, remote_nodes
from ai_orchestrator.harness.remote_nodes import NodeClient, NodeError, NodeRegistry, RemoteNode


TOKEN = "peer-credential-" + "x" * 40
HTTP_CLIENT = httpx.AsyncClient


def peer(**changes):
    values = {"id": "server", "name": "Server", "url": "http://127.0.0.1:18765", "token": TOKEN}
    return RemoteNode(**{**values, **changes})


def transport(monkeypatch, handler):
    def factory(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        return HTTP_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(remote_nodes.httpx, "AsyncClient", factory)


def test_registry_keeps_pairing_credential_private_and_preserves_it_on_update(tmp_path):
    registry = NodeRegistry(tmp_path / "data")
    public = registry.upsert("server", "Server", "http://127.0.0.1:18765/", TOKEN)
    assert public == {"id": "server", "name": "Server", "url": "http://127.0.0.1:18765", "enabled": True}
    assert TOKEN not in json.dumps(registry.list())
    assert stat.S_IMODE(registry.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(registry.directory.stat().st_mode) == 0o700
    registry.upsert("server", "Server server", "http://127.0.0.1:18766", enabled=False)
    assert registry.get("server").token == TOKEN
    assert registry.get("server").enabled is False
    assert registry.remove("server") is True
    assert registry.remove("server") is False
    assert registry.list() == []


@pytest.mark.parametrize("url", [
    "https://relay.example", "http://192.0.2.1:8765", "http://0.0.0.0:8765", "http://127.1:8765",
    "http://127.0.0.1:8765/api", "http://user:pass@127.0.0.1", "http://@127.0.0.1",
    "http://127.0.0.1:8765?token=x", "http://127.0.0.1:8765#secret", "http://127.0.0.1:99999",
    "http://[::1", "http://127.0.0.1\n:8765",
])
def test_pairing_rejects_non_loopback_and_ambiguous_origins_without_replacing_settings(tmp_path, url):
    registry = NodeRegistry(tmp_path)
    registry.upsert("server", "Server", "http://127.0.0.1:18765", TOKEN)
    before = registry.path.read_bytes()
    with pytest.raises(NodeError):
        registry.upsert("server", "Server", url)
    assert registry.path.read_bytes() == before
    with pytest.raises(NodeError):
        NodeClient(peer(url=url))


@pytest.mark.parametrize("content", ["[]", "{}", '{"version":1,"nodes":[{}]}'])
def test_invalid_registry_is_not_silently_discarded(tmp_path, content):
    registry = NodeRegistry(tmp_path)
    registry.path.write_text(content)
    with pytest.raises(NodeError, match="invalid"):
        registry.upsert("server", "Server", "http://localhost:8765", TOKEN)
    assert registry.path.read_text() == content


def test_pairing_cli_reads_stdin_and_never_prints_the_credential(tmp_path):
    runner = CliRunner()
    arguments = ["--data-dir", str(tmp_path), "nodes", "add", "server", "--name", "Server", "--url", "http://127.0.0.1:18765", "--token-file", "-"]
    result = runner.invoke(cli.main, arguments, input=TOKEN + "\n")
    assert result.exit_code == 0, result.output
    assert TOKEN not in result.output
    assert NodeRegistry(tmp_path).get("server").token == TOKEN
    result = runner.invoke(cli.main, ["--data-dir", str(tmp_path), "nodes", "list"])
    assert TOKEN not in result.output and "Server" in result.output


@pytest.mark.anyio
async def test_peer_passes_exact_arguments_and_reply_with_private_headers(monkeypatch):
    original = {"message": "Keep the exact wording.\nImplement this plan.", "conversation_id": "same-session"}
    answer = {"result": {"content": "Exact worker reply\nincluding line breaks", "session_id": "native-thread"}}
    seen = []

    def handler(request):
        seen.append(request)
        assert request.headers["Authorization"] == "Bearer " + TOKEN
        assert request.headers["X-Relay-Peer"] == "1"
        assert json.loads(request.content) == original
        return httpx.Response(200, json=answer)

    transport(monkeypatch, handler)
    assert await NodeClient(peer()).tool("harness_send_message", original) == answer
    assert str(seen[0].url) == "http://127.0.0.1:18765/api/tools/harness_send_message"


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["https://other.example/api/status", "//other.example/api/status", "/api/../secrets", "/api/%2e%2e/secrets", "/api/status#token", "/private"])
async def test_peer_rejects_paths_that_escape_the_api(monkeypatch, path):
    transport(monkeypatch, lambda _: pytest.fail("must not make a network request"))
    with pytest.raises(NodeError, match="Unsupported"):
        await NodeClient(peer()).request(path)


@pytest.mark.anyio
async def test_redirect_is_not_followed_and_offline_health_does_not_report_completion(monkeypatch):
    seen = []

    def redirect(request):
        seen.append(str(request.url))
        return httpx.Response(307, headers={"Location": "https://other.example/collect"})

    transport(monkeypatch, redirect)
    with pytest.raises(NodeError, match="redirected"):
        await NodeClient(peer()).request("/health", method="GET")
    assert len(seen) == 1

    def offline(request):
        raise httpx.ConnectError("connection refused", request=request)

    transport(monkeypatch, offline)
    health = await NodeClient(peer()).health()
    assert health["online"] is False and "work remains on that host" in health["detail"]
    assert TOKEN not in json.dumps(health)


@pytest.mark.anyio
async def test_attachment_transfer_preserves_bytes_and_checks_size(monkeypatch):
    payload = b"\x00\x01binary\xff"
    transport(monkeypatch, lambda _: httpx.Response(200, content=payload, headers={
        "content-type": "application/octet-stream", "content-disposition": 'attachment; filename="../../example.dat"',
    }))
    result = await NodeClient(peer()).download("/api/attachments/file_1/content")
    assert result == (payload, "application/octet-stream", "example.dat")
    transport(monkeypatch, lambda _: httpx.Response(200, content=b"x" * (20 * 1024 * 1024 + 1)))
    with pytest.raises(NodeError, match="20 MiB"):
        await NodeClient(peer()).download("/api/attachments/file_1/content")
    with pytest.raises(NodeError, match="Unsupported"):
        await NodeClient(peer()).download("/api/projects/files")


@pytest.mark.anyio
async def test_peer_error_does_not_expose_authentication(monkeypatch):
    transport(monkeypatch, lambda _: httpx.Response(401, json={"error": "Rejected token " + TOKEN}))
    with pytest.raises(NodeError) as error:
        await NodeClient(peer()).request("/api/tools/harness_status", {})
    assert TOKEN not in str(error.value)
    assert "[redacted]" in str(error.value)


@pytest.mark.anyio
async def test_peer_json_is_bounded_while_streaming_not_after_download(monkeypatch):
    class Oversized(httpx.AsyncByteStream):
        chunks_read = 0
        closed = False

        async def __aiter__(self):
            for _ in range(200):
                self.chunks_read += 1
                yield b"x" * (64 * 1024)

        async def aclose(self):
            self.closed = True

    stream = Oversized()
    transport(monkeypatch, lambda _: httpx.Response(200, stream=stream))
    with pytest.raises(NodeError, match="8 MiB"):
        await NodeClient(peer()).request("/api/tools/harness_open_workspace", {})
    assert stream.chunks_read == remote_nodes.MAX_PEER_JSON // (64 * 1024) + 1
    assert stream.closed
