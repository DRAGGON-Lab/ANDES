import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import unittest

from test_preflight import FIXTURE, PIN, ROOT, sha, snapshot as tree_snapshot


def snapshot(root):
    return tree_snapshot(root, digest_files=True)

STATE = ".andes/install-state.json"
JOURNAL = ".andes-transaction"
SKILL = ".agents/skills/test-verify/SKILL.md"


class ManagedInstallTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.umask = 0o022
        self.native_binary = os.environ.get("ANDES_TEST_NATIVE_BINARY")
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
                      "--codex-bin", self.native_binary or str(self.codex_bin)]
        if action in ("install", "upgrade"):
            directory, release, pin = source or (self.artifact, "andes@0.0.0", PIN)
            flags += ["--artifact", str(directory), "--release", release, "--manifest-sha256", pin]
        command = [
            sys.executable, "-B", "-c",
            "import os, signal, sys; from unittest.mock import patch; "
            "sys.path.insert(0, sys.argv.pop(1)); import manage_release as cli; "
            "version = sys.argv.pop(1); fault = sys.argv.pop(1); guard = sys.argv.pop(1); "
            "host = {'platform':'darwin','architecture':'arm64','codex_version':version}; "
            "\nif not os.environ.get('ANDES_TEST_NATIVE_BINARY'):\n"
            "    patch.object(cli.preflight, 'detect_host', return_value=host).start()\n"
            "    patch.object(cli, 'local_host', return_value={'platform':'darwin','architecture':'arm64'}).start()\n"
            "if guard == 'yes':\n"
            "    patch.object(cli.preflight, 'resolve_artifact', "
            "side_effect=AssertionError('resolver must not read an unsafe root')).start()\n"
            "os.umask(int(sys.argv.pop(1), 8)); target, _, occurrence = fault.partition(':'); "
            "remaining = int(occurrence or 1)\n"
            "def checkpoint(point):\n"
            "    global remaining\n"
            "    if point == target:\n"
            "        remaining -= 1\n"
            "        if remaining == 0:\n"
            "            os.kill(os.getpid(), signal.SIGKILL)\n"
            "cli.checkpoint = checkpoint\n"
            "sys.exit(cli.main())",
            str(ROOT / "scripts"), version, fault or "", "yes" if guard_resolver else "", oct(self.umask), *flags, *extra,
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

    def test_legacy_approval_digest_is_stale_even_for_recovery_noop(self):
        preview = self.run_command("preview", "recover")
        plan = preview["plan"].copy()
        self.assertEqual(plan.pop("schema_version"), "2.0.0")
        legacy = sha((json.dumps(plan, separators=(",", ":"), sort_keys=True) + "\n").encode())
        result = self.run_command("apply", "recover", "--approve-plan-sha256", legacy, expected=1)
        self.assertEqual(result["findings"][0]["code"], "approval_stale")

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

    def test_restrictive_umask_and_setgid_project_lifecycle(self):
        self.project.chmod(0o2755)
        root_mode = stat.S_IMODE(self.project.stat().st_mode)
        probe = self.project / "inheritance-probe"
        probe.mkdir(mode=0o700)
        inherited = stat.S_IMODE(probe.stat().st_mode)
        if sys.platform.startswith("linux"):
            self.assertEqual(root_mode, 0o2755)
            self.assertEqual(inherited, 0o2700)
        probe.rmdir()
        self.umask = 0o777
        self.apply("install")
        self.assertEqual(stat.S_IMODE((self.project / ".andes").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.project / SKILL).parent.stat().st_mode), 0o755)
        self.assertEqual(self.apply("install")["plan"]["operations"], [])
        upgrade = self.make_upgrade()
        self.apply("upgrade", source=upgrade, fault="file-replaced")
        self.assertEqual(stat.S_IMODE((self.project / JOURNAL).stat().st_mode), 0o700)
        self.apply("recover")
        self.apply("upgrade", source=upgrade)
        self.apply("rollback")
        self.apply("uninstall")
        self.assertEqual(stat.S_IMODE(self.project.stat().st_mode), root_mode)
        self.assertFalse((self.project / ".andes").exists())

    def test_directory_mode_drift_after_approval_and_during_recovery(self):
        self.apply("install")
        bundle = (self.project / SKILL).parent
        approved = self.run_command("preview", "uninstall")
        bundle.chmod(0o750)
        result = self.run_command("apply", "uninstall", "--approve-plan-sha256",
                                  approved["plan_sha256"], expected=1)
        self.assertEqual(result["findings"][0]["code"], "file_drift")
        bundle.chmod(0o755)
        self.apply("upgrade", source=self.make_upgrade(), fault="file-replaced")
        bundle.chmod(0o750)
        self.assertEqual(self.run_command("preview", "recover", expected=1)["findings"][0]["code"], "file_drift")
        bundle.chmod(0o755)
        self.apply("recover")
        self.apply("uninstall")
        self.assertFalse(bundle.exists())
        self.assertTrue((bundle.parent / "local").is_dir())

    def test_oversized_live_instructions(self):
        self.assert_size_limit("AGENTS.md", 32 * 1024, "install")

    def test_oversized_owned_skill(self):
        self.apply("install")
        self.assert_size_limit(SKILL, 1024 * 1024, "uninstall")

    def test_oversized_ownership_receipt(self):
        self.apply("install")
        self.assert_size_limit(STATE, 98 * 1024 * 1024, "uninstall")

    def test_oversized_journal(self):
        self.apply("install", fault="published")
        self.assert_size_limit(JOURNAL + "/record.json", 202 * 1024 * 1024, "recover")

    def assert_size_limit(self, path, limit, action):
        with (self.project / path).open("ab") as stream:
            stream.truncate(limit + 1)
        result = self.run_command("preview", action, expected=1)
        self.assertEqual((result["findings"][0]["code"], result["findings"][0]["path"]), ("size_limit", path))

    def test_interrupted_rollback_and_recovery_with_profile_swap(self):
        agents = self.project / "AGENTS.md"
        original = b"# Local rules\r\n\r\nRun make check.\r\n"
        agents.write_bytes(original)
        agents.chmod(0o640)
        group = min(set(os.getgroups()) - {os.getegid()}, default=os.getegid())
        os.chown(agents, -1, group)
        draft = self.project / ".agents/skills/test-draft"
        alternate = self.project / ".agents/skills/test-alternate"
        self.apply("install", *self.review_flags(), "--profile", "test.optional@1.0.0")
        upgrade = self.make_upgrade()
        directory = upgrade[0]
        catalog_path = directory / "catalog.json"
        catalog = json.loads(catalog_path.read_bytes())
        component = next(item for item in catalog["components"] if item["id"] == "test.draft")
        component.update(id="test.alternate", invocation="test-alternate", path="skills/test-alternate/SKILL.md")
        catalog["profiles"][0].update(id="test.swap", components=["test.alternate@1.0.0"])
        catalog_path.write_text(json.dumps(catalog))
        (directory / "skills/test-draft").rename(directory / "skills/test-alternate")
        skill = directory / component["path"]
        skill.write_bytes(skill.read_bytes().replace(b"name: test-draft", b"name: test-alternate"))
        manifest_path = directory / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest["catalog"]["sha256"] = sha(catalog_path.read_bytes())
        manifest["profiles"] = ["test.swap@1.0.0"]
        for item in manifest["files"]:
            if item["path"].startswith("skills/test-draft/"):
                item["path"] = item["path"].replace("test-draft", "test-alternate")
                item["sha256"] = sha((directory / item["path"]).read_bytes())
        manifest_path.write_text(json.dumps(manifest))
        upgrade = directory, upgrade[1], sha(manifest_path.read_bytes())

        old_receipt = (self.project / STATE).read_bytes()
        flags = (*self.review_flags(upgrade), "--profile", "test.swap@1.0.0")
        self.apply("upgrade", *flags, source=upgrade, fault="file-replaced:4")
        first_recovery = self.run_command("preview", "recover")["plan_sha256"]
        self.run_command("apply", "recover", "--approve-plan-sha256", first_recovery,
                         fault="file-replaced:2", expected=-signal.SIGKILL)
        stale = self.run_command("apply", "recover", "--approve-plan-sha256", first_recovery, expected=1)
        self.assertEqual(stale["findings"][0]["code"], "approval_stale")
        self.apply("recover")
        self.assertEqual((self.project / STATE).read_bytes(), old_receipt)
        self.assertTrue(draft.is_dir())
        self.assertFalse(alternate.exists())

        self.apply("upgrade", *flags, source=upgrade, fault="directory-pruned")
        self.assertFalse(draft.joinpath("references").exists())
        self.apply("recover", fault="directory-pruned")
        self.apply("recover")
        self.assertFalse(draft.exists())
        self.assertTrue(alternate.is_dir())
        new_receipt = (self.project / STATE).read_bytes()
        self.apply("rollback", fault="file-replaced:3")
        self.apply("recover")
        self.assertEqual((self.project / STATE).read_bytes(), new_receipt)
        self.assertTrue(alternate.is_dir())
        self.assertFalse(draft.exists())

        self.apply("rollback", fault="after-commit")
        self.apply("recover")
        self.assertTrue(draft.is_dir())
        self.assertFalse(alternate.exists())
        rolled_back = json.loads((self.project / STATE).read_bytes())
        self.assertEqual(rolled_back["active"], json.loads(old_receipt)["active"])
        self.assertIsNone(rolled_back["prior"])
        self.assertFalse((self.project / JOURNAL).exists())
        before = snapshot(self.project)
        self.apply("recover")
        self.assertEqual(snapshot(self.project), before)
        self.apply("uninstall")
        self.assertEqual((agents.read_bytes(), stat.S_IMODE(agents.stat().st_mode), agents.stat().st_gid),
                         (original, 0o640, group))

    def test_directory_group_drift(self):
        group = min(set(os.getgroups()) - {os.getegid()}, default=None)
        if group is None:
            self.skipTest("another group is unavailable")
        self.apply("install")
        bundle = (self.project / SKILL).parent
        os.chown(bundle, -1, group)
        result = self.run_command("preview", "uninstall", expected=1)
        self.assertEqual(result["findings"][0]["code"], "file_drift")
        self.assertEqual(bundle.stat().st_gid, group)

    def test_directory_xattrs_and_acl(self):
        self.apply("install")
        bundle = (self.project / SKILL).parent
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/xattr", "-w", "org.andes.synthetic", "sentinel", str(bundle)], check=True)
        elif hasattr(os, "setxattr"):
            try:
                os.setxattr(bundle, "user.andes.synthetic", b"sentinel")
            except OSError as error:
                self.skipTest(str(error))
        else:
            self.skipTest("extended attributes are unavailable")
        result = self.run_command("preview", "uninstall", expected=1)
        self.assertEqual(result["findings"][0]["code"], "unsupported_metadata")
        if sys.platform == "darwin":
            subprocess.run(["/usr/bin/xattr", "-d", "org.andes.synthetic", str(bundle)], check=True)
            subprocess.run(["/bin/chmod", "+a", "everyone deny delete", str(bundle)], check=True)
            self.addCleanup(subprocess.run, ["/bin/chmod", "-N", str(bundle)], check=True)
            result = self.run_command("preview", "uninstall", expected=1)
            self.assertEqual(result["findings"][0]["code"], "unsupported_metadata")
        self.assertTrue(bundle.is_dir())

    def test_legacy_state_is_preserved(self):
        self.apply("install")
        receipt = self.project / STATE
        receipt.write_bytes(receipt.read_bytes().replace(b'"schema_version":"2.0.0"', b'"schema_version":"1.0.0"'))
        report = self.run_command("preview", "uninstall", expected=1)
        self.assertEqual(report["findings"][0]["code"], "state_version_unsupported")

    def test_bounded_artifact_and_aggregate_payload(self):
        manifest_path = self.artifact / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        ref = "skills/test-verify/references/example.md"
        reference = self.artifact / ref
        with reference.open("wb") as stream:
            stream.truncate(1024 * 1024)
        ref_digest = sha(reference.read_bytes())
        next(item for item in manifest["files"] if item["path"] == ref)["sha256"] = ref_digest
        manifest_path.write_text(json.dumps(manifest))
        source = self.artifact, "andes@0.0.0", sha(manifest_path.read_bytes())

        agents = self.project / "AGENTS.md"
        self.apply("install", source=source)
        prefix_size = agents.stat().st_size
        self.apply("uninstall")
        original = b"x" * (32 * 1024 - prefix_size - 1) + b"\n"
        agents.write_bytes(original)
        self.apply("install", *self.review_flags(source), source=source)
        self.assertEqual(agents.stat().st_size, 32 * 1024)
        self.apply("uninstall")
        self.assertEqual(agents.read_bytes(), original)

        for index in range(32):
            path = f"skills/test-verify/references/extra-{index}.md"
            with (self.artifact / path).open("wb") as stream:
                stream.truncate(1024 * 1024)
            manifest["files"].append({"path": path, "sha256": ref_digest})
        manifest_path.write_text(json.dumps(manifest))
        source = self.artifact, "andes@0.0.0", sha(manifest_path.read_bytes())
        report = self.run_command("preview", "install", source=source, expected=1)
        self.assertEqual((report["findings"][0]["code"], report["findings"][0]["path"]),
                         ("size_limit", "manifest.json"))

    def test_oversized_installer_manifest_rejected_before_pin_check(self):
        manifest = self.artifact / "manifest.json"
        with manifest.open("ab") as stream:
            stream.truncate(2 * 1024 * 1024 + 1)
        report = self.run_command("preview", "install", expected=1)
        self.assertEqual((report["findings"][0]["code"], report["findings"][0]["path"]),
                         ("size_limit", "manifest.json"))

    def test_bounded_reader_checks_past_initial_size(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c", """
from io import BytesIO
from tempfile import TemporaryFile
from unittest.mock import Mock
import resolve_release

with TemporaryFile() as file:
    unchanged = Mock(wraps=BytesIO(b"1234"))
    unchanged.fileno.return_value = file.fileno()
    assert resolve_release.read_bounded(unchanged, "test", 4) == b"1234"
    assert [call.args for call in unchanged.read.call_args_list] == [(5,), (1,)]
    growing = Mock(wraps=BytesIO(b"12345"))
    growing.fileno.return_value = file.fileno()
    try:
        resolve_release.read_bounded(growing, "test", 4)
    except resolve_release.ReadLimitExceeded:
        assert [call.args for call in growing.read.call_args_list] == [(5,)]
    else:
        raise AssertionError("Overflow after an initial size of zero was accepted")
    file.truncate(5)
    growing.read.reset_mock()
    try:
        resolve_release.read_bounded(growing, "test", 4)
    except resolve_release.ReadLimitExceeded:
        growing.read.assert_not_called()
    else:
        raise AssertionError("Oversized descriptor was read")
"""], cwd=ROOT / "scripts", capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))

    def test_generation_rejects_decoded_overflow_before_decoding(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c", """
from unittest.mock import patch
import install_state as state

digest = "0" * 64
generation = {
    "release": "andes@0.0.0",
    "source": {"repository": "https://example.invalid/andes.git", "commit": "0" * 40},
    "manifest_sha256": digest,
    "prefix": "<!-- BEGIN ANDES CORE -->\\n\\n<!-- END ANDES CORE -->\\n\\n",
    "agents_sha256": digest,
    "profiles": [],
    "files": {
        ".andes/content/CONSTITUTION.md": {"data": "AAAA", "sha256": digest, "gid": 0},
        ".andes/content/skills/ROUTING.md": {"data": "AAAA", "sha256": digest, "gid": 0},
    },
}
with patch.object(state, "GENERATION_LIMIT", len(generation["prefix"]) + 5):
    with patch.object(state.base64, "b64decode") as decode:
        try:
            state.validate_generation(generation)
        except state.checks.Blocked as error:
            assert error.findings[0]["code"] == "size_limit"
            decode.assert_not_called()
        else:
            raise AssertionError("Oversized decoded aggregate was accepted")
"""], cwd=ROOT / "scripts", capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
