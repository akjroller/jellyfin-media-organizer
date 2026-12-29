"""Reading qBittorrent's saved torrent list, with made-up torrents."""

from __future__ import annotations

from pathlib import Path

import pytest

from jellyfin_show_organizer.torrents import files_in_use

pytestmark = pytest.mark.local


def encode(value: object) -> bytes:
    if isinstance(value, dict):
        items = b"".join(encode(k) + encode(v) for k, v in value.items())
        return b"d" + items + b"e"
    if isinstance(value, list):
        return b"l" + b"".join(encode(item) for item in value) + b"e"
    if isinstance(value, int):
        return b"i%de" % value
    data = str(value).encode()
    return b"%d:%s" % (len(data), data)


class Client:
    def __init__(self, base: Path) -> None:
        self.folder = base / "qBittorrent"
        self.backup = self.folder / "BT_backup"
        self.backup.mkdir(parents=True)
        self.save = base / "media"

    def add(self, key: str, resume: object, info: object = None) -> None:
        (self.backup / f"{key}.fastresume").write_bytes(encode(resume))
        if info is not None:
            (self.backup / f"{key}.torrent").write_bytes(encode({"info": info}))

    def found(self) -> tuple[set[str], int]:
        result = files_in_use([self.folder])
        names = {p.relative_to(self.save).as_posix() for p in result.paths}
        return names, result.unreadable


@pytest.fixture
def client(tmp_path: Path) -> Client:
    return Client(tmp_path)


def test_lists_single_multi_and_renamed_torrents(client: Client) -> None:
    where = {"qBt-savePath": client.save, "paused": 1}
    client.add("a", where, {"length": 5, "name": "One é.mkv"})
    client.add(
        "b",
        {"save_path": client.save},
        {"files": [{"length": 1, "path": ["Subs", "x.srt"]}], "name": "Pack"},
    )
    client.add("c", {**where, "mapped_files": ["New/name.mkv"]}, {"name": "Old"})
    client.add(
        "d",
        where,
        {"file tree": {"v2.mkv": {"": {"length": 1}}}, "name": "v2.mkv"},
    )
    client.add(
        "e",
        where,
        {"file tree": {"S1": {"e1.mkv": {"": {"length": 1}}}}, "name": "V2 Pack"},
    )
    assert client.found() == (
        {
            "One é.mkv",
            "Pack/Subs/x.srt",
            "New/name.mkv",
            "v2.mkv",
            "V2 Pack/S1/e1.mkv",
        },
        0,
    )


@pytest.mark.parametrize(
    "data", [b"", b"nonsense", b"d3:abc", b"d9:save_path99:xe", b"l" * 200, b"i1e"]
)
def test_damaged_lists_are_counted_not_fatal(client: Client, data: bytes) -> None:
    (client.backup / "x.fastresume").write_bytes(data)
    assert client.found() == (set(), 1)


def test_missing_torrent_file_and_database_are_counted(client: Client) -> None:
    (client.folder / "torrents.db").write_bytes(b"")
    assert client.found() == (set(), 1)
    client.add("a", {"save_path": client.save})
    assert client.found() == (set(), 1)


def test_no_client_means_nothing_in_use(tmp_path: Path) -> None:
    result = files_in_use([tmp_path / "absent"])
    assert (result.paths, result.unreadable) == (frozenset(), 0)
