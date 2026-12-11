"""Owner-initiated folder selection and safe creation of new Git projects."""

from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .providers import _stop_group


class ProjectActionError(ValueError):
    def __init__(self, message: str, *, created_path: Path | None = None):
        super().__init__(message)
        self.created_path = str(created_path) if created_path is not None else None


_PICKER_TIMEOUT_SECONDS = 120
_GIT_TIMEOUT_SECONDS = 35
_OSASCRIPT = "/usr/bin/osascript"
_PICKER_LOCK = asyncio.Lock()
_FOLDER_SCRIPT = """on run argv
    set startingFolder to POSIX file (item 1 of argv) as alias
    set selectedFolder to choose folder with prompt (item 2 of argv) default location startingFolder
    return POSIX path of selectedFolder
end run
"""


def _prompt(purpose: str) -> str:
    if purpose not in {"open", "parent"}:
        raise ProjectActionError("Choose whether to open a project or select its parent folder.")
    return "Choose a project folder for Relay" if purpose == "open" else "Choose where to create your new project"


def directory_form(purpose: str = "open") -> dict[str, Any]:
    """Documented OpenAI directory elicitation; the bridge owns capability checks."""
    return {
        "mode": "form",
        "message": _prompt(purpose),
        "requestedSchema": {
            "type": "object",
            "properties": {
                "directory": {
                    "type": "string", "format": "uri", "title": "Folder",
                    "x-openai-input": {"type": "resource", "options": [], "userOptions": {"kind": "directory"}},
                },
            },
            "required": ["directory"],
        },
    }


def _directory(path: str | Path) -> Path:
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ProjectActionError("Enter an absolute folder path.")
    try:
        directory = Path(path).expanduser()
        if not directory.is_absolute():
            raise ProjectActionError("Enter an absolute folder path, such as ~/Git/my-project.")
        directory = directory.resolve(strict=True)
        if not directory.is_dir():
            raise ProjectActionError("The selected path is not a folder.")
        return directory
    except (OSError, RuntimeError) as error:
        raise ProjectActionError("The selected folder does not exist or cannot be accessed.") from error


def decode_folder_selection(result: Any) -> dict[str, str]:
    """Accept only an explicitly selected directory on this execution host."""
    if hasattr(result, "model_dump"):
        result = result.model_dump()
    if not isinstance(result, dict):
        raise ProjectActionError("The folder picker returned an invalid response.")
    if result.get("action") in {"cancel", "decline"}:
        return {"status": "cancelled"}
    content = result.get("content")
    value = content.get("directory") if isinstance(content, dict) else None
    if result.get("action") != "accept" or not isinstance(value, str):
        raise ProjectActionError("Select a local folder to continue.")
    try:
        uri = urlsplit(value)
        if uri.scheme != "file" or uri.netloc not in {"", "localhost"} or uri.query or uri.fragment:
            raise ValueError("Not a local file URI")
        path = unquote(uri.path, encoding="utf-8", errors="strict")
        if "\x00" in path:
            raise ValueError("Invalid folder path")
    except (ValueError, UnicodeError) as error:
        raise ProjectActionError("The picker must return a local folder on this computer.") from error
    return {"status": "selected", "path": str(_directory(path))}


async def _run_process(argv: list[str], *, cwd: Path, timeout: float, env: dict[str, str] | None = None) -> tuple[int, bytes, bytes]:
    process = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        start_new_session=os.name == "posix",
    )
    communication = asyncio.create_task(process.communicate())
    try:
        stdout, stderr = await asyncio.wait_for(asyncio.shield(communication), timeout)
        return process.returncode, stdout, stderr
    except BaseException:
        await _stop_group(process)
        await asyncio.gather(communication, return_exceptions=True)
        raise


