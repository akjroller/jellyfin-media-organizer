"""Synthetic examples of the coordinates available before provider matching."""

import pytest

from jellyfin_show_organizer.filename_parser import parse_video_path
from jellyfin_show_organizer.models import ParseResult

pytestmark = pytest.mark.local


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        pytest.param(
            "Mint.Lake.S01E02.1080p.mkv",
            ParseResult(series_hint="Mint Lake", season=1, episodes=(2,)),
            id="aired-dotted",
        ),
        pytest.param(
            "Mint Lake - 1x03 - Title.mp4",
            ParseResult(
                series_hint="Mint Lake", season=1, episodes=(3,), title_hint="Title"
            ),
            id="aired-cross",
        ),
        pytest.param(
            "Mint Lake S01E01E02.mkv",
            ParseResult(series_hint="Mint Lake", season=1, episodes=(1, 2)),
            id="aired-multi",
        ),
        pytest.param(
            "Mint Lake - 123.mkv",
            ParseResult(series_hint="Mint Lake", absolute_episode=123),
            id="absolute",
        ),
        pytest.param(
            "Mint Lake S00E07.mkv",
            ParseResult(series_hint="Mint Lake", season=0, episodes=(7,)),
            id="aired-season-zero",
        ),
        pytest.param(
            "Mint Lake OVA 02.mkv",
            ParseResult(series_hint="Mint Lake", special_kind="ova", special_episode=2),
            id="special",
        ),
        pytest.param(
            "Mint Lake 2024-02-29.mkv",
            ParseResult(series_hint="Mint Lake", episode_date="2024-02-29"),
            id="date-leap-day",
        ),
        pytest.param(
            "[Oak] Mint.Lake.S02E03.1080p.WEB-DL.x265-Grove.mkv",
            ParseResult(series_hint="Mint Lake", season=2, episodes=(3,)),
            id="aired-release-tags",
        ),
    ],
)
def test_filename_coordinates(filename: str, expected: ParseResult) -> None:
    assert parse_video_path(filename) == expected


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("D:\\Shows\\", id="windows-drive"),
        pytest.param("\\\\studio\\library\\Shows\\", id="unc"),
        pytest.param("/media/Shows/", id="posix"),
        pytest.param("Shows/春の棚/", id="unicode-directory"),
        pytest.param("Shows/" + "archive/" * 36, id="long-path"),
        pytest.param("D:\\library/Shows\\", id="mixed-separators"),
    ],
)
def test_path_prefix_preserves_parse_result(prefix: str) -> None:
    """Exercise lexical parsing without opening a host-specific path."""
    relative = "Café 星/Season 02/S02E03.mkv"
    if prefix.endswith("\\"):
        relative = relative.replace("/", "\\")
    expected = ParseResult(series_hint="Café 星", season=2, episodes=(3,))
    assert parse_video_path(prefix + relative) == expected, (
        "The path prefix or separator changed the Unicode title or episode coordinates"
    )
