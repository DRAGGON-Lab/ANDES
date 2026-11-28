"""Approve and apply recoverable, project-local ANDES release operations."""
import sys

sys.dont_write_bytecode = True

import argparse
from contextlib import contextmanager, ExitStack
import fcntl
import hmac
import json
import os
from pathlib import Path
import stat
import uuid

import install_state as state
import preflight
import resolve_release as releases

ACTIVE_COMMANDS = ("install", "upgrade", "rollback")
RECORD = "record.json"
SCRATCH = "scratch"


def checkpoint(point):
    """Boundary used by the subprocess interruption tests."""


def local_host():
    system = os.uname()
    return {"platform": system.sysname.lower(), "architecture": system.machine}


def identity(fd):
    info = os.fstat(fd)
    return [info.st_dev, info.st_ino]


def observe_dirs(root, paths, owned=()):
    result = {}
    device = os.fstat(root).st_dev
    for path in state.ordered_paths(paths):
        with preflight.at_path(root, path, "project") as (parent, name):
            info = preflight.lookup(parent, name, "project", path) if parent is not None else None
            if info is None:
                result[path] = None
            elif not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
                state.stop("unsafe_path", path, "Use ordinary directories on the project filesystem.")
            elif path in owned:
                with releases.open_directory(name, path, parent) as fd:
                    result[path] = state.directory_stamp(fd, path, device, state.directory_mode(path))
            else:
                result[path] = [info.st_dev, info.st_ino]
    return result


@contextmanager
def private_creation():
    # The installer is single-threaded. Restore the caller's umask after creation.
    previous = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(previous)


@contextmanager
def create_directory(parent, name, path, device):
    with private_creation():
        os.mkdir(name, 0o700, dir_fd=parent)
    with releases.open_directory(name, path, parent) as fd:
        mode = state.directory_mode(path)
        group = os.fstat(fd).st_gid
        try:
            os.fchmod(fd, mode)
        except OSError:
            state.stop("unsupported_metadata", path, "Use a local filesystem that permits normalizing staging permissions.")
        stamp = state.directory_stamp(fd, path, device, mode)
        if stamp[3] != group:
            state.stop("unsupported_metadata", path, "Use a local filesystem that preserves the staging directory group.")
        yield fd, stamp

def project_artifact(args, root, host, artifact, owned):
    resolution, catalog = preflight.resolve_artifact(args, host, metadata_limits=state.ARTIFACT_METADATA_LIMITS)
    operations, names, prefix = preflight.projection(resolution, catalog, artifact, root, owned, limit_policy=True)
    state.check_generation_paths({state.STATE, *(item["destination"] for item in operations)})
    return resolution, operations, names, prefix


def selected_files(artifact, operations, prefix):
    files = {}
    total = len(prefix)
    for item in operations:
        source = item["source"]
        remaining = state.GENERATION_LIMIT - total
        try:
            with preflight.at_path(artifact, source, "artifact") as (parent, name):
                if parent is None:
                    raise ValueError
                with releases.open_regular(parent, name, source) as stream:
                    raw = releases.read_bounded(stream, source, min(state.PAYLOAD_LIMIT, remaining))
        except releases.ReadLimitExceeded:
            if remaining < state.PAYLOAD_LIMIT:
                raise preflight.size_limit("artifact", releases.MANIFEST, state.GENERATION_LIMIT) from None
            raise preflight.size_limit("artifact", source, state.PAYLOAD_LIMIT) from None
        if preflight.digest(raw) != item["sha256"]:
            raise preflight.Blocked("artifact_rejected", "artifact", source, "Reverify a stable artifact.")
        total += len(raw)
        files[item["destination"]] = state.File(raw)
    return files