async def choose_folder(*, initial_path: str | None = None, purpose: str = "open") -> dict[str, str]:
    """Native macOS fallback, called only after an explicit owner UI action."""
    prompt = _prompt(purpose)
    if sys.platform != "darwin" or not os.access(_OSASCRIPT, os.X_OK):
        return {"status": "unavailable", "message": "Enter the project folder path on this computer."}
    if _PICKER_LOCK.locked():
        return {"status": "unavailable", "message": "A folder picker is already open. Finish or cancel it first."}
    suggested = Path.home() / "Git"
    directory = _directory(initial_path) if initial_path else (suggested if suggested.is_dir() else Path.home())
    async with _PICKER_LOCK:
        try:
            code, stdout, stderr = await _run_process(
                [_OSASCRIPT, "-e", _FOLDER_SCRIPT, str(directory), prompt],
                cwd=Path.home(), timeout=_PICKER_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            return {"status": "cancelled", "reason": "timeout"}
        except OSError:
            return {"status": "unavailable", "message": "The folder picker could not open. Enter the folder path instead."}
    if code:
        if re.search(rb"\(-128\)", stderr):
            return {"status": "cancelled"}
        return {"status": "unavailable", "message": "The folder picker could not open. Enter the folder path instead."}
    selected = stdout.decode("utf-8").removesuffix("\n")
    return {"status": "selected", "path": str(_directory(selected))}


def _git_environment() -> dict[str, str]:
    # Keep owner identity, signing configuration and SSH agent. Prevent inherited
    # repository/index locations from redirecting writes into an existing repo.
    redirected = {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
    return {key: value for key, value in os.environ.items() if key not in redirected}


async def _run_git(directory: Path, *arguments: str) -> bytes:
    try:
        code, stdout, stderr = await _run_process(
            ["git", "--git-dir=" + str(directory / ".git"), "--work-tree=" + str(directory), *arguments],
            cwd=directory, env=_git_environment(), timeout=_GIT_TIMEOUT_SECONDS,
        )
    except TimeoutError as error:
        raise ProjectActionError("Git timed out. Check that your configured signing key is available.") from error
    except OSError as error:
        raise ProjectActionError("Git could not start: " + str(error)) from error
    if code:
        detail = stderr.decode(errors="replace").strip()[-1500:]
        raise ProjectActionError(f"Git {arguments[0]} failed." + (" " + detail if detail else ""))
    return stdout


def _assert_owned(directory: Path, identity: tuple[int, int]) -> None:
    info = directory.lstat()
    if directory.is_symlink() or not directory.is_dir() or (info.st_dev, info.st_ino) != identity:
        raise ProjectActionError("The new project folder changed while it was being created.")


async def create_project(parent_path: str | Path, name: str) -> dict[str, str]:
    """Create a new folder and a verified signed empty baseline, without staging."""
    if not isinstance(name, str):
        raise ProjectActionError("Enter a project name.")
    name = name.strip()
    if not name or name in {".", "..", ".git"} or any(char in name for char in "/\\") or any(ord(char) < 32 for char in name):
        raise ProjectActionError("Use a project name without slashes or control characters.")
    parent = _directory(parent_path)
    directory = parent / name
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError as error:
        raise ProjectActionError("That folder already exists. Open it as a project or choose another name.") from error
    except OSError as error:
        raise ProjectActionError("The project folder could not be created: " + str(error)) from error
    info = directory.lstat()
    identity = (info.st_dev, info.st_ino)
    try:
        _assert_owned(directory, identity)
        if any(directory.iterdir()):
            raise ProjectActionError("Files appeared in the new folder before Git was initialised.")
        await _run_git(directory, "init", "--quiet")
        _assert_owned(directory, identity)
        if (directory / ".git").is_symlink() or not (directory / ".git").is_dir():
            raise ProjectActionError("Git did not create an isolated repository in the new folder.")
        if any(path.name != ".git" for path in directory.iterdir()):
            raise ProjectActionError("Files appeared in the new folder. They were not staged or committed.")
        if (await _run_git(directory, "for-each-ref", "--format=%(refname)")).strip():
            raise ProjectActionError("Git initialised with existing history; no new commit was made.")
        _assert_owned(directory, identity)
        await _run_git(directory, "commit", "--allow-empty", "--only", "--gpg-sign", "--message", "Initial project")
        _assert_owned(directory, identity)
        if (await _run_git(directory, "ls-tree", "-r", "--name-only", "HEAD")).strip():
            raise ProjectActionError("A Git hook changed the initial commit. The project needs review before use.")
        await _run_git(directory, "verify-commit", "HEAD")
        commit = (await _run_git(directory, "rev-parse", "HEAD")).decode().strip()
        return {"path": str(directory), "name": name, "initial_commit": commit}
    except asyncio.CancelledError:
        raise
    except (ProjectActionError, OSError) as error:
        raise ProjectActionError(
            f"{error} The folder was kept at {directory}; no existing files were removed.",
            created_path=directory,
        ) from error
