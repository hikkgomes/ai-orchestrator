"""Vendor protocol contracts and actual process-lifecycle tests (no model calls)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import sys
from pathlib import Path

import pytest

from ai_orchestrator.harness import providers
from ai_orchestrator.harness.providers import (
    ProviderBlocked,
    ProviderCancelled,
    ProviderError,
    ProviderRequest,
    ProviderSpec,
    _Receipt,
    build_command,
    invoke,
    provider_environment,
)


SCHEMA = {
    "type": "object",
    "properties": {"status": {"type": "string", "enum": ["complete", "blocked"]}},
    "required": ["status"],
    "additionalProperties": False,
}
SESSION = "055a398f-db14-4c5f-abbb-1bf03f8120a7"


def result_events(provider: str, data: dict | None = None) -> list[dict]:
    text = json.dumps(data) if data is not None else "Finished."
    if provider == "codex":
        return [
            {"type": "thread.started", "thread_id": SESSION},
            {"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": text}},
            {"type": "turn.completed", "usage": {"input_tokens": 30, "output_tokens": 4}},
        ]
    if provider == "claude":
        result = {"type": "result", "subtype": "success", "is_error": False, "session_id": SESSION, "result": text, "permission_denials": []}
        if data is not None:
            result["structured_output"] = data
        return [{"type": "system", "subtype": "init", "session_id": SESSION, "model": "claude-test-model"}, result]
    result = {"conversation_id": SESSION, "status": "SUCCESS", "response": text}
    if data is not None:
        result["structured_output"] = data
    return [{"event": "init", "conversation_id": SESSION, "init": {"model": "gemini-4-hydrogen-medium"}}, {"event": "result", "result": result}]


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_parses_vendor_terminal_receipt(provider: str, tmp_path: Path):
    receipt = _Receipt(ProviderSpec(provider, provider), ProviderRequest("task", tmp_path, "reviewer", schema=SCHEMA))
    for event in result_events(provider, {"status": "complete"}):
        receipt.add(event)
    result = receipt.finish(0, "")
    assert result.session_id == SESSION
    assert result.data == {"status": "complete"}
    assert result.provider == provider
    assert result.denied_tools == []


@pytest.mark.parametrize("provider,terminal,expected", [
    ("codex", {"type": "turn.completed", "usage": {"input_tokens": 30, "cached_input_tokens": 20, "output_tokens": 4}}, {"input_tokens": 30, "cached_input_tokens": 20, "output_tokens": 4}),
    ("claude", {"type": "result", "usage": {"input_tokens": 5, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 12, "output_tokens": 7}}, {"input_tokens": 5, "cache_read_input_tokens": 90, "cache_creation_input_tokens": 12, "output_tokens": 7}),
    ("agy", {"event": "result", "result": {"usage": {"input_tokens": 20, "output_tokens": 4, "thinking_tokens": 8, "total_tokens": 32}}}, {"input_tokens": 20, "output_tokens": 4, "thinking_tokens": 8, "total_tokens": 32}),
    ("codex", {"type": "turn.failed", "usage": {"input_tokens": 11, "output_tokens": 0, "cached_input_tokens": -1, "thinking_tokens": True, "cost": 123}}, {"input_tokens": 11, "output_tokens": 0}),
    ("agy", {"event": "result", "result": {}}, None),
    ("claude", {"type": "result", "usage": {"input_tokens": "30"}}, None),
])
def test_native_usage_preserves_reported_counters_without_estimation(provider, terminal, expected):
    earlier = {"type": "assistant", "usage": {"input_tokens": 1000}}
    assert providers.native_usage(provider, [earlier, terminal]) == expected
    assert providers.native_usage(provider, [earlier]) is None


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_no_terminal_is_not_success(provider: str, tmp_path: Path):
    receipt = _Receipt(ProviderSpec(provider, provider), ProviderRequest("task", tmp_path, "reviewer"))
    receipt.add(result_events(provider)[0])
    with pytest.raises(ProviderError, match="without a successful terminal"):
        receipt.finish(0, "")


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_schema_failure_does_not_count_as_completion(provider: str, tmp_path: Path):
    receipt = _Receipt(ProviderSpec(provider, provider), ProviderRequest("task", tmp_path, "reviewer", schema=SCHEMA))
    for event in result_events(provider, {"status": "invented"}):
        receipt.add(event)
    with pytest.raises(ProviderError, match="failed validation"):
        receipt.finish(0, "")


def test_agy_permission_denial_with_success_exit_is_blocked(tmp_path: Path):
    receipt = _Receipt(ProviderSpec("agy", "agy"), ProviderRequest("review", tmp_path, "reviewer"))
    receipt.add({"event": "step_update", "step_update": {"conversation_id": SESSION, "step_type": "tool", "tool_name": "read_file", "tool_info": {"name": "read_file", "error": {"type": "PERMISSION_DENIED", "message": "Read not permitted"}}}})
    for event in result_events("agy"):
        receipt.add(event)
    with pytest.raises(ProviderBlocked, match="read_file") as error:
        receipt.finish(0, "")
    assert error.value.session_id == SESSION
    assert error.value.denied_tools


def test_claude_permission_denials_are_recorded(tmp_path: Path):
    receipt = _Receipt(ProviderSpec("claude", "claude"), ProviderRequest("review", tmp_path, "reviewer"))
    events = result_events("claude")
    events[-1]["permission_denials"] = [{"tool_name": "Bash", "tool_input": {"command": "git diff"}}]
    for event in events:
        receipt.add(event)
    with pytest.raises(ProviderBlocked, match="Bash"):
        receipt.finish(0, "")


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_stderr_soft_denial_blocks_success(provider: str, tmp_path: Path):
    receipt = _Receipt(ProviderSpec(provider, provider), ProviderRequest("review", tmp_path, "reviewer"))
    for event in result_events(provider):
        receipt.add(event)
    with pytest.raises(ProviderBlocked, match="permission denied"):
        receipt.finish(0, "Tool run_command: permission denied")


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_wrong_resumed_session_is_rejected(provider: str, tmp_path: Path):
    receipt = _Receipt(ProviderSpec(provider, provider), ProviderRequest("continue", tmp_path, "reviewer", session_id="wanted-session"))
    for event in result_events(provider):
        receipt.add(event)
    with pytest.raises(ProviderError, match="different session"):
        receipt.finish(0, "")


def test_credits_and_api_environment_are_not_inherited():
    original = {"PATH": "/bin", "HOME": "/user", "USER": "user", "OPENAI_API_KEY": "secret", "ANTHROPIC_API_KEY": "secret", "GOOGLE_API_KEY": "secret", "CLAUDE_CODE_USE_BEDROCK": "1", "CODEX_HOME": "/another-auth", "CLAUDECODE": "nested"}
    env = provider_environment(original)
    assert env["HOME"] == "/user"
    assert env["PATH"] == "/bin"
    assert all(key not in env for key in original if key not in {"PATH", "HOME", "USER"})


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_exact_resume_and_prompt_stdin(provider: str, tmp_path: Path):
    request = ProviderRequest("private source task", tmp_path, "implementer", SESSION, SCHEMA)
    argv, stdin = build_command(ProviderSpec(provider, provider, "pinned-model", "high"), request, tmp_path / "schema.json")
    assert SESSION in argv
    assert "private source task" not in " ".join(argv)
    assert b"private source task" in stdin
    assert "--last" not in argv and "--continue" not in argv
    assert all("bypass" not in argument and "skip-permissions" not in argument for argument in argv)
    if provider == "agy":
        settings = json.loads(argv[argv.index("--settings") + 1])
        assert settings["useG1Credits"] is False
        assert json.loads(stdin)["event"] == "user"
    if provider == "codex":
        assert "--no-daemon" in argv


def test_readonly_profiles_restrict_writes(tmp_path: Path):
    request = ProviderRequest("review", tmp_path, "reviewer")
    codex, _ = build_command(ProviderSpec("codex", "codex"), request)
    claude, _ = build_command(ProviderSpec("claude", "claude"), request)
    agy, _ = build_command(ProviderSpec("agy", "agy"), request)
    assert codex[codex.index("--sandbox") + 1] == "read-only"
    assert set(claude[claude.index("--tools") + 1].split(",")) == {"Read", "Glob", "Grep", "WebSearch", "WebFetch", "Skill"}
    assert "--strict-mcp-config" not in claude and claude[claude.index("--disallowedTools") + 1] == "mcp__ai-harness__*"
    assert "write_file(*)" in json.loads(agy[agy.index("--settings") + 1])["permissions"]["deny"]


def fake_cli(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "fake-provider"
    quota_protocol = """
