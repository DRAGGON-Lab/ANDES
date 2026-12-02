"""Read Git metadata with no target configuration, filters or worktree scan."""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
import tempfile
import time

from orientation_paths import (
    Refusal, bounded_names, descend, present, read_regular, require_exact, stamp, stat_at,
)
from resolve_release import require_regular

MAX_METADATA = 4 * 1024 * 1024
MAX_OBJECT_ENTRIES = 4096
FANOUT = re.compile(r"[0-9a-f]{2}")
LOOSE = re.compile(r"(?:[0-9a-f]{38}|[0-9a-f]{62})")
PACK = re.compile(r"pack-(?:[0-9a-f]{40}|[0-9a-f]{64})\.(?:pack|idx|rev|bitmap|keep|mtimes)")
GIT_SECONDS = 4
OID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")
REF = re.compile(rb"refs/heads/[A-Za-z0-9_./-]+")
# Search only installation directories. A project directory or PATH injection cannot select Git.
GIT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


def plumbing(binary, git_dir, environment, *args):
    deadline = time.monotonic() + GIT_SECONDS
    with subprocess.Popen(
        [binary, "--no-pager", "--no-replace-objects", "--git-dir=" + str(git_dir), *args],
        cwd=git_dir, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as child:
        result = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                while selector.select(max(0, deadline - time.monotonic())):
                    chunk = os.read(child.stdout.fileno(), min(64 * 1024, MAX_METADATA + 1 - len(result)))
                    if not chunk:
                        if child.wait(timeout=max(0, deadline - time.monotonic())):
                            raise Refusal("git_metadata_unavailable")
                        return bytes(result)
                    result.extend(chunk)
                    if len(result) > MAX_METADATA:
                        raise Refusal("git_metadata_limit")
            raise Refusal("git_metadata_timeout")
        except subprocess.TimeoutExpired:
            raise Refusal("git_metadata_timeout") from None
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def parse_listing(raw, *, tree):
    result = {}
    for line in raw.rstrip(b"\0").split(b"\0") if raw else []:
        attributes, path = line.split(b"\t", 1)
        first, second, third = attributes.split()
        if tree:
            result[path] = [(first, third, b"0")]
        else:
            result.setdefault(path, []).append((first, second, third))
    return result


def read_head(git_dir):
    raw, head_stamp = read_regular(git_dir, "HEAD", 4096, "git_metadata_limit")
    token = raw.rstrip(b"\n")
    if OID.fullmatch(token):
        return token, head_stamp
    ref = token.removeprefix(b"ref: ")
    parts = ref.split(b"/")
    if token == ref or not REF.fullmatch(ref) or any(
            not part or part.startswith(b".") or b".." in part or part.endswith(b".lock") for part in parts):
        raise Refusal("git_metadata_unavailable")
    try:
        with ExitStack() as stack:
            fd = git_dir
            for part in parts[:-1]:
                fd = stack.enter_context(descend(fd, os.fsdecode(part)))
            current = read_regular(fd, os.fsdecode(parts[-1]), 128, "git_metadata_limit")[0].rstrip(b"\n")
    except FileNotFoundError:
        if not present(git_dir, "packed-refs"):
            return None, head_stamp
        packed = read_regular(git_dir, "packed-refs", MAX_METADATA, "git_metadata_limit")[0]
        matches = [line.split(b" ", 1)[0] for line in packed.splitlines() if line.endswith(b" " + ref)]
        if not matches:
            return None, head_stamp
        if len(matches) != 1:
            raise Refusal("git_metadata_unavailable")
        current = matches[0]
    if not OID.fullmatch(current):
        raise Refusal("git_metadata_unavailable")
    return current, head_stamp


def git_observation(project, root, admitted, *, missing=()):
    base = {"head": None, "staged": "unknown", "admitted_sources": "unknown",
            "whole_worktree": "unknown", "source_differences": []}
    if not present(project, ".git"):
        return {"kind": "standalone", **base}
    try:
        require_exact(bounded_names(project, 4096), ".git")
        with descend(project, ".git") as git_dir:
            head, head_stamp = read_head(git_dir)
            try:
                return observe_index(git_dir, root, admitted, missing, head, head_stamp, base)
            except (OSError, Refusal, ValueError) as error:
                return {"kind": "git", **base, "head": head.decode() if head else None,
                        "reason": error.code if isinstance(error, Refusal) else "git_metadata_unavailable"}
    except (OSError, Refusal, ValueError) as error:
        return {"kind": "git", **base,
                "reason": "git_layout_unsupported" if isinstance(error, Refusal)
                and error.code == "unsafe_entry" else "git_metadata_unavailable"}


def object_store_stamps(objects):
    """Validate inventory metadata before Git opens its object store."""
    remaining = MAX_OBJECT_ENTRIES
    found = {".": stamp(os.fstat(objects))}
    try:
        first = bounded_names(objects, remaining)
        remaining -= len(first)
        for name in first:
            if name not in {"info", "pack"} and not FANOUT.fullmatch(name):
                raise Refusal("git_object_layout_unsupported")
            with descend(objects, name) as directory:
                names = bounded_names(directory, remaining)
                remaining -= len(names)
                found[name] = stamp(os.fstat(directory))
                if name == "info":
                    if {"alternates", "http-alternates"} & set(names):
                        raise Refusal("git_alternates_unsupported")
                    # Git may consult commit graphs and multi-pack indices. Keep the
                    # v1 reader to configurations where neither auxiliary path is used.
                    if names and set(names) != {"packs"}:
                        raise Refusal("git_object_layout_unsupported")
                for entry in names:
                    if (name == "pack" and not PACK.fullmatch(entry)
                            or name not in {"info", "pack"} and not LOOSE.fullmatch(entry)):
                        raise Refusal("git_object_layout_unsupported")
                    info = stat_at(directory, entry)
                    require_regular(entry, info)
                    if info.st_dev != os.fstat(directory).st_dev:
                        raise Refusal("git_object_layout_unsupported")
                    found[f"{name}/{entry}"] = stamp(info)
    except Refusal as error:
        if error.code == "entry_limit":
            raise Refusal("git_metadata_limit") from None
        raise
    return found


def observe_index(git_dir, root, admitted, missing, head, head_stamp, base):
    binary = shutil.which("git", path=GIT_PATH)
    if binary is None:
        raise Refusal("git_unavailable")
    if present(git_dir, "commondir"):
        raise Refusal("git_layout_unsupported")
    with descend(git_dir, "objects") as objects:
        object_layout = object_store_stamps(objects)
        index, index_stamp = (read_regular(git_dir, "index", MAX_METADATA, "git_metadata_limit")
                              if present(git_dir, "index") else (None, None))
        # An inert Git directory provides plumbing access without reading project config.
        # Only index metadata is copied. Object lookups pass through the explicit object store.
        scratch = Path("/private/tmp" if Path("/private/tmp").is_dir() else "/tmp").resolve()
        if scratch == root or root in scratch.parents:
            raise Refusal("git_scratch_inside_project")
        with tempfile.TemporaryDirectory(prefix="andes-orient-", dir=scratch) as temporary:
            directory = Path(temporary)
            (directory / "objects").mkdir()
            (directory / "refs").mkdir()
            (directory / "HEAD").write_text("ref: refs/heads/orientation\n")
            if index is not None:
                (directory / "index").write_bytes(index)
            sha256_repo = bool(head and len(head) == 64)
            version = 1 if sha256_repo else 0
            (directory / "config").write_text(
                f"[core]\nrepositoryformatversion = {version}\nbare = true\nfsmonitor = false\n"
                + ("[extensions]\nobjectformat = sha256\n" if sha256_repo else ""))
            env = {
                "PATH": GIT_PATH, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
                "GIT_OBJECT_DIRECTORY": str(root / ".git" / "objects"),
            }
            staged = parse_listing(plumbing(binary, directory, env, "ls-files", "--stage", "-z"), tree=False)
            tracked = parse_listing(
                plumbing(binary, directory, env, "ls-tree", "-r", "-z", head.decode() + "^{commit}")
                if head else b"", tree=True)
        if (read_head(git_dir) != (head, head_stamp)
                or (read_regular(git_dir, "index", MAX_METADATA, "git_metadata_limit")[1]
                    if present(git_dir, "index") else None) != index_stamp
                or stamp(os.fstat(objects)) != stamp(os.stat(root / ".git/objects", follow_symlinks=False))
                or object_store_stamps(objects) != object_layout):
            raise Refusal("git_metadata_changed")
    differences = [{"path": path, "reason": "tracked_file_missing"}
                   for path in missing if os.fsencode(path) in staged]
    for path, (raw, identity) in sorted(admitted.items()):
        entries = staged.get(os.fsencode(path), [])
        if len(entries) != 1 or entries[0][2] != b"0":
            reason = "untracked" if not entries else "unmerged"
        else:
            mode, expected, _ = entries[0]
            kind = "sha256" if len(expected) == 64 else "sha1"
            blob = hashlib.new(kind, f"blob {len(raw)}\0".encode() + raw).hexdigest().encode()
            observed_mode = b"100755" if identity["mode"] & 0o100 else b"100644"
            reason = "bytes_or_mode_differ" if (blob != expected or mode != observed_mode) else None
        if reason:
            differences.append({"path": path, "reason": reason})
    return {
        **base, "kind": "git", "head": head.decode() if head else None,
        "staged": "changed" if staged != tracked else "unchanged",
        "admitted_sources": "changed" if differences else "unchanged",
        "source_differences": differences,
        "index_sha256": hashlib.sha256(index).hexdigest() if index is not None else None,
    }
