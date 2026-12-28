"""Shows with more than 999 episodes keep their full episode number."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from jellyfin_show_organizer.filename_parser import parse_video_path
from jellyfin_show_organizer.models import TerminalStatus
from jellyfin_show_organizer.planner import PlanningConfig, execute_plan

pytestmark = pytest.mark.local

SHOW = "Harbor Lights"


@pytest.mark.parametrize(
    ("name", "season", "episodes"),
    [
        ("S01E1015", 1, (1015,)),
        ("S01E1015E1016", 1, (1015, 1016)),
        ("S01E1015-E1017", 1, (1015, 1016, 1017)),
        ("S01E1015-1016", 1, (1015, 1016)),
        ("S01E1015 - 1016", 1, (1015, 1016)),
        ("1x1015", 1, (1015,)),
        ("1x1015-1016", 1, (1015, 1016)),
        ("[Season 1][Episode 1015]", 1, (1015,)),
        # Not an episode range, a video resolution, a year, or a month and day.
        ("S01E05-1080", 1, (5,)),
        ("S01E05-2019", 1, (5,)),
        ("S01E1015 - 1999", 1, (1015,)),
        ("2x1080p", None, ()),
        ("1920x1080", None, ()),
        ("S2024E0131", None, ()),
    ],
)
def test_season_coordinates(
    name: str, season: int | None, episodes: tuple[int, ...]
) -> None:
    parsed = parse_video_path(f"{SHOW}/{SHOW} {name}.mkv")

    assert (parsed.season, parsed.episodes) == (season, episodes)
    assert parsed.absolute_episode is None


@pytest.mark.parametrize(
    ("name", "absolute"),
    [
        (f"{SHOW} - 1015", 1015),
        (f"{SHOW} - 1015v2 [1080p]", 1015),
        (f"{SHOW} - 0045", 45),
        (f"{SHOW} 1015", 1015),
        (f"{SHOW} (1015)", 1015),
        ("Episode 1015", 1015),
        (f"{SHOW} S21E124 (1015)", 1015),
        # A bare year or resolution is never an episode number.
        (f"{SHOW} - 2019", None),
        (f"{SHOW} (2019)", None),
        (f"{SHOW} 2019", None),
        (f"{SHOW} 1080", None),
        (f"{SHOW} S01E05 (2019)", None),
        (f"{SHOW} S01E05 [1080]", None),
    ],
)
def test_absolute_numbers(name: str, absolute: int | None) -> None:
    assert parse_video_path(f"{SHOW}/{name}.mkv").absolute_episode == absolute


def test_a_year_before_the_episode_is_still_skipped() -> None:
    parsed = parse_video_path(f"{SHOW}/{SHOW} - 2019 - 05.mkv")

    assert parsed.absolute_episode == 5


def test_absolute_ranges_keep_all_four_digits() -> None:
    parsed = parse_video_path(f"{SHOW}/Episode 1015-1016.mkv")

    assert parsed.absolute_episodes == (1015, 1016)


def _plan(tmp_path: Path, relative: str, season_lengths: tuple[int, ...]):
    episodes = [
        {
            "id": season * 10_000 + number,
            "season": season,
            "number": number,
            "name": f"Chapter {season}-{number}",
            "airdate": f"20{season:02d}-01-01",
            "type": "regular",
        }
        for season, length in enumerate(season_lengths, 1)
        for number in range(1, length + 1)
    ]

    def getter(url: str, params: Mapping[str, str] | None = None) -> object:
        del params
        if "search/shows" in url:
            return [{"show": {"id": 7, "name": SHOW, "premiered": "2001-01-01"}}]
        return episodes if url.endswith("/episodes") else []

    source = tmp_path / "Shows" / relative
    source.parent.mkdir(parents=True)
    source.write_bytes(b"fixture")
    (tmp_path / "Organized").mkdir()
    return execute_plan(
        PlanningConfig(
            shows_root=tmp_path / "Shows",
            destination_root=tmp_path / "Organized",
            output_dir=tmp_path / "audit",
            cache_dir=tmp_path / "cache",
        ),
        getter,
    )


@pytest.mark.parametrize(
    ("name", "season_lengths", "expected"),
    [
        ("S01E1015", (1100,), (1, 1015)),
        ("- 1015", (500, 500, 100), (3, 15)),
    ],
)
def test_long_running_show_is_planned(
    tmp_path: Path, name: str, season_lengths: tuple[int, ...], expected: tuple
) -> None:
    outcome = _plan(tmp_path, f"{SHOW}/{SHOW} {name}.mkv", season_lengths)

    (record,) = outcome.plan.records
    assert record.status is TerminalStatus.MATCHED
    assert [(e.season, e.number) for e in record.provider_episodes] == [expected]
    assert outcome.preflight.ready
    assert record.destination is not None
    # The organized name reads back as the same episode.
    organized = parse_video_path(record.destination)
    assert (organized.season, organized.episodes) == (expected[0], (expected[1],))
