"""Preview and journal reversible changes to a project-local hooks file."""
from contextlib import contextmanager
import fcntl
import hmac
import json
import os
from pathlib import Path
import shlex
import stat
import sys
import time

from .contracts import Refusal, bounded_read, decode, digest, encode
from .native import HOOK_EVENTS, HOOK_TIMEOUT, RUNTIME
from .storage import check_private_file, fsync_directory

HOOK_FILE_LIMIT = 256 * 1024
ENTRY = Path(__file__).resolve().with_name("hook_entry.py")
MARKER = "ANDES Observatory"
DECODER = json.JSONDecoder()


def source_pin():
    root = ENTRY.parents[1]
    paths = list(ENTRY.parent.glob("*.py")) + [
        root / "scripts" / name for name in ("check_secrets.py", "resolve_release.py",
                                            "validate_task_evidence.py", "validate_experience.py")
    ] + list((root / "schemas").glob("*.json"))
    return digest(encode([(str(path.relative_to(root)), digest(path.read_bytes())) for path in sorted(paths)]))


def managed_groups(archive, project):
    command = shlex.join([sys.executable, "-I", str(ENTRY), str(archive.directory), project, source_pin()])
    return {event: {"hooks": [{"type": "command", "timeout": HOOK_TIMEOUT, "command": command,
                               "statusMessage": MARKER}]}
            for event in HOOK_EVENTS}


def whitespace(text, index):
    while index < len(text) and text[index] in " \n\r\t":
        index += 1
    return index


def members(text, begin):
    """Return spans for the values of an already validated JSON object."""
    index = whitespace(text, begin + 1)
    fields = {}
    while text[index] != "}":
        key, end = DECODER.raw_decode(text, index)
        index = whitespace(text, whitespace(text, end) + 1)
        _, end = DECODER.raw_decode(text, index)
        fields[key] = index, end
        index = whitespace(text, end)
        if text[index] == ",":
            index = whitespace(text, index + 1)
    return fields, index


def inject(before, groups):
    source = b'{"hooks":{}}\n' if before is None else before
    document = decode(source)
    if not isinstance(document, dict) or ("hooks" in document and not isinstance(document["hooks"], dict)):
        raise Refusal("unknown_hooks_document")
    if MARKER.encode() in source or "hook_entry.py" in json.dumps(document):
        raise Refusal("hook_ownership_collision")
    text = source.decode("utf-8")
    root, end = members(text, whitespace(text, 0))
    edits = {}
    additions = {}
    if "hooks" not in root:
        edits[end] = ("," if root else "") + '"hooks":' + encode({key: [value] for key, value in groups.items()}).strip().decode()
    else:
        fields, end = members(text, root["hooks"][0])
        for event, group in groups.items():
            if event not in fields:
                additions[event] = [group]
                continue
            existing = document["hooks"][event]
            if not isinstance(existing, list):
                raise Refusal("invalid_existing_hook_group")
            edits[fields[event][1] - 1] = ("," if existing else "") + encode(group).strip().decode()
        if additions:
            edits[end] = ("," if fields else "") + encode(additions).strip().decode()[1:-1]
    changes = [{"offset": len(text[:index].encode("utf-8")), "insert": content}
               for index, content in sorted(edits.items())]
    output = bytearray(source)
    for change in reversed(changes):
        offset = change["offset"]
        output[offset:offset] = change["insert"].encode("ascii")
    if len(output) > HOOK_FILE_LIMIT:
        raise Refusal("hook_file_size_limit")
    return bytes(output), changes


def remove_inserts(current, changes):
    restored = bytearray(current)
    for change in changes:
        offset = change["offset"]
        inserted = change["insert"].encode("ascii")
        if restored[offset:offset + len(inserted)] != inserted:
            raise Refusal("managed_hook_bytes_changed")
        del restored[offset:offset + len(inserted)]
    return bytes(restored)


def file_state(target):
    directory = target.parent
    if os.path.lexists(directory):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise Refusal("unsafe_project_config_directory")
    if not os.path.lexists(target):
        return None, None
    info = target.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o022 or info.st_nlink != 1):
        raise Refusal("unsafe_project_hook_file")
    return bounded_read(target, HOOK_FILE_LIMIT), stat.S_IMODE(info.st_mode)


def file_pin(raw):
    return digest(raw) if raw is not None else None


@contextmanager
def lock(archive):
    path = archive.directory / "setup.lock"
    descriptor = os.open(path, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        check_private_file(path)
        deadline = time.monotonic() + 0.5
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Refusal("setup_busy") from None
                time.sleep(0.02)
        yield
    finally:
        os.close(descriptor)


def saved(db, table, project):
    # Table names come from the two fixed call sites, never from input.
    row = db.execute(f"SELECT data FROM {table} WHERE project=?", (project,)).fetchone()
    return decode(row["data"]) if row else None


def remove_empty_directory(directory):
    try:
        directory.rmdir()
        fsync_directory(directory.parent)
    except OSError:
        # Unrelated contents or permission changes remain operator-owned.
        pass


def remove_staging(stage, allowed_mode):
    if not os.path.lexists(stage):
        return
    info = stage.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) not in {0o600, allowed_mode}):
        raise Refusal("ambiguous_setup_staging_file")
    stage.unlink()
    fsync_directory(stage.parent)


