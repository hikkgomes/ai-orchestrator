"""The selected session keeps exact replies, optional stages and durable waits."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import pytest

from ai_orchestrator.harness.config import ConfigError
from ai_orchestrator.harness.controller import Controller, ControllerError
from ai_orchestrator.harness.files import Attachments
from ai_orchestrator.harness.providers import ProviderBlocked, ProviderResult
from ai_orchestrator.harness.store import now
from ai_orchestrator.harness.workspaces import candidate, git


def repo(root: Path) -> Path:
    root.mkdir()
    for args in (("init", "-b", "main"), ("config", "user.name", "Relay Test"), ("config", "user.email", "relay@example.invalid")):
        git(root, *args)
    (root / "README.md").write_text("Fixture.\n")
    git(root, "add", "--", "README.md")
    git(root, "commit", "-m", "initial")
    return root


def decision(message="Continue.", action="continue", **values):
    return {"message": message, "action": action, "implementer": None, "planner": None, "reviewers": [], "models": [], **values}


def result(spec, request, data, session=None):
    return ProviderResult(spec.provider, spec.model or "test-model", session or request.session_id or f"session-{spec.provider}-{request.role}", json.dumps(data), data, 0)


def approved(request, message="The implementation meets the request."):
    return {"verdict": "approved", "summary": message, "findings": [], "limitations": [], "reviewed_files": list(candidate(request.cwd).files)}


async def setup(tmp_path, runner, extra=""):
    configuration = tmp_path / "config.toml"
    configuration.write_text('[validation]\ndiscover = false\n' + extra)
    controller = Controller(tmp_path / "data", configuration, runner=runner)
    await controller.start()
    project = controller.register_project(str(repo(tmp_path / "project")))
    return controller, project


@pytest.mark.parametrize("fresh", [False, True])
def test_original_plan_reaches_implementation_and_same_reviewer_unless_fresh(tmp_path, fresh):
    calls = []
    plan = "Keep input order.\n\nUse the existing parser exactly as it is.\n"
    implementation = "The parser now handles empty input.\n\nThe stored order is unchanged.\n"

    async def runner(spec, request, **kwargs):
        calls.append((spec, request))
        if request.role == "planner":
            return result(spec, request, {"status": "ready", "message": plan}, "astra-original")
        if request.role == "coordinator":
            assert request.prompt.startswith(plan)
            return result(spec, request, decision("The plan meets the request. Proceed."))
        if request.role == "implementer":
            assert request.prompt.startswith(plan + "\n\nImplement this plan.")
            (request.cwd / "parser.txt").write_text("preserved order\n")
            return result(spec, request, {"status": "complete", "summary": implementation, "issues": []})
        assert request.prompt.startswith(implementation)
        assert request.session_id == (None if fresh else "astra-original")
        if fresh:
            assert plan not in request.prompt
        return result(spec, request, approved(request))

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Handle empty input and keep order", [{"title": "Parser", "planner": "codex", "implementer": "claude", "reviewers": ["codex"], "independent_review": fresh}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert [request.role for _, request in calls] == ["planner", "coordinator", "implementer", "reviewer"]
            replies = [row for row in saved["discussion"] if row["direction"] == "received"]
            assert replies[0]["content"] == plan
            assert replies[2]["content"] == implementation
            assert saved["units"][0]["plan"] == plan
            assert saved["units"][0]["attempt_limit"] is None
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("fresh_review", [False, True])
def test_workers_receive_exact_source_request_and_real_attachments_once(tmp_path, fresh_review):
    original = "  Import this file.\n\nKeep duplicate rows and preserve their original order.\n"
    content = b"id,label\n4,first\n4,second\n"
    source = None
    implementations = 0
    reviews = 0

    async def runner(spec, request, **kwargs):
        nonlocal implementations, reviews
        if request.role == "coordinator":
            if request.schema and "units" in request.schema.get("properties", {}):
                # The transport must retain the user's constraints even if
                # the coordinator's task description omits them.
                return result(spec, request, {"reply": "I’ll implement the importer.", "action": "start_task", "goal": "Implement an importer", "task_id": "", "units": [{"title": "Importer", "instructions": "Add import support", "complexity": "standard", "files": [], "checks": [], "implementer": "claude", "planner": "codex", "reviewers": ["codex"], "independent_review": fresh_review, "routing_reason": "Plan and review the importer."}]})
            if request.schema:
                return result(spec, request, decision())
            return ProviderResult(spec.provider, spec.model or "test-model", request.session_id, "The importer is ready.", None, 0)
        if request.session_id is None:
            assert "Original user request:\n" + original in request.prompt
            assert source["path"] in request.prompt
            assert Path(source["path"]).read_bytes() == content
        else:
            assert "Original user request:" not in request.prompt
            assert source["path"] not in request.prompt
        if request.role == "planner":
            return result(spec, request, {"status": "ready", "message": "Use the existing parser."}, "source-planner")
        if request.role == "implementer":
            implementations += 1
            (request.cwd / "importer.txt").write_text("complete\n" if implementations == 2 else "partial\n")
            return result(spec, request, {"status": "complete", "summary": "The importer is implemented.", "issues": []})
        reviews += 1
        data = approved(request)
        if reviews == 1:
            assert request.session_id == (None if fresh_review else "source-planner")
            data.update(verdict="changes_requested", summary="Complete the duplicate-row handling.", findings=["Complete the duplicate-row handling."])
        return result(spec, request, data)

    async def scenario():
        nonlocal source
        controller, project = await setup(tmp_path, runner)
        try:
            uploads = Attachments(controller.data_dir)
            uploaded = uploads.upload("source.csv", base64.b64encode(content).decode(), "text/csv")
            source = uploads.resolve(uploaded["id"])
            chat = controller.create_conversation(project["id"])
            message = await controller.send_message(chat["id"], original, "source-request", attachments=[source])
            await controller.wait_idle()
            task = controller.tasks(project["id"])[0]
            assert task["status"] == "integrated", task["error"]
            assert task["routing"]["source_message"] == {"id": message["message_id"], "content": original, "attachments": [source]}
            assert implementations == reviews == 2
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_missing_source_attachment_blocks_worker_instead_of_claiming_access(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("Required source")
    worker_calls = []

    async def runner(spec, request, **kwargs):
        if request.role == "coordinator" and request.schema is None:
            return ProviderResult(spec.provider, spec.model or "test-model", request.session_id, "The source attachment is unavailable.", None, 0)
        if request.role != "coordinator":
            worker_calls.append(request)
            raise AssertionError("A worker must not be sent an unreadable attachment.")
        source.unlink()
        return result(spec, request, {"reply": "I’ll use the attached source.", "action": "start_task", "goal": "Implement the source requirements", "task_id": "", "units": [{"title": "Source", "instructions": "Use the source", "complexity": "simple", "files": [], "checks": [], "implementer": "claude", "reviewers": [], "routing_reason": "Direct implementation."}]})

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            await controller.send_message(chat["id"], "Use this source", "missing-source", attachments=[{"path": str(source), "name": source.name}])
            await controller.wait_idle()
            task = controller.tasks(project["id"])[0]
            assert task["status"] == "blocked"
            assert "source attachment is no longer readable" in task["error"]
            assert worker_calls == []
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_neon_can_skip_planning_and_review_but_cannot_skip_project_requirements(tmp_path):
    calls = []

    async def runner(spec, request, **kwargs):
        calls.append(request.role)
        (request.cwd / "change.txt").write_text("complete\n")
        return result(spec, request, {"status": "complete", "summary": "Done.", "issues": []})

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Simple change", [{"title": "Small edit", "reviewers": [], "planner": None}])
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "ready"
            assert calls == ["implementer"]
            (Path(project["path"]) / ".harness.toml").write_text('[routing]\nrequired_reviewers = ["codex"]\n')
            with pytest.raises(ConfigError, match="requires review"):
                controller.create_conversation(project["id"], settings={"routing": {"review": "none"}})
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_implementation_and_reviewer_exchange_complete_disagreement_directly(tmp_path):
    calls = []
    review_count = 0
    implementations = 0
    criticism = "A map would remove duplicate keys.\n\nUse a map for this operation."
    objection = "That would lose order and duplicates, which the request requires.\n\nCan we use a list instead?"
    answer = "Yes. Keep the list and handle the empty case before iteration."

    async def runner(spec, request, **kwargs):
        nonlocal review_count, implementations
        calls.append((spec, request))
        if request.role == "implementer":
            implementations += 1
            if implementations == 2:
                assert request.prompt.startswith(criticism)
                return result(spec, request, {"status": "discuss", "summary": objection, "issues": []})
            if implementations == 3:
                assert request.prompt.startswith(answer)
            (request.cwd / "parser.txt").write_text("list\n" if implementations == 3 else "unfinished\n")
            return result(spec, request, {"status": "complete", "summary": "I kept the list.", "issues": []})
        assert request.role == "reviewer"
        review_count += 1
        if review_count == 1:
            data = approved(request, criticism)
            data.update(verdict="changes_requested", findings=["Use a map for this operation."])
        elif review_count == 2:
            assert request.prompt.startswith(objection)
            data = approved(request, answer)
            data.update(verdict="changes_requested")
        else:
            data = approved(request)
        return result(spec, request, data)

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Preserve order and duplicates", [{"title": "Parser", "reviewers": ["codex"]}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert implementations == review_count == 3
            assert not any(request.role == "coordinator" for _, request in calls)
            assert all(request.session_id == "session-codex-reviewer" for _, request in calls if request.role == "reviewer" and request.session_id)
            replies = [row["content"] for row in saved["discussion"] if row["direction"] == "received"]
            assert criticism in replies and objection in replies and answer in replies
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("action", ["steer_task", "resume_task"])
@pytest.mark.parametrize("finishing", [False, True])
@pytest.mark.parametrize("attachment_only", [False, True])
def test_chat_reply_to_required_input_is_saved_and_resumes_work(tmp_path, action, finishing, attachment_only):
    implementations = 0
    task_id = None
    source = None
    answer = "" if attachment_only else "  Keep records for 30 days.\n\nPreserve the existing export format.\n"

    async def runner(spec, request, **kwargs):
        nonlocal implementations
        if request.role == "coordinator":
            if request.schema and "units" in request.schema.get("properties", {}):
                return result(spec, request, {"reply": "I’ll continue with that retention period.", "action": action, "goal": "", "task_id": task_id, "units": []})
            if request.schema:
                return result(spec, request, decision("How many days should records be retained?", "ask_user"))
            return ProviderResult(spec.provider, spec.model or "test-model", request.session_id, "The requested retention period is implemented.", None, 0)
        implementations += 1
        if implementations == 1:
            return result(spec, request, {"status": "blocked", "summary": "The required retention period is not specified.", "issues": []})
        assert answer in request.prompt
        assert source["path"] in request.prompt
        assert Path(source["path"]).read_text() == "30 days; preserve the export format."
        (request.cwd / "retention.txt").write_text("30 days\n")
        return result(spec, request, {"status": "complete", "summary": "The retention period is implemented without changing the export format.", "issues": []})

    async def scenario():
        nonlocal task_id, source
        controller, project = await setup(tmp_path, runner)
        finish_previous = asyncio.Event()
        try:
            chat = controller.create_conversation(project["id"])
            task = await controller.start_task(project["id"], "Implement record retention", [{"title": "Retention", "reviewers": []}], conversation_id=chat["id"])
            task_id = task["id"]
            await controller.wait_idle()
            blocked = controller.task(task_id)
            assert blocked["status"] == "blocked"
            assert blocked["pending_action"]["kind"] == "input"

            uploads = Attachments(controller.data_dir)
            uploaded = uploads.upload("retention.txt", base64.b64encode(b"30 days; preserve the export format.").decode(), "text/plain")
            source = uploads.resolve(uploaded["id"])
            if finishing:
                # The worker is blocked, but its final explanation/cleanup can
                # still be running when the user's reply arrives.
                previous = asyncio.create_task(finish_previous.wait())
                controller._jobs[task_id] = previous
                previous.add_done_callback(lambda _: controller._finished(task_id))
            sent = await controller.send_message(chat["id"], answer, "retention-answer", attachments=[source])
            if finishing:
                for _ in range(100):
                    status = controller.store.one("SELECT status FROM messages WHERE id=?", (sent["message_id"],))["status"]
                    if status == "completed":
                        break
                    await asyncio.sleep(.01)
                assert status == "completed"
                assert controller.task(task_id)["status"] == "queued"
                assert implementations == 1
                finish_previous.set()
            await controller.wait_idle()
            finished = controller.task(task_id)
            assert finished["status"] == "ready", finished["error"]
            assert finished["pending_action"] is None
            assert [row["message"] for row in finished["steering"]] == [answer]
            assert finished["routing"]["steering_attachments"] == {str(finished["steering"][0]["id"]): [source]}
            assert implementations == 2
        finally:
            finish_previous.set()
            await controller.close()
    asyncio.run(scenario())


def test_planner_receives_user_answer_when_its_question_is_resumed(tmp_path):
    plans = 0
    task_id = None
    source = None
    answer = "Use the existing CSV format, including duplicate rows."

    async def runner(spec, request, **kwargs):
        nonlocal plans
        if request.role == "planner":
            plans += 1
            if plans == 1:
                return result(spec, request, {"status": "discuss", "message": "Which import format should this plan support?"})
            assert answer in request.prompt
            assert source["path"] in request.prompt
            assert Path(source["path"]).read_text() == "id\n4\n4\n"
            assert request.session_id == "session-codex-planner"
            return result(spec, request, {"status": "ready", "message": "Keep the existing CSV format and preserve duplicate rows."})
        if request.role == "coordinator":
            if request.schema and "units" in request.schema.get("properties", {}):
                return result(spec, request, {"reply": "I’ll continue with the CSV format.", "action": "resume_task", "goal": "", "task_id": task_id, "units": []})
            if request.schema:
                return result(spec, request, decision("Which import format should be supported?", "ask_user") if plans == 1 else decision())
            return ProviderResult(spec.provider, spec.model or "test-model", request.session_id, "CSV support is ready.", None, 0)
        assert source["path"] in request.prompt
        if request.role == "reviewer":
            return result(spec, request, approved(request))
        (request.cwd / "format.txt").write_text("CSV, preserving duplicates\n")
        return result(spec, request, {"status": "complete", "summary": "The existing CSV format is supported.", "issues": []})

    async def scenario():
        nonlocal task_id, source
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            task = await controller.start_task(project["id"], "Implement import support", [{"title": "Import", "planner": "codex", "implementer": "claude", "reviewers": ["codex"]}], conversation_id=chat["id"])
            task_id = task["id"]
            await controller.wait_idle()
            assert controller.task(task_id)["pending_action"]["kind"] == "input"
            uploads = Attachments(controller.data_dir)
            uploaded = uploads.upload("format.csv", base64.b64encode(b"id\n4\n4\n").decode(), "text/csv")
            source = uploads.resolve(uploaded["id"])
            await controller.send_message(chat["id"], answer, "format-answer", attachments=[source])
            await controller.wait_idle()
            finished = controller.task(task_id)
            assert finished["status"] == "ready", finished["error"]
            assert plans == 2
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_repair_budget_is_a_consultation_checkpoint_not_a_hard_stop(tmp_path):
    implementations = 0
    consultations = 0

    async def runner(spec, request, **kwargs):
        nonlocal implementations, consultations
        if request.role == "coordinator":
            consultations += 1
            assert "Validation result:" in request.prompt
            return result(spec, request, decision("Correct the failed behaviour and continue."))
        implementations += 1
        (request.cwd / "state.txt").write_text("ready" if implementations == 3 else f"attempt-{implementations}")
        return result(spec, request, {"status": "complete", "summary": "Updated the behaviour.", "issues": []})

    async def scenario():
        import sys
        checks = '\n[[validation.checks]]\nargv = ' + json.dumps([sys.executable, "-c", "from pathlib import Path; assert Path('state.txt').read_text() == 'ready'"]) + '\n[policy]\nmax_repairs = 0\n'
        controller, project = await setup(tmp_path, runner, checks)
        try:
            task = await controller.start_task(project["id"], "Reach the required behaviour", [{"title": "Change", "reviewers": []}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert saved["units"][0]["attempts"] == 3
            assert consultations == 2
            assert len([row for row in saved["receipts"] if row["kind"] == "commit"]) == 1
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_quota_wait_keeps_original_sessions_and_automatically_retries(tmp_path):
    calls = []
    available = False

    async def runner(spec, request, **kwargs):
        calls.append((spec, request))
        if request.role == "coordinator":
            return result(spec, request, decision("This review needs the selected model. Wait.", "wait"))
        if request.role == "implementer":
            (request.cwd / "done.txt").write_text("done\n")
            return result(spec, request, {"status": "complete", "summary": "Implemented.", "issues": []})
        if not available:
            raise ProviderBlocked("Usage limit reached", provider=spec.provider, session_id="saved-review")
        assert request.session_id == "saved-review"
        return result(spec, request, approved(request))

    async def scenario():
        nonlocal available
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Keep the required review")
            await controller.wait_idle()
            waiting = controller.task(task["id"])
            assert waiting["status"] == "waiting_for_quota"
            assert waiting["pending_action"]["retry_kind"] == "availability_check"
            assert not [row for row in waiting["receipts"] if row["kind"] == "commit"]
            available = True
            controller._queue_retry(task["id"], now())
            for _ in range(100):
                await asyncio.sleep(0.01)
                if controller.task(task["id"])["status"] == "ready":
                    break
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert saved["pending_action"] is None
            assert len([request for _, request in calls if request.role == "implementer"]) == 1
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_projectless_chat_attachment_and_prompt_overrides_preserve_original_message(tmp_path):
    calls = []

    async def runner(spec, request, **kwargs):
        calls.append(request)
        return result(spec, request, {"reply": "Here is the research.", "action": "none", "goal": "", "task_id": "", "units": []})

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(settings={"instructions": "Session default"})
            attachment = tmp_path / "reference.txt"
            attachment.write_text("Source material")
            original = "  Explore this option.\n\nKeep this wording.\n"
            selected = {"instructions": "This message only", "routing": {"planning": "never", "review": "none"}}
            await controller.send_message(chat["id"], original, "first", prompt_overrides=selected, attachments=[{"path": str(attachment), "name": "reference.txt"}])
            await controller.wait_idle()
            saved = controller.conversation(chat["id"])
            assert saved["project_id"] is None
            assert saved["messages"][0]["content"] == original
            assert saved["messages"][0]["attachments"][0]["path"] == str(attachment)
            assert saved["settings"]["instructions"] == "Session default"
            assert "This message only" in calls[0].prompt and "Session default" not in calls[0].prompt
            assert original in calls[0].prompt and str(attachment) in calls[0].prompt
            with pytest.raises(ControllerError, match="different message"):
                await controller.send_message(chat["id"], original, "first", prompt_overrides={})
            controller.attach_conversation_project(chat["id"], project["id"])
            await controller.send_message(chat["id"], "Continue in this project", "second")
            await controller.wait_idle()
            assert calls[-1].cwd == Path(project["path"])
            assert calls[-1].session_id is None
            assert original in calls[-1].prompt  # Same selected conversation, no summary.
            assert "Session default" in calls[-1].prompt and "This message only" not in calls[-1].prompt
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_live_approval_is_durable_scoped_and_resolved_for_one_exact_action(tmp_path):
    async def runner(spec, request, **kwargs):
        permission = {"request_id": "native-tool-1", "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "git push origin main"}}
        answer = await kwargs["on_permission"](permission)
        assert answer == {"behavior": "allow", "updatedInput": permission["input"]}
        (request.cwd / "approved.txt").write_text("one action\n")
        return result(spec, request, {"status": "complete", "summary": "The approved file is written.", "issues": []})

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Write the requested file", [{"title": "Write file", "reviewers": []}])
            for _ in range(100):
                await asyncio.sleep(.01)
                saved = controller.task(task["id"])
                if saved["status"] == "waiting_for_approval":
                    break
            pending = saved["pending_action"]
            assert pending["live"] is True and pending["kind"] == "tool_approval"
            assert not saved["progress"]["can_resume"]
            assert not (Path(saved["worktree"]) / "approved.txt").exists()
            assert saved["approvals"][0]["request"]["input"] == pending["input"]
            reply = controller.resolve_approval(pending["id"], "allow")
            assert reply["status"] == "allowed"
            assert controller.resolve_approval(pending["id"], "allow")["id"] == reply["id"]
            with pytest.raises(ControllerError, match="already been answered"):
                controller.resolve_approval(pending["id"], "deny")
            await controller.wait_idle()
            finished = controller.task(task["id"])
            assert finished["status"] == "ready", finished["error"]
            assert finished["pending_action"] is None
            assert (Path(finished["worktree"]) / "approved.txt").read_text() == "one action\n"
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_prompt_can_explicitly_clear_a_session_model_pin(tmp_path):
    async def runner(spec, request, **kwargs):
        return result(spec, request, {"reply": "Done.", "action": "none", "goal": "", "task_id": "", "units": []})
    async def scenario():
        controller, project = await setup(tmp_path, runner, '\n[session_options.codex]\nmodels = ["configured-alternative"]\n')
        try:
            chat = controller.create_conversation(project["id"], settings={"providers": {"codex": {"model": "configured-alternative"}}})
            sent = await controller.send_message(chat["id"], "Use automatic model choice for this message", "clear", prompt_overrides={"providers": {"codex": None}})
            await controller.wait_idle()
            snapshot = controller.store.one("SELECT settings_json FROM messages WHERE id=?", (sent["message_id"],))["settings"]
            assert snapshot["settings"]["providers"] == {}
            assert controller.conversation(chat["id"])["settings"]["providers"] == {"codex": {"model": "configured-alternative"}}
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_neon_can_request_fresh_review_and_native_subagents_during_discussion(tmp_path):
    implementations = 0
    reviews = []
    async def runner(spec, request, **kwargs):
        nonlocal implementations
        if request.role == "coordinator":
            return result(spec, request, decision("Use a fresh adversarial review after the correction.", independent_review=True, allow_subagents=True))
        if request.role == "implementer":
            implementations += 1
            assert request.allow_subagents is (implementations > 1)
            (request.cwd / "change.txt").write_text(str(implementations))
            return result(spec, request, {"status": "complete", "summary": "The change is ready.", "issues": []})
        reviews.append(request.session_id)
        data = approved(request)
        if len(reviews) == 1:
            data.update(verdict="changes_requested", summary="Correct the remaining edge case.", findings=["Correct the remaining edge case."])
        return result(spec, request, data, "original-review" if len(reviews) == 1 else "fresh-review")
    async def scenario():
        controller, project = await setup(tmp_path, runner, '\n[policy]\nmax_repairs = 0\n')
        try:
            task = await controller.start_task(project["id"], "Complete the edge cases")
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert reviews == [None, None]
            assert saved["units"][0]["required_reviewers"] == ["codex"]
            assert saved["units"][0]["independent_review"] is True
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("pinned", [False, True])
def test_quota_fallback_requires_equivalent_available_model_and_honours_pins(tmp_path, pinned):
    calls = []
    async def runner(spec, request, **kwargs):
        calls.append((spec.provider, request.role))
        if request.role == "coordinator":
            return result(spec, request, decision("The available Codex model preserves the required reasoning and code-editing quality for this change.", "reroute", quality_preserved=True, implementer="codex", reviewers=["agy"]))
        if request.role == "implementer" and spec.provider == "claude":
            raise ProviderBlocked("Usage limit reached", provider="claude", session_id="saved-claude")
        if request.role == "implementer":
            (request.cwd / "done.txt").write_text("done\n")
            return result(spec, request, {"status": "complete", "summary": "Implemented.", "issues": []})
        return result(spec, request, approved(request))
    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            config = controller._configuration(Path(project["path"]))
            for provider in config["model_catalogue"]["providers"].values():
                provider["status"] = "ready"
                provider["models"][0]["availability"] = "available"
            if pinned:
                config["conversation_settings"] = {"conversation_id": None, "revision": 1, "settings": {"instructions": "", "providers": {}, "routing": {"mode": "manual", "implementer": "claude", "reviewers": ["codex"]}}}
            task = await controller.start_task(project["id"], "Complete the change", _config_snapshot=config)
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == ("waiting_for_quota" if pinned else "ready"), saved["error"]
            assert saved["units"][0]["implementer"] == ("claude" if pinned else "codex")
            assert (("codex", "implementer") in calls) is (not pinned)
            assert calls.count(("claude", "implementer")) == 1
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("failed_role", ["implementer", "planner"])
def test_quota_reroute_keeps_existing_review_when_no_replacement_is_given(tmp_path, failed_role):
    calls = []
    failed_provider = "claude" if failed_role == "implementer" else "codex"

    async def runner(spec, request, **kwargs):
        calls.append((spec.provider, request.role))
        if request.role == "coordinator":
            answer = decision("The plan meets the request.")
            if request.prompt.startswith("Usage limit reached"):
                answer = decision("Use the available subscription model without changing the review stage.", "reroute", quality_preserved=True, **{failed_role: "agy"})
            return result(spec, request, answer)
        if request.role == failed_role and spec.provider == failed_provider:
            raise ProviderBlocked("Usage limit reached", provider=spec.provider, session_id="saved-" + failed_role)
        if request.role == "planner":
            return result(spec, request, {"status": "ready", "message": "Write the requested file."})
        if request.role == "implementer":
            (request.cwd / "done.txt").write_text("done\n")
            return result(spec, request, {"status": "complete", "summary": "The file is ready.", "issues": []})
        return result(spec, request, approved(request))

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            config = controller._configuration(Path(project["path"]))
            for provider in config["model_catalogue"]["providers"].values():
                provider["models"][0]["availability"] = "available"
            unit = {"title": "Write file", "implementer": "claude", "planner": "codex" if failed_role == "planner" else None, "reviewers": ["codex"]}
            task = await controller.start_task(project["id"], "Write the requested file", [unit], _config_snapshot=config)
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert saved["units"][0][failed_role] == "agy"
            assert saved["units"][0]["required_reviewers"] == ["codex"]
            assert calls.count(("codex", "reviewer")) == 1
            assert any(row["kind"] == "review" and row["provider"] == "codex" and row["status"] == "approved" for row in saved["receipts"])
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("replacement_reviewers", [[], ["codex"]])
def test_quota_reroute_cannot_turn_the_reviewer_into_its_own_implementer(tmp_path, replacement_reviewers):
    calls = []

    async def runner(spec, request, **kwargs):
        calls.append((spec.provider, request.role))
        if request.role == "coordinator":
            return result(spec, request, decision("Use Codex for implementation.", "reroute", quality_preserved=True, implementer="codex", reviewers=replacement_reviewers))
        if spec.provider == "claude":
            raise ProviderBlocked("Usage limit reached", provider="claude")
        (request.cwd / "done.txt").write_text("done\n")
        return result(spec, request, {"status": "complete", "summary": "The file is ready.", "issues": []})

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            config = controller._configuration(Path(project["path"]))
            for provider in config["model_catalogue"]["providers"].values():
                provider["models"][0]["availability"] = "available"
            task = await controller.start_task(project["id"], "Write the requested file", [{"title": "Write file", "implementer": "claude", "reviewers": ["codex"]}], _config_snapshot=config)
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "waiting_for_quota", saved["error"]
            assert saved["units"][0]["implementer"] == "claude"
            assert saved["units"][0]["required_reviewers"] == ["codex"]
            assert ("codex", "implementer") not in calls
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("with_plan", [False, True])
def test_quota_replacement_receives_original_plan_or_instructions_once(tmp_path, with_plan):
    instructions = "Write state.txt using the existing output convention.\nKeep the original ordering.\n"
    plan = "Use the existing state format exactly.\nPreserve its documented ordering.\n"
    reroute = "The available Gemini model preserves the required implementation quality."
    correction = "Fix the state value while preserving the agreed approach."
    replacement_calls = []
    reviews = 0

    async def runner(spec, request, **kwargs):
        nonlocal reviews
        if request.role == "planner":
            return result(spec, request, {"status": "ready", "message": plan})
        if request.role == "coordinator":
            answer = decision("The plan meets the request.")
            if request.prompt.startswith("Usage limit reached"):
                answer = decision(reroute, "reroute", quality_preserved=True, implementer="agy", reviewers=["codex"])
            return result(spec, request, answer)
        if request.role == "implementer":
            if spec.provider == "claude":
                raise ProviderBlocked("Usage limit reached", provider="claude", session_id="original-implementation")
            replacement_calls.append(request)
            (request.cwd / "state.txt").write_text("draft\n" if len(replacement_calls) == 1 else "ready\n")
            return result(spec, request, {"status": "complete", "summary": "The state file is ready.", "issues": []}, "replacement-implementation")
        reviews += 1
        data = approved(request)
        if reviews == 1:
            data.update(verdict="changes_requested", summary=correction, findings=[correction])
        return result(spec, request, data)

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            config = controller._configuration(Path(project["path"]))
            for provider in config["model_catalogue"]["providers"].values():
                provider["models"][0]["availability"] = "available"
            unit = {"title": "State file", "instructions": instructions, "planner": "codex" if with_plan else None, "implementer": "claude", "reviewers": ["codex"]}
            task = await controller.start_task(project["id"], "Complete the state file", [unit], _config_snapshot=config)
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert len(replacement_calls) == 2
            fresh, resumed = replacement_calls
            original_context = plan if with_plan else instructions
            assert fresh.session_id is None
            assert fresh.prompt.startswith(reroute + "\n\nRespond and continue the implementation.")
            assert fresh.prompt.count(original_context) == 1
            assert resumed.session_id == "replacement-implementation"
            assert resumed.prompt.startswith(correction + "\n\nRespond and continue the implementation.")
            assert original_context not in resumed.prompt
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_quota_resume_reuses_passed_checks_and_approved_review_for_unchanged_tree(tmp_path):
    import sys
    reviews = []
    available = False
    check_counter = tmp_path / "check-count"
    async def runner(spec, request, **kwargs):
        if request.role == "implementer":
            (request.cwd / "done.txt").write_text("done\n")
            return result(spec, request, {"status": "complete", "summary": "Implemented.", "issues": []})
        reviews.append(spec.provider)
        if spec.provider == "agy" and not available:
            raise ProviderBlocked("Usage limit reached", provider="agy", session_id="saved-agy-review")
        return result(spec, request, approved(request))
    async def scenario():
        nonlocal available
        command = [sys.executable, "-c", "from pathlib import Path; p=Path(" + repr(str(check_counter)) + "); p.write_text(str(int(p.read_text()) + 1) if p.exists() else '1')"]
        controller, project = await setup(tmp_path, runner, '\n[[validation.checks]]\nargv = ' + json.dumps(command) + '\n')
        try:
            task = await controller.start_task(project["id"], "Complete this change", [{"title": "Change", "implementer": "codex", "reviewers": ["claude", "agy"]}])
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "waiting_for_quota"
            available = True
            await controller.resume_task(task["id"])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert check_counter.read_text() == "1"
            assert reviews == ["claude", "agy", "agy"]
            assert len([row for row in saved["receipts"] if row["kind"] == "validation"]) == 1
            assert (await controller.integrate_task(task["id"]))["status"] == "integrated"
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_workspace_credit_exhaustion_reroutes_to_an_independent_provider(tmp_path):
    calls = []
    async def runner(spec, request, **kwargs):
        calls.append((spec.provider, request.role))
        if request.role == "coordinator":
            return result(spec, request, decision("The available Gemini reviewer preserves independent review for this change.", "reroute", quality_preserved=True, implementer="claude", reviewers=["agy"]))
        if request.role == "reviewer" and spec.provider == "codex":
            error = ProviderBlocked("Your workspace is out of credits. Add credits to continue.", provider="codex", session_id="saved-codex")
            error.quota_scope = "provider"
            raise error
        if request.role == "implementer":
            (request.cwd / "done.txt").write_text("done\n")
            return result(spec, request, {"status": "complete", "summary": "Implemented.", "issues": []})
        return result(spec, request, approved(request))
    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            config = controller._configuration(Path(project["path"]))
            for provider in config["model_catalogue"]["providers"].values():
                provider["status"] = "ready"
                provider["models"][0]["availability"] = "available"
            task = await controller.start_task(project["id"], "Complete the change", _config_snapshot=config)
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert saved["units"][0]["implementer"] == "claude"
            assert saved["units"][0]["required_reviewers"] == ["agy"]
            assert calls.count(("claude", "implementer")) == 1
            assert calls.count(("codex", "reviewer")) == 1
            assert calls.count(("agy", "reviewer")) == 1
            assert any(r["kind"] == "review" and r["provider"] == "agy" and r["status"] == "approved" for r in saved["receipts"])
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("astra_model", ["gpt-6.2-astra", "gpt-6.3-astra"])
def test_astra_consults_on_brief_and_sol_reviews_with_separate_session(tmp_path, astra_model):
    calls = []
    plan = "Use the existing schema, preserving its order."
    evidence = "Schema excerpt: id, label"
    builds = 0

    async def runner(spec, request, **kwargs):
        nonlocal builds
        calls.append((spec.model, request.role, request.session_id, request.cwd))
        if request.role == "planner":
            assert spec.model == astra_model and spec.effort == "high"
            assert not request.isolated_workspace and not request.allow_subagents
            assert "consultations" in request.cwd.parts and list(request.cwd.iterdir()) == []
            if request.session_id is None:
                assert "Preserve the schema" in request.prompt
                return result(spec, request, {"status": "discuss", "message": "Provide the schema excerpt."}, "astra-brief")
            assert request.session_id == "astra-brief"
            assert evidence in request.prompt
            return result(spec, request, {"status": "ready", "message": plan})
        if request.role == "coordinator":
            if request.prompt.startswith("Provide the schema excerpt."):
                return result(spec, request, decision(evidence))
            assert request.prompt.startswith(plan)
            return result(spec, request, decision("Accept the plan."))
        if request.role == "implementer":
            builds += 1
            if builds == 1:
                assert request.prompt.startswith(plan)
                (request.cwd / "schema.txt").write_text("id")
                return result(spec, request, {"status": "complete", "summary": "Implemented.", "issues": ["label is missing"]})
            assert "label is missing" in request.prompt
            assert request.session_id is not None
            (request.cwd / "schema.txt").write_text("id,label")
            return result(spec, request, {"status": "complete", "summary": "Both fields are present.", "issues": []})
        assert request.role == "reviewer" and spec.model == "gpt-6.2-sol"
        assert request.session_id is None and request.isolated_workspace
        assert (request.cwd / "schema.txt").read_text() == "id,label"
        return result(spec, request, approved(request))

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            config = controller._configuration(Path(project["path"]))
            config["providers"]["codex"].update(model="gpt-6.2-sol", effort="high")
            config["model_catalogue"]["providers"]["codex"] = {
                "status": "ready", "models": [
                    {"id": name, "label": name, "availability": "available",
                     "efforts": [{"value": "high", "label": "High"}], "default_effort": "high"}
                    for name in (astra_model, "gpt-6.2-sol")
                ]}
            units = [{"title": "Schema", "instructions": "Preserve the schema", "files": ["schema.txt"],
                      "planner": "codex", "implementer": "claude", "reviewers": ["codex"],
                      "models": [{"provider": "codex", "role": "planner", "model": astra_model, "effort": "high"},
                                 {"provider": "codex", "role": "reviewer", "model": "gpt-6.2-sol", "effort": "high"}]}]
            task = await controller.start_task(project["id"], "Preserve both fields", units, _config_snapshot=config)
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert builds == 2
            assert [role for _, role, _, _ in calls] == ["planner", "coordinator", "planner", "coordinator", "implementer", "implementer", "reviewer"]
            assert calls[0][3] == calls[2][3]
            assert saved["units"][0]["role_profiles"]["planner:codex"]["model"] == astra_model
            assert len([r for r in saved["receipts"] if r["kind"] == "commit"]) == 1
            assert any(r["kind"] == "review" and r["details"]["requested_model"] == "gpt-6.2-sol" for r in saved["receipts"])
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_unexpected_changes_cannot_commit_without_scope_acceptance(tmp_path):
    async def runner(spec, request, **kwargs):
        if request.role == "implementer":
            (request.cwd / "allowed.txt").write_text("requested")
            (request.cwd / "unrelated.txt").write_text("unsolicited")
            return result(spec, request, {"status": "complete", "summary": "Done.", "issues": []})
        if request.role == "coordinator":
            assert "unrelated.txt" in request.prompt
            return result(spec, request, decision("The new file requires owner authority.", "ask_user"))
        pytest.fail("The controller must not review or commit the unapproved scope.")

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Write allowed.txt",
                [{"title": "Allowed change", "files": ["allowed.txt"], "reviewers": []}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "blocked"
            assert saved["pending_action"]["kind"] == "input"
            assert not any(r["kind"] == "commit" for r in saved["receipts"])
            assert (Path(saved["worktree"]) / "unrelated.txt").is_file()
            assert not (Path(project["path"]) / "unrelated.txt").exists()
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_account_exhaustion_does_not_invoke_another_model_for_later_role(tmp_path):
    calls = []

    async def runner(spec, request, **kwargs):
        calls.append((spec.provider, request.role))
        if request.role == "coordinator":
            if "reached a usage limit" in request.prompt:
                if ("codex", "reviewer") in calls:
                    pytest.fail("The exhausted Codex reviewer was invoked.")
                if "The reviewer provider codex" in request.prompt:
                    return result(spec, request, decision("Use Gemini for review.", "reroute", quality_preserved=True, reviewers=["agy"]))
                return result(spec, request, decision("Use Gemini to complete planning.", "reroute", quality_preserved=True, planner="agy"))
            return result(spec, request, decision())
        if request.role == "planner":
            if spec.provider == "codex":
                error = ProviderBlocked("Your workspace is out of credits.", provider="codex")
                error.quota_scope = "provider"
                raise error
            return result(spec, request, {"status": "ready", "message": "Write the requested file."})
        if request.role == "implementer":
            (request.cwd / "done.txt").write_text("done")
            return result(spec, request, {"status": "complete", "summary": "Done.", "issues": []})
        assert spec.provider == "agy"
        return result(spec, request, approved(request))

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            config = controller._configuration(Path(project["path"]))
            for provider in config["model_catalogue"]["providers"].values():
                provider["models"][0]["availability"] = "available"
            task = await controller.start_task(project["id"], "Write file", [{"title": "Write file", "planner": "codex", "implementer": "claude", "reviewers": ["codex"]}], _config_snapshot=config)
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert calls.count(("codex", "planner")) == 1
            assert ("codex", "reviewer") not in calls
            assert ("agy", "reviewer") in calls
        finally:
            await controller.close()
    asyncio.run(scenario())


def fixture_dissect(tmp_path, data_dir, failure=None):
    """Use a real subprocess and Git snapshots, without depending on host skills."""
    from ai_orchestrator.harness.dissect import Dissect
    skills = tmp_path / "skills"
    script = """
