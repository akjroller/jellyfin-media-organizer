"""A season named by a folder or filename decides where a bare number belongs."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from jellyfin_show_organizer.filename_parser import parse_video_path
from jellyfin_show_organizer.models import TerminalStatus
from jellyfin_show_organizer.planner import (
    PlanningConfig,
    PlanningOutcome,
    execute_plan,
)

pytestmark = pytest.mark.local

SHOW = "Harbor Lights"
FOLDER = "Harbor Lights (2020)"


def _plan(
    tmp_path: Path, files: list[str], season_lengths: tuple[int, ...] = (12, 24)
) -> PlanningOutcome:
    episodes = [
        {
            "id": season * 1000 + number,
            "season": season,
            "number": number,
            "name": f"Chapter {season}-{number}",
            "airdate": f"20{19 + season}-01-01",
            "type": "regular",
        }
        for season, length in enumerate(season_lengths, 1)
        for number in range(1, length + 1)
    ]

    def getter(url: str, params: Mapping[str, str] | None = None) -> object:
        del params
        if "search/shows" in url:
            return [{"show": {"id": 7, "name": SHOW, "premiered": "2020-01-01"}}]
        return episodes if url.endswith("/episodes") else []

    shows = tmp_path / "Shows"
    for index, relative in enumerate(files):
        path = shows / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"fixture {index}".encode())
    organized = tmp_path / "Organized"
    organized.mkdir()
    return execute_plan(
        PlanningConfig(
            shows_root=shows,
            destination_root=organized,
            output_dir=tmp_path / "audit",
            cache_dir=tmp_path / "cache",
        ),
        getter,
    )


def _numbers(outcome: PlanningOutcome) -> dict[str, tuple[tuple[int, int | None], ...]]:
    return {
        record.source.relative_path: tuple(
            (episode.season, episode.number) for episode in record.provider_episodes
        )
        for record in outcome.plan.records
        if record.status is TerminalStatus.MATCHED
    }


@pytest.mark.parametrize(
    "relative_path",
    [
        f"{SHOW}/Season 2/Episode 05.mkv",
        f"{SHOW}/Season 02/{SHOW} - 05.mkv",
        f"{SHOW}/S02/{SHOW} 05.mkv",
        f"{SHOW}/Season 2/{SHOW} (05).mkv",
        f"{SHOW} Season 2/Episode 05.mkv",
        f"{SHOW} S02 1080p/{SHOW} - 05.mkv",
        f"{SHOW}/{SHOW} S2 - 05.mkv",
        f"{SHOW}/{SHOW} Season 2 Episode 05.mkv",
        # The filename is closer to the episode than the folder around it.
        f"{SHOW}/Season 1/{SHOW} S2 - 05.mkv",
    ],
)
def test_a_named_season_is_never_planned_as_season_one(
    tmp_path: Path, relative_path: str
) -> None:
    outcome = _plan(tmp_path, [relative_path])

    assert _numbers(outcome) == {relative_path: ((2, 5),)}
    (record,) = outcome.plan.records
    assert record.destination is not None
    assert record.destination.startswith(f"{FOLDER}/Season 02/{FOLDER} S02E05")


def test_whole_season_folders_keep_their_own_numbers(tmp_path: Path) -> None:
    files = {
        f"{SHOW}/Season {season}/Episode {number:02d}.mkv": ((season, number),)
        for season, length in ((1, 12), (2, 24))
        for number in range(1, length + 1)
    }

    assert _numbers(_plan(tmp_path, list(files))) == files


def test_absolute_numbers_filed_in_season_folders_still_match(tmp_path: Path) -> None:
    files = {
        f"{SHOW}/Season 1/{SHOW} - {number:03d}.mkv": ((1, number),)
        for number in range(1, 13)
    } | {
        f"{SHOW}/Season 2/{SHOW} - {number:03d}.mkv": ((2, number - 12),)
        for number in range(13, 37)
    }

    assert _numbers(_plan(tmp_path, list(files))) == files


def test_a_number_that_fits_both_readings_is_not_guessed(tmp_path: Path) -> None:
    # Absolute 13 is S02E01, but season 2 also has its own episode 13.
    outcome = _plan(tmp_path, [f"{SHOW}/Season 2/{SHOW} - 13.mkv"])

    assert _numbers(outcome) == {}
    assert not outcome.preflight.ready


def test_season_folders_counted_differently_are_not_guessed(tmp_path: Path) -> None:
    files = [f"{SHOW}/Season 2/{SHOW} - 01.mkv", f"{SHOW}/Season 3/{SHOW} - 24.mkv"]

    outcome = _plan(tmp_path, files, season_lengths=(12, 10, 10))

    assert _numbers(outcome) == {}


def test_an_extra_file_in_a_season_folder_does_not_hide_the_rest(
    tmp_path: Path,
) -> None:
    good = f"{SHOW}/Season 2/Episode 01.mkv"
    missing = f"{SHOW}/Season 2/Episode 99.mkv"

    assert _numbers(_plan(tmp_path, [good, missing])) == {good: ((2, 1),)}


@pytest.mark.parametrize(
    ("relative_path", "absolute"),
    [
        (f"{SHOW}/{SHOW} - 30.mkv", 30),
        (f"{SHOW} S01-S03/{SHOW} - 30.mkv", 30),
        (f"Another Show Season 2/{SHOW} - 30.mkv", 30),
        (f"Season 1/{SHOW}/Season 2/{SHOW} - 30.mkv", 30),
    ],
)
def test_unclear_folders_leave_absolute_numbers_alone(
    relative_path: str, absolute: int
) -> None:
    parse = parse_video_path(relative_path)

    assert parse.season is None
    assert parse.episodes == ()
    assert parse.absolute_episode == absolute


def test_season_zero_folder_is_not_absolute_evidence() -> None:
    parse = parse_video_path(f"{SHOW}/Season 00/{SHOW} - 03.mkv")

    assert (parse.season, parse.episodes, parse.absolute_episode) == (0, (3,), None)


@pytest.mark.parametrize(
    ("name", "episodes", "title"),
    [
        ("1x01-03", (1, 2, 3), None),
        ("1x01-1x03", (1, 2, 3), None),
        ("1x01 - 1x02 - Arrival", (1, 2), "Arrival"),
        ("1x01 - 02", (1, 2), None),
        ("1x05 - 24 Hours", (5,), "24 Hours"),
        ("1x05-720p", (5,), None),
        ("1x05 - 10", (5,), "10"),
        ("S01E05 - 10", (5,), "10"),
        ("S01E05.-.10", (5,), "10"),
        ("S01E05 - 06", (5, 6), None),
        ("S01E09 - 10", (9, 10), None),
        ("S01E05-10", (5, 6, 7, 8, 9, 10), None),
        ("S01E05 - E10", (5, 6, 7, 8, 9, 10), None),
    ],
)
def test_multi_episode_ranges_and_numeric_titles(
    name: str, episodes: tuple[int, ...], title: str | None
) -> None:
    parse = parse_video_path(f"{SHOW}/{SHOW} {name}.mkv")

    assert parse.season == 1
    assert parse.episodes == episodes
    assert parse.title_hint == title
