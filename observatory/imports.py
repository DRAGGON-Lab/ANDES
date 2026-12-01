"""Project explicitly selected external evidence to closed archive facts."""
from collections import Counter
import re

from validate_experience import FORMAT, LOCAL_SCHEMAS, SCHEMA, StrictValidator
from validate_task_evidence import (
    MAX_RECORD_BYTES, CurrentValidation, bound_to, receipt_references, structural_errors, task_key,
)

from .contracts import MAX_EVENTS, TRANSACTION_BYTES, Refusal, bounded_read, check_field, decode, digest, encode, instant

GITHUB_VERSION = "1.0.0"
GITHUB_KINDS = {
    "pull_request": {"number", "state", "opened_at", "closed_at"},
    "review": {"number", "pull_request_id", "state", "submitted_at", "findings"},
    "commit": {"oid", "pull_request_id", "committed_at"},
    "ci": {"attempt", "commit_oid", "state", "completed_at"},
    "issue": {"number", "state", "opened_at", "closed_at"},
}
GITHUB_STATES = {
    "pull_request": {"open", "closed", "merged"},
    "review": {"approved", "changes_requested", "commented", "dismissed"},
    "ci": {"success", "failure", "cancelled", "skipped", "neutral", "timed_out", "unknown"},
    "issue": {"open", "closed"},
}
A31_KINDS = {"task_contract", "attempt", "evidence_receipt", "quality_assessment", "handoff"}


def checked_a31(raw):
    document = decode(raw)
    try:
        if structural_errors(document):
            raise Refusal("invalid_a31_record")
    except RecursionError:
        raise Refusal("invalid_a31_record") from None
    return document


def projected_source(source):
    if source["kind"] == "git":
        return {field: source[field] for field in ("kind", "commit", "dirty_state")}
    return {"kind": source["kind"]}


def pins(references, project):
    return sorted({ref["evidence_sha256"] for ref in references
                   if ref.get("project_id") == project and "evidence_sha256" in ref})


