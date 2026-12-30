"""Owned worktrees and revision-specific evidence without destructive retries."""

from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class WorkspaceError(RuntimeError):
    pass


class TaskHistoryError(WorkspaceError):
    """The controller cannot safely recover the task branch on its own."""


def git(root: Path, *args: str, env: dict | None = None, input: bytes | None = None) -> bytes:
    result = subprocess.run(["git", *args], cwd=root, input=input, capture_output=True, env=env, timeout=60)
    if result.returncode:
        raise WorkspaceError((result.stderr or result.stdout).decode(errors="replace").strip() or f"git {args[0]} failed")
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


def snapshot_commit(root: Path, tree: str, parent: str) -> str:
    """A local-only baseline; never stage or commit the owner's checkout."""
    if tree == git(root, "rev-parse", parent + "^{tree}").decode().strip():
        return parent
    return git(root, "commit-tree", tree, "-p", parent, "-m",
               "Relay local workspace baseline").decode().strip()


def create_worktree(root: Path, directory: Path, task_id: str) -> dict:
    source = candidate(root)
    source_branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD").decode().strip()
    base = snapshot_commit(root, source.fingerprint, source.head)
    branch = f"harness/{task_id[:16]}"
    directory.parent.mkdir(parents=True, exist_ok=True)
    if directory.exists():
        raise WorkspaceError(f"Worktree destination already exists: {directory}")
    git(root, "worktree", "add", "-b", branch, str(directory), base)
    return {"worktree": str(directory), "branch": branch, "source_branch": source_branch,
            "source_head": source.head, "base_head": base}


def tree_patch(root: Path, before: str, after: str) -> bytes:
    return git(root, "diff", "--binary", "--full-index", "--no-ext-diff",
               "--no-textconv", "--no-renames", before, after, "--")


def apply_working_changes(root: Path, source: Candidate, after: str) -> None:
    """Apply only the task delta without changing the existing index."""
    patch = tree_patch(root, source.fingerprint, after)
    assert_unchanged(root, source)
    if patch:
        git(root, "apply", "--check", "--binary", "-", input=patch)
        assert_unchanged(root, source)
        git(root, "apply", "--binary", "-", input=patch)
    if candidate(root).fingerprint != git(root, "rev-parse", after + "^{tree}").decode().strip():
        raise WorkspaceError("The source changed during integration. Existing files and the accepted task branch have been preserved.")


def reconcile_tree(root: Path, baseline: str, source: Candidate, target: str) -> tuple[str, str]:
    """Three-way merge against the actual starting tree, even for dirty starts.

    Git produces a merged tree with conflict markers for ordinary conflicts.
    Use that tree in an isolated workspace so an agent can resolve it.
    """
    ours = snapshot_commit(root, source.fingerprint, baseline)
    if ours == baseline:
        return git(root, "rev-parse", target + "^{tree}").decode().strip(), ""
    result = subprocess.run(["git", "merge-tree", "--write-tree", ours, target],
                            cwd=root, capture_output=True, timeout=60)
    lines = result.stdout.decode(errors="replace").splitlines()
    if result.returncode not in (0, 1) or not lines:
        raise WorkspaceError((result.stderr or result.stdout).decode(errors="replace").strip() or "Git could not reconcile the source and task trees.")
    tree = lines[0].strip()
    if not tree or git(root, "cat-file", "-t", tree).strip() != b"tree":
        raise WorkspaceError("Git did not produce a valid reconciliation tree.")
    return tree, "\n".join(lines[1:]) if result.returncode else ""


@dataclass(frozen=True)
class Candidate:
    fingerprint: str
    head: str
    files: tuple[str, ...]


def candidate(root: Path, baseline: str | None = None) -> Candidate:
    head = git(root, "rev-parse", "HEAD").decode().strip()
    tracked = git(root, "diff", "--name-only", "-z", baseline or "HEAD", "--").decode().split("\0")
    untracked = git(root, "ls-files", "--others", "--exclude-standard", "-z").decode().split("\0")
    paths = tuple(sorted(set(p for p in tracked + untracked if p)))
    working_tracked = git(root, "diff", "--name-only", "-z", "HEAD", "--").decode().split("\0") if baseline and baseline != head else tracked
    working_paths = tuple(sorted(set(p for p in working_tracked + untracked if p)))
    descriptor, index_name = tempfile.mkstemp(prefix="harness-index-")
    os.close(descriptor)
    os.unlink(index_name)
    env = dict(os.environ, GIT_INDEX_FILE=index_name)
    try:
        git(root, "read-tree", "HEAD", env=env)
        if working_paths:
            git(root, "add", "--", *working_paths, env=env)
        tree = git(root, "write-tree", env=env).decode().strip()
    finally:
        Path(index_name).unlink(missing_ok=True)
        Path(index_name + ".lock").unlink(missing_ok=True)
    return Candidate(tree, head, paths)


