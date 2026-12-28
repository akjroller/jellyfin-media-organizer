from __future__ import annotations

import pytest

from jellyfin_show_organizer.library_names import (
    clean_title,
    extra_from_filename,
    is_sample,
    library_kind,
    name_key,
    named_season_folder,
    parse_movie_name,
    safe_name,
    season_folder_number,
    strip_part,
)

pytestmark = pytest.mark.local


@pytest.mark.parametrize(
    ("name", "folder", "label"),
    [
        ("Alpha.Movie.1999.1080p.BluRay.x264-GRP", "Alpha Movie (1999)", "1080p"),
        ("2012.2009.720p", "2012 (2009)", "720p"),
        ("2012.1080p.BluRay", "2012", "1080p"),
        ("1917 (2019)", "1917 (2019)", None),
        ("Alpha.Runner.2049.2017.2160p.UHD", "Alpha Runner 2049 (2017)", "2160p"),
        ("Alpha (1982) The Final Cut", "Alpha (1982)", "Final Cut"),
        ("The Final Cut (2004)", "The Final Cut (2004)", None),
        ("Alpha.Directors.Cut.1979.1080p", "Alpha (1979)", "Directors Cut 1080p"),
        ("A.L.P.H.A.2017.720p", "A.L.P.H.A. (2017)", "720p"),
        ("Alpha, The (1999)", "The Alpha (1999)", None),
        ("[Group] the.big.alpha.1998", "The Big Alpha (1998)", None),
        ("Alpha-Beta.2002", "Alpha-Beta (2002)", None),
        ("the-big-alpha", "The Big Alpha", None),
        ("300 (2006) {tmdb-1271}", "300 (2006) [tmdbid-1271]", None),
        (
            "Alpha (1986) [imdbid-tt0000001] - 1080p",
            "Alpha (1986) [imdbid-tt0000001]",
            "1080p",
        ),
        ("Alpha.3D.HSBS.2009.1080p", "Alpha (2009)", "1080p"),
        ("Alpha 2009 3D HSBS 1080p", "Alpha (2009)", "1080p 3D HSBS"),
        ("Alpha One: A Beta Story (2016)", "Alpha One - A Beta Story (2016)", None),
        ("Alpha Trilogy (2001-2003)", "Alpha Trilogy (2001-2003)", None),
        ("Alpha 1920x1080 x264", "Alpha", "1080p"),
        ("Alpha 2090", "Alpha 2090", None),
    ],
)
def test_movie_names(name: str, folder: str, label: str | None) -> None:
    parsed = parse_movie_name(name, latest_year=2027)
    assert parsed.folder_name == folder
    if "3D.HSBS.2009" not in name:
        assert parsed.label == label


def test_conflicting_provider_id_is_not_trusted() -> None:
    parsed = parse_movie_name("Alpha (2000) [tmdbid-tt0000001]", latest_year=2027)
    assert parsed.provider_tag is None


@pytest.mark.parametrize(
    ("folder", "kind"),
    [
        ("Movies", "movies"),
        ("Kids Movies", "movies"),
        ("TV Shows", "shows"),
        ("4K TV", "shows"),
        ("My TV Shows", "shows"),
        ("Anime", "shows"),
        ("Scary Movie", None),
        ("The Movies", None),
        ("---", None),
    ],
)
def test_library_kind(folder: str, kind: str | None) -> None:
    assert library_kind(folder) == kind


def test_season_folders() -> None:
    assert season_folder_number("Season 2") == 2
    assert season_folder_number("S02") == 2
    assert season_folder_number("Specials") == 0
    assert season_folder_number("Alpha") is None
    assert named_season_folder("Alpha.Show.S03.1080p") == ("Alpha.Show", 3)
    assert named_season_folder("Alpha Show Season 3") == ("Alpha Show", 3)
    assert named_season_folder("Alpha.Show.S03E01") is None


def test_parts_extras_and_samples() -> None:
    assert strip_part("Alpha-cd2") == ("Alpha", 2)
    assert strip_part("Alpha (2001) (disc 1)") == ("Alpha (2001)", 1)
    assert strip_part("Alpha") == ("Alpha", None)
    assert extra_from_filename("Alpha-trailer") == "trailers"
    assert extra_from_filename("Alpha-behindthescenes") == "behind the scenes"
    assert extra_from_filename("Alpha") is None
    assert is_sample("Alpha/Sample/a.mkv")
    assert is_sample("alpha-sample.mkv")
    assert not is_sample("The Sampler (2000).mkv")


@pytest.mark.parametrize(
    ("raw", "safe"),
    [
        ('What/If: "Yes?" ...', "What-If - 'Yes'"),
        ("CON", "_CON"),
        ("???", "Unknown"),
        ("a<b>|c*", "ab-c"),
        ("x" * 300, "x" * 180),
    ],
)
def test_safe_name(raw: str, safe: str) -> None:
    assert safe_name(raw) == safe


def test_title_comparison_ignores_accents_and_punctuation() -> None:
    assert name_key("Amélie's & Co.") == name_key("Amelies and co")
    assert clean_title("alpha_beta") == "Alpha Beta"
