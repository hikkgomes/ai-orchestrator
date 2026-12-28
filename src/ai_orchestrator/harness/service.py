"""Per-user daemon installation and private local connection settings."""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


LABEL = "local.ai-orchestrator.harness"
SYSTEMD_UNIT = "relay.service"
DEFAULT_PORT = 8765
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class ServiceError(RuntimeError):
    pass


def default_data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ai-orchestrator" / "harness"
    return Path.home() / ".local" / "share" / "ai-orchestrator" / "harness"


def private_directory(path: Path) -> Path:
    path = path.expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def atomic_private_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_connection(data_dir: Path, host: str, port: int) -> dict[str, Any]:
    if host not in LOOPBACK or not 1 <= port <= 65535:
        raise ServiceError("The local harness must bind to a loopback address and a valid port. Use an authenticated HTTPS transport for remote access.")
    directory = private_directory(data_dir)
    settings = {"host": host, "port": port, "pid": os.getpid()}
    atomic_private_write(directory / "server.json", (json.dumps(settings, indent=2) + "\n").encode())
    return settings


def read_connection(data_dir: Path) -> tuple[str, str]:
    try:
        settings = json.loads((data_dir / "server.json").read_text())
        host, port = settings["host"], settings["port"]
        if host not in LOOPBACK or type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid local address")
        token_path = data_dir / "auth-token"
        if token_path.is_symlink():
            raise ValueError("Invalid credential file")
        token = token_path.read_text().strip()
        if len(token) < 32 or any(char.isspace() for char in token):
            raise ValueError("Invalid credential")
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ServiceError("The harness connection is not configured. Start it with 'orch install-service' or 'orch serve'.") from error
    address = f"[{host}]" if ":" in host else host
    return f"http://{address}:{port}", token


def _account_home() -> tuple[Path, str]:
    # A connector can intentionally supply a different HOME. A LaunchAgent
    # belongs to the OS user and must use that user's normal vendor logins.
    import pwd
    account = pwd.getpwuid(os.getuid())
    return Path(account.pw_dir), account.pw_name