def project_a31(context_path, paths):
    """Use independently selected caller context. Unknown evidence stays unknown."""
    if not 0 < len(paths) < MAX_EVENTS:
        raise Refusal("a31_record_count_limit")
    raw = bounded_read(context_path, MAX_RECORD_BYTES)
    context_pin = digest(raw)
    context = checked_a31(raw)
    if context["kind"] != "validation_context":
        raise Refusal("a31_context_required")
    records = {}
    total = len(raw)
    for path in paths:
        raw = bounded_read(path, MAX_RECORD_BYTES)
        total += len(raw)
        if total > TRANSACTION_BYTES:
            raise Refusal("a31_transaction_input_limit")
        record = checked_a31(raw)
        if record["kind"] not in A31_KINDS | {"evidence_reference"}:
            raise Refusal("unexpected_a31_record_kind")
        if digest(raw) in records:
            raise Refusal("duplicate_a31_record")
        records[digest(raw)] = record

    verifier = CurrentValidation(context, records)
    review_ready, accepted, resume = verifier.validate()
    if not verifier.contract_ready:
        raise Refusal("a31_contract_authority_unverified")
    diagnostics = Counter(item["code"] for item in verifier.errors)
    project, task = task_key(context)
    contract_pin = context["contract_sha256"]
    entries = []
    contract = records[contract_pin]
    current_attempts = {}
    projected = {pin for pin, value in records.items() if task_key(value) == (project, task)
                 and value["kind"] in A31_KINDS}
    for pin in sorted(projected):
        value = records[pin]
        kind = value["kind"]
        refs = []
        fact = {"task_id": task, "schema_version": value["schema_version"], "provenance": "observed"}
        if kind != "task_contract":
            fact["contract_sha256"] = value["contract_sha256"]
            refs.append(value["contract_sha256"])
        if kind == "task_contract":
            fact["contract_sha256"] = pin
            fact["rigour"] = value["rigour"]["required"]
            if "learning_mode" in value:
                fact["learning_mode"] = value["learning_mode"]
            if value.get("supersedes"):
                fact["supersedes"] = value["supersedes"]
                refs.append(value["supersedes"])
        elif kind == "attempt":
            fact.update(attempt_id=value["attempt_id"], outcome=value["outcome"])
            if value.get("resumes"):
                refs.append(value["resumes"])
            if bound_to(value, context) and value["source"] == context["source"] and value["inputs"] == context["inputs"]:
                current_attempts[pin] = value
        elif kind == "evidence_receipt":
            fact.update(check_id=value["check_id"], attempt_sha256=value["attempt_sha256"],
                        outcome=value["outcome"], purpose=value["purpose"],
                        observed_at=value.get("observed_at"),
                        outputs=[{name: output[name] for name in ("id", "sha256", "type")}
                                 for output in value["outputs"]])
            refs += [value["attempt_sha256"], *pins(receipt_references(value), project)]
        elif kind == "quality_assessment":
            fact["dimensions"] = {dim: status["status"] for dim, status in value["dimensions"].items()}
            for status in value["dimensions"].values():
                refs.extend(pins(status["evidence"], project))
        elif kind == "handoff":
            fact["blocked"] = bool(value["blockers"] or value["human_gates"])
            refs.extend(pins(value["changed_artifacts"] + value["evidence"], project))
        if "source" in value:
            fact["source"] = projected_source(value["source"])
        fact["requires"] = sorted(set(refs))
        entries.append((kind, pin, pin, fact))
    support = sorted({pin for namespace, pin in verifier.support if namespace == project} & projected)
    checks = []
    for check_id, expected in context["checks"].items():
        receipt_pin = expected["receipt_sha256"]
        receipt = records.get(receipt_pin, {})
        issues = {item["code"] for item in verifier.errors if item["location"] == f"checks/{check_id}"}
        outcome = receipt.get("outcome")
        measured = receipt_pin in verifier.valid_receipts or (
            issues <= {"required_check_not_passed"}
            and outcome in {"failed", "timed_out", "partial", "interrupted"}
            and not receipt.get("references") and not receipt.get("reviews")
            and check_id in verifier.checks)
        checks.append({"check_id": check_id, "receipt_sha256": receipt_pin,
                       "outcome": outcome if measured else None, "current": measured})
    if diagnostics["receipt_stale_inputs"]:
        freshness = "stale"
    elif checks and all(check["current"] for check in checks) and not diagnostics.keys() & {
        "missing_required_check", "unresolved_external_evidence", "invalid_external_provenance",
        "unresolved_evidence_reference",
    }:
        freshness = "current"
    else:
        freshness = "unresolved"
    verification = {
        "checks": checks,
        "task_id": task, "contract_sha256": contract_pin, "context_sha256": context_pin,
        "evidence_freshness": freshness,
        "review_ready": review_ready, "human_accepted": accepted, "resume_ready": resume,
        "diagnostics": dict(diagnostics), "requires": sorted(projected), "provenance": "observed",
    }
    verification_pin = digest(encode([context_pin, sorted(projected)]))
    entries.append(("verification", verification_pin, verification_pin, verification))
    if accepted:
        entries.append(("acceptance", verification_pin, digest(encode([verification_pin, support])), {
            "task_id": task, "contract_sha256": contract_pin, "context_sha256": context_pin,
            "requires": [verification_pin], "support_sha256": support, "provenance": "human_feedback",
        }))
    for pin, attempt in current_attempts.items():
        # Use the exact source for the existing v1 attempt binding checks.
        key = "/".join((task, contract_pin, attempt["attempt_id"], pin))
        value = {"project_id": project, "task_id": task, "contract_sha256": contract_pin,
                 "attempt_id": attempt["attempt_id"], "attempt_sha256": pin, "source": attempt["source"],
                 "rigour": contract["rigour"]["required"], "provenance": "observed",
                 "requires": [contract_pin, pin]}
        if "learning_mode" in contract:
            value["learning_mode"] = contract["learning_mode"]
        entries.append(("binding", key, digest(encode(value)), value))
    return project, entries


def number(value):
    if type(value) is not int or not 0 < value < 2 ** 63:
        raise Refusal("invalid_github_number")
    return value


def oid(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value):
        raise Refusal("invalid_github_commit")


