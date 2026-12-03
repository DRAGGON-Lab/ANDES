"""Validate explicit local ANDES records and compare them with caller-trusted context."""
import sys

sys.dont_write_bytecode = True

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from resolve_release import parse_json

SCHEMAS = Path(__file__).resolve().parents[1] / "schemas"
LIFECYCLE = json.loads((SCHEMAS / "task-evidence-v1.schema.json").read_bytes())
REFERENCE = json.loads((SCHEMAS / "evidence-reference-v1.schema.json").read_bytes())
REGISTRY = Registry().with_resources((item["$id"], Resource.from_contents(item))
                                     for item in (LIFECYCLE, REFERENCE))
FORMAT = FormatChecker()
RIGOUR = ("L0", "L1", "L2", "L3")
REVIEW_PURPOSES = {"independent_review", "scientific_criticism"}
DOMAIN_PURPOSES = {"domain_validation", "scientific_criticism"}
CHECK_EVIDENCE_TYPES = {
    "check": {"measurement", "review", "human_attestation"},
    "independent_review": {"review"},
    "reproducibility": {"measurement", "review"},
    "domain_validation": {"measurement", "review"},
    "protected_evaluation": {"measurement", "review"},
    "scientific_criticism": {"review"},
    "human_understanding": {"human_attestation"},
}
NATIVE_ISSUER = {"id": "andes.evidence_receipt", "version": "1.0.0"}
MAX_RECORD_BYTES = 4 * 1024 * 1024


@FORMAT.checks("date-time", raises=ValueError)
def utc_timestamp(value):
    if not isinstance(value, str):
        return True
    return bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z", value)
                and datetime.fromisoformat(value))


def diagnostic(code, location):
    return {"code": code, "location": location}


def duplicate(items):
    values = list(items)
    return len(values) != len(set(values))


def structural_errors(record):
    kind = record.get("kind") if isinstance(record, dict) else None
    if kind == "evidence_reference":
        schema = REFERENCE
    elif isinstance(kind, str) and kind in {
        "task_contract", "attempt", "evidence_receipt", "quality_assessment", "handoff", "validation_context",
    }:
        schema = {"$ref": LIFECYCLE["$id"] + "#/$defs/" + kind}
    else:
        return [diagnostic("unknown_record_kind", "kind")]
    validator = Draft202012Validator(schema, registry=REGISTRY, format_checker=FORMAT)
    structural = {"/".join(str(part) for part in error.absolute_path) or "."
                  for error in validator.iter_errors(record)}
    if structural:
        return [diagnostic("invalid_structure", path) for path in sorted(structural)]
    errors = []
    if kind == "task_contract":
        if duplicate(item["id"] for item in record["criteria"]):
            errors.append(diagnostic("duplicate_criterion", "criteria"))
        if duplicate(item["id"] for criterion in record["criteria"] for item in criterion["checks"]):
            errors.append(diagnostic("duplicate_check", "criteria"))
    if kind == "evidence_receipt" and duplicate(item["id"] for item in record["outputs"]):
        errors.append(diagnostic("duplicate_artifact", "outputs"))
    if kind == "validation_context":
        for name, item in record["checks"].items():
            if duplicate(output["id"] for output in item["outputs"]):
                errors.append(diagnostic("duplicate_artifact", f"checks/{name}/outputs"))
    for name in ("grant", "next_action", "execution_grant"):
        if name in record and any(part in {".", ".."} for path in record[name]["scope"]["write_paths"]
                                  for part in path.split("/")):
            errors.append(diagnostic("invalid_write_scope", name))
    return errors


def read_document(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_RECORD_BYTES + 1)
    if len(raw) > MAX_RECORD_BYTES:
        raise ValueError("record exceeds byte limit")
    return hashlib.sha256(raw).hexdigest(), parse_json(raw, "record")


def task_key(record):
    return record.get("project_id"), record.get("task_id")


