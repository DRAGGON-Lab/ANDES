"""Replay independently pinned v1 handoffs against fresh checkout observations."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import test_task_lifecycle as lifecycle

digest = lifecycle.digest


def write_json(path, value):
    path.write_text(json.dumps(value))
    return path


class TransferFixture:
    def __init__(self, owner, *, extra_hard_gate=False):
        self.fx = lifecycle.TaskContractLifecycle()
        self.fx.setUp()
        owner.addCleanup(self.fx.doCleanups)
        self.original = self.fx.project
        self.root = self.fx.root
        (self.original / "Makefile").write_text("smoke:\n")
        self.fx.packet_pin = self.orient()
        self.fx.task["criteria"].append({
            "id": "prepare-criterion", "condition": "Record the selected preparation observation.",
            "gate": "soft", "checks": [{"id": "prepare", "purpose": "check", "evidence_type": "measurement",
                                       "dimensions": ["functional_correctness"]}],
        })
        for outcome in ("failed", "partial", "not_run"):
            check = "optional-" + outcome.replace("_", "-")
            self.fx.task["criteria"].append({
                "id": check + "-criterion", "condition": "Preserve an optional observation.",
                "gate": "soft", "checks": [{"id": check, "purpose": "check", "evidence_type": "measurement",
                                           "dimensions": ["functional_correctness"]}],
            })
        if extra_hard_gate:
            self.fx.task["criteria"].append({
                "id": "other-hard-criterion", "condition": "Require separate prior evidence.",
                "gate": "hard", "checks": [{"id": "other-hard", "purpose": "check",
                                           "evidence_type": "measurement",
                                           "dimensions": ["functional_correctness"]}],
            })
        _, self.selected, self.completed_pin = self.fx.selected_measurement("prepare")
        self.completed_output = Path(str(self.selected[-1]).split("=", 1)[1])
        self.completed_receipt = self.selected[3]
        assessment = json.loads(self.selected[5].read_bytes())
        self.reference = assessment["dimensions"]["functional_correctness"]["evidence"][0]
        self.old = deepcopy(self.fx.context)

    def orient(self):
        return self.fx.orient("--source", "GNUmakefile")

    def fake_interruption(self):
        attempt = {key: self.old[key] for key in ("source", "inputs", "contract_sha256", "project_id", "task_id")}
        attempt.update(schema_version="1.0.0", kind="attempt", attempt_id="interrupted-fixture",
                       owner=self.old["owner"], outcome="interrupted", reason="Synthetic interruption.")
        attempt_path = write_json(self.root / "interrupted-attempt.json", attempt)
        receipt = {key: value for key, value in attempt.items() if key not in {"owner", "reason"}}
        receipt.update(kind="evidence_receipt", attempt_sha256=digest(attempt_path), producer=self.old["owner"],
                       check_id="smoke", criteria=["smoke-criterion"], evidence_type="measurement",
                       purpose="check", observed_at="2026-12-01T00:00:00Z", method="Synthetic measurement",
                       environment={"sha256": "4" * 64, "tools": {}}, outputs=[], limitations=[])
        return attempt_path, write_json(self.root / "interrupted-receipt.json", receipt)

    def prepare(self, interruption=None):
        fx = self.fx
        self.attempt, self.receipt = interruption or self.fake_interruption()
        self.action = self.root / "action.json"
        executable = Path("/usr/bin/true")
        self.action_data = {"check_id": "smoke", "argv": [str(executable)],
                            "executable_sha256": digest(executable),
                            "scope": {"permissions": ["local-test"], "write_paths": [],
                                      "limits": {"wall_seconds": 3}}}
        write_json(self.action, self.action_data)
        details = {
            "summary": "Repeat the interrupted smoke measurement.", "completed_work": ["Reviewed preparation."],
            "changed_artifacts": [self.reference], "evidence": [self.reference],
            "decisions": [{"decision": "Reuse the prepared fixture.", "provenance": self.reference}],
            "blockers": [], "omitted_checks": [{"check_id": "smoke", "reason": "Interrupted before completion."}],
            "prerequisites": [], "human_gates": [],
        }
        self.handoff = self.root / "handoff.json"
        self.details = write_json(self.root / "handoff-details.json", details)
        write_json(fx.operator, self.old)
        decision = self.invoke(fx.evidence_cli("handoff", *self.interruption_flags(),
                                               "--details", self.details, "--output", self.handoff))
        assert decision[0] == 0 and decision[1]["handoff_sha256"] == digest(self.handoff), decision
        self.old["handoff_approval"] = {"handoff_sha256": digest(self.handoff),
                                         "provenance": "Synthetic operator approval."}
        self.old_path = write_json(self.root / "prior-authority.json", self.old)

        self.sender_packet = fx.packet.read_bytes()
        fx.project = self.root / "receiving-checkout"
        shutil.copytree(self.original, fx.project)
        fx.packet_pin = self.orient()
        fx.candidate.unlink()
        fx.context["previous_contract_sha256"] = self.old["contract_sha256"]
        fx.context["owner"] = {"id": "receiving-agent", "type": "agent"}
        fx.context["execution_grant"]["id"] = "receiving-grant"
        fx.context["checks"] = {}
        fx.task["owner"] = fx.context["owner"]
        fx.task["grant"]["authorization_id"] = "receiving-grant"
        fx.run_cli("propose")
        fx.context["contract_sha256"] = digest(fx.candidate)
        fx.context["revision_approval"] = {"prior_sha256": self.old["contract_sha256"],
                                           "new_sha256": fx.context["contract_sha256"],
                                           "provenance": "Synthetic exact transfer approval."}
        fx.run_cli("freeze")
        self.approval = self.root / "command-approval.json"
        self.write_approval()

    def write_approval(self):
        write_json(self.fx.operator, self.fx.context)
        write_json(self.approval, {**self.action_data, "context_sha256": digest(self.fx.operator),
                                   "checkout": str(self.fx.project), "origin": str(self.original)})

    @staticmethod
    def invoke(command):
        result = subprocess.run(command, capture_output=True, timeout=15)
        return result.returncode, json.loads(result.stdout)

    def interruption_flags(self):
        return ("--action", self.action, "--interrupted-attempt", self.attempt, "--interrupted-receipt", self.receipt)

    def select_negative(self, check, outcome, *, matching_attempt=True):
        attempt = json.loads(self.attempt.read_bytes())
        attempt.update(attempt_id="attempt-" + check, outcome=outcome if matching_attempt else "not_run")
        attempt_path = write_json(self.root / (check + "-attempt.json"), attempt)
        receipt = json.loads(self.receipt.read_bytes())
        receipt.update(attempt_id=attempt["attempt_id"], attempt_sha256=digest(attempt_path),
                       check_id=check, criteria=[check + "-criterion"], outcome=outcome)
        expected = {field: receipt[field] for field in ("method", "environment", "producer", "outputs")}
        if outcome == "not_run":
            receipt.pop("method")
            receipt.pop("environment")
            receipt["omission_reason"] = "Synthetic optional check was not run."
        receipt_path = write_json(self.root / (check + "-receipt.json"), receipt)
        expected.update(receipt_sha256=digest(receipt_path), attempt_sha256=digest(attempt_path))
        self.old["checks"][check] = expected
        write_json(self.old_path, self.old)
        self.selected.extend(["--record", attempt_path, "--record", receipt_path])
        return expected["receipt_sha256"]

    def verify_successor(self, resumed):
        fx = self.fx
        bundle = fx.store / resumed["attempt_id"]
        receipt_path = bundle / "receipt.json"
        receipt = json.loads(receipt_path.read_bytes())
        pin = digest(receipt_path)
        fx.context["checks"]["smoke"] = {
            "receipt_sha256": pin, "attempt_sha256": digest(bundle / "attempt.json"),
            **{field: receipt[field] for field in ("method", "environment", "producer", "outputs")},
        }
        assessment = json.loads(self.selected[5].read_bytes())
        assessment["contract_sha256"] = fx.context["contract_sha256"]
        reference = assessment["dimensions"]["functional_correctness"]["evidence"][0]
        reference.pop("artifact", None)
        reference["evidence_sha256"] = pin
        assessment_path = write_json(self.root / "successor-assessment.json", assessment)
        flags = ["--record", bundle / "attempt.json", "--record", receipt_path,
                 "--record", self.attempt, "--record", assessment_path]
        for output in receipt["outputs"]:
            name = output["id"]
            extension = ".json" if name == "environment" else ".log"
            flags.extend(["--artifact", f"{pin}:{name}={bundle / (name + extension)}"])
        return fx.verify(flags, 0)

    def resume(self):
        return self.invoke(self.fx.evidence_cli("resume", "--handoff", self.handoff, "--handoff-context",
                                                self.old_path, "--approval", self.approval,
                                                *self.interruption_flags(), *self.selected))


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.handoff = TransferFixture(self)
        self.handoff.prepare()

    def refusal(self, code):
        rc, report = self.handoff.resume()
        self.assertEqual(rc, 1, report)
        self.assertIn(code, {item["code"] for item in report["diagnostics"]})
        self.assertFalse(list(self.handoff.fx.store.glob("resume-*.json")))

    def test_sender_orientation_cannot_claim_the_receivers_action(self):
        transfer = self.handoff
        fx = transfer.fx
        for raw in (transfer.sender_packet, fx.packet.read_bytes()):
            index = json.loads(raw)["index"]
            self.assertIn("make smoke", {item["command"] for item in index["test_commands"]})
            self.assertIn(("source_missing", "GNUmakefile"),
                          {(item["code"], item.get("path")) for item in index["diagnostics"]})

        # The exact preparation receipt still earns credit when checked against a fresh packet.
        status, result = transfer.invoke(fx.evidence_cli(
            "verify", "--context", transfer.old_path, *transfer.selected))
        self.assertEqual(status, 1, result)
        self.assertEqual({item["code"] for item in result["diagnostics"]}, {"missing_required_check"})
        preparation = next(item for item in result["history"] if item["sha256"] == transfer.completed_pin)
        self.assertTrue(preparation["credit"])

        # Use the true digest of the sender's packet to exercise freshness, rather than pin rejection.
        store_before = sorted(fx.store.iterdir())
        fx.packet.write_bytes(transfer.sender_packet)
        fx.packet_pin = digest(fx.packet)
        self.refusal("stale_orientation")
        self.assertEqual(sorted(fx.store.iterdir()), store_before)

    def test_owner_and_approval_conflicts_block_before_claim(self):
        transfer = self.handoff
        original = deepcopy(transfer.old)
        transfer.old["owner"]["id"] = "conflicting-owner"
        write_json(transfer.old_path, transfer.old)
        self.refusal("handoff_owner_conflict")

        transfer.old = deepcopy(original)
        transfer.old.pop("handoff_approval")
        write_json(transfer.old_path, transfer.old)
        self.refusal("handoff_approval_required")
        write_json(transfer.old_path, original)

        approval = transfer.fx.context.pop("revision_approval")
        transfer.write_approval()
        self.refusal("revision_approval_required")
        transfer.fx.context["revision_approval"] = approval
        transfer.write_approval()

        transfer.action.write_bytes(transfer.action.read_bytes() + b" ")
        self.refusal("handoff_action_pin_mismatch")

    def test_stale_evidence_and_unmet_prerequisite_block_resume(self):
        transfer = self.handoff
        original = transfer.completed_output.read_bytes()
        transfer.completed_output.write_bytes(b"stale preparation artifact\n")
        self.refusal("handoff_required_evidence_not_current")
        transfer.completed_output.write_bytes(original)

        packet = json.loads(transfer.handoff.read_bytes())
        packet["prerequisites"] = [{"project_id": transfer.old["project_id"], "task_id": "awaiting-prerequisite",
                                    "contract_sha256": "7" * 64}]
        write_json(transfer.handoff, packet)
        transfer.old["handoff_approval"]["handoff_sha256"] = digest(transfer.handoff)
        write_json(transfer.old_path, transfer.old)
        self.refusal("handoff_blocked")

    def test_stale_decision_provenance_blocks_resume(self):
        transfer = self.handoff
        packet = json.loads(transfer.handoff.read_bytes())
        packet["decisions"][0]["provenance"]["evidence_sha256"] = "8" * 64
        write_json(transfer.handoff, packet)
        transfer.old["handoff_approval"]["handoff_sha256"] = digest(transfer.handoff)
        write_json(transfer.old_path, transfer.old)
        self.refusal("handoff_unresolved_evidence")

    def test_missing_unrelated_hard_gate_blocks_resume(self):
        self.handoff = TransferFixture(self, extra_hard_gate=True)
        self.handoff.prepare()
        self.refusal("missing_required_check")

    def test_failed_evidence_selected_for_next_action_blocks_resume(self):
        self.handoff.select_negative("smoke", "failed")
        self.refusal("handoff_required_evidence_not_current")

    def test_inconsistent_omission_does_not_validate(self):
        self.handoff.select_negative("optional-failed", "failed", matching_attempt=False)
        self.refusal("receipt_wrong_attempt")

    @unittest.skipUnless(sys.platform == "darwin", "macOS host containment")
    def test_valid_transfer_creates_fresh_linked_attempt_and_consumes_handoff(self):
        transfer = self.handoff
        negative = {outcome: transfer.select_negative("optional-" + outcome.replace("_", "-"), outcome)
                    for outcome in ("failed", "partial", "not_run")}
        rc, report = transfer.resume()
        self.assertEqual(rc, 0, report)
        attempt = json.loads((transfer.fx.store / report["attempt_id"] / "attempt.json").read_bytes())
        if report["outcome"] == "not_run":
            self.skipTest("Host containment is unavailable in this test environment")
        self.assertEqual(report["outcome"], "succeeded")
        self.assertEqual(report["resumes"], digest(transfer.attempt))
        self.assertEqual(attempt["resumes"], digest(transfer.attempt))
        self.assertEqual(attempt["owner"], transfer.fx.context["owner"])
        self.assertEqual(attempt["contract_sha256"], transfer.fx.context["contract_sha256"])
        self.assertNotEqual(attempt["attempt_id"], json.loads(transfer.attempt.read_bytes())["attempt_id"])
        command = transfer.fx.evidence_cli("verify", "--context", transfer.old_path, *transfer.selected)
        status, prior = transfer.invoke(command)
        self.assertEqual(status, 1, prior)
        self.assertEqual({entry["code"] for entry in prior["diagnostics"]}, {"missing_required_check"})
        history = {entry["sha256"]: entry for entry in prior["history"]}
        for outcome, pin in negative.items():
            self.assertEqual(history[pin]["outcome"], outcome)
            self.assertFalse(history[pin]["credit"])
        self.assertIn("omission_reason", history[negative["not_run"]])
        rc, blocked = transfer.resume()
        self.assertEqual(rc, 1, blocked)
        self.assertIn("handoff_action_already_claimed", {item["code"] for item in blocked["diagnostics"]})
        verified = transfer.verify_successor(report)
        self.assertTrue(verified["review_ready"])
        self.assertTrue(any(row["sha256"] == report["receipt_sha256"] and row["credit"]
                            for row in verified["history"]))


if __name__ == "__main__":
    unittest.main()
