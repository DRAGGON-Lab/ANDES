"""Approve and apply recoverable, project-local ANDES release operations."""
import sys

sys.dont_write_bytecode = True

import argparse
from contextlib import ExitStack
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


def observe_dirs(root, paths):
    result = {}
    for path in state.ordered_paths(paths):
        info = preflight.entry(root, path, "project")
        if info is None:
            result[path] = None
        elif stat.S_ISDIR(info.st_mode) and info.st_dev == os.fstat(root).st_dev:
            result[path] = [info.st_dev, info.st_ino]
        else:
            state.stop("unsafe_path", path, "Use ordinary directories on the project filesystem.")
    return result


def make_generation(args, stack, root, host, suffix, owned, result):
    artifact = stack.enter_context(preflight.root_directory(args.artifact, "artifact"))
    resolution, catalog = preflight.resolve_artifact(args, host)
    operations, names, prefix = preflight.projection(resolution, catalog, artifact, root, owned)
    if len(prefix) + (len(suffix.raw) if suffix else 0) > preflight.INSTRUCTION_BUDGET:
        state.stop("instruction_budget", state.AGENTS, "Reduce the combined content to at most 32 KiB.")
    files = {}
    for item in operations:
        with preflight.at_path(artifact, item["source"], "artifact") as (parent, name):
            if parent is None:
                raise ValueError
            with releases.open_regular(parent, name, item["source"]) as stream:
                raw = stream.read()
        if preflight.digest(raw) != item["sha256"]:
            raise preflight.Blocked("artifact_rejected", "artifact", item["source"], "Reverify a stable artifact.")
        files[item["destination"]] = state.File(raw)
    desired = state.generation(resolution, files, prefix, suffix)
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
            if (len(suffix.raw) > preflight.INSTRUCTION_BUDGET or preflight.BLOCK_START in suffix.raw
                    or preflight.BLOCK_END in suffix.raw):
                state.stop("destination_conflict", state.AGENTS, "Reconcile the existing instructions before installation.")
            preflight.require_text(suffix.raw, "project", state.AGENTS)
    else:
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
            resolution, catalog = preflight.resolve_artifact(args, host)
            artifact = stack.enter_context(preflight.root_directory(args.artifact, "artifact"))
            _, names, _ = preflight.projection(resolution, catalog, artifact, root, owned)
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
    existing = observe_dirs(root, required)
    previously_created = set(current["created"]) if current else set()
    created = {path for path, info in existing.items() if info is None or path in previously_created}
    proposed = {"schema_version": state.FORMAT, "identity": identity(root), "original": state.identify(suffix),
                "active": desired, "prior": current["active"] if current and action == "upgrade" else None,
                "created": state.ordered_paths(created)}
    state.validate_receipt(proposed, identity(root))
    return before, proposed, suffix, binding


def load_journal(root):
    info = preflight.entry(root, state.JOURNAL, "project")
    if info is None:
        return None
    try:
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError
        with releases.open_directory(state.JOURNAL, state.JOURNAL, root) as directory:
            if not {RECORD} <= set(os.listdir(directory)) <= {RECORD, SCRATCH}:
                raise ValueError
            record = state.read_file(directory, RECORD)
            value = releases.parse_json(record.raw, RECORD)
            state.exact_keys(value, ("schema_version", "identity", "before", "after"))
            if (value["schema_version"] != state.FORMAT or value["identity"] != identity(root)
                    or state.File(state.encoded(value), 0o600) != record or value["before"] == value["after"]):
                raise ValueError
            for receipt in (value["before"], value["after"]):
                if receipt is not None:
                    state.validate_receipt(receipt, identity(root))
            if value["before"] and value["after"] and value["before"]["original"] != value["after"]["original"]:
                raise ValueError
            scratch = preflight.entry(directory, SCRATCH, "project")
            if scratch is not None and (not stat.S_ISREG(scratch.st_mode) or scratch.st_uid != os.geteuid() or scratch.st_nlink != 1):
                raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
        state.stop("journal_invalid", state.JOURNAL, "Preserve and reconcile the transaction journal before writing.")
    return value


def recovery(root, current, journal):
    before, after = journal["before"], journal["after"]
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


def make_dirs(root, paths):
    for path in state.ordered_paths(paths):
        with preflight.at_path(root, path, "project") as (parent, name):
            if parent is None or os.fstat(parent).st_dev != os.fstat(root).st_dev:
                state.stop("unsafe_path", path, "Use directories on the project filesystem.")
            info = preflight.lookup(parent, name, "project", path)
            if info is None:
                os.mkdir(name, 0o700 if path == ".andes" else 0o755, dir_fd=parent)
                os.fsync(parent)
            elif not stat.S_ISDIR(info.st_mode) or info.st_dev != os.fstat(root).st_dev:
                state.stop("unsafe_path", path, "Use ordinary directories on the project filesystem.")


