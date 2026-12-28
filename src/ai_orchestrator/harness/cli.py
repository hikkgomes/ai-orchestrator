"""Local administration for the shared harness daemon."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import time
import uuid
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import click
import httpx

from .service import (
    DEFAULT_PORT, ServiceError, default_data_dir, install_reverse_tunnel, install_service,
    private_directory, read_connection, start_installed_service, uninstall_service, write_connection,
)


@dataclass
class Options:
    data_dir: Path
    config_path: Path | None
    json_output: bool = False


class ApiClient:
    def __init__(self, data_dir: Path):
        self.url, self.token = read_connection(data_dir)
        self.timeout = 45

    def request(self, path: str, arguments: dict | None = None, *, method: str = "POST") -> dict:
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False, headers={"Authorization": "Bearer " + self.token}) as client:
                response = client.request(method, self.url + path, json=arguments if method != "GET" else None)
        except httpx.HTTPError as error:
            raise ServiceError("Cannot reach the harness daemon. Start it with 'orch install-service' or 'orch serve'.") from error
        try:
            result = response.json()
        except ValueError as error:
            raise ServiceError("The daemon returned an invalid response.") from error
        if not isinstance(result, dict):
            raise ServiceError("The daemon returned an invalid result.")
        if not response.is_success:
            raise ServiceError(str(result.get("error") or f"Daemon returned HTTP {response.status_code}."))
        return result

    def tool(self, name: str, **arguments) -> dict:
        return self.request("/api/tools/" + name, arguments)


def _client(options: Options) -> ApiClient:
    return ApiClient(options.data_dir)


def _print(value: dict | list) -> None:
    click.echo(json.dumps(value, ensure_ascii=False, indent=2))


def _project(client: ApiClient, selector: str | None) -> str:
    projects = client.tool("harness_list_projects")["projects"]
    if selector:
        absolute = str(Path(selector).expanduser().resolve())
        matches = [p for p in projects if selector in {p["id"], p["name"], p["path"]} or absolute == p["path"]]
    else:
        cwd = Path.cwd().resolve()
        matches = [p for p in projects if cwd == Path(p["path"]) or cwd.is_relative_to(Path(p["path"]))]
        if not matches and len(projects) == 1:
            matches = projects
    if not matches:
        raise ServiceError("Choose a registered project with --project NAME or ID. Use 'orch projects list' to see them.")
    if len(matches) > 1:
        raise ServiceError("That project name is ambiguous. Use its ID or absolute path from 'orch projects list'.")
    return matches[0]["id"]


def _open(options: Options) -> None:
    client = _client(options)
    client.request("/health", method="GET")
    # A fragment is not sent in HTTP requests or access logs. The panel exchanges
    # it for a private browser session and removes it immediately.
    url = client.url + "/#token=" + quote(client.token, safe="")
    if not webbrowser.open(url):
        raise ServiceError("The browser could not be opened. Start a browser and run 'orch open' again.")
    click.echo("Opened Relay.")


def _guard(function):
    from functools import wraps
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (ServiceError, OSError, ValueError, RuntimeError) as error:
            raise click.ClickException(str(error)) from error
    return guarded


@click.group(invoke_without_command=True, context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--data-dir", type=click.Path(path_type=Path), default=None, help="Persistent harness data directory.")
@click.option("--config", "config_path", type=click.Path(path_type=Path), default=None, help="Global harness TOML configuration.")
@click.option("--json", "json_output", is_flag=True, help="Print complete machine-readable results.")
@click.pass_context
@_guard
def main(context: click.Context, data_dir: Path | None, config_path: Path | None, json_output: bool) -> None:
    """Relay: one persistent workspace for your goals and coding agents."""
    context.obj = Options((data_dir or default_data_dir()).expanduser().resolve(), config_path.expanduser().resolve() if config_path else None, json_output)
    if context.invoked_subcommand is None:
        _open(context.obj)


@main.command("open")
@click.pass_obj
@_guard
def open_command(options: Options) -> None:
    """Open the Gemini workspace in a local browser."""
    _open(options)


@main.command("desktop-url", hidden=True)
@click.option("--start-service", "start_service", is_flag=True)
@click.pass_obj
@_guard
def desktop_url(options: Options, start_service: bool) -> None:
    """Private pipe handshake used by the native app. Contains a local credential."""
    if click.get_text_stream("stdout").isatty():
        raise ServiceError("This private app handshake must be read through a pipe.")
    def ready_client():
        candidate = _client(options)
        candidate.timeout = 2
        candidate.request("/health", method="GET")
        return candidate
    try:
        client = ready_client()
    except ServiceError:
        if not start_service:
            raise
        start_installed_service(options.data_dir)
        deadline = time.monotonic() + 15
        while True:
            try:
                client = ready_client()
                break
            except ServiceError:
                if time.monotonic() >= deadline:
                    raise ServiceError("Relay's background service has not become ready. Check its service logs.")
                time.sleep(0.25)
    click.echo(client.url + "/#token=" + quote(client.token, safe=""))


@main.command("install-app")
@click.option("--destination", type=click.Path(path_type=Path), default=None, help="Default: /Applications/Relay.app")
@click.pass_obj
@_guard
def install_app_command(options: Options, destination: Path | None) -> None:
    """Build and install the native Mac client for the Relay background service."""
    from .desktop import install_app
    path = install_app(destination or Path("/Applications/Relay.app"), options.data_dir, config_path=options.config_path)
    click.echo(f"Installed Relay app: {path}")


@main.command()
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", type=click.IntRange(1, 65535), default=DEFAULT_PORT, show_default=True)
@click.option("--public-url", default=None, help="HTTPS origin for the separately configured remote OAuth transport.")
@click.option("--data-dir", "serve_data_dir", type=click.Path(path_type=Path), default=None)
@click.option("--config", "serve_config", type=click.Path(path_type=Path), default=None)
@click.pass_obj
@_guard
def serve(options: Options, host: str, port: int, public_url: str | None, serve_data_dir: Path | None, serve_config: Path | None) -> None:
    """Run the persistent local HTTP and MCP controller."""
    import uvicorn
    from filelock import FileLock, Timeout
    import logging
    from .controller import Controller
    from .server import build_app
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    directory = private_directory(serve_data_dir or options.data_dir)
    config_path = (serve_config or options.config_path)
    lock = FileLock(directory / "service.lock")
    try:
        lock.acquire(timeout=0)
    except Timeout as error:
        raise ServiceError("The harness daemon is already running for this data directory.") from error
    try:
        controller = Controller(directory, config_path)
        kwargs = {"public_url": public_url} if public_url else {}
        app = build_app(controller, directory / "auth-token", **kwargs)
        write_connection(directory, host, port)
        uvicorn.run(app, host=host, port=port, log_level="info", access_log=False, proxy_headers=False, timeout_graceful_shutdown=5)
    finally:
        lock.release()


@main.command("install-service")
@click.option("--port", type=click.IntRange(1, 65535), default=DEFAULT_PORT, show_default=True)
@click.option("--public-url", default=None)
@click.pass_obj
@_guard
def install_command(options: Options, port: int, public_url: str | None) -> None:
    """Install and start this user's macOS LaunchAgent or Linux systemd service."""
    path = install_service(options.data_dir, config_path=options.config_path, port=port, public_url=public_url)
    click.echo(f"Installed Relay service: {path}\nWork and conversation state: {options.data_dir}")


