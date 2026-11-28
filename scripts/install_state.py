"""Validated ownership records and filesystem observations for the installer."""
import base64
import ctypes
from dataclasses import dataclass, field
import errno
from functools import cache
import hashlib
from io import BytesIO
import json
import os
from pathlib import PurePosixPath
import re
import stat
import sys

import preflight as checks
import resolve_release as releases

STATE = ".andes/install-state.json"
JOURNAL = ".andes-transaction"
AGENTS = "AGENTS.md"
FORMAT = "2.0.0"
MIB = 1024 * 1024
PAYLOAD_LIMIT = checks.SKILL_FILE_BUDGET
GENERATION_LIMIT = 32 * MIB
GENERATION_RECORD_LIMIT = 48 * MIB
RECEIPT_LIMIT = 98 * MIB
JOURNAL_LIMIT = 202 * MIB
ARTIFACT_METADATA_LIMITS = (2 * MIB, 2 * MIB, 64 * 1024)
ENTRY_LIMIT = 1024
PATH_LIMIT = 1024
IDENTITY_TEXT_LIMIT = 4096
JSON_STRING_LIMIT = 4 * ((PAYLOAD_LIMIT + 2) // 3)
JSON_STRUCTURE = re.compile(rb'["\\{}\[\],:]')
ENCODER = json.JSONEncoder(sort_keys=True, separators=(",", ":"))
MAX_DIR_STAMP = [2**64 - 1, 2**64 - 1, 2**32 - 2, 2**32 - 2, 0o777]
PIN = re.compile(r"[a-f0-9]{64}")
SEGMENT = re.compile(r"[A-Za-z0-9._-]*[A-Za-z0-9_-]")


def stop(code, path, message):
    raise checks.Blocked(code, "project", path, message)


def json_chunks(value):
    for chunk in ENCODER.iterencode(value):
        yield chunk.encode()
    yield b"\n"


def encoded(value, *, limit=None, path=STATE):
    if limit is None:
        return (ENCODER.encode(value) + "\n").encode()
    with BytesIO() as buffer:
        for chunk in json_chunks(value):
            if buffer.tell() + len(chunk) > limit:
                raise checks.size_limit("project", path, limit)
            buffer.write(chunk)
        return buffer.getvalue()


def check_encoded_size(value, limit, path):
    size = 0
    for chunk in json_chunks(value):
        size += len(chunk)
        if size > limit:
            raise checks.size_limit("project", path, limit)


def json_digest(value):
    digest = hashlib.sha256()
    for chunk in json_chunks(value):
        digest.update(chunk)
    return digest.hexdigest()


def canonical_json(raw, value):
    offset = 0
    for chunk in json_chunks(value):
        if not raw.startswith(chunk, offset):
            return False
        offset += len(chunk)
    return len(raw) == offset


def parse_record(raw, path):
    # Make JSON container allocation proportional to the supported state shape.
    if not raw.isascii():
        raise ValueError("State must use its canonical ASCII JSON representation")
    depth = tokens = 0
    quote_start = None
    escaped_through = -1
    for match in JSON_STRUCTURE.finditer(raw):
        symbol = match[0]
        if match.start() <= escaped_through:
            continue
        if quote_start is not None:
            if match.start() - quote_start > JSON_STRING_LIMIT:
                raise ValueError("Unsupported state string length")
            if symbol == b"\\":
                escaped_through = match.start() + 1
            elif symbol == b'"':
                quote_start = None
            continue
        if symbol == b'"':
            quote_start = match.end()
        elif symbol in (b"{", b"["):
            depth += 1
        elif symbol in (b"}", b"]"):
            depth -= 1
        tokens += 1
        if not 0 <= depth <= 16 or tokens > 128 * 1024:
            raise ValueError("Unsupported state structure")
    if quote_start is not None:
        raise ValueError("Unterminated state string")
    value = releases.parse_json(raw, path)
    if value.get("schema_version") == "1.0.0":
        stop("state_version_unsupported", path, "Preserve version 1 state and reconcile it with compatible tooling.")
    return value


@dataclass(frozen=True)
class File:
    raw: bytes
    mode: int = 0o644
    gid: int = field(default_factory=os.getegid)

    def identity(self):
        return {"sha256": checks.digest(self.raw), "mode": self.mode, "gid": self.gid}


def identify(file):
    return file.identity() if file is not None else None


@cache
def darwin_metadata():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.flistxattr.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int)
    libc.flistxattr.restype = ctypes.c_ssize_t
    libc.acl_get_fd_np.argtypes = (ctypes.c_int, ctypes.c_int)
    libc.acl_get_fd_np.restype = ctypes.c_void_p
    libc.acl_free.argtypes = (ctypes.c_void_p,)
    libc.acl_free.restype = ctypes.c_int
    return libc


