"""Owner folder selection and real signed creation in disposable directories."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import types

from ai_orchestrator.harness import projects
from ai_orchestrator.harness.projects import ProjectActionError, create_project, decode_folder_selection, directory_form


@pytest.fixture
def owner_git(tmp_path, monkeypatch):
    key = tmp_path / "fixture-signing-key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, capture_output=True)
    signers = tmp_path / "allowed-signers"
    signers.write_text("project-fixture@example.invalid " + key.with_suffix(".pub").read_text())
    config = tmp_path / "owner.gitconfig"
    for field, value in {
        "user.name": "Project fixture", "user.email": "project-fixture@example.invalid",
        "user.signingkey": str(key), "gpg.format": "ssh", "gpg.ssh.allowedSignersFile": str(signers),
        "init.defaultBranch": "owner-default", "commit.gpgsign": "false",
    }.items():
        subprocess.run(["git", "config", "--file", str(config), field, value], check=True, capture_output=True)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return config


def test_new_project_has_owner_identity_signed_empty_baseline_and_default_branch(tmp_path, owner_git):
    parent = tmp_path / "Projects with spaces"
    parent.mkdir()
    result = asyncio.run(create_project(parent, "New project ✨"))
    directory = Path(result["path"])
    assert directory == parent / "New project ✨"
    assert result["name"] == directory.name
    assert subprocess.run(["git", "verify-commit", result["initial_commit"]], cwd=directory, capture_output=True).returncode == 0
    def git(*args):
        return subprocess.run(["git", *args], cwd=directory, check=True, capture_output=True, text=True).stdout.strip()
    assert git("log", "-1", "--format=%an <%ae>") == "Project fixture <project-fixture@example.invalid>"
    assert git("branch", "--show-current") == "owner-default"
    assert git("ls-tree", "-r", "--name-only", "HEAD") == ""
    assert git("rev-list", "--count", "HEAD") == "1"
    assert git("status", "--porcelain") == ""
    assert {path.name for path in directory.iterdir()} == {".git"}


@pytest.mark.parametrize("kind", ["empty", "files", "symlink", "dangling"])
def test_existing_target_is_never_reused_or_changed(tmp_path, kind):
    target = tmp_path / "existing"
    original = tmp_path / "original"
    original.mkdir()
    (original / "keep.txt").write_text("owner's content")
    if kind in {"symlink", "dangling"}:
        target.symlink_to(original if kind == "symlink" else tmp_path / "missing", target_is_directory=True)
    else:
        target.mkdir()
        if kind == "files":
            (target / "keep.txt").write_text("owner's content")
    with pytest.raises(ProjectActionError, match="already exists"):
        asyncio.run(create_project(tmp_path, "existing"))
    assert (original / "keep.txt").read_text() == "owner's content"
    assert not (original / ".git").exists()
    if kind == "files":
        assert (target / "keep.txt").read_text() == "owner's content"
    if kind == "empty":
        assert list(target.iterdir()) == []


@pytest.mark.parametrize("name", ["", " ", ".", "..", ".git", "../escape", "/absolute", "nested/project", "nested\\project", "bad\x00name", "bad\nname"])
def test_invalid_name_makes_no_directory(tmp_path, name):
    with pytest.raises(ProjectActionError):
        asyncio.run(create_project(tmp_path, name))
    assert list(tmp_path.iterdir()) == []


def test_parent_must_already_exist(tmp_path):
    with pytest.raises(ProjectActionError, match="does not exist"):
        asyncio.run(create_project(tmp_path / "missing", "new"))
    assert list(tmp_path.iterdir()) == []


def test_signing_failure_keeps_partial_folder_without_claiming_creation(tmp_path, owner_git):
    subprocess.run(["git", "config", "--file", str(owner_git), "user.signingkey", str(tmp_path / "missing-key")], check=True)
    with pytest.raises(ProjectActionError, match="folder was kept") as failure:
        asyncio.run(create_project(tmp_path, "signing-failed"))
    directory = tmp_path / "signing-failed"
    assert failure.value.created_path == str(directory)
    assert (directory / ".git").is_dir()
    assert subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=directory, capture_output=True).returncode != 0


def test_files_appearing_during_initialisation_are_preserved_uncommitted(tmp_path, owner_git, monkeypatch):
    original = projects._run_git
    async def concurrent_owner_file(directory, *args):
        result = await original(directory, *args)
        if args[0] == "init":
            (directory / "owner-note.txt").write_text("Preserve this new file.")
        return result
    monkeypatch.setattr(projects, "_run_git", concurrent_owner_file)
    with pytest.raises(ProjectActionError, match="not staged or committed"):
        asyncio.run(create_project(tmp_path, "concurrent"))
    directory = tmp_path / "concurrent"
    assert (directory / "owner-note.txt").read_text() == "Preserve this new file."
    assert subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=directory, capture_output=True).returncode != 0


def test_inherited_git_locations_cannot_redirect_project_writes(tmp_path, owner_git, monkeypatch):
    other = tmp_path / "other-project"
    other.mkdir()
    marker = other / "index"
    marker.write_text("Keep the existing index.")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        monkeypatch.setenv(name, str(other))
    monkeypatch.setenv("GIT_INDEX_FILE", str(marker))
    result = asyncio.run(create_project(tmp_path, "isolated"))
    assert (Path(result["path"]) / ".git").is_dir()
    assert marker.read_text() == "Keep the existing index."
    assert list(other.iterdir()) == [marker]


def test_native_form_has_directory_input_and_serialises_with_installed_sdk(tmp_path):
    params = types.ElicitRequestFormParams(**directory_form("parent"))
    request = types.Request(method="openai/elicitation/create", params=params)
    document = request.model_dump(mode="json")
    field = document["params"]["requestedSchema"]["properties"]["directory"]
    assert field["x-openai-input"]["userOptions"] == {"kind": "directory"}
    selected = tmp_path / "folder with 'quotes' ✨"
    selected.mkdir()
    result = types.ElicitResult(action="accept", content={"directory": selected.as_uri()})
    assert decode_folder_selection(result) == {"status": "selected", "path": str(selected)}


@pytest.mark.parametrize("action", ["cancel", "decline"])
def test_native_picker_cancel_is_neutral(action):
    assert decode_folder_selection({"action": action}) == {"status": "cancelled"}


@pytest.mark.parametrize("uri", ["https://example.test/project", "file://remote.example/project", "file:///tmp/project?query", "file:///tmp/project#fragment", "file:///tmp/%00", "file:relative/path"])
def test_picker_rejects_nonlocal_or_invalid_paths(uri):
    with pytest.raises(ProjectActionError):
        decode_folder_selection({"action": "accept", "content": {"directory": uri}})


def test_picker_rejects_file_instead_of_directory(tmp_path):
    file = tmp_path / "plain-file"
    file.write_text("content")
    with pytest.raises(ProjectActionError, match="not a folder"):
        decode_folder_selection({"action": "accept", "content": {"directory": file.as_uri()}})


def test_os_picker_passes_paths_as_arguments_without_scripting_interpolation(tmp_path, monkeypatch):
    monkeypatch.setattr(projects.sys, "platform", "darwin")
    monkeypatch.setattr(projects.os, "access", lambda *args: True)
    parent = tmp_path / 'parent "quoted"; $(literal)'
    parent.mkdir()
    calls = []
    async def process(argv, **kwargs):
        calls.append((argv, kwargs))
        return 0, (str(parent) + "\n").encode(), b""
    monkeypatch.setattr(projects, "_run_process", process)
    result = asyncio.run(projects.choose_folder(initial_path=str(parent)))
    assert result == {"status": "selected", "path": str(parent)}
    argv, options = calls[0]
    assert argv[:2] == ["/usr/bin/osascript", "-e"]
    assert str(parent) not in argv[2] and argv[3] == str(parent)
    assert options["timeout"] == 120


@pytest.mark.parametrize("outcome", ["cancel", "timeout", "unavailable"])
def test_os_picker_cancellation_and_unavailable_have_explicit_results(tmp_path, monkeypatch, outcome):
    monkeypatch.setattr(projects.sys, "platform", "darwin")
    monkeypatch.setattr(projects.os, "access", lambda *args: True)
    async def process(*args, **kwargs):
        if outcome == "timeout":
            raise TimeoutError()
        return 1, b"", b"execution error: User canceled. (-128)" if outcome == "cancel" else b"Unable to display a window."
    monkeypatch.setattr(projects, "_run_process", process)
    result = asyncio.run(projects.choose_folder(initial_path=str(tmp_path)))
    assert result["status"] == ("unavailable" if outcome == "unavailable" else "cancelled")


def test_non_macos_picker_uses_path_fallback(monkeypatch):
    monkeypatch.setattr(projects.sys, "platform", "linux")
    assert asyncio.run(projects.choose_folder())["status"] == "unavailable"


@pytest.mark.asyncio
async def test_cancellation_stops_owned_process(tmp_path):
    marker = tmp_path / "started"
    code = "import os,time; from pathlib import Path; Path(" + repr(str(marker)) + ").write_text(str(os.getpid())); time.sleep(30)"
    running = asyncio.create_task(projects._run_process([sys.executable, "-c", code], cwd=tmp_path, timeout=30))
    try:
        async with asyncio.timeout(5):
            while not marker.exists():
                await asyncio.sleep(.01)
        pid = int(marker.read_text())
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
