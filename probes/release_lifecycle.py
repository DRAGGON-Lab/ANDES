"""Exercise the production installer and native Codex in disposable release fixtures."""
import sys

sys.dont_write_bytecode = True

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile

from release_validation import ROOT, file_sha, native_rpc, package, probe, require, state

GUIDANCE = b"# Local project guidance\r\n\r\nRun the standard-library tests to verify this fixture.\r\n"
COMPANION = "andes.lifecycle-fixture@0.0.0"
FIXTURE_SOURCE = "tests/fixtures/release-validation/upgrade-skill.md"
VERIFY = "skills/andes-verify/SKILL.md"
FAULT = """
import os, signal, sys
sys.path.insert(0, sys.argv.pop(1))
import manage_release
wanted = sys.argv.pop(1)

def checkpoint(point):
    if point == wanted:
        os.kill(os.getpid(), signal.SIGKILL)

manage_release.checkpoint = checkpoint
sys.exit(manage_release.main())
"""


def snapshot(*roots):
    records = {}
    for root in roots:
        for path in [root, *sorted(root.rglob("*"))]:
            info = path.lstat()
            require(not path.is_symlink(), "Unexpected symlink in protected fixture.")
            records[path] = (stat.S_IMODE(info.st_mode), info.st_gid, file_sha(path) if path.is_file() else None)
    return records


def skill(root, name):
    path = root / ".agents" / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: Synthetic unrelated skill marker\n---\n\nFixture only.\n")
    return path


def make_fixture(root):
    project, home = root / "project", root / "home"
    project.mkdir()
    (home / ".codex").mkdir(parents=True)
    subprocess.run(["/usr/bin/git", "init", "--quiet", str(project)], check=True, capture_output=True, timeout=10,
                   env={"PATH": "/usr/bin:/bin", "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"})
    original = project / "AGENTS.md"
    original.write_bytes(GUIDANCE)
    original.chmod(0o640)
    group = min(set(os.getgroups()) - {os.getegid()}, default=os.getegid())
    if original.stat().st_gid != group:
        os.chown(original, -1, group)
    (project / "notes.txt").write_text("Unrelated project sentinel.\n")
    (home / ".codex/auth.json").write_text('{"synthetic": true}\n')
    (home / ".codex/history.jsonl").write_text('{"fixture": "synthetic state sentinel"}\n')
    extra = {"fixture-local": skill(project, "fixture-local"), "fixture-personal": skill(home, "fixture-personal")}
    return project, home, extra


def companion(root, source_commit, tooling_revision):
    blobs = package.source_files(tooling_revision)
    require(blobs == package.source_files(source_commit), "Tooling changed the canonical core bytes.")
    replacement = package.tracked_blobs(tooling_revision, (FIXTURE_SOURCE,))[FIXTURE_SOURCE]
    require(replacement.startswith(blobs[VERIFY]) and replacement != blobs[VERIFY],
            "The test-only generation must preserve original metadata and change the verification body.")
    blobs[VERIFY] = replacement
    artifact = root / "test-only-upgrade"
    result = package.write_artifact(artifact, root / "test-only.sha256", tooling_revision, blobs, release=COMPANION,
                                    test_fixture={"base": source_commit, "replacement": FIXTURE_SOURCE})
    return (artifact, COMPANION, result["manifest_sha256"]), result


@contextmanager
def unavailable_artifacts(root, sources):
    quarantine = root / "offline"
    quarantine.mkdir()
    moved = []
    try:
        for path, _, _ in sources:
            dest = quarantine / path.name
            path.rename(dest)
            moved.append((path, dest))
        require(all(not path.exists() for path, _ in moved), "An offline artifact remained visible at its input path.")
        yield
    finally:
        for source, dest in reversed(moved):
            dest.rename(source)
        quarantine.rmdir()