def make_generation(args, stack, root, host, suffix, owned, result):
    artifact = stack.enter_context(preflight.root_directory(args.artifact, "artifact"))
    resolution, operations, names, prefix = project_artifact(args, root, host, artifact, owned)
    if len(prefix) + (len(suffix.raw) if suffix else 0) > preflight.INSTRUCTION_BUDGET:
        state.stop("instruction_budget", state.AGENTS, "Reduce the combined content to at most 32 KiB.")
    desired = state.generation(resolution, selected_files(artifact, operations, prefix), prefix, suffix)
    # Bind review to the unchanged user-owned suffix and the incoming policy.
    if suffix is not None:
        preflight.instructions_review(args.instructions_review, desired["manifest_sha256"], suffix.raw, prefix, result)
    elif args.instructions_review is not None:
        state.stop("instruction_review_stale", state.AGENTS, "Omit the review for a project without original instructions.")
    return desired, names


def desired_state(args, stack, root, current, result):
    action = args.action
    current_payload = current["active"]["files"] if current else {}
    owned = state.bundles(current_payload)
    if current is None:
        suffix = state.read_file(root, state.AGENTS)
        if suffix is not None:
            if preflight.BLOCK_START in suffix.raw or preflight.BLOCK_END in suffix.raw:
                state.stop("destination_conflict", state.AGENTS, "Reconcile the existing instructions before installation.")
            preflight.require_text(suffix.raw, "project", state.AGENTS)
    else:
        for path, actual in observe_dirs(root, current["created"], current["created"]).items():
            if actual != current["created"][path]:
                state.stop("file_drift", path, "Reconcile the replaced or missing owned directory.")
        suffix = state.original_from_live(root, current["original"], current)

    before = state.file_map(current, suffix)
    current_paths = {path for path, file in before.items() if file is not None}
    state.verify_inventory(root, current_paths, state.parents(current_paths))
    state.observe(root, before, {})
    binding = {}
    if action in ACTIVE_COMMANDS:
        scopes = [(args.project, "project"), (args.home, "home"), (args.codex_home, "codex-home")]
        home, codex_home = [stack.enter_context(preflight.root_directory(path, role)) for path, role in scopes[1:]]
        if args.artifact is not None:
            scopes.append((args.artifact, "artifact"))
        host = preflight.supported_host(args, scopes, result)
        preflight.check_configuration(root, codex_home)
        bin_path = args.codex_bin.resolve(strict=True)
        bin_info = bin_path.stat()
        binding = {"home": [str(args.home), *identity(home)], "codex_home": [str(args.codex_home), *identity(codex_home)],
                   "codex_bin": [str(bin_path), bin_info.st_dev, bin_info.st_ino, bin_info.st_size, bin_info.st_mtime_ns]}

    if action in ("upgrade", "rollback") and current is None:
        state.stop("not_installed", state.STATE, "Install a pinned release first.")
    if action == "uninstall":
        return before, None, suffix, binding
    if action == "rollback":
        desired = current["prior"]
        if desired is None:
            state.stop("no_rollback", state.STATE, "There is no retained prior release.")
        names = state.bundles(desired["files"])
    else:
        if action == "install" and current is not None:
            active = current["active"]
            if (args.release, args.manifest_sha256, sorted(set(args.profile))) != (
                active["release"], active["manifest_sha256"], active["profiles"]
            ):
                state.stop("upgrade_required", state.STATE, "Use upgrade to change the release or profiles.")
            artifact = stack.enter_context(preflight.root_directory(args.artifact, "artifact"))
            _, operations, names, prefix = project_artifact(args, root, host, artifact, owned)
            selected_files(artifact, operations, prefix)
            preflight.inspect_skills(root, home, codex_home, names, owned)
            return before, current, suffix, binding
        desired, names = make_generation(args, stack, root, host, suffix, owned, result)
    preflight.inspect_skills(root, home, codex_home, names, owned)
    for name in sorted(names - owned):
        preflight.reject_present(root, (f".agents/skills/{name}",), "project", "destination_conflict",
                                 "The proposed skill bundle is already occupied.")
    if current and desired == current["active"]:
        return before, current, suffix, binding

    required = state.parents({state.STATE, *desired["files"]})
    previously_created = set(current["created"]) if current else set()
    existing = observe_dirs(root, required, previously_created)
    created = {path: token for path, token in existing.items() if token is None or path in previously_created}
    proposed = {"schema_version": state.FORMAT, "identity": identity(root), "original": state.identify(suffix),
                "active": desired, "prior": current["active"] if current and action == "upgrade" else None,
                "created": created}
    state.validate_receipt(proposed, identity(root), preview=True)
    return before, proposed, suffix, binding


