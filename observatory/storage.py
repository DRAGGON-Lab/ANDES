"""Owner-only paths and durable private files."""
from pathlib import Path
import os
import stat
import tempfile

from .contracts import Refusal


def canonical(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path:
        raise Refusal("absolute_canonical_path_required")
    return path


def private_directory(path, *, create=False):
    path = canonical(path)
    codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
    home_state = Path.home().resolve() / ".codex"
    protected = (codex_home, home_state)
    for parent in (path, *path.parents):
        if (parent.name.casefold() in {".git", ".andes", ".codex"}
                or any(parent == root or parent.exists() and root.exists() and parent.samefile(root)
                       for root in protected)
                or os.path.lexists(parent / ".git")):
            raise Refusal("archive_overlaps_repository_or_managed_state")
        if parent == path and create and not parent.exists():
            continue
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in {0, os.getuid()}:
            raise Refusal("unsafe_directory_owner")
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            raise Refusal("unsafe_directory_permissions")
    if create:
        path.mkdir(mode=0o700, exist_ok=False)
    info = path.lstat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise Refusal("private_directory_requires_mode_0700")
    return path


def check_private_file(path, *, optional=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return
        raise
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise Refusal("private_file_requires_single_owner_mode_0600")


def write_new(path, payload):
    """Publish complete bytes without overwriting another operator file."""
    descriptor, scratch_name = tempfile.mkstemp(dir=path.parent, prefix=".observatory-")
    scratch = Path(scratch_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(scratch, path)
    finally:
        scratch.unlink()
    fsync_directory(path.parent)


def fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
