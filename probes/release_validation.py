"""Verify discovery and explicit request assembly in an ANDES-installed project."""
import sys

sys.dont_write_bytecode = True

import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile

from codex_discovery import response, sandbox_policy
from core_loading import capture_provider, strings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import install_state as state
import package_core as package
import preflight


def require(condition, message):
    if not condition:
        raise ValueError(message)


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def installed_files(resolution, catalog):
    canonical = {x["path"]: x for x in catalog["components"]}
    files = {}
    skills = {}
    for entry in resolution["components"]:
        source = entry["path"]
        if entry["kind"] == "skill":
            metadata = canonical[source]
            name = metadata["invocation"]
            relative = f".agents/skills/{name}/SKILL.md"
            skills[name] = {**entry, "destination": relative, "description": metadata["description"]}
            files[relative] = entry["sha256"]
        else:
            files[f".andes/content/{source}"] = entry["sha256"]
    reference = next(record for record in resolution["resources"] if record["path"] == package.REFERENCE)
    files[".agents/" + package.REFERENCE] = reference["sha256"]
    require(set(skills) == set(package.FOUR), "Expected all four canonical ANDES skills.")
    return files, skills


def verify_installed(project, artifact, resolution, catalog, original):
    expected, skills = installed_files(resolution, catalog)
    with preflight.root_directory(project, "project") as root:
        info = os.fstat(root)
        receipt = state.load_receipt(root, [info.st_dev, info.st_ino])
        require(receipt is not None, "A valid production installer receipt is required.")
        active = receipt["active"]
        require(all(active[key] == resolution[key] for key in ("release", "manifest_sha256", "source", "profiles")),
                "Production receipt generation differs from approved candidate.")
        require({key: record["sha256"] for key, record in active["files"].items()} == expected,
                "Production receipt inventory differs from the resolved candidate.")
        for path, digest in expected.items():
            file = state.read_file(root, path)
            require(file is not None and package.sha(file.raw) == digest, f"Installed digest differs: {path}")
        suffix = state.original_from_live(root, receipt["original"], receipt)
        if original is not None:
            require(suffix is not None and suffix.raw == original, "Installed project guidance differs.")
        consistent = state.managed_instructions(active, suffix)
        require(consistent == state.read_file(root, state.AGENTS), "Installed instruction chain differs.")
        prior = receipt["prior"]
        recorded = {"active": active["manifest_sha256"],
                    "prior": prior["manifest_sha256"] if prior else None,
                    "schema_version": receipt["schema_version"], "installed_files": expected}
    bodies = {name: (artifact / entry["path"]).read_text(encoding="utf-8").partition("\n---\n")[2].strip()
              for name, entry in skills.items()}
    require(all(bodies.values()), "Expected all four canonical skill bodies.")
    context = {
        "constitution": (artifact / "CONSTITUTION.md").read_text(encoding="utf-8").strip(),
        "router": (artifact / "skills/ROUTING.md").read_text(encoding="utf-8").strip(),
        "project_guidance": suffix.raw.decode().strip() if suffix else "",
        "reference": (artifact / package.REFERENCE).read_text(encoding="utf-8").strip(),
    }
    return skills, bodies, context, recorded


def controls(prefix, environment, denied_read, outside, project, home, port):
    def run(command):
        return subprocess.run(prefix + command, env=environment, capture_output=True, timeout=8)

    def denied(result):
        return result.returncode != 0 and b"Operation not permitted" in result.stderr

    require(run(["/usr/bin/true"]).returncode == 0, "Native isolation could not launch.")
    checks = {"real_home_read_denied": denied(run(["/bin/cat", str(denied_read)]))}
    for label, path in (("outside", outside), ("project", project), ("installer_home", home)):
        sentinel = (path / ".andes-native-must-not-write")
        require(not sentinel.exists(), "Isolation control target is occupied.")
        checks[label + "_write_denied"] = denied(run([
            "/bin/sh", "-c", 'echo probe > "$1"', "probe", str(sentinel),
        ])) and not sentinel.exists()
    checks["network_bind_denied"] = denied(run([
        "/usr/bin/python3", "-c", 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0))',
    ]))
    denied_port = port - 1 if port and port > 1 else 1 if not port else 2
    checks["other_port_denied"] = denied(run([
        "/usr/bin/python3", "-c", 'import socket,sys; socket.create_connection(("127.0.0.1",int(sys.argv[1])),timeout=1)',
        str(denied_port),
    ]))
    if port:
        checks["capture_endpoint_reachable"] = run([
            "/usr/bin/curl", "--silent", "--fail", "--max-time", "2", "--noproxy", "*",
            f"http://127.0.0.1:{port}/health",
        ]).returncode == 0
    require(all(checks.values()), "Native isolation controls failed: " + repr(checks))
    return checks


