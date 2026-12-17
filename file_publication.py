"""Stage complete file contents on the target filesystem before publication."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import tempfile
import time
from typing import TypeVar

_T = TypeVar("_T")


MISSING_RETRY_SECONDS = 0.01


class ReadBusy(OSError):
    """The OS still reports a temporary sharing conflict after retries."""


def read_with_retry(read: Callable[[], _T]) -> _T:
    """Retry transient file locks without masking missing files or permission errors."""
    # Missing-file and busy retries are counted separately: a rename race followed by a
    # sharing conflict still gets the full busy budget, and vice versa.
    missing = busy = 0
    while True:
        try:
            return read()
        except FileNotFoundError:
            # A writer that unlinks and re-creates the file leaves a short gap. An immediate
            # retry lands in the same gap, so wait briefly once before reporting it missing.
            if missing:
                raise
            missing += 1
            time.sleep(MISSING_RETRY_SECONDS)
        except OSError as exc:
            # EINTR is not listed: since PEP 475 Python retries interrupted calls itself.
            if getattr(exc, "winerror", 0) not in (32, 33) and exc.errno not in (errno.EBUSY, errno.EAGAIN):
                raise
            if busy == 2:
                raise ReadBusy("文件暂时被占用，请稍后重试") from exc
            busy += 1
            time.sleep(0.04 * busy)


def read_bytes(path: Path) -> bytes:
    return read_with_retry(path.read_bytes)


@contextmanager
def staged_bytes(directory: Path, content: bytes, *, prefix: str, suffix: str = "") -> Iterator[Path]:
    """Close and sync the temporary file before validation or exclusive linking."""
    stream = tempfile.NamedTemporaryFile(dir=directory, prefix=prefix, suffix=suffix, delete=False)
    path = Path(stream.name)
    try:
        with stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        yield path
    finally:
        path.unlink(missing_ok=True)
