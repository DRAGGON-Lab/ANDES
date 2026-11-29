import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/task-evidence"
sys.path.insert(0, str(ROOT / "scripts"))

import validate_task_evidence as validator


def encode(doc):
    return (json.dumps(doc, sort_keys=True, indent=2) + "\n").encode()


def digest(doc):
    return hashlib.sha256(encode(doc)).hexdigest()


def sample(label):
    return hashlib.sha256(label.encode()).hexdigest()


PROJECT = "f8045dcc-cdc2-4a3b-b54a-ab91f815bf09"
NERUDA = "1b31b81c-0f64-46ca-962b-f3a9fc829981"
GIT = {"kind": "git", "commit": "1234567890abcdef1234567890abcdef12345678", "dirty_state": "clean"}
OWNER = {"id": "owner", "type": "agent"}
REVIEWER = {"id": "reviewer", "type": "human"}
WRITE_SCOPE = {"write_paths": ["src"], "permissions": ["local-test"], "limits": {"wall_seconds": 120}}


def record(kind, **fields):
    return {"kind": kind, "schema_version": "1.0.0", **fields}


def reference(sha256, *, project=PROJECT, issuer=None, artifact=None, provenance=(), **extra):
    fields = dict(project_id=project, issuer_schema=issuer or validator.NATIVE_ISSUER,
                  access="public", availability="available", provenance=list(provenance))
    if sha256:
        fields["evidence_sha256"] = sha256
    if artifact:
        fields["artifact"] = artifact
    return record("evidence_reference", **(fields | extra))


def check(name, dimension, purpose="check", evidence_type="measurement"):
    return {"id": name, "purpose": purpose, "evidence_type": evidence_type, "dimensions": [dimension]}


def project_contract(level="L1"):
    result = record("task_contract", project_id=PROJECT, task_id="synthetic-task", source=GIT,
                    objective="Verify the synthetic task through its specified checks.",
                    inputs={"fixture": sample("input")}, owner=OWNER, scope=["Read and verify fixture."],
                    non_goals=["Publish a claim."], rigour={"requested": level, "required": level},
                    grant={"authorization_id": "fixture-grant", "scope": WRITE_SCOPE},
                    human_gate=level in ("L2", "L3"), criteria=[])
    controls = [check("smoke", "functional_correctness")]
    if level in ("L2", "L3"):
        result.update(motivation="Review a consequential result.", reviewer=REVIEWER,
                      invariants=["Preserve raw observations."], learning_mode="pair")
        controls += [check("second-review", "engineering_quality", "independent_review", "review"),
                     check("reproduce", "reproducibility", "reproducibility")]
    if level == "L3":
        result["source"] = {"kind": "snapshot", "snapshot_sha256": sample("standalone inputs")}
        controls += [check("validate-domain", "scientific_validity", "domain_validation"),
                     check("held-out", "scientific_validity", "protected_evaluation"),
                     check("scientific-review", "scientific_validity", "scientific_criticism", "review")]
    for control in controls:
        if level != "L0":
            result["criteria"].append({"id": control["id"] + "-criterion", "condition": "Run the named fixture check.",
                                       "gate": "hard", "checks": [control]})
    return copy.deepcopy(result)