def _task_head(root: Path, common_dir: str, branch: str) -> str:
    top, common, directory, head, ref = git(
        root, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir",
        "--git-dir", "HEAD", "--symbolic-full-name", "HEAD").decode().splitlines()
    if (Path(top).resolve() != root.resolve() or Path(common).resolve() != Path(common_dir).resolve()
            or Path(directory).resolve().parent != Path(common).resolve() / "worktrees"
            or not branch.startswith("harness/") or ref != "refs/heads/" + branch):
        raise TaskHistoryError("The task checkout changed. Restore its original branch before resuming.")
    if any((Path(directory) / entry).exists() for entry in
           ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer", "index.lock")):
        raise TaskHistoryError("A Git operation is in progress. Finish it in the task checkout before resuming.")
    return head


def check_task_history(root: Path, common_dir: str, branch: str, baseline: str, *,
                       after_worker: bool = False, allow_worker_commits: bool = True) -> dict | None:
    """Verify the task branch stayed intact; allow clean forward worker commits."""
    head = _task_head(root, common_dir, branch)
    if head == baseline:
        return None
    # Verify baseline is an ancestor of HEAD and no merges/rewrites occurred.
    history = git(root, "rev-list", "--parents", "--first-parent", baseline + ".." + head).decode().splitlines()
    commits = [line.split()[0] for line in history]
    expected_parents = commits[1:] + [baseline]
    if (not commits or commits[0] != head
            or any(line != child + " " + parent for line, child, parent in zip(history, commits, expected_parents))):
        raise TaskHistoryError("Git history was rewritten or merged. Check the task branch before resuming.")
    ref = "refs/heads/" + branch
    backups = "refs/relay/recovery/" + branch + "/"
    refs = git(root, "for-each-ref", "--contains", commits[-1], "--format=%(refname)").decode().splitlines()
    if [name for name in refs if not name.startswith(backups)] != [ref]:
        raise TaskHistoryError("The worker's commits are shared. Check which version to keep before resuming.")
    if git(root, "ls-files", "--unmerged"):
        raise TaskHistoryError("Resolve the remaining file conflicts in the task checkout before resuming.")
    if allow_worker_commits:
        return None
    if not after_worker:
        raise TaskHistoryError("The task branch changed outside the worker's turn. Check which changes to keep before resuming.")
    log = git(root, "reflog", "show", "-n", str(len(history) + 1), "--format=%H %gs", "HEAD").decode().splitlines()
    if (len(log) != len(commits) + 1 or log[-1].split()[0] != baseline
            or any(not entry.startswith(child + " commit:") for entry, child in zip(log, commits))):
        raise TaskHistoryError("Git history was rewritten or merged. Check the task branch before resuming.")
    backup = backups + head

    # Back up the entire chain and compare-and-swap only the named task ref
    # in one transaction. Never reset files, replace the index or move HEAD
    # through a potentially changed symbolic reference.
    before = candidate(root)
    if before.head != head or _task_head(root, common_dir, branch) != head:
        raise TaskHistoryError("The task changed during recovery. Stop the other writer before resuming.")
    save = "verify" if backup in refs else "create"
    git(root, "update-ref", "--no-deref", "--stdin", "-m", "Relay: retain worker edits for review",
        input=f"{save} {backup} {head}\nupdate {ref} {baseline} {head}\n".encode())
    after = candidate(root)
    if after.head != baseline or after.fingerprint != before.fingerprint or _task_head(root, common_dir, branch) != baseline:
        raise TaskHistoryError("The saved edits changed during recovery. Compare the checkout with the backup in Details before resuming.")
    return {"backup": backup, "worker_head": head, "baseline": baseline, "commits": len(commits),
            "fingerprint": after.fingerprint}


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
    # Reset the real index to HEAD first so stale staged entries from an
    # unwound worker commit cannot leak into write-tree or ensure_clean.
    git(root, "read-tree", "HEAD")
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
