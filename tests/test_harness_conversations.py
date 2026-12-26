"""Chat preferences are durable, isolated and snapshotted before provider work."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from ai_orchestrator.harness.config import ConfigError
from ai_orchestrator.harness.controller import Controller, ControllerError
from ai_orchestrator.harness.providers import ProviderBlocked, ProviderResult
from ai_orchestrator.harness.store import encode, now
from ai_orchestrator.harness.workspaces import candidate, git


def repository(root: Path) -> Path:
    root.mkdir()
    for args in (("init", "-b", "main"), ("config", "user.name", "Chat Test"), ("config", "user.email", "chat@example.invalid")):
        git(root, *args)
    (root / "README.md").write_text("Fixture.\n")
    git(root, "add", "--", "README.md")
    git(root, "commit", "-m", "initial")
    return root


class Runner:
    def __init__(self):
        self.calls = []
        self.entered = None
        self.release = None
        self.start_work = False
        self.implementations = 0

    async def __call__(self, spec, request, **kwargs):
        self.calls.append((spec, request))
        session = request.session_id or f"session-{len(self.calls)}"
        if request.role == "coordinator" and request.schema:
            if self.entered:
                self.entered.set()
                await self.release.wait()
            data = {"reply": "I’ll make the change.", "action": "start_task" if self.start_work else "none", "goal": "Complete the requested change" if self.start_work else "", "task_id": "", "units": []}
            if self.start_work:
                # Deliberately different from the first manual chat settings.
                data["units"] = [{"title": "Complete change", "instructions": "Add the requested behaviour", "complexity": "simple", "files": [], "checks": [], "implementer": "claude", "reviewers": ["codex"], "routing_reason": "The coordinator proposed its preferred pair."}]
        elif request.role == "implementer":
            self.implementations += 1
            (request.cwd / f"change-{self.implementations}.txt").write_text("Complete change.\n")
            data = {"status": "complete", "summary": "Implemented.", "issues": []}
        elif request.role == "reviewer":
            data = {"verdict": "approved", "summary": "Reviewed the complete change.", "findings": [], "limitations": [], "reviewed_files": list(candidate(request.cwd).files)}
        else:
            data = None
        return ProviderResult(spec.provider, spec.model, session, json.dumps(data) if data else "The change is ready.", data, 0)


async def setup(tmp_path: Path, runner=None):
    configuration = tmp_path / "config.toml"
    configuration.write_text('''[policy]
max_repairs = 0
[validation]
discover = false
[providers.agy]
model = "gemini-4-hydrogen-high"
[providers.codex]
model = "gpt-6-luna"
effort = "max"
[providers.claude]
model = "opus"
[session_options.codex]
efforts = ["high"]
''')
    controller = Controller(tmp_path / "data", configuration, runner=runner or Runner())
    await controller.start()
    project = controller.register_project(str(repository(tmp_path / "project")))
    return controller, project


def manual(author="codex", reviewer="claude", instructions=""):
    return {"routing": {"mode": "manual", "implementer": author, "reviewers": [reviewer]}, "instructions": instructions}


def test_chat_creation_is_atomic_idempotent_and_isolated(tmp_path):
    async def scenario():
        controller, project = await setup(tmp_path)
        try:
            with pytest.raises(ConfigError, match="independent"):
                controller.create_conversation(project["id"], settings=manual("codex", "codex"), request_id="bad")
            assert controller.list_conversations() == []
            first = controller.create_conversation(project["id"], settings=manual(instructions="ONLY THIS CHAT"), request_id="first")
            reordered = {"instructions": "ONLY THIS CHAT", "routing": {"reviewers": ["claude"], "implementer": "codex", "mode": "manual"}}
            assert controller.create_conversation(project["id"], settings=reordered, request_id="first")["id"] == first["id"]
            with pytest.raises(ControllerError, match="different conversation"):
                controller.create_conversation(project["id"], settings={}, request_id="first")
            second = controller.create_conversation(project["id"])
            assert second["settings"]["routing"]["mode"] == "auto"
            assert second["settings"]["instructions"] == ""
            assert controller.routing_knowledge()["preferences"]["implementer"] == "claude"
            envelope = controller.conversation_settings(first["id"])
            assert envelope["revision"] == 1
            profiles = {profile["provider"]: profile for profile in envelope["options"]["profiles"]}
            assert profiles["codex"]["display_name"] == "Codex"
            assert profiles["claude"]["display_name"] == "Claude"
            assert profiles["agy"]["display_name"] == "Gemini"
            assert profiles["codex"]["model_options"][0]["id"] == "gpt-6-luna"
            assert profiles["codex"]["efforts"] == ["max", "high"]
            assert project["conversation_options"]["profiles"] == envelope["options"]["profiles"]
            assert "executable" not in encode(envelope) and "entries" not in encode(envelope)
            assert controller.snapshot()["projects"][0]["conversation_options"]["profiles"] == envelope["options"]["profiles"]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_titles_settings_and_exact_sessions_survive_restart(tmp_path):
    async def scenario():
        runner = Runner()
        controller, project = await setup(tmp_path, runner)
        first = controller.create_conversation(project["id"], request_id="persistent-draft")
        renamed = controller.create_conversation(project["id"], title="My chosen title")
        await controller.send_message(first["id"], "Explain the project structure", "message-1")
        await controller.send_message(renamed["id"], "This must not replace my title", "message-2")
        await controller.wait_idle()
        assert controller.conversation(first["id"])["title"] == "Explain the project structure"
        assert controller.conversation(renamed["id"])["title"] == "My chosen title"
        updated = controller.update_conversation_settings(first["id"], {"instructions": "Use short Spanish replies"}, 1)
        assert updated["revision"] == 2
        with pytest.raises(ControllerError, match="settings changed"):
            controller.update_conversation_settings(first["id"], {"instructions": "Stale edit"}, 1)
        assert controller.update_conversation_settings(first["id"], {"instructions": "Use short Spanish replies"}, 2)["revision"] == 2
        controller.update_conversation_title(first["id"], "Architecture notes")
        exact_session = controller.conversation(first["id"])["session_id"]
        await controller.close()
        restored_runner = Runner()
        restored = Controller(tmp_path / "data", tmp_path / "config.toml", runner=restored_runner)
        await restored.start()
        try:
            saved = restored.conversation(first["id"])
            assert saved["title"] == "Architecture notes" and saved["settings_revision"] == 2
            assert restored.create_conversation(project["id"], request_id="persistent-draft")["id"] == first["id"]
            await restored.send_message(first["id"], "Continue", "message-3")
            await restored.wait_idle()
            _, request = restored_runner.calls[0]
            assert request.session_id == exact_session
            assert "Use short Spanish replies" in request.prompt
            listed = {chat["id"]: chat for chat in restored.list_conversations()}
            assert listed[first["id"]]["latest_message"]["role"] == "assistant"
            assert listed[first["id"]]["status"] == "idle"
            assert listed[renamed["id"]]["settings"]["instructions"] == ""
        finally:
            await restored.close()
    asyncio.run(scenario())


def test_inflight_settings_do_not_change_planned_or_running_work(tmp_path):
    async def scenario():
        runner = Runner()
        runner.start_work = True
        runner.entered, runner.release = asyncio.Event(), asyncio.Event()
        controller, project = await setup(tmp_path, runner)
        try:
            initial = {**manual(instructions="ORIGINAL_CHAT_NOTE"), "providers": {"codex": {"effort": "high"}}}
            chat = controller.create_conversation(project["id"], settings=initial)
            await controller.send_message(chat["id"], "Implement the change", "start")
            await asyncio.wait_for(runner.entered.wait(), 5)
            assert controller.conversation(chat["id"])["status"] == "processing"
            changed = controller.update_conversation_settings(chat["id"], {**manual("claude", "codex", "NEW_CHAT_NOTE"), "providers": {}}, 1)
            runner.release.set()
            await controller.wait_idle()
            first = controller.tasks()[0]
            assert first["status"] == "integrated", first["error"]
            assert first["routing"]["mode"] == "manual"
            assert first["conversation_settings"]["revision"] == 1
            assert first["units"][0]["implementer"] == "codex"
            assert first["units"][0]["reviewers"] == ["claude"]
            work_calls = [(spec, request) for spec, request in runner.calls if request.role != "coordinator"]
            assert [(spec.provider, request.role) for spec, request in work_calls] == [("codex", "implementer"), ("claude", "reviewer")]
            assert work_calls[0][0].effort == "high"
            assert all("ORIGINAL_CHAT_NOTE" in request.prompt and "NEW_CHAT_NOTE" not in request.prompt for _, request in work_calls)
            summary = [request for _, request in runner.calls if request.role == "coordinator" and request.schema is None][0]
            assert "Session instructions (the current request takes precedence):\nNEW_CHAT_NOTE" in summary.prompt
            second = await controller.start_task(project["id"], "A new change", conversation_id=chat["id"])
            await controller.wait_idle()
            second = controller.task(second["id"])
            assert second["status"] == "ready"
            assert second["conversation_settings"]["revision"] == changed["revision"]
            assert second["units"][0]["implementer"] == "claude"
            assert second["units"][0]["reviewers"] == ["codex"]
            assert controller.task(first["id"])["conversation_settings"]["settings"] == first["conversation_settings"]["settings"]
            assert controller.conversation_settings(chat["id"])["settings"]["providers"] == {}
        finally:
            runner.release.set()
            await controller.close()
    asyncio.run(scenario())


def test_two_chat_calls_keep_their_own_instructions_and_native_sessions(tmp_path):
    async def scenario():
        runner = Runner()
        controller, project = await setup(tmp_path, runner)
        try:
            first = controller.create_conversation(project["id"], settings={"instructions": "FIRST_CHAT_ONLY"})
            second = controller.create_conversation(project["id"], settings={"instructions": "SECOND_CHAT_ONLY"})
            task = await controller.start_task(project["id"], "One saved change", conversation_id=first["id"])
            await controller.wait_idle()
            assert controller.task(task["id"])["status"] == "ready"
            await controller.send_message(first["id"], "Explain", "first")
            await controller.wait_idle()
            await controller.send_message(second["id"], "Explain", "second")
            await controller.wait_idle()
            requests = [request for _, request in runner.calls if request.role == "coordinator" and request.schema]
            assert "FIRST_CHAT_ONLY" in requests[0].prompt and "SECOND_CHAT_ONLY" not in requests[0].prompt
            assert "SECOND_CHAT_ONLY" in requests[1].prompt and "FIRST_CHAT_ONLY" not in requests[1].prompt
            assert requests[0].session_id is not None and requests[1].session_id is None
            assert controller.conversation(first["id"])["session_id"] != controller.conversation(second["id"])["session_id"]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_queued_message_keeps_the_settings_from_submission(tmp_path):
    async def scenario():
        runner = Runner()
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"], settings={"instructions": "QUEUED_PREFERENCE"})
            await controller.send_message(chat["id"], "Explain", "queued")
            controller.update_conversation_settings(chat["id"], {"instructions": "NEXT_PREFERENCE"}, 1)
            await controller.wait_idle()
            assert "QUEUED_PREFERENCE" in runner.calls[0][1].prompt
            assert "NEXT_PREFERENCE" not in runner.calls[0][1].prompt
            await controller.send_message(chat["id"], "Continue", "next")
            await controller.wait_idle()
            assert "NEXT_PREFERENCE" in runner.calls[1][1].prompt
            assert "QUEUED_PREFERENCE" not in runner.calls[1][1].prompt
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_coordinator_quota_wait_preserves_request_and_order_then_resumes_after_restart(tmp_path):
    class QuotaRunner(Runner):
        async def __call__(self, spec, request, **kwargs):
            self.calls.append((spec, request))
            raise ProviderBlocked("Google usage limit reached", provider="agy", session_id="saved-neon-session")

    async def scenario():
        runner = QuotaRunner()
        controller, project = await setup(tmp_path, runner)
        chat = controller.create_conversation(project["id"], settings={"instructions": "SESSION_ORIGINAL"})
        attachment = tmp_path / "spec.txt"
        attachment.write_text("The original specification.")
        original = "  Inspect this attachment and explain.\n"
        first = await controller.send_message(chat["id"], original, "quota-message", prompt_overrides={"instructions": "PROMPT_ORIGINAL"}, attachments=[{"path": str(attachment), "name": "spec.txt"}])
        await controller.wait_idle()
        waiting = controller.conversation(chat["id"])
        assert waiting["status"] == "waiting_for_quota"
        assert waiting["pending_action"]["role"] == "coordinator"
        assert waiting["session_id"] == "saved-neon-session"
        assert waiting["messages"][0]["content"] == original
        assert waiting["messages"][0]["attachments"][0]["path"] == str(attachment)
        controller.update_conversation_settings(chat["id"], {"instructions": "NEW_SESSION"}, 1)
        second = await controller.send_message(chat["id"], "Then explain the next part.", "queued-after-quota")
        await controller.wait_idle()
        assert len(runner.calls) == 1
        assert controller.store.one("SELECT status FROM messages WHERE id=?", (second["message_id"],))["status"] == "queued"
        with pytest.raises(ControllerError, match="active work"):
            other = controller.register_project(str(repository(tmp_path / "another-project")))
            controller.attach_conversation_project(chat["id"], other["id"])
        pending = waiting["pending_action"]
        pending["retry_at"] = now()
        controller.store.execute("UPDATE messages SET pending_action_json=? WHERE id=?", (encode(pending), first["message_id"]))
        await controller.close()

        resumed_runner = Runner()
        restored = Controller(tmp_path / "data", tmp_path / "config.toml", runner=resumed_runner)
        await restored.start()
        try:
            for _ in range(50):
                if len(resumed_runner.calls) == 2:
                    break
                await asyncio.sleep(.01)
            await restored.wait_idle()
            assert len(resumed_runner.calls) == 2
            previous_spec, previous_request = runner.calls[0]
            retried_spec, retried_request = resumed_runner.calls[0]
            assert retried_spec == previous_spec
            assert retried_request.prompt == previous_request.prompt
            assert retried_request.session_id == "saved-neon-session"
            assert "PROMPT_ORIGINAL" in retried_request.prompt and "NEW_SESSION" not in retried_request.prompt
            assert "NEW_SESSION" in resumed_runner.calls[1][1].prompt
            completed = restored.conversation(chat["id"])
            assert completed["status"] == "idle" and completed["pending_action"] is None
            assert len([row for row in completed["messages"] if row["role"] == "user"]) == 2
            assert restored.store.one("SELECT status,pending_action_json FROM messages WHERE id=?", (first["message_id"],)) == {"status": "completed", "pending_action": None}
        finally:
            await restored.close()
    asyncio.run(scenario())


def test_coordinator_uses_reported_quota_reset_without_changing_model(tmp_path):
    class BriefQuota(Runner):
        async def __call__(self, spec, request, **kwargs):
            if not self.calls:
                self.calls.append((spec, request))
                error = ProviderBlocked("rate limit", provider="agy", session_id="same-session")
                import time
                error.retry_at_epoch = time.time() + .03
                raise error
            return await super().__call__(spec, request, **kwargs)

    async def scenario():
        runner = BriefQuota()
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            await controller.send_message(chat["id"], "Explain this project.", "short-quota")
            await controller.wait_idle()
            assert controller.conversation(chat["id"])["pending_action"]["retry_kind"] == "reported_reset"
            for _ in range(50):
                if len(runner.calls) == 2:
                    break
                await asyncio.sleep(.01)
            await controller.wait_idle()
            assert len(runner.calls) == 2
            assert runner.calls[0][0] == runner.calls[1][0]
            assert runner.calls[1][1].session_id == "same-session"
            assert controller.conversation(chat["id"])["status"] == "idle"
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_saved_task_retains_chat_settings_and_review_session_after_restart(tmp_path):
    class BlockReview(Runner):
        async def __call__(self, spec, request, **kwargs):
            if request.role == "reviewer":
                raise ProviderBlocked("Temporary provider limit", provider=spec.provider, session_id="saved-review-session")
            return await super().__call__(spec, request, **kwargs)

    async def scenario():
        controller, project = await setup(tmp_path, BlockReview())
        chat = controller.create_conversation(project["id"], settings=manual(instructions="SAVED_WORK_NOTE"))
        task = await controller.start_task(project["id"], "Complete this change", conversation_id=chat["id"])
        await controller.wait_idle()
        assert controller.task(task["id"])["status"] == "blocked"
        controller.update_conversation_settings(chat["id"], {"routing": {"mode": "auto"}, "instructions": "FUTURE_WORK_NOTE"}, 1)
        await controller.close()
        runner = Runner()
        restored = Controller(tmp_path / "data", tmp_path / "config.toml", runner=runner)
        await restored.start()
        try:
            await restored.resume_task(task["id"])
            await restored.wait_idle()
            saved = restored.task(task["id"])
            assert saved["status"] == "ready", saved["error"]
            assert saved["conversation_settings"]["revision"] == 1
            assert saved["units"][0]["implementer"] == "codex" and saved["units"][0]["reviewers"] == ["claude"]
            assert not any(request.role == "implementer" for _, request in runner.calls)
            spec, review = next((spec, request) for spec, request in runner.calls if request.role == "reviewer")
            assert spec.provider == "claude" and review.session_id == "saved-review-session"
            assert "SAVED_WORK_NOTE" in review.prompt and "FUTURE_WORK_NOTE" not in review.prompt
            assert restored.conversation_settings(chat["id"])["settings"]["routing"]["mode"] == "auto"
        finally:
            await restored.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("settings", [
    {"provider": "codex"},
    {"providers": {"codex": {"executable": "/tmp/replacement"}}},
    {"providers": {"codex": {"model": "invented-model"}}},
    {"providers": {"codex": {"effort": "unsupported"}}},
    {"routing": {"mode": []}},
    {"routing": {"mode": "manual", "implementer": "codex", "reviewers": ["missing"]}},
])
def test_invalid_chat_settings_cannot_mutate_saved_preferences(tmp_path, settings):
    async def scenario():
        controller, project = await setup(tmp_path)
        try:
            chat = controller.create_conversation(project["id"])
            with pytest.raises(ConfigError):
                controller.update_conversation_settings(chat["id"], settings, 1)
            assert controller.conversation_settings(chat["id"])["revision"] == 1
            assert not controller.tasks()
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_old_conversation_migrates_without_rewriting_history(tmp_path):
    async def scenario():
        root = repository(tmp_path / "old-project")
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        database = sqlite3.connect(data_dir / "harness.sqlite3")
        database.executescript('''
            CREATE TABLE projects(id TEXT PRIMARY KEY,name TEXT NOT NULL,path TEXT UNIQUE NOT NULL,common_dir TEXT NOT NULL,created_at TEXT NOT NULL);
            CREATE TABLE conversations(id TEXT PRIMARY KEY,project_id TEXT NOT NULL,provider TEXT NOT NULL,session_id TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT,conversation_id TEXT NOT NULL,role TEXT NOT NULL,content TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL);
        ''')
        database.execute("INSERT INTO projects VALUES(?,?,?,?,?)", ("project", "Old project", str(root), str(root / ".git"), now()))
        database.execute("INSERT INTO conversations VALUES(?,?,?,?,?,?)", ("conversation", "project", "agy", "saved-native-session", now(), now()))
        database.execute("INSERT INTO messages(conversation_id,role,content,status,created_at) VALUES(?,?,?,?,?)", ("conversation", "user", "My earlier project question", "completed", now()))
        database.commit()
        database.close()
        controller = Controller(data_dir, runner=Runner())
        await controller.start()
        try:
            chat = controller.conversation("conversation")
            assert chat["title"] == "My earlier project question"
            assert chat["session_id"] == "saved-native-session"
            assert chat["settings_revision"] == 1 and chat["settings"]["routing"]["mode"] == "auto"
            assert len(chat["messages"]) == 1 and chat["messages"][0]["content"] == "My earlier project question"
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_changed_owner_policy_keeps_chat_settings_readable_and_enforces_required_review(tmp_path):
    async def scenario():
        controller, project = await setup(tmp_path)
        try:
            chat = controller.create_conversation(project["id"], settings=manual())
            (Path(project["path"]) / ".harness.toml").write_text('[routing]\nallowed_reviewers = ["codex"]\nrequired_reviewers = ["codex"]\n')
            saved = controller.conversation_settings(chat["id"])
            assert "validation_error" in saved
            options = controller.list_projects()[0]["conversation_options"]
            codex = next(profile for profile in options["profiles"] if profile["provider"] == "codex")
            assert codex["can_implement"] is False and options["required_reviewers"] == ["codex"]
            with pytest.raises(ConfigError, match="independent"):
                controller.update_conversation_settings(chat["id"], manual("codex", "codex"), 1)
            changed = controller.update_conversation_settings(chat["id"], {"routing": {"mode": "auto"}}, 1)
            assert "validation_error" not in changed and changed["revision"] == 2
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_only_owner_listed_model_override_reaches_the_provider(tmp_path):
    async def scenario():
        runner = Runner()
        controller, project = await setup(tmp_path, runner)
        try:
            configuration = tmp_path / "config.toml"
            configuration.write_text(configuration.read_text() + '\n[session_options.agy]\nmodels = ["owner-approved-test-profile"]\n')
            chat = controller.create_conversation(project["id"], settings={"providers": {"agy": {"model": "owner-approved-test-profile"}}})
            await controller.send_message(chat["id"], "Explain", "approved-profile")
            await controller.wait_idle()
            assert runner.calls[0][0].model == "owner-approved-test-profile"
            settings = controller.conversation_settings(chat["id"])
            assert settings["options"]["coordinator"]["model"] == "owner-approved-test-profile"
            with pytest.raises(ConfigError, match="owner-approved"):
                controller.update_conversation_settings(chat["id"], {"providers": {"agy": {"model": "unapproved-test-profile"}}}, 1)
        finally:
            await controller.close()
    asyncio.run(scenario())

def test_permission_failure_exposes_denied_operations_and_retries_original_message(tmp_path):
    class DeniedOnce(Runner):
        async def __call__(self, spec, request, **kwargs):
            if not self.calls:
                self.calls.append((spec, request))
                denials = [
                    'run_command: ' + json.dumps({"type": "TOOL_ERROR", "message": 'Permission denied for unsandboxed("git status"). Matches user-configured deny rule.'}),
                    'read_file: ' + json.dumps({"type": "TOOL_ERROR", "message": 'permission check failed for read_file "/fixture/.git/logs/HEAD": user denied permission'}),
                    'jetski: permission auto-denied in headless mode. Alternatively, re-run with --dangerously-skip-permissions',
                ]
                raise ProviderBlocked("Required tool access was denied: " + "; ".join(denials), provider="agy", session_id="original-session", denied_tools=denials)
            return await super().__call__(spec, request, **kwargs)

    async def scenario():
        runner = DeniedOnce()
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            original = "Read the project specification without changing files."
            queued = await controller.send_message(chat["id"], original, "permission-request")
            await controller.wait_idle()
            blocked = controller.conversation(chat["id"])
            assert blocked["status"] == "blocked"
            message = blocked["messages"][-1]
            assert message["content"] == "Gemini: permission denied. Your original message is saved."
            problem = message["pending_action"]
            assert problem["message_id"] == queued["message_id"]
            assert 'unsandboxed("git status")' in problem["denied_tools"][0]
            assert "/fixture/.git/logs/HEAD" in problem["denied_tools"][1]
            assert "headless mode" in problem["denied_tools"][2]
            assert "dangerously-skip-permissions" not in str(problem)
            assert "read-only" in problem["resolution"]
            # Older database records had the raw event/receipt but no problem
            # metadata. Recover the exact failure rather than changing history.
            event = controller.store.one("SELECT id,data_json FROM events WHERE conversation_id=? AND type='conversation.blocked' ORDER BY id DESC LIMIT 1", (chat["id"],))
            legacy = event["data"]; legacy.pop("problem")
            controller.store.execute("UPDATE events SET data_json=? WHERE id=?", (encode(legacy), event["id"]))
            controller.store.execute("UPDATE messages SET pending_action_json=NULL,content=? WHERE id=?", ("Old generic error", message["id"]))
            restored = controller.conversation(chat["id"])
            assert restored["messages"][-1]["pending_action"] == problem
            with pytest.raises(ControllerError, match="latest message"):
                await controller.retry_message(chat["id"], queued["message_id"] + 1)
            await controller.retry_message(chat["id"], queued["message_id"])
            await controller.retry_message(chat["id"], queued["message_id"])
            await controller.wait_idle()
            completed = controller.conversation(chat["id"])
            assert len([item for item in completed["messages"] if item["role"] == "user"]) == 1
            assert completed["messages"][0]["content"] == original
            assert completed["status"] == "idle"
            assert len(runner.calls) == 2
            assert runner.calls[1][1].session_id == "original-session"
            assert runner.calls[1][1].prompt == runner.calls[0][1].prompt
            with pytest.raises(ControllerError, match="no longer"):
                await controller.retry_message(chat["id"], queued["message_id"])
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_long_session_instructions_and_message_are_saved_without_truncation(tmp_path):
    async def scenario():
        runner = Runner()
        controller, project = await setup(tmp_path, runner)
        try:
            guidance = "Specific project requirement. " * 3000 + "End of guidance."
            request = "Detailed implementation instruction. " * 3000 + "End of request."
            chat = controller.create_conversation(project["id"])
            controller.update_conversation_settings(chat["id"], {"instructions": guidance}, 1)
            assert controller.conversation_settings(chat["id"])["settings"]["instructions"] == guidance
            await controller.send_message(chat["id"], request, "long-message")
            await controller.wait_idle()
            messages = controller.conversation(chat["id"])["messages"]
            assert messages[0]["content"] == request
            assert messages[0]["status"] == "completed"
            assert any(guidance in call.prompt and request in call.prompt for _, call in runner.calls)
        finally:
            await controller.close()
    asyncio.run(scenario())

def test_full_history_search_matches_old_messages_project_names_and_unicode(tmp_path):
    async def scenario():
        controller, project = await setup(tmp_path)
        try:
            first = controller.create_conversation(project["id"], title="Research")
            second = controller.create_conversation(title="General conversation")
            third = controller.create_conversation(title="No match")
            early = controller._message(first["id"], "user", "Older note: Straße, café, [abc] and 100%_complete.")
            recent = controller._message(first["id"], "assistant", "Another older [abc] note.")
            controller._message(first["id"], "assistant", "A completely unrelated latest reply.")
            controller._message(second["id"], "user", "General message includes CAFÉ.")
            controller._message(third["id"], "user", "Unrelated.")
            result = controller.search_conversations("[abc]")
            assert len(result) == 1
            assert result[0]["conversation_id"] == first["id"]
            assert result[0]["message_id"] == recent
            assert result[0]["match_count"] == 2
            assert result[0]["match_ids"] == [early, recent]
            assert "[abc]" in result[0]["snippet"]
            assert "match_content" not in result[0]
            assert controller.search_conversations("STRASSE")[0]["message_id"] == early
            assert controller.search_conversations("100%_complete")[0]["message_id"] == early
            assert {row["conversation_id"] for row in controller.search_conversations("café")} == {first["id"], second["id"]}
            assert controller.search_conversations("Research")[0]["conversation_id"] == first["id"]
            assert controller.search_conversations(project["name"])[0]["conversation_id"] == first["id"]
            assert not controller.search_conversations("nothing-to-find")
            assert not controller.search_conversations(" ")
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_workspace_activity_reports_real_native_events_without_reasoning_or_arguments(tmp_path):
    class ObservedRunner(Runner):
        async def __call__(self, spec, request, **kwargs):
            if request.role == "coordinator":
                kwargs["on_event"]({"event": "init", "conversation_id": "activity-session", "init": {"model": "gemini-test"}})
                kwargs["on_event"]({"event": "step_update", "step_update": {"tool_info": {"name": "read_file", "parameters": {"path": "/private/DO-NOT-DISPLAY"}}}})
                kwargs["on_event"]({"event": "step_update", "step_update": {"tool_info": {"name": "read_file", "output": "PRIVATE-OUTPUT"}}})
                kwargs["on_event"]({"event": "step_update", "step_update": {"thought": "PRIVATE-REASONING"}})
            return await super().__call__(spec, request, **kwargs)
    async def scenario():
        runner = ObservedRunner()
        runner.entered, runner.release = asyncio.Event(), asyncio.Event()
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            await controller.send_message(chat["id"], "Inspect the project", "activity-test")
            await asyncio.wait_for(runner.entered.wait(), 2)
            calls = controller.snapshot()["active_activity"]
            assert len(calls) == 1
            activity = calls[0]
            assert activity["conversation_id"] == chat["id"]
            assert activity["role"] == "coordinator"
            assert activity["observed_model"] == "gemini-test"
            assert activity["label"] == "Tool returned a result"
            assert activity["updates"] == 4
            assert [entry["label"] for entry in activity["recent"]] == ["Native session connected", "Reading project files", "Tool returned a result"]
            assert "PRIVATE-" not in json.dumps(activity)
            assert "DO-NOT-DISPLAY" not in json.dumps(activity)
            runner.release.set()
            await controller.wait_idle()
            assert controller.snapshot()["active_activity"] == []
        finally:
            runner.release.set()
            await controller.close()
    asyncio.run(scenario())


def test_resumed_coordinator_session_retains_recent_conversation_messages(tmp_path):
    class MultiTurnRunner(Runner):
        async def __call__(self, spec, request, **kwargs):
            self.calls.append((spec, request))
            if len(self.calls) == 1:
                data = {"reply": "1. Confirm host\n2. Confirm policy", "action": "none", "goal": "", "task_id": "", "units": []}
                return ProviderResult(spec.provider, spec.model or "gemini-test", "native-conv-1", json.dumps(data), data, 0)
            data = {"reply": "Confirmed both.", "action": "none", "goal": "", "task_id": "", "units": []}
            return ProviderResult(spec.provider, spec.model or "gemini-test", request.session_id, json.dumps(data), data, 0)

    async def scenario():
        runner = MultiTurnRunner()
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            await controller.send_message(chat["id"], "Check status", "turn-1")
            await controller.wait_idle()
            await controller.send_message(chat["id"], "1. Yes\n2. Elaborate", "turn-2")
            await controller.wait_idle()
            assert len(runner.calls) == 2
            second = runner.calls[1][1]
            assert second.session_id == "native-conv-1"
            assert "1. Confirm host\n2. Confirm policy" in second.prompt
            assert "Check status" in second.prompt
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_resuming_task_from_new_chat_adopts_task_into_active_chat(tmp_path):
    class AdoptRunner(Runner):
        async def __call__(self, spec, request, **kwargs):
            self.calls.append((spec, request))
            if request.role == "coordinator" and request.schema:
                ctx, _ = json.JSONDecoder().raw_decode(request.prompt.split("Context:\n", 1)[1])
                tasks = ctx["tasks"]
                if tasks and tasks[0]["status"] == "blocked":
                    data = {"reply": "Resuming in this chat.", "action": "resume_task", "goal": "", "task_id": tasks[0]["id"], "units": []}
                    return ProviderResult(spec.provider, spec.model or "gemini-test", request.session_id or "conv-2", json.dumps(data), data, 0)
            if request.role == "coordinator":
                return ProviderResult(spec.provider, spec.model or "gemini-test", request.session_id or "conv-2", "Completed in new chat.", None, 0)
            if request.role == "implementer":
                (request.cwd / "adopted.txt").write_text("done\n")
                return ProviderResult(spec.provider, spec.model or "claude-test", "impl-1", json.dumps({"status": "complete", "summary": "Done.", "issues": []}), {"status": "complete", "summary": "Done.", "issues": []}, 0)
            return await super().__call__(spec, request, **kwargs)

    async def scenario():
        runner = AdoptRunner()
        controller, project = await setup(tmp_path, runner)
        try:
            old_chat = controller.create_conversation(project["id"])
            new_chat = controller.create_conversation(project["id"])
            task = await controller.start_task(project["id"], "Finish work", [{"title": "Finish", "reviewers": []}], conversation_id=old_chat["id"])
            await controller.wait_idle()
            controller.store.update_task(task["id"], status="blocked", unit_index=0, units=[{**controller.task(task["id"])["units"][0], "status": "pending"}])
            old_updated = controller.conversation(old_chat["id"])["updated_at"]
            await controller.send_message(new_chat["id"], "Resume it here", "adopt-1")
            await controller.wait_idle()
            assert controller.task(task["id"])["conversation_id"] == new_chat["id"]
            assert controller.conversation(old_chat["id"])["updated_at"] == old_updated
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_busy_project_start_task_retries_coordinator_instead_of_blocking_chat(tmp_path):
    class BusyFallbackRunner(Runner):
        def __init__(self):
            super().__init__()
            self.coord_turns = 0

        async def __call__(self, spec, request, **kwargs):
            self.calls.append((spec, request))
            if request.role == "coordinator" and request.schema:
                self.coord_turns += 1
                if self.coord_turns == 1:
                    data = {"reply": "Starting another run.", "action": "start_task", "goal": "Duplicate", "task_id": "", "units": [{"title": "Dup", "instructions": "Dup", "complexity": "standard", "files": [], "checks": [], "implementer": "claude", "reviewers": [], "routing_reason": "test"}]}
                    return ProviderResult(spec.provider, spec.model or "gemini-test", "conv-busy-1", json.dumps(data), data, 0)
                assert "already owns this project" in request.prompt
                data = {"reply": "The existing task is still active; tell me if you want to cancel it.", "action": "none", "goal": "", "task_id": "", "units": []}
                return ProviderResult(spec.provider, spec.model or "gemini-test", request.session_id or "conv-busy-1", json.dumps(data), data, 0)
            return await super().__call__(spec, request, **kwargs)

    async def scenario():
        runner = BusyFallbackRunner()
        controller, project = await setup(tmp_path, runner)
        try:
            chat = controller.create_conversation(project["id"])
            task = await controller.start_task(project["id"], "Original work", [{"title": "Unit 1", "reviewers": []}], conversation_id=chat["id"])
            await controller.wait_idle()
            controller.store.update_task(task["id"], status="implementing", unit_index=0)
            await controller.send_message(chat["id"], "Excuse me?", "busy-1")
            await controller.wait_idle()
            messages = controller.conversation(chat["id"])["messages"]
            assert messages[-1]["role"] == "assistant"
            assert "existing task is still active" in messages[-1]["content"]
            assert not any("Another task already owns this project" in m["content"] for m in messages)
            assert runner.coord_turns == 2
        finally:
            await controller.close()
    asyncio.run(scenario())



