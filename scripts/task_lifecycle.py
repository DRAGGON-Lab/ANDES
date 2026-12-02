"""Manage project-owned ANDES task contracts and observations offline."""
import sys

sys.dont_write_bytecode = True

import argparse
import fcntl
import os
from pathlib import Path
import stat

from orient_project import Diagnostics, SHA, canonical, check_freshness, digest, verify_index
from orientation_git import git_observation
from orientation_paths import (
    MAX_INDEX_BYTES, MAX_SOURCES, Project, Refusal, export_new, external_read, physical_directory,
    publish_new, read_regular, relative,
)
from orientation_records import observe_source
from resolve_release import parse_json
from task_capture import captured_records, record_observation
from task_handoff import draft_handoff, inspect_handoff, interruption, transfer_context, validate_action
from task_verify import selected_artifacts, selected_records, verify
from validate_task_evidence import (
    CurrentValidation, LIFECYCLE, MAX_RECORD_BYTES, RIGOUR, criteria_by_id, structural_errors,
    task_key,
)


RISK_LEVELS = {
    "disposable-exploration": "L0",
    "bounded-engineering": "L1",
    "consequential-interface": "L2",
    "central-scientific-claim": "L3",
    "high-risk": "L3",
}
ORIENTATION_CONFLICTS = {
    "ambiguous_precedence", "conflicting_bound_declaration", "decision_disposition_missing", "diagnostic_limit",
    "trust_digest_mismatch", "trust_source_unavailable",
}
ORIENTATION_CONTROLS = {"bindings": "bindings", "validation_context": "orientation_context"}
GENERATED_FIELDS = {"schema_version", "kind", "source", "rigour", "supersedes"}
TASK_FIELDS = LIFECYCLE["$defs"]["task_contract"]["properties"].keys() - GENERATED_FIELDS
VERSION = "1.0.0"


def load_record(raw, kind):
    value = parse_json(raw, kind)
    if not isinstance(value, dict) or value.get("kind") != kind or structural_errors(value):
        raise Refusal("invalid_" + kind)
    return value


def check_inventory(project, raw, expected):
    if digest(raw) != expected:
        raise Refusal("source_inventory_pin_mismatch")
    inventory = parse_json(raw, "source inventory")
    if not isinstance(inventory, list) or not 1 <= len(inventory) <= MAX_SOURCES:
        raise Refusal("invalid_source_inventory")
    previous = ""
    captured = {}
    missing = []
    for entry in inventory:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise Refusal("invalid_source_inventory")
        path = entry["path"]
        relative(path)
        if path <= previous:
            raise Refusal("invalid_source_inventory")
        previous = path
        if entry.keys() == {"path", "deleted"} and entry["deleted"] is True:
            try:
                project.target(path)
            except FileNotFoundError:
                missing.append(path)
                continue
            raise Refusal("source_inventory_mismatch")
        if (entry.keys() != {"path", "sha256"} or not isinstance(entry["sha256"], str)
                or not SHA.fullmatch(entry["sha256"])):
            raise Refusal("invalid_source_inventory")
        try:
            contents, identity = project.read(path)
        except (ValueError, OSError):
            raise Refusal("source_inventory_mismatch") from None
        if digest(contents) != entry["sha256"]:
            raise Refusal("source_inventory_mismatch")
        captured[path] = (contents, identity)
    for path, observed in project.directories.items():
        if project.directory_stamp(path) != observed:
            raise Refusal("source_inventory_mismatch")
    return captured, missing


