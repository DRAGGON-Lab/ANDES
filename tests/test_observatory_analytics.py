from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from observatory.analytics import Query, resource_scopes
from observatory.archive import Archive
from observatory.demo import populate_demo
from observatory.imports import project_a31


class AnalyticsTest(unittest.TestCase):
    def test_fixture_metrics_proposals_and_filters_share_population(self):
        with tempfile.TemporaryDirectory() as root:
            archive = Archive.init(Path(root).resolve() / "demo", "synthetic",
                                   clock=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc))
            project = populate_demo(archive)
            query = Query(archive, [project])
            metrics = {item["id"]: item for item in query.metrics()}
            self.assertEqual(metrics["turns"]["value"], 12)
            self.assertEqual(metrics["input_tokens"]["value"], 1200)
            self.assertEqual(metrics["cached_input_tokens"]["value"], 240)
            self.assertEqual(metrics["total_tokens"]["value"], 1560)
            self.assertIsNone(metrics["monetary_cost"]["value"])
            proposals = query.proposals()
            self.assertTrue(proposals)
            self.assertEqual([p["id"] for p in proposals], [p["id"] for p in Query(archive, [project]).proposals()])
            filtered = Query(archive, [project], {"provenance": "inferred"})
            self.assertEqual(filtered.metrics()[0]["eligible"], 0)
            self.assertEqual(filtered.proposals(), [])

    def test_a31_projects_pins_without_free_text(self):
        root = Path("tests/fixtures/task-evidence")
        context = root / "l1-caller-context.json"
        records = [root / f"l1-{name}.json" for name in ("contract", "attempt", "check", "assessment", "handoff")]
        project, facts = project_a31(context, records)
        self.assertEqual(project, "f8045dcc-cdc2-4a3b-b54a-ab91f815bf09")
        verification = next(value for kind, _, _, value in facts if kind == "verification")
        self.assertTrue(verification["review_ready"])
        self.assertFalse(verification["human_accepted"])
        self.assertTrue(verification["resume_ready"])
        self.assertNotIn("rationale", repr(facts))
        self.assertNotIn("objective", repr(facts))

    def test_resets_and_ambiguous_timestamps(self):
        def sample(offset, amount, identity):
            return {"event": {"project_id": "p", "session_id": "s", "turn_id": "t",
                              "event_type": "resource_sample", "provenance": "observed",
                              "observation_time": {"at": f"2026-12-01T00:00:{offset:02d}Z"},
                              "data": {"observed": {"metric": "input_tokens", "unit": "tokens",
                                                    "scope": {"kind": "turn", "id": "t"},
                                                    "semantics": "cumulative", "measurement": {"value": amount}}}},
                    "sha256": identity}
        values = [sample(offset, amount, str(i)) for i, (offset, amount) in enumerate(
            [(0, 4), (1, 10), (2, 1), (3, 3), (3, 5), (4, 10), (5, 20)])]
        scopes = resource_scopes(values)
        self.assertEqual(next(iter(scopes.values()))["value"], 16)

    def test_complete_parent_takes_priority_and_operation_stays_isolated(self):
        from observatory.analytics import resource_rollup

        def row(kind, scope, value, pin, turn=None):
            return {"project": "p", "provenance": "observed", "sha256": pin,
                    "event": {"project_id": "p", "session_id": "s", "turn_id": turn,
                              "event_type": "resource_sample", "provenance": "observed", "observation_time": {},
                              "data": {"observed": {"metric": "input_tokens", "unit": "tokens",
                                                    "scope": {"kind": kind, "id": scope},
                                                    "semantics": "incremental", "measurement": {"value": value}}}}}
        rows = [row("project", "p", 230, "parent"), row("turn", "first", 100, "a", "first"),
                row("turn", "second", 120, "b", "second"), row("operation", "child", 30, "unattributed")]
        value, eligible, measured, partial, isolated, _ = resource_rollup(resource_scopes(rows), "input_tokens", rows)
        self.assertEqual((value, eligible, measured, partial), (230, 4, 3, True))
        self.assertEqual(isolated[0]["value"], 30)

    def test_fresh_failed_evidence_is_current_without_review_readiness(self):
        from observatory.contracts import decode, digest, encode

        root = Path("tests/fixtures/task-evidence")
        context = decode((root / "l1-caller-context.json").read_bytes())
        failed = decode((root / "l1-check.json").read_bytes())
        assessment = decode((root / "l1-assessment.json").read_bytes())
        failed["outcome"] = "failed"
        receipt = encode(failed)
        context["checks"][failed["check_id"]]["receipt_sha256"] = digest(receipt)
        grade = assessment["dimensions"]["functional_correctness"]
        grade.update(status="fail", evidence=[])
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            caller = scratch / "caller.json"
            check = scratch / "check.json"
            quality = scratch / "quality.json"
            caller.write_bytes(encode(context))
            check.write_bytes(receipt)
            quality.write_bytes(encode(assessment))
            _, facts = project_a31(caller, [root / "l1-contract.json", root / "l1-attempt.json", check, quality])
        disposition = next(value for kind, _, _, value in facts if kind == "verification")
        self.assertEqual(disposition["checks"][0]["outcome"], "failed")
        self.assertTrue(disposition["checks"][0]["current"])
        self.assertEqual(disposition["evidence_freshness"], "current")
        self.assertFalse(disposition["review_ready"])
