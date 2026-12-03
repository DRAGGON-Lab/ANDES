"""Form a v1 handoff and admit one independently authorized resume."""
from orient_project import SHA, canonical, digest
from orientation_paths import Refusal
from resolve_release import parse_json
from task_capture import APPROVAL_FIELDS, SCOPE, binding, check_spec
from task_verify import verify
from validate_task_evidence import criteria_by_id, scope_within, structural_errors, task_key


DETAILS = {"summary", "completed_work", "changed_artifacts", "evidence", "decisions",
           "blockers", "omitted_checks", "prerequisites", "human_gates"}
ACTION_FIELDS = APPROVAL_FIELDS - {"context_sha256", "origin", "checkout"}
HISTORY_PINS = {"interrupted_attempt_sha256", "interrupted_receipt_sha256", "action_sha256"}


def interruption(context, contract, action, attempt, attempt_pin, receipt):
    if not isinstance(action, dict) or not ACTION_FIELDS <= action.keys() or action.keys() - ACTION_FIELDS - {"artifacts"}:
        raise Refusal("invalid_handoff_action")
    if not isinstance(action["check_id"], str) or not SCOPE.is_valid(action["scope"]):
        raise Refusal("invalid_handoff_action")
    criterion, check = check_spec(contract, action["check_id"])
    if (attempt["owner"] != context["owner"] or receipt["producer"] != context["owner"]
            or any(record[key] != value for record in (attempt, receipt)
                   for key, value in binding(context).items())):
        raise Refusal("handoff_interruption_context_mismatch")
    if (attempt["outcome"] != "interrupted" or receipt["outcome"] != "interrupted"
            or receipt["attempt_id"] != attempt["attempt_id"] or receipt["attempt_sha256"] != attempt_pin
            or receipt["check_id"] != check["id"] or receipt["criteria"] != [criterion]
            or receipt["evidence_type"] != "measurement" or check["evidence_type"] != "measurement"
            or receipt["purpose"] != check["purpose"]):
        raise Refusal("invalid_handoff_interruption")


def draft_handoff(context, contract, details, action, action_pin, attempt, attempt_pin, receipt, receipt_pin):
    if (not isinstance(details, dict) or DETAILS != details.keys()
            or not isinstance(details["summary"], str) or not details["summary"].strip()):
        raise Refusal("invalid_handoff_details")
    interruption(context, contract, action, attempt, attempt_pin, receipt)
    if not scope_within(action["scope"], contract["grant"]["scope"]):
        raise Refusal("handoff_action_exceeds_grant")
    description = {"summary": details["summary"], "interrupted_attempt_sha256": attempt_pin,
                   "interrupted_receipt_sha256": receipt_pin, "action_sha256": action_pin}
    handoff = {"schema_version": "1.0.0", "kind": "handoff", **binding(context),
               "owner": context["owner"], "grant": contract["grant"],
               **{key: value for key, value in details.items() if key != "summary"},
               "next_action": {"description": canonical(description).decode().strip(),
                               "status": "authorized", "scope": action["scope"],
                               "authorization_id": contract["grant"]["authorization_id"]}}
    if structural_errors(handoff):
        raise Refusal("invalid_handoff")
    return canonical(handoff)


def transfer_context(handoff, handoff_pin, context, old_context, contract, prior):
    if (prior is None or context["previous_contract_sha256"] != old_context["contract_sha256"]
            or contract.get("supersedes") != old_context["contract_sha256"]):
        raise Refusal("handoff_transfer_lineage_mismatch")
    if (handoff["owner"] != old_context["owner"] or prior["owner"] != old_context["owner"]
            or old_context["owner"]["id"] == context["owner"]["id"]):
        raise Refusal("handoff_owner_conflict")
    if (task_key(context) != task_key(old_context)
            or any(handoff[key] != value for key, value in binding(old_context).items())
            or any(context[field] != old_context[field] for field in ("source", "inputs"))):
        raise Refusal("handoff_context_mismatch")
    if old_context.get("handoff_approval", {}).get("handoff_sha256") != handoff_pin:
        raise Refusal("handoff_approval_required")
    if contract["grant"]["authorization_id"] == prior["grant"]["authorization_id"]:
        raise Refusal("handoff_transfer_grant_required")


def validate_action(handoff, action, action_pin, attempt_pin, receipt_pin, approval):
    description = parse_json(handoff["next_action"]["description"].encode(), "pinned handoff action")
    if (not isinstance(description, dict) or description.keys() != HISTORY_PINS | {"summary"}
            or any(not isinstance(description[key], str) or not SHA.fullmatch(description[key])
                   for key in HISTORY_PINS)):
        raise Refusal("invalid_handoff_action_pins")
    if (description["action_sha256"] != action_pin
            or description["interrupted_attempt_sha256"] != attempt_pin
            or description["interrupted_receipt_sha256"] != receipt_pin):
        raise Refusal("handoff_action_pin_mismatch")
    if (not isinstance(approval, dict) or any(approval.get(key) != value for key, value in action.items())
            or set(approval) - {"context_sha256", "origin", "checkout"} != action.keys()
            or handoff["next_action"]["scope"] != action["scope"]):
        raise Refusal("handoff_action_approval_mismatch")


def inspect_handoff(old_context, prior, old_predecessor, handoff, handoff_pin, records, invalid, diagnostics,
                    action_check):
    # An absent binding for the exact interrupted check is expected. The authorized
    # retry must earn its own credit. A supplied binding remains subject to verification.
    bindings = old_context["checks"]
    pending = None if action_check in bindings else action_check
    assessment = verify(old_context, prior, old_predecessor, {**records, handoff_pin: handoff},
                        invalid, diagnostics, None, pending_check=pending)
    credited = {record["sha256"] for record in assessment["history"] if record["credit"]}
    required_checks = {check for criterion in criteria_by_id(prior).values()
                       if criterion["gate"] == "hard" for check in criterion["checks"]}
    required_checks.add(action_check)
    required = {bindings[check]["receipt_sha256"] for check in required_checks if check in bindings}
    # The validator checks the handoff's explicit references and their supporting lineage.
    problems = assessment["diagnostics"]
    missing = not required <= credited or any(item["code"] == "handoff_unresolved_evidence" for item in problems)
    if not assessment["resume_ready"] or not assessment["review_ready"] or missing:
        if missing:
            problems = [*problems, {"code": "handoff_required_evidence_not_current"}]
        return {"status": "blocked", "resume_ready": False, "diagnostics": problems,
                "history": assessment["history"]}
    return None
