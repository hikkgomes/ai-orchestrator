"""Bounded attachments and repository views for Relay's owner interface."""

from __future__ import annotations

import base64
import binascii
import codecs
import json
import os
import re
import secrets
import selectors
import subprocess
import time
from pathlib import Path

from .workspaces import WorkspaceError

MAX_ATTACHMENT = 20 * 1024 * 1024
MAX_UPLOAD_BODY = 28 * 1024 * 1024
MAX_TEXT = 1024 * 1024
SAFE_IMAGES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/avif"}


class Attachments:
    def __init__(self, directory: Path):
        self.directory = Path(directory) / "attachments"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def upload(self, name: str, data: str, content_type: str = "application/octet-stream") -> dict:
        if not isinstance(name, str) or not name.strip() or len(name) > 240 or any(ord(char) < 32 for char in name):
            raise ValueError("Give the attachment a valid filename.")
        if not isinstance(data, str) or len(data) > (MAX_ATTACHMENT + 2) // 3 * 4:
            raise ValueError("Attachments must be no larger than 20 MiB.")
        try:
            decoded = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("The attachment is not valid base64 data.") from None
        if len(decoded) > MAX_ATTACHMENT:
            raise ValueError("Attachments must be no larger than 20 MiB.")
        name = Path(name.replace("\\", "/")).name
        if name in {"", ".", ".."}:
            raise ValueError("Give the attachment a valid filename.")
        if not isinstance(content_type, str) or not re.fullmatch(r"[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+", content_type):
            content_type = "application/octet-stream"
        identifier = secrets.token_hex(16)
        folder = self.directory / identifier
        folder.mkdir(mode=0o700)
        (folder / "data").mkdir(mode=0o700)
        # Preserve the extension so native clients can identify image/PDF types.
        destination = folder / "data" / name
        with os.fdopen(os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
            stream.write(decoded)
        record = {"id": identifier, "name": name, "size": len(decoded), "content_type": content_type,
                  "url": f"/api/attachments/{identifier}/content"}
        with os.fdopen(os.open(folder / "metadata.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
            json.dump(record, stream)
        return record

    def resolve(self, identifier: str) -> dict:
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise ValueError("Unknown attachment.")
        folder = self.directory / identifier
        if folder.is_symlink():
            raise ValueError("Attachment storage changed.")
        try:
            metadata = folder / "metadata.json"
            if metadata.is_symlink():
                raise ValueError("Attachment metadata changed.")
            record = json.loads(metadata.read_text())
            path = folder / "data" / record["name"]
            if (folder / "data").is_symlink() or path.parent != folder / "data" or path.is_symlink() or not path.is_file() or path.stat().st_size != record["size"]:
                raise ValueError("Attachment storage changed.")
            return {**record, "path": str(path)}
        except (OSError, KeyError, json.JSONDecodeError):
            raise ValueError("Unknown attachment.") from None

    def references(self, attachments: list[dict] | None) -> list[dict]:
        if not attachments:
            return []
        if not isinstance(attachments, list) or len(attachments) > 20:
            raise ValueError("Attach at most 20 files to one message.")
        result = []
        for item in attachments:
            if not isinstance(item, dict) or set(item) - {"id", "name", "size", "content_type", "url"}:
                raise ValueError("Use an uploaded attachment reference.")
            result.append(self.resolve(item.get("id", "")))
        return result


def project_root(controller, project_id: str) -> Path:
    project = next((item for item in controller.list_projects() if item["id"] == project_id), None)
    if not project:
        raise ValueError("Unknown project.")
    return Path(project["path"]).resolve(strict=True)


def project_path(root: Path, path: str) -> Path:
    if not isinstance(path, str) or len(path) > 4096 or "\0" in path or Path(path).is_absolute() or ".git" in Path(path).parts:
        raise ValueError("Choose a relative path inside the project.")
    result = (root / path).resolve(strict=True)
    if not result.is_relative_to(root) or ".git" in result.relative_to(root).parts:
        raise ValueError("This path is outside the project.")
    return result


def list_files(controller, project_id: str, path: str = "") -> dict:
    root = project_root(controller, project_id)
    folder = project_path(root, path)
    if not folder.is_dir():
        raise ValueError("Choose a project directory.")
    entries = []
    for entry in sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold())):
        if entry.name == ".git" or entry.is_symlink():
            continue
        if not entry.is_file() and not entry.is_dir():
            continue
        entries.append({"name": entry.name, "path": str(entry.relative_to(root)),
                        "kind": "directory" if entry.is_dir() else "file", "size": entry.stat().st_size if entry.is_file() else None})
        if len(entries) >= 1000:
            break
    return {"path": str(folder.relative_to(root)) if folder != root else "", "entries": entries, "truncated": len(entries) >= 1000}


def read_file(controller, project_id: str, path: str) -> dict:
    root = project_root(controller, project_id)
    destination = project_path(root, path)
    if not destination.is_file():
        raise ValueError("Choose a project file.")
    with os.fdopen(os.open(destination, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        data = stream.read(MAX_TEXT + 1)
    if b"\0" in data:
        raise ValueError("This is a binary file. Open it in the project application.")
    try:
        text = codecs.getincrementaldecoder("utf-8")().decode(data[:MAX_TEXT], final=len(data) <= MAX_TEXT)
    except UnicodeDecodeError:
        raise ValueError("This file is not UTF-8 text.") from None
    return {"path": str(destination.relative_to(root)), "content": text, "truncated": len(data) > MAX_TEXT}


def _bounded_git(root: Path, *arguments: str, limit: int = MAX_TEXT) -> tuple[bytes, bool]:
    process = subprocess.Popen(["git", *arguments], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = bytearray()
    truncated = False
    deadline = time.monotonic() + 60
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WorkspaceError("The repository view timed out.")
            if not selector.select(min(remaining, 1)):
                continue
            data = os.read(process.stdout.fileno(), min(65536, limit + 1 - len(output)))
            if not data:
                break
            output.extend(data)
            if len(output) > limit:
                truncated = True
                break
        if truncated:
            process.terminate()
        code = process.wait(timeout=5)
        if code and not truncated:
            raise WorkspaceError(output.decode(errors="replace")[:2000] or "Git could not read this worktree.")
        return bytes(output[:limit]), truncated
    finally:
        selector.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()


def task_diff(task: dict) -> dict:
    if not task.get("worktree"):
        return {"diff": "", "files": [], "truncated": False}
    root = Path(task["worktree"])
    if not root.is_dir():
        raise ValueError("This task's worktree is no longer available.")
    base = task.get("base_head")
    if not isinstance(base, str) or not re.fullmatch(r"[a-f0-9]{40,64}", base):
        raise ValueError("The task has no valid base revision.")
    data, truncated = _bounded_git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-color", base, "--")
    content = data.decode(errors="replace")
    names, names_truncated = _bounded_git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--name-status", "-z", base, "--")
    changed = names.decode(errors="replace").split("\0")
    files = [{"status": changed[i], "path": changed[i + 1]} for i in range(0, len(changed) - 1, 2)]
    names, untracked_truncated = _bounded_git(root, "ls-files", "--others", "--exclude-standard", "-z")
    untracked = names.decode(errors="replace").split("\0")[:-1]
    for name in filter(None, untracked):
        files.append({"status": "A", "path": name})
        if len(content) >= MAX_TEXT:
            continue
        try:
            path = project_path(root.resolve(), name)
            if path.is_file() and path.stat().st_size <= MAX_TEXT:
                with path.open("rb") as stream:
                    data = stream.read(MAX_TEXT + 1)
                if b"\0" not in data:
                    lines = data.decode("utf-8").splitlines()
                    content += f"\ndiff --git a/{name} b/{name}\nnew file\n--- /dev/null\n+++ b/{name}\n@@ -0,0 +1,{len(lines)} @@\n"
                    content += "\n".join("+" + line for line in lines) + "\n"
        except (OSError, ValueError):
            continue
    return {"diff": content[:MAX_TEXT], "files": files,
            "truncated": truncated or names_truncated or untracked_truncated or len(content) > MAX_TEXT}