if "app-server" in sys.argv:
 for line in sys.stdin:
  request = json.loads(line)
  if request.get("method") == "initialize":
   print(json.dumps({"id":request["id"],"result":{}}), flush=True)
  elif request.get("method") == "account/rateLimits/read":
   print(json.dumps({"id":request["id"],"result":{"ordinaryUsageAllowed":True,"rateLimits":{"limitId":"codex","primary":{"usedPercent":10,"resetsAt":2000000000},"secondary":None,"credits":{"hasCredits":False,"unlimited":False,"balance":"0"}}}}), flush=True)
 sys.exit(0)
"""
    path.write_text(f"#!{sys.executable}\nimport sys, json, os, time, subprocess, signal\n" + quota_protocol + body)
    path.chmod(0o700)
    return path


def test_invocation_streams_exact_vendor_result(tmp_path: Path):
    events = result_events("agy", {"status": "complete"})
    cli = fake_cli(tmp_path, f"payload=json.loads(sys.stdin.readline())\nassert payload['message']['content'].startswith('task')\nfor event in {events!r}:\n print(json.dumps(event), flush=True)\n")
    received = []
    started = []
    result = asyncio.run(invoke(ProviderSpec("agy", str(cli), timeout_seconds=5), ProviderRequest("task", tmp_path, "reviewer", schema=SCHEMA), on_event=received.append, on_process=lambda pid, pgid: started.append((pid, pgid))))
    assert result.data == {"status": "complete"}
    assert received == events
    assert len(started) == 1 and started[0][0] == started[0][1]


def test_api_auth_fails_before_model_invocation(tmp_path: Path):
    marker = tmp_path / "model-started"
    cli = fake_cli(tmp_path, f"if sys.argv[1:3] == ['auth', 'status']:\n print(json.dumps({{'loggedIn': True, 'authMethod': 'api_key'}})); sys.exit(0)\nopen({str(marker)!r},'w').write('started')\n")
    with pytest.raises(ProviderBlocked, match="subscription login"):
        asyncio.run(invoke(ProviderSpec("claude", str(cli), timeout_seconds=5), ProviderRequest("task", tmp_path, "reviewer")))
    assert not marker.exists()


def test_subscribed_claude_auth_and_run(tmp_path: Path):
    events = result_events("claude")
    cli = fake_cli(tmp_path, f"if sys.argv[1:3] == ['auth', 'status']:\n print(json.dumps({{'loggedIn': True, 'authMethod': 'claude.ai'}})); sys.exit(0)\nsys.stdin.read()\nfor event in {events!r}:\n print(json.dumps(event), flush=True)\n")
    result = asyncio.run(invoke(ProviderSpec("claude", str(cli), timeout_seconds=5), ProviderRequest("task", tmp_path, "reviewer")))
    assert result.session_id == SESSION


def test_nonzero_exit_is_not_masked_by_success_result(tmp_path: Path):
    events = result_events("agy")
    cli = fake_cli(tmp_path, f"sys.stdin.read()\nfor event in {events!r}:\n print(json.dumps(event), flush=True)\nprint('model failed after response',file=sys.stderr)\nsys.exit(1)\n")
    with pytest.raises(ProviderError, match="model failed") as failure:
        asyncio.run(invoke(ProviderSpec("agy", str(cli), timeout_seconds=5), ProviderRequest("task", tmp_path, "reviewer")))
    assert failure.value.exit_code == 1


def test_malformed_stream_stops_the_process(tmp_path: Path):
    cli = fake_cli(tmp_path, "sys.stdin.read()\nprint('not-json',flush=True)\ntime.sleep(30)\n")
    with pytest.raises(ProviderError, match="invalid JSON"):
        asyncio.run(invoke(ProviderSpec("agy", str(cli), timeout_seconds=5), ProviderRequest("task", tmp_path, "reviewer")))


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_cancellation_stops_descendant_process(tmp_path: Path):
    marker = tmp_path / "child-finished"
    pid_file = tmp_path / "child-pid"
    child = f"import time; from pathlib import Path; time.sleep(2); Path({str(marker)!r}).write_text('survived')"
    cli = fake_cli(tmp_path, f"sys.stdin.read()\np=subprocess.Popen([sys.executable,'-c',{child!r}])\nopen({str(pid_file)!r},'w').write(str(p.pid))\nprint(json.dumps({{'event':'init','conversation_id':{SESSION!r},'init':{{}}}}),flush=True)\ntime.sleep(30)\n")

    async def run():
        cancel = asyncio.Event()
        async def event(value):
            if value.get("event") == "init":
                cancel.set()
        with pytest.raises(ProviderCancelled) as stopped:
            await invoke(ProviderSpec("agy", str(cli), timeout_seconds=5), ProviderRequest("task", tmp_path, "reviewer"), cancel_event=cancel, on_event=event)
        assert stopped.value.session_id == SESSION
        await asyncio.sleep(2.1)
    asyncio.run(run())
    assert pid_file.exists()
    assert not marker.exists()


def test_timeout_stops_process_and_retains_session(tmp_path: Path):
    cli = fake_cli(tmp_path, f"sys.stdin.read()\nprint(json.dumps({{'event':'init','conversation_id':{SESSION!r},'init':{{}}}}),flush=True)\ntime.sleep(30)\n")
    with pytest.raises(ProviderError, match="time limit") as stopped:
        # macOS framework Python can take longer than 100ms to start. Leave
        # time for its init event while still timing out the sleeping worker.
        asyncio.run(invoke(ProviderSpec("agy", str(cli), timeout_seconds=2), ProviderRequest("task", tmp_path, "reviewer")))
    assert stopped.value.session_id == SESSION


def test_cancellation_before_launch_has_no_side_effects(tmp_path: Path):
    async def run():
        event = asyncio.Event()
        event.set()
        with pytest.raises(ProviderCancelled):
            await invoke(ProviderSpec("agy", "/does/not/exist"), ProviderRequest("task", tmp_path, "reviewer"), cancel_event=event)
    asyncio.run(run())


def test_live_agy_model_effort_conflict_remains_failure(tmp_path: Path):
    # Actual agy 1.5.23 envelope from the Mac verification run.
    message = 'invalid model selection (--model "gemini-4-hydrogen-high" --effort "medium"): --model gemini-4-hydrogen-high conflicts with --effort=medium'
    receipt = _Receipt(ProviderSpec("agy", "agy"), ProviderRequest("task", tmp_path, "reviewer"))
    receipt.add({"event": "result", "result": {"conversation_id": "", "status": "ERROR", "response": "", "error": message, "duration_seconds": 0, "num_turns": 0, "usage": {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}, "finished_reason": "error"}})
    with pytest.raises(ProviderError, match="conflicts with --effort=medium") as failure:
        receipt.finish(1, "error: " + message)
    assert failure.value.session_id is None


@pytest.mark.parametrize("live", [False, True, None])
def test_darwin_cleanup_permission_error_requires_confirmed_empty_group(monkeypatch, live):
    # Codex exits while its computer-use helper is still in the process group.
    # SIGTERM succeeds, but Darwin returns EPERM for the now-empty dying group.
    class Process:
        pid = 123456
        returncode = 0
        async def wait(self):
            return self.returncode
    signals = []
    def killpg(pid, sig):
        signals.append(sig)
        if sig == signal.SIGKILL:
            raise PermissionError("Operation not permitted")
    async def has_live_members(pid):
        assert pid == Process.pid
        return live
    monkeypatch.setattr(providers.os, "killpg", killpg)
    monkeypatch.setattr(providers, "_group_has_live_members", has_live_members)
    if live is False:
        asyncio.run(providers._stop_group(Process()))
    else:
        with pytest.raises(ProviderBlocked, match="termination is unconfirmed"):
            asyncio.run(providers._stop_group(Process()))
    assert signals == [signal.SIGTERM, signal.SIGKILL]


@pytest.mark.parametrize("session_id", [None, SESSION])
def test_workers_block_only_harness_recursion_and_controller_owned_delegation(tmp_path, session_id):
    request = ProviderRequest("implementation", tmp_path, "implementer", session_id)
    override = 'mcp_servers.ai-harness={enabled=false,command="/installed/harness-mcp"}'
    codex, _ = build_command(ProviderSpec("codex", "codex"), request, codex_harness_override=override)
    assert override in codex
    assert "mcp_servers.ai-harness.enabled=false" not in codex
    assert 'plugins."ai-harness@henrique-harness".enabled=false' in codex
    assert not any(value in {"plugins={}", "plugins.enabled=false"} for value in codex)
    disabled = [codex[index + 1] for index, value in enumerate(codex) if value == "--disable"]
    assert set(disabled) == {"multi_agent", "multi_agent_v2"}
    assert codex[codex.index("--sandbox") + 1] == "workspace-write"
    claude, _ = build_command(ProviderSpec("claude", "claude"), request)
    assert claude[claude.index("--disallowedTools") + 1] == "mcp__ai-harness__*"
    assert "--strict-mcp-config" not in claude and "--mcp-config" not in claude
    agy, _ = build_command(ProviderSpec("agy", "agy"), request)
    permissions = json.loads(agy[agy.index("--settings") + 1])["permissions"]
    assert "mcp(ai-harness/*)" in permissions["deny"]
    assert "mcp(*)" not in permissions["deny"]


def test_agy_session_constraints_preserve_existing_permission_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".gemini/antigravity-cli/settings.json"
    path.parent.mkdir(parents=True)
    original = {"permissions": {"allow": ["mcp(linter/*)"], "ask": ["command(git push)"], "deny": ["write_file(.env)"]}, "otherSetting": "retained on disk"}
    path.write_text(json.dumps(original))
    argv, _ = build_command(ProviderSpec("agy", "agy"), ProviderRequest("implement", tmp_path, "implementer"))
    effective = json.loads(argv[argv.index("--settings") + 1])["permissions"]
    assert effective == {"allow": ["mcp(linter/*)"], "ask": ["command(git push)"], "deny": ["write_file(.env)", "mcp(ai-harness/*)"]}
    assert json.loads(path.read_text()) == original


@pytest.mark.parametrize("session_id", [None, SESSION])
@pytest.mark.parametrize("transport", [
    pytest.param({"type": "stdio", "command": '/Users/test/.codex/plugins/cache/henrique-harness/ai-harness/1.1.0/scripts/harness-mcp', "args": [], "env": {}, "env_vars": [], "cwd": "/Users/test/.codex/plugins/cache/henrique-harness/ai-harness/1.1.0"}, id="native-plugin"),
    pytest.param({"type": "stdio", "command": '/Users/test/Tools ✨/"quoted"/orch', "args": ["--private-token", "test-credential"], "env": {"TOKEN": "test-credential"}}, id="direct-stdio"),
    pytest.param({"type": "streamable_http", "url": "http://127.0.0.1:8765/mcp", "http_headers": {"Authorization": "Bearer test-credential"}}, id="direct-http"),
    pytest.param(None, id="not-installed"),
])
def test_codex_effective_mcp_override_handles_plugin_direct_and_absent_server(tmp_path, transport, session_id):
    events = result_events("codex", {"status": "complete"})
    response = {"name": "ai-harness", "enabled": True, "disabled_reason": None, "transport": transport, "enabled_tools": None, "disabled_tools": None, "startup_timeout_sec": None, "tool_timeout_sec": None}
    mcp = f"print(json.dumps({response!r})); sys.exit(0)" if transport is not None else "print(\"Error: No MCP server named 'ai-harness' found.\",file=sys.stderr); sys.exit(1)"
    expected = None if transport is None else {"enabled": False, **{key: transport[key] for key in ("command", "url") if key in transport}}
    cli = fake_cli(tmp_path, f"""import tomllib
