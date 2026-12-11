"""Exercise the generated plugin launcher as an executable process."""

import json
import os
import subprocess
import sys
from pathlib import Path


def test_contained_launcher_preserves_arguments_stdio_and_process_identity(tmp_path):
    directory = tmp_path / "bin 'quoted' $(touch INJECTED) `touch ALSO_INJECTED`"
    directory.mkdir()
    executable = directory / "orch"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "print(json.dumps({'args': sys.argv[1:], 'stdin': sys.stdin.read(), 'pid': os.getpid()}))\n"
        "print('bridge stderr', file=sys.stderr)\n"
        "raise SystemExit(17)\n"
    )
    executable.chmod(0o700)
    state = tmp_path / "data 'quoted' $(touch DATA_INJECTED)"
    state.mkdir()
    (state / "server.json").write_text("{}")
    (state / "auth-token").write_text("test-owner-secret")
    root = tmp_path / "private catalogue"
    script = Path(__file__).resolve().parents[1] / "integrations/codex/prepare.py"
    prepared = subprocess.run(
        [sys.executable, str(script), "--root", str(root), "--orch", str(executable), "--data-dir", str(state)],
        text=True, capture_output=True, check=True,
    )
    plugin = Path(json.loads(prepared.stdout)["plugin"])
    server = json.loads((plugin / "mcp.json").read_text())["mcpServers"]["ai-harness"]
    assert server["command"].startswith("./")
    launcher = (plugin / server["command"]).resolve()
    assert launcher.is_relative_to(plugin) and os.access(launcher, os.X_OK)

    # Run outside the plugin directory, as the loader does after resolving paths.
    with subprocess.Popen(
        [str(launcher), *server.get("args", [])], cwd=tmp_path,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as process:
        stdout, stderr = process.communicate("MCP input\n", timeout=10)
        assert process.returncode == 17
        assert json.loads(stdout) == {
            "args": ["--data-dir", str(state), "mcp"],
            "stdin": "MCP input\n", "pid": process.pid,
        }
    assert stderr == "bridge stderr\n"
    assert not any((tmp_path / name).exists() for name in ("INJECTED", "ALSO_INJECTED", "DATA_INJECTED"))
    assert all(b"test-owner-secret" not in file.read_bytes() for file in plugin.rglob("*") if file.is_file())
    interface = json.loads((plugin / "plugin.json").read_text())["extensions"]["com.openai"]["interface"]
    assert interface["displayName"] == "Relay"
    for field in ("composerIcon", "logo"):
        asset = (plugin / interface[field]).resolve()
        assert asset.is_relative_to(plugin)
        assert asset.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