def optional_time(value):
    if value is not None:
        return instant(value)
    return None


def github_fact(item):
    kind = item.get("kind") if isinstance(item, dict) else None
    if not isinstance(kind, str) or kind not in GITHUB_KINDS or set(item) != {"kind", "id"} | GITHUB_KINDS[kind]:
        raise Refusal("invalid_github_fact_fields")
    if kind == "commit":
        oid(item["oid"])
        if item["id"] != item["oid"]:
            raise Refusal("invalid_github_commit_identity")
    else:
        number(item["id"])
    if kind in GITHUB_STATES and item["state"] not in sorted(GITHUB_STATES[kind]):
        raise Refusal("invalid_github_state")
    if kind in {"pull_request", "issue"}:
        number(item["number"])
        opening = instant(item["opened_at"])
        closing = optional_time(item["closed_at"])
        if (closing is not None and closing < opening) or (closing is None) != (item["state"] == "open"):
            raise Refusal("invalid_github_lifecycle")
    if kind == "review":
        number(item["pull_request_id"])
        optional_time(item["submitted_at"])
        findings = item["findings"]
        if type(findings) is not int or not 0 <= findings < 2 ** 31:
            if findings != {"omission": "not_observed"}:
                raise Refusal("invalid_github_findings")
    if kind == "commit":
        number(item["pull_request_id"])
        optional_time(item["committed_at"])
    if kind == "ci":
        number(item["attempt"])
        oid(item["commit_oid"])
        optional_time(item["completed_at"])


def project_github(raw):
    document = decode(raw)
    if (not isinstance(document, dict)
            or set(document) != {"schema_version", "project_id", "repository_id", "observed_at", "facts"}
            or document["schema_version"] != GITHUB_VERSION):
        raise Refusal("unsupported_github_metadata_contract")
    project = document["project_id"]
    check_field("uuid", project)
    repository = number(document["repository_id"])
    observed = instant(document["observed_at"])
    if not isinstance(document["facts"], list) or not 0 < len(document["facts"]) <= MAX_EVENTS:
        raise Refusal("github_fact_count_limit")
    result = []
    for item in document["facts"]:
        github_fact(item)
        if any(instant(value) > observed for name, value in item.items() if name.endswith("_at") and value is not None):
            raise Refusal("github_metadata_future_fact")
        kind = item["kind"]
        identity = f"{repository}/{item['id']}"
        # Version each lifecycle observation while preserving its stable identity.
        if kind == "ci":
            identity += f"/{item['attempt']}"
        value = {**item, "repository_id": repository, "stable_id": identity,
                 "observed_at": document["observed_at"], "provenance": "observed"}
        pin = digest(encode(value))
        result.append(("github_" + kind, identity + "/" + observed.isoformat(), pin, value))
    return project, result



def project_lineage(raw):
    document = decode(raw)
    if (not isinstance(document, dict) or set(document) != {"schema_version", "project_id", "parent_tasks"}
            or document["schema_version"] != "1.0.0"):
        raise Refusal("unsupported_lineage_contract")
    project = document["project_id"]
    check_field("uuid", project)
    relations = document["parent_tasks"]
    if not isinstance(relations, list) or not 0 < len(relations) <= MAX_EVENTS:
        raise Refusal("lineage_count_limit")
    validator = StrictValidator({"$ref": SCHEMA["$id"] + "#/$defs/parent_task"},
                                registry=LOCAL_SCHEMAS, format_checker=FORMAT)
    proof = digest(raw)
    records = []
    for relation in relations:
        if not validator.is_valid(relation):
            raise Refusal("invalid_parent_relation")
        child, parent = relation["child"], relation["parent"]
        if child["project_id"] != project or parent["project_id"] != project or child["task_id"] == parent["task_id"]:
            raise Refusal("invalid_parent_project_or_task")
        value = {**relation, "authorization_sha256": proof,
                 "requires": [child["contract_sha256"], parent["contract_sha256"]]}
        identity = "/".join((child["task_id"], child["contract_sha256"]))
        records.append(("parent", identity, digest(encode(value)), value))
    return project, records