def check_plain_metadata(fd, path):
    if sys.platform == "darwin":
        libc = darwin_metadata()
        attrs = libc.flistxattr(fd, None, 0, 0)
        acl = libc.acl_get_fd_np(fd, 0x100)  # Darwin ACL_TYPE_EXTENDED.
        acl_error = ctypes.get_errno()
        if acl:
            libc.acl_free(acl)
        unsupported = attrs != 0 or bool(acl) or acl_error != errno.ENOENT or bool(os.fstat(fd).st_flags)
    else:
        unsupported = (not hasattr(os, "listxattr") or bool(os.listxattr(fd))
                       or bool(getattr(os.fstat(fd), "st_flags", 0)))
    if unsupported:
        stop("unsupported_metadata", path, "Use entries with ordinary permissions and no extended attributes, ACLs or flags.")


def directory_stamp(fd, path, device, mode):
    info = os.fstat(fd)
    if (not stat.S_ISDIR(info.st_mode) or info.st_dev != device or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != mode):
        stop("file_drift", path, "Reconcile the permissions or ownership of the managed directory.")
    check_plain_metadata(fd, path)
    return [info.st_dev, info.st_ino, info.st_uid, info.st_gid, mode]


def directory_mode(path):
    return 0o700 if path in (".andes", JOURNAL) else 0o755


def valid_dir_stamp(value, mode):
    return (isinstance(value, list) and len(value) == len(MAX_DIR_STAMP) and value[-1] == mode
            and all(type(part) is int and 0 <= part <= maximum
                    for part, maximum in zip(value, MAX_DIR_STAMP)))


def read_file(root, path, *, limit=None, diagnostic_path=None):
    if limit is None:
        limit = {AGENTS: checks.INSTRUCTION_BUDGET, STATE: RECEIPT_LIMIT}.get(path, PAYLOAD_LIMIT)
    label = diagnostic_path or path
    with checks.at_path(root, path, "project") as (parent, name):
        info = checks.lookup(parent, name, "project", path) if parent is not None else None
        if info is None:
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
            stop("unsafe_path", path, "Use a singly linked regular file owned by the project operator.")
        if info.st_dev != os.fstat(root).st_dev or stat.S_IMODE(info.st_mode) > 0o777:
            stop("unsafe_path", path, "Use a regular file with ordinary permissions on the project filesystem.")
        with releases.open_regular(parent, name, path) as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(info, opened):
                stop("file_drift", path, "The file changed while reading.")
            check_plain_metadata(stream.fileno(), path)
            try:
                raw = releases.read_bounded(stream, label, limit)
            except releases.ReadLimitExceeded:
                raise checks.size_limit("project", label, limit) from None
            return File(raw, stat.S_IMODE(opened.st_mode), opened.st_gid)


def parents(files):
    return {part.as_posix() for name in files for part in PurePosixPath(name).parents if part.parts}


def safe_payload_path(path):
    parts = path.split("/")
    if not all(SEGMENT.fullmatch(part) and not releases.DEVICE_NAME.fullmatch(part.split(".", 1)[0])
               for part in parts):
        return False
    if parts[:2] == [".andes", "content"]:
        return checks.supported_markdown("/".join(parts[2:]))
    if parts[:2] != [".agents", "skills"] or len(parts) < 4 or not checks.NAME.fullmatch(parts[2].encode()):
        return False
    return parts[3:] == ["SKILL.md"] or (
        parts[3] == "references" and checks.supported_markdown("/".join(parts[4:])))


def bundles(files):
    return {path.split("/")[2] for path in files if path.startswith(".agents/skills/")}


def ordered_paths(paths):
    return sorted(paths, key=lambda path: (path.count("/"), path))


def collision_free(paths):
    names = paths | parents(paths)
    return not paths.intersection(parents(paths)) and len({checks.fold(path) for path in names}) == len(names)


def generation_files(generation):
    return {path: File(base64.b64decode(item["data"], validate=True), gid=item["gid"]) for path, item in generation["files"].items()}