def check_orientation(args, root, fd, context):
    info = os.fstat(fd)
    raw = external_read(args.orientation, info, MAX_INDEX_BYTES)
    if digest(raw) != args.orientation_sha256:
        raise Refusal("orientation_pin_mismatch")
    packet = parse_json(raw, "project orientation")
    verify_index(packet)
    index, observations = packet["index"], packet["observations"]
    if index.get("project_id") != context["project_id"]:
        raise Refusal("project_id_mismatch")
    if index["scope"] != args.scope:
        raise Refusal("orientation_scope_mismatch")
    report = Diagnostics()
    captured = check_freshness(root, fd, packet, report)
    if report.items:
        raise Refusal("stale_orientation")
    pins = {
        key: digest(external_read(path, info, MAX_RECORD_BYTES))
        for key, argument in ORIENTATION_CONTROLS.items() if (path := getattr(args, argument))
    }
    if pins != observations.get("control_sha256", {}):
        raise Refusal("orientation_control_mismatch")

    if any(item["code"] in ORIENTATION_CONFLICTS for item in index["diagnostics"]):
        raise Refusal("orientation_authority_conflict")

    expected = context["source"]
    snapshot = expected.get("snapshot_sha256")
    if observations.get("caller_snapshot_sha256") != snapshot:
        raise Refusal("orientation_source_mismatch")
    git = observations["git"]
    extra = {}
    if snapshot:
        if not args.source_inventory:
            raise Refusal("source_inventory_required")
        project = Project(fd)
        raw_inventory = external_read(args.source_inventory, info, MAX_RECORD_BYTES)
        extra, missing = check_inventory(project, raw_inventory, snapshot)
        if git["kind"] == "git":
            git = git_observation(fd, root, {**captured, **extra}, missing=missing)
    elif args.source_inventory:
        raise Refusal("source_inventory_unpinned")
    if observe_source(expected, git, snapshot, ()) != "matched":
        raise Refusal("orientation_source_mismatch")
    return set(captured) | set(extra)


def load_frozen(store, pin, role):
    try:
        raw, _ = read_regular(store, pin + ".json", MAX_RECORD_BYTES, "record_size_limit")
    except FileNotFoundError:
        raise Refusal("unresolved_" + role) from None
    if digest(raw) != pin:
        raise Refusal(role + "_pin_mismatch")
    return load_record(raw, "task_contract")


def load_prior(store, context):
    pin = context["previous_contract_sha256"]
    if pin is None:
        return None
    prior = load_frozen(store, pin, "predecessor")
    if task_key(prior) != task_key(context):
        raise Refusal("predecessor_task_mismatch")
    return prior


def preserve_hard_gates(prior, contract):
    current = criteria_by_id(contract)
    for key, item in criteria_by_id(prior).items():
        if item["gate"] != "hard":
            continue
        new = current.get(key)
        if (not new or new["gate"] != "hard" or new["condition"] != item["condition"]
                or any(new["checks"].get(check) != value for check, value in item["checks"].items())):
            raise Refusal("hard_gate_weakened")
    if prior["human_gate"] and not contract["human_gate"]:
        raise Refusal("hard_gate_weakened")


def compile_contract(facts, context, prior, scope):
    if not isinstance(facts, dict) or facts.keys() != {"risks", "requested_rigour", "task"}:
        raise Refusal("invalid_task_facts")
    risks, requested, task = facts["risks"], facts["requested_rigour"], facts["task"]
    if (not isinstance(task, dict) or task.keys() - TASK_FIELDS or requested not in RIGOUR
            or not isinstance(risks, list) or not risks or any(not isinstance(risk, str) for risk in risks)):
        raise Refusal("invalid_task_facts")
    if any(risk not in RISK_LEVELS for risk in risks):
        raise Refusal("unresolved_risk")
    risk_floor = max((RISK_LEVELS[risk] for risk in risks), key=RIGOUR.index)
    levels = {"risk_floor": risk_floor, "requested": requested, "caller_minimum": context["minimum_rigour"]}
    if prior:
        levels["prior_required"] = prior["rigour"]["required"]
    required = max(levels.values(), key=RIGOUR.index)
    routing = {**levels, "required": required, "risks": sorted(set(risks)),
               "determined_by": [name for name, level in levels.items() if level == required]}

    contract = {**task, "schema_version": VERSION, "kind": "task_contract",
                "source": context["source"], "rigour": {"requested": requested, "required": required}}
    if prior:
        contract["supersedes"] = context["previous_contract_sha256"]
    if structural_errors(contract):
        raise Refusal("invalid_task_contract")
    if task_key(contract) != task_key(context):
        raise Refusal("task_identity_mismatch")
    if contract["owner"] != context["owner"]:
        raise Refusal("owner_mismatch")
    reviewer = contract.get("reviewer")
    if reviewer and (reviewer["id"] == contract["owner"]["id"] or reviewer["type"] == "tool"):
        raise Refusal("reviewer_not_independent")
    for path in contract["grant"]["scope"]["write_paths"]:
        relative(path)
        if scope != "." and path != scope and not path.startswith(scope + "/"):
            raise Refusal("unauthorized_contract_scope")
    if prior:
        preserve_hard_gates(prior, contract)
    return contract, routing


