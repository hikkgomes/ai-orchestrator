"""Controller ownership and request recovery around the local creation helper."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from ai_orchestrator.harness.controller import Controller, ControllerError
from ai_orchestrator.harness.projects import ProjectActionError
from ai_orchestrator.harness.store import encode
from ai_orchestrator.harness.workspaces import git


async def no_provider_turns(*args, **kwargs):
    raise AssertionError("Project creation must not invoke a model provider")


def initialise(root: Path):
    root.mkdir()
    for args in (("init", "-b", "main"), ("config", "user.name", "Creation Test"), ("config", "user.email", "creation@example.invalid")):
        git(root, *args)
    git(root, "commit", "--allow-empty", "-m", "initial")
    return {"path": str(root), "name": root.name, "initial_commit": git(root, "rev-parse", "HEAD").decode().strip()}


def test_concurrent_retries_create_and_register_once_then_survive_restart(tmp_path, monkeypatch):
    async def scenario():
        controller = Controller(tmp_path / "data", runner=no_provider_turns)
        await controller.start()
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def create(parent, name):
            assert not controller.store.connection.in_transaction
            calls.append((parent, name))
            entered.set()
            await release.wait()
            return initialise(Path(parent) / name)

        monkeypatch.setattr("ai_orchestrator.harness.projects.create_project", create)
        first = asyncio.create_task(controller.create_project(str(tmp_path), "New project", "stable"))
        await asyncio.wait_for(entered.wait(), 5)
        duplicate = asyncio.create_task(controller.create_project(str(tmp_path), "New project", "stable"))
        release.set()
        results = await asyncio.gather(first, duplicate)
        assert results[0] == results[1]
        assert len(calls) == 1 and len(controller.list_projects()) == 1
        assert results[0]["conversation_options"] == controller.list_projects()[0]["conversation_options"]
        assert results[0]["initial_commit"] == git(Path(results[0]["path"]), "rev-parse", "HEAD").decode().strip()
        with pytest.raises(ControllerError, match="different project"):
            await controller.create_project(str(tmp_path), "Different project", "stable")
        assert not (tmp_path / "Different project").exists()
        await controller.close()
        restored = Controller(tmp_path / "data", runner=no_provider_turns)
        await restored.start()
        try:
            assert await restored.create_project(str(tmp_path), "New project", "stable") == results[0]
            assert len(calls) == 1
        finally:
            await restored.close()
    asyncio.run(scenario())


def test_failed_creation_keeps_partial_folder_and_cannot_repeat_the_write(tmp_path, monkeypatch):
    async def scenario():
        controller = Controller(tmp_path / "data", runner=no_provider_turns)
        await controller.start()
        calls = []

        async def fail(parent, name):
            assert not controller.store.connection.in_transaction
            calls.append(name)
            target = Path(parent) / name
            target.mkdir()
            (target / "preserved.txt").write_text("Do not delete this work.")
            raise ProjectActionError("The owner's signing key is unavailable.", created_path=str(target))

        monkeypatch.setattr("ai_orchestrator.harness.projects.create_project", fail)
        try:
            with pytest.raises(ProjectActionError, match="signing key"):
                await controller.create_project(str(tmp_path), "Partial", "attempt")
            with pytest.raises(ControllerError, match="Open folder"):
                await controller.create_project(str(tmp_path), "Partial", "attempt")
            assert calls == ["Partial"]
            assert (tmp_path / "Partial" / "preserved.txt").read_text() == "Do not delete this work."
            assert controller.list_projects() == []
            assert any(event["type"] == "project.creation_blocked" for event in controller.events())
        finally:
            await controller.close()
    asyncio.run(scenario())


def test_restart_pending_creation_never_reenters_the_filesystem_helper(tmp_path, monkeypatch):
    async def scenario():
        controller = Controller(tmp_path / "data", runner=no_provider_turns)
        await controller.start()
        target = tmp_path / "Interrupted"
        target.mkdir()
        (target / "owner-file.txt").write_text("Preserved after crash")
        controller.store.execute("INSERT INTO requests(scope,key,kind,result_id,payload_json) VALUES('project-create','crashed','project_pending',?,?)", (str(target), encode({"parent_path": str(tmp_path), "name": "Interrupted"})))
        await controller.close()

        async def unexpected(*args):
            raise AssertionError("A preserved creation request must not execute twice")

        monkeypatch.setattr("ai_orchestrator.harness.projects.create_project", unexpected)
        restored = Controller(tmp_path / "data", runner=no_provider_turns)
        await restored.start()
        try:
            with pytest.raises(ControllerError, match="earlier creation attempt"):
                await restored.create_project(str(tmp_path), "Interrupted", "crashed")
            assert (target / "owner-file.txt").read_text() == "Preserved after crash"
        finally:
            await restored.close()
    asyncio.run(scenario())