def launch_agent(data_dir: Path, *, config_path: Path | None = None, host: str = "127.0.0.1", port: int = DEFAULT_PORT, public_url: str | None = None) -> tuple[Path, dict]:
    if sys.platform != "darwin":
        raise ServiceError("LaunchAgent installation is available on macOS. Run 'orch serve' under your operating system's service manager on other systems.")
    if host not in LOOPBACK or not 1 <= port <= 65535:
        raise ServiceError("Choose a loopback host and a port from 1 to 65535.")
    home, user = _account_home()
    data_dir = data_dir.expanduser().resolve()
    logs = data_dir / "logs"
    paths = [home / ".config/claude-account-routing/bin", home / ".local/bin", Path("/opt/homebrew/bin"), Path("/opt/homebrew/sbin"), Path("/usr/local/bin"), Path("/usr/bin"), Path("/bin"), Path("/usr/sbin"), Path("/sbin")]
    arguments = [sys.executable, "-m", "ai_orchestrator.harness.cli", "--data-dir", str(data_dir)]
    if config_path is not None:
        arguments += ["--config", str(config_path.expanduser().resolve())]
    arguments += ["serve", "--host", host, "--port", str(port)]
    if public_url:
        arguments += ["--public-url", public_url]
    plist = {
        "Label": LABEL,
        "ProgramArguments": arguments,
        "WorkingDirectory": str(data_dir),
        "EnvironmentVariables": {"HOME": str(home), "USER": user, "LOGNAME": user, "PATH": ":".join(str(path) for path in paths), "LANG": "en_GB.UTF-8", "PYTHONUNBUFFERED": "1"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ExitTimeOut": 30,
        "ProcessType": "Background",
        "AbandonProcessGroup": False,
        "StandardOutPath": str(logs / "daemon.stdout.log"),
        "StandardErrorPath": str(logs / "daemon.stderr.log"),
    }
    return home / "Library" / "LaunchAgents" / f"{LABEL}.plist", plist


def _launchctl(*arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(["/bin/launchctl", *arguments], capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as error:
        raise ServiceError("The macOS service manager did not respond within 30 seconds. Check the user session and retry.") from error
    if check and result.returncode:
        message = result.stderr.strip() or result.stdout.strip() or f"launchctl exited {result.returncode}"
        raise ServiceError(message[-2000:])
    return result


def _bootout_and_wait(target: str) -> None:
    _launchctl("bootout", target)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if _launchctl("print", target, check=False).returncode != 0:
            return
        time.sleep(0.1)


def install_service(data_dir: Path, *, config_path: Path | None = None, host: str = "127.0.0.1", port: int = DEFAULT_PORT, public_url: str | None = None) -> Path:
    if sys.platform.startswith("linux"):
        return install_systemd_service(data_dir, config_path=config_path, host=host, port=port, public_url=public_url)
    path, settings = launch_agent(data_dir, config_path=config_path, host=host, port=port, public_url=public_url)
    directory = private_directory(data_dir)
    logs = private_directory(directory / "logs")
    for name in ("daemon.stdout.log", "daemon.stderr.log"):
        log = logs / name
        if log.is_symlink():
            raise ServiceError("Daemon logs must be regular files.")
        log.touch(mode=0o600, exist_ok=True)
        log.chmod(0o600)
    previous = None
    if path.exists():
        try:
            previous = plistlib.loads(path.read_bytes())
        except (ValueError, plistlib.InvalidFileException) as error:
            raise ServiceError(f"Cannot replace the invalid LaunchAgent at {path}.") from error
        if previous.get("Label") != LABEL:
            raise ServiceError("The existing LaunchAgent belongs to another service.")
    domain = f"gui/{os.getuid()}"
    target = domain + "/" + LABEL
    loaded = _launchctl("print", target, check=False).returncode == 0
    if previous == settings and loaded:
        return path
    if loaded:
        _bootout_and_wait(target)
    atomic_private_write(path, plistlib.dumps(settings, fmt=plistlib.FMT_XML))
    _launchctl("bootstrap", domain, str(path))
    return path


def uninstall_service() -> Path:
    if sys.platform.startswith("linux"):
        return uninstall_systemd_service()
    if sys.platform != "darwin":
        raise ServiceError("Service removal supports macOS and Linux user services.")
    home, _ = _account_home()
    path = home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    if path.exists():
        try:
            current = plistlib.loads(path.read_bytes())
        except (ValueError, plistlib.InvalidFileException) as error:
            raise ServiceError(f"The LaunchAgent at {path} is invalid; it was not removed.") from error
        if current.get("Label") != LABEL:
            raise ServiceError("The existing LaunchAgent belongs to another service.")
    target = f"gui/{os.getuid()}/{LABEL}"
    if _launchctl("print", target, check=False).returncode == 0:
        _launchctl("bootout", target)
    path.unlink(missing_ok=True)
    return path


def start_installed_service(data_dir: Path) -> None:
    """Start an owned service without changing its configuration or restarting it."""
    home, _ = _account_home()
    if sys.platform == "darwin":
        path = home / "Library/LaunchAgents" / f"{LABEL}.plist"
        try:
            settings = plistlib.loads(path.read_bytes())
            arguments = settings["ProgramArguments"]
            index = arguments.index("--data-dir")
            directory = Path(arguments[index + 1]).resolve()
            if settings.get("Label") != LABEL or directory != data_dir.expanduser().resolve():
                raise ValueError("different service")
        except (OSError, ValueError, TypeError, KeyError, IndexError, plistlib.InvalidFileException) as error:
            raise ServiceError("Install this Relay background service with 'orch install-service' first.") from error
        domain = f"gui/{os.getuid()}"
        target = domain + "/" + LABEL
        if _launchctl("print", target, check=False).returncode:
            _launchctl("bootstrap", domain, str(path))
        else:
            _launchctl("kickstart", target)
    elif sys.platform.startswith("linux"):
        path = home / ".config/systemd/user" / SYSTEMD_UNIT
        if not path.is_file() or not path.read_text().startswith("# Managed by Relay."):
            raise ServiceError("Install this Relay background service with 'orch install-service' first.")
        _systemctl("start", SYSTEMD_UNIT)
    else:
        raise ServiceError("Automatic service startup supports macOS and Linux.")


def _unit_quote(value: str, *, command: bool = False) -> str:
    if any(ord(char) < 32 for char in value):
        raise ServiceError("Service settings cannot contain control characters.")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if command:
        escaped = escaped.replace("$", "$$")
    return '"' + escaped + '"'


def systemd_user_unit(data_dir: Path, *, config_path: Path | None = None, host: str = "127.0.0.1", port: int = DEFAULT_PORT, public_url: str | None = None) -> tuple[Path, str]:
    """Use a user service so model clients retain their normal Linux sign-ins."""
    if host not in LOOPBACK or not 1 <= port <= 65535:
        raise ServiceError("Choose a loopback host and a port from 1 to 65535.")
    home, _ = _account_home()
    directory = data_dir.expanduser().resolve()
    # WorkingDirectory accepts one literal path, not argument quoting. The final
    # slash protects a trailing space or backslash from INI line processing.
    working_directory = str(directory).replace("%", "%%").rstrip("/") + "/"
    command = [sys.executable, "-m", "ai_orchestrator.harness.cli", "--data-dir", str(directory)]
    if config_path is not None:
        command += ["--config", str(config_path.expanduser().resolve())]
    command += ["serve", "--host", host, "--port", str(port)]
    if public_url:
        command += ["--public-url", public_url]
    executable_path = ":".join(str(item) for item in [home / ".local/bin", home / ".npm-global/bin", Path("/usr/local/bin"), Path("/usr/bin"), Path("/bin")])
    content = "\n".join([
        "# Managed by Relay. Removing the service retains project and conversation data.",
        "[Unit]", "Description=Relay coding workspace", "After=network-online.target", "",
        "[Service]", "Type=simple", "WorkingDirectory=" + working_directory,
        "ExecStart=" + " ".join(_unit_quote(item, command=True) for item in command),
        "Environment=" + _unit_quote("PATH=" + executable_path),
        "Environment=PYTHONUNBUFFERED=1", "UMask=0077", "Restart=on-failure", "RestartSec=5",
        "TimeoutStopSec=30", "KillMode=mixed", "",
        "[Install]", "WantedBy=default.target", "",
    ])
    return home / ".config/systemd/user" / SYSTEMD_UNIT, content


def _systemctl(*arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(["systemctl", "--user", *arguments], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ServiceError("The Linux user service manager is unavailable. Check this user's systemd session.") from error
    if check and result.returncode:
        raise ServiceError((result.stderr.strip() or result.stdout.strip() or f"systemctl exited {result.returncode}")[-2000:])
    return result


def install_systemd_service(data_dir: Path, *, config_path: Path | None = None, host: str = "127.0.0.1", port: int = DEFAULT_PORT, public_url: str | None = None) -> Path:
    path, content = systemd_user_unit(data_dir, config_path=config_path, host=host, port=port, public_url=public_url)
    private_directory(data_dir)
    if path.is_symlink() or (path.exists() and not path.read_text().startswith("# Managed by Relay.")):
        raise ServiceError("The existing Linux unit belongs to another service.")
    changed = not path.exists() or path.read_text() != content
    if changed:
        atomic_private_write(path, content.encode())
        _systemctl("daemon-reload")
    enabled = _systemctl("is-enabled", "--quiet", SYSTEMD_UNIT, check=False).returncode == 0
    active = _systemctl("is-active", "--quiet", SYSTEMD_UNIT, check=False).returncode == 0
    if not enabled:
        _systemctl("enable", SYSTEMD_UNIT)
    if not active:
        _systemctl("start", SYSTEMD_UNIT)
    elif changed:
        _systemctl("restart", SYSTEMD_UNIT)
    return path


def uninstall_systemd_service() -> Path:
    home, _ = _account_home()
    path = home / ".config/systemd/user" / SYSTEMD_UNIT
    if path.is_symlink() or (path.exists() and not path.read_text().startswith("# Managed by Relay.")):
        raise ServiceError("The existing Linux unit belongs to another service.")
    if path.exists():
        _systemctl("disable", "--now", SYSTEMD_UNIT)
        path.unlink()
        _systemctl("daemon-reload")
    return path


def reverse_tunnel_arguments(ssh_host: str, *, remote_port: int, local_port: int = DEFAULT_PORT, local_forward_port: int | None = None, remote_service_port: int = DEFAULT_PORT) -> list[str]:
    """A pre-existing SSH host alias; the remote listener is never public."""
    import re
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", ssh_host):
        raise ServiceError("Use a host alias from your existing SSH configuration.")
    ports = [remote_port, local_port, remote_service_port] + ([local_forward_port] if local_forward_port is not None else [])
    if any(type(port) is not int or not 1 <= port <= 65535 for port in ports):
        raise ServiceError("Tunnel ports must be from 1 to 65535.")
    command = ["/usr/bin/ssh", "-N", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
            "-R", f"127.0.0.1:{remote_port}:127.0.0.1:{local_port}"]
    if local_forward_port is not None:
        command += ["-L", f"127.0.0.1:{local_forward_port}:127.0.0.1:{remote_service_port}"]
    return command + [ssh_host]


def install_reverse_tunnel(data_dir: Path, ssh_host: str, *, remote_port: int, local_port: int = DEFAULT_PORT, local_forward_port: int | None = None, remote_service_port: int = DEFAULT_PORT) -> Path:
    if sys.platform != "darwin":
        raise ServiceError("The Mac peer tunnel installer requires macOS.")
    arguments = reverse_tunnel_arguments(ssh_host, remote_port=remote_port, local_port=local_port, local_forward_port=local_forward_port, remote_service_port=remote_service_port)
    home, _ = _account_home()
    label = LABEL + ".peer-" + ssh_host.lower()
    path = home / "Library/LaunchAgents" / (label + ".plist")
    logs = private_directory(data_dir / "logs")
    for name in ("peer-tunnel.stdout.log", "peer-tunnel.stderr.log"):
        log = logs / name
        if log.is_symlink():
            raise ServiceError("Peer tunnel logs must be regular files.")
        log.touch(mode=0o600, exist_ok=True)
        log.chmod(0o600)
    settings = {"Label": label, "ProgramArguments": arguments, "RunAtLoad": True, "KeepAlive": True,
                "ThrottleInterval": 15, "ProcessType": "Background", "AbandonProcessGroup": False,
                "StandardOutPath": str(logs / "peer-tunnel.stdout.log"), "StandardErrorPath": str(logs / "peer-tunnel.stderr.log")}
    previous = None
    if path.exists():
        try:
            previous = plistlib.loads(path.read_bytes())
        except (ValueError, plistlib.InvalidFileException) as error:
            raise ServiceError("The existing peer tunnel definition is invalid.") from error
        if previous.get("Label") != label:
            raise ServiceError("The existing peer tunnel belongs to another service.")
    target = f"gui/{os.getuid()}/{label}"
    loaded = _launchctl("print", target, check=False).returncode == 0
    if previous == settings and loaded:
        return path
    if loaded:
        _bootout_and_wait(target)
    atomic_private_write(path, plistlib.dumps(settings, fmt=plistlib.FMT_XML))
    _launchctl("bootstrap", f"gui/{os.getuid()}", str(path))
    return path
