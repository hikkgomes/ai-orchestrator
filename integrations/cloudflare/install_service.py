#!/usr/bin/env python3
"""Install the user's existing Cloudflare Tunnel as a private macOS LaunchAgent.

Creates no Cloudflare resources. The tunnel must already have remote ingress
configured. Its token is read from a file, never from argv or environment.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import plistlib
import pwd
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import UUID


LABEL = "local.ai-orchestrator.harness-tunnel"


def validate_token(token: bytes, tunnel_id: str) -> None:
    """Check cloudflared's encoded credentials without exposing their contents.

    This verifies structure and the selected tunnel, not whether Cloudflare has
    revoked the credential. Connection health is a separate operational check.
    """
    try:
        if not 64 <= len(token) <= 16_384:
            raise ValueError
        payload = json.loads(base64.b64decode(token, validate=True))
        if not isinstance(payload, dict):
            raise ValueError
        account = payload.get("a")
        secret = payload.get("s")
        if not isinstance(account, str) or not account or not isinstance(secret, str):
            raise ValueError
        if not base64.b64decode(secret, validate=True):
            raise ValueError
        encoded_id = UUID(payload["t"])
    except (ValueError, KeyError, TypeError, AttributeError, binascii.Error):
        raise ValueError("Invalid Cloudflare tunnel token file.") from None
    if encoded_id != UUID(tunnel_id):
        raise ValueError("The token belongs to a different Cloudflare tunnel.")


def private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)


def atomic_write(path: Path, value: bytes) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing a symbolic-link destination: {path}")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def launchctl(*arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(["/bin/launchctl", *arguments], capture_output=True, text=True, timeout=20)
    if check and result.returncode:
        raise RuntimeError((result.stderr or result.stdout)[-1500:] or "launchctl failed")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--token-source", type=Path, help="Move a privately staged token into the data directory.")
    parser.add_argument("--cloudflared", type=Path, default=Path("/opt/homebrew/bin/cloudflared"))
    parser.add_argument("--tunnel-id", required=True)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--dns-record-id", required=True)
    args = parser.parse_args()
    if sys.platform != "darwin":
        raise ValueError("This installer is for a macOS user LaunchAgent.")
    if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", args.tunnel_id):
        raise ValueError("Invalid tunnel ID.")
    if not re.fullmatch(r"[a-z0-9.-]+", args.hostname) or "." not in args.hostname:
        raise ValueError("Invalid public hostname.")
    # Keep Homebrew's stable launcher path across package upgrades.
    executable = args.cloudflared.expanduser().absolute()
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError("cloudflared is not executable.")
    account = pwd.getpwuid(os.getuid())
    account_home = Path(account.pw_dir)
    directory = args.data_dir.expanduser().resolve()
    private_directory(directory)
    logs = directory / "logs"
    private_directory(logs)
    token_file = directory / "cloudflare-token"
    if token_file.is_symlink():
        raise ValueError("The installed tunnel token must not be a symbolic link.")
    source = args.token_source.expanduser().absolute() if args.token_source else token_file
    if source.is_symlink() or not source.is_file():
        raise ValueError("The tunnel token must be a regular private file.")
    token = source.read_bytes().strip()
    validate_token(token, args.tunnel_id)
    old_token = token_file.read_bytes().strip() if token_file.is_file() else None
    token_digest = hashlib.sha256(token).hexdigest()
    metadata_file = directory / "cloudflare-tunnel.json"
    previous = {}
    if metadata_file.exists():
        previous = json.loads(metadata_file.read_text())
        if not isinstance(previous, dict):
            raise ValueError("Invalid existing tunnel metadata.")
        if previous.get("tunnel_id") != args.tunnel_id:
            raise ValueError("The data directory already describes another tunnel.")
    # cloudflared reads its token at startup. The private fingerprint also
    # detects a token file replaced in place before this installer was run.
    token_changed = token != old_token or previous.get("token_sha256") != token_digest
    plist_path = account_home / "Library" / "LaunchAgents" / (LABEL + ".plist")
    previous_plist = None
    if plist_path.exists():
        previous_plist = plistlib.loads(plist_path.read_bytes())
        if not isinstance(previous_plist, dict) or previous_plist.get("Label") != LABEL:
            raise ValueError("The existing LaunchAgent belongs to another service.")
    for filename in ("tunnel.stdout.log", "tunnel.stderr.log"):
        log = logs / filename
        if log.is_symlink():
            raise ValueError("Tunnel logs must not be symbolic links.")
        log.touch(mode=0o600, exist_ok=True)
        log.chmod(0o600)
    atomic_write(token_file, token + b"\n")
    if args.token_source and source != token_file:
        source.unlink()
    # Remote ingress preserves the incoming Host header. No --url or Host
    # override is supplied: the origin uses Host to separate public OAuth from
    # the localhost-only administration surface.
    settings = {
        "Label": LABEL,
        "ProgramArguments": [str(executable), "tunnel", "--no-autoupdate", "--loglevel", "warn", "--metrics", "127.0.0.1:0", "run", "--token-file", str(token_file)],
        "WorkingDirectory": str(directory),
        "EnvironmentVariables": {"HOME": str(account_home), "USER": account.pw_name, "LOGNAME": account.pw_name, "PATH": "/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ProcessType": "Background",
        "AbandonProcessGroup": False,
        "StandardOutPath": str(logs / "tunnel.stdout.log"),
        "StandardErrorPath": str(logs / "tunnel.stderr.log"),
    }
    domain = f"gui/{os.getuid()}"
    target = domain + "/" + LABEL
    loaded = launchctl("print", target, check=False).returncode == 0
    if previous_plist != settings or token_changed or not loaded:
        if loaded:
            launchctl("bootout", target)
        atomic_write(plist_path, plistlib.dumps(settings, fmt=plistlib.FMT_XML))
        launchctl("bootstrap", domain, str(plist_path))
    metadata = {"tunnel_id": args.tunnel_id, "hostname": args.hostname, "dns_record_id": args.dns_record_id, "management": "cloudflare", "origin": "http://127.0.0.1:8765", "launch_agent": str(plist_path), "token_file": str(token_file)}
    atomic_write(metadata_file, (json.dumps({**metadata, "token_sha256": token_digest}, indent=2) + "\n").encode())
    print(json.dumps({"installed": True, **metadata}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(json.dumps({"installed": False, "error": str(error)[:1500]}), file=sys.stderr)
        raise SystemExit(1)
