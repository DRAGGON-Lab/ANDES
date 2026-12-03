"""Exercise the offline contract lifecycle with separate operator and producer data."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests/fixtures/task-evidence"
CLI = REPO / "scripts/task_lifecycle.py"
ORIENT = REPO / "scripts/orient_project.py"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TaskContractLifecycle(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.project = self.root / "source"
        self.project.mkdir()
        self.store = self.root / "records"
        self.store.mkdir(mode=0o700)
        (self.project / "README.md").write_text("# Synthetic component\n")
        self.source_file = self.project / "implementation/calculation.txt"
        self.source_file.parent.mkdir()
        self.source_file.write_text("example\n")
        self.inventory = self.root / "source-inventory.json"
        self.inventory.write_text(json.dumps([{"path": "implementation/calculation.txt", "sha256": digest(self.source_file)}]))
        self.packet = self.root / "orientation.json"
        self.operator = self.root / "operator.json"
        self.facts_path = self.root / "facts.json"
        self.candidate = self.root / "candidate.json"
        self.context = json.loads((FIXTURES / "l1-caller-context.json").read_bytes())
        self.context["contract_sha256"] = "0" * 64
        self.context["checks"] = {}
        self.context["minimum_rigour"] = "L0"
        self.context.pop("handoff_approval")
        self.context["source"] = {"kind": "snapshot", "snapshot_sha256": digest(self.inventory)}
        self.packet_pin = self.orient()
        self.facts("l1")

    def orient(self, *extra):
        identity = self.context["source"]
        snapshot_args = (["--snapshot-sha256", identity["snapshot_sha256"]] if
                         "snapshot_sha256" in identity else [])
        packet = subprocess.run(
            [sys.executable, "-B", str(ORIENT), "index", "--project", str(self.project),
             "--project-id", self.context["project_id"], *snapshot_args, *map(str, extra)],
            capture_output=True, check=True, timeout=15)
        self.packet.write_bytes(packet.stdout)
        return digest(self.packet)

    def facts(self, level):
        task = json.loads((FIXTURES / f"{level}-contract.json").read_bytes())
        for field in ("kind", "schema_version", "rigour", "source"):
            del task[field]
        task["inputs"] = deepcopy(self.context["inputs"])
        self.task = task
        self.risks = [{"l1": "bounded-engineering", "l2": "consequential-interface",
                       "l3": "central-scientific-claim"}[level]]
        self.requested = "L0"

    def run_cli(self, step, *, code=0, additional=()):
        self.operator.write_text(json.dumps(self.context))
        self.facts_path.write_text(json.dumps({"risks": self.risks, "requested_rigour": self.requested,
                                              "task": self.task}))
        step_args = ["--output", self.candidate] if step == "propose" else ["--candidate", self.candidate]
        inventory = ["--source-inventory", str(self.inventory)] if "snapshot_sha256" in self.context["source"] else []
        result = subprocess.run(
            [sys.executable, "-B", str(CLI), step, "--project", str(self.project),
             "--orientation", str(self.packet), "--orientation-sha256", self.packet_pin,
             "--context", str(self.operator), "--facts", str(self.facts_path),
             *inventory, "--store", str(self.store),
             *map(str, step_args + list(additional))],
            capture_output=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def refused(self, command, reason, **options):
        result = self.run_cli(command, code=1, **options)
        self.assertIn(reason, {item["code"] for item in result["diagnostics"]})
        return result

    def test_propose_and_freeze_all_four_risk_floors(self):
        for level in ("L0", "L1", "L2", "L3"):
            with self.subTest(level=level):
                self.facts("l1" if level == "L0" else level.lower())
                if level == "L0":
                    self.risks = ["disposable-exploration"]
                    self.task["criteria"] = []
                result = self.run_cli("propose")
                raw = self.candidate.read_bytes()
                contract = json.loads(raw)
                self.assertEqual(contract["rigour"], {"requested": "L0", "required": level})
                self.assertEqual(result["routing"]["risk_floor"], level)
                self.assertEqual(result["contract_sha256"], digest(self.candidate))
                self.context["contract_sha256"] = digest(self.candidate)
                self.assertEqual(self.run_cli("freeze")["status"], "frozen")
                self.assertEqual((self.store / (digest(self.candidate) + ".json")).read_bytes(), raw)
                self.candidate.unlink()

    def test_highest_requested_caller_and_prior_required_levels(self):
        self.facts("l2")
        self.risks = ["bounded-engineering"]
        self.requested = "L2"
        self.assertEqual(self.run_cli("propose")["routing"]["required"], "L2")
        self.candidate.unlink()
        self.requested = "L0"
        self.context["minimum_rigour"] = "L2"
        self.assertEqual(self.run_cli("propose")["routing"]["required"], "L2")
        prior_sha = digest(self.candidate)
        self.context["contract_sha256"] = prior_sha
        self.run_cli("freeze")
        self.context["previous_contract_sha256"] = prior_sha
        self.context["minimum_rigour"] = "L0"
        self.candidate.unlink()
        self.assertEqual(self.run_cli("propose")["routing"]["required"], "L2")

    def test_refuse_stale_orientation_and_out_of_index_snapshot_changes(self):
        # calculation.txt is covered by the explicit snapshot, not orientation discovery.
        self.assertNotIn("implementation/calculation.txt", {item["path"] for item in json.loads(self.packet.read_bytes())
                                          ["index"]["sources"]})
        self.source_file.write_text("different bytes\n")
        self.refused("propose", "source_inventory_mismatch")
        self.source_file.write_text("example\n")
        (self.project / "README.md").write_text("# Changed guidance\n")
        self.refused("propose", "stale_orientation")
        self.assertFalse(self.candidate.exists())

    def test_git_source_and_project_pins_are_independent_of_task_facts(self):
        def git(*args):
            return subprocess.run(["git", "-C", self.project, *args], check=True,
                                  capture_output=True, text=True, timeout=15).stdout.strip()

        git("init")
        git("add", "--", "README.md", "implementation/calculation.txt")
        git("-c", "user.name=Synthetic", "-c", "user.email=fixture@example.invalid",
            "commit", "-m", "Synthetic fixture")
        commit = git("rev-parse", "HEAD")
        self.context["source"] = {"kind": "git", "commit": commit, "dirty_state": "clean"}
        self.packet_pin = self.orient()
        self.context["source"]["commit"] = "a" * 40
        self.refused("propose", "orientation_source_mismatch")
        self.context["source"]["commit"] = commit
        project_id = self.context["project_id"]
        self.context["project_id"] = "97f7b965-2f18-4eec-b29e-b73aba380af4"
        self.refused("propose", "project_id_mismatch")
        self.context["project_id"] = project_id
        self.run_cli("propose")
        self.candidate.unlink()

        # A snapshot adds byte coverage for implementation outside the index.
        self.context["source"]["snapshot_sha256"] = digest(self.inventory)
        self.packet_pin = self.orient()
        self.source_file.write_text("modified\n")
        self.refused("propose", "source_inventory_mismatch")

        self.source_file.unlink()
        self.inventory.write_text(json.dumps([{"path": "implementation/calculation.txt", "deleted": True}]))
        self.context["source"]["snapshot_sha256"] = digest(self.inventory)
        self.packet_pin = self.orient()
        self.refused("propose", "orientation_source_mismatch")
        self.context["source"]["dirty_state"] = "dirty"
        self.run_cli("propose")

    def test_refuse_conflicting_pinned_guidance_and_self_review(self):
        bindings = self.root / "bindings.json"
        bindings.write_text(json.dumps({"README.md": {"sha256": "a" * 64, "category": "normative"}}))
        self.packet_pin = self.orient("--bindings", bindings)
        self.refused("propose", "orientation_authority_conflict", additional=("--bindings", bindings))
        self.packet_pin = self.orient()
        self.facts("l2")
        self.task["reviewer"] = deepcopy(self.task["owner"])
        self.refused("propose", "reviewer_not_independent")

    def test_truncated_orientation_cannot_conceal_bound_authority_conflicts(self):
        docs = self.project / "docs"
        docs.mkdir()
        for index in range(520):
            (docs / f"unavailable-{index:03}.md").symlink_to("../README.md")
        bindings = self.root / "bindings.json"
        bindings.write_text(json.dumps({"README.md": {"sha256": "a" * 64, "category": "normative"}}))
        self.packet_pin = self.orient("--bindings", bindings)
        codes = {item["code"] for item in json.loads(self.packet.read_bytes())["index"]["diagnostics"]}
        self.assertIn("diagnostic_limit", codes)
        self.assertNotIn("trust_digest_mismatch", codes)
        self.refused("propose", "orientation_authority_conflict", additional=("--bindings", bindings))

    def test_authority_conflicts_and_unresolved_risk(self):
        self.task["owner"]["id"] = "other"
        self.refused("propose", "owner_mismatch")
        self.task["owner"]["id"] = self.context["owner"]["id"]
        self.task["grant"]["scope"]["write_paths"].append("other")
        self.refused("propose", "unauthorized_contract_scope")
        self.facts("l1")
        self.task["inputs"] = {}
        self.refused("propose", "frozen_input_mismatch")
        self.facts("l1")
        self.risks.append("unresolved-consequential-risk")
        self.refused("propose", "unresolved_risk")

    def test_exact_packet_control_and_candidate_bytes(self):
        bindings = self.root / "bindings.json"
        bindings.write_text("{}")
        self.packet_pin = self.orient("--bindings", bindings)
        self.refused("propose", "orientation_control_mismatch")
        self.run_cli("propose", additional=("--bindings", bindings))
        self.context["contract_sha256"] = digest(self.candidate)
        self.candidate.write_bytes(self.candidate.read_bytes() + b" ")
        self.refused("freeze", "contract_pin_mismatch", additional=("--bindings", bindings))
        self.context["contract_sha256"] = digest(self.candidate)
        bindings.write_text("{ }\n")
        self.refused("freeze", "orientation_control_mismatch", additional=("--bindings", bindings))
        self.packet.write_bytes(self.packet.read_bytes() + b" ")
        self.refused("freeze", "orientation_pin_mismatch", additional=("--bindings", bindings))

    def test_revision_requires_dual_approval_and_preserves_hard_gates(self):
        self.run_cli("propose")
        prior_sha = digest(self.candidate)
        original = self.candidate.read_bytes()
        self.context["contract_sha256"] = prior_sha
        self.run_cli("freeze")
        self.context["previous_contract_sha256"] = prior_sha
        self.candidate.unlink()
        criteria = deepcopy(self.task["criteria"])
        self.task["criteria"][0]["gate"] = "soft"
        self.refused("propose", "hard_gate_weakened")
        self.task["criteria"] = criteria
        self.context["inputs"]["fixture"] = "2" * 64
        self.task["inputs"]["fixture"] = "2" * 64
        self.run_cli("propose")
        new_sha = digest(self.candidate)
        self.context["contract_sha256"] = new_sha
        self.assertEqual(json.loads(self.candidate.read_bytes())["supersedes"], prior_sha)
        self.refused("freeze", "revision_approval_required")
        self.context["revision_approval"] = {"prior_sha256": prior_sha, "new_sha256": "1" * 64,
                                             "provenance": "Independent synthetic approval."}
        self.refused("freeze", "revision_approval_required")
        self.context["revision_approval"]["new_sha256"] = new_sha
        self.run_cli("freeze")
        self.run_cli("freeze")  # Reapplying the same exact pin preserves both records.
        self.assertEqual((self.store / (prior_sha + ".json")).read_bytes(), original)
        self.assertEqual(digest(self.store / (new_sha + ".json")), new_sha)

    def prepare_capture(self, check_id="smoke", command=("/usr/bin/true",), seconds=3,
                        write_paths=(), artifacts=None):
        if not Path(command[0]).is_file():
            self.skipTest("Synthetic executable is unavailable on this host")
        self.origin = self.root / "original"
        self.origin.mkdir(exist_ok=True)
        self.task["grant"]["scope"]["write_paths"] = list(write_paths)
        self.context["execution_grant"]["scope"]["write_paths"] = list(write_paths)
        if not self.candidate.exists():
            self.run_cli("propose")
            self.context["contract_sha256"] = digest(self.candidate)
            self.run_cli("freeze")
        self.approval_path = self.root / "measurement.json"
        self.approval = {
            "context_sha256": digest(self.operator), "checkout": str(self.project),
            "origin": str(self.origin), "check_id": check_id, "argv": list(command),
            "executable_sha256": digest(Path(command[0])),
            "scope": {"write_paths": list(write_paths), "limits": {"wall_seconds": seconds},
                      "permissions": ["local-test"]},
        }
        if artifacts is not None:
            self.approval["artifacts"] = artifacts

    def evidence_cli(self, action, *flags):
        inventory = ["--source-inventory", str(self.inventory)] if "snapshot_sha256" in self.context["source"] else []
        return [sys.executable, "-B", str(CLI), action, "--project", str(self.project),
                "--orientation", str(self.packet), "--orientation-sha256", self.packet_pin,
                "--context", str(self.operator), *inventory,
                "--store", str(self.store), *map(str, flags)]

    def capture_argv(self):
        self.approval_path.write_text(json.dumps(self.approval))
        return self.evidence_cli("capture", "--approval", self.approval_path)

    def capture(self):
        result = subprocess.run(self.capture_argv(), capture_output=True, timeout=18)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        report = json.loads(result.stdout)
        bundle = self.store / report["attempt_id"]
        attempt = json.loads((bundle / "attempt.json").read_bytes())
        receipt = json.loads((bundle / "receipt.json").read_bytes())
        self.assertEqual(report["attempt_sha256"], digest(bundle / "attempt.json"))
        self.assertEqual(report["receipt_sha256"], digest(bundle / "receipt.json"))
        self.assertEqual(receipt["attempt_sha256"], report["attempt_sha256"])
        self.assertEqual(attempt["outcome"], receipt["outcome"])
        return report, receipt, bundle

    def require_containment(self, report, receipt):
        if report["outcome"] == "not_run":
            self.assertIn("containment", receipt["omission_reason"])
            self.skipTest("Host containment is unavailable in this test environment")

    @unittest.skipUnless(sys.platform == "darwin", "macOS host containment")
    def test_approved_capture_success_failure_timeout_and_fresh_retries(self):
        self.prepare_capture(command=("/usr/bin/awk", 'BEGIN { print "measurement" }'))
        first, receipt, bundle = self.capture()
        self.require_containment(first, receipt)
        self.assertEqual(first["outcome"], "succeeded")
        self.assertEqual(receipt["exit_code"], 0)
        self.assertEqual(json.loads(receipt["method"]), self.approval["argv"])
        self.assertEqual(receipt["environment"]["sha256"], digest(bundle / "environment.json"))
        environment = json.loads((bundle / "environment.json").read_bytes())
        self.assertEqual(environment["executable_sha256"], digest(Path(self.approval["argv"][0])))
        self.assertEqual((bundle / "stdout.log").read_bytes(), b"measurement\n")

        self.approval["argv"][1] = 'BEGIN { for (i=0; i<100000; i++) printf "x" }'
        bounded, receipt, bundle = self.capture()
        self.assertEqual(bounded["outcome"], "succeeded")
        self.assertEqual((bundle / "stdout.log").stat().st_size, 64 * 1024)
        self.assertTrue(any("capture limit" in item for item in receipt["limitations"]))

        self.approval["argv"][1] = "BEGIN {exit 7}"
        failed, receipt, _ = self.capture()
        self.assertEqual((failed["outcome"], receipt["exit_code"]), ("failed", 7))

        executable = Path("/bin/sleep")
        self.approval["argv"] = [str(executable), "8"]
        self.approval["executable_sha256"] = digest(executable)
        self.approval["scope"]["limits"]["wall_seconds"] = 1
        timed_out, receipt, _ = self.capture()
        self.assertEqual(timed_out["outcome"], "timed_out")
        self.assertLess(receipt["exit_code"], 0)
        self.assertEqual(len({report["attempt_id"] for report in (first, failed, timed_out)}), 3)

    @unittest.skipUnless(sys.platform == "darwin", "macOS host containment")
    def test_replaced_executable_cannot_run_under_original_approval(self):
        executable = self.root / "synthetic-command"
        replacement = self.root / "synthetic-replacement"
        executable.write_bytes(Path("/usr/bin/true").read_bytes())
        replacement.write_bytes(Path("/usr/bin/false").read_bytes())
        for path in (executable, replacement):
            path.chmod(0o700)
            subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(path)],
                           check=True, capture_output=True, timeout=8)
        replacement_pin = digest(replacement)
        self.prepare_capture(command=(str(executable),))
        command = self.capture_argv()
        shim = """
