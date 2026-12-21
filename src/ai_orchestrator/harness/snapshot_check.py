"""Run one host-defined development check on a verified, isolated Git tree."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from typing import BinaryIO

from .config import ConfigError, read_toml, validate_check
from .workspaces import WorkspaceError, git


def run(profile: dict, tree: str, stream: BinaryIO) -> int:
    if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", tree):
        raise ConfigError("A full Git tree ID is required.")
    directory = Path(profile["directory"])
    if not directory.is_absolute() or not directory.is_dir():
        raise ConfigError("The validation directory must be an existing absolute path.")
    if os.name == "posix":
        stat = directory.stat()
        if stat.st_uid != os.geteuid() or (stat.st_mode & 0o022):
            raise ConfigError("The validation directory must be owned by this user and not group- or world-writable.")
    argv = validate_check({"argv": profile["argv"]})["argv"]
    with tempfile.TemporaryDirectory(dir=directory, prefix="relay-check-") as work:
        root = Path(work)
        with tarfile.open(fileobj=stream, mode="r|gz") as archive:
            for entry in archive:
                path = Path(entry.name)
                if (path.is_absolute() or any(p.lower() in {"..", ".git"} for p in path.parts)
                        or not (entry.isfile() or entry.isdir())):
                    raise ConfigError("The snapshot contains an unsupported file or path.")
                archive.extract(entry, root, filter="data")
        git(root, "init", "-q", "--object-format=" + ("sha256" if len(tree) == 64 else "sha1"))
        git(root, "add", "--force", "--all")
        if git(root, "write-tree").decode().strip() != tree:
            raise ConfigError("The received tree differs from the requested candidate.")
        for path, required in profile.get("pins", {}).items():
            if git(root, "rev-parse", ":" + path).decode().strip() != required:
                raise ConfigError("The approved validation launcher changed. Review it before continuing.")
        # Only the receiving host chooses the executable, arguments and log location.
        env = {k: os.environ[k] for k in ("HOME", "USER", "PATH", "LANG", "XDG_RUNTIME_DIR",
                                        "DBUS_SESSION_BUS_ADDRESS") if k in os.environ}
        result = subprocess.run(argv, cwd=root, stdin=subprocess.DEVNULL, env=env)
        if pattern := profile.get("log_glob"):
            for path in sorted(root.glob(pattern)):
                if path.is_file() and path.resolve().is_relative_to(root):
                    with path.open("rb") as handle:
                        handle.seek(max(0, path.stat().st_size - 65536))
                        sys.stderr.buffer.write(handle.read())
        if result.returncode:
            return result.returncode
        if (git(root, "write-tree").decode().strip() != tree
                or git(root, "diff", "--no-ext-diff", "--name-only", tree, "--")):
            raise WorkspaceError("The validation command changed the candidate.")
        print("Relay verified tree " + tree)
        return 0


if __name__ == "__main__":
    try:
        sys.exit(run(read_toml(Path(sys.argv[1])), sys.argv[2], sys.stdin.buffer))
    except (OSError, ValueError, KeyError, WorkspaceError, ConfigError, tarfile.TarError) as error:
        print(f"Snapshot validation failed. {error}", file=sys.stderr)
        sys.exit(1)