def make_bundle(contract=None):
    contract = contract or project_contract()
    base = {key: contract[key] for key in ("project_id", "task_id")}
    state = {key: contract[key] for key in ("source", "inputs")}
    binding = {**base, "contract_sha256": digest(contract)}
    context = record(
        "validation_context", **binding, **state, minimum_rigour="L1", owner=contract["owner"],
        previous_contract_sha256=contract.get("supersedes"), checks={}, external_evidence=[],
        accepted_dependencies=[], execution_grant={"id": contract["grant"]["authorization_id"],
                                                  "scope": contract["grant"]["scope"],
                                                  "provenance": "Synthetic approval outside the task record."})
    attempt = record("attempt", **binding, **state, attempt_id="attempt-one", owner=OWNER, outcome="succeeded")
    dimensions = {dim: {"status": "not_applicable", "rationale": "Outside this fixture's scope.", "evidence": []}
                  for dim in validator.LIFECYCLE["$defs"]["quality_assessment"]["properties"]["dimensions"]["properties"]}
    receipts = {}
    for criterion in contract["criteria"]:
        for spec in criterion["checks"]:
            name = spec["id"]
            issuer = REVIEWER if spec["evidence_type"] in ("review", "human_attestation") else OWNER
            receipt = record(
                "evidence_receipt", **binding, **state, check_id=name, attempt_id=attempt["attempt_id"],
                attempt_sha256=digest(attempt), criteria=[criterion["id"]], producer=issuer,
                evidence_type=spec["evidence_type"], purpose=spec["purpose"],
                observed_at="2020-01-01T13:00:00Z", outcome="succeeded", limitations=[], method="fixture check",
                environment={"sha256": sample("environment"), "tools": {"fixture-tool": "1.0.0"}},
                outputs=[{"id": "log", "type": "log", "sha256": sample("observed log")}])
            receipts[name] = receipt
            context["checks"][name] = {"receipt_sha256": digest(receipt),
                                       **{key: receipt[key] for key in ("attempt_sha256", "method", "environment",
                                                                       "producer", "outputs")}}
            for dim in spec["dimensions"]:
                dimensions[dim] = {"status": "pass", "rationale": "Observed named check.",
                                   "evidence": [reference(digest(receipt))]}
    assessment = record("quality_assessment", **binding, dimensions=dimensions)
    return copy.deepcopy((context, contract, attempt, receipts, assessment))


def rebind(context, receipts, assessment, name, old_sha):
    new = digest(receipts[name])
    context["checks"][name]["receipt_sha256"] = new
    for value in assessment["dimensions"].values():
        for item in value["evidence"]:
            if item["evidence_sha256"] == old_sha:
                item["evidence_sha256"] = new


def make_handoff(context, contract, receipt):
    return record("handoff",
                  **{key: context[key] for key in ("project_id", "task_id", "contract_sha256", "source", "inputs", "owner")},
                  grant=contract["grant"], completed_work=["Verified unchanged fixture."],
                  changed_artifacts=[], evidence=[reference(digest(receipt))], decisions=[], blockers=[],
                  omitted_checks=[], prerequisites=[], human_gates=[],
                  next_action={"description": "Repeat local verification.", "status": "authorized",
                               "scope": contract["grant"]["scope"], "authorization_id": "fixture-grant"})