def receipt_paths(receipt):
    return set(receipt["active"]["files"]) | {state.STATE} if receipt else set()


def slot_names(paths):
    return {path: f"directory-{index}" for index, path in enumerate(state.ordered_paths(paths))}


def journal_slots(value):
    before, after = value["before"], value["after"]
    directories = value["directories"]
    expected = state.parents(receipt_paths(before) | receipt_paths(after))
    if (not isinstance(directories, dict) or set(directories) != expected
            or any(token is not None and not (
                state.valid_dir_stamp(token, state.directory_mode(path)) if before and path in before["created"]
                else state.valid_identity(token)
            ) for path, token in directories.items())
            or any(directories[path] is None for path in state.parents(receipt_paths(before)))):
        raise ValueError
    staged = value["staged"]
    available = {path for path in state.parents(receipt_paths(after)) if directories[path] is None}
    if (not isinstance(staged, dict) or set(staged) != available
            or not all(state.valid_dir_stamp(token, state.directory_mode(path)) for path, token in staged.items())):
        raise ValueError
    for receipt, expected_dirs in ((before, directories), (after, directories | staged)):
        if receipt and any(token != expected_dirs[path] for path, token in receipt["created"].items()):
            raise ValueError
    return slot_names(staged)


def check_journal_dirs(root, value):
    recorded = value["directories"] | value["staged"]
    owned = set(value["before"]["created"] if value["before"] else ()) | value["staged"].keys()
    for path, live in observe_dirs(root, recorded, owned).items():
        if live is not None and live != recorded[path]:
            state.stop("file_drift", path, "Reconcile the changed directory before recovery.")


def load_journal(root):
    info = preflight.entry(root, state.JOURNAL, "project")
    if info is None:
        return None
    label = f"{state.JOURNAL}/{RECORD}"
    try:
        with releases.open_directory(state.JOURNAL, state.JOURNAL, root) as directory:
            stamp = state.directory_stamp(directory, state.JOURNAL, identity(root)[0], 0o700)
            record = state.read_file(directory, RECORD, limit=state.JOURNAL_LIMIT, diagnostic_path=label)
            if record is None:
                raise ValueError
            value = state.parse_record(record.raw, label)
            state.exact_keys(value, ("schema_version", "identity", "before", "after", "directories", "staged", "journal"))
            if (value["schema_version"] != state.FORMAT or value["identity"] != identity(root)
                    or not state.valid_dir_stamp(value["journal"], 0o700) or stamp != value["journal"]
                    or record.mode != 0o600 or record.gid != os.getegid() or value["before"] == value["after"]):
                raise ValueError
            for receipt in (value["before"], value["after"]):
                if receipt is not None:
                    state.validate_receipt(receipt, identity(root))
                    state.check_encoded_size(receipt, state.RECEIPT_LIMIT, label)
            if value["before"] and value["after"] and value["before"]["original"] != value["after"]["original"]:
                raise ValueError
            slots = journal_slots(value)
            if not state.canonical_json(record.raw, value):
                raise ValueError
            if not {RECORD} <= set(os.listdir(directory)) <= {RECORD, SCRATCH, *slots.values()}:
                raise ValueError
            for path, slot in slots.items():
                entry = preflight.entry(directory, slot, "project")
                if entry is None:
                    continue
                with releases.open_directory(slot, path, directory) as child:
                    verify_directory(child, path, value["staged"][path])
                    if os.listdir(child):
                        raise ValueError
            scratch_identity(directory)
    except preflight.Blocked:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
        state.stop("journal_invalid", state.JOURNAL, "Preserve and reconcile the transaction journal before writing.")
    return value


