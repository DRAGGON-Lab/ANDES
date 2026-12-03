"""Compare selected v1 observations with independent current identities."""
from orient_project import SHA, digest
from orientation_paths import MAX_INDEX_BYTES, Refusal, external_read
from resolve_release import parse_json
from validate_task_evidence import (
    CurrentValidation, LIFECYCLE, MAX_RECORD_BYTES, bound_to, diagnostic, structural_errors, task_key,
)

DIMENSIONS = LIFECYCLE["$defs"]["quality_assessment"]["properties"]["dimensions"]["properties"]
RECORD_TYPES = {"attempt", "evidence_receipt", "quality_assessment", "handoff", "evidence_reference"}


def selected_records(paths, info):
    if len(paths) > 128:
        raise Refusal("selected_record_limit")
    remaining = MAX_INDEX_BYTES
    records = {}
    for path in paths:
        raw = external_read(path, info, min(remaining, MAX_RECORD_BYTES))
        remaining -= len(raw)
        record = parse_json(raw, "selected record")
        if structural_errors(record) or record["kind"] not in RECORD_TYPES:
            raise Refusal("invalid_selected_record")
        pin = digest(raw)
        if pin in records:
            raise Refusal("duplicate_selected_record")
        records[pin] = record
    return records


def selected_artifacts(specs, info, records, context):
    if len(specs) > 128:
        raise Refusal("selected_artifact_limit")
    paths = {}
    for spec in specs:
        selector, sep, path = spec.partition("=")
        receipt_pin, colon, artifact_id = selector.partition(":")
        if not (sep and colon and path and SHA.fullmatch(receipt_pin)):
            raise Refusal("invalid_artifact_selection")
        receipt = records.get(receipt_pin, {})
        key = (receipt_pin, artifact_id)
        if (key in paths or receipt.get("kind") != "evidence_receipt"
                or not any(item["id"] == artifact_id for item in receipt["outputs"])):
            raise Refusal("unknown_or_duplicate_artifact_selection")
        paths[key] = path

    check_pins = {item["receipt_sha256"] for item in context["checks"].values()}
    invalid = set()
    diagnostics = []
    for pin, receipt in records.items():
        if receipt["kind"] != "evidence_receipt":
            continue
        for item in receipt["outputs"]:
            where = f"receipts/{pin}/outputs/{item['id']}"
            path = paths.get((pin, item["id"]))
            if not path:
                if pin not in check_pins:
                    continue
                diagnostics.append(diagnostic("artifact_bytes_not_selected", where))
                invalid.add(pin)
                continue
            try:
                raw = external_read(path, info, MAX_RECORD_BYTES)
            except (ValueError, OSError):
                diagnostics.append(diagnostic("artifact_bytes_unavailable", where))
            else:
                if digest(raw) == item["sha256"]:
                    continue
                diagnostics.append(diagnostic("artifact_digest_mismatch", where))
            invalid.add(pin)
    return invalid, diagnostics


def assessment_status(context, selected, validation, allow_credit):
    assessments = [item for item in selected.values()
                   if item["kind"] == "quality_assessment" and bound_to(item, context)]
    if len(assessments) != 1:
        return {name: {"status": "not_run", "rationale": "No unique current assessment was selected.",
                       "evidence": []} for name in DIMENSIONS}
    results = {}
    for name, reported in assessments[0]["dimensions"].items():
        if reported["status"] != "pass":
            results[name] = reported
        elif allow_credit and all(validation.admissible(ref, name) and validation.supporting_keys(ref)
                                  for ref in reported["evidence"]):
            results[name] = reported
        else:
            results[name] = {"status": "not_run", "reported_status": "pass",
                             "rationale": "The recorded pass lacks current verified evidence.",
                             "evidence": []}
    return results


def observation_history(context, selected, invalid_artifacts, invalid_source, credited):
    checks = {item["receipt_sha256"] for item in context["checks"].values()}
    attempts = {item["attempt_sha256"] for item in context["checks"].values()}
    history = []
    for pin, record in sorted(selected.items()):
        if task_key(record) != task_key(context) or record["kind"] not in {"attempt", "evidence_receipt"}:
            continue
        if (invalid_source or not bound_to(record, context)
                or any(record[key] != context[key] for key in ("source", "inputs")) or pin in invalid_artifacts):
            state = "stale"
        elif pin in credited:
            state = "current"
        elif pin in checks or pin in attempts:
            state = "selected"
        else:
            state = "unselected"
        entry = {"sha256": pin, "kind": record["kind"], "attempt_id": record["attempt_id"],
                 "outcome": record["outcome"], "freshness": state, "credit": pin in credited}
        for key in ("reason", "omission_reason", "check_id", "exit_code", "observed_at", "limitations"):
            if key in record:
                entry[key] = record[key]
        history.append(entry)
    return history


def verify(context, contract, prior, selected, invalid_artifacts, diagnostics, source_error, *, pending_check=None):
    records = {pin: record for pin, record in selected.items() if pin not in invalid_artifacts}
    records[context["contract_sha256"]] = contract
    if prior is not None:
        records[context["previous_contract_sha256"]] = prior
    failed_bindings = {(selected[pin]["project_id"], pin) for pin in invalid_artifacts}
    # A failed byte check cannot fall back to an opaque external assertion of the same evidence.
    external = [item for item in context["external_evidence"]
                if (item["project_id"], item["evidence_sha256"]) not in failed_bindings]
    validation = CurrentValidation({**context, "external_evidence": external}, records, pending_check=pending_check)
    review_ready, human_accepted, resume_ready = validation.validate()
    allow_credit = validation.contract_ready and source_error is None
    if source_error:
        diagnostics.append(diagnostic(source_error, "source"))
    if diagnostics:
        review_ready = human_accepted = False
        if resume_ready is not None:
            resume_ready = False
    credited = set(validation.valid_receipts) if allow_credit else set()
    return {"status": "verified" if review_ready and not validation.errors else "blocked",
            "review_ready": review_ready, "human_accepted": human_accepted, "resume_ready": resume_ready,
            "quality": assessment_status(context, selected, validation, allow_credit),
            "history": observation_history(context, selected, invalid_artifacts,
                                           source_error is not None, credited),
            "diagnostics": [*diagnostics, *validation.errors]}
