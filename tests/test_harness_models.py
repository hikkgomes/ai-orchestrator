"""Account model choices are validated, applied and preserved through recovery."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

from ai_orchestrator.harness.chat_settings import conversation_options, effective_config, resolve_profile, validate_settings
from ai_orchestrator.harness.config import ConfigError, load_config
from ai_orchestrator.harness.controller import Controller, ControllerError
from ai_orchestrator.harness.model_catalogue import ModelCatalogue
from ai_orchestrator.harness.providers import ProviderBlocked, ProviderResult
from ai_orchestrator.harness.store import encode
from ai_orchestrator.harness.workspaces import candidate, git


def model(identifier, efforts, default, *, availability="available"):
    return {"id": identifier, "label": identifier.upper(), "description": "Client fixture", "efforts": [{"value": effort, "label": effort or "Model default"} for effort in efforts], "default_effort": default, "availability": availability}


MODELS = {
    "codex": [model("codex-quick", ["low", "high"], "low"), model("codex-deep", ["medium", "max"], "medium")],
    "claude": [model("claude-balanced", ["", "high"], ""), model("claude-deep", ["", "max"], "")],
    "agy": [model("gemini-high", ["", "high"], ""), model("gemini-low", [""], "")],
}


def configuration(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('''[policy]
max_repairs = 0
[validation]
discover = false
[providers.codex]
model = "codex-quick"
effort = "high"
[providers.claude]
model = "claude-balanced"
effort = "high"
[providers.agy]
model = "gemini-high"
effort = "high"
''')
    return path


def with_models(config):
    config = copy.deepcopy(config)
    config["model_catalogue"] = {"providers": {provider: {"models": copy.deepcopy(models), "status": "ready", "source": "client metadata", "checked_at": "2026-12-05T00:00:00+00:00"} for provider, models in MODELS.items()}}
    return config


class Worker:
    def __init__(self, *, units=None, block=False, expire=None):
        self.calls = []
        self.units = units
        self.block = block
        self.expire = expire
        self.changes = 0

    async def __call__(self, spec, request, **kwargs):
        self.calls.append((spec, request))
        session = request.session_id or f"native-{spec.provider}-{spec.model}-{len(self.calls)}"
        kwargs["on_event"]({"session_id": session})
        if request.role == "implementer":
            if self.block:
                self.block = False
                # The native session event must survive even without a session
                # attached to the later transport error.
                raise ProviderBlocked("Fixture interruption")
            self.changes += 1
            (request.cwd / f"change-{self.changes}.txt").write_text(f"Change {self.changes}\n")
            data = {"status": "complete", "summary": "Implemented.", "issues": []}
        elif request.role == "reviewer":
            data = {"verdict": "approved", "summary": "Reviewed all changes.", "findings": [], "limitations": [], "reviewed_files": list(candidate(request.cwd).files)}
            if self.expire:
                for provider in self.expire._attempts:
                    self.expire._attempts[provider] -= 600
        elif request.schema:
            data = {"reply": "I will make the change.", "action": "start_task" if self.units else "none", "goal": "Make the requested change" if self.units else "", "task_id": "", "units": self.units or []}
        else:
            data = None
        return ProviderResult(spec.provider, spec.model, session, json.dumps(data) if data else "The changes are ready.", data, 0)


async def setup(tmp_path, worker=None):
    models = copy.deepcopy(MODELS)
    calls = []

    async def discover(provider, spec):
        calls.append(provider)
        return {"source": "Signed-in client fixture", "models": copy.deepcopy(models[provider])}

    catalogue = ModelCatalogue(tmp_path / "data", discoverer=discover)
    controller = Controller(tmp_path / "data", configuration(tmp_path), runner=worker or Worker(), catalogue=catalogue)
    await controller.start()
    root = tmp_path / "project"
    root.mkdir()
    for args in (("init", "-b", "main"), ("config", "user.name", "Models Test"), ("config", "user.email", "models@example.invalid")):
        git(root, *args)
    (root / "README.md").write_text("Fixture.\n")
    git(root, "add", "--", "README.md")
    git(root, "commit", "-m", "initial")
    project = controller.register_project(str(root))
    return controller, project, catalogue, models, calls


def unit(title="Change", *, builder="codex-deep", effort="max", reviewer="claude-deep"):
    return {"title": title, "instructions": f"Implement {title}", "complexity": "simple", "files": [], "checks": [], "implementer": "codex", "reviewers": ["claude"], "routing_reason": "The deeper model handles this change; an independent provider checks it.", "models": [{"provider": "codex", "model": builder, "effort": effort}, {"provider": "claude", "model": reviewer, "effort": ""}]}


def test_discovered_models_need_no_owner_allowlist_and_keep_efforts_separate(tmp_path):
    config = with_models(load_config(configuration(tmp_path)))
    options = conversation_options(config)
    profiles = {profile["provider"]: profile for profile in options["profiles"]}
    assert profiles["codex"]["display_name"] == "Codex"
    assert profiles["codex"]["models"] == ["codex-quick", "codex-deep"]
    assert profiles["claude"]["models"] == ["claude-balanced", "claude-deep"]
    assert "executable" not in encode(options)
    assert resolve_profile(config, "codex", {"model": "codex-deep"}) == {"model": "codex-deep", "effort": "medium", "label": "CODEX-DEEP"}
    assert resolve_profile(config, "agy", {"model": "gemini-low"})["effort"] == ""
    snapshot = {"conversation_id": "test", "revision": 1, "settings": validate_settings({"providers": {"agy": {"model": "gemini-low", "effort": ""}, "codex": {"model": "codex-deep"}}}, config)}
    selected = effective_config(config, snapshot)
    assert selected["providers"]["agy"]["effort"] == ""
    assert selected["providers"]["codex"]["effort"] == "medium"
    assert config["providers"]["codex"]["model"] == "codex-quick"


@pytest.mark.parametrize("provider,selection", [
    ("codex", {"model": "invented"}),
    ("codex", {"model": "codex-deep", "effort": "high"}),
    ("codex", {"model": "codex-quick", "effort": "max"}),
    ("agy", {"model": "gemini-low", "effort": "high"}),
    ("claude", {"model": "claude-deep", "effort": "ultra"}),
    ("codex", {"model": "codex-deep", "executable": "/tmp/replacement"}),
])
def test_invalid_cross_model_choices_do_not_get_silently_substituted(tmp_path, provider, selection):
    config = with_models(load_config(configuration(tmp_path)))
    with pytest.raises(ConfigError):
        validate_settings({"providers": {provider: selection}}, config)


def test_unavailable_models_are_visible_but_cannot_be_selected(tmp_path):
    config = with_models(load_config(configuration(tmp_path)))
    config["model_catalogue"]["providers"]["codex"]["models"][1]["availability"] = "unavailable"
    profile = next(profile for profile in conversation_options(config)["profiles"] if profile["provider"] == "codex")
    assert profile["model_options"][1]["availability"] == "unavailable"
    with pytest.raises(ConfigError, match="unavailable"):
        resolve_profile(config, "codex", {"model": "codex-deep"})


def test_auto_units_use_exact_choices_and_reuse_only_matching_native_sessions(tmp_path):
    async def scenario():
        worker = Worker()
        controller, project, _, _, _ = await setup(tmp_path, worker)
        try:
            units = [unit("First"), unit("Second", builder="codex-quick", effort="high"), unit("Third")]
            started = await controller.start_task(project["id"], "Three increments", units)
            await controller.wait_idle()
            task = controller.task(started["id"])
            assert task["status"] == "ready", task.get("error")
            calls = [(spec, request) for spec, request in worker.calls if request.role == "implementer"]
            assert [(spec.model, spec.effort) for spec, _ in calls] == [("codex-deep", "max"), ("codex-quick", "high"), ("codex-deep", "max")]
            assert calls[0][1].session_id is None and calls[1][1].session_id is None
            assert calls[2][1].session_id.startswith("native-codex-codex-deep-")
            assert len([key for key in task["sessions"] if key.startswith("implementer:codex")]) == 2
            assert [item["provider_profiles"]["codex"]["source"] for item in task["units"]] == ["coordinator"] * 3
            assert all(spec.model == "claude-deep" and spec.effort == "" for spec, request in worker.calls if request.role == "reviewer")
            receipts = [receipt for receipt in task["receipts"] if receipt["kind"] == "implementation"]
            assert [receipt["details"]["requested_model"] for receipt in receipts] == ["codex-deep", "codex-quick", "codex-deep"]
            assert all("observed_model" not in receipt["details"] for receipt in receipts)
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_chat_pins_override_model_proposals_and_remain_isolated(tmp_path):
    async def scenario():
        worker = Worker()
        controller, project, _, _, _ = await setup(tmp_path, worker)
        try:
            chat = controller.create_conversation(project["id"], settings={"providers": {"codex": {"model": "codex-deep"}, "claude": {"model": "claude-balanced", "effort": "high"}}})
            other = controller.create_conversation(project["id"])
            proposal = unit(builder="invalid-proposal", effort="unsupported", reviewer="invalid-proposal")
            started = await controller.start_task(project["id"], "Pinned choices", [proposal], chat["id"])
            await controller.wait_idle()
            task = controller.task(started["id"])
            assert task["status"] == "ready", task.get("error")
            profile = task["units"][0]["provider_profiles"]
            assert profile["codex"] == {"model": "codex-deep", "effort": "medium", "label": "CODEX-DEEP", "source": "chat"}
            assert profile["claude"]["model"] == "claude-balanced"
            assert controller.conversation(other["id"])["settings"]["providers"] == {}
            controller.update_conversation_settings(chat["id"], {"providers": {}}, 1)
            assert controller.conversation(chat["id"])["settings"]["providers"] == {}
            assert controller.task(started["id"])["units"][0]["provider_profiles"] == profile
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_restart_resumes_frozen_model_and_early_session_when_catalogue_changes(tmp_path):
    async def scenario():
        worker = Worker(block=True)
        controller, project, _, _, _ = await setup(tmp_path, worker)
        started = await controller.start_task(project["id"], "Recover exact model", [unit()])
        await controller.wait_idle()
        blocked = controller.task(started["id"])
        assert blocked["status"] == "blocked"
        session = next(value for key, value in blocked["sessions"].items() if key.startswith("implementer:codex"))
        await controller.close()
        path = tmp_path / "config.toml"
        path.write_text(path.read_text().replace('model = "codex-quick"', 'model = "new-owner-default"'))

        async def changed(provider, spec):
            return {"source": "Changed account list", "models": [model(spec["model"], [spec["effort"]], spec["effort"])]}

        recovered_worker = Worker()
        recovered = Controller(tmp_path / "data", path, runner=recovered_worker, catalogue=ModelCatalogue(tmp_path / "data", discoverer=changed))
        await recovered.start()
        try:
            await recovered.resume_task(started["id"])
            await recovered.wait_idle()
            result = recovered.task(started["id"])
            assert result["status"] == "ready", result.get("error")
            spec, request = recovered_worker.calls[0]
            assert (spec.model, spec.effort, request.session_id) == ("codex-deep", "max", session)
            assert result["units"][0]["provider_profiles"] == blocked["units"][0]["provider_profiles"]
        finally:
            await recovered.close()
    asyncio.run(scenario())


def test_coordinator_sees_real_options_and_summary_refreshes_after_long_task(tmp_path):
    async def scenario():
        worker = Worker(units=[unit()])
        controller, project, catalogue, _, discoveries = await setup(tmp_path, worker)
        worker.expire = catalogue
        try:
            chat = controller.create_conversation(project["id"], settings={"providers": {"agy": {"model": "gemini-low", "effort": ""}}})
            await controller.send_message(chat["id"], "Implement the change", "change-request")
            await controller.wait_idle()
            calls = [(spec, request) for spec, request in worker.calls if request.role == "coordinator"]
            assert len(calls) == 2
            assert all(spec.model == "gemini-low" and spec.effort == "" for spec, _ in calls)
            assert '"models":' in calls[0][1].prompt and '"codex-deep"' in calls[0][1].prompt
            assert calls[1][1].session_id.startswith("native-agy-gemini-low-")
            assert len(discoveries) == 6  # Startup plus expiry before completion summary.
            assert not [event for event in controller.events() if event["type"] == "summary.blocked"]
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_refresh_validates_context_and_legacy_work_uses_saved_defaults(tmp_path):
    async def scenario():
        controller, project, _, _, discoveries = await setup(tmp_path)
        try:
            chat = controller.create_conversation(project["id"])
            with pytest.raises(ControllerError, match="different project"):
                await controller.refresh_models(chat["id"], "another-project")
            with pytest.raises(ControllerError, match="Unknown project"):
                await controller.refresh_models(project_id="missing")
            assert len(discoveries) == 3
            refreshed = await controller.refresh_models(chat["id"])
            assert len(discoveries) == 6
            assert len(refreshed["options"]["profiles"]) == 3
            started = await controller.start_task(project["id"], "Legacy history", [unit()])
            await controller.wait_idle()
            saved = controller._task(started["id"])
            del saved["units"][0]["provider_profiles"]
            controller.store.update_task(started["id"], units=saved["units"])
            path = tmp_path / "config.toml"
            path.write_text(path.read_text().replace("codex-quick", "new-default"))
            history = controller.task(started["id"])["units"][0]["provider_profiles"]
            assert history["codex"]["model"] == "codex-quick"
            assert history["codex"]["source"] == "saved configuration"
        finally:
            await controller.close()
    asyncio.run(scenario())