def recovery(root, current, journal):
    before, after = journal["before"], journal["after"]
    check_journal_dirs(root, journal)
    if current != before and current != after:
        state.stop("journal_invalid", state.STATE, "The receipt does not match the journal commit boundary.")
    original = (before or after)["original"]
    suffix = state.original_from_live(root, original, before, after)
    initial, resulting = state.file_map(before, suffix), state.file_map(after, suffix)
    committed = current == after
    allowed = {path for path in initial.keys() | resulting.keys()
               if initial.get(path) is not None or resulting.get(path) is not None}
    state.verify_inventory(root, allowed, state.parents(allowed))
    if committed:
        actual = state.observe(root, resulting, {})
        for path in initial.keys() - resulting.keys():
            if preflight.entry(root, path, "project") is not None:
                state.stop("file_drift", path, "Reconcile an unexpected file after the commit.")
    else:
        actual = state.observe(root, initial, resulting, pending=True)
    return actual, (resulting if committed else initial), (before if committed else after), current


def verify_directory(fd, path, expected):
    if state.directory_stamp(fd, path, expected[0], state.directory_mode(path)) != expected:
        state.stop("file_drift", path, "Reconcile the changed managed directory.")


def publish_dirs(root, stage, record):
    for path, slot in slot_names(record["staged"]).items():
        with preflight.at_path(root, path, "project") as (parent, name):
            if parent is None or os.fstat(parent).st_dev != os.fstat(root).st_dev:
                state.stop("unsafe_path", path, "Use directories on the project filesystem.")
            if preflight.lookup(parent, name, "project", path) is not None:
                state.stop("destination_conflict", path, "The new directory is already occupied.")
            with releases.open_directory(slot, path, stage) as child:
                verify_directory(child, path, record["staged"][path])
                os.rename(slot, name, src_dir_fd=stage, dst_dir_fd=parent)
            with releases.open_directory(name, path, parent) as child:
                verify_directory(child, path, record["staged"][path])
            os.fsync(parent)
            os.fsync(stage)
            checkpoint("directory-published")


def write_staged(directory, name, file):
    with private_creation():
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as stream:
        stream.write(file.raw)
        stream.flush()
        if os.fstat(stream.fileno()).st_gid != file.gid:
            os.fchown(stream.fileno(), -1, file.gid)
        os.fchmod(stream.fileno(), file.mode)
        state.check_plain_metadata(stream.fileno(), state.JOURNAL)
        os.fsync(stream.fileno())
    os.fsync(directory)


def apply_file(root, stage, path, before, after):
    if state.read_file(root, path) != before:
        state.stop("file_drift", path, "The expected state changed during apply.")
    with preflight.at_path(root, path, "project") as (parent, name):
        if parent is None or os.fstat(parent).st_dev != os.fstat(root).st_dev:
            state.stop("unsafe_path", path, "Use directories on the project filesystem.")
        if after is None:
            os.unlink(name, dir_fd=parent)
        else:
            write_staged(stage, SCRATCH, after)
            checkpoint("scratch-ready")
            if state.read_file(root, path) != before:
                state.stop("file_drift", path, "The expected state changed during staging.")
            os.replace(SCRATCH, name, src_dir_fd=stage, dst_dir_fd=parent)
            os.fsync(stage)
        os.fsync(parent)


def apply_files(root, stage, before, after, paths):
    for path in sorted(paths):
        if before.get(path) != after.get(path):
            apply_file(root, stage, path, before.get(path), after.get(path))
            checkpoint("file-replaced")


