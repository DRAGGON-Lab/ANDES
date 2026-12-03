"""Build and publish v1 attempt and observation records together."""
from datetime import datetime, timezone
import os
from pathlib import Path
from uuid import uuid4

from orient_project import canonical, digest
from orientation_paths import Project, Refusal, external_read, physical_directory, present, publish_new, relative
from task_measurement import environment, protected_executable, run_measurement, sandbox_profile
from validate_task_evidence import (
    LIFECYCLE, criteria_by_id, scope_within, structural_errors, task_key,
)
from jsonschema import Draft202012Validator


MAX_EXECUTABLE_BYTES = 64 * 1024 * 1024
SCOPE = Draft202012Validator({"$ref": "#/$defs/scope", "$defs": LIFECYCLE["$defs"]})
IDENTIFIER = Draft202012Validator(LIFECYCLE["$defs"]["id"])
# Native thin or universal Mach-O encodings. Interpreter scripts have a separate executable identity.
MACH_O = {bytes.fromhex(magic) for magic in (
    "feedface", "cefaedfe", "feedfacf", "cffaedfe", "cafebabe", "bebafeca", "cafebabf", "bfbafeca",
)}
APPROVAL_FIELDS = {"context_sha256", "check_id", "argv", "executable_sha256", "scope", "origin", "checkout"}


def check_spec(contract, check_id):
    for criterion in criteria_by_id(contract).values():
        if check_id in criterion["checks"]:
            return criterion["id"], criterion["checks"][check_id]
    raise Refusal("unknown_check")


def publish_attempt(store, attempt, attempt_raw, receipt_raw, attachments):
    """Publish only complete bundles. Existing attempts are immutable."""
    final = attempt["attempt_id"]
    temporary = ".capture-" + uuid4().hex
    os.mkdir(temporary, 0o700, dir_fd=store)
    directory = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=store)
    files = {"attempt.json": attempt_raw, "receipt.json": receipt_raw, **attachments}
    published = False
    try:
        for name, raw in files.items():
            publish_new(directory, name, raw)
        # All workflow-created destinations are nonempty and cannot be overwritten by rename.
        if present(store, final):
            raise Refusal("attempt_already_exists")
        os.rename(temporary, final, src_dir_fd=store, dst_dir_fd=store)
        published = True
    finally:
        try:
            if not published:
                for name in os.listdir(directory):
                    os.unlink(name, dir_fd=directory)
                os.rmdir(temporary, dir_fd=store)
        finally:
            os.close(directory)


def run_approval(approval, context_pin, contract, root, root_fd, sources):
    if (not isinstance(approval, dict) or not APPROVAL_FIELDS <= approval.keys()
            or approval.keys() - APPROVAL_FIELDS - {"artifacts"}):
        raise Refusal("invalid_measurement_approval")
    if approval["context_sha256"] != context_pin or approval["checkout"] != str(root):
        raise Refusal("measurement_approval_mismatch")
    argv = approval["argv"]
    if (not isinstance(argv, list) or not 1 <= len(argv) <= 128
            or any(not isinstance(arg, str) or "\0" in arg or len(arg.encode()) > 4096 for arg in argv)):
        raise Refusal("invalid_measurement_argv")
    check_id = approval["check_id"]
    if not isinstance(check_id, str):
        raise Refusal("invalid_measurement_approval")
    criterion, check = check_spec(contract, check_id)
    if check["evidence_type"] != "measurement":
        raise Refusal("check_not_measurement")
    scope = approval["scope"]
    if (not SCOPE.is_valid(scope) or scope["permissions"] != ["local-test"]
            or scope["limits"].keys() != {"wall_seconds"} or scope["limits"]["wall_seconds"] < 1
            or not scope_within(scope, contract["grant"]["scope"])):
        raise Refusal("measurement_scope_exceeds_grant")
    if not isinstance(approval["origin"], str):
        raise Refusal("invalid_measurement_approval")
    origin = Path(approval["origin"])
    if root.is_relative_to(origin) or origin.is_relative_to(root):
        raise Refusal("measurement_checkout_not_isolated")
    with physical_directory(origin, (os.fstat(root_fd),)) as origin_fd:
        if os.path.samestat(os.fstat(root_fd), os.fstat(origin_fd)):
            raise Refusal("measurement_checkout_not_isolated")
    executable = Path(argv[0])
    if (not executable.is_absolute() or str(executable) != argv[0] or executable.is_relative_to(origin)
            or executable.is_relative_to(root) or not os.access(executable, os.X_OK)):
        raise Refusal("invalid_measurement_executable")
    executable_raw = external_read(executable, os.fstat(root_fd), MAX_EXECUTABLE_BYTES)
    if protected_executable(executable) and executable_raw[:4] not in MACH_O:
        raise Refusal("unsupported_measurement_executable_format")
    executable_sha256 = digest(executable_raw)
    if executable_sha256 != approval["executable_sha256"]:
        raise Refusal("measurement_executable_pin_mismatch")

    artifacts = approval.get("artifacts", {})
    if (not isinstance(artifacts, dict) or len(artifacts) > 16
            or any(not IDENTIFIER.is_valid(name) or name in {"stdout", "stderr", "environment"}
                   or path not in scope["write_paths"] for name, path in artifacts.items())):
        raise Refusal("invalid_measurement_artifacts")
    writable = []
    project = Project(root_fd)
    for path in scope["write_paths"]:
        parts = relative(path)
        # New files need an existing admitted parent. An alias or link fails closed.
        with project.directory(parts[:-1]):
            pass
        try:
            kind = project.target(path)
        except FileNotFoundError:
            kind = "file"
        if kind != "file":
            raise Refusal("measurement_write_path_not_file")
        writable.append(root / path)
    original_artifacts = {name: (path, project.entries.get(path, {}).get("identity"))
                          for name, path in artifacts.items()}
    profile = sandbox_profile(executable, [root / path for path in sources], writable)
    return criterion, check, profile, executable_sha256, argv, scope["limits"]["wall_seconds"], original_artifacts


