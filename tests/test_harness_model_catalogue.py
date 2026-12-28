import asyncio
import copy
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from ai_orchestrator.harness.config import DEFAULTS
from ai_orchestrator.harness.model_catalogue import (
    CatalogueError,
    ModelCatalogue,
    client_signature,
    configured_catalogue,
    discover_provider,
    parse_agy_models,
    parse_claude_models,
    parse_codex_models,
)


def config():
    result = copy.deepcopy(DEFAULTS)
    for provider, model in (("codex", "gpt-small"), ("claude", "opus"), ("agy", "gemini-high")):
        result["providers"][provider].update(model=model, effort="high")
    return result


def model(identifier="model-new", *, efforts=("low", "high")):
    return {"id": identifier, "label": identifier, "description": "Native client model", "efforts": [{"value": value, "label": value} for value in efforts], "default_effort": efforts[0], "availability": "available", "is_default": False}


def test_codex_keeps_exact_ids_versions_efforts_and_hides_internal_models():
    rows = [
        {"model": "gpt-large-v2", "displayName": "GPT Large V2", "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "ultra"}], "defaultReasoningEffort": "low", "isDefault": True},
        {"model": "gpt-small", "displayName": "GPT Small", "supportedReasoningEfforts": [{"reasoningEffort": "medium"}, {"reasoningEffort": "max"}], "defaultReasoningEffort": "medium"},
        {"model": "automatic-review-internal", "hidden": True},
    ]
    result = parse_codex_models(rows)
    assert [item["id"] for item in result] == ["gpt-large-v2", "gpt-small"]
    assert result[0]["label"] == "GPT Large V2"
    assert result[0]["default_effort"] == "low"
    assert [entry["value"] for entry in result[1]["efforts"]] == ["medium", "max"]
    assert result[0]["is_default"] is True


def test_codex_does_not_guess_a_missing_reasoning_default():
    result = parse_codex_models([{"model": "model", "supportedReasoningEfforts": [{"reasoningEffort": "high"}]}])
    assert result[0]["default_effort"] == ""
    assert [entry["value"] for entry in result[0]["efforts"]] == ["", "high"]


def test_claude_keeps_alias_and_resolved_version_without_guessing_effort_default():
    result = parse_claude_models([
        {"value": "opus", "resolvedModel": "claude-opus-5-5", "displayName": "Opus", "description": "Opus 5.5 · Vendor description", "supportsEffort": True, "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]},
        {"value": "tiny", "displayName": "Tiny", "supportsEffort": False},
        {"value": "default", "resolvedModel": "claude-opus-5-5", "displayName": "Default (recommended)"},
    ])
    assert result[0]["id"] == "opus"
    assert result[0]["resolved_model"] == "claude-opus-5-5"
    assert result[0]["label"] == "Opus 5.5"
    assert result[0]["default_effort"] == ""
    assert [entry["value"] for entry in result[1]["efforts"]] == [""]
    assert result[2]["label"] == "Default (recommended) · Opus 5.5"


def test_claude_preserves_full_native_names_when_descriptions_are_marketing_copy():
    result = parse_claude_models([
        {"value": "default", "resolvedModel": "claude-opus-5-5", "displayName": "Default (recommended)", "description": "Use the default model"},
        {"value": "opus", "resolvedModel": "claude-opus-5-5", "displayName": "Opus 5.5", "description": "For complex work and everyday tasks"},
        {"value": "claude-fable-5-1", "resolvedModel": "claude-fable-5-1", "displayName": "Fable 5.1", "description": "Most capable for difficult tasks"},
        {"value": "claude-opus-4-8", "displayName": "Opus 4.8", "description": "Earlier generation"},
    ])
    assert [entry["id"] for entry in result] == ["default", "opus", "claude-fable-5-1", "claude-opus-4-8"]
    assert [entry["label"] for entry in result] == ["Default (recommended) · Opus 5.5", "Opus 5.5", "Fable 5.1", "Opus 4.8"]
    assert result[1]["description"] == "For complex work and everyday tasks"


@pytest.mark.parametrize("description", ["For complex work and everyday tasks", "For 5.5-generation tasks", "Sonnet 5.5 · A different model", "Opus is our best model"])
def test_claude_never_uses_marketing_or_another_models_description_as_a_name(description):
    result = parse_claude_models([{"value": "opus", "resolvedModel": "claude-opus-5-5", "displayName": "Opus", "description": description}])
    assert result[0]["label"] == "Opus · claude-opus-5-5"


def test_google_does_not_invent_neon_or_cross_product_efforts():
    result = parse_agy_models("Fetching available models...\ngemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\ngemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n")
    assert len(result) == 2
    assert result[0]["label"] == "Gemini 4 Hydrogen (High)"
    assert result[1]["efforts"] == [{"value": "", "label": "Use model variant"}]
    assert result[1]["default_effort"] == ""
    with pytest.raises(CatalogueError):
        parse_agy_models("not logged in\n")


@pytest.mark.asyncio
async def test_refresh_parallel_then_snapshot_and_ensure_do_not_launch_clients(tmp_path):
    calls = []
    pending = set()
    all_started = asyncio.Event()

    async def discover(provider, spec):
        calls.append(provider)
        pending.add(provider)
        if len(pending) == 3:
            all_started.set()
        await asyncio.wait_for(all_started.wait(), 1)
        return {"source": "Native test client", "models": [model(spec["model"]), model(provider + "-next")]}

    catalogue = ModelCatalogue(tmp_path, discoverer=discover)
    result = await catalogue.refresh(config())
    assert len(calls) == 3
    assert all(entry["status"] == "ready" for entry in result["providers"].values())
    assert catalogue.snapshot(config()) == result
    assert await catalogue.ensure(config()) == result
    assert len(calls) == 3
    assert stat.S_IMODE(catalogue.path.stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_disk_cache_stale_until_refreshed_and_configured_default_preserved(tmp_path):
    async def discover(provider, spec):
        return {"source": "Native client", "models": [model(spec["model"]), model(provider + "-new")]}

    catalogue = ModelCatalogue(tmp_path, discoverer=discover)
    await catalogue.refresh(config())
    restored = ModelCatalogue(tmp_path, discoverer=discover)
    stale = restored.snapshot(config())["providers"]["codex"]
    assert stale["status"] == "stale"
    assert stale["models"][0]["id"] == "gpt-small"
    assert stale["models"][0]["availability"] == "configured"
    assert stale["models"][0]["default_effort"] == "high"
    assert stale["models"][1]["availability"] == "unavailable"
    assert (await restored.ensure(config()))["providers"]["codex"]["status"] == "ready"


@pytest.mark.asyncio
async def test_failed_refresh_keeps_last_catalogue_explicitly_stale(tmp_path):
    failing = False

    async def discover(provider, spec):
        if failing:
            raise RuntimeError("credential=do-not-leak")
        return {"source": "Native client", "models": [model(spec["model"]), model(provider + "-new")]}

    catalogue = ModelCatalogue(tmp_path, discoverer=discover)
    await catalogue.refresh(config())
    failing = True
    result = await catalogue.refresh(config())
    assert all(entry["status"] == "stale" for entry in result["providers"].values())
    assert "credential" not in json.dumps(result)
    assert "credential" not in catalogue.path.read_text()
    assert result["providers"]["codex"]["models"][1]["id"] == "codex-new"
    assert result["providers"]["codex"]["models"][1]["availability"] == "unavailable"


@pytest.mark.asyncio
async def test_client_or_profile_change_discards_old_account_choices(tmp_path, monkeypatch):
    home = tmp_path / "home"
    marker = home / "Library/Application Support/Claude/.claude-profiles-id"
    marker.parent.mkdir(parents=True)
    marker.write_text("1")
    monkeypatch.setattr(Path, "home", lambda: home)
    calls = []

    async def discover(provider, spec):
        calls.append(provider)
        return {"source": "Native client", "models": [model(provider + "-account-model")]}

    catalogue = ModelCatalogue(tmp_path / "cache", discoverer=discover)
    await catalogue.refresh(config())
    marker.write_text("personal-profile")
    stale = catalogue.snapshot(config())["providers"]["claude"]
    assert stale["status"] == "unavailable"
    assert [item["id"] for item in stale["models"]] == ["opus"]
    await catalogue.ensure(config())
    assert calls.count("claude") == 2
    assert len(calls) == 4
    changed = config()
    changed["providers"]["codex"]["executable"] = "/new/client"
    assert catalogue.snapshot(changed)["providers"]["codex"]["status"] == "unavailable"


@pytest.mark.asyncio
async def test_signin_changes_within_claude_wrapper_profile_invalidate_cached_choices(tmp_path, monkeypatch):
    home = tmp_path / "home"
    credentials = home / ".local/share/claude-cli-profiles/example-profile/.credentials.json"
    credentials.parent.mkdir(parents=True)
    credentials.write_text("first-private-account")
    monkeypatch.setattr(Path, "home", lambda: home)
    calls = []

    async def discover(provider, spec):
        calls.append(provider)
        return {"source": "Native client", "models": [model("account-model-" + str(len(calls)))]}

    selected = config()
    selected["providers"] = {"claude": selected["providers"]["claude"]}
    catalogue = ModelCatalogue(tmp_path / "cache", discoverer=discover)
    await catalogue.refresh(selected)
    credentials.write_text("second-private-account-in-the-same-profile")
    stale = catalogue.snapshot(selected)["providers"]["claude"]
    assert stale["status"] == "unavailable"
    assert [entry["id"] for entry in stale["models"]] == ["opus"]
    refreshed = await catalogue.ensure(selected)
    assert len(calls) == 2
    assert refreshed["providers"]["claude"]["status"] == "ready"
    assert "private-account" not in catalogue.path.read_text()


def test_bad_cache_does_not_break_settings_or_read_credentials(tmp_path, monkeypatch):
    (tmp_path / "model-catalogue.json").write_text(json.dumps({"version": 1, "providers": {"codex": {"models": ["bad"]}}}))
    original = Path.read_text

    def safe_read(path, *args, **kwargs):
        assert path.name == "model-catalogue.json"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", safe_read)
    catalogue = ModelCatalogue(tmp_path)
    result = catalogue.snapshot(config())
    assert result["providers"]["codex"]["models"][0]["id"] == "gpt-small"
    assert client_signature("codex", config()["providers"]["codex"])


@pytest.mark.asyncio
async def test_google_configured_effort_only_added_to_matching_variant(tmp_path):
    selected = config()
    selected["providers"] = {"agy": {**selected["providers"]["agy"], "model": "gemini-high"}}

    async def discover(provider, spec):
        return {"source": "agy models", "models": parse_agy_models("gemini-high\tGemini High\ngemini-low\tGemini Low\n")}

    result = await ModelCatalogue(tmp_path, discoverer=discover).refresh(selected)
    high, low = result["providers"]["agy"]["models"]
    assert [entry["value"] for entry in high["efforts"]] == ["", "high"]
    assert [entry["value"] for entry in low["efforts"]] == [""]


@pytest.mark.asyncio
async def test_owner_options_are_labelled_and_no_default_is_substituted(tmp_path):
    selected = config()
    selected["session_options"] = {"codex": {"models": ["owner-experimental"], "efforts": ["medium"]}}
    catalogue = ModelCatalogue(tmp_path)
    result = catalogue.snapshot(selected)["providers"]["codex"]
    assert [entry["id"] for entry in result["models"]] == ["gpt-small", "owner-experimental"]
    assert all(entry["availability"] == "configured" for entry in result["models"])
    assert [entry["value"] for entry in result["models"][1]["efforts"]] == ["high", "medium"]


def executable(tmp_path, body):
    path = tmp_path / "client"
    path.write_text("#!" + sys.executable + "\n" + body)
    path.chmod(0o700)
    return str(path)


@pytest.mark.asyncio
async def test_codex_protocol_lists_models_without_threads_or_turns(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-be-forwarded")
    path = executable(tmp_path, '''import json,os,sys
assert "OPENAI_API_KEY" not in os.environ
if sys.argv[1:]==["login","status"]:
 print("Logged in using ChatGPT");sys.exit(0)
assert 'forced_login_method="chatgpt"' in sys.argv
for line in sys.stdin:
 request=json.loads(line);method=request["method"]
 assert method in {"initialize","initialized","model/list"}
 if method=="initialized": continue
 result={} if method=="initialize" else {"data":[{"model":"native-model","displayName":"Native model","supportedReasoningEfforts":[{"reasoningEffort":"high"}],"defaultReasoningEffort":"high"}],"nextCursor":None}
 print(json.dumps({"id":request["id"],"result":result}),flush=True)
''')
    result = await discover_provider("codex", {"executable": path})
    assert result["models"][0]["id"] == "native-model"


@pytest.mark.asyncio
async def test_claude_protocol_initialises_without_any_user_prompt_or_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-be-forwarded")
    path = executable(tmp_path, '''import json,os,sys
assert "ANTHROPIC_API_KEY" not in os.environ
if sys.argv[1:]==["auth","status","--json"]:
 print(json.dumps({"loggedIn":True,"authMethod":"claude.ai"}));sys.exit(0)
assert "--safe-mode" in sys.argv and "--no-session-persistence" in sys.argv
assert sys.argv[sys.argv.index("--tools")+1]==""
request=json.loads(sys.stdin.readline())
assert request["type"]=="control_request" and request["request"]["subtype"]=="initialize"
print(json.dumps({"type":"control_response","response":{"subtype":"success","request_id":request["request_id"],"response":{"models":[{"value":"opus","resolvedModel":"claude-opus-current","displayName":"Opus","supportsEffort":False}],"account":{"email":"private@example.test"}}}}),flush=True)
sys.stdin.read()
''')
    result = await discover_provider("claude", {"executable": path})
    assert result["models"][0]["id"] == "opus"
    assert "private@example" not in json.dumps(result)


@pytest.mark.asyncio
async def test_google_protocol_only_runs_models_subcommand(tmp_path):
    path = executable(tmp_path, 'import sys\nassert sys.argv[1:]==["models"]\nprint("gemini-native\\tGemini Native")\n')
    result = await discover_provider("agy", {"executable": path})
    assert result["models"][0]["id"] == "gemini-native"


@pytest.mark.asyncio
async def test_cancelled_discovery_stops_its_process(tmp_path):
    pid_file = tmp_path / "child.pid"
    path = executable(tmp_path, f'import os,time\nopen({str(pid_file)!r},"w").write(str(os.getpid()))\ntime.sleep(30)\n')
    pending = asyncio.create_task(discover_provider("claude", {"executable": path}))
    try:
        async with asyncio.timeout(10):
            while True:
                if pending.done():
                    await pending
                    pytest.fail("Discovery ended before its child reported readiness")
                contents = pid_file.read_text().strip() if pid_file.exists() else ""
                if contents:
                    pid = int(contents)
                    break
                await asyncio.sleep(.05)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_signed_out_client_cannot_advertise_models_as_available(tmp_path):
    path = executable(tmp_path, 'import sys\nassert sys.argv[1:]==["login","status"]\nprint("Not logged in");sys.exit(1)\n')
    selected = config()
    selected["providers"] = {"codex": {**selected["providers"]["codex"], "executable": path}}
    result = await ModelCatalogue(tmp_path / "cache").refresh(selected)
    assert result["providers"]["codex"]["status"] == "unavailable"
    assert [entry["availability"] for entry in result["providers"]["codex"]["models"]] == ["configured"]


@pytest.mark.asyncio
async def test_profile_changed_during_discovery_is_not_marked_verified(tmp_path, monkeypatch):
    import ai_orchestrator.harness.model_catalogue as module
    signatures = {"claude": "first-account"}
    monkeypatch.setattr(module, "client_signature", lambda provider, spec: signatures[provider])

    async def discover(provider, spec):
        signatures[provider] = "second-account"
        return {"source": "Native client", "models": [model("first-account-only")]}

    selected = config()
    selected["providers"] = {"claude": selected["providers"]["claude"]}
    result = await ModelCatalogue(tmp_path, discoverer=discover).refresh(selected)
    assert result["providers"]["claude"]["status"] == "unavailable"
    assert [entry["id"] for entry in result["providers"]["claude"]["models"]] == ["opus"]
