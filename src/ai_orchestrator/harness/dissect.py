"""Collect revision-bound Dissect evidence without spending model quota."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .providers import provider_environment
from .store import encode
from .workspaces import Candidate, assert_unchanged, candidate, git


class DissectError(RuntimeError):
    pass


class DissectTimeout(DissectError):
    def __init__(self, detail: str, seconds: float = 0, retried: bool = False):
        super().__init__(detail)
        self.seconds = seconds
        self.retried = retried


def _parse_ps_time(value: str) -> float:
    text = value.strip()
    if not text:
        return 0.0
    days = 0.0
    if "-" in text:
        day_part, text = text.split("-", 1)
        days = float(day_part)
    parts = [float(p) for p in text.split(":")]
    if len(parts) == 2:
        return days * 86400 + parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return days * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]
    return days * 86400 + parts[0]


def _group_cpu_seconds(pgid: int) -> float | None:
    """Sum cumulative CPU seconds across the Dissect process group."""
    try:
        result = subprocess.run(
            ["ps", "-o", "time=", "-g", str(pgid)],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode != 0:
            return None
        lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
        if not lines:
            return None
        return sum(_parse_ps_time(line) for line in lines)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _dir_activity(root: Path) -> tuple[int, int]:
    total_size = 0
    latest_mtime = 0
    try:
        for entry in root.rglob("*"):
            with contextlib.suppress(OSError):
                st = entry.stat()
                total_size += st.st_size
                if st.st_mtime_ns > latest_mtime:
                    latest_mtime = st.st_mtime_ns
    except OSError:
        pass
    return total_size, latest_mtime


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _base(root: Path, ref: str | None) -> str:
    # Resolve refs before passing them to a tool that accepts revision ranges.
    # An explicit invalid ref must never silently become a full-repo review.
    if ref:
        try:
            commit_ref = git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
            return git(root, "merge-base", commit_ref, "HEAD").decode().strip()
        except Exception as error:
            raise DissectError("Dissect could not resolve the requested review base: " + ref) from error
    for ref in ("@{upstream}", "origin/main", "origin/master", "main", "master", "HEAD"):
        result = subprocess.run(["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
                                cwd=root, capture_output=True, timeout=10)
        if result.returncode == 0:
            return git(root, "merge-base", result.stdout.decode().strip(), "HEAD").decode().strip()
    raise DissectError("Dissect needs a valid Git review base.")


def _index(root: Path) -> str:
    return git(root, "write-tree").decode().strip()


def _installation(root: Path) -> str:
    # Invalidate the evidence when the installed analyser or its rules change.
    entries = []
    for path in sorted([root / "SKILL.md", *root.joinpath("scripts").rglob("*.py"),
                        *root.joinpath("reference").rglob("*"), *root.joinpath("config").rglob("*")]):
        if path.is_file() and "__pycache__" not in path.parts:
            stat = path.stat()
            entries.append([str(path.relative_to(root)), stat.st_size, stat.st_mtime_ns])
    return _digest(encode(entries).encode())


@dataclass(frozen=True)
class ReviewEvidence:
    skill: Path
    path: Path
    fingerprint: str
    index: str
    mode: str
    base: str
    digest: str
    summary: dict
    cached: bool

    @property
    def allowed_paths(self) -> tuple[Path, ...]:
        return (self.path, self.skill / "SKILL.md", self.skill / "reference")

    def verify(self, root: Path) -> None:
        actual = candidate(root)
        if (actual.head != self.summary["head"] or actual.fingerprint != self.fingerprint
                or _index(root) != self.index):
            raise DissectError("The reviewed revision changed; collect new Dissect evidence before accepting the review.")
        try:
            if _digest(self.path.read_bytes()) != self.digest:
                raise DissectError("The Dissect report changed during review.")
        except OSError as error:
            raise DissectError("The Dissect report is no longer available.") from error

    def receipt(self) -> dict:
        return {"skill": "dissect-" + self.mode, "context": str(self.path), "sha256": self.digest,
                "fingerprint": self.fingerprint, "index": self.index, "cached": self.cached,
                **self.summary}

    def prompt(self) -> str:
        # Keep the full machine-generated report available by reference, not
        # duplicated in every model's input. Reviewers load relevant sections.
        return (
            "\n\nDissect review evidence (prepared by Relay, not a model):\n"
            f"Use the installed {self.skill.name} skill: {self.skill / 'SKILL.md'}.\n"
            f"Follow its canonical workflow: {self.skill / 'reference' / 'review-workflow.md'}.\n"
            f"The deterministic context builder has already run for this exact revision. "
            f"Inspect its report at {self.path}; read relevant sections selectively instead of dumping the entire JSON into context. "
            "Do not rerun context construction or repeat broad discovery. "
            "Use behavioural units, contracts and relevant language/framework packs to guide inspection. "
            "Trace relevant callers and consumers, falsify every candidate, verify surviving findings against "
            "the actual code and requirements, and distinguish verified defects from questions and unverified coverage. "
            "Do not interpret scanner matches as confirmed findings or a clean scan as proof of correctness. "
            "Do not execute unapproved command plans, change files, or expand the diff into an unrelated audit. "
            "Read the candidate and supporting evidence before giving a verdict.\n"
            "Evidence index: " + encode(self.summary)
        )


class Dissect:
    def __init__(self, data_dir: Path, skill_dirs: tuple[Path, ...] | None = None, *,
                 stall_seconds: float | None = 180.0, stall_poll_seconds: float = 15.0):
        self.data_dir = data_dir
        self.stall_seconds = stall_seconds
        self.stall_poll_seconds = stall_poll_seconds
        home = Path.home()
        self.skill_dirs = skill_dirs if skill_dirs is not None else (
            home / ".agents" / "skills", home / ".codex" / "skills", home / ".claude" / "skills",
        )

    def skill(self, mode: str) -> Path:
        if mode not in {"diff", "full"}:
            raise DissectError("Unsupported Dissect review scope.")
        name = "dissect-" + mode
        for directory in self.skill_dirs:
            root = (directory / name).resolve()
            if all((root / file).is_file() for file in (
                "SKILL.md", "reference/review-workflow.md", "scripts/build_review_context.py",
            )):
                return root
        raise DissectError(f"Install the {name} skill on this execution host before reviewing. No review was accepted without Dissect.")

    async def collect(self, root: Path, owner: str, intent: str, cancel: asyncio.Event,
                      *, mode: str = "diff", base: str | None = None,
                      on_retry: Callable[[int], None] | None = None) -> ReviewEvidence:
        skill = self.skill(mode)
        root = root.resolve()
        before = candidate(root)
        index = _index(root)
        resolved_base = _base(root, base) if mode == "diff" else ""
        installation = _installation(skill)
        key = _digest(encode([str(root), before.head, before.fingerprint, index, mode,
                              resolved_base, _digest(intent.encode()), str(skill), installation]).encode())
        directory = self.data_dir / "review-evidence" / owner / key
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / "context.json"
        metadata = directory / "metadata.json"
        cached = False
        if path.is_file() and metadata.is_file():
            try:
                raw = path.read_bytes()
                cached = json.loads(metadata.read_text()) == {"key": key, "sha256": _digest(raw)}
                if cached:
                    payload = self._validate(raw, mode, before, resolved_base)
            except (OSError, ValueError, DissectError):
                cached = False
        if not cached:
            await self._build(skill, root, directory, intent, mode, resolved_base, cancel,
                              stall_seconds=self.stall_seconds, stall_poll_seconds=self.stall_poll_seconds)
            raw = path.read_bytes()
            payload = self._validate(raw, mode, before, resolved_base)
            assert_unchanged(root, before)
            if _index(root) != index:
                raise DissectError("The Git index changed during Dissect evidence collection. Review the current revision again.")
            metadata.write_text(encode({"key": key, "sha256": _digest(raw)}))
        assert_unchanged(root, before)
        if _index(root) != index:
            raise DissectError("The Git index changed during Dissect evidence collection. Review the current revision again.")
        if cancel.is_set():
            raise asyncio.CancelledError
        summary = {
            "scope": mode, "base": resolved_base, "head": before.head,
            "changed_files": len(before.files), "context_files": len(payload["scope"].get("files", [])),
            "languages": payload["repository"].get("languages", []),
            "frameworks": payload["repository"].get("frameworks", []),
            "behavioural_units": len(payload["behavioural_units"]),
            "candidates": len(payload["candidates"]),
            "coverage": {name: item["state"] for name, item in payload["coverage"].items()},
            "limitations": len(payload["limitations"]),
            "test_evidence": payload["test_evidence"].get("state"),
        }
        return ReviewEvidence(skill, path, before.fingerprint, index, mode, resolved_base, _digest(raw), summary, cached)

    @staticmethod
    def _validate(raw: bytes, mode: str, before: Candidate, base: str) -> dict:
        try:
            payload = json.loads(raw)
            if (payload["schema_version"] != "1.2" or payload["mode"] != mode
                    or payload["scope"]["head"] != before.head
                    or payload["scope"]["base"] != base):
                raise ValueError("wrong revision or scope")
            for key, kind in (("scope", dict), ("repository", dict), ("behavioural_units", list),
                              ("candidates", list), ("coverage", dict), ("limitations", list),
                              ("test_evidence", dict)):
                if not isinstance(payload[key], kind):
                    raise ValueError(key)
            if any(not isinstance(item, dict) or "state" not in item for item in payload["coverage"].values()):
                raise ValueError("invalid coverage")
        except (ValueError, KeyError, TypeError) as error:
            raise DissectError("Dissect produced invalid or stale review evidence.") from error
        return payload

    @staticmethod
    async def _build(skill: Path, root: Path, directory: Path, intent: str,
                     mode: str, base: str, cancel: asyncio.Event, *,
                     stall_seconds: float | None = 180.0, stall_poll_seconds: float = 15.0) -> None:
        if cancel.is_set():
            raise asyncio.CancelledError
        # The core context builder already performs the deterministic scans.
        # Avoid the shell wrappers' duplicate scan and command-plan enumeration.
        # No approval digests, API keys or executable repository commands are
        # forwarded. Dissect's dynamic checks retain their approval boundaries.
        with tempfile.TemporaryDirectory(prefix="relay-dissect-", dir=directory) as tmp:
            private = Path(tmp)
            intent_file = private / "intent.txt"
            intent_file.write_text(intent, encoding="utf-8")
            output = private / "context.json"
            args = [sys.executable, str(skill / "scripts" / "build_review_context.py"),
                    "--root", str(root), "--mode", mode, "--base", base,
                    "--intent-file", str(intent_file), "--output", str(output)]
            # The supervisor monitors its immediate caller and stops its own
            # worker group when that caller exits, including cancellation.
            wrapper = "import os,subprocess,sys; sys.exit(subprocess.call(sys.argv[1:]+['--caller-pid',str(os.getpid())]))"
            env = provider_environment()
            env.update(GIT_OPTIONAL_LOCKS="0", GIT_PAGER="cat", GIT_CONFIG_COUNT="4",
                       GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false",
                       GIT_CONFIG_KEY_1="core.hooksPath", GIT_CONFIG_VALUE_1=os.devnull,
                       GIT_CONFIG_KEY_2="diff.external", GIT_CONFIG_VALUE_2="",
                       GIT_CONFIG_KEY_3="core.quotePath", GIT_CONFIG_VALUE_3="false")
            # No project-local Python modules are imported as tools.
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-c", wrapper, *args, cwd=skill, env=env,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE, start_new_session=True,
            )
            wait = asyncio.create_task(process.communicate())
            cancelled = asyncio.create_task(cancel.wait())
            # No wall-clock cap: a large change runs as long as it is making CPU
            # or output progress. Only a genuinely stalled process group times out.
            last_progress = time.monotonic()
            last_cpu = await asyncio.to_thread(_group_cpu_seconds, process.pid)
            last_io = _dir_activity(private)
            try:
                while True:
                    poll = stall_poll_seconds if stall_seconds and stall_seconds > 0 else None
                    done, _ = await asyncio.wait([wait, cancelled], timeout=poll, return_when=asyncio.FIRST_COMPLETED)
                    if cancelled in done:
                        raise asyncio.CancelledError
                    if wait in done:
                        break
                    if stall_seconds and stall_seconds > 0:
                        cpu = await asyncio.to_thread(_group_cpu_seconds, process.pid)
                        io_state = _dir_activity(private)
                        if (cpu is not None and (last_cpu is None or cpu > last_cpu + 0.05)) or io_state != last_io:
                            last_progress = time.monotonic()
                            if cpu is not None:
                                last_cpu = cpu
                            last_io = io_state
                        elif time.monotonic() - last_progress >= stall_seconds:
                            raise DissectTimeout(
                                f"Dissect stalled with no CPU or output progress for {int(stall_seconds)} seconds.",
                                stall_seconds,
                                False,
                            )
                _, stderr = wait.result()
                if process.returncode or not output.is_file():
                    detail = stderr.decode(errors="replace").strip().splitlines()
                    reason = detail[-1][:1000] if detail else "No valid report was produced."
                    message = f"Dissect context collection failed (exit {process.returncode}): {reason}"
                    deadline = next(
                        (match for line in reversed(detail)
                         if (match := re.search(r"review context construction exceeded (\d+(?:\.\d+)?) seconds", line))),
                        None,
                    )
                    if process.returncode == 124 and deadline:
                        raise DissectTimeout(message, float(deadline[1]), False)
                    raise DissectError(message)
                output.replace(directory / "context.json")
            finally:
                cancelled.cancel()
                if process.returncode is None:
                    from .providers import _stop_group
                    with contextlib.suppress(Exception):
                        await asyncio.shield(_stop_group(process))
                await asyncio.gather(wait, cancelled, return_exceptions=True)
