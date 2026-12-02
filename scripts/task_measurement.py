"""Run one approved measurement under the macOS host sandbox."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import platform
import selectors
import signal
import stat
import subprocess
import sys
import time

from orient_project import digest

SANDBOX = "/usr/bin/sandbox-exec"
SYSTEM_PROFILE = Path("/System/Library/Sandbox/Profiles/system.sb")
STREAM_LIMIT = 64 * 1024
ENV = {"HOME": "/var/empty", "PATH": "/usr/bin:/bin", "TMPDIR": "/var/empty", "LC_ALL": "C"}
CONTAINMENT_PROBE = "/usr/bin/true"


@dataclass
class Observation:
    outcome: str
    exit_code: int | None
    reason: str | None
    streams: dict
    limitations: list


def sandbox_profile(executable, readable, writable):
    def match(operation, paths, matcher="literal"):
        return f"(allow {operation} " + " ".join(
            f"({matcher} {json.dumps(str(path), ensure_ascii=False)})" for path in sorted(set(map(str, paths)))) + ")"

    policy = [
        "(version 1)", "(deny default)", '(import "system.sb")',
        "(deny file-read*)", "(deny file-test-existence)", "(deny file-write*)", "(deny process-fork)",
        "(deny process-exec)", "(deny network*)", "(deny mach-lookup)", "(deny ipc-posix-shm-read*)",
        '(allow file-read* file-test-existence (subpath "/System/Library") (subpath "/usr/lib"))',
        match("process-exec file-map-executable", [executable]),
        match("file-read* file-test-existence", [*readable, *writable, executable, "/dev/null"]),
    ]
    if readable or writable:
        policy.append(match("file-read-metadata", [*readable, *writable], "path-ancestors"))
    if writable:
        policy.append(match("file-write*", writable))
    policy.append("(deny file-link)")
    return "\n".join(policy)


def omitted(reason):
    return Observation("not_run", None, reason, {}, [])


def kill_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def collect(process, deadline, cancelled):
    result = {name: bytearray() for name in ("stdout", "stderr")}
    truncated = set()
    with selectors.DefaultSelector() as selector:
        for name in result:
            stream = getattr(process, name)
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)
        while selector.get_map() or process.poll() is None:
            if cancelled():
                return "interrupted", result, truncated
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timed_out", result, truncated
            for key, _ in selector.select(timeout=min(remaining, 0.05)):
                data = os.read(key.fd, STREAM_LIMIT)
                if not data:
                    selector.unregister(key.fileobj)
                    continue
                buffer = result[key.data]
                capacity = STREAM_LIMIT - len(buffer)
                buffer.extend(data[:capacity])
                if len(data) > capacity:
                    truncated.add(key.data)
    return "succeeded" if process.returncode == 0 else "failed", result, truncated


def containment_available():
    if sys.platform != "darwin" or not os.access(SANDBOX, os.X_OK):
        return False
    policy = sandbox_profile(CONTAINMENT_PROBE, (), ())
    try:
        probe = subprocess.run([SANDBOX, "-p", policy, CONTAINMENT_PROBE],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, env=ENV, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


def protected_executable(path):
    """Trust only physical executable names on the running macOS read-only root."""
    if sys.platform != "darwin" or path.parent not in {Path("/bin"), Path("/usr/bin")}:
        return False
    try:
        device = os.stat("/").st_dev
        if not os.statvfs("/").f_flag & os.ST_RDONLY:
            return False
        for entry in (*path.parents, path):
            meta = entry.lstat()
            expected = stat.S_ISREG if entry == path else stat.S_ISDIR
            if (not expected(meta.st_mode) or meta.st_dev != device or meta.st_uid != 0
                    or meta.st_mode & 0o022):
                return False
    except OSError:
        return False
    return True


def run_measurement(root, argv, seconds, profile):
    if not containment_available():
        return omitted("The macOS host containment backend is unavailable.")
    if not protected_executable(Path(argv[0])):
        return omitted("The approved executable identity requires a physical binary on the read-only macOS system root.")
    state = {"signal": None}

    def cancel(signum, _frame):
        state["signal"] = signum

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {number: signal.signal(number, cancel) for number in signals}
    try:
        deadline = time.monotonic() + seconds
        try:
            process = subprocess.Popen(
                [SANDBOX, "-p", profile, *argv], cwd=root, start_new_session=True,
                close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=ENV, shell=False,
            )
        except OSError:
            return omitted("The host containment launcher could not start.")
        try:
            outcome, streams, truncated = collect(process, deadline, lambda: state["signal"] is not None)
        finally:
            if process.poll() is None:
                kill_group(process.pid)
            process.wait()
            process.stdout.close()
            process.stderr.close()
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    reason = {
        "timed_out": "The approved wall time elapsed.",
        "interrupted": "The host received an interruption signal.",
        "failed": "The contained command invocation exited unsuccessfully.",
    }.get(outcome)
    limitations = [f"{name} exceeded the {STREAM_LIMIT}-byte capture limit." for name in sorted(truncated)]
    if outcome in {"interrupted", "timed_out"}:
        limitations.append("Output capture stopped when the attempt was cancelled.")
    return Observation(outcome, process.returncode, reason,
                       {name: bytes(data) for name, data in streams.items()}, limitations)


def environment(executable_sha256, profile):
    system = platform.uname()
    return {"platform": system.system, "release": system.release, "machine": system.machine,
            "executable_sha256": executable_sha256, "sandbox_profile_sha256": digest(profile.encode()),
            "system_profile_sha256": digest(SYSTEM_PROFILE.read_bytes()) if sys.platform == "darwin" else None,
            "variables": ENV, "stdout_and_stderr_byte_limit": STREAM_LIMIT}