def write_staged(directory, name, file):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as stream:
        stream.write(file.raw)
        stream.flush()
        os.fchmod(stream.fileno(), file.mode)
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
            if state.read_file(root, path) != before:
                state.stop("file_drift", path, "The expected state changed during staging.")
            os.replace(SCRATCH, name, src_dir_fd=stage, dst_dir_fd=parent)
            os.fsync(stage)
        os.fsync(parent)


def apply_files(root, stage, before, after, paths):
    make_dirs(root, state.parents({path for path in paths if after.get(path) is not None}))
    for path in sorted(paths):
        if before.get(path) != after.get(path):
            apply_file(root, stage, path, before.get(path), after.get(path))
            checkpoint("file-replaced")


def finish_journal(root, stage, obsolete_dirs):
    for path in reversed(state.ordered_paths(obsolete_dirs)):
        with preflight.at_path(root, path, "project") as (parent, name):
            if parent is None or preflight.lookup(parent, name, "project", path) is None:
                continue
            with releases.open_directory(name, path, parent) as directory:
                if os.listdir(directory):
                    continue  # Shared directory may now contain unrelated project files.
            os.rmdir(name, dir_fd=parent)
            os.fsync(parent)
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


def transact(root, current, proposed, before, after, obsolete_dirs):
    temporary = ".andes-stage-" + uuid.uuid4().hex
    os.mkdir(temporary, 0o700, dir_fd=root)
    with releases.open_directory(temporary, state.JOURNAL, root) as stage:
        record = {"schema_version": state.FORMAT, "identity": identity(root), "before": current, "after": proposed}
        write_staged(stage, RECORD, state.File(state.encoded(record), 0o600))
        checkpoint("staged")
        preflight.reject_present(root, (state.JOURNAL,), "project", "recovery_required", "Preview recovery for the pending transaction.")
        os.rename(temporary, state.JOURNAL, src_dir_fd=root, dst_dir_fd=root)
        os.fsync(root)
        checkpoint("published")
        apply_files(root, stage, before, after, (before.keys() | after.keys()) - {state.STATE})
        state.observe(root, {path: after.get(path) for path in (before.keys() | after.keys()) - {state.STATE}}, {})
        checkpoint("before-commit")
        apply_file(root, stage, state.STATE, before[state.STATE], after[state.STATE])
        checkpoint("after-commit")
        finish_journal(root, stage, obsolete_dirs)


def apply_recovery(root, actual, desired, obsolete_dirs):
    with releases.open_directory(state.JOURNAL, state.JOURNAL, root) as stage:
        if preflight.entry(stage, SCRATCH, "project") is not None:
            os.unlink(SCRATCH, dir_fd=stage)
            os.fsync(stage)
        apply_files(root, stage, actual, desired, (actual.keys() | desired.keys()) - {state.STATE})
        state.observe(root, {path: desired.get(path) for path in actual.keys() | desired.keys()}, {})
        finish_journal(root, stage, obsolete_dirs)


def build_plan(args, result, root, current, proposed, before, after, binding, journal, obsolete):
    paths = before.keys() | after.keys()
    dirs = observe_dirs(root, state.parents(paths) | obsolete)
    return {"action": args.action, "project": str(args.project), "project_identity": identity(root),
            "host": result["host"], "inputs": binding, "approval_required": True,
            "receipt_before": state.identify(state.receipt_file(current)),
            "receipt_after": state.identify(state.receipt_file(proposed)),
            "journal_sha256": preflight.digest(state.encoded(journal)) if journal else None,
            "directories": dirs, "prune_if_empty": state.ordered_paths(obsolete),
            "destinations": {path: state.identify(before.get(path)) for path in sorted(paths)},
            "operations": [{"path": path, "before": state.identify(before.get(path)),
                            "after": state.identify(after.get(path))}
                           for path in sorted(paths) if before.get(path) != after.get(path)],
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
        else:
            before, proposed, suffix, binding = desired_state(args, stack, root, current, result)
            abandoned = current
            after = state.file_map(proposed, suffix)
            state.observe(root, before, after)
        obsolete = set(abandoned["created"] if abandoned else ()) - set(proposed["created"] if proposed else ())
        plan = build_plan(args, result, root, current, proposed, before, after, binding, journal, obsolete)
        digest = preflight.digest(state.encoded(plan))
        if args.mode == "apply":
            if not hmac.compare_digest(args.approve_plan_sha256, digest):
                state.stop("approval_stale", ".", "Preview again and approve the regenerated plan digest.")
            if journal is not None:
                apply_recovery(root, before, after, obsolete)
            elif current != proposed:
                transact(root, current, proposed, before, after, obsolete)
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