def finish_journal(root, stage, record, obsolete_dirs):
    verify_directory(stage, state.JOURNAL, record["journal"])
    check_journal_dirs(root, record)
    recorded = record["directories"] | record["staged"]
    for path in reversed(state.ordered_paths(obsolete_dirs)):
        with preflight.at_path(root, path, "project") as (parent, name):
            if parent is None or preflight.lookup(parent, name, "project", path) is None:
                continue
            with releases.open_directory(name, path, parent) as directory:
                verify_directory(directory, path, recorded[path])
                if os.listdir(directory):
                    continue  # An owned ancestor may now contain unrelated project files.
                os.rmdir(name, dir_fd=parent)
            os.fsync(parent)
            checkpoint("directory-pruned")
    for path, slot in slot_names(record["staged"]).items():
        if preflight.entry(stage, slot, "project") is not None:
            with releases.open_directory(slot, path, stage) as child:
                verify_directory(child, path, record["staged"][path])
                if os.listdir(child):
                    state.stop("file_drift", path, "Preserve and inspect the changed staging directory.")
                os.rmdir(slot, dir_fd=stage)
    os.fsync(stage)
    checkpoint("cleanup")
    retired = ".andes-stage-" + uuid.uuid4().hex
    if preflight.entry(root, retired, "project") is not None:
        state.stop("destination_conflict", state.JOURNAL, "An installer staging directory is occupied.")
    os.rename(state.JOURNAL, retired, src_dir_fd=root, dst_dir_fd=root)
    os.fsync(root)
    os.unlink(RECORD, dir_fd=stage)
    os.fsync(stage)
    os.rmdir(retired, dir_fd=root)
    os.fsync(root)


def transaction_record(root, current, proposed, directories, staged, journal_stamp):
    if proposed is not None:
        proposed = {**proposed, "created": {path: staged.get(path, token)
                                             for path, token in proposed["created"].items()}}
    record = {"schema_version": state.FORMAT, "identity": identity(root), "before": current, "after": proposed,
              "directories": directories, "staged": staged, "journal": journal_stamp}
    journal_slots(record)
    return record


def missing_directories(proposed, directories):
    return {path for path in state.parents(receipt_paths(proposed)) if directories[path] is None}


def check_transaction_budget(root, current, proposed, directories):
    staged = {path: [*state.MAX_DIR_STAMP[:-1], state.directory_mode(path)]
              for path in missing_directories(proposed, directories)}
    record = transaction_record(root, current, proposed, directories, staged,
                                [*state.MAX_DIR_STAMP[:-1], 0o700])
    if record["after"] is not None:
        state.check_encoded_size(record["after"], state.RECEIPT_LIMIT, state.STATE)
    state.check_encoded_size(record, state.JOURNAL_LIMIT, f"{state.JOURNAL}/{RECORD}")


def transact(root, current, proposed, before, after, plan, obsolete_dirs):
    temporary = ".andes-stage-" + uuid.uuid4().hex
    device = identity(root)[0]
    with create_directory(root, temporary, state.JOURNAL, device) as (stage, journal_stamp):
        directories = plan["directories"]
        staged = {}
        for path, slot in slot_names(missing_directories(proposed, directories)).items():
            with create_directory(stage, slot, path, device) as (child, stamp):
                os.fsync(child)
                staged[path] = stamp
        record = transaction_record(root, current, proposed, directories, staged, journal_stamp)
        if record["after"] is not None:
            after = {**after, state.STATE: state.receipt_file(record["after"])}
        verify_directory(stage, state.JOURNAL, journal_stamp)
        raw = state.encoded(record, limit=state.JOURNAL_LIMIT, path=f"{state.JOURNAL}/{RECORD}")
        write_staged(stage, RECORD, state.File(raw, 0o600))
        del raw
        checkpoint("staged")
        preflight.reject_present(root, (state.JOURNAL,), "project", "recovery_required", "Preview recovery for the pending transaction.")
        os.rename(temporary, state.JOURNAL, src_dir_fd=root, dst_dir_fd=root)
        os.fsync(root)
        checkpoint("published")
        publish_dirs(root, stage, record)
        apply_files(root, stage, before, after, (before.keys() | after.keys()) - {state.STATE})
        state.observe(root, {path: after.get(path) for path in (before.keys() | after.keys()) - {state.STATE}}, {})
        checkpoint("before-commit")
        apply_file(root, stage, state.STATE, before[state.STATE], after[state.STATE])
        checkpoint("after-commit")
        finish_journal(root, stage, record, obsolete_dirs)


