"""Bounded descriptor-relative access for A3.2 orientation."""
from contextlib import ExitStack, contextmanager
import errno
from itertools import islice
import os
from pathlib import Path
import re
import secrets
import stat
import unicodedata

from resolve_release import open_directory, open_regular

MAX_DEPTH = 4
MAX_ENTRIES = 4096
MAX_SOURCES = 128
MAX_SOURCE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024
MAX_INDEX_BYTES = 16 * 1024 * 1024
RESTRICTED_PATH_NAMES = {
    "private", "restricted", "controlled", "protected", "held-out", "heldout",
    "secret", "secrets", "credential", "credentials", "password", "passwords", "passwd",
    "passphrase", "passphrases", "token", "tokens", "access-token", "access_token",
    "api-key", "api-keys", "api_key", "api_keys", "data", "dataset", "datasets",
    "raw-data", "raw_data", "installer-state", "installer_state",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "id_mldsa44_ed25519", "id_xmss",
    "ssh_host_rsa_key", "ssh_host_dsa_key", "ssh_host_ecdsa_key", "ssh_host_ed25519_key",
    "ssh_host_mldsa44_ed25519_key",
}
RESTRICTED_PATH_PREFIXES = tuple(
    name + separator for name in sorted(RESTRICTED_PATH_NAMES) for separator in ("-", "_", " "))
EXCLUDED = RESTRICTED_PATH_NAMES | {
    "skills", "node_modules", "vendor", "venv", "codex_home", "codex-home",
}
PRIVATE_KEY_HEADER = re.compile(
    rb"(?m)^[ \t]{0,8}(?:-----BEGIN (?:[A-Z0-9]+ ){0,5}PRIVATE KEY(?: BLOCK)?-----[ \t\r]*$"
    rb"|PuTTY-User-Key-File-[23]:)")



class Refusal(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def fold(name):
    return unicodedata.normalize("NFKC", name).casefold()


def excluded(name):
    name = fold(name)
    stem = name.split(".", 1)[0]
    return (name.startswith(".") or name in EXCLUDED or stem in EXCLUDED
            or name.startswith(RESTRICTED_PATH_PREFIXES)
            or name.endswith((".key", ".pem", ".p12", ".pfx", ".ppk")))


def relative(path, *, scope=False):
    if scope and path == ".":
        return []
    parts = path.split("/")
    if (len(path) > 1024 or any(not part or part in {".", ".."} for part in parts)
            or "\\" in path or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in path)):
        raise Refusal("invalid_relative_path")
    if any(excluded(part) for part in parts):
        raise Refusal("excluded_path")
    if len(parts) > MAX_DEPTH + (0 if scope else 1):
        raise Refusal("depth_limit")
    return parts


def stamp(info):
    return {
        "device": info.st_dev, "inode": info.st_ino, "mode": info.st_mode,
        "links": info.st_nlink, "size": info.st_size,
        "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
    }


def stat_at(fd, name):
    return os.stat(name, dir_fd=fd, follow_symlinks=False)


def present(fd, name):
    try:
        stat_at(fd, name)
    except FileNotFoundError:
        return False
    return True


def bounded_names(fd, ceiling):
    if ceiling < 0:
        raise Refusal("entry_limit")
    with os.scandir(fd) as entries:
        names = [entry.name for entry in islice(entries, ceiling + 1)]
    if len(names) > ceiling:
        raise Refusal("entry_limit")
    return sorted(names)


def require_exact(names, name):
    matches = [entry for entry in names if fold(entry) == fold(name)]
    if matches and matches != [name]:
        raise Refusal("unsafe_entry")
    if not matches:
        raise FileNotFoundError(errno.ENOENT, "missing entry")


@contextmanager
def descend(parent, name, *, same_device=True):
    before = stat_at(parent, name)
    if not stat.S_ISDIR(before.st_mode):
        raise Refusal("unsafe_entry")
    with open_directory(name, name, parent) as child:
        actual = os.fstat(child)
        if (not os.path.samestat(before, actual)
                or same_device and actual.st_dev != os.fstat(parent).st_dev):
            raise Refusal("unsafe_entry")
        yield child
        if not os.path.samestat(stat_at(parent, name), os.fstat(child)):
            raise Refusal("entry_changed")


@contextmanager
def physical_directory(path, forbidden=()):
    """Open an absolute path component by component and reject a forbidden ancestor."""
    path = Path(path)
    if ".." in path.parts or path.anchor != "/" or len(path.parts) > 64:
        raise Refusal("unsafe_path")
    with ExitStack() as stack:
        directory = stack.enter_context(open_directory("/", "/"))
        for name in path.parts[1:]:
            require_exact(bounded_names(directory, MAX_ENTRIES), name)
            directory = stack.enter_context(descend(directory, name, same_device=False))
            if any(os.path.samestat(os.fstat(directory), item) for item in forbidden):
                raise Refusal("inside_project")
        yield directory


