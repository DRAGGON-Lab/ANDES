"""Check explicitly supplied synthetic ANDES Observatory events offline."""
import sys

sys.dont_write_bytecode = True

import argparse
import contextlib
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat

from detect_secrets.core.log import log as scanner_log
from detect_secrets.settings import get_plugins, transient_settings
from jsonschema import Draft202012Validator, validators
from referencing import Resource

from check_secrets import PLUGINS
from resolve_release import parse_json
from validate_task_evidence import FORMAT, REGISTRY, SCHEMAS

MAX_EVENT_BYTES = 64 * 1024
MAX_CONTEXT_BYTES = 1024 * 1024
MAX_EVENTS = 1024

SCHEMA = json.loads((SCHEMAS / "experience-event-v1.schema.json").read_bytes())
CONTEXT = SCHEMA["$defs"]["validation_context"]
LOCAL_SCHEMAS = REGISTRY.with_resource(SCHEMA["$id"], Resource.from_contents(SCHEMA))
StrictValidator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("integer", lambda _, value: type(value) is int),
)
EVENT_VALIDATOR = StrictValidator(SCHEMA, registry=LOCAL_SCHEMAS, format_checker=FORMAT)
CONTEXT_VALIDATOR = StrictValidator({"$ref": SCHEMA["$id"] + "#/$defs/validation_context"},
                                    registry=LOCAL_SCHEMAS, format_checker=FORMAT)
GRANT_FIELDS = ("collector", "policy_sha256", "access", "retention_until")
# These credential prefixes fit the A3.1 identifier grammar. The locked
# scanner's GitHub pattern covers classic tokens and its npm coverage expects
# assignment syntax. Deny these shapes in arbitrary metadata positions.
SUPPLEMENTAL_PATTERN = re.compile(r"(?:github_pat_|npm_)[a-z0-9_]{16,}", re.IGNORECASE)
RESOURCE_UNITS = {
    "elapsed_time": "milliseconds", "cpu_time": "milliseconds",
    "input_tokens": "tokens", "output_tokens": "tokens", "cached_input_tokens": "tokens",
    "reasoning_tokens": "tokens", "memory": "bytes", "bytes_read": "bytes", "bytes_written": "bytes",
    "requests": "count", "tool_calls": "count",
}


class InputTooLarge(ValueError):
    pass


def read_json(path, limit):
    # Reject pipes, devices and final-component symlinks before reading any bytes.
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("expected a regular file")
        if info.st_size > limit:
            raise InputTooLarge
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise InputTooLarge
    return hashlib.sha256(raw).hexdigest(), parse_json(raw, "input")


def structure_errors(record, label, validator, fields):
    if isinstance(record, dict) and record.get("dataset") == "live":
        return {("live_dataset_refused", f"{label}/dataset")}
    errors = set()
    try:
        for error in validator.iter_errors(record):
            # Emit only schema-known first-level locations. Untrusted keys and
            # array indices never become part of diagnostics.
            field = next(iter(error.absolute_path), None)
            location = f"{label}/{field}" if field in fields else label
            errors.add((f"invalid_{label}", location))
    except RecursionError:
        # Overnested invalid input can exhaust a validator's error formatter.
        return {(f"invalid_{label}", label)}
    return errors


def contract_key(project, task):
    return project, task["task_id"], task["contract_sha256"]


def attempt_key(project, task):
    return (*contract_key(project, task), task["attempt_id"], task["attempt_sha256"])


def contains_cycle(edges):
    complete = set()
    for node in edges:
        path = set()
        while node in edges and node not in complete:
            if node in path:
                return True
            path.add(node)
            node = edges[node]
        complete.update(path)
    return False