def scratch_identity(stage):
    info = preflight.entry(stage, SCRATCH, "project")
    if info is None:
        return None
    label = f"{state.JOURNAL}/{SCRATCH}"
    with releases.open_regular(stage, SCRATCH, label) as stream:
        opened = os.fstat(stream.fileno())
        if (not os.path.samestat(info, opened) or opened.st_uid != os.geteuid()
                or opened.st_dev != os.fstat(stage).st_dev or stat.S_IMODE(opened.st_mode) > 0o777):
            state.stop("journal_invalid", label, "Reconcile the journal scratch file before recovery.")
        if opened.st_size > state.RECEIPT_LIMIT:
            raise preflight.size_limit("project", label, state.RECEIPT_LIMIT)
        state.check_plain_metadata(stream.fileno(), label)
        return [opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns,
                opened.st_ctime_ns, opened.st_gid, opened.st_mode]


def apply_recovery(root, actual, desired, record, obsolete_dirs, scratch):
    with releases.open_directory(state.JOURNAL, state.JOURNAL, root) as stage:
        verify_directory(stage, state.JOURNAL, record["journal"])
        if scratch_identity(stage) != scratch:
            state.stop("approval_stale", state.JOURNAL, "Preview again to approve the current recovery state.")
        if scratch is not None:
            os.unlink(SCRATCH, dir_fd=stage)
            os.fsync(stage)
        apply_files(root, stage, actual, desired, (actual.keys() | desired.keys()) - {state.STATE})
        state.observe(root, {path: desired.get(path) for path in actual.keys() | desired.keys()}, {})
        finish_journal(root, stage, record, obsolete_dirs)


def build_plan(args, result, root, current, proposed, before, after, binding, journal, obsolete):
    paths = before.keys() | after.keys()
    owned = set(current["created"] if current else ())
    if journal:
        owned.update(journal["staged"])
        if journal["before"]:
            owned.update(journal["before"]["created"])
    dirs = observe_dirs(root, state.parents(paths) | obsolete, owned)
    if not journal and current != proposed:
        check_transaction_budget(root, current, proposed, dirs)
    return {"schema_version": state.FORMAT, "action": args.action, "project": str(args.project),
            "project_identity": identity(root),
            "host": result["host"], "inputs": binding, "approval_required": True,
            "receipt_before": state.identify(state.receipt_file(current)),
            "receipt_after_template": state.identify(state.receipt_file(proposed)),
            "allocates_directory_ids": state.ordered_paths(
                path for path, token in proposed["created"].items() if token is None
            ) if proposed else [],
            "journal_sha256": state.json_digest(journal) if journal else None,
            "directories": dirs, "prune_if_empty": state.ordered_paths(obsolete),
            "destinations": {path: state.identify(before.get(path)) for path in sorted(paths)},
            "operations": [{"path": path, "before": state.identify(before.get(path)),
                            "after": state.identify(after.get(path))}
                           for path in sorted(paths - {state.STATE}) if before.get(path) != after.get(path)],
            "release": proposed["active"]["release"] if proposed else None,
            "manifest_sha256": proposed["active"]["manifest_sha256"] if proposed else None,
            "profiles": proposed["active"]["profiles"] if proposed else []}