@main.command("uninstall-service")
@_guard
def uninstall_command() -> None:
    """Remove Relay's background service while retaining all work and state."""
    uninstall_service()
    click.echo("Removed Relay service. Conversations, task worktrees and configuration were retained.")


@main.group()
def nodes() -> None:
    """Pair execution hosts through existing SSH connections. Logins stay on each host."""


@nodes.command("list")
@click.pass_obj
@_guard
def list_nodes(options: Options) -> None:
    from .remote_nodes import NodeRegistry
    _print({"nodes": NodeRegistry(options.data_dir).list()})


@nodes.command("add")
@click.argument("node_id")
@click.option("--name", required=True, help="Name displayed in the workspace.")
@click.option("--url", required=True, help="Peer loopback origin through an SSH forward.")
@click.option("--token-file", type=click.File("r"), default=None, help="Private peer credential file, or '-' for stdin. Omit to keep an existing credential.")
@click.option("--enabled/--disabled", default=True)
@click.pass_obj
@_guard
def add_node(options: Options, node_id: str, name: str, url: str, token_file, enabled: bool) -> None:
    from .remote_nodes import NodeRegistry
    token = token_file.read(4097).strip() if token_file is not None else None
    _print(NodeRegistry(options.data_dir).upsert(node_id, name, url, token=token, enabled=enabled))