def binding(context):
    return {key: context[key] for key in ("project_id", "task_id", "contract_sha256", "source", "inputs")}


def captured_records(approval, context, context_pin, contract, root, root_fd, store, sources, *,
                     resumes=None, handoff_pin=None):
    criterion, check, profile, executable_pin, argv, seconds, selected = run_approval(
        approval, context_pin, contract, root, root_fd, sources)
    attempt_id = "attempt-" + uuid4().hex
    if handoff_pin is not None:
        claim = {"handoff_sha256": handoff_pin, "contract_sha256": context["contract_sha256"],
                 "attempt_id": attempt_id, "resumes": resumes}
        try:
            publish_new(store, "resume-" + handoff_pin + ".json", canonical(claim))
        except FileExistsError:
            raise Refusal("handoff_action_already_claimed") from None
    observed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    observation = run_measurement(root, argv, seconds, profile)
    files = {}
    if observation.outcome != "not_run":
        project = Project(root_fd)
        for name, (path, before) in sorted(selected.items()):
            try:
                raw, identity = project.read(path)
                if before == identity:
                    raise Refusal("artifact_unchanged")
                files[name + ".artifact"] = raw
            except (OSError, ValueError):
                observation.limitations.append(f"Selected artifact {name} was unavailable or unchanged.")
                if observation.outcome == "succeeded":
                    observation.outcome = "partial"
                    observation.reason = "The command completed with incomplete artifact capture."
    attempt = {"kind": "attempt", "schema_version": "1.0.0", **binding(context),
               "attempt_id": attempt_id, "owner": context["owner"],
               "outcome": observation.outcome}
    if resumes is not None:
        attempt["resumes"] = resumes
    if observation.reason:
        attempt["reason"] = observation.reason
    attempt_raw = canonical(attempt)
    receipt = {
        "kind": "evidence_receipt", "schema_version": "1.0.0", **binding(context),
        "attempt_id": attempt["attempt_id"], "attempt_sha256": digest(attempt_raw),
        "check_id": check["id"], "criteria": [criterion], "producer": context["owner"],
        "evidence_type": check["evidence_type"], "purpose": check["purpose"],
        "observed_at": observed_at, "outcome": observation.outcome,
        "limitations": observation.limitations, "outputs": [],
    }
    artifacts = {**files, **{name + ".log": raw for name, raw in observation.streams.items()}}
    if observation.outcome == "not_run":
        receipt["omission_reason"] = observation.reason
    else:
        env = canonical({**environment(executable_pin, profile), "wall_seconds": seconds})
        receipt["environment"] = {"sha256": digest(env), "tools": {"host-containment": "macos-sandbox"}}
        receipt["method"] = canonical(argv).decode().strip()
        receipt["exit_code"] = observation.exit_code
        artifacts["environment.json"] = env
        types = {".json": "environment", ".log": "log", ".artifact": "artifact"}
        receipt["outputs"] = [
            {"id": Path(name).stem, "type": types[Path(name).suffix], "sha256": digest(raw)}
            for name, raw in sorted(artifacts.items())
        ]
    return record_observation(store, contract, context, attempt, attempt_raw, receipt, canonical(receipt),
                              artifacts, imported=False)


def record_observation(store, contract, context, attempt, attempt_raw, receipt, receipt_raw, attachments,
                       *, imported=True):
    if structural_errors(attempt) or structural_errors(receipt):
        raise Refusal("invalid_observation_record")
    criterion, check = check_spec(contract, receipt["check_id"])
    expected = binding(context)
    if (attempt["owner"] != context["owner"] or any(record[key] != value
            for record in (attempt, receipt) for key, value in expected.items())):
        raise Refusal("observation_authority_mismatch")
    if (receipt["attempt_id"] != attempt["attempt_id"] or receipt["attempt_sha256"] != digest(attempt_raw)
            or receipt["criteria"] != [criterion] or any(receipt[key] != check[key]
                                                        for key in ("evidence_type", "purpose"))):
        raise Refusal("observation_link_mismatch")
    if imported and receipt["evidence_type"] == "measurement" and receipt["outcome"] != "not_run":
        raise Refusal("measurement_requires_capture")
    publish_attempt(store, attempt, attempt_raw, receipt_raw, attachments)
    return {"status": "recorded", "attempt_id": attempt["attempt_id"], "attempt_sha256": digest(attempt_raw),
            "receipt_sha256": digest(receipt_raw), "outcome": receipt["outcome"]}
