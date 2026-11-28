"""Validated ownership records and filesystem observations for the installer."""
import base64
import ctypes
from dataclasses import dataclass, field
import errno
from functools import cache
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
FORMAT = "1.0.0"
PIN = re.compile(r"[a-f0-9]{64}")
SEGMENT = re.compile(r"[A-Za-z0-9._-]*[A-Za-z0-9_-]")


def stop(code, path, message):
    raise checks.Blocked(code, "project", path, message)


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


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
        unsupported = not hasattr(os, "listxattr") or bool(os.listxattr(fd))
    if unsupported:
        stop("unsupported_metadata", path, "Use files with ordinary permissions and no extended attributes, ACLs or flags.")


def read_file(root, path):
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
            return File(stream.read(), stat.S_IMODE(opened.st_mode), opened.st_gid)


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


def validate_generation(value):
    exact_keys(value, ("release", "source", "manifest_sha256", "profiles", "prefix", "agents_sha256", "files"))
    if not releases.IDENTITY.fullmatch(value["release"]):
        raise ValueError
    exact_keys(value["source"], ("repository", "commit"))
    if not value["source"]["repository"].startswith("https://") or not re.fullmatch("[a-f0-9]{40}", value["source"]["commit"]):
        raise ValueError
    require_digest(value["manifest_sha256"])
    require_digest(value["agents_sha256"])
    profiles = value["profiles"]
    if not isinstance(profiles, list) or profiles != sorted(set(profiles)) or not all(
        releases.IDENTITY.fullmatch(profile) for profile in profiles
    ):
        raise ValueError
    prefix = value["prefix"].encode()
    if (len(prefix) > checks.INSTRUCTION_BUDGET or not prefix.startswith(checks.BLOCK_START + b"\n")
            or not prefix.endswith(checks.BLOCK_END + b"\n\n") or b"\0" in prefix):
        raise ValueError
    files = value["files"]
    if not isinstance(files, dict) or not {".andes/content/CONSTITUTION.md", ".andes/content/skills/ROUTING.md"} <= files.keys():
        raise ValueError
    if not collision_free(set(files)) or not all(safe_payload_path(path) for path in files):
        raise ValueError
    for item in files.values():
        exact_keys(item, ("data", "sha256", "gid"))
        require_digest(item["sha256"])
        validate_gid(item["gid"])
        if checks.digest(base64.b64decode(item["data"], validate=True)) != item["sha256"]:
            raise ValueError
    if any(f".agents/skills/{name}/SKILL.md" not in files for name in bundles(files)):
        raise ValueError


def validate_gid(gid):
    if type(gid) is not int or not 0 <= gid < 2**32 - 1:
        raise ValueError


def valid_identity(value):
    return isinstance(value, list) and len(value) == 2 and all(type(part) is int and part >= 0 for part in value)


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
                not valid_identity(token) and not (preview and token is None) for token in created.values()
            )):
        raise ValueError


def receipt_file(value):
    return File(encoded(value), 0o600) if value is not None else None


def load_receipt(root, identity):
    file = read_file(root, STATE)
    if file is None:
        return None
    try:
        namespace = checks.entry(root, ".andes", "project")
        if namespace.st_uid != os.geteuid() or stat.S_IMODE(namespace.st_mode) != 0o700:
            raise ValueError
        value = releases.parse_json(file.raw, STATE)
        validate_receipt(value, identity)
        if receipt_file(value) != file:
            raise ValueError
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
