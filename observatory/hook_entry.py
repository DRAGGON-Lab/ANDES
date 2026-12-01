"""Run as an isolated interpreter script and always emit the passive JSON result."""
import os
from pathlib import Path
import signal
import sys


class Deadline(BaseException):
    pass


def timed_out(*_):
    raise Deadline


def main():
    signal.signal(signal.SIGALRM, timed_out)
    signal.setitimer(signal.ITIMER_REAL, 1.5)
    sys.dont_write_bytecode = True
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from observatory.archive import Archive
        from observatory.native import NATIVE_LINE_LIMIT, collect_hook
        from observatory.setup import source_pin

        archive, project, expected = sys.argv[1:]
        if source_pin() == expected:
            data = sys.stdin.buffer.read(NATIVE_LINE_LIMIT + 1)
            collect_hook(Archive(Path(archive)), project, Path(os.getcwd()), data)
    except (Exception, Deadline):
        # Hook failures must never generate context or interrupt the native workflow.
        pass
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    sys.stdout.write("{}\n")


if __name__ == "__main__":
    main()
