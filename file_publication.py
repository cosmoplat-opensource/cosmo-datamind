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


class ReadBusy(OSError):
    """The OS still reports a temporary sharing conflict after retries."""


def read_with_retry(read: Callable[[], _T]) -> _T:
    """Retry transient file locks without masking missing files or permission errors."""
    attempt = 0
    while True:
        try:
            return read()
        except OSError as exc:
            if isinstance(exc, FileNotFoundError):
                # Retry a transient rename once without a separate file status lookup.
                if attempt:
                    raise
                attempt += 1
                continue
            if getattr(exc, "winerror", 0) not in (32, 33) and exc.errno not in (
                errno.EBUSY, errno.EAGAIN, errno.EINTR
            ):
                raise
            if attempt == 2:
                raise ReadBusy("文件暂时被占用，请稍后重试") from exc
            attempt += 1
            time.sleep(0.04 * attempt)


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
