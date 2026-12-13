"""Stage complete file contents on the target filesystem before publication."""

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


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