def generation(resolution, files, prefix, suffix):
    return {
        **{key: resolution[key] for key in ("release", "source", "manifest_sha256", "profiles")},
        "prefix": prefix.decode("utf-8"),
        "agents_sha256": checks.digest(prefix + (suffix.raw if suffix else b"")),
        "files": {path: {"data": base64.b64encode(file.raw).decode("ascii"), "sha256": checks.digest(file.raw), "gid": file.gid}
                  for path, file in files.items()},
    }


def exact_keys(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError


def require_digest(value):
    if not isinstance(value, str) or not PIN.fullmatch(value):
        raise ValueError


def check_generation_paths(paths):
    if any(len(path) > PATH_LIMIT or not path.isascii() or any(len(part) > 255 for part in path.split("/"))
           for path in paths):
        stop("size_limit", STATE, f"Use ASCII managed paths of at most {PATH_LIMIT} bytes and components of at most 255 bytes.")
    if len(paths | parents(paths)) > ENTRY_LIMIT:
        stop("size_limit", STATE, f"Select at most {ENTRY_LIMIT} managed files and ancestor directories.")


def validate_generation(value):
    exact_keys(value, ("release", "source", "manifest_sha256", "profiles", "prefix", "agents_sha256", "files"))
    if len(value["release"]) > IDENTITY_TEXT_LIMIT or not releases.IDENTITY.fullmatch(value["release"]):
        raise ValueError
    exact_keys(value["source"], ("repository", "commit"))
    repository = value["source"]["repository"]
    if (len(repository) > IDENTITY_TEXT_LIMIT or not repository.startswith("https://")
            or not re.fullmatch("[a-f0-9]{40}", value["source"]["commit"])):
        raise ValueError
    require_digest(value["manifest_sha256"])
    require_digest(value["agents_sha256"])
    profiles = value["profiles"]
    if not isinstance(profiles, list) or len(profiles) > ENTRY_LIMIT or profiles != sorted(set(profiles)) or not all(
        len(profile) <= IDENTITY_TEXT_LIMIT and releases.IDENTITY.fullmatch(profile) for profile in profiles
    ):
        raise ValueError
    prefix = value["prefix"].encode()
    if (len(prefix) > checks.INSTRUCTION_BUDGET or not prefix.startswith(checks.BLOCK_START + b"\n")
            or not prefix.endswith(checks.BLOCK_END + b"\n\n") or b"\0" in prefix):
        raise ValueError
    files = value["files"]
    if not isinstance(files, dict) or not {".andes/content/CONSTITUTION.md", ".andes/content/skills/ROUTING.md"} <= files.keys():
        raise ValueError
    check_generation_paths(set(files) | {STATE})
    if not collision_free(set(files)) or not all(safe_payload_path(path) for path in files):
        raise ValueError
    total = len(prefix)
    for path, item in files.items():
        exact_keys(item, ("data", "sha256", "gid"))
        require_digest(item["sha256"])
        validate_gid(item["gid"])
        data = item["data"]
        if not isinstance(data, str) or len(data) % 4 or not data.isascii():
            raise ValueError
        size = len(data) // 4 * 3 - (2 if data.endswith("==") else int(data.endswith("=")))
        if size > PAYLOAD_LIMIT:
            raise checks.size_limit("project", path, PAYLOAD_LIMIT)
        total += size
        if total > GENERATION_LIMIT:
            raise checks.size_limit("project", STATE, GENERATION_LIMIT)
    check_encoded_size(value, GENERATION_RECORD_LIMIT, STATE)
    for item in files.values():
        if checks.digest(base64.b64decode(item["data"], validate=True)) != item["sha256"]:
            raise ValueError
    if any(f".agents/skills/{name}/SKILL.md" not in files for name in bundles(files)):
        raise ValueError


def validate_gid(gid):
    if type(gid) is not int or not 0 <= gid < 2**32 - 1:
        raise ValueError


def valid_identity(value):
    return isinstance(value, list) and len(value) == 2 and all(type(part) is int and 0 <= part <= 2**64 - 1 for part in value)


def validate_receipt(value, identity, *, preview=False):
    exact_keys(value, ("schema_version", "identity", "original", "active", "prior", "created"))
    if value["schema_version"] != FORMAT or value["identity"] != identity:
        raise ValueError
    original = value["original"]
    if original is not None:
        exact_keys(original, ("sha256", "mode", "gid"))
        require_digest(original["sha256"])
        validate_gid(original["gid"])
        if type(original["mode"]) is not int or not 0 <= original["mode"] <= 0o777:
            raise ValueError
    validate_generation(value["active"])
    if value["prior"] is not None:
        validate_generation(value["prior"])
    created = value["created"]
    if (not isinstance(created, dict) or not set(created) <= parents({STATE, *value["active"]["files"]})
            or ".andes" not in created or any(
                not valid_dir_stamp(token, directory_mode(path)) and not (preview and token is None)
                for path, token in created.items()
            )):
        raise ValueError


def receipt_file(value):
    return File(encoded(value, limit=RECEIPT_LIMIT), 0o600) if value is not None else None


def load_receipt(root, identity):
    file = read_file(root, STATE)
    if file is None:
        return None
    try:
        value = parse_record(file.raw, STATE)
        validate_receipt(value, identity)
        if file.mode != 0o600 or file.gid != os.getegid() or not canonical_json(file.raw, value):
            raise ValueError
        with releases.open_directory(".andes", STATE, root) as namespace:
            actual = directory_stamp(namespace, ".andes", identity[0], 0o700)
            if actual != value["created"][".andes"]:
                stop("file_drift", ".andes", "Reconcile the changed private receipt directory.")
    except checks.Blocked:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
        stop("ownership_invalid", STATE, "Reconcile the project ownership receipt before writing.")
    return value


def managed_instructions(generation, suffix):
    raw = generation["prefix"].encode() + (suffix.raw if suffix is not None else b"")
    file = File(raw) if suffix is None else File(raw, suffix.mode, suffix.gid)
    if file.identity()["sha256"] != generation["agents_sha256"] or len(raw) > checks.INSTRUCTION_BUDGET:
        stop("ownership_invalid", AGENTS, "The receipt cannot reproduce recorded instructions.")
    return file


def original_from_live(root, original, before, after=None):
    live = read_file(root, AGENTS)
    for receipt in (before, after):
        if receipt is None:
            if identify(live) == original:
                return live
            continue
        active = receipt["active"]
        prefix = active["prefix"].encode()
        if live is None or not live.raw.startswith(prefix):
            continue
        suffix = File(live.raw[len(prefix):], live.mode, live.gid) if original is not None else None
        if identify(suffix) == original and live == managed_instructions(active, suffix):
            return suffix
    stop("file_drift", AGENTS, "Reconcile the project instructions with their recorded bytes and mode.")


def file_map(receipt, suffix):
    if receipt is None:
        return {AGENTS: suffix, STATE: None}
    files = generation_files(receipt["active"])
    files[AGENTS] = managed_instructions(receipt["active"], suffix)
    files[STATE] = receipt_file(receipt)
    return files


def verify_inventory(root, allowed_files, allowed_dirs):
    """Check exclusive owned trees without recursing into shared skill folders."""
    exclusive = [".andes", *(f".agents/skills/{name}" for name in sorted(bundles(allowed_files)))]
    for base in exclusive:
        with checks.at_path(root, base, "project") as (parent, name):
            inspect_tree(root, parent, name, base, allowed_files, allowed_dirs)


def inspect_tree(root, parent, name, path, allowed_files, allowed_dirs):
    if parent is None:
        return
    info = checks.lookup(parent, name, "project", path)
    if info is None:
        return
    if path in allowed_files and stat.S_ISREG(info.st_mode):
        return
    if path not in allowed_dirs or not stat.S_ISDIR(info.st_mode) or info.st_dev != os.fstat(root).st_dev:
        stop("destination_conflict", path, "Reconcile the unexpected entry in the owned namespace.")
    with releases.open_directory(name, path, parent) as directory:
        for child in sorted(os.listdir(directory)):
            if f"{path}/{child}" not in allowed_files | allowed_dirs:
                stop("destination_conflict", path, "Reconcile unexpected entries in the owned namespace.")
            inspect_tree(root, directory, child, f"{path}/{child}", allowed_files, allowed_dirs)


def observe(root, before, after, *, pending=False):
    actual = {}
    for path in sorted(before.keys() | after.keys()):
        prior, proposed = before.get(path), after.get(path)
        if not pending and prior is None and checks.entry(root, path, "project") is not None:
            stop("destination_conflict", path, "The proposed destination is occupied by an unowned entry.")
        actual[path] = read_file(root, path)
        if actual[path] != prior and (not pending or actual[path] != proposed):
            stop("file_drift", path, "Restore the recorded file bytes and mode before proceeding.")
    return actual
