"""Routes are adaptable; independent evidence, checkpoints and ownership are not."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from ai_orchestrator.harness.config import ConfigError
from ai_orchestrator.harness.controller import BusyProject, Controller
from ai_orchestrator.harness.knowledge import KnowledgeError
from ai_orchestrator.harness.providers import ProviderBlocked, ProviderResult
from ai_orchestrator.harness.store import encode, identifier, now
from ai_orchestrator.harness.workspaces import candidate, git


def repository(root: Path) -> Path:
    root.mkdir()
    for args in (("init", "-b", "main"), ("config", "user.name", "Relay Test"), ("config", "user.email", "relay@example.invalid")):
        git(root, *args)
    (root / "README.md").write_text("Fixture.\n")
    git(root, "add", "--", "README.md")
    git(root, "commit", "-m", "initial")
    return root


class Runner:
    def __init__(self):
        self.calls = []
        self.implementations = 0
        self.fail_on = None
        self.release = None

    async def __call__(self, spec, request, **kwargs):
        self.calls.append((spec, request))
        session = request.session_id or "session-" + spec.provider + "-" + request.role
        if request.role == "implementer":
            self.implementations += 1
            if self.release:
                await self.release.wait()
            if self.implementations == self.fail_on:
                raise ProviderBlocked("Temporary provider limit", provider=spec.provider, session_id=session)
            (request.cwd / f"change-{self.implementations}.txt").write_text("Complete increment.\n")
            data = {"status": "complete", "summary": "Completed the increment.", "issues": []}
        elif request.role == "reviewer":
            data = {"verdict": "approved", "summary": "Reviewed the complete scope.", "findings": [], "limitations": [], "reviewed_files": list(candidate(request.cwd).files)}
        else:
            data = {"reply": "The recorded work is saved.", "action": "none", "goal": "", "task_id": "", "units": []} if request.schema else None
        return ProviderResult(spec.provider, "observed-" + spec.provider, session, json.dumps(data) if data else "The work is saved.", data, 0)


async def setup(tmp_path, runner=None, config_text="", parallel=None):
    config = tmp_path / "config.toml"
    config.write_text('[policy]\nmax_repairs = 0\n' + (f'max_parallel_tasks = {parallel}\n' if parallel is not None else '') + '[validation]\ndiscover = false\n' + config_text)
    controller = Controller(tmp_path / "data", config, runner=runner or Runner())
    await controller.start()
    project = controller.register_project(str(repository(tmp_path / "project")))
    return controller, project


def test_routes_change_per_increment_without_learning_from_other_tasks(tmp_path):
    async def scenario():
        runner = Runner()
        controller, project = await setup(tmp_path, runner)
        try:
            knowledge = controller.routing_knowledge()
            task = await controller.start_task(project["id"], "Complete both increments", [
                {"title": "Use owner preference", "complexity": "simple"},
                {"title": "Use another suitable pair", "implementer": "codex", "reviewers": ["claude"], "routing_reason": "Different task requirements justify this pair."},
            ])
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready", result["error"]
            assert [(spec.provider, req.role) for spec, req in runner.calls] == [("claude", "implementer"), ("codex", "reviewer"), ("codex", "implementer"), ("claude", "reviewer")]
            assert result["routing"]["knowledge_revision"] == knowledge["revision"]
            assert result["units"][1]["routing_reason"] == "Different task requirements justify this pair."
            assert result["progress"]["completed_units"] == 2
            assert result["limits"]["task_deadline"] is None
            assert "config" not in result and "entries" not in result["routing"]
            assert len(git(Path(result["worktree"]), "rev-list", result["base_head"] + "..HEAD").splitlines()) == 2
            refreshed = controller.routing_knowledge()
            assert refreshed["revision"] == knowledge["revision"]
            assert refreshed["entries"] == knowledge["entries"]
            assert refreshed["observations"]["enabled"] is False
            assert refreshed["observations"]["by_provider"] == []
            assert controller.refresh_routing_evidence()["revision"] == refreshed["revision"]
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("unit,configuration", [
    ({"implementer": "codex", "reviewers": ["codex"]}, ""),
    ({"implementer": "missing", "reviewers": ["codex"]}, ""),
    ({"implementer": "claude", "reviewers": ["agy"]}, '\n[routing]\nallowed_reviewers = ["codex"]\n'),
    ({"implementer": "codex", "reviewers": ["claude"]}, '\n[routing]\nrequired_reviewers = ["codex"]\n'),
    ({"implementer": "claude"}, '\n[routing]\nallowed_reviewers = ["claude"]\n'),
])
def test_disallowed_or_self_review_routes_never_start(tmp_path, unit, configuration):
    async def scenario():
        runner = Runner()
        controller, project = await setup(tmp_path, runner, configuration)
        try:
            with pytest.raises(ConfigError):
                await controller.start_task(project["id"], "Change", [{"title": "Increment", **unit}])
            assert not controller.tasks() and not runner.calls
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_owner_edits_are_versioned_partial_and_cannot_rewrite_observations(tmp_path):
    async def scenario():
        controller, _ = await setup(tmp_path)
        try:
            initial = controller.routing_knowledge()
            changed = controller.update_routing({"preferences": {"implementer": "codex", "reviewers": ["agy"]}}, initial["revision"])
            assert changed["entries"] == initial["entries"]
            assert changed["revision"] == initial["revision"] + 1
            with pytest.raises(KnowledgeError, match="changed"):
                controller.update_routing({"entries": []}, initial["revision"])
            with pytest.raises(KnowledgeError, match="controller-owned"):
                controller.update_routing({"observations": {"codex": "best"}}, changed["revision"])
            with pytest.raises(KnowledgeError):
                controller.update_routing({"preferences": {"implementer": ["codex"], "reviewers": ["claude"]}}, changed["revision"])
            assert controller.update_routing(changed, changed["revision"])["revision"] == changed["revision"]
            assert all(entry["source"] and entry["date"] for entry in changed["entries"])
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_implicit_author_adapts_to_additional_required_reviewers(tmp_path):
    async def scenario():
        runner = Runner()
        controller, project = await setup(tmp_path, runner, '\n[routing]\nrequired_reviewers = ["claude"]\n')
        try:
            task = await controller.start_task(project["id"], "Use the required reviewer")
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready", result["error"]
            assert result["units"][0]["implementer"] == "codex"
            assert result["units"][0]["required_reviewers"] == ["claude"]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_resume_keeps_route_guidance_and_exact_session_after_owner_edits(tmp_path):
    async def scenario():
        runner = Runner()
        runner.fail_on = 1
        controller, project = await setup(tmp_path, runner)
        initial = controller.routing_knowledge()
        entries = [*initial["entries"], {"id": "specific-style", "provider": "claude", "kind": "prompt_style", "role": "implementer", "text": "ORIGINAL_STYLE", "source": "Owner", "date": "2026-12-03", "evidence": []}]
        saved = controller.update_routing({"entries": entries}, initial["revision"])
        task = await controller.start_task(project["id"], "Implement the change", request_id="stable-request")
        await controller.wait_idle()
        assert controller.task(task["id"])["status"] == "blocked"
        assert controller.task(task["id"])["units"][0]["attempts"] == 1
        edited = controller.routing_knowledge()
        entries[-1]["text"] = "NEW_STYLE"
        controller.update_routing({"preferences": {"implementer": "codex", "reviewers": ["claude"]}, "entries": entries}, edited["revision"])
        assert (await controller.start_task(project["id"], "Implement the change", request_id="stable-request"))["id"] == task["id"]
        await controller.close()
        resumed = Runner()
        restored = Controller(tmp_path / "data", tmp_path / "config.toml", runner=resumed)
        await restored.start()
        try:
            await restored.resume_task(task["id"])
            await restored.wait_idle()
            result = restored.task(task["id"])
            assert result["status"] == "ready", result["error"]
            assert result["routing"]["knowledge_revision"] == saved["revision"]
            author, request = resumed.calls[0]
            assert author.provider == "claude" and request.session_id == "session-claude-implementer"
            assert "ORIGINAL_STYLE" not in request.prompt and "NEW_STYLE" not in request.prompt
            assert result["units"][0]["attempts"] == 2
            assert restored.routing_knowledge()["preferences"]["implementer"] == "codex"
        finally:
            await restored.close()
    asyncio.run(scenario())


def test_legacy_task_keeps_its_original_provider_and_review_policy(tmp_path):
    async def scenario():
        runner = Runner()
        controller, project = await setup(tmp_path, runner)
        try:
            config = json.loads(encode(controller.config))
            config["roles"] = {"coordinator": "agy", "implementer": "codex", "reviewers": ["claude"]}
            config.pop("routing", None)
            unit = {"title": "Legacy small change", "instructions": "Complete it", "complexity": "simple", "files": [], "checks": [], "required_reviewers": [], "status": "pending", "attempts": 0, "attempt_limit": 1, "feedback": ""}
            task_id = identifier()
            controller.store.execute("INSERT INTO tasks(id,project_id,goal,status,units_json,config_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", (task_id, project["id"], "Legacy goal", "interrupted", encode([unit]), encode(config), now(), now()))
            await controller.resume_task(task_id)
            await controller.wait_idle()
            result = controller.task(task_id)
            assert result["status"] == "ready", result["error"]
            assert result["routing"] is None
            assert [(spec.provider, request.role) for spec, request in runner.calls] == [("codex", "implementer")]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_long_goal_resumes_after_completed_checkpoint_without_replaying_it(tmp_path):
    async def scenario():
        runner = Runner()
        runner.fail_on = 2
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Deliver all three increments", [{"title": f"Step {index}"} for index in range(1, 4)])
            await controller.wait_idle()
            partial = controller.task(task["id"])
            assert partial["status"] == "blocked" and partial["progress"]["completed_units"] == 1
            checkpoint = partial["progress"]["last_commit"]
            assert partial["progress"]["current_unit_index"] == 1
            await controller.resume_task(task["id"])
            await controller.wait_idle()
            result = controller.task(task["id"])
            assert result["status"] == "ready" and result["progress"]["completed_units"] == 3
            assert result["units"][0]["commit"] == checkpoint
            assert runner.implementations == 4
            assert len(git(Path(result["worktree"]), "rev-list", result["base_head"] + "..HEAD").splitlines()) == 3
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_separate_projects_run_concurrently_and_queued_cancel_is_immediate(tmp_path):
    async def scenario():
        runner = Runner()
        runner.release = asyncio.Event()
        controller, first = await setup(tmp_path, runner, parallel=2)
        second = controller.register_project(str(repository(tmp_path / "project-two")))
        third = controller.register_project(str(repository(tmp_path / "project-three")))
        try:
            one = await controller.start_task(first["id"], "First project")
            two = await controller.start_task(second["id"], "Second project")
            queued = await controller.start_task(third["id"], "Queued project")
            async def both_entered():
                while len(controller._active_calls) < 2:
                    await asyncio.sleep(0)
            await asyncio.wait_for(both_entered(), 3)
            state = controller.snapshot()["concurrency"]
            assert set(state["running_task_ids"]) == {one["id"], two["id"]}
            assert state["queued_task_ids"] == [queued["id"]]
            assert next(item for item in state["providers"] if item["provider"] == "claude")["active_calls"] == 2
            same_repo = await controller.start_task(first["id"], "Parallel work on first project")
            assert same_repo["id"] != one["id"]
            assert same_repo["status"] == "queued"
            stopped = await asyncio.wait_for(controller.cancel_task(queued["id"]), 1)
            assert stopped["status"] == "cancelled" and not stopped["worktree"]
            stopped_same = await asyncio.wait_for(controller.cancel_task(same_repo["id"]), 1)
            assert stopped_same["status"] == "cancelled" and not stopped_same["worktree"]
            runner.release.set()
            await controller.wait_idle()
            assert controller.task(one["id"])["status"] == controller.task(two["id"])["status"] == "ready"
        finally:
            runner.release.set()
            await controller.close()
    asyncio.run(scenario())


def test_explicit_routing_guidance_has_no_redundant_entry_or_text_caps(tmp_path):
    async def scenario():
        controller, _ = await setup(tmp_path, Runner())
        try:
            original = controller.routing_knowledge()
            entries = [{"id": f"entry-{i}", "provider": "claude", "kind": "prompt_style", "role": "implementer",
                        "text": ("Project-neutral routing guidance. " * 150).strip(), "source": "Owner",
                        "date": "2026-12-03", "evidence": [f"source-{n}" for n in range(13)]}
                       for i in range(65)]
            controller.update_routing({"entries": entries}, original["revision"])
            assert controller.routing_knowledge()["entries"] == entries
        finally:
            await controller.close()
    asyncio.run(scenario())