import os
import sys
sys.path.insert(0, sys.argv.pop(1))
replacement = sys.argv.pop(1)
import task_capture
import task_lifecycle
launch = task_capture.run_measurement
def swap(root, argv, seconds, profile):
    os.replace(replacement, argv[0])
    return launch(root, argv, seconds, profile)
task_capture.run_measurement = swap
sys.exit(task_lifecycle.main())
"""
        result = subprocess.run([sys.executable, "-B", "-c", shim, str(CLI.parent),
                                 str(replacement), *command[3:]], capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertEqual(digest(executable), replacement_pin)
        report = json.loads(result.stdout)
        bundle = self.store / report["attempt_id"]
        receipt = json.loads((bundle / "receipt.json").read_bytes())
        self.assertEqual(report["outcome"], "not_run", receipt)
        self.assertIn("executable identity", receipt["omission_reason"])
        self.assertNotIn("environment", receipt)
        self.assertFalse((bundle / "environment.json").exists())

    @unittest.skipUnless(sys.platform == "darwin", "macOS host containment")
    def test_command_diagnostics_never_relabel_an_executed_failure(self):
        fake = 'BEGIN { print "sandbox-exec: sandbox_apply: synthetic" > "/dev/stderr"; exit 71 }'
        self.prepare_capture(command=("/usr/bin/awk", fake))
        control = self.approval["argv"][1]
        self.approval["argv"][1] = 'BEGIN { print "control" }'
        report, receipt, _ = self.capture()
        self.require_containment(report, receipt)
        self.approval["argv"][1] = control
        report, receipt, bundle = self.capture()
        self.assertEqual(report["outcome"], "failed")
        self.assertEqual(receipt["exit_code"], 71)
        self.assertIn(b"sandbox-exec: sandbox_apply: synthetic", (bundle / "stderr.log").read_bytes())

    @unittest.skipUnless(sys.platform == "darwin", "macOS host containment")
    def test_artifact_selection_and_host_write_scope(self):
        (self.project / "out").mkdir()
        self.packet_pin = self.orient()
        self.prepare_capture(command=("/usr/bin/awk", 'BEGIN { print "result" > "out/result.txt" }'),
                             write_paths=("out/result.txt",), artifacts={"result": "out/result.txt"})
        report, receipt, bundle = self.capture()
        self.require_containment(report, receipt)
        self.assertEqual(report["outcome"], "succeeded")
        self.assertEqual((bundle / "result.artifact").read_bytes(), b"result\n")
        self.assertIn({"id": "result", "type": "artifact", "sha256": digest(bundle / "result.artifact")},
                      receipt["outputs"])

        # Reorient after the authorized write. Its destination is the only writable site.
        self.packet_pin = self.orient()
        self.approval["argv"][1] = 'BEGIN { print "did not create an artifact" }'
        partial, receipt, bundle = self.capture()
        self.assertEqual(partial["outcome"], "partial")
        self.assertFalse((bundle / "result.artifact").exists())
        self.assertTrue(any("unchanged" in item for item in receipt["limitations"]))
        sibling = self.origin / "forbidden.txt"
        self.approval["argv"][1] = f'BEGIN {{ print "blocked" > "{sibling}" }}'
        failed, _, _ = self.capture()
        self.assertEqual(failed["outcome"], "failed")
        self.assertFalse(sibling.exists())
        sibling.write_text("private-canary\n")
        cat = Path("/bin/cat")
        self.approval["argv"] = [str(cat), str(sibling)]
        self.approval["executable_sha256"] = digest(cat)
        failed, _, bundle = self.capture()
        self.assertEqual(failed["outcome"], "failed")
        self.assertEqual((bundle / "stdout.log").read_bytes(), b"")
        self.assertEqual(sibling.read_text(), "private-canary\n")

        target = self.project / "out/result.txt"
        target.unlink()
        self.packet_pin = self.orient()
        link = Path("/bin/ln")
        # /bin/ln has multiple links and is excluded by executable intake.
        # Exercise the same sandbox profile directly to keep the file-link control covered.
        script = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from task_measurement import SANDBOX, ENV, sandbox_profile
import subprocess
link, source, target = map(Path, sys.argv[2:])
policy = sandbox_profile(link, [source], [target])
sys.exit(subprocess.run([SANDBOX, "-p", policy, str(link), str(source), str(target)],
                        env=ENV, check=False).returncode)
"""
        control = subprocess.run([sys.executable, "-B", "-c", script, str(CLI.parent),
                                  str(link), str(sibling), str(target)], capture_output=True, timeout=5)
        self.assertEqual(control.returncode, 1, control.stderr)
        self.assertFalse(target.exists())
        self.assertEqual(sibling.read_text(), "private-canary\n")

    @unittest.skipUnless(sys.platform == "darwin", "macOS host containment")
    def test_interrupted_capture_and_process_group_cleanup(self):
        self.prepare_capture(command=("/bin/sleep", "12"), seconds=10)
        probe_executable = Path("/usr/bin/true")
        self.approval["argv"] = [str(probe_executable)]
        self.approval["executable_sha256"] = digest(probe_executable)
        baseline, receipt, _ = self.capture()
        self.require_containment(baseline, receipt)
        executable = Path("/bin/sleep")
        self.approval["argv"] = [str(executable), "12"]
        self.approval["executable_sha256"] = digest(executable)

        with subprocess.Popen(self.capture_argv(), stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            deadline = time.monotonic() + 5
            child = None
            try:
                while time.monotonic() < deadline and child is None:
                    listed = subprocess.run(["/bin/ps", "-ax", "-o", "pid=,ppid=,comm="],
                                            capture_output=True, text=True, check=True, timeout=2)
                    for row in listed.stdout.splitlines():
                        pid, parent, *command = row.split()
                        if parent == str(process.pid) and "sleep" in " ".join(command):
                            child = int(pid)
                            break
                    time.sleep(0.02)
                self.assertIsNotNone(child, "Approved sleep never became active")
                process.send_signal(signal.SIGTERM)
                stdout, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 0, stderr)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.communicate(timeout=5)
        report = json.loads(stdout)
        self.assertEqual(report["outcome"], "interrupted")
        self.assertTrue((self.store / report["attempt_id"] / "receipt.json").is_file())
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    def test_deny_unbound_measurement_and_record_typed_observations(self):
        self.facts("l2")
        self.task["criteria"].append({
            "id": "understanding-criterion", "condition": "Store an independently supplied observation.",
            "gate": "soft", "checks": [
                {"id": "understanding", "purpose": "human_understanding", "evidence_type": "human_attestation",
                 "dimensions": ["human_understanding"]},
            ],
        })
        self.prepare_capture()
        self.approval["context_sha256"] = "1" * 64
        result = subprocess.run(self.capture_argv(), capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["diagnostics"][0]["code"], "measurement_approval_mismatch")
        self.assertEqual(len(list(self.store.iterdir())), 1)
        attempt_path, receipt_path = self.root / "attempt.json", self.root / "receipt.json"
        for outcome, check_id, criterion, evidence_type, purpose in (
            ("partial", "second-review", "second-review-criterion", "review", "independent_review"),
            ("not_run", "smoke", "smoke-criterion", "measurement", "check"),
            ("succeeded", "understanding", "understanding-criterion", "human_attestation", "human_understanding"),
        ):
            attempt = {key: self.context[key] for key in ("project_id", "task_id", "contract_sha256",
                                                          "source", "inputs")}
            attempt.update(kind="attempt", schema_version="1.0.0", attempt_id="typed-" + outcome.replace("_", "-"),
                           owner=self.context["owner"], outcome=outcome, reason="Synthetic observation.")
            attempt_path.write_text(json.dumps(attempt))
            receipt = {key: attempt[key] for key in ("project_id", "task_id", "contract_sha256", "source",
                                                    "inputs", "attempt_id", "outcome", "schema_version")}
            receipt.update(kind="evidence_receipt", attempt_sha256=digest(attempt_path), check_id=check_id,
                           criteria=[criterion], evidence_type=evidence_type, purpose=purpose,
                           observed_at="2026-12-01T00:00:00Z", limitations=[], outputs=[],
                           producer=self.context["owner"] if outcome == "not_run" else self.task["reviewer"])
            if outcome != "not_run":
                receipt.update(method="Synthetic reading", environment={"sha256": "1" * 64, "tools": {}})
            else:
                receipt["omission_reason"] = "No command was selected."
            receipt_path.write_text(json.dumps(receipt))
            result = subprocess.run(self.evidence_cli("record", "--attempt", attempt_path,
                                                      "--receipt", receipt_path), capture_output=True, timeout=8)
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            report = json.loads(result.stdout)
            self.assertEqual(report["outcome"], outcome)
            bundle = self.store / attempt["attempt_id"]
            self.assertEqual((bundle / "attempt.json").read_bytes(), attempt_path.read_bytes())
            self.assertEqual((bundle / "receipt.json").read_bytes(), receipt_path.read_bytes())
        records = [item for outcome in ("partial", "not-run", "succeeded")
                   for filename in ("attempt.json", "receipt.json")
                   for item in ("--record", self.store / ("typed-" + outcome) / filename)]
        history = self.verify(records, 1)["history"]
        self.assertEqual({item["outcome"] for item in history}, {"partial", "not_run", "succeeded"})
        self.assertFalse(any(item["credit"] for item in history))
        self.assertTrue(any(item.get("omission_reason") == "No command was selected." for item in history))


    def selected_measurement(self, check_id="smoke", producer=None):
        if not self.candidate.exists():
            self.run_cli("propose")
            self.context["contract_sha256"] = digest(self.candidate)
            self.run_cli("freeze")
        fixture = self.root / "measurement-fixture"
        fixture.mkdir()
        attempt_path, receipt_path = fixture / "attempt.json", fixture / "receipt.json"
        artifact_path, assessment_path = fixture / "output.txt", fixture / "assessment.json"
        attempt = json.loads((FIXTURES / "l1-attempt.json").read_bytes())
        current = {key: deepcopy(self.context[key]) for key in ("project_id", "task_id", "contract_sha256",
                                                                 "source", "inputs")}
        attempt.update(current, owner=self.context["owner"])
        attempt_path.write_text(json.dumps(attempt))
        receipt = json.loads((FIXTURES / "l1-check.json").read_bytes())
        receipt.update(current, attempt_id=attempt["attempt_id"], attempt_sha256=digest(attempt_path),
                       check_id=check_id, criteria=[check_id + "-criterion"])
        if producer:
            receipt.update(producer=producer, evidence_type="review", purpose="independent_review",
                           check_id=check_id, criteria=[check_id + "-criterion"])
        artifact_path.write_bytes(b"synthetic output\n")
        receipt["outputs"][0]["sha256"] = digest(artifact_path)
        receipt_path.write_text(json.dumps(receipt))
        pin = digest(receipt_path)
        self.context["checks"] = {
            check_id: {"receipt_sha256": pin, "attempt_sha256": digest(attempt_path),
                       **{name: receipt[name] for name in ("method", "environment", "producer", "outputs")}}
        }
        assessment = json.loads((FIXTURES / "l1-assessment.json").read_bytes())
        assessment["contract_sha256"] = self.context["contract_sha256"]
        assessment["dimensions"]["functional_correctness"]["evidence"][0]["evidence_sha256"] = pin
        assessment_path.write_text(json.dumps(assessment))
        flags = ["--record", attempt_path, "--record", receipt_path, "--record", assessment_path,
                 "--artifact", f"{pin}:{receipt['outputs'][0]['id']}={artifact_path}"]
        return artifact_path, flags, pin

    def verify(self, flags, status):
        self.operator.write_text(json.dumps(self.context))
        result = subprocess.run(self.evidence_cli("verify", *flags), capture_output=True, timeout=15)
        self.assertEqual(result.returncode, status, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def test_verify_exact_artifact_then_remove_credit_when_bytes_change(self):
        artifact, flags, pin = self.selected_measurement()
        result = self.verify(flags, 0)
        self.assertTrue(result["review_ready"])
        self.assertFalse(result["human_accepted"])
        self.assertIsNone(result["resume_ready"])
        self.assertEqual(result["quality"]["functional_correctness"]["status"], "pass")
        self.assertEqual(len(result["quality"]), 6)
        self.assertTrue(next(item for item in result["history"] if item["sha256"] == pin)["credit"])

        artifact.write_bytes(b"tampered bytes\n")
        result = self.verify(flags, 1)
        self.assertFalse(result["review_ready"])
        self.assertIn("artifact_digest_mismatch", {item["code"] for item in result["diagnostics"]})
        self.assertEqual(result["quality"]["functional_correctness"]["status"], "not_run")
        receipt = next(item for item in result["history"] if item["sha256"] == pin)
        self.assertEqual((receipt["outcome"], receipt["freshness"], receipt["credit"]),
                         ("succeeded", "stale", False))

    def test_selected_foreign_artifact_tampering_revokes_downstream_credit(self):
        artifact, flags, _ = self.selected_measurement()
        _, attempt_path, _, receipt_path, _, assessment_path, _, _ = flags
        receipt = json.loads(receipt_path.read_bytes())
        assessment = json.loads(assessment_path.read_bytes())
        reference = assessment["dimensions"]["functional_correctness"]["evidence"][0]

        dependency = deepcopy(receipt)
        dependency["project_id"] = "97f7b965-2f18-4eec-b29e-b73aba380af4"
        dependency_file = self.root / "dependency.json"
        dependency_output = self.root / "dependency.txt"
        dependency_output.write_bytes(b"original supporting output\n")
        dependency["outputs"][0]["sha256"] = digest(dependency_output)
        dependency_file.write_text(json.dumps(dependency))
        foreign_ref = {**reference, "project_id": dependency["project_id"],
                       "evidence_sha256": digest(dependency_file), "artifact": dependency["outputs"][0]}
        self.context["external_evidence"] = [foreign_ref]
        receipt["references"] = [foreign_ref]
        receipt_path.write_text(json.dumps(receipt))
        pin = digest(receipt_path)
        self.context["checks"]["smoke"]["receipt_sha256"] = pin
        reference["evidence_sha256"] = pin
        assessment_path.write_text(json.dumps(assessment))
        flags = ["--record", attempt_path, "--record", receipt_path, "--record", assessment_path,
                 "--record", dependency_file,
                 "--artifact", f"{pin}:{receipt['outputs'][0]['id']}={artifact}",
                 "--artifact", f"{digest(dependency_file)}:{dependency['outputs'][0]['id']}={dependency_output}"]
        self.verify(flags, 0)
        dependency_output.write_bytes(b"changed supporting output\n")
        result = self.verify(flags, 1)
        self.assertIn("artifact_digest_mismatch", {item["code"] for item in result["diagnostics"]})
        self.assertFalse(next(item for item in result["history"] if item["sha256"] == pin)["credit"])
        self.assertEqual(result["quality"]["functional_correctness"]["status"], "not_run")

    def test_verify_changed_protected_inputs_and_git_revision_separately(self):
        def git(*args):
            return subprocess.run(["git", "-C", self.project, *args], check=True,
                                  capture_output=True, text=True, timeout=15).stdout.strip()

        def commit(message):
            git("-c", "user.name=Synthetic", "-c", "user.email=fixture@example.invalid",
                "commit", "-m", message)
            return git("rev-parse", "HEAD")

        git("init")
        git("add", "--", "README.md", "implementation/calculation.txt")
        self.context["source"] = {"kind": "git", "commit": commit("Initial fixture"), "dirty_state": "clean"}
        self.packet_pin = self.orient()
        _, flags, pin = self.selected_measurement()
        self.verify(flags, 0)

        self.context["inputs"]["fixture"] = "a" * 64
        result = self.verify(flags, 1)
        self.assertIn("frozen_input_mismatch", {item["code"] for item in result["diagnostics"]})
        self.assertEqual(next(item for item in result["history"] if item["sha256"] == pin)["freshness"], "stale")
        self.context["inputs"] = deepcopy(self.task["inputs"])
        self.verify(flags, 0)

        (self.project / "README.md").write_text("# Evolved fixture\n")
        result = self.verify(flags, 1)
        self.assertIn("stale_orientation", {item["code"] for item in result["diagnostics"]})
        git("add", "--", "README.md")
        self.context["source"]["commit"] = commit("Evolved fixture")
        self.packet_pin = self.orient()
        result = self.verify(flags, 1)
        self.assertIn("receipt_stale_inputs", {item["code"] for item in result["diagnostics"]})
        self.assertEqual(next(item for item in result["history"] if item["sha256"] == pin)["freshness"], "stale")

    def test_owner_review_has_no_independent_gate_credit(self):
        self.facts("l2")
        _, flags, pin = self.selected_measurement("second-review", producer=self.context["owner"])
        result = self.verify(flags, 1)
        self.assertIn("review_not_independent", {item["code"] for item in result["diagnostics"]})
        self.assertFalse(next(item for item in result["history"] if item["sha256"] == pin)["credit"])


if __name__ == "__main__":
    unittest.main()
