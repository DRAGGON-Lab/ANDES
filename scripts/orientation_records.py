"""Summarize explicitly supplied A3.1 records using the accepted validator."""
from validate_task_evidence import CurrentValidation, structural_errors, task_key

from orientation_sources import reference


def observe_source(expected, git, snapshot):
    if expected["kind"] == "unknown":
        return "unknown"
    if expected["kind"] == "snapshot":
        if git["kind"] != "standalone":
            return "mismatch"
        return "unknown" if snapshot is None else (
            "matched" if snapshot == expected["snapshot_sha256"] else "mismatch")
    if git["kind"] != "git" or not git["head"] or "index_sha256" not in git:
        return "unknown"
    if git["head"] != expected["commit"]:
        return "mismatch"
    changes = "changed" in (git["staged"], git["admitted_sources"])
    if changes and expected["dirty_state"] == "clean":
        return "mismatch"
    if expected["dirty_state"] == "dirty" or "snapshot_sha256" in expected:
        return "unknown" if snapshot is None else (
            "matched" if expected.get("snapshot_sha256") == snapshot else "mismatch")
    # The clean assertion comes from the operator. The observed scope can contradict it.
    return "matched"


def summarize(records, origins, context, project_id, snapshot, git, report):
    result = {
        "contract_binding": "unbound", "source_binding": "unknown", "protected_inputs": "unknown",
        "evidence_freshness": "unknown", "handoff_freshness": "unknown",
        "records": [], "grants": [], "prerequisites": [], "actions": [], "validation": None,
    }
    if not records and context is None:
        return result

    def emit(code, digest=None, **fields):
        report(code, **({"references": [reference(origins[digest])]} if digest in origins else {}), **fields)

    selected = {}
    contract_eligible = False
    validator = None
    contract = None
    contract_sha = context["contract_sha256"] if context else None
    same_project = bool(context and context["project_id"] == project_id)
    if not context or not project_id:
        emit("lifecycle_trust_missing")
    elif not same_project:
        result["contract_binding"] = "mismatch"
        emit("lifecycle_project_mismatch")
    else:
        contract = records.get(contract_sha, {})
        if contract.get("kind") == "task_contract" and task_key(contract) == task_key(context):
            result["contract_binding"] = "bound"
            result["protected_inputs"] = "matched" if context["inputs"] == contract["inputs"] else "mismatch"
        else:
            result["contract_binding"] = "mismatch"
            emit("accepted_contract_mismatch", contract_sha)
            contract = None
        result["source_binding"] = observe_source(context["source"], git, snapshot)
        if result["source_binding"] != "matched":
            emit("current_source_" + result["source_binding"], contract_sha)
    can_validate = bool(contract and result["source_binding"] == "matched"
                        and result["protected_inputs"] == "matched")
    if contract and result["protected_inputs"] != "matched":
        emit("frozen_input_mismatch", contract_sha)

    stale = set()
    if context:
        for digest, record in records.items():
            kind = record["kind"]
            if record.get("project_id") != context["project_id"]:
                if kind == "evidence_receipt" or kind == "evidence_reference":
                    selected[digest] = record
                elif kind != "task_contract":
                    stale.add(digest)
                continue
            if kind in {"attempt", "evidence_receipt", "quality_assessment", "handoff"} and (
                task_key(record) != task_key(context) or record["contract_sha256"] != contract_sha
                or any(field in record and record[field] != context[field] for field in ("source", "inputs"))
            ):
                stale.add(digest)
            else:
                selected[digest] = record

    if can_validate:
        # Preserve any historic attempt that a current attempt explicitly resumes.
        for item in tuple(selected.values()):
            if item["kind"] == "attempt" and item.get("resumes") in records:
                selected[item["resumes"]] = records[item["resumes"]]
        validator = CurrentValidation(context, selected)
        review_ready, human_accepted, resume_ready = validator.validate()
        contract_eligible = not any(item["location"] in {"contract", "records"} or
                                    item["location"].startswith("context/")
                                    for item in validator.errors)
        result["validation"] = {
            "review_ready": review_ready, "human_accepted": human_accepted, "resume_ready": resume_ready,
            "diagnostics": sorted(validator.errors, key=lambda error: (error["location"], error["code"])),
        }
        receipt_states = set()
        for item in context["checks"].values():
            received = item["receipt_sha256"]
            receipt_states.add("current" if contract_eligible and received in validator.valid_receipts else
                               "stale" if received in stale else "blocked")
        result["evidence_freshness"] = ("current" if receipt_states == {"current"} else
                                        "partial" if "current" in receipt_states else
                                        "stale" if receipt_states == {"stale"} else "blocked")
        if any(item["kind"] == "handoff" for item in records.values()):
            result["handoff_freshness"] = ("current" if resume_ready and contract_eligible else "blocked" if resume_ready is not None
                                           else "stale")
    elif contract:
        result["evidence_freshness"] = "blocked"
        result["handoff_freshness"] = "blocked"

    for digest, record in sorted(records.items(), key=lambda item: origins[item[0]]["path"]):
        ref = reference(origins[digest])
        kind = record["kind"]
        status = "unverified"
        if same_project and (digest in stale or kind == "task_contract" and digest != contract_sha
                             and task_key(record) == task_key(context)):
            status = "historical"
            emit("stale_" + kind, digest)
        elif kind == "task_contract" and digest == contract_sha and contract:
            status = "bound"
        elif validator and contract_eligible and digest in validator.valid_receipts:
            status = "current"
        elif (validator and kind == "handoff" and result["handoff_freshness"] == "current"
              and digest == context.get("handoff_approval", {}).get("handoff_sha256")):
            status = "current"
        entry = {"kind": kind, "sha256": digest, "status": status, "reference": ref}
        for field in ("task_id", "outcome", "availability", "reason", "limitations", "omitted_checks", "blockers",
                      "human_gates"):
            if field in record:
                entry[field] = record[field]
        if kind == "quality_assessment":
            entry["dimensions"] = {name: item["status"] for name, item in record["dimensions"].items()}
        result["records"].append(entry)
        if kind in {"task_contract", "handoff"}:
            result["grants"].append({"recorded_grant": record["grant"], "reference": ref, "status": status})
            prerequisites = record.get("dependencies", []) + record.get("prerequisites", [])
            if prerequisites:
                result["prerequisites"].append({"recorded_prerequisites": prerequisites, "reference": ref,
                                                "status": status})
        if kind == "handoff":
            action = record["next_action"]
            result["actions"].append({"status": "recommendation", "reference": ref,
                                      "recorded_action": {**action, "recorded_status": action["status"],
                                                          "status": "recommendation"},
                                      "record_status": status})
    return result