if sys.argv[1:3] == ['login','status']:
 print('Logged in using ChatGPT'); sys.exit(0)
if sys.argv[1:4] == ['mcp','get','ai-harness']:
 {mcp}
overrides = [arg for arg in sys.argv if arg.startswith('mcp_servers.')]
assert len(overrides) == {int(transport is not None)}
if overrides:
 actual = tomllib.loads(overrides[0])['mcp_servers']['ai-harness']
 assert actual == {expected!r}, actual
assert 'test-credential' not in ' '.join(sys.argv)
assert 'plugins.\"ai-harness@henrique-harness\".enabled=false' in sys.argv
assert 'multi_agent' in sys.argv and 'multi_agent_v2' in sys.argv
if {session_id!r}:
 assert sys.argv[sys.argv.index('resume') + 1] == {session_id!r}
sys.stdin.read()
for event in {events!r}:
 print(json.dumps(event),flush=True)
""")
    result = asyncio.run(invoke(ProviderSpec("codex", str(cli), timeout_seconds=5), ProviderRequest("review", tmp_path, "reviewer", session_id=session_id, schema=SCHEMA)))
    assert result.data == {"status": "complete"}


@pytest.mark.parametrize("transport", [
    None, [], {}, {"type": "stdio"}, {"type": "stdio", "command": ""},
    {"type": "unexpected", "command": "orch"}, {"type": ["stdio"], "command": "orch"},
    {"type": "streamable_http", "url": "https://user:test-credential@example.test/mcp"},
    {"type": "streamable_http", "url": "https://example.test/mcp?token=test-credential"},
])
def test_codex_malformed_or_private_transport_blocks_before_worker_launch(tmp_path, transport):
    marker = tmp_path / "model-started"
    response = {"name": "ai-harness", "transport": transport}
    cli = fake_cli(tmp_path, f"""if sys.argv[1:3] == ['login','status']:
 print('Logged in using ChatGPT'); sys.exit(0)