def bound_to(record, context):
    return task_key(record) == task_key(context) and record.get("contract_sha256") == context["contract_sha256"]


def evidence_key(reference):
    return reference["project_id"], reference.get("evidence_sha256")


def receipt_references(receipt):
    return receipt.get("references", []) + receipt.get("reviews", [])


def scope_within(claim, granted):
    return (set(claim["write_paths"]) <= set(granted["write_paths"])
            and set(claim["permissions"]) <= set(granted["permissions"])
            and claim["limits"].keys() == granted["limits"].keys()
            and all(value <= granted["limits"][key] for key, value in claim["limits"].items()))


def criteria_by_id(contract):
    return {
        item["id"]: {**item, "checks": {check["id"]: check for check in item["checks"]}}
        for item in contract["criteria"]
    }


class CurrentValidation:
    def __init__(self, context, records, *, handoff_digests=None, pending_check=None):
        self.context = context
        self.records = records
        self.handoff_digests = handoff_digests
        self.pending_check = pending_check
        self.contract_ready = False
        self.errors = []
        self.checks = {}
        self.valid_receipts = {}
        self.external = {}
        self.support = set()
        self.assessment_ready = False

    def flag(self, code, where):
        self.errors.append(diagnostic(code, where))

    def index(self):
        attempts = [(*task_key(item), item["attempt_id"]) for item in self.records.values()
                    if item["kind"] == "attempt"]
        if duplicate(attempts):
            self.flag("duplicate_attempt", "records")
        for reference in self.context["external_evidence"]:
            key = evidence_key(reference)
            if reference["availability"] != "available":
                self.flag("unresolved_external_evidence", "context/external_evidence")
                continue
            if not self.external_binding_allowed(reference):
                self.flag("invalid_external_evidence", "context/external_evidence")
                continue
            artifact = reference.get("artifact")
            output = artifact["id"] if artifact else None
            bindings = self.external.setdefault(key, {})
            first = next(iter(bindings.values()), None)
            if (output in bindings or first and any(reference[field] != first[field]
                                                   for field in ("issuer_schema", "access", "provenance"))):
                self.flag("ambiguous_external_evidence", "context/external_evidence")
            bindings[output] = reference

    def external_binding_allowed(self, reference):
        project, digest = evidence_key(reference)
        # The current namespace cannot certify itself through an external alias.
        if project == self.context["project_id"]:
            return False
        issuer = reference["issuer_schema"]
        supplied = self.records.get(digest)
        if issuer["id"] != NATIVE_ISSUER["id"]:
            return supplied is None or (supplied["kind"] != "evidence_receipt"
                                        and supplied.get("project_id") != project)

        if issuer != NATIVE_ISSUER:
            return False
        if supplied is None:
            return True
        if supplied["kind"] != "evidence_receipt" or supplied["project_id"] != project:
            return False
        if "artifact" in reference and reference["artifact"] not in supplied["outputs"]:
            return False
        direct = receipt_references(supplied)
        declared = {evidence_key(item["evidence"]) for item in reference["provenance"]}
        required = {evidence_key(item) for item in direct} | {
            evidence_key(parent["evidence"]) for item in direct for parent in item["provenance"]
        }
        return all(item["availability"] == "available" for item in direct) and required <= declared

    def contract(self, contract):
        context = self.context
        where = "contract"
        grant = context["execution_grant"]
        if (contract["owner"] != context["owner"] or contract["grant"]["authorization_id"] != grant["id"]
                or not scope_within(contract["grant"]["scope"], grant["scope"])):
            self.flag("unauthorized_contract_scope", where)
        required = RIGOUR.index(contract["rigour"]["required"])
        if required < max(RIGOUR.index(contract["rigour"]["requested"]), RIGOUR.index(context["minimum_rigour"])):
            self.flag("rigour_below_minimum", where)
        predecessor = contract.get("supersedes")
        approval = context.get("revision_approval")
        if predecessor != context["previous_contract_sha256"]:
            self.flag("contract_lineage_mismatch", where)
        if predecessor or approval:
            prior = self.records.get(predecessor, {})
            if prior.get("kind") != "task_contract" or task_key(prior) != task_key(contract):
                self.flag("unresolved_predecessor", where)
            else:
                if required < RIGOUR.index(prior["rigour"]["required"]):
                    self.flag("rigour_downgrade", where)
                fields = ("invariants", "human_gate", "grant", "rigour", "owner", "reviewer", "scope",
                          "non_goals", "dependencies", "source", "inputs", "objective", "learning_mode")
                protected_change = (criteria_by_id(prior) != criteria_by_id(contract)
                                    or any(prior.get(field) != contract.get(field) for field in fields))
                if protected_change or approval:
                    if (not approval or approval["prior_sha256"] != predecessor
                            or approval["new_sha256"] != context["contract_sha256"]):
                        self.flag("revision_approval_required", where)
        for dependency in contract.get("dependencies", []):
            if dependency not in context["accepted_dependencies"]:
                self.flag("unresolved_dependency", where)

        purposes = set()
        for criterion in contract["criteria"]:
            for check in criterion["checks"]:
                self.checks[check["id"]] = criterion, check
                if check["evidence_type"] not in CHECK_EVIDENCE_TYPES[check["purpose"]]:
                    self.flag("incompatible_check_evidence", f"checks/{check['id']}")
                if criterion["gate"] == "hard":
                    purposes.add(check["purpose"])
        if required == 0:
            self.flag("exploratory_contract", where)
        elif not purposes:
            self.flag("missing_hard_checks", where)
        if required >= 2:
            minimum = {"independent_review", "reproducibility"}
            if required == 3:
                minimum |= {"domain_validation", "protected_evaluation", "scientific_criticism"}
            if not minimum <= purposes:
                self.flag("missing_rigour_controls", where)
        if context["source"]["kind"] == "unknown":
            self.flag("unknown_current_source", "context/source")
        if context["inputs"] != contract["inputs"]:
            self.flag("frozen_input_mismatch", "context/inputs")

    def check_receipt(self, check_id, criterion, check, expected, contract):
        context = self.context
        where = f"checks/{check_id}"
        digest = expected["receipt_sha256"]
        receipt = self.records.get(digest, {})
        if receipt.get("kind") != "evidence_receipt":
            self.flag("unresolved_receipt", where)
            return
        if not bound_to(receipt, context):
            self.flag("receipt_wrong_contract", where)
            return
        if (receipt["check_id"] != check_id or receipt["criteria"] != [criterion["id"]]
                or any(receipt[field] != check[field] for field in ("evidence_type", "purpose"))):
            self.flag("receipt_wrong_check", where)
            return
        attempt = self.records.get(receipt["attempt_sha256"], {})
        if (receipt["attempt_sha256"] != expected["attempt_sha256"] or attempt.get("kind") != "attempt"
                or not bound_to(attempt, context) or attempt["attempt_id"] != receipt["attempt_id"]
                or attempt["owner"] != context["owner"]
                or (attempt["outcome"] == "not_run" and receipt["outcome"] != "not_run")):
            self.flag("receipt_wrong_attempt", where)
            return
        if "resumes" in attempt:
            prior = self.records.get(attempt["resumes"], {})
            if (prior.get("kind") != "attempt" or task_key(prior) != task_key(attempt)
                    or prior["attempt_id"] == attempt["attempt_id"]):
                self.flag("unresolved_resumed_attempt", where)
                return
        if any(record[field] != context[field] for record in (receipt, attempt) for field in ("source", "inputs")):
            self.flag("receipt_stale_inputs", where)
            return
        producer = receipt["producer"]
        evidence_type = receipt["evidence_type"]
        if evidence_type == "human_attestation" and producer["type"] != "human":
            self.flag("human_attestation_requires_human", where)
            return
        if receipt["outcome"] == "not_run":
            # A check may be omitted within an executed multi-check attempt. A
            # standalone omitted attempt cannot claim that it produced artifacts.
            if attempt["outcome"] == "not_run" and (
                receipt["producer"] != expected["producer"] or receipt["outputs"] or expected["outputs"]
            ):
                self.flag("invalid_check_omission", where)
                return
            if criterion["gate"] == "hard":
                self.flag("required_check_not_passed", where)
            return
        if any(receipt[field] != expected[field] for field in ("method", "environment", "producer")):
            self.flag("receipt_wrong_observation", where)
            return
        outputs = {item["id"]: item for item in receipt["outputs"]}
        if outputs != {item["id"]: item for item in expected["outputs"]}:
            self.flag("receipt_wrong_artifacts", where)
            return
        if check["purpose"] in REVIEW_PURPOSES and (
            producer != contract.get("reviewer") or producer["id"] == context["owner"]["id"]
            or producer["type"] == "tool" or evidence_type != "review"
        ):
            self.flag("review_not_independent", where)
            return
        if evidence_type == "review" and producer["type"] == "tool":
            self.flag("review_requires_reviewer", where)
            return
        if receipt["outcome"] == "succeeded":
            self.valid_receipts[digest] = receipt
        elif criterion["gate"] == "hard":
            self.flag("required_check_not_passed", where)

    def lineage(self, key):
        project, digest = key
        receipt = self.valid_receipts.get(digest)
        if receipt and receipt["project_id"] == project:
            references = receipt_references(receipt)
            return [evidence_key(ref) for ref in references] + [
                evidence_key(item["evidence"]) for ref in references for item in ref["provenance"]
            ]
        bindings = self.external.get(key)
        if bindings:
            known = next(iter(bindings.values()))
            return [evidence_key(item["evidence"]) for item in known["provenance"]]
        return None

    def provenance_keys(self, root, provenance=()):
        parents = self.lineage(root)
        if parents is None:
            return None
        parents.extend(evidence_key(item["evidence"]) for item in provenance)
        visiting, resolved = {root}, set()
        pending = [(root, iter(parents))]
        while pending:
            node, ancestors = pending[-1]
            parent = next(ancestors, None)
            if parent is None:
                visiting.remove(node)
                resolved.add(node)
                pending.pop()
            elif parent in visiting:
                return None
            elif parent not in resolved:
                parents = self.lineage(parent)
                if parents is None:
                    return None
                visiting.add(parent)
                pending.append((parent, iter(parents)))
        return resolved

    def supporting_keys(self, reference):
        if reference["availability"] != "available":
            return None
        key = evidence_key(reference)
        project, digest = key
        receipt = self.valid_receipts.get(digest)
        artifact = reference.get("artifact")
        if receipt and receipt["project_id"] == project:
            valid = reference["issuer_schema"] == NATIVE_ISSUER and (
                artifact is None or artifact in receipt["outputs"])
        else:
            options = self.external.get(key, {})
            trusted = options.get(artifact["id"] if artifact else None)
            valid = bool(trusted and all(reference.get(field) == trusted.get(field)
                                         for field in ("issuer_schema", "artifact", "access", "provenance")))
        return self.provenance_keys(key, reference["provenance"]) if valid else None

    def include_support(self, keys):
        self.support.update(keys)
        for project, digest in keys:
            receipt = self.valid_receipts.get(digest)
            if receipt and receipt["project_id"] == project:
                self.support.add((project, receipt["attempt_sha256"]))

    def evidence(self, contract):
        expected_checks = self.context["checks"]
        for check_id in sorted(set(expected_checks) - self.checks.keys()):
            self.flag("unknown_expected_check", f"checks/{check_id}")
        for check_id, (criterion, check) in sorted(self.checks.items()):
            expected = expected_checks.get(check_id)
            if expected:
                self.check_receipt(check_id, criterion, check, expected, contract)
            elif criterion["gate"] == "hard" and check_id != self.pending_check:
                self.flag("missing_required_check", f"checks/{check_id}")

        self.prune_unresolved_observations()
        for digest, receipt in self.valid_receipts.items():
            if self.checks[receipt["check_id"]][0]["gate"] == "hard":
                self.include_support(self.provenance_keys((receipt["project_id"], digest)))

    def prune_unresolved_observations(self):
        while True:
            invalid = set()
            foreign = set()
            for key in self.external:
                supplied = self.records.get(key[1])
                if supplied and supplied["kind"] == "evidence_receipt" and any(
                    self.supporting_keys(ref) is None for ref in receipt_references(supplied)
                ):
                    self.flag("invalid_external_provenance", "context/external_evidence")
                    foreign.add(key)
            for digest, receipt in self.valid_receipts.items():
                where = f"checks/{receipt['check_id']}"
                if any(not self.supporting_keys(ref) for ref in receipt_references(receipt)):
                    self.flag("unresolved_evidence_reference", where)
                    invalid.add(digest)
                for reference in receipt.get("reviews", []):
                    review = self.valid_receipts.get(reference.get("evidence_sha256"), {})
                    if (review.get("purpose") not in REVIEW_PURPOSES or review.get("project_id") != reference["project_id"]
                            or reference["issuer_schema"] != NATIVE_ISSUER):
                        self.flag("invalid_review_reference", where)
                        invalid.add(digest)
            if not invalid and not foreign:
                return
            for digest in invalid:
                del self.valid_receipts[digest]
            for key in foreign:
                del self.external[key]

    def assessment(self):
        context = self.context
        candidates = [(digest, item) for digest, item in self.records.items()
                      if item["kind"] == "quality_assessment" and bound_to(item, context)]
        if len(candidates) != 1:
            self.flag("assessment_missing_or_ambiguous", "assessment")
            return
        digest, assessment = candidates[0]
        self.support.add((context["project_id"], digest))
        hard_dimensions = {dim for check_id, (criterion, check) in self.checks.items()
                           if criterion["gate"] == "hard" and check_id != self.pending_check
                           for dim in check["dimensions"]}
        for dim, result in sorted(assessment["dimensions"].items()):
            where = f"assessment/{dim}"
            if result["status"] != "pass":
                if dim in hard_dimensions:
                    self.flag("required_dimension_not_passed", where)
                continue
            for reference in result["evidence"]:
                keys = self.supporting_keys(reference)
                if keys is None or not self.admissible(reference, dim):
                    self.flag("inadmissible_quality_support", where)
                else:
                    self.include_support(keys)

    def admissible(self, reference, dimension):
        receipt = self.valid_receipts.get(reference["evidence_sha256"])
        if (receipt is None or receipt["project_id"] != reference["project_id"]
                or reference["issuer_schema"] != NATIVE_ISSUER):
            return False
        check = self.checks[receipt["check_id"]][1]
        if dimension not in check["dimensions"]:
            return False
        if dimension in {"mathematical_correctness", "scientific_validity"}:
            return check["purpose"] in DOMAIN_PURPOSES
        if dimension == "human_understanding":
            return check["purpose"] == "human_understanding"
        return True

    def handoff(self, contract):
        context = self.context
        candidates = [(digest, item) for digest, item in self.records.items()
                      if item["kind"] == "handoff" and task_key(item) == task_key(context)
                      and (self.handoff_digests is None or digest in self.handoff_digests)]
        if not candidates:
            return None
        before = len(self.errors)
        if len(candidates) > 1:
            self.flag("ambiguous_handoff", "handoff")
            return False
        digest, handoff = candidates[0]
        where = "handoff"
        if not bound_to(handoff, context) or any(handoff[field] != context[field] for field in ("source", "inputs")):
            self.flag("stale_handoff", where)
        if handoff["owner"] != context["owner"]:
            self.flag("handoff_owner_conflict", where)
        grant, next_action = handoff["grant"], handoff["next_action"]
        approval = context.get("handoff_approval", {})
        if (approval.get("handoff_sha256") != digest
                or grant["authorization_id"] != context["execution_grant"]["id"]
                or not scope_within(grant["scope"], contract["grant"]["scope"])
                or next_action.get("authorization_id") != grant["authorization_id"]
                or next_action["status"] != "authorized" or not scope_within(next_action["scope"], grant["scope"])):
            self.flag("handoff_authorization_required", where)
        refs = handoff["changed_artifacts"] + handoff["evidence"] + [
            item["provenance"] for item in handoff["decisions"]]
        if any(not self.supporting_keys(reference) for reference in refs):
            self.flag("handoff_unresolved_evidence", where)
        if (handoff["blockers"] or handoff["human_gates"] or any(
            ref not in context["accepted_dependencies"] for ref in handoff["prerequisites"]
        )):
            self.flag("handoff_blocked", where)
        if handoff["omitted_checks"] and any(item["check_id"] not in self.checks for item in handoff["omitted_checks"]):
            self.flag("handoff_unknown_omission", where)
        return len(self.errors) == before

    def validate(self):
        contract = self.records.get(self.context["contract_sha256"], {})
        if contract.get("kind") != "task_contract" or task_key(contract) != task_key(self.context):
            self.flag("accepted_contract_mismatch", "contract")
            return False, False, None
        self.index()
        self.contract(contract)
        self.contract_ready = not self.errors
        self.evidence(contract)
        self.assessment()
        ready = not self.errors
        acceptance = self.context.get("human_acceptance")
        accepted = bool(ready and acceptance and acceptance["contract_sha256"] == self.context["contract_sha256"]
                        and {evidence_key(item) for item in acceptance["records"]} == self.support)
        if acceptance and ready and not accepted:
            self.flag("human_acceptance_mismatch", "context/human_acceptance")
        resume = self.handoff(contract)
        return ready, accepted, resume and self.contract_ready if resume is not None else None


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("structure").add_argument("records", nargs="+", type=Path)
    current = commands.add_parser("current")
    current.add_argument("--context", required=True, type=Path)
    current.add_argument("records", nargs="+", type=Path)
    args = parser.parse_args()
    records = {}
    errors = []
    context = None
    paths = [(f"records/{index}", path) for index, path in enumerate(args.records)]
    if args.mode == "current":
        paths.insert(0, ("context", args.context))
    for label, path in paths:
        try:
            digest, value = read_document(path)
        except (OSError, ValueError, RecursionError):
            errors.append(diagnostic("unreadable_record", label))
            continue
        invalid = structural_errors(value)
        if invalid:
            errors.extend(diagnostic(item["code"], f"{label}/{item['location']}") for item in invalid)
        elif label == "context":
            if value["kind"] != "validation_context":
                errors.append(diagnostic("invalid_context", label))
            else:
                context = value
        elif value["kind"] == "validation_context" and args.mode == "current":
            errors.append(diagnostic("context_in_record_inputs", label))
        elif digest in records:
            errors.append(diagnostic("duplicate_record", label))
        else:
            records[digest] = value

    result = {"mode": args.mode}
    if args.mode == "current":
        ready, accepted, resume = False, False, None
        if not errors:
            validator = CurrentValidation(context, records)
            ready, accepted, resume = validator.validate()
            errors = validator.errors
        result.update(review_ready=ready, human_accepted=accepted, resume_ready=resume)
    result["status"] = ("invalid" if errors else "valid") if args.mode == "structure" else (
        "blocked" if errors else "verified")
    result["diagnostics"] = sorted(errors, key=lambda item: (item["location"], item["code"]))
    print(json.dumps(result, sort_keys=True))
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
