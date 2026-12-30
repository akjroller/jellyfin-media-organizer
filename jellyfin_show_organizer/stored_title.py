"""Read the title stored inside a Matroska video, without any other tool.

Some releases name every file after the season and give the episode only in the
title inside the file. Only a few small header blocks are read.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import BinaryIO

_EBML = 0x1A45DFA3
_SEGMENT = 0x18538067
_SEEK_HEAD = 0x114D9B74
_SEEK = 0x4DBB
_SEEK_ID = 0x53AB
_SEEK_POSITION = 0x53AC
_INFO = 0x1549A966
_TITLE = 0x7BA9
_CLUSTER = 0x1F43B675
_MAX_BLOCK = 1024 * 1024
_MAX_BLOCKS = 32
_EXTENSIONS = frozenset({".mkv", ".webm"})


def _number(stream: BinaryIO, longest: int, *, keep_marker: bool) -> int | None:
    first = stream.read(1)
    if not first or not first[0]:
        return None
    length = 9 - first[0].bit_length()
    rest = stream.read(length - 1)
    if length > longest or len(rest) != length - 1:
        return None
    head = first[0] if keep_marker else first[0] & ((1 << (8 - length)) - 1)
    return int.from_bytes(bytes([head]) + rest, "big")


def _header(stream: BinaryIO) -> tuple[int, int] | None:
    """The ID and size of the block that starts here."""

    block = _number(stream, 4, keep_marker=True)
    size = _number(stream, 8, keep_marker=False) if block is not None else None
    return None if block is None or size is None else (block, size)


def _children(stream: BinaryIO, size: int) -> list[tuple[int, bytes]]:
    if size > _MAX_BLOCK:
        return []
    end = stream.tell() + size
    found: list[tuple[int, bytes]] = []
    while stream.tell() < end and (header := _header(stream)) is not None:
        block, length = header
        if length > end - stream.tell():
            break
        found.append((block, stream.read(length)))
    return found


def _info_position(stream: BinaryIO, size: int) -> int | None:
    for block, data in _children(stream, size):
        if block != _SEEK:
            continue
        entry = dict(_children(BytesIO(data), len(data)))
        if int.from_bytes(entry.get(_SEEK_ID, b""), "big") == _INFO:
            return int.from_bytes(entry.get(_SEEK_POSITION, b""), "big")
    return None


def _read(stream: BinaryIO) -> str | None:
    header = _header(stream)
    if header is None or header[0] != _EBML:
        return None
    stream.seek(header[1], 1)
    header = _header(stream)
    if header is None or header[0] != _SEGMENT:
        return None
    start = stream.tell()
    info: int | None = None
    for _ in range(_MAX_BLOCKS):
        header = _header(stream)
        if header is None:
            return None
        block, size = header
        after = stream.tell() + size
        if block == _INFO:
            title = dict(_children(stream, size)).get(_TITLE, b"")
            text = title.rstrip(b"\0").decode("utf-8", "replace").strip()
            return text or None
        if block == _SEEK_HEAD:
            info = _info_position(stream, size)
        if block == _CLUSTER:
            if info is None or start + info <= stream.tell():
                return None
            after = start + info
        stream.seek(after)
    return None


def stored_title(path: Path) -> str | None:
    """The title inside ``path``, or None when there is none or it can't be read."""

    if path.suffix.casefold() not in _EXTENSIONS:
        return None
    try:
        with path.open("rb") as stream:
            return _read(stream)
    except (OSError, OverflowError, ValueError):
        return None
