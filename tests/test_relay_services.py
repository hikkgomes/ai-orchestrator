"""Lifecycle and credential boundaries for Mac and Linux installation."""

import os
import plistlib
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from ai_orchestrator.harness import cli, service
from ai_orchestrator.harness.desktop import BUNDLE_ID, install_app


@pytest.fixture
def account(tmp_path, monkeypatch):
    home = tmp_path / "account"
    home.mkdir()
    monkeypatch.setattr(service, "_account_home", lambda: (home, "account"))
    return home


def test_linux_unit_has_private_data_and_literal_exec_arguments(account, tmp_path, monkeypatch):
    monkeypatch.setattr(service.sys, "platform", "linux")
    path, content = service.systemd_user_unit(tmp_path / "cost $5 %done", config_path=tmp_path / 'config "one".toml', port=9988)
    assert path == account / ".config/systemd/user/relay.service"
    assert 'cost $$5 %%done' in next(line for line in content.splitlines() if line.startswith("ExecStart="))
    assert f"WorkingDirectory={tmp_path}/cost $5 %%done/" in content
    assert 'config \\"one\\".toml' in content
    assert '"--host" "127.0.0.1" "--port" "9988"' in content
    assert "UMask=0077" in content and "Restart=on-failure" in content
    assert "TOKEN" not in content and "API_KEY" not in content
    with pytest.raises(service.ServiceError, match="control characters"):
        service.systemd_user_unit(tmp_path / "bad\npath")


@pytest.mark.parametrize("name", ["cost $5 %done", 'a "quoted" back\\slash', "trailing ", "trailing\\"])
def test_systemd_parses_the_exact_working_directory(account, tmp_path, name):
    analyser = shutil.which("systemd-analyze")
    if not analyser:
        pytest.skip("systemd-analyze is not installed")
    directory = (tmp_path / name).resolve()
    _, content = service.systemd_user_unit(directory)
    unit = tmp_path / "relay.service"
    unit.write_text(content)
    checked = subprocess.run(
        [analyser, "verify", "--man=no", str(unit)], capture_output=True, text=True,
        env={**os.environ, "SYSTEMD_LOG_LEVEL": "debug"}, timeout=30,
    )
    output = checked.stdout + "\n" + checked.stderr
    assert checked.returncode == 0, output
    assert "WorkingDirectory: " + str(directory) + "\n" in output


def test_systemd_install_is_idempotent_and_removal_keeps_data(account, tmp_path, monkeypatch):
    monkeypatch.setattr(service.sys, "platform", "linux")
    calls = []
    enabled = active = False

    def systemctl(*arguments, check=True):
        nonlocal enabled, active
        calls.append(arguments)
        code = 0
        if arguments[0] == "is-enabled":
            code = 0 if enabled else 1
        elif arguments[0] == "is-active":
            code = 0 if active else 1
        elif arguments[0] == "enable":
            enabled = True
        elif arguments[0] == "start":
            active = True
        elif arguments[0] == "disable":
            enabled = active = False
        return subprocess.CompletedProcess(arguments, code, "", "")

    monkeypatch.setattr(service, "_systemctl", systemctl)
    data = tmp_path / "data"
    path = service.install_service(data)
    assert enabled and active and path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    (data / "conversation").write_text("preserved")
    calls.clear()
    assert service.install_service(data) == path
    assert calls == [("is-enabled", "--quiet", "relay.service"), ("is-active", "--quiet", "relay.service")]
    service.uninstall_service()
    assert not active and not enabled and not path.exists()
    assert (data / "conversation").read_text() == "preserved"


def test_systemd_does_not_replace_an_unrelated_unit(account, tmp_path, monkeypatch):
    monkeypatch.setattr(service.sys, "platform", "linux")
    path = account / ".config/systemd/user/relay.service"
    path.parent.mkdir(parents=True)
    path.write_text("[Service]\nExecStart=/other/program\n")
    monkeypatch.setattr(service, "_systemctl", lambda *a, **k: pytest.fail("must not change unrelated service"))
    with pytest.raises(service.ServiceError, match="another service"):
        service.install_service(tmp_path / "data")
    with pytest.raises(service.ServiceError, match="another service"):
        service.uninstall_service()


def test_peer_tunnel_binds_both_directions_only_to_loopback():
    command = service.reverse_tunnel_arguments("server", remote_port=18765, local_forward_port=28765)
    assert command[-1] == "server"
    assert command[command.index("-R") + 1] == "127.0.0.1:18765:127.0.0.1:8765"
    assert command[command.index("-L") + 1] == "127.0.0.1:28765:127.0.0.1:8765"
    assert "StrictHostKeyChecking=yes" in command and "BatchMode=yes" in command
    assert "ExitOnForwardFailure=yes" in command
    for bad in ["-oProxyCommand=bad", "host name", "user@server"]:
        with pytest.raises(service.ServiceError, match="host alias"):
            service.reverse_tunnel_arguments(bad, remote_port=18765)