def contract_diagnostics(contract, context, prior, *, propose=False):
    records = {context["previous_contract_sha256"]: prior} if prior else {}
    validation = CurrentValidation(context, records)
    validation.contract(contract)
    # L0 contracts may freeze for exploration. Current verification still withholds gate credit.
    deferred = {"exploratory_contract"}
    if propose:
        deferred.add("revision_approval_required")
    return [item for item in validation.errors if item["code"] not in deferred]


def run_contract(args, info, store, context, prior):
    facts = parse_json(external_read(args.facts, info, MAX_RECORD_BYTES), "task facts")
    contract, routing = compile_contract(facts, context, prior, args.scope)
    proposing = args.command == "propose"
    raw = canonical(contract) if proposing else external_read(args.candidate, info, MAX_RECORD_BYTES)
    pin = digest(raw)
    if not proposing:
        if pin != context["contract_sha256"]:
            raise Refusal("contract_pin_mismatch")
        if load_record(raw, "task_contract") != contract:
            raise Refusal("contract_candidate_mismatch")
    validation_context = {**context, "contract_sha256": pin}
    errors = contract_diagnostics(contract, validation_context, prior, propose=proposing)
    if errors:
        return {"status": "blocked", "diagnostics": errors}
    if proposing:
        if len(raw) > MAX_RECORD_BYTES:
            raise Refusal("record_size_limit")
        export_new(args.output, info, raw)
    else:
        name = pin + ".json"
        try:
            publish_new(store, name, raw)
        except FileExistsError:
            existing, identity = read_regular(store, name, MAX_RECORD_BYTES, "record_size_limit")
            if existing != raw or identity["mode"] & 0o077:
                raise Refusal("frozen_record_conflict") from None
    return {"status": "proposed" if proposing else "frozen", "contract_sha256": pin, "routing": routing}


def current_contract(store, context, prior, scope):
    contract = load_frozen(store, context["contract_sha256"], "contract")
    if task_key(contract) != task_key(context):
        raise Refusal("task_identity_mismatch")
    for path in contract["grant"]["scope"]["write_paths"]:
        relative(path)
        if scope != "." and path != scope and not path.startswith(scope + "/"):
            raise Refusal("unauthorized_contract_scope")
    if prior:
        preserve_hard_gates(prior, contract)
    return contract


def handoff_inputs(args, info):
    action_raw = external_read(args.action, info, MAX_RECORD_BYTES)
    attempt_raw = external_read(args.interrupted_attempt, info, MAX_RECORD_BYTES)
    receipt_raw = external_read(args.interrupted_receipt, info, MAX_RECORD_BYTES)
    return (parse_json(action_raw, "handoff action"), digest(action_raw),
            load_record(attempt_raw, "attempt"), digest(attempt_raw),
            load_record(receipt_raw, "evidence_receipt"), digest(receipt_raw))


def run_resume(args, root, fd, store, sources, context, context_pin, contract, prior):
    info = os.fstat(fd)
    raw = external_read(args.handoff, info, MAX_RECORD_BYTES)
    handoff, handoff_pin = load_record(raw, "handoff"), digest(raw)
    old_context = load_record(external_read(args.handoff_context, info, MAX_RECORD_BYTES),
                              "validation_context")
    transfer_context(handoff, handoff_pin, context, old_context, contract, prior)
    old_predecessor = load_prior(store, old_context)

    action, action_pin, attempt, attempt_pin, receipt, receipt_pin = handoff_inputs(args, info)
    interruption(old_context, prior, action, attempt, attempt_pin, receipt)
    approval = parse_json(external_read(args.approval, info, MAX_RECORD_BYTES), "measurement approval")
    validate_action(handoff, action, action_pin, attempt_pin, receipt_pin, approval)
    selected = selected_records(args.record, info)
    invalid, diagnostics = selected_artifacts(args.artifact, info, selected, old_context)
    refused = inspect_handoff(old_context, prior, old_predecessor, handoff, handoff_pin,
                              selected, invalid, diagnostics, action["check_id"])
    if refused:
        return refused
    result = captured_records(approval, context, context_pin, contract, root, fd, store, sources,
                              resumes=attempt_pin, handoff_pin=handoff_pin)
    return {**result, "resumes": attempt_pin, "handoff_sha256": handoff_pin}


