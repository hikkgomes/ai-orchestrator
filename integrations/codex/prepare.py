"""Prepare a private local plugin catalog pointing at an installed harness.

This writes only the selected destination. It does not install plugins, change
Codex configuration, restart applications, or launch another controller.
"""

import argparse
import json
import os
import shlex
import shutil
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="New private marketplace directory")
    parser.add_argument("--orch", type=Path, required=True, help="Installed orch executable")
    parser.add_argument("--data-dir", type=Path, required=True, help="Existing harness state directory")
    arguments = parser.parse_args()
    root = arguments.root.expanduser().resolve()
    executable = arguments.orch.expanduser().absolute()
    state = arguments.data_dir.expanduser().resolve()
    if not executable.is_file() or not os.access(executable, os.X_OK):
        parser.error("--orch must point at an installed executable.")
    if not (state / "server.json").is_file() or not (state / "auth-token").is_file():
        parser.error("--data-dir must contain the existing running harness connection.")
    if root.exists():
        parser.error("--root already exists; choose an empty destination to preserve existing plugin files.")
    plugin = root / "plugins" / "ai-harness"
    catalog = root / ".agents" / "plugins" / "marketplace.json"
    plugin.mkdir(parents=True, mode=0o700)
    catalog.parent.mkdir(parents=True, mode=0o700)
    (plugin / "plugin.json").write_text(Path(__file__).with_name("plugin.json").read_text())
    assets = Path(__file__).with_name("assets")
    if assets.is_dir():
        shutil.copytree(assets, plugin / "assets")
    launcher = plugin / "scripts" / "harness-mcp"
    launcher.parent.mkdir(mode=0o700)
    # Portable MCP commands must be bare names or paths contained in the plugin.
    # exec preserves stdio and process ownership while using the selected install.
    launcher.write_text(
        "#!/bin/sh\nexec "
        + shlex.join([str(executable), "--data-dir", str(state), "mcp"])
        + "\n"
    )
    launcher.chmod(0o700)
    (plugin / "mcp.json").write_text(json.dumps({
        "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
        "mcpServers": {"ai-harness": {
            "type": "stdio", "command": "./scripts/harness-mcp",
        }},
    }, indent=2) + "\n")
    catalog.write_text(json.dumps({
        "name": "henrique-harness",
        "interface": {"displayName": "Relay"},
        "plugins": [{
            "name": "ai-harness",
            "source": {"source": "local", "path": "./plugins/ai-harness"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
            "category": "Productivity",
        }],
    }, indent=2) + "\n")
    print(json.dumps({"marketplace_root": str(root), "catalog": str(catalog), "plugin": str(plugin)}))


if __name__ == "__main__":
    main()