@nodes.command("remove")
@click.argument("node_id")
@click.pass_obj
@_guard
def remove_node(options: Options, node_id: str) -> None:
    """Unpair this host. Its conversations, projects and credentials remain there."""
    from .remote_nodes import NodeRegistry
    _print({"id": node_id, "removed": NodeRegistry(options.data_dir).remove(node_id)})


@nodes.command("probe")
@click.argument("node_id")
@click.pass_obj
@_guard
def probe_node(options: Options, node_id: str) -> None:
    """Check the paired daemon without starting model work."""
    from .remote_nodes import NodeClient, NodeRegistry
    _print(asyncio.run(NodeClient(NodeRegistry(options.data_dir).get(node_id)).health()))


@nodes.command("install-tunnel")
@click.argument("ssh_host")
@click.option("--remote-port", type=click.IntRange(1, 65535), required=True, help="Remote loopback port forwarding to this Mac.")
@click.option("--local-port", type=click.IntRange(1, 65535), default=DEFAULT_PORT, show_default=True)
@click.option("--local-forward-port", type=click.IntRange(1, 65535), default=None, help="Optional local loopback port forwarding to the remote Relay daemon.")
@click.option("--remote-service-port", type=click.IntRange(1, 65535), default=DEFAULT_PORT, show_default=True)
@click.pass_obj
@_guard
def install_node_tunnel(options: Options, ssh_host: str, remote_port: int, local_port: int, local_forward_port: int | None, remote_service_port: int) -> None:
    """Maintain private Mac-to-server forwards using an existing SSH host alias."""
    path = install_reverse_tunnel(options.data_dir, ssh_host, remote_port=remote_port, local_port=local_port,
                                  local_forward_port=local_forward_port, remote_service_port=remote_service_port)
    click.echo(f"Installed Relay peer tunnel: {path}")