class TaskEvidenceTests(unittest.TestCase):
    def evaluate(self, bundle, *extra):
        context, contract, attempt, receipts, assessment = bundle
        records = [contract, attempt, *receipts.values(), assessment, *extra]
        for doc in [context, *records]:
            self.assertEqual(validator.structural_errors(doc), [], doc["kind"])
        verifier = validator.CurrentValidation(context, {digest(doc): doc for doc in records})
        ready, accepted, resume = verifier.validate()
        return ready, accepted, resume, {item["code"] for item in verifier.errors}, verifier.support

    def expect(self, code, bundle, *extra):
        result = self.evaluate(bundle, *extra)
        self.assertIn(code, result[3])
        self.assertFalse(result[1])

    def test_all_proportional_contracts_and_review_reference(self):
        for level in ("L1", "L2", "L3"):
            bundle = make_bundle(project_contract(level))
            self.assertEqual(self.evaluate(bundle)[:4], (True, False, None, set()))
        context, contract, attempt, receipts, assessment = make_bundle(project_contract("L2"))
        receipt = receipts["smoke"]
        previous = digest(receipt)
        receipt["reviews"] = [reference(digest(receipts["second-review"]))]
        rebind(context, receipts, assessment, "smoke", previous)
        self.assertTrue(self.evaluate((context, contract, attempt, receipts, assessment))[0])

    def test_authorized_revision_and_human_gate_are_explicit(self):
        prior = project_contract()
        revision = copy.deepcopy(prior)
        revision["supersedes"] = digest(prior)
        revision["criteria"][0]["condition"] = "Use the amended reviewed check."
        bundle = make_bundle(revision)
        context = bundle[0]
        self.expect("revision_approval_required", bundle, prior)
        context["revision_approval"] = {"prior_sha256": digest(prior), "new_sha256": digest(revision),
                                        "provenance": "Explicit synthetic maintainer approval."}
        self.assertEqual(self.evaluate(bundle, prior)[:2], (True, False))
        support = self.evaluate(bundle, prior)[4]
        context["human_acceptance"] = {"contract_sha256": digest(revision), "provenance": "Operator acceptance.",
                                        "records": [{"project_id": project, "evidence_sha256": sha}
                                                    for project, sha in sorted(support)]}
        self.assertEqual(self.evaluate(bundle, prior)[:2], (True, True))
        context["human_acceptance"]["records"].pop()
        self.expect("human_acceptance_mismatch", bundle, prior)

    def test_silent_revision_removal_cannot_reset_lineage(self):
        bundle = make_bundle()
        prior = project_contract()
        prior["criteria"][0]["condition"] = "The old criterion."
        bundle[0]["previous_contract_sha256"] = digest(prior)
        self.expect("contract_lineage_mismatch", bundle, prior)
        bundle[0]["contract_sha256"] = "0" * 64
        self.expect("accepted_contract_mismatch", bundle, prior)

    def test_unauthorized_rigour_downgrade_and_grants(self):
        prior = project_contract("L2")
        new = project_contract("L1")
        new["supersedes"] = digest(prior)
        bundle = make_bundle(new)
        self.expect("rigour_downgrade", bundle, prior)
        bundle = make_bundle()
        bundle[0]["minimum_rigour"] = "L2"
        self.expect("rigour_below_minimum", bundle)
        bundle = make_bundle()
        bundle[0]["execution_grant"]["scope"] = {"write_paths": [], "permissions": [], "limits": {"wall_seconds": 20}}
        self.expect("unauthorized_contract_scope", bundle)
        bundle[0]["execution_grant"]["id"] = "different-grant"
        self.expect("unauthorized_contract_scope", bundle)

    def test_receipt_context_mismatches_even_when_digest_is_recomputed(self):
        for field, value, code in (
            ("project_id", NERUDA, "receipt_wrong_contract"),
            ("task_id", "other-task", "receipt_wrong_contract"),
            ("contract_sha256", sample("prior revision"), "receipt_wrong_contract"),
            ("inputs", {"fixture": sample("changed input")}, "receipt_stale_inputs"),
            ("source", {"kind": "unknown", "reason": "Historical source missing."}, "receipt_stale_inputs"),
            ("criteria", ["other-criterion"], "receipt_wrong_check"),
            ("method", "different method", "receipt_wrong_observation"),
            ("environment", {"sha256": sample("other environment"), "tools": {}}, "receipt_wrong_observation"),
            ("outputs", [{"id": "log", "type": "log", "sha256": sample("changed bytes")}], "receipt_wrong_artifacts"),
        ):
            with self.subTest(field=field):
                context, contract, attempt, receipts, assessment = bundle = make_bundle()
                old = digest(receipts["smoke"])
                receipts["smoke"][field] = value
                rebind(context, receipts, assessment, "smoke", old)
                self.expect(code, bundle)

    def test_missing_omitted_failed_and_historical_records(self):
        context, contract, attempt, receipts, assessment = bundle = make_bundle()
        del context["checks"]["smoke"]
        self.expect("missing_required_check", bundle)
        for outcome in ("failed", "interrupted", "timed_out", "not_run", "partial"):
            with self.subTest(outcome=outcome):
                context, contract, attempt, receipts, assessment = bundle = make_bundle()
                receipt = receipts["smoke"]
                old = digest(receipt)
                receipt.update(outcome=outcome)
                if outcome == "not_run":
                    receipt["omission_reason"] = "Fixture declares this check omitted."
                rebind(context, receipts, assessment, "smoke", old)
                self.expect("required_check_not_passed", bundle)
        context, contract, attempt, receipts, assessment = bundle = make_bundle()
        for outcome in ("failed", "interrupted", "partial"):
            historic = attempt | {"attempt_id": f"old-{outcome}", "outcome": outcome}
            self.assertTrue(self.evaluate(bundle, historic)[0])

    def test_quality_evidence_cannot_cross_domain_or_forge_human_understanding(self):
        context, contract, attempt, receipts, assessment = bundle = make_bundle()
        for dim in ("mathematical_correctness", "scientific_validity", "human_understanding"):
            assessment["dimensions"][dim] = copy.deepcopy(assessment["dimensions"]["functional_correctness"])
        self.expect("inadmissible_quality_support", bundle)
        contract = project_contract()
        contract["criteria"][0]["checks"] = [check("comprehension", "human_understanding",
                                                 "human_understanding", "human_attestation")]
        self.assertTrue(self.evaluate(make_bundle(contract))[0])

    def test_handoff_binds_owner_scope_and_evidence(self):
        context, contract, attempt, receipts, assessment = bundle = make_bundle()
        handoff = make_handoff(context, contract, receipts["smoke"])
        self.expect("handoff_authorization_required", bundle, handoff)
        context["handoff_approval"] = {"handoff_sha256": digest(handoff),
                                      "provenance": "Synthetic operator approved the exact next action."}
        self.assertTrue(self.evaluate(bundle, handoff)[2])
        changed = handoff | {"next_action": handoff["next_action"] | {"description": "Run a different action."}}
        self.expect("handoff_authorization_required", bundle, changed)
        self.expect("handoff_owner_conflict", bundle, handoff | {"owner": REVIEWER})
        missing = reference(None, availability="missing", reason="No observation supplied.")
        self.expect("handoff_unresolved_evidence", bundle, handoff | {"evidence": [missing]})
        next_action = handoff["next_action"] | {"status": "proposed"}
        self.expect("handoff_authorization_required", bundle, handoff | {"next_action": next_action})
        self.expect("stale_handoff", bundle, handoff | {"inputs": {}})

    def test_exact_approved_handoff_cannot_use_a_receipt_with_missing_ancestry(self):
        context, contract, attempt, receipts, assessment = bundle = make_bundle(project_contract("L2"))
        receipt = receipts["second-review"]
        prior = digest(receipt)
        receipt["references"] = [reference(None, availability="missing", reason="Missing required observation.")]
        rebind(context, receipts, assessment, "second-review", prior)
        prior_smoke = digest(receipts["smoke"])
        receipts["smoke"]["reviews"] = [reference(digest(receipt))]
        rebind(context, receipts, assessment, "smoke", prior_smoke)
        handoff = make_handoff(context, contract, receipts["smoke"])
        context["handoff_approval"] = {"handoff_sha256": digest(handoff), "provenance": "Fixture approval."}
        result = self.evaluate(bundle, handoff)
        self.assertEqual(result[:3], (False, False, False))
        self.assertIn("unresolved_evidence_reference", result[3])
        self.assertIn("handoff_unresolved_evidence", result[3])
        self.assertNotIn((PROJECT, digest(receipts["smoke"])), result[4])

    def test_cross_project_identifiers_and_restricted_evidence(self):
        context, contract, attempt, receipts, assessment = bundle = make_bundle()
        ref = reference(sample("external receipt"), project=NERUDA, issuer={"id": "neruda.figure", "version": "1"},
                        artifact={"id": "png", "type": "figure", "sha256": sample("png")},
                        access="controlled", locator="opaque:synthetic-figure")
        old = digest(receipts["smoke"])
        receipts["smoke"]["references"] = [ref]
        rebind(context, receipts, assessment, "smoke", old)
        self.expect("unresolved_evidence_reference", bundle)
        context["external_evidence"] = [ref]
        self.assertTrue(self.evaluate(bundle)[0])
        other = ref | {"project_id": "5ac83931-6cea-4e8c-ab35-95b1fc4c3994"}
        context["external_evidence"].append(other)
        self.assertTrue(self.evaluate(bundle)[0])
        context["external_evidence"].append(ref | {"issuer_schema": {"id": "wrong.format", "version": "1"}})
        self.expect("ambiguous_external_evidence", bundle)

    def test_external_provenance_chain_and_missing_ancestor(self):
        context, contract, attempt, receipts, assessment = bundle = make_bundle()
        chain = [json.loads((FIXTURES / f"chain-{name}.json").read_bytes())
                 for name in ("dataset", "analysis", "result", "figure", "build")]
        previous = digest(receipts["smoke"])
        receipts["smoke"]["references"] = [chain[-1]]
        rebind(context, receipts, assessment, "smoke", previous)
        context["external_evidence"] = chain.copy()
        evaluated = self.evaluate(bundle)
        self.assertTrue(evaluated[0])
        self.assertTrue({validator.evidence_key(ref) for ref in chain} <= evaluated[4])
        context["external_evidence"].pop(0)
        self.expect("unresolved_evidence_reference", bundle)
        context["external_evidence"] = chain.copy()
        chain[0]["provenance"] = [{"relation": "uses", "evidence": {
            "project_id": chain[-1]["project_id"], "evidence_sha256": chain[-1]["evidence_sha256"],
        }}]
        self.expect("unresolved_evidence_reference", bundle)

    def test_mixed_native_and_external_provenance_cycle_is_rejected(self):
        context, contract, attempt, receipts, assessment = bundle = make_bundle()
        issuer = {"id": "neruda.figure-receipt", "version": "1"}
        first = reference(sample("external a"), project=NERUDA, issuer=issuer)
        second = reference(sample("external b"), project=NERUDA, issuer=issuer)
        first["provenance"] = [{"relation": "uses", "evidence": {
            "project_id": NERUDA, "evidence_sha256": second["evidence_sha256"],
        }}]
        previous = digest(receipts["smoke"])
        receipts["smoke"]["references"] = [first]
        rebind(context, receipts, assessment, "smoke", previous)
        context["external_evidence"] = [first, second]
        self.assertTrue(self.evaluate(bundle)[0])
        second["provenance"] = [{"relation": "uses", "evidence": {
            "project_id": PROJECT, "evidence_sha256": digest(receipts["smoke"]),
        }}]
        self.expect("unresolved_evidence_reference", bundle)

    def test_exploration_cannot_pass_and_non_applicable_is_explicit(self):
        bundle = make_bundle(project_contract("L0"))
        bundle[0]["minimum_rigour"] = "L0"
        self.expect("exploratory_contract", bundle)

    def test_structure_refusals(self):
        context, contract, attempt, receipts, assessment = make_bundle()
        bad = [
            (contract | {"schema_version": "2.0.0"}, "invalid_structure"),
            (contract | {"source": GIT | {"dirty_state": "dirty"}}, "invalid_structure"),
            (contract | {"criteria": contract["criteria"] + [contract["criteria"][0] | {"condition": "Other"}]},
             "duplicate_criterion"),
            (assessment | {"aggregate_score": 0.99}, "invalid_structure"),
            (reference(sample("pin")) | {"provenance": None}, "invalid_structure"),
            (receipts["smoke"] | {"observed_at": "2025-02-30T12:00:00Z"}, "invalid_structure"),
        ]
        broken = copy.deepcopy(assessment)
        broken["dimensions"]["functional_correctness"]["evidence"] = []
        bad.append((broken, "invalid_structure"))
        for doc, code in bad:
            with self.subTest(kind=doc["kind"], code=code):
                self.assertIn(code, [item["code"] for item in validator.structural_errors(doc)])

    def test_fixture_files_and_cli_are_deterministic(self):
        files = sorted(FIXTURES.glob("*.json"))
        self.assertGreaterEqual(len(files), 6)
        command = [sys.executable, "-B", str(ROOT / "scripts/validate_task_evidence.py")]
        valid = subprocess.run([*command, "structure", *map(str, files)], capture_output=True, text=True, timeout=10)
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            bundle = make_bundle()
            context, contract, attempt, receipts, assessment = bundle
            inputs = [Path(tmp) / f"input-{idx}.json" for idx in range(5)]
            for path, doc in zip(inputs, (context, contract, attempt, receipts["smoke"], assessment)):
                path.write_bytes(encode(doc))
            flags = [*command, "current", "--context", *map(str, inputs)]
            first = subprocess.run(flags, capture_output=True, timeout=10)
            again = subprocess.run(flags, capture_output=True, timeout=10)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            self.assertEqual(first.stdout, again.stdout)
            self.assertTrue(json.loads(first.stdout)["review_ready"])
            inputs[1].write_text('{"kind":"task_contract","kind":"attempt"}')
            duplicate_json = subprocess.run(flags, capture_output=True, timeout=10)
            self.assertEqual(duplicate_json.returncode, 1)
            self.assertIn(b"unreadable_record", duplicate_json.stdout)
