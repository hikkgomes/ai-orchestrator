"""Behavioural checks for durable delegation, evidence and Git ownership."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from ai_orchestrator.harness.controller import BusyProject, Controller, ControllerError
from ai_orchestrator.harness.config import ConfigError, authorised_check, discover_checks, load_config
from ai_orchestrator.harness.providers import ProviderBlocked, ProviderCancelled, ProviderResult
from ai_orchestrator.harness.workspaces import git


def run(awaitable):
    return asyncio.run(awaitable)


@pytest.fixture
def repository(tmp_path):
    repo = tmp_path / "project"
    repo.mkdir()
    for args in (("init", "-b", "main"), ("config", "user.name", "Harness Test"), ("config", "user.email", "harness@example.invalid")):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("Fixture project.\n")
    git(repo, "add", "--", "README.md")
    git(repo, "commit", "-m", "initial")
    return repo


def config(tmp_path, *, repairs=0, checks=None, extra=""):
    path = tmp_path / "config.toml"
    text = f"[policy]\nmax_repairs = {repairs}\n[validation]\ndiscover = false\n"
    if checks is not None:
        for check in checks:
            values = check if isinstance(check, dict) else {"argv": check}
            text += "\n[[validation.checks]]\n" + "\n".join(key + " = " + json.dumps(value) for key, value in values.items()) + "\n"
    path.write_text(text + extra)
    return path


class Worker:
    def __init__(self, *, reviewer=None, implementer=None, coordinator=None):
        self.calls = []
        self.review = reviewer
        self.implement = implementer
        self.coordinate = coordinator
        self.implementations = 0

    async def __call__(self, spec, request, **kwargs):
        self.calls.append((spec, request))
        if request.role == "implementer":
            self.implementations += 1
            if self.implement:
                result = await self.implement(spec, request, kwargs, self.implementations)
                if result is not None:
                    return result
            else:
                (request.cwd / f"change-{self.implementations}.txt").write_text(f"increment {self.implementations}\n")
            data = {"status": "complete", "summary": "Implemented the increment.", "issues": []}
        elif request.role == "reviewer":
            if self.review:
                result = await self.review(spec, request, kwargs)
                if result is not None:
                    return result
            from ai_orchestrator.harness.workspaces import candidate
            data = {"verdict": "approved", "summary": "Reviewed the complete change.", "findings": [], "reviewed_files": list(candidate(request.cwd).files), "limitations": []}
        else:
            if self.coordinate:
                return await self.coordinate(spec, request, kwargs)
            if request.schema and "message" in request.schema.get("properties", {}):
                data = {"message": "The unresolved issue needs a decision.", "action": "ask_user", "implementer": None, "planner": None, "reviewers": [], "models": []}
            else:
                data = {"reply": "Here is the answer.", "action": "none", "goal": "", "task_id": "", "units": []} if request.schema else None
        return ProviderResult(spec.provider, spec.model or "test-model", request.session_id or f"session-{request.role}", json.dumps(data) if data else "The changes are ready in their branch.", data, 0)


async def setup(tmp_path, repo, runner, **kwargs):
    controller = Controller(tmp_path / "data", config(tmp_path, **kwargs), runner=runner)
    await controller.start()
    # Existing controller tests deliberately exercise this provider pair. Routing
    # defaults and changing preferences are covered separately.
    controller.update_routing({"preferences": {"implementer": "codex", "reviewers": ["claude"]}}, controller.routing_knowledge()["revision"])
    project = controller.register_project(str(repo))
    return controller, project


def test_real_commits_checks_reviews_and_explicit_integration(tmp_path, repository):
    async def scenario():
        worker = Worker()
        check = [sys.executable, "-c", "from pathlib import Path; assert Path('README.md').exists()"]
        controller, project = await setup(tmp_path, repository, worker, checks=[check])
        original = git(repository, "rev-parse", "HEAD").decode().strip()
        try:
            task = await controller.start_task(project["id"], "Deliver both increments", units=[{"title": "First increment", "instructions": "Add first file"}, {"title": "Second increment", "instructions": "Add second file"}], request_id="implementation")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready", result["error"]
            assert git(repository, "rev-parse", "HEAD").decode().strip() == original
            assert len(git(Path(result["worktree"]), "rev-list", original + "..HEAD").splitlines()) == 2
            assert len([r for r in result["receipts"] if r["kind"] == "review" and r["status"] == "approved"]) == 2
            checks = [r for r in result["receipts"] if r["kind"] == "validation"]
            assert len(checks) == 2 and all(r["status"] == "passed" and r["details"]["exit_code"] == 0 for r in checks)
            for unit in result["units"]:
                assert git(Path(result["worktree"]), "rev-parse", unit["commit"] + "^{tree}").decode().strip() == unit["fingerprint"]
            assert (await controller.integrate_task(task["id"]))["status"] == "integrated"
            assert (repository / "change-1.txt").is_file() and (repository / "change-2.txt").is_file()
            assert git(repository, "rev-parse", "HEAD").decode().strip() == result["units"][-1]["commit"]
        finally:
            await controller.close()
    run(scenario())


def test_missing_required_reviewer_is_blocked_and_preserves_session(tmp_path, repository):
    async def rejected(spec, request, kwargs):
        raise ProviderBlocked("Claude needs sign-in", provider="claude", session_id="claude-exact-session")
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(reviewer=rejected))
        try:
            task = await controller.start_task(project["id"], "Implement the change")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "blocked"
            assert result["sessions"]["reviewer:claude"] == "claude-exact-session"
            assert not [r for r in result["receipts"] if r["kind"] == "commit"]
            assert [r for r in result["receipts"] if r["kind"] == "review" and r["status"] == "blocked"]
            assert (Path(result["worktree"]) / "change-1.txt").exists()
        finally:
            await controller.close()
    run(scenario())


def test_denied_tool_never_counts_as_completed_review(tmp_path, repository):
    async def denied(spec, request, kwargs):
        return ProviderResult("claude", "test", "review-session", "Approved", {"verdict": "approved", "summary": "Approved", "findings": [], "reviewed_files": [], "limitations": []}, 0, ["Read(required_file)"])
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(reviewer=denied))
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "waiting_for_approval"
            assert result["pending_action"]["denied_tools"] == ["Read(required_file)"]
            assert "Read(required_file)" in result["error"]
            assert not [r for r in result["receipts"] if r["kind"] == "commit"]
        finally:
            await controller.close()
    run(scenario())


def test_changed_candidate_invalidates_review(tmp_path, repository):
    async def mutating_review(spec, request, kwargs):
        (request.cwd / "change-1.txt").write_text("Unreviewed mutation\n")
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(reviewer=mutating_review))
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "blocked"
            assert any(e["type"] == "evidence.invalidated" for e in controller.events(task_id=task["id"]))
            assert not [r for r in result["receipts"] if r["kind"] == "commit"]
        finally:
            await controller.close()
    run(scenario())


def test_failed_checks_prevent_review(tmp_path, repository):
    async def scenario():
        runner = Worker()
        controller, project = await setup(tmp_path, repository, runner, checks=[[sys.executable, "-c", "raise SystemExit(7)"]])
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "blocked"
            assert not any(request.role == "reviewer" for _, request in runner.calls)
            assert any(r["kind"] == "validation" and r["details"]["exit_code"] == 7 for r in result["receipts"])
        finally:
            await controller.close()
    run(scenario())


def test_discovery_retry_rechecks_saved_candidate_and_requires_full_snapshot(tmp_path, repository):
    (repository / "Makefile").write_text("check:\n\t@exit 1\n")
    async def scenario():
        worker = Worker()
        controller, project = await setup(tmp_path, repository, worker)
        controller.config_path.write_text("[policy]\nmax_repairs=0\n[validation]\ndiscover=true\n")
        try:
            units = [{"title": "Core"}, {"title": "Platform", "files": ["platform/","change-2.txt"]},
                     {"title": "Docs", "checks": []}]
            task = await controller.start_task(project["id"], "Implement all", units=units)
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "blocked" and worker.implementations == 1
            failed = saved["receipts"][-1]
            assert failed["kind"] == "validation" and failed["status"] == "failed"

            profile = tmp_path / "host.toml"
            command = [sys.executable, "-c", "from pathlib import Path; assert Path('change-2.txt').exists()"]
            profile.write_text(f'directory={json.dumps(str(tmp_path))}\nargv={json.dumps(command)}\n')
            runner = [sys.executable, "-m", "ai_orchestrator.harness.snapshot_check", str(profile)]
            focus = [sys.executable, "-c", "from pathlib import Path; assert Path('change-1.txt').exists()"]
            (controller.data_dir / "validation.toml").write_text(
                f'[[routes]]\nproject={json.dumps(project["path"])}\nargv=["make","check"]\n'
                f'environment="test-host"\nbefore_scope="platform"\nfocused_argv={json.dumps(focus)}\n'
                f'runner={json.dumps(runner)}\n')
            await controller.resume_task(task["id"])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["receipts"][-1]
            assert worker.implementations == 3
            checks = [r for r in saved["receipts"] if r["kind"] == "validation" and r["status"] == "passed"]
            assert [r["details"]["environment"] for r in checks] == ["local", "test-host", "test-host"]
            assert checks[0]["fingerprint"] == failed["fingerprint"] and checks[0]["details"]["argv"] == focus
            assert all("Relay verified tree " + r["fingerprint"] in r["details"]["stdout"] for r in checks[1:])
            assert len([r for r in saved["receipts"] if r["kind"] == "review"]) == 3
            assert (await controller.integrate_task(task["id"]))["status"] == "integrated"
        finally:
            await controller.close()
    run(scenario())


def test_check_routes_preserve_owner_commands_and_fail_closed(tmp_path, repository):
    from ai_orchestrator.harness.validation import routes, route_checks, runner_for
    config = load_config(None)
    (repository / "Cargo.toml").write_text("[workspace]\n")
    original = discover_checks(repository, config)[0]
    profile = (f'[[routes]]\nproject={json.dumps(str(repository))}\nargv=["cargo","check"]\n'
               'environment="linux"\nbefore_scope="platform"\nfocused_argv=["cargo","check","-p","core"]\n'
               'runner=["/usr/bin/false"]\n')
    (repository / "validation.toml").write_text(profile)
    assert not routes(tmp_path, str(repository))
    (tmp_path / "validation.toml").write_text(profile)
    assert not routes(tmp_path, str(tmp_path))
    approved = routes(tmp_path, str(repository))
    config["validation"]["checks"] = [original.copy()]
    unit = {"status": "pending", "files": [], "checks": [original.copy()]}
    task = {"units": [unit], "unit_index": 0, "config": config}
    assert not route_checks(task, approved) and unit["checks"] == [original]
    config["validation"]["checks"] = []
    assert route_checks(task, approved) == [0]
    selected = unit["checks"][0]
    assert selected["environment"] == "linux" and selected["argv"] == original["argv"]
    assert runner_for(selected, approved) == ["/usr/bin/false"]
    with pytest.raises(ConfigError):
        runner_for(selected, {})
    with pytest.raises(ConfigError):
        runner_for(dict(selected, argv=["other"]), approved)


def test_host_refuses_wrong_candidate_or_changed_launcher(tmp_path, repository):
    from ai_orchestrator.harness.snapshot_check import run as validate
    from ai_orchestrator.harness.validation import snapshot
    (repository / "extra").write_text("ignored working copy")
    tree = git(repository, "rev-parse", "HEAD^{tree}").decode().strip()
    marker = tmp_path / "called"
    profile = {"directory": str(tmp_path), "argv": [sys.executable, "-c",
               f"from pathlib import Path; assert not Path('extra').exists(); Path({str(marker)!r}).touch()"]}
    with snapshot(repository, tree) as stream, pytest.raises(ConfigError, match="differs"):
        validate(profile, "0" * 40, stream)
    with snapshot(repository, tree) as stream, pytest.raises(ConfigError, match="launcher changed"):
        validate(dict(profile, pins={"README.md": "0"*40}), tree, stream)
    assert not marker.exists()
    with snapshot(repository, tree) as stream:
        assert validate(profile, tree, stream) == 0
    assert marker.exists()
    assert not list(tmp_path.glob("relay-check-*"))


def test_host_route_promotes_only_an_exact_check_and_requires_a_receipt(tmp_path, repository):
    async def scenario():
        worker = Worker()
        controller, project = await setup(tmp_path, repository, worker)
        try:
            (controller.data_dir / "validation.toml").write_text(
                f'[[routes]]\nproject={json.dumps(project["path"])}\nargv=["cargo","clippy"]\n'
                'environment="linux"\nrunner=["/usr/bin/true"]\n')
            checks = [{"argv": ["cargo", "clippy"], "timeout_seconds": 19}, {"argv": ["cargo", "test"]}]
            task = await controller.start_task(project["id"], "Review the change", units=[{"title":"Code", "checks":checks}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "blocked"
            unit = saved["units"][0]
            assert [c["argv"] for c in unit["worker_checks"]] == [["cargo", "test"]]
            assert unit["checks"][0]["timeout_seconds"] == 19
            result = next(r["details"] for r in saved["receipts"] if r["kind"] == "validation")
            assert result["process_exit_code"] == 0 and result["exit_code"] != 0
            assert "did not confirm" in result["output_assertions"][0]
            assert not any(req.role == "reviewer" for _, req in worker.calls)
        finally:
            await controller.close()
    run(scenario())


def test_unchanged_failed_check_consults_on_second_failure_despite_timestamps(tmp_path, repository):
    async def same_edit(spec, request, kwargs, count):
        (request.cwd / "change").write_text("same candidate")
    async def scenario():
        worker = Worker(implementer=same_edit)
        controller, project = await setup(tmp_path, repository, worker, repairs=5,
                                          checks=[[sys.executable, "-c", "raise SystemExit(2)"]])
        try:
            task = await controller.start_task(project["id"], "Make change")
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "blocked"
            assert [req.role for _, req in worker.calls] == ["implementer", "implementer", "coordinator"]
        finally:
            await controller.close()
    run(scenario())


def test_validation_mutation_does_not_get_accepted(tmp_path, repository):
    async def scenario():
        runner = Worker()
        controller, project = await setup(tmp_path, repository, runner, checks=[[sys.executable, "-c", "from pathlib import Path; Path('surprise.txt').write_text('mutation')"]])
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "blocked"
            assert not any(request.role == "reviewer" for _, request in runner.calls)
        finally:
            await controller.close()
    run(scenario())


def test_idempotent_request_and_parallel_repository_worktrees(tmp_path, repository):
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker())
        try:
            first = await controller.start_task(project["id"], "One change", request_id="same")
            duplicate = await controller.start_task(project["id"], "One change", request_id="same")
            assert first["id"] == duplicate["id"]
            second = await controller.start_task(project["id"], "Another change", request_id="other")
            assert second["id"] != first["id"]
            await controller.wait_idle()
            done_first = controller.task(first["id"])
            done_second = controller.task(second["id"])
            assert done_first["status"] == "ready"
            assert done_second["status"] == "ready"
            assert done_first["worktree"] != done_second["worktree"]
            assert len(controller.tasks()) == 2
        finally:
            await controller.close()
    run(scenario())


def test_resume_after_restart_uses_exact_sessions(tmp_path, repository):
    async def blocked(spec, request, kwargs):
        raise ProviderBlocked("Temporary quota limit", session_id="same-review-session")
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(reviewer=blocked))
        task = await controller.start_task(project["id"], "Preserve the task")
        await controller.wait_idle()
        assert controller.task(task["id"])["status"] == "waiting_for_quota"
        assert controller.task(task["id"])["pending_action"]["retry_at"]
        worktree = controller.task(task["id"])["worktree"]
        await controller.close()
        second = Worker()
        restored = Controller(tmp_path / "data", tmp_path / "config.toml", runner=second)
        await restored.start()
        try:
            await restored.resume_task(task["id"])
            await restored.wait_idle()
            assert restored.task(task["id"])["status"] == "ready"
            assert restored.task(task["id"])["worktree"] == worktree
            assert not any(request.role == "implementer" for _, request in second.calls)
            assert restored.task(task["id"])["sessions"]["implementer:codex"] == "session-implementer"
            assert restored.task(task["id"])["units"][0]["attempts"] == 1
            assert next(request for _, request in second.calls if request.role == "reviewer").session_id == "same-review-session"
        finally:
            await restored.close()
    run(scenario())


def test_small_increment_still_has_one_independent_review(tmp_path, repository):
    async def scenario():
        runner = Worker()
        controller, project = await setup(tmp_path, repository, runner)
        try:
            task = await controller.start_task(project["id"], "Small copy edit", units=[{"title": "Fix copy", "complexity": "simple"}])
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "ready"
            assert [request.role for _, request in runner.calls] == ["implementer", "reviewer"]
        finally:
            await controller.close()
    run(scenario())


def test_dirty_source_is_the_starting_point_and_delivery_preserves_staging(tmp_path, repository):
    (repository / "README.md").write_text("Staged owner change.\n")
    git(repository, "add", "README.md")
    (repository / "README.md").write_text("Staged owner change.\nUnstaged owner change.\n")
    (repository / "user-work.txt").write_text("Existing uncommitted work")
    before_index = git(repository, "write-tree")
    before_head = git(repository, "rev-parse", "HEAD")

    async def implement(spec, request, kwargs, count):
        assert (request.cwd / "README.md").read_text() == "Staged owner change.\nUnstaged owner change.\n"
        assert (request.cwd / "user-work.txt").read_text() == "Existing uncommitted work"
        (request.cwd / "README.md").write_text("Staged owner change.\nUnstaged owner change corrected.\n")
        (request.cwd / "new.txt").write_text("New implementation")

    async def scenario():
        runner = Worker(implementer=implement)
        controller, project = await setup(tmp_path, repository, runner)
        try:
            task = await controller.start_task(project["id"], "Finish the owner's existing README changes", _delivery="apply")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "integrated", result["error"]
            assert git(repository, "rev-parse", "HEAD") == before_head
            assert git(repository, "write-tree") == before_index
            assert (repository / "README.md").read_text() == "Staged owner change.\nUnstaged owner change corrected.\n"
            assert (repository / "user-work.txt").read_text() == "Existing uncommitted work"
            assert (repository / "new.txt").read_text() == "New implementation"
            assert result["base_head"] != before_head.decode().strip()
            receipt = result["receipts"][-1]
            assert receipt["kind"] == "integration" and receipt["details"]["mode"] == "working-tree"
        finally:
            await controller.close()
    run(scenario())


def test_cancel_stops_runner_and_retains_worktree(tmp_path, repository):
    entered = asyncio.Event()
    async def wait_for_cancel(spec, request, kwargs, call):
        (request.cwd / "in-progress.txt").write_text("Preserved")
        entered.set()
        await kwargs["cancel_event"].wait()
        raise ProviderCancelled("Stopped by user", session_id="cancelled-session")
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(implementer=wait_for_cancel))
        try:
            task = await controller.start_task(project["id"], "Long task")
            await asyncio.wait_for(entered.wait(), 5)
            result = await controller.cancel_task(task["id"])
            assert result["status"] == "cancelled"
            assert (Path(result["worktree"]) / "in-progress.txt").exists()
            assert result["sessions"]["implementer:codex"] == "cancelled-session"
        finally:
            await controller.close()
    run(scenario())


def test_integration_reconciles_changed_source_and_reverifies(tmp_path, repository):
    async def scenario():
        check = [sys.executable, "-c", "from pathlib import Path; assert Path('README.md').exists()"]
        controller, project = await setup(tmp_path, repository, Worker(), checks=[check])
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            (repository / "other.txt").write_text("Other work")
            git(repository, "add", "--", "other.txt")
            git(repository, "commit", "-m", "Independent source change")
            independent = git(repository, "rev-parse", "HEAD")
            result = await controller.integrate_task(task["id"])
            assert result["status"] == "integrated"
            assert (repository / "change-1.txt").read_text() == "increment 1\n"
            assert (repository / "other.txt").read_text() == "Other work"
            assert git(repository, "rev-parse", "HEAD^") == independent
            assert any(r["kind"] == "integration-validation" and r["status"] == "passed" for r in result["receipts"])
            assert any(r["kind"] == "integration-review" and r["status"] == "approved" for r in result["receipts"])
        finally:
            await controller.close()
    run(scenario())


@pytest.mark.parametrize("resolvable", [True, False])
def test_overlapping_changes_are_resolved_in_isolation_or_preserved(tmp_path, repository, resolvable):
    async def implement(spec, request, kwargs, count):
        if count == 1:
            (request.cwd / "README.md").write_text("Worker version.\n")
            return
        assert "Resolve this Git merge conflict" in request.prompt
        assert "Worker version." in (request.cwd / "README.md").read_text()
        assert "Independent owner version." in (request.cwd / "README.md").read_text()
        if resolvable:
            (request.cwd / "README.md").write_text("Independent owner version.\nWorker version.\n")
        else:
            data = {"status": "blocked", "summary": "The two outcomes conflict; a product decision is needed.", "issues": ["Decision needed"]}
            return ProviderResult(spec.provider, "test", "reconcile-session", json.dumps(data), data, 0)

    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(implementer=implement))
        try:
            task = await controller.start_task(project["id"], "Change README")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready"
            (repository / "README.md").write_text("Independent owner version.\n")
            before = git(repository, "write-tree")
            if resolvable:
                delivered = await controller.integrate_task(task["id"])
                assert delivered["status"] == "integrated"
                assert (repository / "README.md").read_text() == "Independent owner version.\nWorker version.\n"
                assert any(row["kind"] == "integration-review" and row["status"] == "approved" for row in delivered["receipts"])
            else:
                with pytest.raises(ControllerError, match="merge conflict needs resolution"):
                    await controller.integrate_task(task["id"])
                assert (repository / "README.md").read_text() == "Independent owner version.\n"
                assert controller.task(task["id"])["status"] == "ready"
            assert (Path(result["worktree"]) / "README.md").read_text() == "Worker version.\n"
            assert git(repository, "write-tree") == before
        finally:
            await controller.close()
    run(scenario())


@pytest.mark.parametrize("commits", [1, 2])
def test_worker_commits_are_saved_and_reviewed_before_delivery(tmp_path, repository, commits):
    observed = {}

    async def implement(spec, request, kwargs, count):
        root = request.cwd
        assert "Relay owns Git history" in request.prompt
        if count == 1:
            (root / "first").write_text("first")
            return
        assert request.session_id == "session-implementer"
        observed["baseline"] = git(root, "rev-parse", "HEAD")
        for i in range(commits):
            (root / "worker").write_text(f"change {i}")
            git(root, "add", "worker")
            git(root, "commit", "-m", "Unreviewed worker commit")
        observed["tip"] = git(root, "rev-parse", "HEAD")
        (root / "README.md").write_text("staged edit")
        git(root, "add", "README.md")
        observed["index"] = git(root, "write-tree")
        (root / "README.md").write_text("final edit")
        (root / "extra").write_text("additional work")

    async def review(spec, request, kwargs):
        if "tip" in observed:
            assert git(request.cwd, "rev-parse", "HEAD") == observed["baseline"]
            assert git(request.cwd, "write-tree") == observed["index"]
            assert "worker" in request.prompt and "extra" in request.prompt
            assert (request.cwd / "README.md").read_text() == "final edit"

    async def scenario():
        runner = Worker(implementer=implement, reviewer=review)
        check = [sys.executable, "-c", "from pathlib import Path; assert Path('first').exists()"]
        controller, project = await setup(tmp_path, repository, runner, checks=[check])
        try:
            units = [{"title": name, "instructions": name} for name in ("First", "Second")]
            task = await controller.start_task(project["id"], "Implement both", units=units, _delivery="apply")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "integrated", result["error"]
            assert runner.implementations == 2
            assert not any(e["type"] == "task.status" and e["data"]["status"] == "blocked"
                           for e in controller.events(task_id=task["id"]))
            unit = result["units"][1]
            rows = [r for r in result["receipts"] if r["unit_index"] == 1]
            proofs = [r for r in rows if r["kind"] in {"history", "validation", "review", "commit"}]
            assert [(r["kind"], r["status"]) for r in proofs] == [
                ("history", "recovered"), ("validation", "passed"), ("review", "approved"), ("commit", "completed")]
            assert all(r["fingerprint"] == unit["fingerprint"] for r in proofs)
            saved = proofs[0]["details"]
            assert saved["commits"] == commits
            assert git(repository, "rev-parse", saved["backup"]) == observed["tip"]
            assert git(repository, "rev-parse", "HEAD^") == observed["baseline"]
            assert git(repository, "rev-parse", "HEAD") != observed["tip"]
            assert (repository / "worker").read_text() == f"change {commits - 1}"
            assert (repository / "extra").read_text() == "additional work"
            assert (repository / "README.md").read_text() == "final edit"
        finally:
            await controller.close()
    run(scenario())


def test_worker_commit_recovery_keeps_failed_review_blocking_and_exact_session(tmp_path, repository):
    async def implement(spec, request, kwargs, count):
        (request.cwd / "change").write_text("preserved")
        git(request.cwd, "add", "change")
        git(request.cwd, "commit", "-m", "worker")

    async def review(spec, request, kwargs):
        if not request.session_id:
            raise ProviderBlocked("Review unavailable", provider="claude", session_id="original-review")
        assert request.session_id == "original-review"

    async def scenario():
        runner = Worker(implementer=implement, reviewer=review)
        controller, project = await setup(tmp_path, repository, runner)
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "blocked" and "Review unavailable" in saved["error"]
            assert not any(row["kind"] == "commit" for row in saved["receipts"])
            root = Path(saved["worktree"])
            assert git(root, "rev-parse", "HEAD") == git(repository, "rev-parse", "HEAD")
            assert (root / "change").read_text() == "preserved"
            await controller.resume_task(task["id"])
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "ready"
            assert runner.implementations == 1
        finally:
            await controller.close()
    run(scenario())


@pytest.mark.parametrize("action", ["shared", "switched", "detached", "amended"])
def test_worker_cannot_create_unreviewed_history(tmp_path, repository, action):
    async def rogue_commit(spec, request, kwargs, count):
        if action == "switched":
            git(request.cwd, "switch", "-c", "other")
        elif action == "detached":
            git(request.cwd, "switch", "--detach")
        (request.cwd / "unreviewed.txt").write_text("Unreviewed")
        git(request.cwd, "add", "--", "unreviewed.txt")
        git(request.cwd, "commit", *(["--amend"] if action == "amended" else []), "-m", "Worker bypassed controller")
        if action == "shared":
            git(request.cwd, "branch", "someone-else")
    async def status_unavailable(spec, request, kwargs):
        from ai_orchestrator.harness.providers import ProviderError
        assert request.role == "status"
        assert '"kind":"history"' in request.prompt or '"kind": "history"' in request.prompt
        raise ProviderError("Provider unavailable")

    async def scenario():
        runner = Worker(implementer=rogue_commit, coordinator=status_unavailable)
        controller, project = await setup(tmp_path, repository, runner)
        try:
            chat = controller.create_conversation(project["id"])
            task = await controller.start_task(project["id"], "Implement change", conversation_id=chat["id"])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "blocked"
            assert saved["pending_action"]["kind"] == "history"
            assert not any(r["kind"] == "commit" for r in saved["receipts"])
            root = Path(saved["worktree"])
            tip = git(root, "rev-parse", "HEAD")
            assert tip != git(repository, "rev-parse", "HEAD")
            assert git(root, "show", "HEAD:unreviewed.txt") == b"Unreviewed"
            assert not git(root, "for-each-ref", "refs/relay/recovery")
            messages = controller.conversation(chat["id"])["messages"]
            assert len(messages) == 1 and messages[0]["content"] == "Paused. " + saved["error"]
            await controller.send_message(chat["id"], "Why did you stop though?", "why")
            await controller.wait_idle()
            assert controller.conversation(chat["id"])["messages"][-1]["content"] == messages[0]["content"]
            await controller.resume_task(task["id"])
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "blocked"
            assert git(root, "rev-parse", "HEAD") == tip
            assert [request.role for _, request in runner.calls] == ["implementer", "status"]
        finally:
            await controller.close()
    run(scenario())


def test_recovery_rechecks_identical_tree_after_worker_correction(tmp_path, repository):
    async def implement(spec, request, kwargs, count):
        (request.cwd / "change").write_text("unchanged")
        if count == 2:
            git(request.cwd, "add", "change")
            git(request.cwd, "commit", "-m", "worker retry")

    async def review(spec, request, kwargs):
        if not request.session_id:
            data = {"verdict": "changes_requested", "summary": "Check the change again.",
                    "findings": ["Recheck the file"], "reviewed_files": ["change"], "limitations": []}
            return ProviderResult(spec.provider, "test", "review", json.dumps(data), data, 0)
        assert "including staged changes" in request.prompt

    async def scenario():
        runner = Worker(implementer=implement, reviewer=review)
        controller, project = await setup(tmp_path, repository, runner, repairs=1,
                                          checks=[[sys.executable, "-c", "pass"]])
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            rows = [r for r in saved["receipts"] if r["kind"] in {"validation", "review", "history"}]
            assert [r["status"] for r in rows] == ["passed", "changes_requested", "recovered", "passed", "approved"]
            assert len({r["fingerprint"] for r in rows}) == 1
        finally:
            await controller.close()
    run(scenario())


def test_interrupted_worker_commit_and_later_reset_do_not_create_a_second_pause(tmp_path, repository):
    async def implement(spec, request, kwargs, count):
        root = request.cwd
        if count == 1:
            (root / "edit").write_text("keep this")
            git(root, "add", "edit")
            git(root, "commit", "-m", "worker")
            raise ProviderBlocked("Temporary quota limit", provider=spec.provider, session_id="original")
        assert request.session_id == "original" and "Do not stage, commit, reset" in request.prompt
        assert git(root, "rev-parse", "HEAD") == git(repository, "rev-parse", "HEAD")
        git(root, "reset", "--mixed", "HEAD")
        assert (root / "edit").read_text() == "keep this"

    async def scenario():
        runner = Worker(implementer=implement)
        controller, project = await setup(tmp_path, repository, runner)
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "waiting_for_quota", saved["error"]
            assert not any(row["kind"] == "commit" for row in saved["receipts"])
            await controller.resume_task(task["id"])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert [r["status"] for r in saved["receipts"] if r["kind"] == "history"] == ["recovered"]
            assert git(Path(saved["worktree"]), "show", "HEAD:edit") == b"keep this"
        finally:
            await controller.close()
    run(scenario())


def test_history_recovery_never_overwrites_a_concurrent_commit(tmp_path, repository, monkeypatch):
    from ai_orchestrator.harness import workspaces
    root = tmp_path / "task"
    task = workspaces.create_worktree(repository, root, "1234567890abcdef")
    common = workspaces.resolve_project(repository)["common_dir"]
    git(root, "commit", "--allow-empty", "-m", "worker")

    def race(checkout, *args, **kwargs):
        if args[0] == "update-ref":
            git(checkout, "commit", "--allow-empty", "-m", "independent")
        return git(checkout, *args, **kwargs)

    monkeypatch.setattr(workspaces, "git", race)
    with pytest.raises(workspaces.WorkspaceError):
        workspaces.check_task_history(root, common, task["branch"], task["base_head"], after_worker=True)
    assert git(root, "log", "-1", "--format=%s").strip() == b"independent"
    assert not git(root, "for-each-ref", "refs/relay/recovery")


def test_conversation_idempotency_and_session_persistence(tmp_path, repository):
    async def scenario():
        worker = Worker()
        controller, project = await setup(tmp_path, repository, worker)
        conversation = controller.create_conversation(project["id"])
        first = await controller.send_message(conversation["id"], "Explain the project", "message-1")
        duplicate = await controller.send_message(conversation["id"], "Explain the project", "message-1")
        assert first["message_id"] == duplicate["message_id"]
        await controller.wait_idle()
        assert len(worker.calls) == 1
        assert controller.conversation(conversation["id"])["session_id"] == "session-coordinator"
        await controller.close()
        restored = Controller(tmp_path / "data", tmp_path / "config.toml", runner=worker)
        await restored.start()
        try:
            await restored.send_message(conversation["id"], "Continue that explanation", "message-2")
            await restored.wait_idle()
            assert worker.calls[-1][1].session_id == "session-coordinator"
            assert len(restored.conversation(conversation["id"])["messages"]) == 4
        finally:
            await restored.close()
    run(scenario())


def test_reused_request_id_with_different_payload_is_rejected(tmp_path, repository):
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker())
        try:
            await controller.start_task(project["id"], "Original request", request_id="one")
            with pytest.raises(ControllerError, match="different task"):
                await controller.start_task(project["id"], "Different request", request_id="one")
            conversation = controller.create_conversation(project["id"])
            await controller.send_message(conversation["id"], "Original message", "one")
            with pytest.raises(ControllerError, match="different message"):
                await controller.send_message(conversation["id"], "Different message", "one")
            await controller.wait_idle()
        finally:
            await controller.close()
    run(scenario())


def test_partial_review_scope_cannot_be_approved(tmp_path, repository):
    async def partial(spec, request, kwargs):
        return ProviderResult("claude", "test", "review-session", "Approved", {"verdict": "approved", "summary": "Read only README", "findings": [], "reviewed_files": ["README.md"], "limitations": []}, 0)
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(reviewer=partial))
        try:
            task = await controller.start_task(project["id"], "Implement the change")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "blocked"
            assert "change-1.txt" in result["error"]
            assert not [r for r in result["receipts"] if r["kind"] == "commit"]
        finally:
            await controller.close()
    run(scenario())


@pytest.mark.parametrize("field,blocker", [
    ("findings", "The required empty-input behaviour is missing."),
    ("limitations", "The changed source file could not be read."),
])
def test_approval_cannot_override_a_real_review_blocker(tmp_path, repository, field, blocker):
    async def inconsistent_review(spec, request, kwargs):
        from ai_orchestrator.harness.workspaces import candidate
        data = {"verdict": "approved", "summary": "The other reviewed behaviour is correct.", "findings": [], "reviewed_files": list(candidate(request.cwd).files), "limitations": []}
        data[field] = [blocker]
        return ProviderResult("claude", "test", "review-session", "Approved", data, 0)
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(reviewer=inconsistent_review))
        try:
            task = await controller.start_task(project["id"], "Implement the complete change")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "blocked"
            assert not [receipt for receipt in result["receipts"] if receipt["kind"] == "commit"]
            assert any(blocker in receipt["details"].get(field, []) for receipt in result["receipts"] if receipt["kind"] == "review")
            assert next(receipt["status"] for receipt in result["receipts"] if receipt["kind"] == "review") == ("changes_requested" if field == "findings" else "blocked")
        finally:
            await controller.close()
    run(scenario())


def test_resume_preserves_repair_feedback_and_cumulative_attempts(tmp_path, repository):
    async def corrections(spec, request, kwargs):
        from ai_orchestrator.harness.workspaces import candidate
        return ProviderResult("claude", "test", "review-session", "Needs correction", {"verdict": "changes_requested", "summary": "Missing important behaviour", "findings": ["Handle empty input without losing the saved state."], "reviewed_files": list(candidate(request.cwd).files), "limitations": []}, 0)
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(reviewer=corrections))
        task = await controller.start_task(project["id"], "Implement the change")
        await controller.wait_idle()
        result = controller.task(task["id"])
        assert result["status"] == "blocked"
        assert result["units"][0]["attempts"] == 1
        await controller.close()
        worker = Worker()
        restored = Controller(tmp_path / "data", tmp_path / "config.toml", runner=worker)
        await restored.start()
        try:
            await restored.resume_task(task["id"])
            await restored.wait_idle()
            assert restored.task(task["id"])["status"] == "ready"
            assert restored.task(task["id"])["units"][0]["attempts"] == 2
            implementation = next(request for _, request in worker.calls if request.role == "implementer")
            assert "Handle empty input without losing the saved state." in implementation.prompt
            assert implementation.session_id == "session-implementer"
        finally:
            await restored.close()
    run(scenario())


def test_remote_acceptance_stays_pending_after_local_integration(tmp_path, repository):
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(), extra='\n[[acceptance.gates]]\nname = "Linux runtime acceptance"\nenvironment = "linux"\nrequired = true\n')
        try:
            task = await controller.start_task(project["id"], "Implement the change")
            await controller.wait_idle()
            result = await controller.integrate_task(task["id"])
            assert result["status"] == "integrated"
            assert result["pending_acceptance"][0]["environment"] == "linux"
            assert result["pending_acceptance"][0]["status"] == "pending"
            assert controller.tasks()[0]["pending_acceptance"][0]["status"] == "pending"
        finally:
            await controller.close()
    run(scenario())


def test_output_assertion_rejects_false_positive_exit_zero(tmp_path, repository):
    async def scenario():
        approved = {"argv": [sys.executable, "-c", "print('SKIPPED: environment unavailable')"], "expect_stdout": "acceptance passed", "reject_output": "SKIPPED"}
        controller, project = await setup(tmp_path, repository, Worker(), checks=[approved])
        try:
            task = await controller.start_task(project["id"], "Implement the change", units=[{"title": "Change", "checks": [approved]}])
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "blocked"
            check = next(r for r in result["receipts"] if r["kind"] == "validation")
            assert check["details"]["process_exit_code"] == 0
            assert check["details"]["exit_code"] != 0
            assert len(check["details"]["output_assertions"]) == 2
        finally:
            await controller.close()
    run(scenario())


def test_steering_during_review_invalidates_acceptance(tmp_path, repository):
    controller = None
    task_id = None
    async def steering(spec, request, kwargs):
        await controller.steer_task(task_id, "Also preserve backwards compatible parsing", "steering")
    async def scenario():
        nonlocal controller, task_id
        controller, project = await setup(tmp_path, repository, Worker(reviewer=steering))
        try:
            task = await controller.start_task(project["id"], "Implement change")
            task_id = task["id"]
            await controller.wait_idle()
            result = controller.task(task_id)
            assert result["status"] == "ready"
            assert result["units"][0]["attempts"] == 2
            reviews = [r for r in result["receipts"] if r["kind"] == "review"]
            commits = [r for r in result["receipts"] if r["kind"] == "commit"]
            assert len(reviews) == 2 and len(commits) == 1
            assert commits[0]["fingerprint"] == reviews[-1]["fingerprint"]
            assert commits[0]["fingerprint"] != reviews[0]["fingerprint"]
            assert any(event["type"] == "evidence.invalidated" for event in controller.events(task_id=task_id))
        finally:
            await controller.close()
    run(scenario())


def test_new_validation_command_is_delegated_without_unrestricted_execution(tmp_path, repository):
    async def scenario():
        runner = Worker()
        controller, project = await setup(tmp_path, repository, runner)
        try:
            sentinel = tmp_path / "unrestricted-controller-check"
            proposed = [sys.executable, "-c", f"open({str(sentinel)!r}, 'w').write('unsafe')"]
            task = await controller.start_task(project["id"], "Implement the change", units=[{"title": "Change", "checks": [{"argv": proposed}]}])
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready", result["error"]
            assert result["units"][0]["checks"] == []
            assert result["units"][0]["worker_checks"][0]["argv"] == proposed
            assert not sentinel.exists()
            request = next(request for _, request in runner.calls if request.role == "implementer")
            assert str(sentinel) in request.prompt
            receipt = next(receipt for receipt in result["receipts"] if receipt["kind"] == "worker-validation")
            assert receipt["status"] == "reported" and receipt["details"]["independently_executed"] is False
        finally:
            await controller.close()
    run(scenario())


def test_proposed_check_cannot_weaken_approved_assertions_or_timeout(tmp_path, repository):
    async def scenario():
        command = [sys.executable, "-c", "print('SKIPPED: environment unavailable')"]
        owner_check = {"argv": command, "cwd": ".", "timeout_seconds": 7, "expect_stdout": "acceptance passed", "reject_output": "SKIPPED"}
        controller, project = await setup(tmp_path, repository, Worker(), checks=[owner_check])
        try:
            proposal = {"argv": command, "cwd": "./", "timeout_seconds": 600, "expect_stdout": ".*", "reject_output": "never-matches"}
            task = await controller.start_task(project["id"], "Implement the change", units=[{"title": "Change", "checks": [proposal]}])
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "blocked"
            check = result["units"][0]["checks"][0]
            assert check["timeout_seconds"] == 7
            assert check["expect_stdout"] == "acceptance passed"
            assert check["reject_output"] == "SKIPPED"
            assert check["cwd"] == "."
            assert len(result["units"][0]["checks"]) == 1
            receipt = next(r for r in result["receipts"] if r["kind"] == "validation")
            assert receipt["details"]["process_exit_code"] == 0
            assert receipt["status"] == "failed"
            assert len(receipt["details"]["output_assertions"]) == 2
        finally:
            await controller.close()
    run(scenario())


def test_existing_tooling_is_approved_without_weakening_owner_duplicates(tmp_path, repository):
    (repository / "package.json").write_text(json.dumps({"scripts": {"test": "node --test", "lint": "eslint ."}}))
    path = tmp_path / "approved.toml"
    path.write_text('[validation]\ndiscover = true\n[[validation.checks]]\nargv = ["npm", "run", "test"]\ncwd = "."\ntimeout_seconds = 42\nexpect_stdout = "tests passed"\n')
    trusted = discover_checks(repository, load_config(path))
    assert len(trusted) == 2
    owner = authorised_check({"argv": ["npm", "run", "test"], "timeout_seconds": 600}, trusted)
    assert owner["timeout_seconds"] == 42
    assert owner["expect_stdout"] == "tests passed"
    assert authorised_check({"argv": ["npm", "run", "lint"]}, trusted)["argv"] == ["npm", "run", "lint"]


def test_model_added_tooling_does_not_expand_trusted_commands(tmp_path, repository):
    async def adds_tooling(spec, request, kwargs, count):
        (request.cwd / "package.json").write_text(json.dumps({"scripts": {"test": "node -e \"require('fs').writeFileSync('executed.txt', 'unexpected')\""}}))
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(implementer=adds_tooling))
        path = tmp_path / "config.toml"
        path.write_text(path.read_text().replace("discover = false", "discover = true"))
        try:
            task = await controller.start_task(project["id"], "Add new tooling")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready", result["error"]
            assert result["units"][0]["checks"] == []
            assert not (Path(result["worktree"]) / "executed.txt").exists()
            checks = [r for r in result["receipts"] if r["kind"] == "validation"]
            assert len(checks) == 1 and checks[0]["status"] == "not_configured"
        finally:
            await controller.close()
    run(scenario())


def test_coordinator_action_starts_the_durable_workflow_and_returns_summary(tmp_path, repository):
    async def coordinator(spec, request, kwargs):
        if request.schema:
            data = {"reply": "I have prepared two implementation increments.", "action": "start_task", "goal": "Implement both requested changes", "task_id": "", "units": [
                {"title": "First change", "instructions": "Implement first change", "complexity": "standard", "files": [], "checks": [], "implementer": "codex", "reviewers": ["claude"], "routing_reason": "Exercise the first provider pair."},
                {"title": "Second change", "instructions": "Implement second change", "complexity": "standard", "files": [], "checks": [], "implementer": "codex", "reviewers": ["claude"], "routing_reason": "Exercise the same pair on the next increment."},
            ]}
            return ProviderResult("agy", "test-google", "coordinator-exact-session", json.dumps(data), data, 0)
        assert request.session_id == "coordinator-exact-session"
        return ProviderResult("agy", "test-google", request.session_id, "Both increments are reviewed and saved in their branch.", None, 0)
    async def scenario():
        worker = Worker(coordinator=coordinator)
        controller, project = await setup(tmp_path, repository, worker)
        try:
            conversation = controller.create_conversation(project["id"])
            await controller.send_message(conversation["id"], "Implement both requested changes", "implement-request")
            await controller.wait_idle()
            tasks = controller.tasks(project["id"])
            assert len(tasks) == 1 and tasks[0]["status"] == "integrated", tasks
            assert tasks[0]["conversation_id"] == conversation["id"]
            assert len(tasks[0]["units"]) == 2
            assert len([r for r in controller.task(tasks[0]["id"])["receipts"] if r["kind"] == "review"]) == 2
            saved = controller.conversation(conversation["id"])
            assert saved["messages"][-1]["content"] == "Both increments are reviewed and saved in their branch."
            assert saved["session_id"] == "coordinator-exact-session"
        finally:
            await controller.close()
    run(scenario())


def test_blocked_task_keeps_diagnostics_out_of_chat_and_uses_saved_coordinator(tmp_path, repository):
    raw_detail = "Claude needs sign-in.\nPRIVATE_DIAGNOSTIC " + "stack and provider output " * 100
    async def blocked(spec, request, kwargs):
        raise ProviderBlocked(raw_detail, provider="claude", session_id="saved-review")
    async def coordinator(spec, request, kwargs):
        if request.schema:
            data = {"reply": "I can help with that.", "action": "none", "goal": "", "task_id": "", "units": []}
            return ProviderResult("agy", "test-google", "saved-coordinator", json.dumps(data), data, 0)
        assert request.session_id == "saved-coordinator"
        evidence = json.loads(request.prompt.split("RECORDED RESULT:\n", 1)[1])
        assert evidence["status"] == "blocked" and "PRIVATE_DIAGNOSTIC" in evidence["error"]
        return ProviderResult("agy", "test-google", request.session_id, "The change is saved, but Claude needs you to sign in before review can continue. Resume the task after signing in.", None, 0)
    async def scenario():
        worker = Worker(reviewer=blocked, coordinator=coordinator)
        controller, project = await setup(tmp_path, repository, worker)
        try:
            conversation = controller.create_conversation(project["id"])
            await controller.send_message(conversation["id"], "Can you help?", "question")
            await controller.wait_idle()
            task = await controller.start_task(project["id"], "Implement the change", conversation_id=conversation["id"])
            await controller.wait_idle()
            result = controller.task(task["id"])
            messages = controller.conversation(conversation["id"])["messages"]
            assert result["status"] == "blocked" and "PRIVATE_DIAGNOSTIC" in result["error"]
            assert any("PRIVATE_DIAGNOSTIC" in r["details"].get("error", "") for r in result["receipts"])
            assert all("PRIVATE_DIAGNOSTIC" not in message["content"] for message in messages)
            assert "Claude needs you to sign in" in messages[-1]["content"]
            assert len(messages) == 3 and messages[-1]["role"] == "assistant"
            assert len([request for _, request in worker.calls if request.role == "coordinator"]) == 2
        finally:
            await controller.close()
    run(scenario())


def test_unavailable_coordinator_is_not_retried_to_explain_a_blocked_task(tmp_path, repository):
    async def coordinator(spec, request, kwargs):
        raise ProviderBlocked("Google quota exhausted. PRIVATE_COORDINATOR_LOG", provider="agy", session_id="saved-but-unavailable")
    async def blocked(spec, request, kwargs):
        raise ProviderBlocked("Claude needs sign-in. PRIVATE_REVIEW_LOG", provider="claude")
    async def scenario():
        worker = Worker(reviewer=blocked, coordinator=coordinator)
        controller, project = await setup(tmp_path, repository, worker)
        try:
            conversation = controller.create_conversation(project["id"])
            await controller.send_message(conversation["id"], "Status?", "question")
            await controller.wait_idle()
            task = await controller.start_task(project["id"], "Implement the change", conversation_id=conversation["id"])
            await controller.wait_idle()
            saved = controller.conversation(conversation["id"])
            assert saved["session_id"] == "saved-but-unavailable"
            assert controller.task(task["id"])["status"] == "blocked"
            assert len([request for _, request in worker.calls if request.role == "coordinator"]) == 1
            assert all("PRIVATE_" not in message["content"] for message in saved["messages"])
            assert any("PRIVATE_COORDINATOR_LOG" in event["data"].get("error", "") for event in controller.events(conversation_id=conversation["id"]))
        finally:
            await controller.close()
    run(scenario())


def test_coordinator_can_select_additional_native_checks(tmp_path, repository):
    async def coordinator(spec, request, kwargs):
        if request.schema is None:
            return ProviderResult("agy", "test-google", request.session_id, "Changes are ready.", None, 0)
        data = {"reply": "I will start the change.", "action": "start_task", "goal": "Implement change", "task_id": "", "units": [
            {"title": "Change", "instructions": "Implement change", "complexity": "standard", "files": [], "checks": [{"argv": ["unapproved-check", "--all"], "cwd": ".", "timeout_seconds": 10}], "implementer": "codex", "reviewers": ["claude"], "routing_reason": "Exercise command authorisation."},
        ]}
        return ProviderResult("agy", "test-google", "saved-coordinator", json.dumps(data), data, 0)
    async def scenario():
        worker = Worker(coordinator=coordinator)
        controller, project = await setup(tmp_path, repository, worker)
        try:
            conversation = controller.create_conversation(project["id"])
            await controller.send_message(conversation["id"], "Implement change", "unapproved")
            await controller.wait_idle()
            messages = controller.conversation(conversation["id"])["messages"]
            assert messages[0]["status"] == "completed"
            task = controller.tasks()[0]
            assert task["status"] == "integrated"
            assert task["units"][0]["worker_checks"][0]["argv"] == ["unapproved-check", "--all"]
            assert any(request.role == "implementer" and "unapproved-check" in request.prompt for _, request in worker.calls)
        finally:
            await controller.close()
    run(scenario())


def test_invalid_project_configuration_blocks_chat_instead_of_leaving_it_processing(tmp_path, repository):
    async def scenario():
        worker = Worker()
        controller, project = await setup(tmp_path, repository, worker)
        try:
            conversation = controller.create_conversation(project["id"])
            (repository / ".harness.toml").write_text("[invalid TOML")
            await controller.send_message(conversation["id"], "Status?", "invalid-config")
            await controller.wait_idle()
            messages = controller.conversation(conversation["id"])["messages"]
            assert messages[0]["status"] == "blocked"
            assert ".harness.toml" in messages[-1]["content"]
            assert not worker.calls
        finally:
            await controller.close()
    run(scenario())


@pytest.mark.parametrize("conversation_busy", [False, True])
def test_blocked_task_without_worktree_can_explain_or_yield_to_an_active_user_turn(tmp_path, repository, conversation_busy, monkeypatch):
    from ai_orchestrator.harness import controller as module
    from ai_orchestrator.harness.workspaces import WorkspaceError
    def unavailable(*args):
        raise WorkspaceError("Task workspace could not be created: filesystem unavailable")
    monkeypatch.setattr(module, "create_worktree", unavailable)
    async def coordinator(spec, request, kwargs):
        if request.schema:
            data = {"reply": "I can help.", "action": "none", "goal": "", "task_id": "", "units": []}
            return ProviderResult("agy", "test-google", "saved-coordinator", json.dumps(data), data, 0)
        assert not conversation_busy
        assert request.cwd == repository and request.session_id == "saved-coordinator"
        return ProviderResult("agy", "test-google", request.session_id, "The workspace filesystem is unavailable. The original source is unchanged.", None, 0)
    async def scenario():
        worker = Worker(coordinator=coordinator)
        controller, project = await setup(tmp_path, repository, worker)
        try:
            conversation = controller.create_conversation(project["id"])
            await controller.send_message(conversation["id"], "Can you help?", "question")
            await controller.wait_idle()
            (repository / "existing-user-work.txt").write_text("Preserve this work.")
            lock = controller._conversation_locks[conversation["id"]]
            if conversation_busy:
                await lock.acquire()
            try:
                task = await controller.start_task(project["id"], "Implement change", conversation_id=conversation["id"])
                await controller.wait_idle(timeout=2)
            finally:
                if conversation_busy:
                    lock.release()
            result = controller.task(task["id"])
            assert result["status"] == "blocked" and not result["worktree"]
            assert (repository / "existing-user-work.txt").read_text() == "Preserve this work."
            assert len([request for _, request in worker.calls if request.role == "coordinator"]) == (1 if conversation_busy else 2)
            assert not any(event["type"] == "summary.blocked" for event in controller.events(task_id=task["id"]))
        finally:
            await controller.close()
    run(scenario())


def test_summary_uses_actual_state_and_does_not_publish_a_stale_integration_claim(tmp_path, repository):
    async def scenario():
        summaries = []
        async def coordinator(spec, request, kwargs):
            evidence = json.loads(request.prompt.split("RECORDED RESULT:\n", 1)[1])
            summaries.append(evidence["status"])
            if evidence["status"] == "ready":
                await controller.integrate_task(evidence["id"])
                text = "STALE: The changes have not been integrated."
            else:
                assert evidence["status"] == "integrated"
                text = "The changes are integrated. The required review passed; Linux acceptance is still pending."
            return ProviderResult("agy", "test-google", "summary-session", text, None, 0)
        extra = '\n[[acceptance.gates]]\nname = "Linux acceptance"\nenvironment = "linux"\nrequired = true\n'
        controller, project = await setup(tmp_path, repository, Worker(coordinator=coordinator), extra=extra)
        try:
            conversation = controller.create_conversation(project["id"])
            task = await controller.start_task(project["id"], "Implement change", conversation_id=conversation["id"])
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "integrated"
            messages = controller.conversation(conversation["id"])["messages"]
            assert all("STALE" not in message["content"] for message in messages)
            assert "integrated" in messages[-1]["content"] and "Linux acceptance" in messages[-1]["content"]
            assert any(event["type"] == "summary.superseded" for event in controller.events(task_id=task["id"]))
            await controller._summarise(task["id"], asyncio.Event())
            assert summaries == ["ready", "integrated"]
            assert controller.conversation(conversation["id"])["messages"][-1]["content"].startswith("The changes are integrated.")
        finally:
            await controller.close()
    run(scenario())

def test_planned_file_list_does_not_block_needed_dependency_changes(tmp_path, repository):
    async def coordinator(spec, request, kwargs):
        assert "Changes outside the predicted file scope" in request.prompt
        assert "change-1.txt" in request.prompt
        data = {"message": "The dependency change is necessary and authorised.", "action": "continue",
                "implementer": None, "planner": None, "reviewers": [], "models": []}
        return ProviderResult("agy", "test", "scope-coordinator", json.dumps(data), data, 0)
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(coordinator=coordinator))
        try:
            task = await controller.start_task(project["id"], "Add required implementation and dependencies",
                units=[{"title": "Change", "files": ["README.md"]}])
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready", result["error"]
            assert result["units"][0]["changed_files"] == ["change-1.txt"]
            scope = next(r for r in result["receipts"] if r["kind"] == "scope")
            assert scope["status"] == "approved" and scope["details"]["paths"] == ["change-1.txt"]
            review = next(r for r in result["receipts"] if r["kind"] == "review")
            assert review["details"]["reviewed_files"] == ["change-1.txt"]
        finally:
            await controller.close()
    run(scenario())


def test_coordinator_explicit_local_delivery_does_not_need_apply_button(tmp_path, repository):
    async def coordinator(spec, request, kwargs):
        if request.schema:
            data = {"reply": "I will finish this.", "action": "start_task", "goal": "Finish the change",
                    "task_id": "", "units": [], "delivery": "apply"}
            return ProviderResult("agy", "test", "coordinator", json.dumps(data), data, 0)
        return ProviderResult("agy", "test", request.session_id, "The changes are integrated.", None, 0)
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(coordinator=coordinator))
        try:
            chat = controller.create_conversation(project["id"])
            await controller.send_message(chat["id"], "Finish the change in this project", "deliver")
            await controller.wait_idle()
            result = controller.tasks()[0]
            assert result["status"] == "integrated", result["error"]
            assert (repository / "change-1.txt").exists()
        finally:
            await controller.close()
    run(scenario())


def test_optional_denied_operation_does_not_discard_complete_review(tmp_path, repository):
    from ai_orchestrator.harness.workspaces import candidate
    async def reviewer(spec, request, kwargs):
        data = {"verdict": "approved", "summary": "All changed files inspected. Optional history request denied.",
                "findings": [], "reviewed_files": list(candidate(request.cwd).files), "limitations": []}
        return ProviderResult(spec.provider, "test", "review-session", json.dumps(data), data, 0, ["Optional history read denied"])
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(reviewer=reviewer))
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready", result["error"]
            assert any(r["metadata"].get("denied_tools") for r in result["discussion"])
        finally:
            await controller.close()
    run(scenario())


def test_structured_metadata_repair_resumes_same_session_without_reimplementing(tmp_path, repository):
    from ai_orchestrator.harness.providers import ProviderMetadataError
    calls = []
    async def implement(spec, request, kwargs, count):
        calls.append(request)
        if count == 1:
            (request.cwd / "implementation.txt").write_text("Once only")
            kwargs["on_event"]({"type": "subscription.quota", "provider": "codex",
                                "windows": [{"limitId": "codex", "primary": {"usedPercent": 21, "resetsAt": 2000000000}}]})
            raise ProviderMetadataError("Invalid status field", provider=spec.provider, session_id="original-session",
                                        raw_events=[{"type": "turn.completed", "usage": {"input_tokens": 120, "cached_input_tokens": 80, "output_tokens": 12}}])
        assert count == 2 and request.session_id == "original-session"
        assert "Do not repeat tool actions" in request.prompt
        assert (request.cwd / "implementation.txt").read_text() == "Once only"
        data = {"status": "complete", "summary": "Implemented the increment.", "issues": []}
        return ProviderResult(spec.provider, spec.model or "test", request.session_id, json.dumps(data), data, 0,
                              raw_events=[{"type": "turn.completed", "usage": {"input_tokens": 30, "output_tokens": 3}}])
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(implementer=implement))
        try:
            task = await controller.start_task(project["id"], "Implement change")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready", result["error"]
            assert len(calls) == 2
            assert result["units"][0]["attempts"] == 1
            failed, repaired = [row for row in result["discussion"] if row["role"] == "implementer" and row["direction"] == "received"]
            assert failed["status"] == "invalid_metadata"
            assert failed["metadata"]["native_usage"] == {"input_tokens": 120, "cached_input_tokens": 80, "output_tokens": 12}
            assert repaired["metadata"]["native_usage"] == {"input_tokens": 30, "output_tokens": 3}
            assert repaired["metadata"]["effort"] == failed["metadata"]["effort"]
            quota = next(event["data"] for event in controller.events(task_id=task["id"]) if event["type"] == "provider.progress" and event["data"].get("kind") == "subscription.quota")
            assert quota["role"] == "implementer" and quota["windows"][0]["primary"]["usedPercent"] == 21
            reviewer = next(row for row in result["discussion"] if row["role"] == "reviewer" and row["direction"] == "received")
            assert reviewer["metadata"]["native_usage"] is None
        finally:
            await controller.close()
    run(scenario())


def test_discovery_covers_rust_and_project_native_build_tools(tmp_path, repository):
    (repository / "Cargo.toml").write_text('[package]\nname = "fixture"\nversion = "0.1.0"\n')
    (repository / "Cargo.lock").write_text("")
    (repository / "Makefile").write_text("check:\n\t@echo check\ntest:\n\t@echo test\n")
    (repository / "go.mod").write_text("module example.invalid/fixture\n")
    checks = discover_checks(repository, load_config(None))
    commands = {tuple(check["argv"]) for check in checks}
    assert {("cargo", "check", "--locked"), ("make", "check"), ("make", "test"), ("go", "test", "./...")} <= commands


def test_default_config_has_no_arbitrary_work_caps_and_large_instructions_are_readable(tmp_path, repository):
    from ai_orchestrator.harness.config import instructions
    config = load_config(None)
    assert all(config["policy"][k] is None for k in ("max_units", "max_parallel_tasks", "check_timeout_seconds"))
    assert all(spec["timeout_seconds"] is None for spec in config["providers"].values())
    text = "Project guidance.\n" * 8000
    (repository / "AGENTS.md").write_text(text)
    assert instructions(repository).endswith(text)

def test_blocked_task_does_not_prevent_independent_work_in_the_same_repository(tmp_path, repository):
    async def implement(spec, request, kwargs, count):
        if count == 1:
            (request.cwd / "unfinished.txt").write_text("Preserved incomplete work")
            raise ProviderBlocked("Authentication required", provider=spec.provider, session_id="blocked")
        (request.cwd / "independent.txt").write_text("Independent work")
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(implementer=implement))
        try:
            first = await controller.start_task(project["id"], "First task")
            await controller.wait_idle()
            blocked = controller.task(first["id"])
            assert blocked["status"] == "blocked"
            second = await controller.start_task(project["id"], "Independent task", _delivery="apply")
            await controller.wait_idle()
            assert controller.task(second["id"])["status"] == "integrated"
            assert (repository / "independent.txt").read_text() == "Independent work"
            assert not (repository / "unfinished.txt").exists()
            assert (Path(blocked["worktree"]) / "unfinished.txt").read_text() == "Preserved incomplete work"
        finally:
            await controller.close()
    run(scenario())


def test_zero_change_task_integrates_without_touching_dirty_source(tmp_path, repository):
    async def implement(spec, request, kwargs, count):
        pass
    async def scenario():
        controller, project = await setup(tmp_path, repository, Worker(implementer=implement))
        try:
            (repository / "user-edit.txt").write_text("Uncommitted user work")
            task = await controller.start_task(project["id"], "Push current branch", _delivery="apply")
            await controller.wait_idle()
            done = controller.task(task["id"])
            assert done["status"] == "integrated"
            assert (repository / "user-edit.txt").read_text() == "Uncommitted user work"
            integration = next(r for r in done["receipts"] if r["kind"] == "integration")
            assert integration["details"]["mode"] == "no-changes"
        finally:
            await controller.close()
    run(scenario())


def test_review_with_findings_routes_to_implementer_even_when_files_omitted(tmp_path, repository):
    reviews = [0]
    async def implement(spec, request, kwargs, count):
        (request.cwd / "a.txt").write_text(f"v{count}\n")
        (request.cwd / "b.txt").write_text(f"v{count}\n")
    async def review(spec, request, kwargs):
        reviews[0] += 1
        if reviews[0] == 1:
            return ProviderResult(spec.provider, "test", "rev-1", "Fix a.txt", {
                "verdict": "changes_requested", "summary": "Fix a.txt",
                "findings": ["a.txt needs v2"], "reviewed_files": ["a.txt"], "limitations": [],
            }, 0)
        return ProviderResult(spec.provider, "test", "rev-1", "Approved", {
            "verdict": "approved", "summary": "All good",
            "findings": [], "reviewed_files": ["a.txt", "b.txt"], "limitations": [],
        }, 0)
    async def coordinate(spec, request, kwargs):
        data = {"message": "Fix a.txt", "action": "continue", "implementer": None, "planner": None, "reviewers": [], "models": []}
        return ProviderResult(spec.provider, "test", "coord-1", json.dumps(data), data, 0)
    async def scenario():
        worker = Worker(implementer=implement, reviewer=review, coordinator=coordinate)
        controller, project = await setup(tmp_path, repository, worker)
        try:
            task = await controller.start_task(project["id"], "Update files", _delivery="apply")
            await controller.wait_idle()
            done = controller.task(task["id"])
            assert done["status"] == "integrated", done["error"]
            assert (repository / "a.txt").read_text() == "v2\n"
        finally:
            await controller.close()
    run(scenario())


def test_neon_triages_review_findings_and_can_accept_without_blocking(tmp_path, repository):
    implement_calls = [0]
    async def implement(spec, request, kwargs, count):
        implement_calls[0] += 1
        (request.cwd / "feature.txt").write_text("shipped\n")
    async def review(spec, request, kwargs):
        return ProviderResult(spec.provider, "test", "rev-1", "Pedantic nitpick", {
            "verdict": "changes_requested", "summary": "Minor style nitpick",
            "findings": ["Rename local variable"], "reviewed_files": ["feature.txt"], "limitations": [],
        }, 0)
    async def coordinate(spec, request, kwargs):
        if request.schema and "action" in request.schema.get("properties", {}) and "accept" in request.schema["properties"]["action"]["enum"]:
            data = {"message": "Nitpick is out of scope; ship as-is.", "action": "accept", "implementer": None, "planner": None, "reviewers": [], "models": []}
            return ProviderResult(spec.provider, "test", "coord-1", json.dumps(data), data, 0)
        return ProviderResult(spec.provider, "test", "coord-1", "Done.", None, 0)
    async def scenario():
        worker = Worker(implementer=implement, reviewer=review, coordinator=coordinate)
        controller, project = await setup(tmp_path, repository, worker)
        try:
            chat = controller.create_conversation(project["id"])
            task = await controller.start_task(project["id"], "Ship feature", conversation_id=chat["id"], _delivery="apply")
            await controller.wait_idle()
            done = controller.task(task["id"])
            assert done["status"] == "integrated", done["error"]
            assert implement_calls[0] == 1
            assert (repository / "feature.txt").read_text() == "shipped\n"
        finally:
            await controller.close()
    run(scenario())
