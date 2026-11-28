import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

from test_preflight import FIXTURE, PIN, ROOT, sha, snapshot

STATE = ".andes/install-state.json"
JOURNAL = ".andes-transaction"
SKILL = ".agents/skills/test-verify/SKILL.md"


class ManagedInstallTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.project = self.root / "project"
        self.home = self.root / "home"
        self.codex_home = self.home / ".codex"
        self.artifact = self.root / "artifact"
        self.codex_bin = self.root / "synthetic-codex"
        self.review = self.root / "review.json"
        self.codex_bin.write_text("synthetic binary sentinel")
        (self.project / ".git").mkdir(parents=True)
        self.codex_home.mkdir(parents=True)
        (self.codex_home / "auth.json").write_text("synthetic credentials sentinel")
        (self.project / "notes.md").write_text("unrelated project file")
        unrelated = self.project / ".agents/skills/local"
        unrelated.mkdir(parents=True)
        (unrelated / "SKILL.md").write_text("---\nname: local-skill\ndescription: Local synthetic skill\n---\n")
        shutil.copytree(FIXTURE / "artifact", self.artifact)
        self.protected = (snapshot(self.home), snapshot(unrelated), (self.project / "notes.md").read_bytes())

    def run_command(self, mode, action, *extra, source=None, expected=0, fault=None, version="0.172.0",
                    guard_resolver=False):
        flags = [mode, action, "--project", str(self.project)]
        if action in ("install", "upgrade", "rollback"):
            flags += ["--home", str(self.home), "--codex-home", str(self.codex_home),
                      "--codex-bin", str(self.codex_bin)]
        if action in ("install", "upgrade"):
            directory, release, pin = source or (self.artifact, "andes@0.0.0", PIN)
            flags += ["--artifact", str(directory), "--release", release, "--manifest-sha256", pin]
        command = [
            sys.executable, "-B", "-c",
            "import os, signal, sys; from unittest.mock import patch; "
            "sys.path.insert(0, sys.argv.pop(1)); import manage_release as cli; "
            "version = sys.argv.pop(1); fault = sys.argv.pop(1); guard = sys.argv.pop(1); "
            "host = {'platform':'darwin','architecture':'arm64','codex_version':version}; "
            "p = patch.object(cli.preflight, 'detect_host', return_value=host); p.start(); "
            "q = patch.object(cli, 'local_host', return_value={'platform':'darwin','architecture':'arm64'}); q.start()\n"
            "if guard == 'yes':\n"
            "    patch.object(cli.preflight, 'resolve_artifact', "
            "side_effect=AssertionError('resolver must not read an unsafe root')).start()\n"
            "cli.checkpoint = lambda point: os.kill(os.getpid(), signal.SIGKILL) if point == fault else None; "
            "sys.exit(cli.main())",
            str(ROOT / "scripts"), version, fault or "", "yes" if guard_resolver else "", *flags, *extra,
        ]
        before = snapshot(self.root)
        result = subprocess.run(command, cwd=self.root, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))
        if mode == "preview" or expected == 1:
            self.assertEqual(before, snapshot(self.root))
        self.assertEqual({path: details for path, details in snapshot(self.root).items()
                          if path.parts and path.parts[0] != self.project.name},
                         {path: details for path, details in before.items()
                          if path.parts and path.parts[0] != self.project.name})
        self.assertEqual((snapshot(self.home), snapshot(self.project / ".agents/skills/local"),
                          (self.project / "notes.md").read_bytes()), self.protected)
        if fault:
            return None
        self.assertEqual(result.stderr, b"")
        data = json.loads(result.stdout)
        self.assertEqual(data["status"], "ready" if expected == 0 else "blocked")
        if expected:
            self.assertIsNone(data["plan"])
        return data

    def apply(self, action, *extra, source=None, fault=None):
        preview = self.run_command("preview", action, *extra, source=source)
        return self.run_command("apply", action, *extra, "--approve-plan-sha256", preview["plan_sha256"],
                                source=source, fault=fault, expected=-signal.SIGKILL if fault else 0)

    def make_upgrade(self):
        directory = self.root / "upgrade"
        shutil.copytree(self.artifact, directory)
        path = directory / "manifest.json"
        manifest = json.loads(path.read_bytes())
        manifest["release"]["version"] = "0.0.1"
        skill = directory / "skills/test-verify/SKILL.md"
        skill.write_bytes(skill.read_bytes() + b"\nVersion two.\n")
        next(r for r in manifest["files"] if r["path"] == "skills/test-verify/SKILL.md")["sha256"] = sha(skill.read_bytes())
        raw = (json.dumps(manifest, indent=2) + "\n").encode()
        path.write_bytes(raw)
        return directory, "andes@0.0.1", sha(raw)

    def review_flags(self, source=None):
        report = self.run_command("preview", "upgrade" if (self.project / STATE).exists() else "install",
                                  source=source, expected=1)
        self.assertEqual(report["findings"][0]["code"], "instruction_review_required")
        pin = PIN if source is None else source[2]
        self.review.write_text(json.dumps({
            "schema_version": "1.0.0", "manifest_sha256": pin, **report["instructions"],
            "confirmed": True, "decision": "compatible", "findings": [],
        }))
        return "--instructions-review", str(self.review)

    def test_target_bound_approval_and_repeat(self):
        plan = self.run_command("preview", "install")
        self.assertEqual(plan, self.run_command("preview", "install"))
        self.run_command("apply", "install", "--approve-plan-sha256", "0" * 64, expected=1)
        old_target = self.project
        self.project = self.root / "other"
        shutil.copytree(old_target, self.project)
        self.run_command("apply", "install", "--approve-plan-sha256", plan["plan_sha256"], expected=1)
        self.project = old_target
        self.apply("install")
        before = snapshot(self.root)
        self.assertEqual(self.apply("install")["plan"]["operations"], [])
        self.assertEqual(before, snapshot(self.root))
        self.apply("uninstall")
        self.assertFalse((self.project / "AGENTS.md").exists())
        self.assertFalse((self.project / ".andes").exists())

    def test_repeat_install_refuses_unsafe_artifact_before_resolution(self):
        self.apply("install")
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        report = self.run_command("preview", "install", source=(alias / "artifact", "andes@0.0.0", PIN),
                                  expected=1, guard_resolver=True)
        self.assertEqual(report["findings"][0]["code"], "unsafe_path")

    def test_upgrade_rollback_uninstall_preserves_original(self):
        original = b"# Local rules\r\n\r\nRun make check.\r\n"
        agents = self.project / "AGENTS.md"
        agents.write_bytes(original)
        agents.chmod(0o640)
        self.apply("install", *self.review_flags())
        prior = (self.project / SKILL).read_bytes()
        upgrade = self.make_upgrade()
        self.apply("upgrade", *self.review_flags(upgrade), "--profile", "test.optional@1.0.0", source=upgrade)
        self.assertNotEqual((self.project / SKILL).read_bytes(), prior)
        self.assertTrue((self.project / ".agents/skills/test-draft/SKILL.md").exists())
        self.apply("rollback")
        self.assertEqual((self.project / SKILL).read_bytes(), prior)
        self.assertFalse((self.project / ".agents/skills/test-draft").exists())
        self.run_command("preview", "rollback", expected=1)
        self.apply("uninstall")
        self.assertEqual(agents.read_bytes(), original)
        self.assertEqual(agents.stat().st_mode & 0o777, 0o640)

    def test_drift_and_unowned_destinations_block(self):
        unowned = self.project / ".agents/skills/test-verify"
        unowned.mkdir()
        self.run_command("preview", "install", expected=1)
        unowned.rmdir()
        unowned.symlink_to(self.home, target_is_directory=True)
        self.run_command("preview", "install", expected=1)
        unowned.unlink()
        self.apply("install")
        upgrade = self.make_upgrade()
        approved = self.run_command("preview", "upgrade", source=upgrade)
        (self.project / SKILL).write_bytes(b"changed by project owner")
        self.run_command("apply", "upgrade", "--approve-plan-sha256", approved["plan_sha256"], source=upgrade, expected=1)
        self.run_command("preview", "uninstall", expected=1)

    def test_lock_contention_and_cleanup_after_version_change(self):
        fd = os.open(self.project, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.run_command("preview", "install", expected=1)
        finally:
            os.close(fd)
        self.apply("install")
        self.run_command("preview", "rollback", version="0.200.0", expected=1)
        plan = self.run_command("preview", "uninstall", version="0.200.0")
        self.run_command("apply", "uninstall", "--approve-plan-sha256", plan["plan_sha256"], version="0.200.0")

    def test_process_interruptions_recover_last_commit(self):
        for fault, committed in (("staged", False), ("published", False), ("file-replaced", False),
                                 ("scratch-ready", False), ("before-commit", False), ("after-commit", True), ("cleanup", True)):
            with self.subTest(fault=fault):
                self.apply("install")
                old = (self.project / SKILL).read_bytes()
                source = self.make_upgrade()
                self.apply("upgrade", source=source, fault=fault)
                if fault != "staged":
                    self.run_command("preview", "upgrade", source=source, expected=1)
                self.apply("recover")
                self.assertEqual((self.project / SKILL).read_bytes() != old, committed)
                self.assertFalse((self.project / JOURNAL).exists())
                self.apply("recover")
                self.apply("uninstall")
                shutil.rmtree(source[0])

    def test_replaced_directory_does_not_inherit_ownership(self):
        self.apply("install")
        bundle = (self.project / SKILL).parent
        backup = self.root / "original-bundle"
        bundle.rename(backup)
        shutil.copytree(backup, bundle)
        report = self.run_command("preview", "uninstall", expected=1)
        self.assertEqual(report["findings"][0]["code"], "file_drift")

    def test_recovery_preserves_a_directory_created_after_journal_publication(self):
        self.apply("install", fault="published")
        foreign = self.project / ".agents/skills/test-verify"
        foreign.mkdir()
        report = self.run_command("preview", "recover", expected=1)
        self.assertEqual(report["findings"][0]["code"], "file_drift")
        self.assertTrue(foreign.is_dir())

    def test_recovery_approval_binds_scratch_and_directory_publication(self):
        self.apply("install", fault="directory-published")
        self.apply("recover")
        self.assertFalse((self.project / ".andes").exists())
        self.apply("install")
        self.apply("upgrade", source=self.make_upgrade(), fault="scratch-ready")
        approved = self.run_command("preview", "recover")
        scratch = self.project / JOURNAL / "scratch"
        scratch.write_bytes(scratch.read_bytes() + b" changed after approval")
        self.run_command("apply", "recover", "--approve-plan-sha256", approved["plan_sha256"], expected=1)
        self.assertTrue(scratch.exists())

    def test_original_group_is_preserved(self):
        groups = set(os.getgroups()) - {os.getegid()}
        if not groups:
            self.skipTest("another group is unavailable")
        agents = self.project / "AGENTS.md"
        agents.write_bytes(b"Local instructions\n")
        group = min(groups)
        os.chown(agents, -1, group)
        self.apply("install", *self.review_flags())
        self.assertEqual(agents.stat().st_gid, group)
        self.apply("uninstall")
        self.assertEqual(agents.stat().st_gid, group)

    def test_extended_instruction_metadata_refuses_install(self):
        agents = self.project / "AGENTS.md"
        agents.write_bytes(b"Local instructions\n")
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/xattr", "-w", "org.andes.synthetic", "sentinel", str(agents)], check=True)
        elif hasattr(os, "setxattr"):
            try:
                os.setxattr(agents, "user.andes.synthetic", b"sentinel")
            except OSError as error:
                self.skipTest(str(error))
        else:
            self.skipTest("extended attributes are unavailable")
        report = self.run_command("preview", "install", expected=1)
        self.assertEqual(report["findings"][0]["code"], "unsupported_metadata")
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/xattr", "-d", "org.andes.synthetic", str(agents)], check=True)
            subprocess.run(["/bin/chmod", "+a", "everyone deny write", str(agents)], check=True)
            self.addCleanup(subprocess.run, ["/bin/chmod", "-N", str(agents)], check=True)
            report = self.run_command("preview", "install", expected=1)
            self.assertEqual(report["findings"][0]["code"], "unsupported_metadata")

    def test_recovery_refuses_unexpected_edits(self):
        self.apply("install")
        self.apply("upgrade", source=self.make_upgrade(), fault="file-replaced")
        (self.project / SKILL).write_bytes(b"external edit during interruption")
        self.run_command("preview", "recover", expected=1)
        self.assertTrue((self.project / JOURNAL).is_dir())
