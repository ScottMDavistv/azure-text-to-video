"""Common fail-closed console containment for dedicated workers."""
import contextlib
import io
import logging
import os
import sys
import warnings


class _Discard(io.TextIOBase):
    def writable(self):
        return True

    def write(self, text):
        return len(text)


class ContainmentUnavailable(RuntimeError):
    """Output could not be fully redirected; nothing may run."""


@contextlib.contextmanager
def _quiet():
    """Nothing reaches stdout or stderr while dependencies run: Python-level writes,
    logging (including the Azure SDK's credential diagnostics), warnings, and raw writes
    to file descriptors 1 and 2 by native code or child processes all go to a sink.
    Fails closed: if the sink cannot be opened or either descriptor cannot be redirected,
    everything done so far is undone and ContainmentUnavailable is raised before the
    caller's block runs. The caller prints its one fixed line through a separate receipt
    descriptor, so a failed restoration cannot hide that line."""
    saved_streams = (sys.stdout, sys.stderr)
    saved_disable = logging.root.manager.disable
    saved_fds = []
    for stream in saved_streams:
        with contextlib.suppress(Exception):
            stream.flush()
    devnull = None

    def restore():
        for fd, copy in reversed(saved_fds):
            with contextlib.suppress(OSError):
                os.dup2(copy, fd)
            with contextlib.suppress(OSError):
                os.close(copy)
        saved_fds.clear()
        if devnull is not None:
            with contextlib.suppress(OSError):
                os.close(devnull)

    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        for fd in (1, 2):
            copy = os.dup(fd)
            saved_fds.append((fd, copy))
            os.dup2(devnull, fd)
    except OSError:
        restore()
        raise ContainmentUnavailable('output containment unavailable') from None
    sys.stdout = sys.stderr = _Discard()
    logging.disable(logging.CRITICAL)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            yield
    finally:
        logging.disable(saved_disable)
        sys.stdout, sys.stderr = saved_streams
        restore()


def _receipt_fd():
    """A private duplicate of the original stdout, taken before containment, for the one
    fixed result line. None if it cannot be made (then nothing may run)."""
    try:
        with contextlib.suppress(Exception):
            sys.stdout.flush()
        return os.dup(sys.stdout.fileno())
    except (OSError, AttributeError, ValueError, io.UnsupportedOperation):
        return None


def _emit(line, receipt):
    """Write the one result line: through the receipt descriptor when there is one (so it
    survives a failed restoration), else through sys.stdout."""
    if receipt is not None:
        try:
            os.write(receipt, (line + '\n').encode('utf-8'))
            return
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                os.close(receipt)
    print(line)
