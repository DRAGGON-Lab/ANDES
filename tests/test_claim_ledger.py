"""Exercise the offline ledger CLI and its trust boundaries."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/claim-ledger"
CLAIM = "alpha.run-a-unit"


class ClaimLedgerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        shutil.copytree(FIXTURE, base / "fixture")
        self.project = base / "fixture/project"
        self.ledger_path = self.project / "ledger.json"
        self.pins_path = base / "fixture/operator-pins.json"
        self.ledger = json.loads(self.ledger_path.read_bytes())
        self.pins = json.loads(self.pins_path.read_bytes())

    def verify(self, code, *expected, pin_path=None):
        self.ledger_path.write_text(json.dumps(self.ledger))
        self.pins_path.write_text(json.dumps(self.pins))
        result = subprocess.run([
            sys.executable, "-B", str(ROOT / "scripts/verify_claim_ledger.py"),
            "--project", str(self.project), "--ledger", "ledger.json",
            "--source-pins", str(pin_path or self.pins_path),
        ], capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["review_ready"], code == 0)
        self.assertEqual({item["code"] for item in report["diagnostics"]}, set(expected), report)
        return report

    def test_supported_claim_preserves_shared_references_and_missing_source(self):
        report = self.verify(0)
        self.assertEqual(report["structure"], "valid")
        self.assertEqual(report["claims"], {CLAIM: "supported"})
        self.assertEqual(report["references"], self.ledger["sources"])
        self.assertEqual(report["source_verification"], {
            "observation-a": "verified", "observation-b": "verified", "observation-c": "missing",
        })
        schema = json.loads((ROOT / "schemas/evidence-reference-v1.schema.json").read_bytes())
        for reference in report["references"].values():
            Draft202012Validator(schema).validate(reference)

    def test_contested_claim_preserves_verified_contradictory_citation(self):
        claim = self.ledger["claims"][CLAIM]
        claim["status"] = "contested"
        claim["contradictory"].append({
            "source_id": "observation-b", "first_line": 2,
            "excerpt": "Export alpha omitted the temperature unit for this run.",
        })
        report = self.verify(1, "contested_claim")
        self.assertEqual(report["claims"][CLAIM], "contested")
        claim["status"] = "supported"
        self.verify(1, "contested_claim", "claim_status_mismatch")

    def test_unsupported_claim_stays_visible_and_cannot_promote(self):
        claim = self.ledger["claims"][CLAIM]
        claim.update(status="unsupported", supporting=[])
        report = self.verify(1, "unsupported_claim")
        self.assertEqual(report["structure"], "valid")
        self.assertEqual(report["claims"][CLAIM], "unsupported")
        claim["status"] = "supported"
        self.verify(1, "unsupported_claim", "claim_status_mismatch")

    def test_rejects_fabricated_excerpt_and_reference(self):
        claim = self.ledger["claims"][CLAIM]
        claim["supporting"][0]["excerpt"] = "The archive confirms this claim."
        self.verify(1, "citation_excerpt_mismatch")
        self.ledger["sources"]["observation-a"]["evidence_sha256"] = "a" * 64
        self.verify(1, "source_pin_mismatch", "citation_source_unverified", "search_corpus_unverified")

    def test_changed_record_and_artifact_fail_separate_checks(self):
        record = self.project / "sources/run-b-record.txt"
        old = record.read_bytes()
        record.write_text("Edited receipt")
        self.verify(1, "source_digest_mismatch", "search_corpus_unverified")
        record.write_bytes(old)
        (self.project / "sources/run-b.txt").write_text("Edited artifact")
        self.verify(1, "artifact_digest_mismatch", "search_corpus_unverified")

    def test_untrusted_path_and_pins_are_refused(self):
        pin = self.pins["sources"]["observation-a"]
        pin["record_path"] = "../fixture/project/sources/run-a.txt"
        self.verify(1, "source_unreadable", "citation_source_unverified", "search_corpus_unverified")
        within_project = self.project / "pins.json"
        within_project.write_text(json.dumps(self.pins))
        self.verify(1, "input_refused", pin_path=within_project)
        pin["record_path"] = "sources/link.txt"
        (self.project / pin["record_path"]).symlink_to("run-a.txt")
        self.verify(1, "source_unreadable", "citation_source_unverified", "search_corpus_unverified")

    def test_replay_detects_fabricated_result_and_systematic_label(self):
        search = self.ledger["searches"]["unit-mentions"]
        search["matches"] = ["observation-a"]
        self.verify(1, "search_matches_mismatch")
        search["kind"] = "systematic"
        report = self.verify(1, "invalid_structure")
        self.assertEqual(report["structure"], "invalid")

    def test_corpus_with_controlled_or_unverified_source_cannot_claim_zero_hits(self):
        reference = self.ledger["sources"]["observation-a"]
        reference.update(access="controlled", locator="opaque:synthetic-source")
        search = self.ledger["searches"]["unit-mentions"]
        search.update(query="no such field", matches=[])
        report = self.verify(1, "citation_source_unverified", "search_corpus_unverified")
        self.assertEqual(report["source_verification"]["observation-a"], "controlled_source")
        reference.update(availability="unverified", reason="The observation was not authorized.")
        report = self.verify(1, "citation_source_unverified", "search_corpus_unverified")
        self.assertEqual(report["source_verification"]["observation-a"], "unverified")
