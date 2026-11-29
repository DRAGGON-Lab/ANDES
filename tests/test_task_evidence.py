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


def approve(context, support):
    context["human_acceptance"] = {
        "contract_sha256": context["contract_sha256"], "provenance": "Operator binds exact fixture evidence.",
        "records": [{"project_id": project, "evidence_sha256": sha} for project, sha in sorted(support)],
    }


def reobserve(bundle, *, attempt_id=None, **fields):
    context, _, attempt, receipts, assessment = bundle
    context.update(fields)
    attempt.update(fields)
    if attempt_id is not None:
        attempt['attempt_id'] = attempt_id
    for name, receipt in receipts.items():
        previous = digest(receipt)
        receipt.update(**fields, attempt_id=attempt['attempt_id'], attempt_sha256=digest(attempt))
        context["checks"][name]["attempt_sha256"] = digest(attempt)
        rebind(context, receipts, assessment, name, previous)


def link_receipt(bundle, name, *refs):
    context, _, _, receipts, assessment = bundle
    previous = digest(receipts[name])
    receipts[name]["references"] = list(refs)
    rebind(context, receipts, assessment, name, previous)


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

    def test_correction_protects_objective_learning_mode_and_removal(self):
        for field, previous, updated in (
            ("objective", "Verify synthetic work.", "Expand the task objective."),
            ("learning_mode", "pair", "delegate"),
            ("learning_mode", "pair", None),
        ):
            with self.subTest(field=field, updated=updated):
                prior = project_contract()
                prior[field] = previous
                revised = copy.deepcopy(prior)
                revised["supersedes"] = digest(prior)
                if updated is None:
                    del revised[field]
                else:
                    revised[field] = updated
                bundle = make_bundle(revised)
                self.expect("revision_approval_required", bundle, prior)
                approval = {"prior_sha256": digest(prior), "new_sha256": digest(revised),
                            "provenance": "Operator approves only this revision."}
                bundle[0]["revision_approval"] = approval
                self.assertTrue(self.evaluate(bundle, prior)[0])
                successor = make_bundle(revised | {"objective": "Different objective."})
                successor[0]["revision_approval"] = approval
                self.expect("revision_approval_required", successor, prior)

    def test_correction_accepts_trusted_cross_project_native_evidence(self):
        bundle = make_bundle()
        foreign_bundle = make_bundle()
        foreign = copy.deepcopy(foreign_bundle[3]["smoke"])
        foreign["project_id"] = NERUDA
        ancestor = reference(sample("data"), project=NERUDA, issuer={"id": "example.dataset", "version": "1"})
        foreign["references"] = [ancestor]
        foreign_ref = reference(digest(foreign), project=NERUDA, artifact=foreign["outputs"][0],
                                provenance=[{"relation": "uses", "evidence": {
                                    "project_id": NERUDA, "evidence_sha256": ancestor["evidence_sha256"],
                                }}], access="controlled")
        link_receipt(bundle, "smoke", foreign_ref)
        self.expect("unresolved_evidence_reference", bundle)
        bundle[0]["external_evidence"] = [foreign_ref]
        self.expect("unresolved_evidence_reference", bundle)
        bundle[0]["external_evidence"].append(ancestor)
        self.assertTrue(self.evaluate(bundle)[0])
        self.assertTrue(self.evaluate(bundle, foreign)[0])
        for incorrect in (
            foreign_ref | {"issuer_schema": {"id": "andes.evidence_receipt", "version": "9.0.0"}},
            foreign_ref | {"artifact": foreign_ref["artifact"] | {"sha256": sample("wrong bytes")}},
            foreign_ref | {"access": "public"},
            foreign_ref | {"availability": "unverified", "reason": "Verification outstanding."},
        ):
            with self.subTest(incorrect=incorrect):
                link_receipt(bundle, "smoke", incorrect)
                self.expect("unresolved_evidence_reference", bundle)
        link_receipt(bundle, "smoke", foreign_ref)
        bundle[0]["external_evidence"][0] = foreign_ref | {"issuer_schema": {
            "id": validator.NATIVE_ISSUER["id"], "version": "2.0.0",
        }}
        self.expect("invalid_external_evidence", bundle)

    def test_correction_trusted_binding_conflicts_with_foreign_output_digest(self):
        bundle = make_bundle()
        foreign = copy.deepcopy(bundle[3]["smoke"])
        foreign["project_id"] = NERUDA
        ancestor = reference(sample("foreign data evidence"), project=NERUDA,
                             issuer={"id": "example.dataset", "version": "1"}, access="controlled",
                             artifact={"id": "data", "type": "dataset", "sha256": sample("exact dataset")})
        foreign["references"] = [ancestor]
        parent = dict(zip(("project_id", "evidence_sha256"), validator.evidence_key(ancestor)))
        trusted = reference(digest(foreign), project=NERUDA,
                            provenance=[{"relation": "uses", "evidence": parent}])
        bundle[0]["external_evidence"] = [trusted, ancestor]
        link_receipt(bundle, "smoke", trusted)
        self.assertTrue(self.evaluate(bundle, foreign)[0])
        for contradictory in (
            ancestor | {"artifact": ancestor["artifact"] | {"sha256": sample("wrong dataset")}},
            ancestor | {"access": "public"},
            ancestor | {"issuer_schema": {"id": "example.data", "version": "1"}},
        ):
            with self.subTest(contradictory=contradictory):
                bundle[0]["external_evidence"][1] = contradictory
                self.expect("invalid_external_provenance", bundle, foreign)
                self.expect("unresolved_evidence_reference", bundle, foreign)

    def test_correction_current_project_receipt_cannot_bypass_freshness(self):
        bundle = make_bundle()
        local = copy.deepcopy(bundle[3]["smoke"])
        local["source"] = GIT | {"commit": "a" * 40}
        stale = reference(digest(local))
        bundle[0]["external_evidence"] = [stale]
        link_receipt(bundle, "smoke", stale)
        for supplied in ((), (local,)):
            self.expect("invalid_external_evidence", bundle, *supplied)
            self.expect("unresolved_evidence_reference", bundle, *supplied)
        bundle[0]["external_evidence"] = [stale | {"issuer_schema": {"id": "alias", "version": "1"}}]
        self.expect("invalid_external_evidence", bundle, local)

    def test_correction_same_project_relabel_cannot_resolve_an_omitted_native_receipt(self):
        bundle = make_bundle()
        old = copy.deepcopy(bundle[3]["smoke"])
        old["source"] = GIT | {"commit": "b" * 40}
        relabelled = reference(digest(old), issuer={"id": "example.relabelled", "version": "1"})
        bundle[0]["external_evidence"] = [relabelled]
        link_receipt(bundle, "smoke", relabelled)
        self.expect("invalid_external_evidence", bundle)
        self.expect("unresolved_evidence_reference", bundle)

    def test_correction_exact_acceptance_uses_only_contributing_observations(self):
        contract = project_contract()
        contract["criteria"].append({"id": "optional-criterion", "condition": "Optional observations.",
                                     "gate": "soft", "checks": [check("optional", "engineering_quality")]})
        bundle = make_bundle(contract)
        context, _, attempt, receipts, assessment = bundle
        optional = receipts.pop("optional")
        optional_attempt = attempt | {"attempt_id": "optional-attempt"}
        optional.update(attempt_id=optional_attempt["attempt_id"], attempt_sha256=digest(optional_attempt))
        expectation = context["checks"].pop("optional") | {"attempt_sha256": digest(optional_attempt)}
        optional_assessment = assessment["dimensions"]["engineering_quality"]
        assessment["dimensions"]["engineering_quality"] = {
            "status": "not_run", "rationale": "Optional observation unused.", "evidence": [],
            "omission_reason": "Current acceptance does not depend on this check.",
        }
        frozen_support = self.evaluate(bundle)[4]
        approve(context, frozen_support)
        self.assertTrue(self.evaluate(bundle)[1])
        metadata = reference(sample("optional observation"), project=NERUDA,
                             issuer={"id": "example.analysis", "version": "1"})
        optional["references"] = [metadata]
        context["external_evidence"] = [metadata]
        receipts["optional"] = optional
        context["checks"]["optional"] = expectation | {"receipt_sha256": digest(optional)}
        unchanged = self.evaluate(bundle, optional_attempt)
        self.assertEqual((unchanged[1], unchanged[4]), (True, frozen_support))
        assessment["dimensions"]["engineering_quality"] = optional_assessment | {"evidence": [reference(digest(optional))]}
        selected = self.evaluate(bundle, optional_attempt)
        self.assertTrue({(PROJECT, digest(optional)), (PROJECT, digest(optional_attempt)),
                         validator.evidence_key(metadata)} <= selected[4])
        self.assertIn("human_acceptance_mismatch", selected[3])
        del context["human_acceptance"]
        assessment["dimensions"]["engineering_quality"] = {
            "status": "not_applicable", "rationale": "Optional observation unused by the assessment.", "evidence": [],
        }
        link_receipt(bundle, "smoke", reference(digest(optional)))
        required = self.evaluate(bundle, optional_attempt)
        self.assertTrue(required[0])
        self.assertTrue({(PROJECT, digest(optional)), (PROJECT, digest(optional_attempt)),
                         validator.evidence_key(metadata)} <= required[4])
        approve(context, required[4])
        self.assertTrue(self.evaluate(bundle, optional_attempt)[1])
        replacement = metadata | {"evidence_sha256": sample("changed optional ancestry")}
        link_receipt(bundle, "optional", replacement)
        link_receipt(bundle, "smoke", reference(digest(optional)))
        context["external_evidence"] = [replacement]
        self.expect("human_acceptance_mismatch", bundle, optional_attempt)
        context["external_evidence"] = []
        self.expect("unresolved_evidence_reference", bundle, optional_attempt)

    def test_correction_optional_failure_and_omission_do_not_change_acceptance(self):
        contract = project_contract()
        contract["criteria"].append({"id": "optional-criterion", "condition": "Optional observations.",
                                     "gate": "soft", "checks": [check("optional", "engineering_quality")]})
        bundle = make_bundle(contract)
        context, _, _, receipts, assessment = bundle
        assessment["dimensions"]["engineering_quality"] = {
            "status": "not_applicable", "rationale": "Outside required scope.", "evidence": [],
        }
        support = self.evaluate(bundle)[4]
        approve(context, support)
        for outcome in ("failed", "not_run"):
            receipt = receipts["optional"]
            previous = digest(receipt)
            receipt["outcome"] = outcome
            if outcome == "not_run":
                receipt["omission_reason"] = "Stopped before starting the optional check."
            rebind(context, receipts, assessment, "optional", previous)
            self.assertEqual(self.evaluate(bundle)[:2], (True, True))
            self.assertEqual(self.evaluate(bundle)[4], support)

    def test_correction_frozen_contract_inputs_and_evolving_implementation(self):
        contract = project_contract()
        contract["inputs"].update(dataset=sample("dataset a"), **{"held-out": sample("held-out a")})
        bundle = make_bundle(contract)
        advanced = GIT | {"commit": "a" * 40, "snapshot_sha256": sample("new implementation inventory")}
        bundle[0]["source"] = advanced
        self.expect("receipt_stale_inputs", bundle)
        reobserve(bundle, source=advanced)
        self.assertTrue(self.evaluate(bundle)[0])
        self.assertNotEqual(bundle[0]["source"], contract["source"])
        dirty_work = GIT | {"dirty_state": "dirty", "snapshot_sha256": sample("changed implementation")}
        reobserve(bundle, source=dirty_work)
        self.assertTrue(self.evaluate(bundle)[0])

        for source, inputs in (
            (advanced, contract["inputs"] | {"dataset": sample("dataset b")}),
            (GIT, contract["inputs"] | {"dataset": sample("dataset b")}),
            (GIT, contract["inputs"] | {"held-out": sample("held-out b")}),
            (GIT, {key: value for key, value in contract["inputs"].items() if key != "dataset"}),
            (GIT, contract["inputs"] | {"unexpected": sample("unapproved input")}),
        ):
            with self.subTest(source=source, inputs=inputs):
                reobserve(bundle, source=source, inputs=inputs)
                self.expect("frozen_input_mismatch", bundle)

        standalone = make_bundle(project_contract("L3"))
        reobserve(standalone, source={"kind": "snapshot", "snapshot_sha256": sample("new standalone implementation")})
        self.assertTrue(self.evaluate(standalone)[0])

    def test_correction_protected_input_revisions_require_exact_approval_and_fresh_evidence(self):
        contract = project_contract()
        contract["inputs"]["dataset"] = sample("dataset a")
        _, _, old_attempt, old_receipts, _ = make_bundle(contract)
        previous = old_receipts["smoke"]

        for changed in ({"fixture": contract["inputs"]["fixture"]},
                        contract["inputs"] | {"dataset": sample("dataset b")},
                        contract["inputs"] | {"extra": sample("approved new input")}):
            with self.subTest(changed=changed):
                revision = contract | {"supersedes": digest(contract), "inputs": changed}
                bundle = make_bundle(revision)
                reobserve(bundle, attempt_id="attempt-two")
                context = bundle[0]
                history = (contract, old_attempt, previous)
                self.expect("revision_approval_required", bundle, *history)
                context["revision_approval"] = {"prior_sha256": digest(contract), "new_sha256": digest(revision),
                                                "provenance": "Operator approved this protected input revision."}
                self.assertTrue(self.evaluate(bundle, *history)[0])
                context["checks"]["smoke"]["receipt_sha256"] = digest(previous)
                context["checks"]["smoke"]["attempt_sha256"] = digest(old_attempt)
                self.expect("receipt_wrong_contract", bundle, *history)
                self.assertEqual(validator.structural_errors(previous), [])

    def test_correction_human_attestation_requires_human_for_any_purpose(self):
        contract = project_contract()
        contract["criteria"][0]["checks"] = [check("smoke", "functional_correctness",
                                                   evidence_type="human_attestation")]
        bundle = make_bundle(contract)
        self.assertTrue(self.evaluate(bundle)[0])
        context, _, _, receipts, assessment = bundle
        for kind in ("agent", "tool"):
            old = digest(receipts["smoke"])
            actor = {"id": "synthetic-observer", "type": kind}
            receipts["smoke"]["producer"] = actor
            context["checks"]["smoke"]["producer"] = actor
            rebind(context, receipts, assessment, "smoke", old)
            self.expect("human_attestation_requires_human", bundle)

    def test_correction_specialized_controls_require_compatible_observation_types(self):
        for purpose, kind in (("independent_review", "measurement"),
                              ("reproducibility", "human_attestation"),
                              ("domain_validation", "human_attestation"),
                              ("protected_evaluation", "human_attestation"),
                              ("scientific_criticism", "measurement"),
                              ("human_understanding", "measurement")):
            with self.subTest(purpose=purpose):
                task = project_contract()
                task["criteria"][0]["checks"] = [check("smoke", "functional_correctness", purpose, kind)]
                self.expect("incompatible_check_evidence", make_bundle(task))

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