def execute(args, result):
    with ExitStack() as stack:
        root = stack.enter_context(preflight.root_directory(args.project, "project"))
        try:
            fcntl.flock(root, (fcntl.LOCK_EX if args.mode == "apply" else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            state.stop("project_busy", ".", "Another installer holds the project lock.")
        host = local_host()
        if (host["platform"], host["architecture"]) != ("darwin", "arm64"):
            state.stop("host_unsupported", ".", "Use a local Darwin arm64 project.")
        result["host"] = host
        preflight.check_git_project(root)
        journal = load_journal(root)
        if journal is not None and args.action != "recover":
            state.stop("recovery_required", state.JOURNAL, "Preview recovery for the pending transaction.")
        current = state.load_receipt(root, identity(root))
        binding = {}
        if args.action == "recover":
            if journal is None:
                before = after = {}
                abandoned = proposed = current
            else:
                before, after, abandoned, proposed = recovery(root, current, journal)
                with releases.open_directory(state.JOURNAL, state.JOURNAL, root) as directory:
                    binding["scratch"] = scratch_identity(directory)
        else:
            before, proposed, suffix, binding = desired_state(args, stack, root, current, result)
            abandoned = current
            after = state.file_map(proposed, suffix)
            state.observe(root, before, after)
        obsolete = set(abandoned["created"] if abandoned else ()) - set(proposed["created"] if proposed else ())
        if os.geteuid() != 0:
            allowed_groups = {os.getegid(), *os.getgroups()}
            for path, file in after.items():
                if file is not None and file != before.get(path) and file.gid not in allowed_groups:
                    state.stop("unsupported_metadata", path, "Use a project operator able to preserve this file's group.")
        plan = build_plan(args, result, root, current, proposed, before, after, binding, journal, obsolete)
        digest = preflight.digest(state.encoded(plan))
        if args.mode == "apply":
            if not hmac.compare_digest(args.approve_plan_sha256, digest):
                state.stop("approval_stale", ".", "Preview again and approve the regenerated plan digest.")
            if journal is not None:
                apply_recovery(root, before, after, journal, obsolete, binding["scratch"])
            elif current != proposed:
                transact(root, current, proposed, before, after, plan, obsolete)
        result.update(plan=plan, plan_sha256=digest)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=("preview", "apply"))
    parser.add_argument("action", choices=(*ACTIVE_COMMANDS, "uninstall", "recover"))
    for flag in ("project", "home", "codex-home", "codex-bin", "artifact", "instructions-review"):
        parser.add_argument("--" + flag, type=Path, required=flag == "project")
    parser.add_argument("--release")
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--profile", action="append", default=[])
    parser.add_argument("--approve-plan-sha256")
    args = parser.parse_args()
    host = (args.home, args.codex_home, args.codex_bin)
    artifact = (args.artifact, args.release, args.manifest_sha256)
    requirements = (args.action in ACTIVE_COMMANDS, args.action in ("install", "upgrade"))
    for required, fields, message in (
        (requirements[0], host, "home, Codex home and executable"),
        (requirements[1], artifact, "artifact, release and manifest digest"),
    ):
        if (required and not all(fields)) or (not required and any(fields)):
            parser.error(message + (" are required" if required else " are unavailable for this action"))
    if not requirements[1] and (args.profile or args.instructions_review is not None):
        parser.error("profile and instructions review are available for install or upgrade")
    if args.mode == "apply":
        if not args.approve_plan_sha256 or not state.PIN.fullmatch(args.approve_plan_sha256):
            parser.error("apply requires --approve-plan-sha256 with the exact 64 lowercase hex digits")
    elif args.approve_plan_sha256 is not None:
        parser.error("approval is available for apply")
    return args


def main():
    args = parse_args()
    result = {"schema_version": state.FORMAT, "status": "ready", "host": None, "instructions": None,
              "findings": [], "plan": None, "plan_sha256": None}
    try:
        execute(args, result)
    except preflight.Blocked as error:
        result.update(status="blocked", findings=error.findings)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        result.update(status="blocked", findings=[
            preflight.finding("operation_failed", "project", ".",
                              "Check project and artifact paths. If a transaction is pending, preview recovery.")
        ])
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(result["status"] == "blocked")


if __name__ == "__main__":
    sys.exit(main())
