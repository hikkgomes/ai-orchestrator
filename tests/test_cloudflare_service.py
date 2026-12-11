"""Credential replacement must restart only the harness's owned tunnel service."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest


MODULE_PATH = Path(__file__).parents[1] / "integrations/cloudflare/install_service.py"
SPEC = importlib.util.spec_from_file_location("harness_tunnel_installer", MODULE_PATH)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)

TUNNEL_ID = "00000000-1111-2222-3333-444444444444"
OTHER_ID = "99999999-1111-2222-3333-444444444444"


def encoded_token(secret: bytes = b"a" * 32, tunnel_id: str = TUNNEL_ID) -> bytes:
    # This is cloudflared's TunnelToken JSON envelope, not a live credential.
    payload = {"a": "0" * 32, "s": base64.b64encode(secret).decode(), "t": tunnel_id}
    return base64.b64encode(json.dumps(payload).encode())


@pytest.fixture
def installation(tmp_path, monkeypatch):
    home = tmp_path / "account"
    home.mkdir()
    executable = tmp_path / "cloudflared"
    executable.write_text("#!/bin/sh\nexit 0\n")
    executable.chmod(0o700)
    data = home / "harness"
    calls = []
    state = {"loaded": False}

    def launchctl(*arguments, check=True):
        calls.append(arguments)
        if arguments[0] == "print":
            code = 0 if state["loaded"] else 3
        else:
            state["loaded"] = arguments[0] == "bootstrap"
            code = 0
        return subprocess.CompletedProcess(arguments, code, "", "")

    monkeypatch.setattr(installer.sys, "platform", "darwin")
    monkeypatch.setattr(installer.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(home), pw_name="test-owner"))
    monkeypatch.setattr(installer, "launchctl", launchctl)

    def run(token: bytes | None = None):
        arguments = ["install_service.py", "--data-dir", str(data), "--cloudflared", str(executable), "--tunnel-id", TUNNEL_ID, "--hostname", "harness.example.com", "--dns-record-id", "example-record"]
        if token is not None:
            source = tmp_path / "staged-token"
            source.write_bytes(token)
            source.chmod(0o600)
            arguments += ["--token-source", str(source)]
        monkeypatch.setattr(installer.sys, "argv", arguments)
        installer.main()

    return SimpleNamespace(run=run, data=data, home=home, calls=calls, state=state, source=tmp_path / "staged-token")


def test_install_and_unchanged_reinstall_are_private_and_idempotent(installation, capsys):
    token = encoded_token()
    installation.run(token)
    assert not installation.source.exists()
    assert (installation.data / "cloudflare-token").read_bytes() == token + b"\n"
    assert (installation.data / "cloudflare-token").stat().st_mode & 0o777 == 0o600
    assert installation.calls[-1][0] == "bootstrap"
    installation.calls.clear()

    installation.run()
    assert installation.calls == [("print", f"gui/{os.getuid()}/{installer.LABEL}")]
    output = capsys.readouterr().out
    assert token.decode() not in output
    assert hashlib.sha256(token).hexdigest() not in output
    assert '"token_sha256"' not in output
    assert all(json.loads(line)["installed"] for line in output.splitlines())


@pytest.mark.parametrize("replace_in_place", [False, True])
def test_rotated_token_restarts_only_owned_tunnel(installation, replace_in_place):
    installation.run(encoded_token())
    installation.calls.clear()
    rotated = encoded_token(b"b" * 32)
    if replace_in_place:
        (installation.data / "cloudflare-token").write_bytes(rotated + b"\n")
        installation.run()
    else:
        installation.run(rotated)
    target = f"gui/{os.getuid()}/{installer.LABEL}"
    plist = installation.home / "Library/LaunchAgents" / (installer.LABEL + ".plist")
    assert installation.calls == [("print", target), ("bootout", target), ("bootstrap", f"gui/{os.getuid()}", str(plist))]
    assert (installation.data / "cloudflare-token").read_bytes() == rotated + b"\n"
    assert json.loads((installation.data / "cloudflare-tunnel.json").read_text())["token_sha256"] == hashlib.sha256(rotated).hexdigest()


def test_mismatched_tunnel_is_rejected_without_replacing_existing_service(installation):
    original = encoded_token()
    installation.run(original)
    installation.calls.clear()
    with pytest.raises(ValueError, match="different Cloudflare tunnel"):
        installation.run(encoded_token(tunnel_id=OTHER_ID))
    assert installation.calls == []
    assert installation.state["loaded"]
    assert installation.source.exists()
    assert (installation.data / "cloudflare-token").read_bytes() == original + b"\n"


@pytest.mark.parametrize("token", [
    b"x" * 80,
    b"!" * 80,
    encoded_token().replace(b"=", b"!") + b"!",
    base64.b64encode(json.dumps({"a": "0" * 32, "s": "invalid!", "t": TUNNEL_ID}).encode()),
    base64.b64encode(json.dumps({"a": "0" * 32, "s": "", "t": TUNNEL_ID}).encode()),
])
def test_malformed_token_is_rejected_without_echoing_credential(token):
    with pytest.raises(ValueError) as raised:
        installer.validate_token(token, TUNNEL_ID)
    assert str(raised.value) == "Invalid Cloudflare tunnel token file."