import argparse, json, os, subprocess, sys
from pathlib import Path
parser = argparse.ArgumentParser()
for name in ('root', 'mode', 'base', 'intent-file', 'output', 'caller-pid'):
    parser.add_argument('--' + name, required=True)
parser.add_argument('--timeout', type=int)
a = parser.parse_args()
assert 'AI_REVIEW_APPROVED_PLANS' not in os.environ
head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=a.root, text=True).strip()
counter = Path(__file__).parent.parent / 'calls.txt'
with counter.open('a') as f:
    f.write(a.mode + '\\n')
if failure and (a.timeout is None or failure == 'always'):
    Path(a.output).write_text('partial')
    if failure == 'stage':
        subprocess.check_call(['git', 'add', 'README.md'], cwd=a.root)
    if failure == 'unrelated':
        sys.exit(124)
    print(f'review context construction exceeded {a.timeout or 300} seconds', file=sys.stderr)
    sys.exit(124)
if failure:
    assert a.timeout == 900 and not Path(a.output).exists()
Path(a.output).write_text(json.dumps({
    'schema_version': '1.2', 'mode': a.mode,
    'scope': {'head': head, 'base': a.base, 'files': ['README.md']},
    'intent': Path(a.intent_file).read_text(),
    'repository': {'languages': ['python'], 'frameworks': []},
    'behavioural_units': [], 'candidates': [],
    'coverage': {'test-integrity': {'state': 'Not verified'}},
    'test_evidence': {'state': 'Not verified'}, 'limitations': ['Runtime evidence not collected.'],
}))
"""
    for mode in ("diff", "full"):
        skill = skills / ("dissect-" + mode)
        (skill / "reference").mkdir(parents=True)
        (skill / "scripts").mkdir()
        (skill / "SKILL.md").write_text("Installed " + mode + " skill.")
        (skill / "reference/review-workflow.md").write_text("Verify the evidence.")
        (skill / "scripts/build_review_context.py").write_text(f"failure = {failure!r}\n" + script)
    return Dissect(data_dir, (skills,))


def test_dissect_cache_binds_scope_revision_index_intent_and_skill(tmp_path):
    from ai_orchestrator.harness.dissect import DissectError
    async def scenario():
        root = repo(tmp_path / "project")
        (root / "README.md").write_text("Updated.\n")
        dissect = fixture_dissect(tmp_path, tmp_path / "data")
        cancel = asyncio.Event()
        first = await dissect.collect(root, "owner", "Original request", cancel, base="HEAD")
        second = await dissect.collect(root, "owner", "Original request", cancel, base="HEAD")
        assert not first.cached and second.cached and first.path == second.path
        assert first.digest == second.digest
        assert "Not verified" in first.prompt()
        assert first.path.is_relative_to(tmp_path / "data")
        first.verify(root)
        git(root, "add", "README.md")
        assert candidate(root).fingerprint == first.fingerprint
        with pytest.raises(DissectError, match="revision changed"):
            first.verify(root)
        indexed = await dissect.collect(root, "owner", "Original request", cancel, base="HEAD")
        assert not indexed.cached and indexed.index != first.index
        intent = await dissect.collect(root, "owner", "New request", cancel, base="HEAD")
        assert not intent.cached and intent.path != indexed.path
        (dissect.skill("diff") / "reference/review-workflow.md").write_text("Updated canonical rules.")
        revised = await dissect.collect(root, "owner", "New request", cancel, base="HEAD")
        assert not revised.cached and revised.path != intent.path
        full = await dissect.collect(root, "owner", "New request", cancel, mode="full")
        assert full.mode == "full" and full.base == ""
        assert (dissect.skill("diff") / "calls.txt").read_text().splitlines() == ["diff"] * 4
        assert (dissect.skill("full") / "calls.txt").read_text().splitlines() == ["full"]
        with pytest.raises(DissectError, match="requested review base"):
            await dissect.collect(root, "owner", "New request", cancel, base="nonexistent-ref")
        full.path.write_text("changed")
        with pytest.raises(DissectError, match="report changed"):
            full.verify(root)
        regenerated = await dissect.collect(root, "owner", "New request", cancel, mode="full")
        assert not regenerated.cached
    asyncio.run(scenario())


def test_dissect_prepares_once_for_multiple_reviewers_and_records_receipts(tmp_path):
    reviews = []
    workers = []
    async def runner(spec, request, **kwargs):
        if request.role == "implementer":
            workers.append(request)
            (request.cwd / "README.md").write_text("Improved.")
            return result(spec, request, {"status": "complete", "summary": "Implemented.", "issues": []})
        assert request.role == "reviewer"
        assert "Dissect review evidence" in request.prompt
        assert "dissect-diff" in request.prompt
        assert len(request.review_evidence_paths) == 3
        evidence = request.review_evidence_paths[0]
        payload = json.loads(evidence.read_text())
        assert payload["mode"] == "diff"
        assert payload["intent"] == "Update README as requested."
        assert payload["scope"]["base"] == git(request.cwd, "rev-parse", "HEAD").decode().strip()
        reviews.append(evidence)
        return result(spec, request, approved(request))
    async def scenario():
        controller, project = await setup(tmp_path, runner)
        controller.dissect = fixture_dissect(tmp_path, controller.data_dir, None)
        try:
            task = await controller.start_task(project["id"], "Update README as requested.",
                [{"title": "README", "implementer": "claude", "reviewers": ["codex", "agy"]}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert len(reviews) == 2 and reviews[0] == reviews[1]
            receipts = [row for row in saved["receipts"] if row["kind"] == "review"]
            assert len(receipts) == 2
            assert all(row["details"]["dissect"]["skill"] == "dissect-diff" for row in receipts)
            assert receipts[0]["details"]["dissect"]["sha256"] == receipts[1]["details"]["dissect"]["sha256"]
            assert len(workers) == 1
            assert (controller.dissect.skill("diff") / "calls.txt").read_text().splitlines() == ["diff"]
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["unrelated", "configured"])
def test_dissect_timeout_respects_limits_and_other_failures(tmp_path, failure):
    from ai_orchestrator.harness.dissect import DissectError, DissectTimeout
    async def scenario():
        root = repo(tmp_path / "project")
        (root / "README.md").write_text("Updated.\n")
        if failure == "configured":
            (root / ".ai-review").mkdir()
            (root / ".ai-review/local.json").write_text(json.dumps({
                "review_options": {"analysis_limits": {"context_timeout_seconds": 300}},
            }))
        dissect = fixture_dissect(tmp_path, tmp_path / "data", failure)
        cancel = asyncio.Event()
        with pytest.raises(DissectTimeout if failure == "configured" else DissectError):
            await dissect.collect(root, "owner", "Review", cancel, base="HEAD")
        assert (dissect.skill("diff") / "calls.txt").read_text().splitlines() == ["diff"]
        assert not list((tmp_path / "data").rglob("context.json"))
    asyncio.run(scenario())


def test_dissect_timeout_falls_back_to_direct_review(tmp_path):
    async def runner(spec, request, **kwargs):
        if request.role == "implementer":
            (request.cwd / "README.md").write_text("Improved.")
            return result(spec, request, {"status": "complete", "summary": "Implemented.", "issues": []})
        if request.role == "reviewer":
            return result(spec, request, approved(request))
        return ProviderResult(spec.provider, spec.model or "test", request.session_id, "Done.", None, 0)
    async def scenario():
        controller, project = await setup(tmp_path, runner)
        controller.dissect = fixture_dissect(tmp_path, controller.data_dir, "always")
        try:
            chat = controller.create_conversation(project["id"])
            task = await controller.start_task(project["id"], "Update README.",
                [{"title": "README", "implementer": "claude", "reviewers": ["codex"]}], conversation_id=chat["id"])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert any(row["kind"] == "dissect" and row["status"] == "skipped_timeout" for row in saved["receipts"])
            assert any(row["kind"] == "review" and row["status"] == "approved" for row in saved["receipts"])
            assert (controller.dissect.skill("diff") / "calls.txt").read_text().splitlines() == ["diff"]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_dissect_stall_detection_raises_timeout_and_stops_wedged_process(tmp_path):
    from ai_orchestrator.harness.dissect import Dissect, DissectTimeout
    async def scenario():
        root = repo(tmp_path / "project")
        (root / "README.md").write_text("Updated.\n")
        skills = tmp_path / "skills"
        skill = skills / "dissect-diff"
        (skill / "reference").mkdir(parents=True)
        (skill / "scripts").mkdir(parents=True)
        (skill / "SKILL.md").write_text("# Dissect\n")
        (skill / "reference/review-workflow.md").write_text("# Workflow\n")
        (skill / "scripts/build_review_context.py").write_text("import time\ntime.sleep(30)\n")
        dissect = Dissect(tmp_path / "data", (skills,), stall_seconds=0.4, stall_poll_seconds=0.1)
        with pytest.raises(DissectTimeout, match="stalled with no CPU or output progress"):
            await dissect.collect(root, "owner", "Review", asyncio.Event(), base="HEAD")
    asyncio.run(scenario())


@pytest.mark.parametrize("scope", ["full", "diff"])
def test_standalone_review_selects_dissect_and_is_read_only(tmp_path, scope):
    calls = []
    async def runner(spec, request, **kwargs):
        calls.append(request)
        if request.schema:
            return result(spec, request, {"reply": "", "action": "review", "goal": "", "task_id": "",
                           "units": [], "review_scope": scope, "review_base": "HEAD"})
        assert request.role == "coordinator"
        assert "dissect-" + scope in request.prompt
        assert len(request.review_evidence_paths) == 3
        payload = json.loads(request.review_evidence_paths[0].read_text())
        assert payload["mode"] == scope
        assert payload["intent"] == "Review the repository."
        return ProviderResult(spec.provider, spec.model or "test", request.session_id, "Verified review findings.", None, 0)
    async def scenario():
        controller, project = await setup(tmp_path, runner)
        controller.dissect = fixture_dissect(tmp_path, controller.data_dir)
        try:
            root = Path(project["path"])
            initial = candidate(root)
            chat = controller.create_conversation(project["id"])
            await controller.send_message(chat["id"], "Review the repository.", "review-message")
            await controller.wait_idle()
            assert len(calls) == 2
            assert any(row["content"] == "Verified review findings." for row in controller.conversation(chat["id"])["messages"])
            assert candidate(root) == initial
            assert not controller.tasks(project["id"])
            assert (controller.dissect.skill(scope) / "calls.txt").read_text().splitlines() == [scope]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_missing_dissect_blocks_review_and_preserves_implementation(tmp_path):
    from ai_orchestrator.harness.dissect import Dissect
    async def runner(spec, request, **kwargs):
        assert request.role == "implementer"
        (request.cwd / "README.md").write_text("Improved.")
        return result(spec, request, {"status": "complete", "summary": "Implemented.", "issues": []})
    async def scenario():
        controller, project = await setup(tmp_path, runner)
        controller.dissect = Dissect(controller.data_dir, (tmp_path / "missing",))
        try:
            task = await controller.start_task(project["id"], "Update README.",
                [{"title": "README", "implementer": "claude", "reviewers": ["codex"]}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "blocked"
            assert "Install the dissect-diff skill" in saved["error"]
            assert not any(row["kind"] == "commit" for row in saved["receipts"])
            assert (Path(saved["worktree"]) / "README.md").read_text() == "Improved."
            assert (Path(project["path"]) / "README.md").read_text() == "Fixture.\n"
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("message", [
    "Hey, how is this thing going?",
    "How's it going?",
    "Is it still running?",
    "What exactly is being done right now?",
    "Could you give me a progress update?",
    "How much is left?",
    "Why is it taking so long?",
    "What's actually going on?",
    "Why did you stop though?",
    "What the fuck is actually going on?",
    "What the hell is going on right now?",
    "¿Qué está pasando?",
    "¿Qué está ocurriendo ahora mismo?",
    "Que pasa?",
    "O que está acontecendo?",
    "O que tá acontecendo agora?",
    "O que está a acontecer?",
    "How is the current task progressing? This is a read-only status enquiry. Do not steer, interrupt or change the ongoing work.",
])
def test_clear_progress_enquiries(message):
    from ai_orchestrator.harness.activity import progress_enquiry
    assert progress_enquiry(message)


@pytest.mark.parametrize("message", [
    "How is it going? Also restart it.",
    "Why did you stop though? Resume it.",
    "Give me a progress update and then implement the other changes.",
    "Continue the task.",
    "Yes, use the alternative.",
    "What happened?",
    "What the fuck is actually going on? Resume it.",
    "¿Qué está pasando? Continúa.",
    "O que está acontecendo? Aprova isso.",
    "¿Qué está pasando con la implementación?",
    "O que está acontecendo no outro projeto?",
    "What the hell is going on with the deployment?",
])
def test_progress_enquiries_never_capture_mixed_instructions(message):
    from ai_orchestrator.harness.activity import progress_enquiry
    assert not progress_enquiry(message)


@pytest.mark.parametrize("phase", ["implementer", "coordinator"])
def test_progress_enquiries_do_not_interrupt_active_calls(tmp_path, phase):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def runner(spec, request, **kwargs):
            calls.append(request)
            if request.role == "status":
                assert request.session_id is None and not request.schema
                assert request.cwd != Path(project["path"])
                assert '"active_calls"' in request.prompt
                assert "Reading project files" in request.prompt
                assert '"recent_checks"' in request.prompt
                return ProviderResult(spec.provider, spec.model, "separate-status", "The worker is reading project files. The first increment is unfinished.", None, 0)
            if request.role == phase and (phase == "implementer" or request.schema and "message" in request.schema["properties"]):
                kwargs["on_event"]({"event": "step_update", "step_update": {"tool_info": {"name": "read_file"}}} if spec.provider == "agy" else {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read"}]}})
                entered.set()
                await release.wait()
                assert not kwargs["cancel_event"].is_set()
            if request.role == "planner":
                return result(spec, request, {"status": "ready", "message": "Implement the change."})
            if request.role == "coordinator":
                if request.schema and "message" in request.schema["properties"]:
                    return result(spec, request, decision())
                if request.schema:
                    if request.prompt.endswith("Explain the architecture"):
                        assert '"active_calls"' in request.prompt
                        assert "Treat last_worker_report as reported evidence" in request.prompt
                    return result(spec, request, {"reply": "Here is the answer.", "action": "none", "goal": "", "task_id": "", "units": []})
                return ProviderResult(spec.provider, spec.model, request.session_id or "summary", "Completed.", None, 0)
            if request.role == "implementer":
                (request.cwd / "change.txt").write_text("Complete.")
                return result(spec, request, {"status": "complete", "summary": "Implemented.", "issues": []})
            return result(spec, request, approved(request))
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            await controller.send_message(chat["id"], "Hello", "initial")
            await controller.wait_idle()
            task = await controller.start_task(project["id"], "Implement change",
                [{"title": "Core change", "planner": "codex" if phase == "coordinator" else None,
                  "implementer": "claude", "reviewers": ["codex"]}], conversation_id=chat["id"])
            await asyncio.wait_for(entered.wait(), 5)
            if phase == "coordinator":
                assert controller._conversation_locks[chat["id"]].locked()
            ordinary = await controller.send_message(chat["id"], "Explain the architecture", "ordinary")
            if phase == "implementer":
                # Wait only for the ordinary chat turn, not the held worker.
                for _ in range(100):
                    if controller.store.one("SELECT status FROM messages WHERE id=?", (ordinary["message_id"],))["status"] == "completed":
                        break
                    await asyncio.sleep(.01)
            before = controller.task(task["id"])
            session = controller.conversation(chat["id"])["session_id"]
            count = len(calls)
            response = await asyncio.wait_for(controller.send_message(chat["id"], "What the fuck is actually going on?" if phase == "implementer" else "¿Qué está pasando?", "status"), 1)
            assert response["status"] == "processing"
            await asyncio.wait_for(controller._jobs[f"message:{response['message_id']}"], 2)
            messages = controller.conversation(chat["id"])["messages"]
            assert messages[-1]["role"] == "assistant"
            assert "worker is reading project files" in messages[-1]["content"]
            assert controller.task(task["id"]) == before
            assert controller.conversation(chat["id"])["session_id"] == session
            assert len(calls) == count + 1
            again = await controller.send_message(chat["id"], "What the fuck is actually going on?" if phase == "implementer" else "¿Qué está pasando?", "status")
            assert again["message_id"] == response["message_id"] and again["status"] == "completed"
            assert controller.conversation(chat["id"])["messages"] == messages
            release.set()
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "ready"
            assert controller.store.one("SELECT status FROM messages WHERE id=?", (ordinary["message_id"],))["status"] == "completed"
        finally:
            release.set()
            await controller.close()
    asyncio.run(scenario())


def test_coordinator_blocker_is_published_once_without_resummarising(tmp_path):
    explanation = "Waiting for your decision.\n\n### What is ready\n**The changes are saved.**"
    calls = []
    async def runner(spec, request, **kwargs):
        calls.append(request)
        if request.role == "status":
            from ai_orchestrator.harness.providers import ProviderError
            raise ProviderError("Login unavailable")
        if request.role == "implementer":
            return result(spec, request, {"status": "discuss", "summary": "Signing is blocked.", "issues": ["Need approval."]})
        if request.role == "coordinator" and request.schema and "message" in request.schema["properties"]:
            return result(spec, request, decision(explanation, "ask_user"))
        if request.role == "coordinator" and request.schema:
            return result(spec, request, {"reply": "I'll coordinate the work.", "action": "none", "goal": "", "task_id": "", "units": []})
        pytest.fail("A user-ready coordinator decision must not trigger a second summary call.")
    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            await controller.send_message(chat["id"], "Start the conversation", "initial")
            await controller.wait_idle()
            task = await controller.start_task(project["id"], "Implement change",
                [{"title": "Core change", "implementer": "claude", "reviewers": []}], conversation_id=chat["id"])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "blocked" and saved["pending_action"]["kind"] == "input"
            assert saved["error"] == explanation
            messages = controller.conversation(chat["id"])["messages"]
            assert len(messages) == 3
            assert messages[-1]["role"] == "assistant"
            assert messages[-1]["content"] == explanation and messages[-1]["status"] == "completed"
            assert not any(event["type"] == "conversation.summarised" for event in controller.events(task_id=task["id"]))
            count = len(calls)
            response = await controller.send_message(chat["id"], "Why did it stop?", "progress")
            await asyncio.wait_for(controller._jobs[f"message:{response['message_id']}"], 2)
            assert controller.task(task["id"]) == saved
            assert len(calls) == count + 1
            status = controller.conversation(chat["id"])["messages"][-1]
            assert "Blocked. 0 of 1 increments accepted." in status["content"]
            assert "Waiting for your decision." in status["content"]
            assert "No active worker call" in status["content"]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_progress_enquiry_preserves_live_approval(tmp_path):
    async def runner(spec, request, **kwargs):
        if request.role == "status":
            from ai_orchestrator.harness.providers import ProviderError
            raise ProviderError("Login unavailable")
        if request.role == "coordinator":
            return ProviderResult(spec.provider, spec.model, request.session_id or "summary", "Completed.", None, 0)
        answer = await kwargs["on_permission"]({"request_id": "native-progress-test", "subtype": "can_use_tool",
            "tool_name": "Bash", "input": {"command": "git push origin main"}})
        assert answer["behavior"] == "allow"
        (request.cwd / "approved.txt").write_text("approved")
        return result(spec, request, {"status": "complete", "summary": "Done.", "issues": []})
    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            task = await controller.start_task(project["id"], "Write file", [{"title": "Write file", "reviewers": []}], conversation_id=chat["id"])
            for _ in range(100):
                await asyncio.sleep(.01)
                before = controller.task(task["id"])
                if before["status"] == "waiting_for_approval":
                    break
            assert before["pending_action"]["live"] is True
            response = await controller.send_message(chat["id"], "O que está acontecendo?", "progress")
            assert response["status"] == "processing"
            await asyncio.wait_for(controller._jobs[f"message:{response['message_id']}"], 2)
            assert controller.task(task["id"]) == before
            message = controller.conversation(chat["id"])["messages"][-1]["content"]
            assert "Waiting for approval" in message and "not actively implementing" in message
            controller.resolve_approval(before["pending_action"]["id"], "allow")
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "ready"
        finally:
            await controller.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("case", ["recovered", "spent", "unavailable", "twice", "progress"])
def test_gemini_retries_only_empty_auth_failure_once(tmp_path, monkeypatch, case):
    from ai_orchestrator.harness import controller as module
    from ai_orchestrator.harness.providers import ProviderError
    calls, probes = [], []

    async def probe(executable, cancel, delays):
        probes.append(delays)
        return case != "unavailable"

    async def runner(spec, request, **kwargs):
        calls.append(request)
        if len(calls) == 1 or case == "twice":
            detail = "authentication failed or timed out"
            events = [{"event": "result", "result": {
                "status": "ERROR", "response": "", "conversation_id": "", "error": detail,
                "num_turns": 0, "usage": {"total_tokens": int(case == "spent")},
            }}]
            if case == "progress":
                events.insert(0, {"event": "step_update"})
            raise ProviderError(detail, provider="agy", raw_events=events)
        (request.cwd / "README.md").write_text("Updated.")
        return result(spec, request, {"status": "complete", "summary": "Done.", "issues": []})

    async def scenario():
        monkeypatch.setattr(module, "_gemini_available", probe)
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Update README.",
                [{"title": "README", "implementer": "agy", "reviewers": []}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == ("ready" if case == "recovered" else "blocked"), saved["error"]
            assert len(probes) == (0 if case in {"spent", "progress"} else 1)
            assert len(calls) == (2 if case in {"recovered", "twice"} else 1)
            assert calls[0] is calls[-1]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_gemini_login_probe_stops_on_cancel(monkeypatch):
    from ai_orchestrator.harness import controller as module
    async def scenario():
        cancel = asyncio.Event()
        cancel.set()
        with pytest.raises(asyncio.CancelledError):
            await module._gemini_available("unavailable", cancel, (60,))
    asyncio.run(scenario())


def test_missing_worker_login_allows_adaptive_replacement_with_review(tmp_path):
    visits = []
    async def runner(spec, request, **kwargs):
        visits.append((spec.provider, request.role))
        if request.role == "coordinator":
            assert "subscription login" in request.prompt
            return result(spec, request, decision("Use Gemini for this edit.", "reroute",
                          implementer="agy", quality_preserved=True))
        if request.role == "implementer":
            if spec.provider == "claude":
                error = ProviderBlocked("Login unavailable", provider="claude")
                error.login_unavailable = True
                raise error
            (request.cwd / "README.md").write_text("Updated.")
            return result(spec, request, {"status": "complete", "summary": "Updated.", "issues": []})
        return result(spec, request, approved(request))

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            config = controller._configuration(Path(project["path"]))
            for profile in config["model_catalogue"]["providers"].values():
                profile["models"][0]["availability"] = "available"
            task = await controller.start_task(project["id"], "Update README.",
                [{"title": "README", "implementer": "claude", "reviewers": ["codex"]}], _config_snapshot=config)
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert visits == [("claude", "implementer"), ("agy", "coordinator"),
                              ("agy", "implementer"), ("codex", "reviewer")]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_status_snapshot_uses_only_visible_native_worker_updates():
    from ai_orchestrator.harness.activity import activity_detail
    assert activity_detail("claude", {"type": "assistant", "message": {"content": [
        {"type": "thinking", "thinking": "private reasoning"},
        {"type": "text", "text": "Checking fee allocation against the latest fixtures."},
    ]}}) == "Checking fee allocation against the latest fixtures."
    assert activity_detail("claude", {"type": "user", "message": {"content": [
        {"type": "tool_result", "content": "private command output"},
    ]}}) is None
    assert activity_detail("codex", {"type": "item.completed", "item": {
        "type": "reasoning", "text": "private reasoning",
    }}) is None
    assert activity_detail("codex", {"type": "item.completed", "item": {
        "type": "agent_message", "text": "Finished the regression tests.",
    }}) == "Finished the regression tests."


def test_in_worktree_tools_auto_approve_and_publish_respects_confirm_gate(tmp_path):
    async def runner(spec, request, **kwargs):
        write = {"request_id": "w1", "subtype": "can_use_tool", "tool_name": "Write",
                 "input": {"file_path": str(request.cwd / "auto.txt"), "content": "ok\n"}}
        bash = {"request_id": "b1", "subtype": "can_use_tool", "tool_name": "Bash",
                "input": {"command": "pytest -q"}}
        assert (await kwargs["on_permission"](write))["behavior"] == "allow"
        assert (await kwargs["on_permission"](bash))["behavior"] == "allow"
        (request.cwd / "auto.txt").write_text("ok\n")
        return result(spec, request, {"status": "complete", "summary": "Done.", "issues": []})

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Write auto.txt", [{"title": "Write", "reviewers": []}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert saved["approvals"] == []
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_coordinator_consult_action_routes_query_to_specialist(tmp_path):
    calls = []
    async def runner(spec, request, **kwargs):
        calls.append((spec.provider, request.role, request.prompt))
        if request.role == "coordinator" and request.schema:
            return result(spec, request, {
                "reply": "", "action": "consult", "goal": "", "task_id": "", "units": [],
                "consult": {"provider": "codex", "question": "Compare option A vs option B."},
            })
        if spec.provider == "codex":
            return ProviderResult(spec.provider, "gpt-6.2-astra", "consult-1", "Option A avoids lock contention.", None, 0)
        assert "Option A avoids lock contention." in request.prompt
        return ProviderResult(spec.provider, spec.model or "neon", request.session_id, "Go with Option A to avoid lock contention.", None, 0)

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            await controller.send_message(chat["id"], "Should we pick option A or B?", "consult-1")
            await controller.wait_idle()
            messages = controller.conversation(chat["id"])["messages"]
            assert any(m["role"] == "assistant" and "Option A" in m["content"] for m in messages)
            assert any(p == "codex" and r == "planner" for p, r, _ in calls)
            assert not controller.tasks(project["id"])
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_task_level_planning_splits_into_straight_increments(tmp_path):
    implemented = []
    async def runner(spec, request, **kwargs):
        if request.role == "planner":
            return result(spec, request, {"status": "ready", "message": "Step 1: core. Step 2: tests."})
        if request.role == "coordinator":
            return result(spec, request, decision(
                "Split into two straight increments.",
                "continue",
                split_units=[
                    {"title": "Core", "instructions": "Add core.txt", "complexity": "simple", "files": ["core.txt"], "checks": [], "implementer": "claude", "reviewers": [], "routing_reason": "First increment"},
                    {"title": "Tests", "instructions": "Add test.txt", "complexity": "simple", "files": ["test.txt"], "checks": [], "implementer": "claude", "reviewers": [], "routing_reason": "Second increment"},
                ],
            ))
        if request.role == "implementer":
            filename = "core.txt" if "core.txt" in request.prompt else "test.txt"
            implemented.append(filename)
            (request.cwd / filename).write_text("ok\n")
            return result(spec, request, {"status": "complete", "summary": f"Added {filename}.", "issues": []})
        return result(spec, request, approved(request))

    async def scenario():
        controller, project = await setup(tmp_path, runner)
        try:
            task = await controller.start_task(project["id"], "Build feature", [{"title": "Plan feature", "planner": "codex", "reviewers": []}])
            await controller.wait_idle()
            saved = controller.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert len(saved["units"]) == 2
            assert implemented == ["core.txt", "test.txt"]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_existing_validation_route_edit_reroutes_paused_task(tmp_path):
    from ai_orchestrator.harness.validation import route_checks, routes
    project = str(tmp_path / "proj")
    toml = tmp_path / "validation.toml"
    toml.write_text(f'[[routes]]\nproject="{project}"\nargv=["pytest"]\nenvironment="linux"\nrunner=["/usr/bin/true"]\n')
    first = routes(tmp_path, project)
    first_key = next(iter(first))
    task = {
        "unit_index": 0,
        "config": {"validation": {"checks": [], "discover": True}},
        "units": [{"status": "implementing", "files": [], "checks": [{"argv": ["pytest"], "cwd": ".", "environment": "linux", "route": first_key}]}],
    }
    toml.write_text(f'[[routes]]\nproject="{project}"\nargv=["pytest"]\nenvironment="linux-2"\nrunner=["/bin/echo"]\n')
    second = routes(tmp_path, project)
    second_key = next(iter(second))
    assert first_key != second_key
    changed = route_checks(task, second)
    assert changed == [0]
    assert task["units"][0]["checks"][0]["route"] == second_key
    assert task["units"][0]["checks"][0]["environment"] == "linux-2"


def test_snapshot_check_rejects_world_writable_directory(tmp_path):
    import io, os
    from ai_orchestrator.harness.snapshot_check import run as run_snapshot
    insecure = tmp_path / "public"
    insecure.mkdir()
    os.chmod(insecure, 0o777)
    try:
        with pytest.raises(ConfigError, match="group- or world-writable"):
            run_snapshot({"directory": str(insecure), "argv": ["/usr/bin/true"]}, "a" * 40, io.BytesIO(b""))
    finally:
        os.chmod(insecure, 0o700)