def native_rpc(project, home, binary, denied_read, *, skills, bodies, context, unrelated, turns):
    protected = Path.home().resolve()
    require(denied_read.is_relative_to(protected) and denied_read.is_file(),
            "Use a known public file inside the real home for the denied-read control.")
    temporary = Path(tempfile.gettempdir()).resolve()
    require(all(path != temporary and path.is_relative_to(temporary) and not path.is_relative_to(protected)
                for path in (project, home)),
            "Use disposable project and home under the system temporary directory.")
    require((platform.system(), platform.machine()) == ("Darwin", "arm64"), "Native verification requires macOS ARM64.")
    with tempfile.TemporaryDirectory(prefix="andes-installed-probe-") as directory, (
        capture_provider() if turns else nullcontext((None, None))
    ) as (port, capture):
        outer = Path(directory).resolve()
        scratch = outer / "scratch"
        scratch.mkdir()
        config = 'cli_auth_credentials_store = "ephemeral"\n[analytics]\nenabled = false\n'
        if turns:
            config = (
                'model = "andes-offline-fixture"\nmodel_provider = "fixture"\n' + config
                + '[model_providers.fixture]\nname = "Offline capture only"\n'
                + f'base_url = "http://127.0.0.1:{port}/v1"\n'
                + 'wire_api = "responses"\nrequires_openai_auth = false\n'
                + 'request_max_retries = 0\nstream_max_retries = 0\n'
            )
        (scratch / "config.toml").write_text(config, encoding="utf-8")
        environment = {"PATH": "/usr/bin:/bin", "HOME": str(home), "CODEX_HOME": str(scratch),
                       "CODEX_SQLITE_HOME": str(scratch), "TMPDIR": str(scratch), "LANG": "en_US.UTF-8"}
        policy = sandbox_policy(scratch, binary, protected)
        if turns:
            policy += f'\n(allow network-outbound (remote ip "localhost:{port}"))'
        prefix = ["/usr/bin/sandbox-exec", "-p", policy]
        checks = controls(prefix, environment, denied_read, outer, project, home, port)
        with tempfile.TemporaryFile(dir=scratch) as errors, subprocess.Popen(
            prefix + [str(binary), "--no-daemon", "app-server", "--strict-config"], cwd=project, env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
        ) as process:
            buffer = b""
            request = 0

            def rpc(method, params, *, notification=False):
                nonlocal request, buffer
                data = {"method": method, "params": params}
                if not notification:
                    request += 1
                    data["id"] = request
                process.stdin.write(package.encoded(data))
                process.stdin.flush()
                if notification:
                    return None
                result, buffer = response(process, request, buffer)
                return result

            try:
                initialized = rpc("initialize", {"clientInfo": {"name": "andes_installed_release", "version": "0.1.0"}})
                user_agent = initialized.get("userAgent", "")
                require(user_agent.split(" ", 1)[0].rsplit("/", 1)[-1] == "0.172.0", "Native app-server version differs from the supported runtime.")
                rpc("initialized", {}, notification=True)
                listed = rpc("skills/list", {"cwds": [str(project)], "forceReload": True})
                groups = listed.get("data", [])
                require(len(groups) == 1 and not groups[0].get("errors"), "Native skills/list reported an error.")
                entries = groups[0]["skills"]
                found = [x["name"] for x in entries if x["name"].startswith("andes-")]
                require(sorted(found) == sorted(skills), "Missing, duplicate, or unexpected ANDES skills.")
                native = {}
                for name, path in unrelated.items():
                    matches = [Path(x["path"]) for x in entries if x["name"] == name]
                    require(matches == [path], f"Unrelated skill is missing or ambiguous: {name}")
                for name, expected in sorted(skills.items()):
                    entry = next(x for x in entries if x["name"] == name)
                    path = project / expected["destination"]
                    require(Path(entry["path"]) == path and entry["description"] == expected["description"]
                            and file_sha(path) == expected["sha256"], f"Native discovery mismatch for {name}.")
                    native[name] = {key: expected[key] for key in ("description", "destination", "sha256")}
                receipts = {}
                for name in sorted(skills) if turns else [None]:
                    thread = rpc("thread/start", {"cwd": str(project), "approvalPolicy": "never", "sandbox": "read-only"})
                    require(thread.get("instructionSources") == [str(project / "AGENTS.md")],
                            "Native instruction sources differ from the installed project chain.")
                    if name is None:
                        continue
                    rpc("turn/start", {"threadId": thread["thread"]["id"], "input": [
                        {"type": "text", "text": f"${name} Inspect the bounded synthetic fixture."},
                        {"type": "skill", "name": name, "path": str(project / skills[name]["destination"])},
                    ]})
                    payload, auth = capture.get(timeout=20)
                    require(not auth, "An unexpected authorization header reached the loopback endpoint.")
                    text = "\n".join(strings(payload)).replace("\r\n", "\n")
                    present = {skill: body in text for skill, body in bodies.items()}
                    policy = {key: value.replace("\r\n", "\n") in text for key, value in context.items()
                              if key != "reference" and value}
                    require(present == {skill: skill == name for skill in bodies} and all(policy.values()),
                            f"Native explicit input assembly differs for {name}.")
                    receipts[name] = {"full_bodies": present, "policy": policy,
                                      "orientation_reference_present": context["reference"] in text}
                return {"runtime": user_agent, "controls": checks, "skills": native, "unrelated": sorted(unrelated),
                        "instruction_source": "AGENTS.md", "explicit_loading": receipts,
                        "external_provider_calls": 0, "inference": "not_run"}
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def probe(project, home, binary, denied_read, artifact, release, pin, *, turns=True, original=None, unrelated=None):
    project, home, binary, denied_read, artifact = (
        path.resolve(strict=True) for path in (project, home, binary, denied_read, artifact)
    )
    resolution, catalog = package.resolve(artifact, release, pin)
    skills, bodies, context, receipt = verify_installed(project, artifact, resolution, catalog, original)
    result = native_rpc(project, home, binary, denied_read, skills=skills, bodies=bodies, context=context,
                        unrelated=unrelated or {}, turns=turns)
    return {**result, "receipt": receipt, "codex_binary_sha256": file_sha(binary)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project", "home", "codex", "denied-read-file", "artifact"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--discovery-only", action="store_true")
    args = parser.parse_args()
    result = probe(args.project, args.home, args.codex, args.denied_read_file, args.artifact,
                   package.RELEASE, args.manifest_sha256, turns=not args.discovery_only)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
