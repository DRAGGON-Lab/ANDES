from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from observatory.archive import Archive
from observatory.contracts import Refusal, decode
from observatory.setup import instrument


class SetupTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.archive = Archive.init(root / "archive", "live")
        self.project, self.path = str(uuid4()), root / "project"
        self.path.mkdir()
        (self.path / ".git").mkdir()
        (self.path / ".codex").mkdir()
        self.hooks = self.path / ".codex" / "hooks.json"
        self.before = (b'{ "description": "owner file", "hooks" : { "SessionStart" : '
                       b'[{"hooks":[{"type":"command","command":"existing-owner-hook"}]}] } }\n')
        self.hooks.write_bytes(self.before)
        self.archive.bind(self.project, self.path, "hooks")

    def test_approve_then_reverse_exact_bytes(self):
        plan = instrument(self.archive, self.project, "setup")
        self.assertEqual(self.hooks.read_bytes(), self.before)
        with self.assertRaises(Refusal):
            instrument(self.archive, self.project, "setup", "0" * 64)
        instrument(self.archive, self.project, "setup", plan["sha256"])
        self.assertEqual(len(decode(self.hooks.read_bytes())["hooks"]["SessionStart"]), 2)
        undo = instrument(self.archive, self.project, "uninstall")
        instrument(self.archive, self.project, "uninstall", undo["sha256"])
        self.assertEqual(self.hooks.read_bytes(), self.before)

    def test_journal_recovers_file_write_before_receipt(self):
        plan = instrument(self.archive, self.project, "setup")
        with patch("observatory.setup.finish", side_effect=RuntimeError("simulated interruption")):
            with self.assertRaises(RuntimeError):
                instrument(self.archive, self.project, "setup", plan["sha256"])
        recovery = instrument(self.archive, self.project, "recover")
        self.assertEqual(recovery["state"], "after")
        instrument(self.archive, self.project, "recover", recovery["sha256"])
        undo = instrument(self.archive, self.project, "uninstall")
        instrument(self.archive, self.project, "uninstall", undo["sha256"])
        self.assertEqual(self.hooks.read_bytes(), self.before)

    def test_stale_preview_and_post_setup_drift(self):
        plan = instrument(self.archive, self.project, "setup")
        self.hooks.write_bytes(self.before + b" ")
        with self.assertRaises(Refusal):
            instrument(self.archive, self.project, "setup", plan["sha256"])
        plan = instrument(self.archive, self.project, "setup")
        instrument(self.archive, self.project, "setup", plan["sha256"])
        changed = self.hooks.read_bytes() + b" "
        self.hooks.write_bytes(changed)
        with self.assertRaises(Refusal):
            instrument(self.archive, self.project, "uninstall")
        self.assertEqual(self.hooks.read_bytes(), changed)

    def test_recovery_discards_interrupted_staging_without_replacing_owner_file(self):
        plan = instrument(self.archive, self.project, "setup")

        def interrupt(target, stage, *_args, **_options):
            descriptor = stage.open("xb")
            try:
                stage.chmod(0o600)
                descriptor.write(b"incomplete staged bytes")
            finally:
                descriptor.close()
            raise RuntimeError("interrupted staging")

        with patch("observatory.setup.apply_file", side_effect=interrupt):
            with self.assertRaises(RuntimeError):
                instrument(self.archive, self.project, "setup", plan["sha256"])
        self.assertEqual(self.hooks.read_bytes(), self.before)
        recovery = instrument(self.archive, self.project, "recover")
        self.assertEqual(recovery["state"], "before")
        instrument(self.archive, self.project, "recover", recovery["sha256"])
        self.assertEqual(list(self.hooks.parent.iterdir()), [self.hooks])
        self.assertEqual(self.hooks.read_bytes(), self.before)