def read_regular(parent, name, ceiling, limit_code, charge=None):
    before = stat_at(parent, name)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or before.st_dev != os.fstat(parent).st_dev):
        raise Refusal("unsafe_entry")
    if before.st_size > ceiling:
        raise Refusal(limit_code)
    with open_regular(parent, name, name) as stream:
        opened = os.fstat(stream.fileno())
        if stamp(opened) != stamp(before):
            raise Refusal("entry_changed")
        raw = stream.read(opened.st_size)
        if charge is not None:
            charge(len(raw))
        if (stamp(os.fstat(stream.fileno())) != stamp(opened)
                or stamp(stat_at(parent, name)) != stamp(opened) or len(raw) != opened.st_size):
            raise Refusal("entry_changed")
    return raw, stamp(opened)


def external_read(path, project, ceiling):
    path = Path(path).absolute()
    with physical_directory(path.parent, (project,)) as directory:
        require_exact(bounded_names(directory, MAX_ENTRIES), path.name)
        return read_regular(directory, path.name, ceiling, "external_size_limit")[0]


def export_new(path, project, raw):
    path = Path(path).absolute()
    with physical_directory(path.parent, (project,)) as directory:
        names = bounded_names(directory, MAX_ENTRIES)
        if any(fold(name) == fold(path.name) for name in names):
            raise Refusal("export_exists")
        if len(raw) > MAX_INDEX_BYTES:
            raise Refusal("index_size_limit")
        publish_new(directory, path.name, raw)


def publish_new(directory, name, raw):
    """Publish a completed file without replacing an existing entry."""
    temporary = ".andes-record-" + secrets.token_hex(12)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
        os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory,
                follow_symlinks=False)
    finally:
        os.unlink(temporary, dir_fd=directory)


def nested_repo(fd):
    return any(present(fd, label) for label in (".git", ".hg", ".svn")) or all(
        present(fd, name) for name in ("HEAD", "objects", "refs"))


class Project:
    def __init__(self, fd):
        self.fd = fd
        self.remaining = MAX_ENTRIES
        self.listings = {}
        self.directories = {}
        self.entries = {}
        self.bytes_read = 0

    def names(self, fd, path):
        current = stamp(os.fstat(fd))
        if path in self.listings:
            if self.directories[path] != current:
                raise Refusal("entry_changed")
            return self.listings[path]
        try:
            names = bounded_names(fd, self.remaining)
        except Refusal:
            self.remaining = 0
            raise
        self.remaining -= len(names)
        if stamp(os.fstat(fd)) != current:
            raise Refusal("entry_changed")
        self.listings[path] = names
        self.directories[path] = current
        return names

    @contextmanager
    def directory(self, parts):
        with ExitStack() as stack:
            fd = self.fd
            for depth, name in enumerate(parts):
                require_exact(self.names(fd, "/".join(parts[:depth]) or "."), name)
                fd = stack.enter_context(descend(fd, name))
                if nested_repo(fd):
                    raise Refusal("nested_repository")
            yield fd

    def read(self, path):
        remaining = MAX_TOTAL_BYTES - self.bytes_read
        if remaining <= 0:
            raise Refusal("total_byte_limit")
        if path not in self.entries:
            self.target(path)
        parts = relative(path)
        code = "total_byte_limit" if remaining < MAX_SOURCE_BYTES else "source_size_limit"
        with self.directory(parts[:-1]) as fd:
            require_exact(self.names(fd, "/".join(parts[:-1]) or "."), parts[-1])
            raw, identity = read_regular(fd, parts[-1], min(remaining, MAX_SOURCE_BYTES), code,
                                         self.charge_bytes)
            if PRIVATE_KEY_HEADER.search(raw.removeprefix(b"\xef\xbb\xbf")):
                raise Refusal("private_key_source")
            return raw, identity

    def charge_bytes(self, length):
        self.bytes_read += length

    def directory_stamp(self, path):
        with self.directory(relative(path, scope=True)) as fd:
            return stamp(os.fstat(fd))

    def target(self, path):
        """Observe the entry type without opening or digesting a payload."""
        parts = relative(path)
        with self.directory(parts[:-1]) as fd:
            require_exact(self.names(fd, "/".join(parts[:-1]) or "."), parts[-1])
            info = stat_at(fd, parts[-1])
            entry = {"identity": stamp(info), "kind": "unsafe_entry"}
            self.entries[path] = entry
            if stat.S_ISDIR(info.st_mode):
                with descend(fd, parts[-1]) as child:
                    if nested_repo(child):
                        entry["kind"] = "nested_repository"
                        raise Refusal("nested_repository")
                entry["kind"] = "directory"
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_dev == os.fstat(fd).st_dev:
                entry["kind"] = "file"
            else:
                raise Refusal("unsafe_entry")
            return entry["kind"]
