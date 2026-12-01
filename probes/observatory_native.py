"""Exercise installed Codex against a disposable project and scripted loopback Responses endpoint."""
import argparse
from datetime import timedelta
from io import BytesIO
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import threading
import time
from uuid import uuid4
from unittest.mock import patch

from codex_discovery import response, sandbox_policy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from observatory.archive import Archive
from observatory.contracts import EVENT_TYPES, encode
from observatory.native import HOOK_EVENTS, NATIVE_LINE_LIMIT, consume_exec
from observatory.setup import instrument

HOOKS = ("SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse", "PostToolUse",
         "Stop", "SubagentStart", "SubagentStop", "PreModelRequest", "PostModelRequest")


def fixture_reply(tool=None):
    if tool:
        item = {"id": "fc_fixture", "type": "function_call", "status": "completed", "call_id": "call_fixture",
                "name": tool, "arguments": json.dumps({"command": "printf native-fixture", "cmd": "printf native-fixture"})}
    else:
        item = {"id": "msg_fixture", "type": "message", "status": "completed", "role": "assistant",
                "content": [{"type": "output_text", "text": "Observatory fixture complete", "annotations": []}]}
    result = {"id": "resp_fixture", "object": "response", "status": "completed", "output": [item],
              "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 20},
                        "output_tokens": 30, "output_tokens_details": {"reasoning_tokens": 5}, "total_tokens": 130}}
    events = [{"type": "response.created", "response": {"id": result["id"]}},
              {"type": "response.output_item.added", "output_index": 0, "item": item},
              {"type": "response.output_item.done", "output_index": 0, "item": item},
              {"type": "response.completed", "response": result}]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()


