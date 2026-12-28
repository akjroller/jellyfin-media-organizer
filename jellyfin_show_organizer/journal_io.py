"""Byte-level reading and appending shared by the line-oriented journals.

Every record is one JSON object followed by a single newline and is synced
before JMO continues.  Bytes after the last newline are a record whose write was
cut off: a move it would have started never ran, and a move it would have
completed is proven again from the start record and the files.
"""

from __future__ import annotations

import os
from pathlib import Path


def read_journal_lines(path: Path) -> tuple[list[str], int]:
    """Return the complete records and how many bytes of the file they fill.

    Only ``\\n`` separates records.  ``str.splitlines`` would also split at
    characters such as U+2028, which JSON leaves unescaped inside filenames.
    """

    payload = path.read_bytes()
    complete, newline, _cut_off = payload.rpartition(b"\n")
    if not newline:
        return [], 0
    return complete.decode("utf-8").split("\n"), len(complete) + 1


def append_journal_line(path: Path, payload: bytes, valid_size: int) -> int:
    """Durably append one record after ``valid_size`` bytes; return the new size.

    A cut-off record left by an earlier failure is removed first, so it can
    never run into the new one.  ``valid_size`` 0 creates the journal.
    """

    if valid_size == 0:
        with path.open("xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        return len(payload)
    with path.open("r+b") as handle:
        if os.fstat(handle.fileno()).st_size < valid_size:
            raise OSError("journal is shorter than its recorded entries")
        handle.truncate(valid_size)
        handle.seek(valid_size)
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    return valid_size + len(payload)