def test_native_handshake_starts_existing_service_and_keeps_secret_in_pipe(tmp_path, monkeypatch):
    token = "private-local-credential-" + "x" * 32
    attempts = 0
    calls = []

    class Client:
        url = "http://127.0.0.1:8765"

        def request(self, path, *, method):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise service.ServiceError("not running")
            assert path == "/health" and method == "GET"
            return {"status": "ok"}

    client = Client()
    client.token = token
    monkeypatch.setattr(cli, "_client", lambda _: client)
    monkeypatch.setattr(cli, "start_installed_service", lambda directory: calls.append(directory))
    result = CliRunner().invoke(cli.main, ["--data-dir", str(tmp_path), "desktop-url", "--start-service"])
    assert result.exit_code == 0, result.output
    assert calls == [tmp_path] and attempts == 2
    assert result.output.strip() == "http://127.0.0.1:8765/#token=" + token
    assert token not in CliRunner().invoke(cli.main, ["--help"]).output


def test_app_builder_refuses_to_replace_other_apps_and_keeps_existing_on_failure(account, tmp_path, monkeypatch):
    monkeypatch.setattr(service.sys, "platform", "darwin")
    destination = tmp_path / "Relay.app"
    contents = destination / "Contents"
    contents.mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "another.application"}))
    with pytest.raises(service.ServiceError, match="another application"):
        install_app(destination, tmp_path / "data")
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": BUNDLE_ID}))
    marker = contents / "existing-app"
    marker.write_text("working")

    def failed_build(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0], stderr="Compiler failed")

    monkeypatch.setattr(subprocess, "run", failed_build)
    with pytest.raises(service.ServiceError, match="Compiler failed"):
        install_app(destination, tmp_path / "data")
    assert marker.read_text() == "working"


def test_app_bundle_contains_configuration_not_credentials(account, tmp_path, monkeypatch):
    monkeypatch.setattr(service.sys, "platform", "darwin")
    destination = tmp_path / "Relay.app"
    calls = []

    def run(arguments, **kwargs):
        calls.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    install_app(destination, tmp_path / "data", config_path=tmp_path / "config.toml")
    info = plistlib.loads((destination / "Contents/Info.plist").read_bytes())
    config = plistlib.loads((destination / "Contents/Resources/RelayConfig.plist").read_bytes())
    assert info["CFBundleIdentifier"] == BUNDLE_ID
    assert info["NSMicrophoneUsageDescription"]
    assert info["NSSpeechRecognitionUsageDescription"]
    compiler = next(command for command in calls if "swiftc" in command)
    assert "AVFoundation" in compiler and "Speech" in compiler
    assert set(config) == {"python", "dataDirectory", "configPath"}
    assert config["dataDirectory"] == str(tmp_path / "data")
    renders = [command for command in calls if command[0] == "/usr/bin/sips"]
    expected = {(size, scale) for size in (16, 32, 128, 256, 512) for scale in (1, 2)}
    assert len(renders) == len(expected)
    for size, scale in expected:
        suffix = "@2x" if scale == 2 else ""
        name = f"icon_{size}x{size}{suffix}.png"
        command = next(command for command in renders if Path(command[-1]).name == name)
        assert command[4:7] == ["-z", str(size * scale), str(size * scale)]
        assert Path(command[7]).name == "icon.svg"
        assert Path(command[7]).is_file()
    assert calls[-1][:3] == ["/usr/bin/codesign", "--verify", "--strict"]
    assert not any("token" in str(argument).lower() for command in calls for argument in command)


def test_install_app_uses_standard_applications_folder(tmp_path, monkeypatch):
    from ai_orchestrator.harness import desktop

    destinations = []
    def install(destination, data_dir, **kwargs):
        destinations.append(destination)
        return destination

    monkeypatch.setattr(desktop, "install_app", install)
    runner = CliRunner()
    args = ["--data-dir", str(tmp_path), "install-app"]
    default = runner.invoke(cli.main, args)
    explicit = runner.invoke(cli.main, [*args, "--destination", str(tmp_path / "Relay.app")])
    assert default.exit_code == 0, default.output
    assert explicit.exit_code == 0, explicit.output
    assert destinations == [Path("/Applications/Relay.app"), tmp_path / "Relay.app"]
