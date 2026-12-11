"""Owned worktrees and revision-specific evidence without destructive retries."""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class WorkspaceError(RuntimeError):
    pass


def git(root: Path, *args: str, env: dict | None = None, input: bytes | None = None) -> bytes:
    result = subprocess.run(["git", *args], cwd=root, input=input, capture_output=True, env=env, timeout=60)
    if result.returncode:
        raise WorkspaceError(result.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
    return result.stdout


def resolve_project(path: str | Path) -> dict:
    requested = Path(path).expanduser().resolve()
    if not requested.is_dir():
        raise WorkspaceError(f"Project directory does not exist: {requested}")
    root = Path(git(requested, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip()).resolve()
    return {"path": str(root), "common_dir": str(common), "name": root.name}


def ensure_clean(root: Path):
    dirty = git(root, "status", "--porcelain", "--untracked-files=normal").decode(errors="replace").strip()
    if dirty:
        raise WorkspaceError("The selected checkout has uncommitted changes. Commit or select its intended clean worktree before starting this task. Existing changes were preserved.\n" + dirty[:2500])


def create_worktree(root: Path, directory: Path, task_id: str) -> dict:
    ensure_clean(root)
    base = git(root, "rev-parse", "HEAD").decode().strip()
    source_branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD").decode().strip()
    branch = f"harness/{task_id[:16]}"
    directory.parent.mkdir(parents=True, exist_ok=True)
    if directory.exists():
        raise WorkspaceError(f"Worktree destination already exists: {directory}")
    git(root, "worktree", "add", "-b", branch, str(directory), base)
    return {"worktree": str(directory), "branch": branch, "source_branch": source_branch, "base_head": base}


@dataclass(frozen=True)
class Candidate:
    fingerprint: str
    head: str
    files: tuple[str, ...]


def candidate(root: Path) -> Candidate:
    head = git(root, "rev-parse", "HEAD").decode().strip()
    tracked = git(root, "diff", "--name-only", "-z", "HEAD", "--").decode().split("\0")
    untracked = git(root, "ls-files", "--others", "--exclude-standard", "-z").decode().split("\0")
    paths = tuple(sorted(set(p for p in tracked + untracked if p)))
    descriptor, index_name = tempfile.mkstemp(prefix="harness-index-")
    os.close(descriptor)
    os.unlink(index_name)
    env = dict(os.environ, GIT_INDEX_FILE=index_name)
    try:
        git(root, "read-tree", "HEAD", env=env)
        if paths:
            git(root, "add", "--", *paths, env=env)
        tree = git(root, "write-tree", env=env).decode().strip()
    finally:
        Path(index_name).unlink(missing_ok=True)
        Path(index_name + ".lock").unlink(missing_ok=True)
    return Candidate(tree, head, paths)


def validate_scope(current: Candidate, files: list[str] | None):
    if not files:
        return
    for path in current.files:
        if not any(path == allowed.rstrip("/") or path.startswith(allowed.rstrip("/") + "/") for allowed in files):
            raise WorkspaceError(f"Implementation changed a path outside this increment's scope: {path}")


def diff(root: Path, limit: int = 120000) -> str:
    text = git(root, "diff", "HEAD", "--").decode(errors="replace")
    untracked = git(root, "ls-files", "--others", "--exclude-standard").decode(errors="replace")
    if len(text) > limit:
        text = text[:limit] + "\n[Diff excerpt ended. Read the remaining changed files in the worktree before accepting the review.]"
    return text + ("\nUntracked new files (read their complete content):\n" + untracked if untracked else "")


def assert_unchanged(root: Path, expected: Candidate):
    actual = candidate(root)
    if actual.fingerprint != expected.fingerprint or actual.head != expected.head:
        raise WorkspaceError("The code changed after evidence was collected. The checks and reviews must run again against the new candidate.")


def commit(root: Path, expected: Candidate, title: str) -> str:
    assert_unchanged(root, expected)
    if not expected.files:
        return expected.head
    git(root, "add", "--", *expected.files)
    if git(root, "write-tree").decode().strip() != expected.fingerprint:
        raise WorkspaceError("The staged changes differ from the reviewed candidate.")
    git(root, "commit", "-m", title.strip()[:200])
    result = git(root, "rev-parse", "HEAD").decode().strip()
    if git(root, "rev-parse", "HEAD^{tree}").decode().strip() != expected.fingerprint:
        raise WorkspaceError("A commit hook changed the candidate. The resulting commit needs fresh checks and review.")
    ensure_clean(root)
    return result