def _provider_diagnostic(provider: str, values: dict) -> dict:
    from .providers import ProviderError, ProviderSpec, _auth_preflight, provider_environment
    spec = ProviderSpec(provider, **values)
    env = provider_environment()
    executable = shutil.which(spec.executable, path=env.get("PATH"))
    result = {"executable": spec.executable, "resolved_executable": executable, "model": spec.model, "effort": spec.effort, "available": executable is not None, "version": None}
    if executable is None:
        result["authentication"] = {"status": "unavailable", "detail": "Configured executable was not found."}
        return result
    try:
        version = subprocess.run([executable, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10, env=env)
        match = re.search(r"(?<!\d)\d+\.\d+\.\d+(?:[-+][\w.]+)?", version.stdout + version.stderr)
        if version.returncode == 0 and match:
            result["version"] = match.group(0)
        else:
            result["version_error"] = "The client did not report a recognised version."
    except (OSError, subprocess.SubprocessError):
        result["version_error"] = "The client version check failed or timed out."
    if provider == "agy":
        result["authentication"] = {"status": "not_probed", "detail": "This client has no separate auth-status command; its next requested turn will verify the existing login."}
        return result
    try:
        asyncio.run(_auth_preflight(spec, Path.home(), env, None))
        result["authentication"] = {"status": "subscription", "method": "chatgpt" if provider == "codex" else "claude.ai"}
    except (ProviderError, OSError) as error:
        result["authentication"] = {"status": "blocked", "detail": str(error)}
    return result


@main.command()
@click.option("--json", "doctor_json", is_flag=True, help="Print complete machine-readable diagnostic results.")
@click.pass_obj
@_guard
def doctor(options: Options, doctor_json: bool) -> None:
    """Check configuration, installed clients, sign-ins and daemon health. No model calls."""
    from .config import ConfigError, load_config
    path = options.config_path or options.data_dir / "config.toml"
    report = {"configuration": {"path": str(path), "exists": path.exists()}, "providers": {}, "daemon": {}}
    try:
        config = load_config(path)
        report["configuration"]["valid"] = True
        report["roles"] = config["roles"]
        for provider, values in config["providers"].items():
            report["providers"][provider] = _provider_diagnostic(provider, values)
    except ConfigError as error:
        report["configuration"].update(valid=False, error=str(error))
    try:
        client = _client(options)
        report["daemon"] = {"status": "running", "url": client.url, "health": client.request("/health", method="GET")}
    except ServiceError as error:
        report["daemon"] = {"status": "unavailable", "detail": str(error)}
    if options.json_output or doctor_json:
        _print(report)
        return
    configuration = report["configuration"]
    click.echo(f"Configuration: {'valid' if configuration.get('valid') else 'invalid'} ({path})")
    if not configuration.get("valid"):
        click.echo(configuration["error"])
    for provider, result in report["providers"].items():
        authentication = result["authentication"]
        location = result["resolved_executable"] or result["executable"]
        click.echo(f"{provider}: {result['version'] or 'version unavailable'}; login {authentication['status']}; {location}")
        if authentication.get("detail"):
            click.echo("  " + authentication["detail"])
    click.echo("Daemon: " + report["daemon"]["status"])
    if report["daemon"].get("detail"):
        click.echo(report["daemon"]["detail"])


@main.command("mcp")
@click.pass_obj
@_guard
def mcp_command(options: Options) -> None:
    """Expose the running daemon as a stdio MCP server for Codex."""
    from .bridge import serve_stdio
    asyncio.run(serve_stdio(options.data_dir))


@main.group()
def projects() -> None:
    """Register and list repositories through the running controller."""


@projects.command("list")
@click.pass_obj
@_guard
def list_projects(options: Options) -> None:
    _print(_client(options).tool("harness_list_projects"))


@projects.command("add")
@click.argument("path", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--name", default=None)
@click.pass_obj
@_guard
def add_project(options: Options, path: Path, name: str | None) -> None:
    _print(_client(options).request("/api/projects/register", {"path": str(path.resolve()), "name": name}))


@main.command()
@click.option("--project", default=None, help="Project name, ID or registered checkout path.")
@click.option("--conversation", "conversation_id", default=None, help="Resume this exact harness conversation.")
@click.argument("message", required=False)
@click.pass_obj
@_guard
def chat(options: Options, project: str | None, conversation_id: str | None, message: str | None) -> None:
    """Talk to the coordinator. Work continues when you close the terminal."""
    client = _client(options)
    if conversation_id:
        conversation = client.tool("harness_conversation", conversation_id=conversation_id)
    else:
        conversation = client.tool("harness_create_conversation", project_id=_project(client, project))
        conversation_id = conversation["id"]
    if conversation["provider"] == "external":
        raise ServiceError("This conversation is driven by its external interface. Use the task commands here or choose a local coordinator conversation.")
    if not options.json_output:
        click.echo(f"Conversation: {conversation_id}")

    def send(text: str):
        queued = client.tool("harness_send_message", conversation_id=conversation_id, message=text, request_id=uuid.uuid4().hex)
        message_id = queued["message_id"]
        while True:
            state = client.tool("harness_conversation", conversation_id=conversation_id)
            user_message = next((item for item in state["messages"] if item["id"] == message_id), None)
            if user_message is None:
                raise ServiceError("The queued message could not be found in this conversation.")
            if user_message["status"] not in {"queued", "processing"}:
                if options.json_output:
                    _print(state)
                else:
                    for item in state["messages"]:
                        if item["id"] > message_id and item["role"] in {"assistant", "system"}:
                            click.echo(item["content"])
                    if user_message["status"] in {"blocked", "interrupted", "waiting_for_quota"}:
                        click.echo(f"Message {user_message['status']}; the conversation was preserved.", err=True)
                return
            time.sleep(0.5)

    if message:
        send(message)
        return
    click.echo("Enter a message. Use /exit to leave; background work will continue.")
    while True:
        try:
            text = click.prompt("You", prompt_suffix=": ")
        except (click.Abort, EOFError):
            return
        if text.strip() in {"/exit", "/quit"}:
            return
        if text.strip():
            send(text)


@main.command("run")
@click.argument("goal")
@click.option("--project", default=None)
@click.option("--plan", type=click.Path(exists=True, dir_okay=False, path_type=Path), default=None, help="JSON increments list, or an object containing units.")
@click.option("--request-id", default=None, help="Reuse only to retry the same submission.")
@click.pass_obj
@_guard
def run_command(options: Options, goal: str, project: str | None, plan: Path | None, request_id: str | None) -> None:
    """Start authorised work and return its durable task ID."""
    client = _client(options)
    units = None
    if plan:
        payload = json.loads(plan.read_text())
        units = payload.get("units") if isinstance(payload, dict) else payload
        if not isinstance(units, list) or not units:
            raise ServiceError("The plan must be a non-empty increments list or an object containing units.")
    _print(client.tool("harness_start_task", project_id=_project(client, project), goal=goal, units=units, request_id=request_id or uuid.uuid4().hex))


@main.command()
@click.pass_obj
@_guard
def status(options: Options) -> None:
    """Show projects, current conversations and durable task states."""
    _print(_client(options).tool("harness_open_workspace"))


@main.command("task")
@click.argument("task_id")
@click.pass_obj
@_guard
def task_command(options: Options, task_id: str) -> None:
    """Read one task's exact provider, validation and commit evidence."""
    _print(_client(options).tool("harness_task", task_id=task_id))


@main.command()
@click.option("--after", type=click.IntRange(min=0), default=0)
@click.option("--task", "task_id", default=None)
@click.option("--conversation", "conversation_id", default=None)
@click.pass_obj
@_guard
def events(options: Options, after: int, task_id: str | None, conversation_id: str | None) -> None:
    """Read persisted events after a cursor without starting any work."""
    _print(_client(options).tool("harness_events", after=after, task_id=task_id, conversation_id=conversation_id))


@main.command()
@click.argument("task_id")
@click.argument("message")
@click.option("--request-id", default=None)
@click.pass_obj
@_guard
def steer(options: Options, task_id: str, message: str, request_id: str | None) -> None:
    """Add instructions to an existing task without discarding its goal."""
    _print(_client(options).tool("harness_steer_task", task_id=task_id, message=message, request_id=request_id or uuid.uuid4().hex))


def _task_action(name: str, tool: str, help: str):
    @main.command(name, help=help)
    @click.argument("task_id")
    @click.pass_obj
    @_guard
    def action(options: Options, task_id: str):
        _print(_client(options).tool(tool, task_id=task_id))
    return action


_task_action("cancel", "harness_cancel_task", "Stop a task's workers and preserve recoverable changes.")
_task_action("resume", "harness_resume_task", "Resume a preserved blocked or interrupted task.")
_task_action("integrate", "harness_integrate_task", "Apply reviewed commits to the original clean, unchanged branch without squashing or pushing.")


if __name__ == "__main__":
    main()
