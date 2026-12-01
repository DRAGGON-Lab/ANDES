"""Frozen synthetic acceptance cases for A11.1."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/experience"
CLI = ROOT / "scripts/validate_experience.py"
OTHER_PROJECT = "9f17468e-d26f-4a21-a1c6-bda5364c447b"
REVIEW = "5ff72f3d-d268-4a70-9aaf-61136e40ebc0"


def exact_bytes(record):
    return (json.dumps(record, indent=2, sort_keys=True) + "\n").encode()


def fingerprint(raw):
    return hashlib.sha256(raw).hexdigest()


class ExperienceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.observed = self.fixture("observed")
        self.simulated = self.fixture("simulated")
        self.context = self.fixture("context")
        self.grant = self.context["grants"][0]

    def fixture(self, name):
        return json.loads((FIXTURES / f"{name}.json").read_bytes())

    def invoke(self, events, context=None, command="validate", approve=False):
        context = self.context if context is None else context
        paths, raw_events = [], []
        for index, event in enumerate(events):
            path = self.root / f"event-{index}.json"
            raw = event if isinstance(event, bytes) else exact_bytes(event)
            path.write_bytes(raw)
            paths.append(path)
            raw_events.append(raw)
        if approve:
            context["public_approvals"] = [
                {"project_id": json.loads(raw)["project_id"], "event_sha256": fingerprint(raw)}
                for raw in dict.fromkeys(raw_events)
            ]
        context_path = self.root / "context.json"
        context_path.write_bytes(context if isinstance(context, bytes) else exact_bytes(context))
        return self.run_cli(command, "--context", context_path, *paths)

    def run_cli(self, *args, timeout=20):
        result = subprocess.run([sys.executable, str(CLI), *map(str, args)], cwd=self.root,
                                capture_output=True, text=True, timeout=timeout)
        self.assertEqual(result.stderr, "")
        return result.returncode, json.loads(result.stdout)

    def assert_refused(self, result, code, flag="valid"):
        status, report = result
        self.assertEqual(status, 1, report)
        self.assertIs(report[flag], False)
        self.assertIn(code, {error["code"] for error in report["diagnostics"]})
        pairs = [(item["code"], item["location"]) for item in report["diagnostics"]]
        self.assertEqual(pairs, sorted(set(pairs)))

    def assert_valid(self, *events, count=None):
        self.assertEqual(self.invoke(events),
                         (0, {"valid": True, "event_count": len(events) if count is None else count,
                              "diagnostics": []}))

    def test_frozen_fixture_identities_and_public_eligibility(self):
        expected = {
            "observed": "2a31e0a5f1479994cf0df8739c891c4f8199dc969a924958920a1c4cfcd470cf",
            "simulated": "ec605a97372f6f17fa53d97fd2b57dc95c82d070b1d672e304f52952a31846b1",
            "context": "246b0ae40dbfccb1726750378c7176362d5aaea6fd1029fb926f214d9bb0efd6",
        }
        for name, digest in expected.items():
            self.assertEqual(fingerprint((FIXTURES / f"{name}.json").read_bytes()), digest)
        paths = [FIXTURES / f"{name}.json" for name in ("simulated", "observed")]
        self.assertEqual(self.run_cli("check-public-export", "--context", FIXTURES / "context.json",
                                      *paths), (0, {"eligible": True, "diagnostics": []}))

    def test_exact_bytes_and_project_scoped_event_identity(self):
        self.assert_valid(self.observed, self.observed, count=1)
        altered = exact_bytes(self.observed) + b" "
        self.assert_refused(self.invoke([self.observed, altered]), "event_identity_conflict")
        self.assert_refused(self.invoke([altered], command="check-public-export"),
                            "export_digest_unapproved", "eligible")
        other = dict(self.observed, project_id=OTHER_PROJECT)
        self.context["grants"].append(dict(self.grant, project_id=OTHER_PROJECT))
        self.assert_valid(self.observed, other)

    def test_lineage_is_batch_order_independent_and_states_may_branch(self):
        sibling = copy.deepcopy(self.simulated)
        sibling["event_id"] = "df0d97ee-2edb-427a-8926-0da5d3cc9b46"
        sibling["state"]["state_id"] = "8e8afa52-3688-4cc7-9353-50a567ff9226"
        self.assert_valid(sibling, self.simulated, self.observed)
        self.assert_refused(self.invoke([self.simulated]), "state_parent_missing")
        conflict = copy.deepcopy(self.observed)
        conflict["event_id"] = sibling["event_id"]
        conflict["state"] = dict(self.simulated["state"], state_id=self.observed["state"]["state_id"])
        self.assert_refused(self.invoke([self.observed, conflict]), "state_definition_conflict")
        first = dict(self.observed, state={"kind": "child",
                     "state_id": self.observed["state"]["state_id"],
                     "parent": {"project_id": self.observed["project_id"],
                                "state_id": sibling["state"]["state_id"]}})
        self.assert_refused(self.invoke([self.simulated, first, sibling]), "state_cycle")

    def test_explicit_cross_project_parent_is_refused(self):
        self.context["grants"].append(dict(self.grant, project_id=OTHER_PROJECT))
        self.simulated["state"]["parent"]["project_id"] = OTHER_PROJECT
        self.assert_refused(self.invoke([self.simulated, dict(self.observed, project_id=OTHER_PROJECT)]),
                            "state_cross_project")

    def linked(self, event, name):
        fixture = FIXTURES.parent / "task-evidence"
        contract = json.loads((fixture / "l1-contract.json").read_bytes())
        attempt = json.loads((fixture / "l1-attempt.json").read_bytes())
        identity = {"project_id": event["project_id"], "task_id": name}
        contract.update(identity)
        contract_digest = fingerprint(exact_bytes(contract))
        attempt.update(identity, contract_sha256=contract_digest)
        pin = {"task_id": name, "contract_sha256": contract_digest, "attempt_id": attempt["attempt_id"],
               "attempt_sha256": fingerprint(exact_bytes(attempt))}
        event["source"] = attempt["source"]
        event["task"] = dict(pin, kind="linked")
        self.context["task_bindings"].append(dict(pin, project_id=event["project_id"],
                                                  source=attempt["source"], rigour="L1",
                                                  learning_mode="pair", human_accepted=False))
        return {field: self.context["task_bindings"][-1][field]
                for field in ("project_id", "task_id", "contract_sha256")}

    def test_cross_task_lineage_requires_exact_parent_binding(self):
        child = self.linked(self.simulated, "child")
        parent = self.linked(self.observed, "parent")
        self.assert_refused(self.invoke([self.simulated, self.observed]), "state_task_relation_required")
        self.context["parent_tasks"] = [{"child": child, "parent": parent}]
        self.assert_valid(self.simulated, self.observed)
        self.simulated["task"]["attempt_sha256"] = fingerprint(b"untrusted attempt")
        self.assert_refused(self.invoke([self.simulated, self.observed]), "task_binding_missing")

    def test_event_cannot_supply_authority_or_incompatible_source(self):
        self.linked(self.observed, "synthetic-task")
        self.assert_valid(self.observed)
        self.observed["source"] = {"kind": "unknown", "reason": "not_observed"}
        self.assert_refused(self.invoke([self.observed]), "task_source_mismatch")
        for field, value in [("human_accepted", True), ("rigour", "L3"), ("learning_mode", "delegate")]:
            with self.subTest(field=field):
                event = copy.deepcopy(self.observed)
                event["task"][field] = value
                self.assert_refused(self.invoke([event]), "invalid_event")
        self.observed["data"]["observed"]["outcome"] = "accepted"
        self.assert_refused(self.invoke([self.observed]), "invalid_event")

    def test_provenance_channels_and_closed_payloads(self):
        self.assert_valid(self.observed, self.simulated)
        mixed = copy.deepcopy(self.simulated)
        mixed["data"]["observed"] = mixed["data"]["simulated"]
        self.assert_refused(self.invoke([self.observed, mixed]), "invalid_event")
        self.simulated["provenance"] = "observed"
        self.assert_refused(self.invoke([self.observed, self.simulated]), "invalid_event")
        self.assert_refused(self.invoke([dict(self.observed, schema_version="2.0.0")]), "invalid_event")
        self.assert_refused(self.invoke([self.observed], dict(self.context, schema_version="2.0.0")),
                            "invalid_context")
        self.assert_refused(self.invoke([dict(self.observed, dataset="live")]), "live_dataset_refused")
        self.assert_refused(self.invoke([self.observed], dict(self.context, dataset="live")),
                            "live_dataset_refused")

    def test_fifteen_normalized_types(self):
        outcome = {"outcome": "interrupted"}
        skill = {"skill_id": "synthetic.skill"}
        review = {"review_id": REVIEW}
        scenarios = {
            "session_started": ("observed", {"runtime": "codex_cli"}),
            "session_ended": ("observed", outcome),
            "turn_started": ("observed", {"initiator": "human"}),
            "turn_completed": ("observed", outcome),
            "tool_outcome": ("observed", dict(outcome, tool_id="fixture-tool")),
            "skill_invoked": ("observed", skill),
            "skill_loaded": ("observed", skill),
            "skill_use_inferred": ("inferred", dict(skill, basis="tool_metadata")),
            "interaction_observed": ("observed", {"interaction": "human_input"}),
            "human_correction": ("human_feedback", {"target": "output"}),
            "human_approval": ("human_feedback", {"target": "plan"}),
            "review_requested": ("observed", review),
            "review_result": ("observed", dict(review, outcome="findings")),
            "review_resolved": ("observed", dict(review, outcome="addressed")),
            "resource_sample": ("simulated", self.simulated["data"]["simulated"]),
        }
        self.assertEqual(set(scenarios), set(self.grant["event_types"]))
        for event_type, (provenance, data) in scenarios.items():
            with self.subTest(event_type=event_type):
                event = dict(self.observed, event_type=event_type, provenance=provenance,
                             data={provenance: data})
                if event_type.startswith("session_"):
                    event["turn_id"] = None
                self.assert_valid(event)
        wrong_channel = dict(self.observed, event_type="human_approval", data={"observed": {"target": "plan"}})
        self.assert_refused(self.invoke([wrong_channel]), "invalid_event")

    def test_missing_measurement_is_distinct_from_zero(self):
        self.assert_valid(self.observed, self.simulated)
        sample = self.simulated["data"]["simulated"]
        sample["measurement"] = {"omission": "not_observed"}
        self.assert_valid(self.observed, self.simulated)
        for invalid in ({}, {"value": -1}, {"value": 1.0}, {"value": False},
                        {"value": 0, "omission": "not_observed"}):
            with self.subTest(invalid=invalid):
                sample["measurement"] = invalid
                self.assert_refused(self.invoke([self.observed, self.simulated]), "invalid_event")
        sample["measurement"] = {"value": 0}
        sample["unit"] = "bytes"
        self.assert_refused(self.invoke([self.observed, self.simulated]), "resource_unit_mismatch")

    def test_consent_must_match_project_collector_policy_category_and_access(self):
        for field, value in [("project_id", OTHER_PROJECT), ("consent_ref", OTHER_PROJECT),
                             ("collector", {"id": self.observed["collector"]["id"], "version": "1.0.1"}),
                             ("policy_sha256", fingerprint(b"different policy")), ("access", "controlled")]:
            with self.subTest(field=field):
                self.assert_refused(self.invoke([dict(self.observed, **{field: value})]), "consent_mismatch")
        self.grant["event_types"] = ["review_requested"]
        self.assert_refused(self.invoke([self.observed]), "consent_mismatch")
        self.grant["event_types"] = ["turn_completed"]
        self.grant["status"] = "revoked"
        self.assert_refused(self.invoke([self.observed]), "consent_revoked")
        self.context["grants"] = []
        self.assert_refused(self.invoke([self.observed]), "consent_mismatch")

    def test_consent_window_recording_observation_and_retention(self):
        for change in [
            {"recorded_at": "2026-11-30T12:00:00.000001Z"},
            {"recorded_at": "2026-11-28T12:00:00Z"},
            {"observation_time": {"at": "2026-11-28T11:59:00Z"}},
            {"observation_time": {"at": "2026-11-30T12:01:00Z"}},
        ]:
            with self.subTest(change=change):
                self.assert_refused(self.invoke([dict(self.observed, **change)]), "event_time_outside_consent")
        self.assert_refused(self.invoke([dict(self.observed, retention_until="2026-12-03T00:00:00Z")]),
                            "consent_mismatch")
        self.context["as_of"] = self.grant["retention_until"]
        self.assert_refused(self.invoke([self.observed]), "retention_expired")

    def test_context_has_no_ambiguous_grants(self):
        self.context["grants"].append(dict(self.grant, status="revoked"))
        self.assert_refused(self.invoke([self.observed]), "consent_ambiguous")

    def test_consent_category_arrays_reject_excess_and_duplicates(self):
        context_path = self.root / "malformed-context.json"
        self.grant["event_types"] = [{"unexpected": index} for index in range(5000)]
        context_path.write_bytes(exact_bytes(self.context))
        event_path = FIXTURES / "observed.json"
        self.assert_refused(self.run_cli("validate", "--context", context_path, event_path, timeout=4),
                            "invalid_context")
        self.grant["event_types"] = ["turn_completed", "turn_completed"]
        self.assert_refused(self.invoke([self.observed]), "invalid_context")

    def test_nested_malformed_categories_refuse_with_json(self):
        def nested(value):
            for _ in range(500):
                value = {"nested": value}
            return value

        context_path = self.root / "nested-context.json"
        self.grant["event_types"] = [nested(0), nested(1)]
        context_path.write_text(json.dumps(self.context, separators=(",", ":")), encoding="utf-8")
        self.assert_refused(self.run_cli("validate", "--context", context_path, FIXTURES / "observed.json"),
                            "invalid_context")

    def test_evidence_metadata_is_not_dereferenced_or_exported_with_locators(self):
        self.observed["evidence"] = [
            {"key": {"project_id": OTHER_PROJECT, "evidence_sha256": fingerprint(b"evidence")},
             "artifact": {"id": "output", "type": "test", "sha256": fingerprint(b"artifact")},
             "locator": str(self.root / "absent")}
        ]
        self.assert_valid(self.observed)
        self.assert_refused(self.invoke([self.observed], command="check-public-export", approve=True),
                            "export_locator_refused", "eligible")
        del self.observed["evidence"][0]["locator"]
        self.assertEqual(self.invoke([self.observed], command="check-public-export", approve=True),
                         (0, {"eligible": True, "diagnostics": []}))
        self.observed["access"] = self.grant["access"] = "controlled"
        self.assert_refused(self.invoke([self.observed], command="check-public-export", approve=True),
                            "export_access_refused", "eligible")

    def test_public_export_rejects_decoded_secret_canaries_and_never_echoes_them(self):
        pattern_canary = "ghp_" + "syntheticcanary".ljust(36, "z")
        event = dict(self.observed, event_type="skill_invoked", data={"observed": {"skill_id": pattern_canary}})
        raw = exact_bytes(event).replace(pattern_canary.encode(), b"\\u0067" + pattern_canary[1:].encode())
        report = self.invoke([raw], command="check-public-export", approve=True)
        self.assert_refused(report, "export_secret_detected", "eligible")
        self.assertNotIn(pattern_canary[4:], str(report))
        private_canary = "PRIVATE-RESEARCH-CANARY"
        event["data"]["observed"][private_canary] = {"prompt": private_canary}
        report = self.invoke([event], command="check-public-export", approve=True)
        self.assert_refused(report, "invalid_event", "eligible")
        self.assertNotIn(private_canary, str(report))
        bad_key = b'{"PRIVATE-RESEARCH-CANARY":0,"PRIVATE-RESEARCH-CANARY":1}'
        report = self.invoke([bad_key])
        self.assert_refused(report, "event_input_invalid")
        self.assertNotIn(private_canary, str(report))

    def test_public_export_refuses_token_shaped_identifiers(self):
        canaries = ("github_pat_" + "a" * 22 + "_" + "b" * 59, "npm_" + "a" * 36)
        for index, canary in enumerate(canaries):
            with self.subTest(case=index):
                event = dict(self.observed, event_type="skill_invoked",
                             data={"observed": {"skill_id": "fixture." + canary}})
                self.assert_valid(event)
                report = self.invoke([event], command="check-public-export", approve=True)
                self.assert_refused(report, "export_secret_detected", "eligible")
                self.assertNotIn(canary, str(report))

    def test_bounds_nonregular_inputs_and_argument_errors(self):
        event = exact_bytes(self.observed)
        context = exact_bytes(self.context)
        self.assertEqual(self.invoke([event.ljust(64 * 1024)], context.ljust(1024 * 1024))[0], 0)
        self.assert_refused(self.invoke([event.ljust(64 * 1024 + 1)]), "event_input_limit")
        self.assert_refused(self.invoke([event], context.ljust(1024 * 1024 + 1)), "context_input_limit")
        nonexistent = self.root / "PRIVATE-PATH-CANARY"
        self.assert_refused(self.run_cli("validate", "--context", FIXTURES / "context.json",
                                       *([nonexistent] * 1025)), "event_count_limit")
        self.assertEqual(self.run_cli("validate", "--context", FIXTURES / "context.json",
                                      *([FIXTURES / "observed.json"] * 1024))[1]["event_count"], 1)
        fifo = self.root / "events.fifo"
        os.mkfifo(fifo)
        self.assert_refused(self.run_cli("validate", "--context", FIXTURES / "context.json", fifo),
                            "event_input_invalid")
        status, report = self.run_cli("validate", "--PRIVATE-PATH-CANARY", nonexistent)
        self.assertEqual(status, 2)
        self.assertNotIn("PRIVATE-PATH-CANARY", str(report))
        self.assertEqual(report["diagnostics"], [{"code": "invalid_arguments", "location": "arguments"}])


if __name__ == "__main__":
    unittest.main()