class SyntheticContext:
    def __init__(self, context, errors):
        self.as_of = datetime.fromisoformat(context["as_of"])
        self.grants = {}
        self.bindings = {}
        self.parent_tasks = {}
        self.public_approvals = {(item["project_id"], item["event_sha256"])
                                 for item in context["public_approvals"]}

        for grant in context["grants"]:
            key = grant["project_id"], grant["consent_ref"]
            start = datetime.fromisoformat(grant["starts_at"])
            end = datetime.fromisoformat(grant["ends_at"])
            retention = datetime.fromisoformat(grant["retention_until"])
            if start >= min(end, retention):
                errors.add(("consent_window_invalid", "context/grants"))
            if key in self.grants:
                errors.add(("consent_ambiguous", "context/grants"))
            self.grants[key] = grant, start, end, retention

        contracts, attempts, contract_owners, attempt_owners = {}, set(), {}, {}
        for binding in context["task_bindings"]:
            project = binding["project_id"]
            contract = contract_key(project, binding)
            attempt = attempt_key(project, binding)
            attempt_id = project, binding["task_id"], binding["attempt_id"]
            claims = tuple(binding.get(field) for field in ("rigour", "learning_mode", "human_accepted"))
            if (contracts.setdefault(contract, claims) != claims
                    or contract_owners.setdefault((project, binding["contract_sha256"]), contract) != contract
                    or attempt_owners.setdefault((project, binding["attempt_sha256"]), attempt) != attempt
                    or attempt_id in attempts):
                errors.add(("task_binding_ambiguous", "context/task_bindings"))
            attempts.add(attempt_id)
            self.bindings[attempt] = binding

        for relation in context["parent_tasks"]:
            child = contract_key(relation["child"]["project_id"], relation["child"])
            parent = contract_key(relation["parent"]["project_id"], relation["parent"])
            if child[0] != parent[0] or child[1] == parent[1] or child not in contracts or parent not in contracts:
                errors.add(("parent_task_invalid", "context/parent_tasks"))
            elif self.parent_tasks.setdefault(child, parent) != parent:
                errors.add(("parent_task_ambiguous", "context/parent_tasks"))
        if contains_cycle(self.parent_tasks):
            errors.add(("parent_task_cycle", "context/parent_tasks"))

    def check_consent(self, event, errors):
        key = event["project_id"], event["consent_ref"]
        if key not in self.grants:
            errors.add(("consent_mismatch", "event/consent_ref"))
            return

        grant, start, end, retention = self.grants[key]
        if grant["status"] != "granted":
            errors.add(("consent_revoked", "event/consent_ref"))
        if event["event_type"] not in grant["event_types"]:
            errors.add(("consent_mismatch", "event/event_type"))
        for field in GRANT_FIELDS:
            if event[field] != grant[field]:
                errors.add(("consent_mismatch", f"event/{field}"))

        recorded = datetime.fromisoformat(event["recorded_at"])
        if not start <= recorded < end or recorded > self.as_of:
            errors.add(("event_time_outside_consent", "event/recorded_at"))
        observed = event["observation_time"].get("at")
        if observed is not None and not start <= datetime.fromisoformat(observed) <= recorded:
            errors.add(("event_time_outside_consent", "event/observation_time"))
        if self.as_of >= retention:
            errors.add(("retention_expired", "event/retention_until"))

    def check_task(self, event, errors):
        task = event["task"]
        if task["kind"] == "linked":
            binding = self.bindings.get(attempt_key(event["project_id"], task))
            if binding is None:
                errors.add(("task_binding_missing", "event/task"))
            elif binding["source"] != event["source"]:
                errors.add(("task_source_mismatch", "event/source"))


def check_resource(event, errors):
    if event["event_type"] != "resource_sample":
        return
    sample = event["data"][event["provenance"]]
    if RESOURCE_UNITS[sample["metric"]] != sample["unit"]:
        errors.add(("resource_unit_mismatch", "event/data"))
    scope = sample["scope"]
    if scope["kind"] != "operation" and scope["id"] != event[scope["kind"] + "_id"]:
        errors.add(("resource_scope_mismatch", "event/data"))


def check_states(events, parent_tasks, errors):
    states = {}
    ambiguous = set()
    for event in events:
        state = event.get("state")
        if state is None:
            continue
        project = event["project_id"]
        key = project, state["state_id"]
        definition = state, event["task"], event["source"]
        if states.setdefault(key, definition) != definition:
            errors.add(("state_definition_conflict", "event/state"))
            ambiguous.add(key)

    edges = {}
    for key, (state, task, _) in states.items():
        if state["kind"] == "root" or key in ambiguous:
            continue
        project = key[0]
        parent = state["parent"]["project_id"], state["parent"]["state_id"]
        if parent[0] != project:
            errors.add(("state_cross_project", "event/state"))
            continue
        if parent not in states:
            errors.add(("state_parent_missing", "event/state"))
            continue
        if parent in ambiguous:
            continue
        parent_task = states[parent][1]
        if task.get("task_id") != parent_task.get("task_id"):
            if (task["kind"] == "unlinked" or parent_task["kind"] == "unlinked"
                    or parent_tasks.get(contract_key(project, task)) != contract_key(project, parent_task)):
                errors.add(("state_task_relation_required", "event/state"))
        edges[key] = parent
    if contains_cycle(edges):
        errors.add(("state_cycle", "event/state"))