def run(args, root, fd, store):
    info = os.fstat(fd)
    context_raw = external_read(args.context, info, MAX_RECORD_BYTES)
    context = load_record(context_raw, "validation_context")
    prior = load_prior(store, context)
    if args.command in {"propose", "freeze"}:
        check_orientation(args, root, fd, context)
        return run_contract(args, info, store, context, prior)

    contract = current_contract(store, context, prior, args.scope)
    if args.command == "verify":
        selected = selected_records(args.record, info)
        invalid, diagnostics = selected_artifacts(args.artifact, info, selected, context)
        source_error = None
        try:
            check_orientation(args, root, fd, context)
        except (OSError, ValueError, RecursionError) as error:
            source_error = error.code if isinstance(error, Refusal) else "unreadable_or_invalid_source"
        return verify(context, contract, prior, selected, invalid, diagnostics, source_error)

    sources = check_orientation(args, root, fd, context)
    errors = contract_diagnostics(contract, context, prior)
    if errors:
        return {"status": "blocked", "diagnostics": errors}
    if args.command == "handoff":
        details = parse_json(external_read(args.details, info, MAX_RECORD_BYTES), "handoff details")
        raw = draft_handoff(context, contract, details, *handoff_inputs(args, info))
        if len(raw) > MAX_RECORD_BYTES:
            raise Refusal("record_size_limit")
        export_new(args.output, info, raw)
        return {"status": "proposed", "handoff_sha256": digest(raw)}

    if args.command == "resume":
        return run_resume(args, root, fd, store, sources, context, digest(context_raw), contract, prior)
    if args.command == "capture":
        approval = parse_json(external_read(args.approval, info, MAX_RECORD_BYTES), "measurement approval")
        return captured_records(approval, context, digest(context_raw), contract, root, fd, store, sources)
    attempt_raw = external_read(args.attempt, info, MAX_RECORD_BYTES)
    receipt_raw = external_read(args.receipt, info, MAX_RECORD_BYTES)
    attempt = load_record(attempt_raw, "attempt")
    receipt = load_record(receipt_raw, "evidence_receipt")
    return record_observation(store, contract, context, attempt, attempt_raw, receipt, receipt_raw, {})


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    handoff_inputs = ("--action", "--interrupted-attempt", "--interrupted-receipt")
    required = {
        "propose": ("--facts", "--output"),
        "freeze": ("--facts", "--candidate"),
        "capture": ("--approval",),
        "record": ("--attempt", "--receipt"),
        "verify": (),
        "handoff": ("--details", "--output", *handoff_inputs),
        "resume": ("--handoff", "--handoff-context", "--approval", *handoff_inputs),
    }
    for command, inputs in required.items():
        step = commands.add_parser(command, allow_abbrev=False)
        for field in ("--project", "--orientation", "--context", "--store", *inputs):
            step.add_argument(field, type=Path, required=True)
        step.add_argument("--orientation-sha256", required=True)
        step.add_argument("--scope", default=".")
        for field in ("--source-inventory", "--bindings", "--orientation-context"):
            step.add_argument(field, type=Path)
        if command in {"verify", "resume"}:
            step.add_argument("--record", action="append", type=Path, default=[])
            step.add_argument("--artifact", action="append", default=[], metavar="RECEIPT_SHA256:ID=PATH")
    return parser.parse_args()


def main():
    args = parse_args()
    root = args.project.absolute()
    try:
        if root == Path("/"):
            raise Refusal("unsafe_path")
        with physical_directory(root) as fd, physical_directory(
                args.store.absolute(), (os.fstat(fd),)) as store:
            metadata = os.fstat(store)
            if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
                raise Refusal("store_not_private")
            try:
                operation = fcntl.LOCK_EX if args.command in {"capture", "resume"} else fcntl.LOCK_SH
                fcntl.flock(fd, operation | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refusal("checkout_busy") from None
            result = run(args, root, fd, store)
    except (OSError, ValueError, RecursionError) as error:
        result = {"status": "blocked", "diagnostics": [
            {"code": error.code if isinstance(error, Refusal) else "unreadable_or_invalid_input"}]}
    sys.stdout.buffer.write(canonical({"schema_version": VERSION, **result}))
    return int(result["status"] == "blocked")


if __name__ == "__main__":
    sys.exit(main())
