import base64
from pathlib import Path
import tempfile
import unittest

from observatory.analytics import Query
from observatory.archive import Archive
from observatory.contracts import Refusal, decode, digest
from observatory.demo import populate_demo
from observatory.exports import export
from observatory.proposals import disposition


class ExportTest(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.path = Path(fixture.name).resolve()
        self.archive = Archive.init(self.path / "archive", "synthetic")
        self.project = populate_demo(self.archive)

    def test_approval_pins_selection_scope_access_and_original_bytes(self):
        record = self.archive.events([self.project])[0]
        event = record.key[1]
        selected = dict(events=[event])
        preview = export(self.archive, [self.project], {}, **selected)
        public_preview = export(self.archive, [self.project], {}, public=True, show=True, **selected)
        self.assertNotEqual(preview["sha256"], public_preview["sha256"])
        original = decode(public_preview["exact_utf8"].encode())["records"][0]
        self.assertEqual(base64.b64decode(original["bytes"]), record.raw)
        self.assertEqual(original["sha256"], record.sha256)
        output = self.path / "selected.json"
        with self.assertRaises(Refusal):
            export(self.archive, [self.project], {}, public=True, output=output,
                   approve=preview["sha256"], **selected)
        self.assertFalse(output.exists())
        export(self.archive, [self.project], {}, public=True, output=output,
               approve=public_preview["sha256"], **selected)
        self.assertEqual(digest(output.read_bytes()), public_preview["sha256"])
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_proposal_support_deletion_refuses_stale_disposition(self):
        query = Query(self.archive, [self.project])
        proposal = next(p for p in query.proposals() if p["rule"] == "corrections")
        target = next(row.key[1] for row in self.archive.events([self.project])
                      if row.sha256 in proposal["support_pins"])
        plan = self.archive.remove(self.project, [target])
        self.archive.remove(self.project, [target], approval=plan["sha256"])
        with self.assertRaises(Refusal):
            disposition(query, proposal["id"], "investigate")