def check_public_export(records, context, errors):
    for digest, event in records:
        if event["access"] != "public":
            errors.add(("export_access_refused", "event/access"))
        if (event["project_id"], digest) not in context.public_approvals:
            errors.add(("export_digest_unapproved", "context/public_approvals"))
        if any("locator" in pin for pin in event.get("evidence", ())):
            errors.add(("export_locator_refused", "event/evidence"))
    if errors:
        return

    # Check decoded JSON in memory. Direct pattern matching uses no online
    # verification, filesystem scanner, allowlist comments or user settings.
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        previous = scanner_log.disabled
        scanner_log.disabled = True
        try:
            with transient_settings({"plugins_used": [{"name": name} for name in PLUGINS],
                                     "filters_used": []}):
                plugins = get_plugins()
                for _, event in records:
                    decoded = json.dumps(event, ensure_ascii=False)
                    if (SUPPLEMENTAL_PATTERN.search(decoded)
                            or any(any(plugin.analyze_string(decoded)) for plugin in plugins)):
                        errors.add(("export_secret_detected", "event"))
        except Exception:
            errors.add(("export_secret_scan_failed", "event"))
        finally:
            scanner_log.disabled = previous


def validate(paths, context_path, public):
    errors = set()
    if len(paths) > MAX_EVENTS:
        return {("event_count_limit", "arguments")}, 0
    try:
        _, document = read_json(context_path, MAX_CONTEXT_BYTES)
    except InputTooLarge:
        return {("context_input_limit", "context")}, 0
    except (OSError, ValueError):
        return {("context_input_invalid", "context")}, 0
    errors.update(structure_errors(document, "context", CONTEXT_VALIDATOR, CONTEXT["properties"]))
    if errors:
        return errors, 0
    context = SyntheticContext(document, errors)
    if errors:
        return errors, 0

    records, seen = {}, set()
    for path in paths:
        try:
            digest, event = read_json(path, MAX_EVENT_BYTES)
        except InputTooLarge:
            errors.add(("event_input_limit", "event"))
            continue
        except (OSError, ValueError):
            errors.add(("event_input_invalid", "event"))
            continue
        if digest in seen:
            continue
        seen.add(digest)
        structural = structure_errors(event, "event", EVENT_VALIDATOR, SCHEMA["properties"])
        if structural:
            errors.update(structural)
            continue
        key = event["project_id"], event["event_id"]
        if key in records:
            errors.add(("event_identity_conflict", "event/event_id"))
        else:
            records[key] = digest, event
        context.check_consent(event, errors)
        context.check_task(event, errors)
        check_resource(event, errors)

    # Conflicting bytes have no authoritative representative for graph checks.
    if ("event_identity_conflict", "event/event_id") not in errors:
        check_states((event for _, event in records.values()), context.parent_tasks, errors)
    if public and not errors:
        check_public_export(records.values(), context, errors)
    return errors, len(records)


class ArgumentError(ValueError):
    pass


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        raise ArgumentError


def report(field, errors, **values):
    print(json.dumps({field: not errors, **values, "diagnostics": [
        {"code": code, "location": location} for code, location in sorted(errors)
    ]}))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = SafeParser(prog="validate_experience.py", description=__doc__, allow_abbrev=False)
    parser.add_argument("command", choices=("validate", "check-public-export"))
    parser.add_argument("--context", required=True, type=Path)
    parser.add_argument("events", nargs="+", type=Path)
    try:
        args = parser.parse_intermixed_args(argv)
    except ArgumentError:
        field = "eligible" if argv[:1] == ["check-public-export"] else "valid"
        report(field, {("invalid_arguments", "arguments")})
        return 2
    public = args.command == "check-public-export"
    errors, count = validate(args.events, args.context, public)
    if public:
        report("eligible", errors)
    elif errors:
        report("valid", errors)
    else:
        report("valid", errors, event_count=count)
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main())