if sys.argv[1:4] == ['mcp','get','ai-harness']:
 print(json.dumps({response!r})); sys.exit(0)
open({str(marker)!r},'w').write('started')
""")
    with pytest.raises(ProviderBlocked, match="Cannot verify Codex"):
        asyncio.run(invoke(ProviderSpec("codex", str(cli), timeout_seconds=5), ProviderRequest("review", tmp_path, "reviewer")))
    assert not marker.exists()


@pytest.mark.parametrize("allow", [True, False])
def test_claude_duplex_permission_roundtrip_is_exact_and_pauses_timeout(tmp_path, allow):
    body = '''
if sys.argv[1:3] == ["auth", "status"]:
 print(json.dumps({"loggedIn": True, "authMethod": "claude.ai"})); sys.exit(0)
assert "--permission-prompts" not in sys.argv
assert "--permission-prompt-tool" in sys.argv and "stdio" in sys.argv
assert os.environ["CLAUDE_CODE_SDK_READS_SESSION_STATE"] == "1"
init = json.loads(sys.stdin.readline())
assert init["request"] == {"subtype": "initialize", "hooks": None}
print(json.dumps({"type":"control_response","response":{"subtype":"success","request_id":init["request_id"],"response":{}}}), flush=True)
user = json.loads(sys.stdin.readline())
assert user["message"]["content"] == "Original body\\n\\nKeep this exact."
assert user["client_composed"] is True
print(json.dumps({"type":"system","subtype":"init","session_id":"exact-session"}), flush=True)
print(json.dumps({"type":"control_request","request_id":"permission-1","request":{"subtype":"can_use_tool","tool_name":"Write","input":{"file_path":"result.txt","content":"approved text"},"tool_use_id":"tool-1"}}), flush=True)
print(json.dumps({"type":"system","subtype":"session_state_changed","state":"requires_action"}), flush=True)
print(json.dumps({"type":"system","subtype":"progress","message":"stdout stays readable"}), flush=True)
answer = json.loads(sys.stdin.readline())
assert answer["type"] == "control_response"
assert answer["response"]["request_id"] == "permission-1"
assert answer["response"]["subtype"] == "success"
decision = answer["response"]["response"]
assert "updatedPermissions" not in decision
if decision["behavior"] == "allow":
 assert decision == {"behavior":"allow","updatedInput":{"file_path":"result.txt","content":"approved text"}}
 open("result.txt", "w").write("approved text")
else:
 assert decision["behavior"] == "deny"
print(json.dumps({"type":"system","subtype":"session_state_changed","state":"running"}), flush=True)
print(json.dumps({"type":"result","subtype":"success","is_error":False,"session_id":"exact-session","result":"Finished","permission_denials":[]}), flush=True)
print(json.dumps({"type":"system","subtype":"session_state_changed","state":"idle"}), flush=True)
assert sys.stdin.read() == ""
'''
    executable = fake_cli(tmp_path, body)

    async def scenario():
        progress = asyncio.Event()
        seen = []
        async def event(value):
            if value.get("subtype") == "progress":
                progress.set()
        async def permission(value):
            seen.append(value)
            await asyncio.wait_for(progress.wait(), 1)
            await asyncio.sleep(1.1)  # Human wait is outside the one-second execution budget.
            return {"behavior": "allow", "updatedInput": value["input"]} if allow else {"behavior": "deny", "message": "The user declined this action."}
        completed = await invoke(ProviderSpec("claude", str(executable), timeout_seconds=1), ProviderRequest("Original body\n\nKeep this exact.", tmp_path, "implementer", interactive_permissions=True), on_permission=permission, on_event=event)
        assert completed.session_id == "exact-session"
        assert seen[0]["request_id"] == "permission-1"
        assert (tmp_path / "result.txt").exists() is allow
    asyncio.run(scenario())


def test_native_permission_cancellation_does_not_send_a_stale_response(tmp_path):
    body = '''
if sys.argv[1:3] == ["auth", "status"]:
 print(json.dumps({"loggedIn":True,"authMethod":"claude.ai"})); sys.exit(0)
init = json.loads(sys.stdin.readline())
print(json.dumps({"type":"control_response","response":{"subtype":"success","request_id":init["request_id"],"response":{}}}), flush=True)
json.loads(sys.stdin.readline())
print(json.dumps({"type":"control_request","request_id":"cancel-me","request":{"subtype":"can_use_tool","tool_name":"Bash","input":{"command":"echo test"}}}), flush=True)
time.sleep(.1)
print(json.dumps({"type":"control_cancel_request","request_id":"cancel-me"}), flush=True)
print(json.dumps({"type":"result","subtype":"success","is_error":False,"session_id":"cancel-session","result":"Action abandoned","permission_denials":[]}), flush=True)
assert sys.stdin.read() == ""
'''
    executable = fake_cli(tmp_path, body)

    async def scenario():
        interrupted = asyncio.Event()
        async def permission(value):
            try:
                await asyncio.Event().wait()
            finally:
                interrupted.set()
        completed = await invoke(ProviderSpec("claude", str(executable), timeout_seconds=2), ProviderRequest("Work", tmp_path, "implementer", interactive_permissions=True), on_permission=permission)
        assert completed.session_id == "cancel-session"
        assert interrupted.is_set()
    asyncio.run(scenario())


@pytest.mark.parametrize("snapshot,blocked", [
    ({"primary": {"usedPercent": 100, "resetsAt": 2000000000}, "credits": {"hasCredits": True, "balance": "100"}}, True),
    ({"primary": {"usedPercent": 20}, "secondary": {"usedPercent": 100}, "credits": {"hasCredits": True}}, True),
    ({"primary": {"usedPercent": 20}, "credits": {"hasCredits": False, "unlimited": False}}, False),
    ({"credits": {"hasCredits": True}}, True),
])
def test_codex_preflight_never_uses_credits_to_bypass_reported_quota(monkeypatch, snapshot, blocked):
    from ai_orchestrator.harness import model_catalogue
    async def read(executable):
        return {"ordinaryUsageAllowed": True, "rateLimits": snapshot}
    monkeypatch.setattr(model_catalogue, "read_codex_limits", read)
    async def scenario():
        if blocked:
            with pytest.raises(ProviderBlocked):
                await providers._codex_subscription_preflight(ProviderSpec("codex", "codex"), None, None)
        else:
            await providers._codex_subscription_preflight(ProviderSpec("codex", "codex"), None, None)
    asyncio.run(scenario())


@pytest.mark.parametrize("permission", [None, False])
def test_codex_preflight_requires_authoritative_included_usage_permission(monkeypatch, permission):
    from ai_orchestrator.harness import model_catalogue
    async def read(executable):
        return {"ordinaryUsageAllowed": permission, "rateLimits": {"primary": {"usedPercent": 0}, "credits": {"hasCredits": True}}}
    monkeypatch.setattr(model_catalogue, "read_codex_limits", read)
    with pytest.raises(ProviderBlocked, match="ordinary subscription quota"):
        asyncio.run(providers._codex_subscription_preflight(ProviderSpec("codex", "codex"), None, None))


@pytest.mark.parametrize("credits", [None, {"hasCredits": True, "unlimited": False}, {"hasCredits": False, "unlimited": True}, {"hasCredits": False}])
def test_codex_credit_guard_blocks_unknown_or_spendable_credit_pool(monkeypatch, credits):
    from ai_orchestrator.harness import model_catalogue
    async def read(executable):
        return {"ordinaryUsageAllowed": True, "rateLimits": {"primary": {"usedPercent": 10}, "credits": credits}}
    monkeypatch.setattr(model_catalogue, "read_codex_limits", read)
    with pytest.raises(ProviderBlocked, match="credit spending") as raised:
        asyncio.run(providers._codex_subscription_preflight(ProviderSpec("codex", "codex"), None, None))
    assert raised.value.billing_required is True


@pytest.mark.parametrize("role", ["coordinator", "planner", "reviewer"])
def test_agy_inspection_is_scoped_and_preserves_owner_restrictions(tmp_path, monkeypatch, role):
    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    path = home / ".gemini/antigravity-cli/settings.json"
    path.parent.mkdir(parents=True)
    original = {"toolPermission": "always-proceed", "permissions": {
        "allow": ["command(git commit)", "command(*)", "command(git log)", "read_url(example.org)", "read_file(/approved/source)", "write_file(*)", "mcp(linter/*)"],
        "ask": ["command(git push)", "read_file(/sensitive)"],
        "deny": ["read_file(/denied)", "command(git log -n 15 --oneline)"],
    }}
    path.write_text(json.dumps(original))
    argv, stdin = build_command(ProviderSpec("agy", "agy"), ProviderRequest("Inspect", project, role))
    effective = json.loads(argv[argv.index("--settings") + 1])
    permissions = effective["permissions"]
    assert effective["useG1Credits"] is False
    assert effective["toolPermission"] == "request-review"
    assert effective["enableTerminalSandbox"] is True and "--sandbox" in argv
    assert argv[argv.index("--mode") + 1] == "plan"
    assert permissions["ask"] == original["permissions"]["ask"]
    assert set(original["permissions"]["deny"]) < set(permissions["deny"])
    assert "write_file(*)" in permissions["deny"] and "mcp(*)" not in permissions["deny"]
    assert "command(*)" not in permissions["deny"]
    assert {rule for rule in permissions["allow"] if not rule.startswith("command(regex:")} == {
        "read_url(example.org)", "read_file(/approved/source)", "mcp(linter/*)", f"read_file({project.resolve()})",
    }
    patterns = [rule[len("command(regex:"):-1].replace("[[:blank:]]", r"[ \t]") for rule in permissions["allow"] if rule.startswith("command(regex:")]
    def permitted(command):
        return any(re.fullmatch(pattern, command) for pattern in patterns)
    for command in ["pwd", "ls -la", "find docs -maxdepth 3 -type f", "git status -sb", "git log -n 15 --oneline", "git log --oneline -n 10", "git ls-files", "git branch --show-current", "git rev-parse HEAD", "git diff --no-ext-diff --no-textconv --stat"]:
        assert permitted(command), command
    for command in ["git commit -m x", "git push", "git log -n 15 --oneline --output=out", "git status -sb > out", "git status -sb && touch out", "git status -sb; rm x", "git status\n-sb", "git -c core.pager=sh log", "git diff", "find . -delete", "find . -maxdepth 2 -type f -exec touch out ;", "ls -la /", "python3 -c print(1)"]:
        assert not permitted(command), command
    assert "git log -n 15 --oneline" in json.loads(stdin)["message"]["content"]
    assert json.loads(path.read_text()) == original
    # A native strict policy is not weakened for a headless run.
    original["toolPermission"] = "strict"
    path.write_text(json.dumps(original))
    argv, _ = build_command(ProviderSpec("agy", "agy"), ProviderRequest("Inspect", project, role))
    assert json.loads(argv[argv.index("--settings") + 1])["toolPermission"] == "strict"


def test_agy_inspection_git_environment_is_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    events = result_events("agy")
    cli = fake_cli(tmp_path, f"""assert os.environ["GIT_OPTIONAL_LOCKS"] == "0"