class FixtureProvider(BaseHTTPRequestHandler):
    calls = 0
    offer_tool = False
    offered = False

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(204 if self.path == "/health" else 404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        if self.path != "/v1/responses" or not 0 < length <= 2 * 1024 * 1024 or self.headers.get("Authorization"):
            self.send_error(400)
            return
        request = json.loads(self.rfile.read(length))
        FixtureProvider.calls += 1
        tools = {item.get("name") for item in request.get("tools", []) if isinstance(item, dict)}
        tool = next((name for name in ("shell_command", "exec_command", "shell") if name in tools), None)
        if not self.offer_tool or FixtureProvider.offered:
            tool = None
        FixtureProvider.offered |= bool(tool)
        payload = fixture_reply(tool)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def probes(binary, project, state, user, scratch, allowed_root, port):
    environment = {"PATH": "/usr/bin:/bin", "HOME": str(user), "CODEX_HOME": str(state),
                   "CODEX_SQLITE_HOME": str(state), "TMPDIR": str(scratch), "LANG": "en_US.UTF-8"}
    (state / "config.toml").write_text(
        'cli_auth_credentials_store = "ephemeral"\nmodel = "andes-observatory-fixture"\nmodel_provider = "fixture"\n'
        '[analytics]\nenabled = false\n[model_providers.fixture]\nname = "Observatory scripted fixture"\n'
        f'base_url = "http://127.0.0.1:{port}/v1"\nwire_api = "responses"\nrequires_openai_auth = false\n'
        'request_max_retries = 0\nstream_max_retries = 0\n')
    subprocess.run(["/usr/bin/git", "init", "--quiet", str(project)], check=True, timeout=5, env=environment)
    policy = sandbox_policy(allowed_root, binary, Path.home().resolve())
    policy += f'\n(allow network-outbound (remote ip "localhost:{port}"))'
    prefix = ["/usr/bin/sandbox-exec", "-p", policy]

    def run(command, timeout=20):
        return subprocess.run(prefix + command, cwd=project, env=environment, capture_output=True, timeout=timeout)

    public_file = Path(__file__).resolve()
    controls = {
        "sandbox_started": run(["/usr/bin/true"]).returncode == 0,
        "outside_read_denied": run(["/bin/cat", str(public_file)]).returncode != 0 if
        public_file.is_relative_to(Path.home().resolve()) else
        run(["/bin/ls", str(Path.home() / "Documents")]).returncode != 0,
        "loopback_provider_reachable": run(["/usr/bin/curl", "--silent", "--max-time", "2",
                                            f"http://127.0.0.1:{port}/health"]).returncode == 0,
        "other_loopback_denied": b"Operation not permitted" in run(
            ["/usr/bin/python3", "-c", f'import socket; socket.create_connection(("127.0.0.1", {port - 1}), 1)']
        ).stderr,
    }
    if not all(controls.values()):
        raise RuntimeError(f"fixture isolation failed: {controls}")

    observation = allowed_root / "observed.jsonl"
    script = allowed_root / "hook.py"
    script.write_text("""
import json, sys
event = json.load(sys.stdin)
fields = ('hook_event_name','source','reason','tool_name','session_id','turn_id','tool_use_id')
with open(sys.argv[1], 'a') as stream:
    json.dump({key: event[key] if key in ('hook_event_name','source','reason','tool_name') else True
               for key in fields if key in event}, stream)
    stream.write('\\n')
print('{}')
""")
    hook_dir = project / ".codex"
    hook_dir.mkdir()
    (hook_dir / "hooks.json").write_text(json.dumps({
        "hooks": {name: [{"hooks": [{"type": "command", "timeout": 2,
                                   "command": f"/usr/bin/python3 {script} {observation}"}]}] for name in HOOKS}
    }))
    skills = project / ".agents" / "skills" / "observatory-probe"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("---\nname: observatory-probe\ndescription: Synthetic observatory fixture.\n---\nFixture only.\n")

    last_stream = None

    def exec_run(flags):
        nonlocal last_stream
        before = time.monotonic()
        process = run([str(binary), "--no-daemon", "-a", "never", "exec", "--json", "--ephemeral",
                       *flags, "$observatory-probe record scripted fixture metadata"], timeout=18)
        last_stream = process.stdout
        rows = [json.loads(line) for line in process.stdout.splitlines() if line.startswith(b"{")]
        result = {"exit": process.returncode, "milliseconds": round((time.monotonic() - before) * 1000),
                  "types": [row.get("type") for row in rows],
                  "items": [row["item"].get("type") for row in rows if row.get("type") == "item.completed"],
                  "usage": next((row["usage"] for row in rows if row.get("type") == "turn.completed"), None),
                  "reported_hook_warning": b"hook" in process.stderr.lower()}
        if process.returncode and not rows:
            result["stderr_categories"] = [word for word in ("sandbox", "trust", "config", "error")
                                           if word.encode() in process.stderr.lower()]
        return result

    no_trust = exec_run([])
    assert not observation.exists(), "project hooks ran without project trust"
    project_trust = exec_run(["--trust"])
    assert not observation.exists(), "project hooks ran without exact hook trust"
    with subprocess.Popen(prefix + [str(binary), "--no-daemon", "app-server", "--stdio"], cwd=project,
                          env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        buffer = b""
        def rpc(identity, method, params):
            nonlocal buffer
            message = {"method": method, "params": params}
            if identity is not None:
                message["id"] = identity
            process.stdin.write((json.dumps(message) + "\n").encode())
            process.stdin.flush()
            if identity is not None:
                result, buffer = response(process, identity, buffer)
                return result

        try:
            app = rpc(1, "initialize", {"clientInfo": {"name": "observatory_probe", "version": "1.0.0",
                                                          "title": "Observatory probe"}})
            rpc(None, "initialized", {})
            discovered = rpc(2, "hooks/list", {"cwds": [str(project)]})
            native_skills = rpc(3, "skills/list", {"cwds": [str(project)], "forceReload": True})
            app_info = {"version": app["userAgent"].split()[0],
                        "hooks_payload_groups": sorted(discovered),
                        "hook_trust": {item["eventName"]: item["trustStatus"]
                                       for group in discovered["data"] for item in group["hooks"]
                                       if item["sourcePath"] == str(hook_dir / "hooks.json")},
                        "skill_discovered": any(item.get("name") == "observatory-probe"
                                                for group in native_skills["data"] for item in group["skills"])}
        finally:
            process.terminate()
            process.wait(timeout=5)

    FixtureProvider.offer_tool = True
    trusted = exec_run(["--dangerously-bypass-hook-trust"])
    hooks = [json.loads(line) for line in observation.read_text().splitlines()] if observation.exists() else []
    managed = Archive.init(allowed_root / "managed", "live")
    project_id = str(uuid4())
    managed.bind(project_id, project, "exec-json")
    grant = managed.grant(project_id, EVENT_TYPES, managed.now() + timedelta(minutes=10))
    managed.activate(project_id, grant["consent_ref"], institutional_pin="a" * 64)
    run_id = str(uuid4())
    exec_collected = consume_exec(managed, project_id, project, run_id, BytesIO(last_stream))
    exec_replay = consume_exec(managed, project_id, project, run_id, BytesIO(last_stream))
    assert exec_collected["admitted"] >= 7 and exec_replay["admitted"] == exec_replay["refused"] == 0
    (hook_dir / "hooks.json").unlink()
    native = Archive.init(allowed_root / "native", "live")
    native_project = str(uuid4())
    native.bind(native_project, project, "hooks")
    python_fixture = allowed_root / "fixture-python"
    shutil.copytree(sys.base_prefix, python_fixture, symlinks=True)
    site_packages = Path("lib", f"python{sys.version_info.major}.{sys.version_info.minor}", "site-packages")
    shutil.copytree(Path(sys.prefix) / site_packages, python_fixture / site_packages, dirs_exist_ok=True)
    executable = python_fixture / "bin" / "python3.12"
    with patch.object(sys, "executable", str(executable)):
        preview = instrument(native, native_project, "setup")
        instrument(native, native_project, "setup", preview["sha256"])
    grant = native.grant(native_project, list(HOOK_EVENTS.values()), native.now() + timedelta(minutes=10))
    native.activate(native_project, grant["consent_ref"], institutional_pin="b" * 64)
    FixtureProvider.offered = False
    collected_run = exec_run(["--dangerously-bypass-hook-trust"])
    rows = native.events([native_project])
    seen = sorted(record.event["event_type"] for record in rows)
    if not seen:
        check = prefix + [str(executable), "-I", "-c", (
            "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
            "from observatory.archive import Archive; from observatory.native import collect_hook; "
            "print(collect_hook(Archive(Path(sys.argv[2])), sys.argv[3], Path(sys.argv[4]), sys.stdin.buffer.read()))"
        ), str(Path(__file__).resolve().parents[1]), str(native.directory), native_project, str(project)]
        direct = subprocess.run(check, input=encode({"hook_event_name": "SessionStart", "source": "startup",
                                                    "session_id": "diagnostic", "cwd": str(project)}),
                                cwd=project, env=environment, capture_output=True, timeout=3)
        details = [line[:500] for line in direct.stderr.decode(errors="replace").splitlines()[-4:]]
        raise RuntimeError({"direct_exit": direct.returncode, "direct_output": direct.stdout.decode(errors="replace"),
                            "direct_diagnostics": details, "native": collected_run})
    assert collected_run["exit"] == 0, collected_run
    assert b"scripted fixture metadata" not in native.file.read_bytes()

    hook = next(iter(json.loads((hook_dir / "hooks.json").read_bytes())["hooks"].values()))[0]["hooks"][0]
    def replay(data):
        before = time.monotonic()
        result = subprocess.run(prefix + ["/bin/sh", "-c", hook["command"]], cwd=project, env=environment,
                                input=data, capture_output=True, timeout=3)
        assert result.returncode == 0 and result.stdout == b"{}\n" and not result.stderr
        return round((time.monotonic() - before) * 1000)
    normal = encode({"hook_event_name": "SessionStart", "source": "startup", "session_id": "dry-run-canary",
                     "cwd": str(project), "prompt": "discarded probe canary"})
    normal_ms = replay(normal)
    malformed_ms = replay(b"x" * (NATIVE_LINE_LIMIT + 10))
    with native.connection(write=True):
        contention_ms = replay(encode({"hook_event_name": "SessionStart", "source": "startup",
                                        "session_id": "blocked-fixture", "cwd": str(project)}))
    assert len(native.events([native_project])) == len(rows) + 1, (seen, normal_ms, malformed_ms, contention_ms)
    assert {"session_started", "session_ended", "turn_started", "tool_outcome"} <= set(seen), (seen, normal_ms, collected_run)
    uninstall = instrument(native, native_project, "uninstall")
    instrument(native, native_project, "uninstall", uninstall["sha256"])
    assert not (hook_dir / "hooks.json").exists()
    return {"isolation": controls, "project_untrusted": no_trust, "project_trusted_hook_unreviewed": project_trust,
            "reviewed_fixture_bypass": trusted, "app_server": app_info, "hooks": hooks,
            "collector": {"exec_json": exec_collected, "exec_retry": exec_replay,
                          "hook_lifecycle": seen, "startup_replay_ms": normal_ms,
                          "oversize_replay_ms": malformed_ms, "contention_replay_ms": contention_ms,
                          "native_turn_with_collector": collected_run, "reversal": True},
            "provider_calls": FixtureProvider.calls, "fixture_tool_offered": FixtureProvider.offered}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, default=Path(shutil.which("codex")))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="andes-observatory-probe-") as directory, \
            ThreadingHTTPServer(("127.0.0.1", 0), FixtureProvider) as server:
        root = Path(directory).resolve()
        project, state, user, scratch = [root / name for name in ("project", "state", "user", "scratch")]
        for path in (project, state, user, scratch):
            path.mkdir()
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            print(json.dumps(probes(args.codex.resolve(strict=True), project, state, user, scratch,
                                   root, server.server_address[1]), indent=2, sort_keys=True))
        finally:
            server.shutdown()
            worker.join(5)


if __name__ == "__main__":
    main()