def apply_file(target, stage, before, after, mode, *, remove_directory):
    if file_state(target) != before:
        raise Refusal("managed_hook_drift")
    if after is None:
        target.unlink()
        fsync_directory(target.parent)
        if remove_directory:
            remove_empty_directory(target.parent)
        return
    if not target.parent.exists():
        target.parent.mkdir(mode=0o700)
        fsync_directory(target.parent.parent)
    descriptor = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(after)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        if file_state(target) != before:
            raise Refusal("managed_hook_drift")
        os.replace(stage, target)
        fsync_directory(target.parent)
    finally:
        stage.unlink(missing_ok=True)


def finish(archive, project, journal, *, applied):
    with archive.connection(write=True) as db:
        if applied and journal["operation"] == "setup":
            db.execute("INSERT INTO setup_receipts VALUES(?, ?)", (project, encode(journal)))
        if applied and journal["operation"] == "uninstall":
            db.execute("DELETE FROM setup_receipts WHERE project=?", (project,))
        db.execute("DELETE FROM setup_journal WHERE project=?", (project,))


def instrument(archive, project, operation, approval=None):
    archive.require_live()
    if operation not in {"setup", "uninstall", "recover"}:
        raise Refusal("unknown_setup_operation")
    with lock(archive):
        with archive.connection() as db:
            project_binding = archive.bound(db, project)
            if project_binding["adapter"] != "hooks":
                raise Refusal("hook_project_binding_required")
            journal = saved(db, "setup_journal", project)
            receipt = saved(db, "setup_receipts", project)
        target = Path(project_binding["path"]) / ".codex" / "hooks.json"
        stage = target.with_name(".observatory-hooks-stage-" + project)
        before, old_mode = file_state(target)
        before_pin = file_pin(before)
        if journal:
            if operation != "recover":
                raise Refusal("setup_recovery_required")
            if (before_pin, old_mode) == (journal["after_sha256"], journal["after_mode"]):
                state = "after"
            elif (before_pin, old_mode) == (journal["before_sha256"], journal["before_mode"]):
                state = "before"
            else:
                raise Refusal("ambiguous_setup_recovery")
            plan = {"operation": "recover", "project": project, "state": state,
                    "journal_sha256": digest(encode(journal))}
            with_approval(plan, approval)
            if approval is not None:
                remove_staging(stage, journal["after_mode"])
                if journal["created_directory"] and before is None:
                    remove_empty_directory(target.parent)
                finish(archive, project, journal, applied=state == "after")
            return plan
        if os.path.lexists(stage):
            raise Refusal("unexpected_setup_staging_file")
        if operation == "recover":
            raise Refusal("setup_journal_not_found")

        if operation == "setup":
            if receipt:
                raise Refusal("hook_setup_already_installed")
            after, changes = inject(before, managed_groups(archive, project))
            new_mode = old_mode if old_mode is not None else 0o600
            created_directory = not target.parent.exists()
        else:
            if not receipt:
                raise Refusal("hook_setup_receipt_not_found")
            if (before_pin, old_mode) != (receipt["after_sha256"], receipt["after_mode"]):
                raise Refusal("managed_hook_drift")
            restored = remove_inserts(before, receipt["insertions"])
            after = restored if receipt["before_sha256"] is not None else None
            if file_pin(after) != receipt["before_sha256"]:
                raise Refusal("hook_restoration_digest_mismatch")
            changes = receipt["insertions"]
            new_mode = receipt["before_mode"]
            created_directory = receipt["created_directory"]
        plan = {"schema_version": "1.0.0", "operation": operation, "project": project,
                "runtime": RUNTIME, "source_sha256": source_pin(), "target": str(target), "before_sha256": before_pin, "after_sha256": file_pin(after),
                "before_mode": old_mode, "after_mode": new_mode, "insertions": changes,
                "created_directory": created_directory}
        with_approval(plan, approval)
        if approval is not None:
            with archive.connection(write=True) as db:
                db.execute("INSERT INTO setup_journal VALUES(?, ?)", (project, encode(plan)))
                db.execute("UPDATE projects SET active=NULL, institutional_pin=NULL WHERE id=?", (project,))
                archive.record_action(db, operation, project, approval=plan["sha256"])
            apply_file(target, stage, (before, old_mode), after, new_mode, remove_directory=created_directory)
            finish(archive, project, plan, applied=True)
        return plan


def with_approval(plan, approval):
    plan["sha256"] = digest(encode(plan))
    if approval is not None and not hmac.compare_digest(approval, plan["sha256"]):
        raise Refusal("stale_setup_approval")


def check_receipt(db, binding, *, verify_source=False):
    project = binding["id"]
    if saved(db, "setup_journal", project):
        raise Refusal("setup_recovery_required")
    receipt = saved(db, "setup_receipts", project)
    if not receipt:
        raise Refusal("hook_setup_receipt_required")
    before, mode = file_state(Path(binding["path"]) / ".codex" / "hooks.json")
    if (file_pin(before), mode) != (receipt["after_sha256"], receipt["after_mode"]):
        raise Refusal("managed_hook_drift")
    if verify_source and receipt["source_sha256"] != source_pin():
        raise Refusal("managed_hook_source_changed")
