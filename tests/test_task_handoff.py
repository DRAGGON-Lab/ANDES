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
    def __init__(self, owner):
        self.fx = lifecycle.TaskContractLifecycle()
        self.fx.setUp()
        owner.addCleanup(self.fx.doCleanups)
        self.original = self.fx.project
        self.root = self.fx.root
        self.fx.task["criteria"].append({
            "id": "prepare-criterion", "condition": "Record the selected preparation observation.",
            "gate": "soft", "checks": [{"id": "prepare", "purpose": "check", "evidence_type": "measurement",
                                       "dimensions": ["functional_correctness"]}],
        })
        _, self.selected, self.completed_pin = self.fx.selected_measurement("prepare")
        self.completed_output = Path(str(self.selected[-1]).split("=", 1)[1])
        self.completed_receipt = self.selected[3]
        assessment = json.loads(self.selected[5].read_bytes())
        self.reference = assessment["dimensions"]["functional_correctness"]["evidence"][0]
        self.old = deepcopy(self.fx.context)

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

        fx.project = self.root / "receiving-checkout"
        shutil.copytree(self.original, fx.project)
        fx.packet_pin = fx.orient()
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

    @unittest.skipUnless(sys.platform == "darwin", "macOS host containment")
    def test_valid_transfer_creates_fresh_linked_attempt_and_consumes_handoff(self):
        transfer = self.handoff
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
        rc, blocked = transfer.resume()
        self.assertEqual(rc, 1, blocked)
        self.assertIn("handoff_action_already_claimed", {item["code"] for item in blocked["diagnostics"]})


if __name__ == "__main__":
    unittest.main()