def exercise(root, binary, denied_read, source_commit, tooling_revision):
    project, home, unrelated = make_fixture(root)
    original = project / "AGENTS.md"
    original_meta = snapshot(original)
    protected_paths = (home, project / ".git", project / "notes.txt", unrelated["fixture-local"].parent)
    protected = snapshot(*protected_paths)
    release_path = root / "core"
    inventory = package.write_artifact(release_path, root / "core.sha256", source_commit,
                                       package.source_files(source_commit))
    source = release_path, package.RELEASE, inventory["manifest_sha256"]
    upgrade, test_generation = companion(root, source_commit, tooling_revision)
    review_path = root / "review.json"
    events = {}
    plans = {}
    host = ["--project", str(project), "--home", str(home), "--codex-home", str(home / ".codex"),
            "--codex-bin", str(binary)]

    def run(command, expected=0):
        result = subprocess.run(command, cwd=root, capture_output=True, timeout=25)
        require(snapshot(*protected_paths) == protected, "Protected fixture metadata changed.")
        require(result.returncode == expected, f"Unexpected subprocess status {result.returncode}: "
                + result.stdout.decode(errors="replace")[:1600] + result.stderr.decode(errors="replace")[:600])
        return json.loads(result.stdout) if result.stdout else None

    def managed(mode, action, target=None, *, expected=0, approved=None, reviewed=False, fault=None, codex=None):
        cmd = [sys.executable, "-B", str(ROOT / "scripts/manage_release.py")]
        if fault:
            cmd = [sys.executable, "-B", "-c", FAULT, str(ROOT / "scripts"), fault]
        flags = host.copy() if action in ("install", "upgrade", "rollback") else host[:2]
        if codex:
            flags[-1] = str(codex)
        if target:
            artifact, release, pin = target
            flags += ["--artifact", str(artifact), "--release", release, "--manifest-sha256", pin]
        if reviewed:
            flags += ["--instructions-review", str(review_path)]
        if approved:
            flags += ["--approve-plan-sha256", approved]
        return run([*cmd, mode, action, *flags], expected)

    def review(action, target):
        blocked = managed("preview", action, target, expected=1)
        require(blocked["findings"][0]["code"] == "instruction_review_required", "Expected bound instruction review.")
        review_path.write_bytes(package.encoded({"schema_version": "1.0.0", "manifest_sha256": target[2],
                                                 **blocked["instructions"], "confirmed": True,
                                                 "decision": "compatible", "findings": []}))

    def preview(action, target=None, reviewed=False):
        result = managed("preview", action, target, reviewed=reviewed)
        require(result["status"] == "ready" and result["schema_version"] == "2.0.0", "Installer plan not ready.")
        require(package.sha(package.encoded(result["plan"])) == result["plan_sha256"], "Installer plan digest differs.")
        require(result["plan"]["project"] == str(project), "Installer plan targets an unexpected project.")
        return result

    def apply(label, action, target=None, *, reviewed=False, fault=None):
        plan = preview(action, target, reviewed=reviewed)
        plans[label] = plan["plan_sha256"]
        return managed("apply", action, target, approved=plan["plan_sha256"], reviewed=reviewed,
                       expected=-signal.SIGKILL if fault else 0, fault=fault)

    def refuse(label, mode, action, target=None, **options):
        before = snapshot(project, home)
        result = managed(mode, action, target, expected=1, **options)
        require(result["status"] == "blocked" and result["plan"] is None
                and snapshot(project, home) == before, "A refusal changed the fixture.")
        events[label] = result["findings"][0]["code"]
        return events[label]

    def discover(label, target, prior=None, *, turns=False):
        result = probe(project, home, binary, denied_read, *target, turns=turns,
                       original=GUIDANCE, unrelated=unrelated)
        require(result["receipt"]["prior"] == prior, "Retained generation differs.")
        require(snapshot(*protected_paths) == protected, "Native Codex changed the protected fixture.")
        events[label] = result
        return result

    preflight = [sys.executable, "-B", str(ROOT / "scripts/preflight.py")]
    doctor = run([*preflight, "doctor", *host], expected=1)
    require(doctor["findings"][0]["code"] == "instruction_review_required",
            "Doctor did not request a pinned instruction review.")
    dry = [*preflight, "install", "--dry-run", str(source[0]), "--release", source[1],
           "--manifest-sha256", source[2], *host]
    dry_review = run(dry, expected=1)
    require(dry_review["findings"][0]["code"] == "instruction_review_required",
            "Dry-run did not request a pinned instruction review.")
    review("install", source)
    request = json.loads(review_path.read_bytes())
    require(all(request[key] == val for key, val in dry_review["instructions"].items()),
            "Read-only and managed plans disagree on review binding.")
    require(run([*dry, "--instructions-review", str(review_path)])["status"] == "ready",
            "Reviewed dry-run failed.")
    events["doctor"] = "instruction_review_required"
    events["reviewed_dry_run"] = "pass"

    collision = skill(project, "andes-verify")
    require(refuse("unowned_destination", "preview", "install", source, reviewed=True) == "destination_conflict",
            "Occupied unowned destination did not fail safely.")
    collision.unlink()
    collision.parent.rmdir()
    (home / ".codex/config.toml").write_text("# unsupported fixture config\n")
    protected = snapshot(*protected_paths)
    require(refuse("unsupported_configuration", "preview", "install", source, reviewed=True) == "unknown_configuration",
            "Unsupported configuration did not fail safely.")
    (home / ".codex/config.toml").unlink()
    protected = snapshot(*protected_paths)
    unsupported = root / "version-stub"
    unsupported.write_text("#!/bin/sh\nprintf 'codex-cli 0.0.0\\n'\n")
    unsupported.chmod(0o700)
    require(refuse("unsupported_version", "preview", "install", source, codex=unsupported) == "host_unsupported",
            "Unsupported version did not fail safely.")
    plan = preview("install", source, reviewed=True)
    # Reuse a plan from a distinct physical target, with identical reviewed bytes.
    original_project = project
    other = root / "other-project"
    other.mkdir()
    (other / ".git").mkdir()
    (other / "AGENTS.md").write_bytes(GUIDANCE)
    project = other
    host[1] = str(other)
    require(refuse("stale_approval", "apply", "install", source, reviewed=True,
                approved=plan["plan_sha256"]) == "approval_stale", "A different project accepted the approval.")
    project = original_project
    host[1] = str(project)

    apply("install", "install", source, reviewed=True)
    discover("fresh_install", source, turns=True)
    installed = snapshot(project)
    repeat = apply("repeat_install", "install", source)
    require(not repeat["plan"]["operations"] and snapshot(project) == installed, "Repeat install was not a no-op.")
    events["repeat_install"] = "pass"
    managed_skill = project / ".agents" / VERIFY
    raw = managed_skill.read_bytes()
    managed_skill.write_bytes(raw + b"\nLocal drift\n")
    require(refuse("managed_file_drift", "preview", "uninstall") == "file_drift", "File drift was not refused.")
    managed_skill.write_bytes(raw)
    managed_skill.parent.chmod(0o750)
    require(refuse("owned_directory_drift", "preview", "uninstall") == "file_drift", "Directory drift was not refused.")
    managed_skill.parent.chmod(0o755)

    review("upgrade", upgrade)
    apply("upgrade", "upgrade", upgrade, reviewed=True)
    discover("upgrade", upgrade, source[2])
    with unavailable_artifacts(root, (source, upgrade)):
        apply("offline_rollback", "rollback")
    discover("offline_rollback", source)
    for label, fault, committed in (("precommit", "file-replaced", False), ("postcommit", "after-commit", True)):
        apply(label + "_interrupt", "upgrade", upgrade, reviewed=True, fault=fault)
        require(refuse(label + "_pending", "preview", "upgrade", upgrade) == "recovery_required",
                "An interrupted transaction did not require recovery.")
        apply(label + "_recover", "recover")
        require(not (project / state.JOURNAL).exists(), "Recovery left an active journal.")
        discover(label + "_recovery", upgrade if committed else source, source[2] if committed else None)

    with unavailable_artifacts(root, (source, upgrade)):
        apply("rollback_after_recovery", "rollback")
    discover("rollback_after_recovery", source)
    apply("uninstall", "uninstall")
    require(snapshot(original) == original_meta and original.read_bytes() == GUIDANCE, "Original instructions changed.")
    require(not (project / ".andes").exists(), "Managed receipt directory remains after uninstall.")
    events["uninstall"] = native_rpc(project, home, binary, denied_read, skills={}, bodies={}, context={},
                                     unrelated=unrelated, turns=False)
    require(snapshot(*protected_paths) == protected, "Uninstall changed protected fixture metadata.")
    mode, gid, digest = original_meta[original]
    return {"candidate": inventory, "test_only_generation": test_generation, "plan_sha256": plans,
            "original_agents": {"mode": oct(mode), "gid": gid, "sha256": digest},
            "protected_inventory_sha256": package.sha(package.encoded([
                [path.relative_to(root).as_posix(), *entry] for path, entry in sorted(protected.items())
            ])),
            "protected_inventory_preserved": True, "original_agents_restored": True, "events": events}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True)
    parser.add_argument("--denied-read-file", type=Path, required=True)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--tooling-revision", required=True)
    parser.add_argument("--fixture-approved", action="store_true",
                        help="operator confirmed exact fixture guidance and authorized disposable write plans")
    args = parser.parse_args()
    if not args.fixture_approved:
        parser.error("Explicit operator approval of the disposable fixture is required.")
    with tempfile.TemporaryDirectory(prefix="andes-release-lifecycle-") as path:
        result = exercise(Path(path).resolve(), args.codex.resolve(strict=True), args.denied_read_file.resolve(strict=True),
                          args.source_commit, args.tooling_revision)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
