"""Find the files qBittorrent still shares, so they can stay where they are.

Moving a file away from a torrent client breaks the torrent. qBittorrent keeps
one ``.fastresume`` and one ``.torrent`` file per torrent. They are only read.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

IN_TORRENT = "qBittorrent still uses it for a torrent"

_MAX_STATE_FILE = 64 * 1024 * 1024
_MAX_DEPTH = 64


@dataclass(frozen=True, slots=True)
class TorrentFiles:
    """Absolute paths in use, and how many torrents could not be read."""

    paths: frozenset[Path] = frozenset()
    unreadable: int = 0


def qbittorrent_folders(environ: Mapping[str, str] | None = None) -> list[Path]:
    """Where qBittorrent keeps its torrent list for this user."""

    env = os.environ if environ is None else environ
    if sys.platform == "win32":
        base = env.get("LOCALAPPDATA")
        return [Path(base) / "qBittorrent"] if base else []
    home = Path(env["HOME"]) if env.get("HOME") else None
    if home is None:
        return []
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support" / "qBittorrent"]
    data = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
    flatpak = home / ".var/app/org.qbittorrent.qBittorrent/data"
    return [data / "qBittorrent", flatpak / "qBittorrent"]


def files_in_use(folders: list[Path] | None = None) -> TorrentFiles:
    """Every file that belongs to a torrent in qBittorrent, paused or not."""

    paths: set[Path] = set()
    unreadable = 0
    for folder in qbittorrent_folders() if folders is None else folders:
        try:
            resumes = sorted((folder / "BT_backup").glob("*.fastresume"))
            database = (folder / "torrents.db").is_file()
        except OSError:
            unreadable += 1
            continue
        if database and not resumes:
            unreadable += 1  # The optional SQLite list isn't supported.
        for resume in resumes:
            try:
                paths.update(_torrent_paths(resume))
            except (OSError, ValueError):
                unreadable += 1
    return TorrentFiles(frozenset(paths), unreadable)


def _torrent_paths(resume: Path) -> set[Path]:
    state = _read(resume)
    roots = [
        Path(text)
        for key in (b"qBt-savePath", b"save_path", b"qBt-downloadPath")
        if (text := _text(state.get(key)))
    ]
    roots = [root for root in roots if root.is_absolute()]
    mapped = state.get(b"mapped_files")
    names = [_text(name) for name in mapped] if isinstance(mapped, list) else []
    if not names or not all(names):
        info = state.get(b"info")
        if not isinstance(info, dict):
            info = _read(resume.with_suffix(".torrent")).get(b"info")
        if not isinstance(info, dict):
            raise ValueError("no file list")
        names.extend(_info_names(info))
    if not roots or not any(names):
        raise ValueError("no save path or file list")
    return {root / name for root in roots for name in names if name}


def _info_names(info: dict[bytes, object]) -> Iterator[str]:
    name = _text(info.get(b"name.utf-8")) or _text(info.get(b"name"))
    if not name:
        return
    files = info.get(b"files")
    tree = info.get(b"file tree")
    if isinstance(files, list):
        for item in files:
            if isinstance(item, dict):
                parts = item.get(b"path.utf-8") or item.get(b"path")
                if isinstance(parts, list):
                    yield "/".join([name, *(_text(part) for part in parts)])
    elif isinstance(tree, dict) and b"length" not in info:
        found = list(_tree_names(tree))
        single = found == [name]
        yield from found if single else (f"{name}/{path}" for path in found)
    else:
        yield name


def _tree_names(tree: dict[bytes, object], prefix: str = "") -> Iterator[str]:
    for key, value in tree.items():
        if key == b"":
            yield prefix.rstrip("/")
        elif isinstance(value, dict):
            yield from _tree_names(value, f"{prefix}{_text(key)}/")


def _text(value: object) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else ""


def _read(path: Path) -> dict[bytes, object]:
    if path.stat().st_size > _MAX_STATE_FILE:
        raise ValueError("file is too large")
    value, _ = _decode(path.read_bytes(), 0, 0)
    if not isinstance(value, dict):
        raise ValueError("not a torrent file")
    return value


def _decode(data: bytes, at: int, depth: int) -> tuple[object, int]:
    """Read one bencoded value; returns it and the position after it."""

    if depth > _MAX_DEPTH:
        raise ValueError("nested too deeply")
    kind = data[at : at + 1]
    if kind == b"i":
        end = data.index(b"e", at)
        return int(data[at + 1 : end]), end + 1
    if kind == b"l":
        items: list[object] = []
        at += 1
        while data[at : at + 1] != b"e":
            item, at = _decode(data, at, depth + 1)
            items.append(item)
        return items, at + 1
    if kind == b"d":
        table: dict[bytes, object] = {}
        at += 1
        while data[at : at + 1] != b"e":
            key, at = _decode(data, at, depth + 1)
            if not isinstance(key, bytes):
                raise ValueError("bad key")
            table[key], at = _decode(data, at, depth + 1)
        return table, at + 1
    if not kind.isdigit():
        raise ValueError("not bencoded")
    colon = data.index(b":", at, at + 20)
    start = colon + 1
    end = start + int(data[at:colon])
    if end > len(data):
        raise ValueError("cut off")
    return data[start:end], end