assert os.environ["GIT_PAGER"] == "cat"
assert os.environ["GIT_CONFIG_COUNT"] == "4"
assert os.environ["GIT_CONFIG_KEY_0"] == "core.fsmonitor"
assert os.environ["GIT_CONFIG_VALUE_0"] == "false"
sys.stdin.read()
for event in {events!r}:
 print(json.dumps(event), flush=True)
""")
    result = asyncio.run(invoke(ProviderSpec("agy", str(cli), timeout_seconds=5), ProviderRequest("Inspect", tmp_path, "coordinator")))
    assert result.session_id == SESSION

@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_valid_structured_result_can_survive_an_optional_denial(provider, tmp_path):
    receipt = _Receipt(ProviderSpec(provider, provider), ProviderRequest("task", tmp_path, "reviewer", schema=SCHEMA))
    for event in result_events(provider, {"status": "complete"}):
        receipt.add(event)
    result = receipt.finish(0, "Optional tool: permission denied")
    assert result.data == {"status": "complete"}
    assert result.denied_tools


@pytest.mark.parametrize("provider", ["codex", "claude", "agy"])
def test_actual_required_denial_remains_a_blocker(provider, tmp_path):
    receipt = _Receipt(ProviderSpec(provider, provider), ProviderRequest("task", tmp_path, "reviewer", schema=SCHEMA))
    for event in result_events(provider, {"status": "blocked"}):
        receipt.add(event)
    with pytest.raises(ProviderBlocked, match="permission denied"):
        receipt.finish(0, "Required tool: permission denied")


def test_isolated_review_can_run_native_checks_without_edit_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / ".gemini/antigravity-cli/settings.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"permissions": {"allow": ["command(cargo check --locked)", "mcp(linter/*)"], "deny": ["command(git push)"]}}))
    request = ProviderRequest("Review", tmp_path, "reviewer", isolated_workspace=True)
    codex, prompt = build_command(ProviderSpec("codex", "codex"), request)
    assert codex[codex.index("--sandbox") + 1] == "workspace-write"
    assert b"Read-only: inspect and run permitted checks" in prompt
    claude, _ = build_command(ProviderSpec("claude", "claude"), request)
    tools = claude[claude.index("--tools") + 1].split(",")
    assert "Bash" in tools and "Write" not in tools and "Edit" not in tools
    agy, _ = build_command(ProviderSpec("agy", "agy"), request)
    permissions = json.loads(agy[agy.index("--settings") + 1])["permissions"]
    assert "command(cargo check --locked)" in permissions["allow"]
    assert "command(git push)" in permissions["deny"]
    assert "write_file(*)" in permissions["deny"]


def test_codex_workspace_out_of_credits_is_a_subscription_quota_failure(tmp_path):
    receipt = _Receipt(ProviderSpec("codex", "codex"), ProviderRequest("task", tmp_path, "planner"))
    receipt.add(result_events("codex")[0])
    receipt.add({"type": "error", "message": "Your workspace is out of credits. Add credits to continue."})
    receipt.add({"type": "turn.failed", "error": {"message": "Your workspace is out of credits. Add credits to continue."}})
    with pytest.raises(ProviderBlocked, match="out of credits") as raised:
        receipt.finish(1, "")
    assert raised.value.quota_scope == "provider"


def test_exhausted_codex_subscription_preflight_preserves_reported_reset(monkeypatch):
    from ai_orchestrator.harness import model_catalogue
    async def read(executable):
        return {"ordinaryUsageAllowed": False, "rateLimits": {"primary": {"usedPercent": 100, "resetsAt": 1797003754}, "secondary": {"usedPercent": 38}}}
    monkeypatch.setattr(model_catalogue, "read_codex_limits", read)
    with pytest.raises(ProviderBlocked) as raised:
        asyncio.run(providers._codex_subscription_preflight(ProviderSpec("codex", "codex"), None, None))
    assert raised.value.quota_scope == "provider"
    assert raised.value.retry_at_epoch == 1797003754


@pytest.mark.parametrize("model", ["gpt-6-astra", "gpt-6.2-astra", "gpt-6.3-astra"])
def test_astra_planner_disables_discovery_tools_without_changing_review(tmp_path, model):
    spec = ProviderSpec("codex", "codex", model, "high")
    plan = ProviderRequest("Technical evidence", tmp_path, "planner", isolated_workspace=True, allow_subagents=True)
    argv, payload = build_command(spec, plan)
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    disabled = [argv[i + 1] for i, value in enumerate(argv) if value == "--disable"]
    assert {"shell_tool", "plugins", "remote_plugin", "multi_agent", "multi_agent_v2"} <= set(disabled)
    assert "mcp_servers={}" in argv and 'web_search="disabled"' in argv
    assert b"Technical evidence" in payload and b"return discuss and ask Neon" in payload
    review, _ = build_command(spec, ProviderRequest("Review", tmp_path, "reviewer", isolated_workspace=True))
    assert "shell_tool" not in review and "mcp_servers={}" not in review
    assert review[review.index("--sandbox") + 1] == "workspace-write"


def test_status_only_invocation_has_no_task_session_or_tool_grants(tmp_path):
    for provider in ("agy", "codex", "claude"):
        argv, payload = build_command(ProviderSpec(provider, provider), ProviderRequest("Explain snapshot", tmp_path, "status"))
        assert "--resume" not in argv and "--conversation" not in argv
        if provider == "agy":
            settings = json.loads(argv[argv.index("--settings") + 1])
            assert settings["permissions"]["allow"] == []
            assert "command(*)" in settings["permissions"]["deny"]
            assert "mcp(*)" in settings["permissions"]["deny"]
            assert settings["useG1Credits"] is False
        elif provider == "codex":
            assert "shell_tool" in argv and "mcp_servers={}" in argv
        else:
            assert argv[argv.index("--tools") + 1] == ""
            assert "--strict-mcp-config" in argv
            assert "--no-session-persistence" in argv


def test_review_evidence_paths_wire_add_dir_for_codex_and_claude(tmp_path):
    evidence = tmp_path / "evidence" / "context.json"
    evidence.parent.mkdir()
    evidence.write_text("{}")
    for provider in ("codex", "claude"):
        argv, _ = build_command(
            ProviderSpec(provider, provider),
            ProviderRequest("Review", tmp_path, "reviewer", isolated_workspace=True, review_evidence_paths=(evidence,)),
        )
        assert "--add-dir" in argv
        assert str(evidence.parent.resolve()) in argv


def test_claude_and_agy_account_quota_sets_provider_scope(tmp_path):
    for provider in ("claude", "agy"):
        receipt = _Receipt(ProviderSpec(provider, provider), ProviderRequest("Work", tmp_path, "implementer"))
        with pytest.raises(ProviderBlocked) as exc:
            receipt.finish(1, "5-hour usage limit reached")
        assert getattr(exc.value, "quota_scope", None) == "provider"


def test_codex_preflight_emits_windows_when_ordinary_usage_disallowed_and_marks_spend_control(monkeypatch):
    from ai_orchestrator.harness import model_catalogue, providers

    events = []
    async def disallowed(_executable):
        return {
            "ordinaryUsageAllowed": False,
            "rateLimits": {"limitId": "account", "primary": {"usedPercent": 100, "resetsAt": 1790000000}, "spendControlReached": True},
        }
    monkeypatch.setattr(model_catalogue, "read_codex_limits", disallowed)
    with pytest.raises(ProviderBlocked) as exc:
        asyncio.run(providers._codex_subscription_preflight(ProviderSpec("codex", "codex"), None, events.append))
    assert getattr(exc.value, "quota_scope", None) == "provider"
    assert any(event.get("type") == "subscription.quota" for event in events)


def test_idle_timeout_stops_stalled_provider_and_allows_active_stream(tmp_path):
    stalled_dir = tmp_path / "stalled"
    stalled_dir.mkdir()
    stalled = fake_cli(
        stalled_dir,
        """
import json, time
print(json.dumps({"event": "session", "conversation_id": "stalled-sess-1"}), flush=True)
time.sleep(10)
""",
    )
    with pytest.raises(ProviderError) as exc:
        asyncio.run(invoke(ProviderSpec("agy", str(stalled), timeout_seconds=10, idle_timeout_seconds=1), ProviderRequest("task", tmp_path, "reviewer")))
    assert "stream stalled" in str(exc.value)
    assert exc.value.session_id == "stalled-sess-1"

    active_dir = tmp_path / "active"
    active_dir.mkdir()
    events = result_events("agy", {"status": "complete"})
    active = fake_cli(
        active_dir,
        f"""
for step in range(4):
    time.sleep(0.4)
    print(json.dumps({{"event": "progress", "step": step}}), flush=True)
for event in {events!r}:
    print(json.dumps(event), flush=True)
""",
    )
    result = asyncio.run(invoke(ProviderSpec("agy", str(active), timeout_seconds=10, idle_timeout_seconds=1), ProviderRequest("task", tmp_path, "reviewer", schema=SCHEMA)))
    assert result.data == {"status": "complete"}


