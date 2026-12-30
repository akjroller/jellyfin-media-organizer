"""End-to-end checks of ``jmo organize`` and ``jmo undo`` on made-up libraries."""

from __future__ import annotations

import json
import os
import unicodedata
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from jellyfin_show_organizer import (
    apply_execution,
    organize_cli,
    organize_plan,
    organize_run,
)
from jellyfin_show_organizer.entrypoint import main
from jellyfin_show_organizer.organize_cli import organize, run_simple_start, run_undo
from jellyfin_show_organizer.organize_plan import OrganizeError
from jellyfin_show_organizer.torrents import TorrentFiles

pytestmark = pytest.mark.local

CATALOG: dict[str, tuple[int, str, list[tuple[int, int, str]]]] = {
    "Alpha Show": (
        1,
        "2015-01-01",
        [(1, 1, "Pilot"), (1, 2, "Second"), (2, 1, "Return"), (2, 2, "What: Now?")],
    ),
}


def fake_getter(url: str, params: Mapping[str, str] | None = None) -> object:
    if "search" in url:
        query = (params or {})["q"].casefold()
        return [
            {"score": 1.0, "show": {"id": show_id, "name": name, "premiered": day}}
            for name, (show_id, day, _) in CATALOG.items()
            if name.casefold() in query
        ]
    for show_id, _, episodes in CATALOG.values():
        if f"/{show_id}/episodes" in url:
            return [
                {
                    "id": show_id * 1000 + index,
                    "season": season,
                    "number": number,
                    "name": title,
                    "airdate": f"2015-01-{index + 1:02d}",
                    "type": "regular",
                }
                for index, (season, number, title) in enumerate(episodes)
            ]
    return []


class Library:
    """A throwaway media folder plus the state folder kept beside it."""

    def __init__(self, base: Path, name: str = "Media") -> None:
        self.root = base / name
        self.root.mkdir()
        self.state = base / "state"
        self._size = 0

    def add(self, *paths: str, size: int | None = None) -> Library:
        for path in paths:
            self._size += 1
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x" * (self._size if size is None else size))
        return self

    def files(self, root: Path | None = None) -> set[str]:
        base = root or self.root
        return {p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()}

    def organize(self, **options: object) -> int:
        settings: dict[str, object] = {
            "assume_yes": True,
            "state_dir": self.state,
            "getter": fake_getter,
        }
        settings.update(options)
        return organize(str(self.root), **settings)  # type: ignore[arg-type]

    def undo(self) -> int:
        return run_undo(assume_yes=True, state_dir=self.state)


@pytest.fixture(autouse=True)
def no_real_torrents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(organize_cli, "files_in_use", TorrentFiles)


@pytest.fixture
def library(tmp_path: Path) -> Library:
    return Library(tmp_path)


def test_mixed_folder_becomes_movies_and_shows(library: Library) -> None:
    library.add(
        "Beta.Movie.1999.1080p.BluRay.x264-GRP/beta.movie.1999.1080p.mkv",
        "Beta.Movie.1999.1080p.BluRay.x264-GRP/beta.movie.1999.1080p.English.srt",
        "Alpha Show/Season 1/Alpha.Show.S01E01.720p.mkv",
        "Alpha Show/Season 1/Alpha.Show.S01E01.720p.en.forced.srt",
        "Alpha Show/Season 1/02 - Second.mkv",
        "Alpha Show/tvshow.nfo",
        "Alpha.Show.S02E02.720p-GRP/as.s02e02.mkv",
    )
    before = library.files()

    assert library.organize() == 0
    assert library.files() == {
        "Movies/Beta Movie (1999)/Beta Movie (1999).mkv",
        "Movies/Beta Movie (1999)/Beta Movie (1999).en.srt",
        "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015) S01E01 - Pilot.mkv",
        "Shows/Alpha Show (2015)/Season 01/"
        "Alpha Show (2015) S01E01 - Pilot.en.forced.srt",
        "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015) S01E02 - Second.mkv",
        "Shows/Alpha Show (2015)/Season 02/Alpha Show (2015) S02E02 - What - Now.mkv",
        "Shows/Alpha Show (2015)/tvshow.nfo",
    }
    # The emptied release folders are gone, and undo brings everything back.
    assert {p.name for p in library.root.iterdir()} == {"Movies", "Shows"}
    assert library.undo() == 0
    assert library.files() == before
    assert not (library.root / "Movies").exists()


def test_second_run_changes_nothing(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    library.add(
        "Beta Movie 1999 1080p.mkv",
        "Beta Movie 1999 2160p.mkv",
        "Beta Movie 1999 Unrated.mkv",
        "Gamma Movie 1954 CD1.avi",
        "Gamma Movie 1954 CD2.avi",
        "Alpha.Show.S01E01-E02.mkv",
        "Unknown.Show.S03E04.The.Name.720p.mkv",
    )
    assert library.organize() == 0
    after = library.files()
    assert after == {
        "Movies/Beta Movie (1999)/Beta Movie (1999) - 1080p.mkv",
        "Movies/Beta Movie (1999)/Beta Movie (1999) - 2160p.mkv",
        "Movies/Beta Movie (1999)/Beta Movie (1999) - Unrated.mkv",
        "Movies/Gamma Movie (1954)/Gamma Movie (1954)-part1.avi",
        "Movies/Gamma Movie (1954)/Gamma Movie (1954)-part2.avi",
        "Shows/Alpha Show (2015)/Season 01/"
        "Alpha Show (2015) S01E01-E02 - Pilot + Second.mkv",
        "Shows/Unknown Show/Season 03/Unknown Show S03E04 - The Name.mkv",
    }
    capsys.readouterr()
    assert library.organize() == 0
    assert library.files() == after
    assert "Nothing to move." in capsys.readouterr().out
    assert library.organize(offline=True) == 0
    assert library.files() == after


def test_unclear_files_are_left_alone_without_blocking(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    library.add(
        "VID_20230101_1234.mp4",
        "Old.flv",
        "Disc/VIDEO_TS/VTS_01_1.VOB",
        "Beta Movie (1999).mkv",
        "Sample/beta-sample.mkv",
        "Loose/Trailers/thing.mkv",
        ".hidden/Secret (2001).mkv",
        "Thumbs.db",
    )
    assert library.organize() == 0
    out = capsys.readouterr().out
    assert "couldn't tell what movie or show this is" in out
    assert "DVD/Blu-ray folders aren't supported yet" in out
    assert ".flv files aren't supported yet" in out
    assert "which title this extra is for" in out
    assert library.files() == {
        "VID_20230101_1234.mp4",
        "Old.flv",
        "Disc/VIDEO_TS/VTS_01_1.VOB",
        "Sample/beta-sample.mkv",
        "Loose/Trailers/thing.mkv",
        ".hidden/Secret (2001).mkv",
        "Thumbs.db",
        "Movies/Beta Movie (1999)/Beta Movie (1999).mkv",
    }


def test_best_copy_is_kept_and_the_other_stays_put(library: Library) -> None:
    library.add("a/Alpha.Show.S01E01.720p.mkv", size=900)
    library.add("b/Alpha.Show.S01E01.1080p.mkv", size=10)
    library.add("c/Beta Movie (1999).mkv", size=10)
    library.add("d/Beta Movie (1999).mp4", size=900)
    assert library.organize() == 0
    show = "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015) S01E01 - Pilot.mkv"
    assert library.files() == {
        show,
        "a/Alpha.Show.S01E01.720p.mkv",
        "c/Beta Movie (1999).mkv",
        "Movies/Beta Movie (1999)/Beta Movie (1999).mp4",
    }
    assert (library.root / show).stat().st_size == 10
    # A later arrival never replaces what is already organized.
    library.add("new/Alpha.Show.S01E01.2160p.mkv")
    assert library.organize() == 0
    assert "new/Alpha.Show.S01E01.2160p.mkv" in library.files()


def test_movie_folder_extras_subtitles_and_artwork(library: Library) -> None:
    library.add(
        "Beta Movie (2010)/movie.mkv",
        "Beta Movie (2010)/Subs/2_English.srt",
        "Beta Movie (2010)/Subs/3_English.srt",
        "Beta Movie (2010)/Subs/4_French.idx",
        "Beta Movie (2010)/Subs/4_French.sub",
        "Beta Movie (2010)/poster.jpg",
        "Beta Movie (2010)/Featurettes/Making Of.mkv",
        "Beta Movie (2010)/movie-trailer.mp4",
    )
    assert library.organize() == 0
    folder = "Movies/Beta Movie (2010)"
    assert library.files() == {
        f"{folder}/Beta Movie (2010).mkv",
        f"{folder}/Beta Movie (2010).en.srt",
        f"{folder}/Beta Movie (2010).2.en.srt",
        f"{folder}/Beta Movie (2010).fr.idx",
        f"{folder}/Beta Movie (2010).fr.sub",
        f"{folder}/poster.jpg",
        f"{folder}/featurettes/Making Of.mkv",
        f"{folder}/trailers/movie-trailer.mp4",
    }


def test_episode_subtitles_in_a_subs_folder(library: Library) -> None:
    library.add(
        "Alpha.Show.S01.720p/Alpha.Show.S01E01.mkv",
        "Alpha.Show.S01.720p/Alpha.Show.S01E02.mkv",
        "Alpha.Show.S01.720p/Subs/Alpha.Show.S01E01/2_English.srt",
        "Alpha.Show.S01.720p/Subs/Alpha.Show.S01E02.eng.srt",
    )
    assert library.organize() == 0
    season = "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015)"
    assert library.files() == {
        f"{season} S01E01 - Pilot.mkv",
        f"{season} S01E01 - Pilot.en.srt",
        f"{season} S01E02 - Second.mkv",
        f"{season} S01E02 - Second.eng.srt",
    }


@pytest.mark.parametrize("name", ["10x10 (2018)", "Beta Part 2 (2011)", "13 (2010)"])
def test_movies_with_confusing_numbers(library: Library, name: str) -> None:
    library.add(f"{name}.mkv")
    assert library.organize() == 0
    assert library.files() == {f"Movies/{name}/{name}.mkv"}


def test_existing_library_folders_are_reused(library: Library) -> None:
    library.add(
        "Films/Beta Movie (1999)/Beta Movie (1999).mkv",
        "Kids Movies/gamma.movie.2001.mkv",
        "TV Shows/Alpha Show/S01E01.mkv",
        "Downloads/Delta Movie 2005.mkv",
        "Anime/Omega Show/Season 1/Omega Show - 01.mkv",
    )
    assert library.organize() == 0
    assert library.files() == {
        "Films/Beta Movie (1999)/Beta Movie (1999).mkv",
        "Kids Movies/Gamma Movie (2001)/Gamma Movie (2001).mkv",
        "TV Shows/Alpha Show (2015)/Season 01/Alpha Show (2015) S01E01 - Pilot.mkv",
        "Films/Delta Movie (2005)/Delta Movie (2005).mkv",
        "Anime/Omega Show/Season 01/Omega Show S01E01.mkv",
    }


def test_library_root_is_organized_directly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    movies = Library(tmp_path, "Movies").add(
        "no year here.mkv", "Alpha.Show.S01E01.mkv"
    )
    assert movies.organize() == 0
    assert movies.files() == {
        "No Year Here/No Year Here.mkv",
        "Alpha.Show.S01E01.mkv",
    }
    out = capsys.readouterr().out
    assert "no year in the name" in out
    assert "use --to" in out


def test_other_destinations(library: Library, tmp_path: Path) -> None:
    library.add("Beta Movie (1999).mkv", "keep.txt")
    target = tmp_path / "Organized"
    assert library.organize(to=str(target)) == 0
    assert library.files(target) == {"Movies/Beta Movie (1999)/Beta Movie (1999).mkv"}
    assert library.undo() == 0
    assert library.files() == {"Beta Movie (1999).mkv", "keep.txt"}

    # A destination inside the source is recognized on the next run.
    inside = library.root / "Jellyfin"
    assert library.organize(to=str(inside)) == 0
    assert library.organize(to=str(inside)) == 0
    assert library.files() == {
        "keep.txt",
        "Jellyfin/Movies/Beta Movie (1999)/Beta Movie (1999).mkv",
    }

    # A source inside the destination works too.
    library.add("Incoming/Gamma Movie (2001).mkv")
    code = organize(
        str(library.root / "Incoming"),
        to=str(library.root),
        assume_yes=True,
        state_dir=library.state,
        getter=fake_getter,
    )
    assert code == 0
    assert "Movies/Gamma Movie (2001)/Gamma Movie (2001).mkv" in library.files()


def test_preview_and_answering_no_move_nothing(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    library.add(*(f"Beta Movie {n} (1999).mkv" for n in range(12)))
    before = library.files()
    assert library.organize(dry_run=True) == 0
    assert "Preview only" in capsys.readouterr().out
    assert library.organize(assume_yes=False, input_fn=lambda _: "") == 0
    assert "...and 4 more" in capsys.readouterr().out
    assert library.files() == before
    assert library.undo() == 0
    assert "Nothing to undo." in capsys.readouterr().out
    assert library.organize(assume_yes=False, input_fn=lambda _: "y") == 0
    assert library.files() != before


def test_existing_destination_is_never_overwritten(library: Library) -> None:
    library.add("Movies/Beta Movie (1999)/Beta Movie (1999).mkv/keep.txt")
    library.add("Beta Movie (1999).mkv")
    before = library.files()
    assert library.organize() == 0
    assert library.files() == before


def test_a_file_that_cannot_move_does_not_stop_the_rest(
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    library.add("Alpha Movie (1999).mkv", "Beta Movie (1999).mkv", "Zeta (1999).mkv")
    before = library.files()
    real = apply_execution._atomic_rename_no_replace

    def locked(source: Path, destination: Path) -> None:
        if source.name.startswith("Beta"):
            raise PermissionError("file is open")
        real(source, destination)

    monkeypatch.setattr(apply_execution, "_atomic_rename_no_replace", locked)
    assert library.organize() == organize_cli.ORGANIZE_PARTIAL_EXIT
    assert "Couldn't move Beta Movie (1999).mkv" in capsys.readouterr().out
    assert library.files() == {
        "Movies/Alpha Movie (1999)/Alpha Movie (1999).mkv",
        "Beta Movie (1999).mkv",
        "Movies/Zeta (1999)/Zeta (1999).mkv",
    }
    assert library.undo() == 0
    assert library.files() == before


def _stop_after(
    monkeypatch: pytest.MonkeyPatch, event: str, count: int
) -> Callable[[], None]:
    """Simulate a power cut: the process dies right after one journal record."""

    real = apply_execution._Journal.append
    seen = 0

    class PowerCut(BaseException):
        pass

    def append(self: object, name: str, **options: object) -> None:
        nonlocal seen
        real(self, name, **options)  # type: ignore[arg-type]
        if name == event:
            seen += 1
            if seen == count:
                raise PowerCut

    monkeypatch.setattr(apply_execution._Journal, "append", append)

    def restore() -> None:
        monkeypatch.setattr(apply_execution._Journal, "append", real)

    restore.error = PowerCut  # type: ignore[attr-defined]
    return restore


@pytest.mark.parametrize(
    ("event", "count"),
    [("run-started", 1), ("member-started", 2), ("group-completed", 2)],
)
@pytest.mark.parametrize("then", ["undo", "organize"])
def test_power_cut(
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    event: str,
    count: int,
    then: str,
) -> None:
    library.add("Alpha Movie (1999).mkv", "Beta Movie (1999).mkv", "Zeta (1999).mkv")
    before = library.files()
    restore = _stop_after(monkeypatch, event, count)
    with pytest.raises(restore.error):  # type: ignore[attr-defined]
        library.organize()
    restore()
    if then == "organize":
        assert library.organize() == 0
        assert all(path.startswith("Movies/") for path in library.files())
        while organize_run.saved_runs(library.state):
            assert library.undo() == 0
    else:
        assert library.undo() == 0
    assert library.files() == before


def test_interrupted_undo_carries_on(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    from jellyfin_show_organizer import rollback_execution

    library.add("Alpha Movie (1999).mkv", "Beta Movie (1999).mkv")
    before = library.files()
    assert library.organize() == 0
    real = rollback_execution._atomic_rename_no_replace

    def broken(source: Path, destination: Path) -> None:
        if "Alpha" in source.name:
            raise OSError("drive went away")
        real(source, destination)

    monkeypatch.setattr(rollback_execution, "_atomic_rename_no_replace", broken)
    with pytest.raises(OrganizeError):
        library.undo()
    monkeypatch.setattr(rollback_execution, "_atomic_rename_no_replace", real)
    assert library.undo() == 0
    assert library.files() == before


def test_unreachable_provider_is_asked_once(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    library.add("One.Show.S01E01.mkv", "Two.Show.S01E01.mkv")
    calls = 0

    def down(url: str, params: Mapping[str, str] | None = None) -> object:
        nonlocal calls
        calls += 1
        raise ConnectionError("offline")

    assert library.organize(getter=down) == 0
    assert calls == 1
    assert "Couldn't reach the TV database" in capsys.readouterr().out
    assert library.files() == {
        "Shows/One Show/Season 01/One Show S01E01.mkv",
        "Shows/Two Show/Season 01/Two Show S01E01.mkv",
    }


def test_helpful_errors(library: Library, tmp_path: Path) -> None:
    with pytest.raises(OrganizeError, match="doesn't exist"):
        organize(str(tmp_path / "missing"), state_dir=library.state)
    with pytest.raises(OrganizeError, match="doesn't exist"):
        library.organize(to=str(tmp_path / "no" / "such"))
    with pytest.raises(OrganizeError, match="own records"):
        library.organize(state_dir=library.root / "state")
    library.add("Season 1/S01E01.mkv")
    with pytest.raises(OrganizeError, match="folder above it"):
        library.organize()


def test_changed_run_record_is_refused(library: Library) -> None:
    library.add("Beta Movie (1999).mkv")
    assert library.organize() == 0
    record = next((library.state / "runs").glob("*/run.json"))
    body = json.loads(record.read_text(encoding="utf-8"))
    body["groups"][0]["files"][0]["from"] = "elsewhere.mkv"
    record.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(OrganizeError, match="saved moves were changed"):
        library.undo()


def test_long_titles_are_shortened(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(CATALOG, "Long Show", (7, "2001-01-01", [(1, 1, "word " * 60)]))
    library.add("Long.Show.S01E01.mkv")
    assert library.organize() == 0
    (path,) = library.files()
    assert len(str(library.root / path)) <= organize_plan.MAX_FULL_PATH
    assert path.startswith("Shows/Long Show (2001)/Season 01/Long Show (2001) S01E01")


@pytest.mark.skipif(os.name == "nt", reason="needs names Windows does not allow")
def test_names_the_engine_cannot_address_stay_put(library: Library) -> None:
    decomposed = unicodedata.normalize("NFD", "Amélie (2001).mkv")
    library.add("back\\slash (2001).mkv", decomposed)
    before = library.files()
    assert library.organize() == 0
    after = library.files()
    assert "back\\slash (2001).mkv" in after
    # macOS treats both spellings of an accent as one name, so there it can move.
    assert decomposed in after or after != before


def test_links_are_not_followed(library: Library, tmp_path: Path) -> None:
    outside = tmp_path / "outside.mkv"
    outside.write_bytes(b"x")
    try:
        (library.root / "Beta Movie (1999).mkv").symlink_to(outside)
        (tmp_path / "link").symlink_to(library.root, target_is_directory=True)
    except OSError:
        pytest.skip("links are not available here")
    assert library.organize() == 0
    assert (library.root / "Beta Movie (1999).mkv").is_symlink()
    with pytest.raises(OrganizeError, match="is a link"):
        organize(str(tmp_path / "link"), state_dir=library.state)


def test_command_line(
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    library.add("Beta Movie (1999).mkv")
    monkeypatch.setenv("JMO_STATE_DIR", str(library.state))
    assert main(["organize", f'{library.root}"', "--offline", "--yes"]) == 0
    assert library.files() == {"Movies/Beta Movie (1999)/Beta Movie (1999).mkv"}
    assert main(["undo", "--yes"]) == 0
    assert library.files() == {"Beta Movie (1999).mkv"}
    assert main(["organize", str(library.root / "nope")]) == 2
    assert "Couldn't do that" in capsys.readouterr().err

    answers = iter([f"'{library.root}'", "y"])
    assert run_simple_start(lambda _: next(answers)) == 0
    assert library.files() == {"Movies/Beta Movie (1999)/Beta Movie (1999).mkv"}
    assert run_simple_start(lambda _: "") == 0


def test_not_a_terminal_never_moves_without_yes(
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    library.add("Beta Movie (1999).mkv")
    monkeypatch.setattr("sys.stdin", open(os.devnull, encoding="utf-8"))
    assert library.organize(assume_yes=False) == 0
    assert "Add --yes" in capsys.readouterr().out
    assert library.files() == {"Beta Movie (1999).mkv"}


def test_default_state_dir_per_system(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("JMO_STATE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    state = organize_run.default_state_dir()
    assert state.name.casefold() == "jmo"


def test_bare_command_asks_for_a_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    from jellyfin_show_organizer import entrypoint

    monkeypatch.setattr(entrypoint, "run_simple_start", lambda: 17)
    assert main([]) == 17


def test_bare_episode_numbers_in_season_folders(library: Library) -> None:
    library.add(
        "Omega Show/Season 2/05 - 13 Stitches.mkv",
        "24/Season 2/24 - 06.mkv",
        "Omega Show/Season 2/Omega Show - 130.mkv",
    )
    assert library.organize() == 0
    assert library.files() == {
        "Shows/Omega Show/Season 02/Omega Show S02E05 - 13 Stitches.mkv",
        "Shows/24/Season 02/24 S02E06.mkv",
        # Not certain, so not moved.
        "Omega Show/Season 2/Omega Show - 130.mkv",
    }
    assert library.organize(offline=True) == 0
    assert (
        "Shows/Omega Show/Season 02/Omega Show S02E05 - 13 Stitches.mkv"
        in library.files()
    )


def test_numbering_that_cannot_be_resolved_stays(library: Library) -> None:
    library.add("[Group] Omega Show - 012 [1080p].mkv", "Alpha.Show.S01E01-E09.mkv")
    before = library.files()
    assert library.organize() == 0
    assert "[Group] Omega Show - 012 [1080p].mkv" in library.files()
    assert library.undo() == 0
    assert library.files() == before


def test_a_shorter_provider_title_is_not_accepted(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Seen with a real catalog: the search for a remake returned the original.
    library.add("Alpha.Show.A.New.Journey.S01E01.mkv")
    assert library.organize() == 0
    assert library.files() == {
        "Shows/Alpha Show A New Journey/Season 01/Alpha Show A New Journey S01E01.mkv"
    }


def test_lost_punctuation_still_finds_the_show(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    show = "Omega's A.B.C.D."
    monkeypatch.setitem(CATALOG, show, (8, "2003-01-01", [(1, 1, "First")]))

    def getter(url: str, params: Mapping[str, str] | None = None) -> object:
        if "search" in url:
            wanted = (params or {})["q"].casefold().replace(".", "").replace("'", "")
            return (
                fake_getter(url, {"q": show})
                if "omegas abcd".startswith(wanted)
                else []
            )
        return fake_getter(url, params)

    library.add("Omegas.A.B.C.D.S01E01.mkv")
    assert library.organize(getter=getter) == 0
    assert library.files() == {
        "Shows/Omega's A.B.C.D. (2003)/Season 01/"
        "Omega's A.B.C.D. (2003) S01E01 - First.mkv"
    }


def test_outage_does_not_rename_organized_episodes(library: Library) -> None:
    library.add("Alpha.Show.S02E02.mkv")
    assert library.organize() == 0
    after = library.files()
    assert library.organize(offline=True, state_dir=library.state / "fresh") == 0
    assert library.files() == after


def test_seasons_numbered_by_year_are_pointed_out(
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setitem(
        CATALOG, "Year Show", (9, "1999-01-01", [(1999, 1, "First"), (1999, 2, "Next")])
    )
    library.add("Year.Show.S1999E01.mkv")
    assert library.organize() == 0
    assert library.files() == {
        "Shows/Year Show (1999)/Season 1999/Year Show (1999) S1999E01 - First.mkv"
    }
    assert "numbered by year" in capsys.readouterr().out


def test_no_answer_explains_the_yes_option(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    # Windows calls an empty input a terminal, so the question gets no answer.
    def nobody(prompt: str) -> str:
        raise EOFError

    library.add("Beta Movie (1999).mkv")
    assert library.organize(assume_yes=False, input_fn=nobody) == 0
    assert "Add --yes" in capsys.readouterr().out
    assert library.files() == {"Beta Movie (1999).mkv"}
    assert library.organize() == 0
    assert run_undo(state_dir=library.state, input_fn=nobody) == 0
    assert "Add --yes" in capsys.readouterr().out
    assert library.files() == {"Movies/Beta Movie (1999)/Beta Movie (1999).mkv"}


def test_videos_still_packed_in_archives_are_listed(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        "Beta.Movie.1999.1080p-GRP/beta.rar",
        "Beta.Movie.1999.1080p-GRP/beta.r00",
        "Beta.Movie.1999.1080p-GRP/Sample/beta-sample.mkv",
        "Gamma.Movie.2003.1080p-GRP/gamma.part01.rar",
        "Gamma.Movie.2003.1080p-GRP/gamma.part02.rar",
        "Gamma.Movie.2003.1080p-GRP/Subs/gamma.rar",
        "Gamma.Movie.2003.1080p-GRP/gamma.subs.rar",
    }
    library.add(*files, "Delta.Movie.2004-GRP/delta.rar")
    library.add("Delta.Movie.2004-GRP/Delta.Movie.2004.mkv")
    assert library.organize() == 0
    output = capsys.readouterr().out
    assert output.count("still packed") == 2
    assert "beta.rar: it's still packed" in output
    assert "gamma.part01.rar: it's still packed" in output
    assert files | {"Delta.Movie.2004-GRP/delta.rar"} <= library.files()
    assert "Movies/Delta Movie (2004)/Delta Movie (2004).mkv" in library.files()


def test_organized_episodes_follow_their_renamed_show_folder(
    library: Library,
) -> None:
    old = "Shows/Alpha~003A Show (2015)/Season 01/Alpha~003A Show (2015)"
    new = "Shows/Alpha - Show (2015)/Season 01/Alpha - Show (2015)"
    library.add(
        f"{old} S01E01 - My Own Title.mkv",
        f"{old} S01E07 - Not in the Catalog~003F.mkv",
        f"{old} S01E08 - 20,000 Things.mkv",
        f"{old} S01E09-E10 - Two + Parts.mkv",
    )
    assert library.organize() == 0
    assert library.files() == {
        f"{new} S01E01 - My Own Title.mkv",
        f"{new} S01E07 - Not in the Catalog.mkv",
        f"{new} S01E08 - 20,000 Things.mkv",
        f"{new} S01E09-E10 - Two + Parts.mkv",
    }
    after = library.files()
    assert library.organize() == 0
    assert library.files() == after


def test_organized_episodes_stay_as_they_are(library: Library) -> None:
    show = "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015)"
    files = {
        f"{show} S01E01 - Another Title.mkv",
        f"{show} S01E02 - Pilot.mkv",
        f"{show} S01E40 - Extra Number.mkv",
    }
    library.add(*files)
    assert library.organize() == 0
    assert library.files() == files


def test_codes_in_organized_names_become_readable(library: Library) -> None:
    show = "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015)"
    library.add(
        f"{show} S01E01 - Fire~002FWater~003A Who~003F.mkv",
        f"{show} S01E01 - Fire~002FWater~003A Who~003F.en.srt",
        f"{show} S01E02 - Sec~003~h0123456789.mkv",
    )
    assert library.organize() == 0
    assert library.files() == {
        f"{show} S01E01 - Fire-Water - Who.mkv",
        f"{show} S01E01 - Fire-Water - Who.en.srt",
        f"{show} S01E02 - Second.mkv",
    }


def test_awkward_episode_titles_stay_readable(library: Library) -> None:
    show = "Shows/Unknown Show/Season 01/Unknown Show"
    long = " + ".join(["The First Part of a Long Story"] * 5)
    library.add(
        f"{show} S01E01 - ~003F.mkv",
        f"{show} S01E02 - Bravery~003FBloodshed.mkv",
        f"{show} S01E03 - Griffin ~002F Familiar.mkv",
        f"{show} S01E04-E11 - Tail~003F + {long}.mkv",
    )
    assert library.organize(offline=True) == 0
    files = {path.removeprefix(f"{show} ") for path in library.files()}
    (cut,) = (name for name in files if name.startswith("S01E04"))
    assert cut.startswith("S01E04-E11 - Tail + The First Part of a Long Story")
    assert cut.endswith(" + The First Part of a Long Story.mkv")
    assert files - {cut} == {
        "S01E01.mkv",
        "S01E02 - Bravery Bloodshed.mkv",
        "S01E03 - Griffin - Familiar.mkv",
    }


def _matroska(title: str, *, late: bool = False) -> bytes:
    def block(name: str, data: bytes) -> bytes:
        return bytes.fromhex(name) + (len(data) | 1 << 56).to_bytes(8, "big") + data

    info = block("1549A966", block("7BA9", title.encode()))
    if late:  # The title comes after the video, and an index points to it.
        cluster = block("1F43B675", b"x" * 50)
        spot = 0
        for _ in range(2):
            seek = block("53AB", bytes.fromhex("1549A966"))
            seek += block("53AC", spot.to_bytes(4, "big"))
            index = block("114D9B74", block("4DBB", seek))
            spot = len(index) + len(cluster)
        info = index + cluster + info
    return block("1A45DFA3", b"") + block("18538067", info)


def test_stored_title_gives_a_missing_episode_number(library: Library) -> None:
    names = ["Alpha.Show.S02.1080p.WEB-DL-GRP", "[Group] Alpha Show (2015) - S01 [AV1]"]
    titles = ["Alpha Show S02E01 Return", "Alpha Show (2015) - S01E02 - Second"]
    for index, (name, title) in enumerate(zip(names, titles, strict=True)):
        path = library.root / f"{name}/{name}.mkv"
        path.parent.mkdir(parents=True)
        path.write_bytes(_matroska(title, late=bool(index)))
    for name, content in {
        "Alpha.Show.S01.720p-GRP": _matroska("Alpha Show S02E02 Wrong Season"),
        "Alpha.Show.S02.480p-GRP": _matroska("Other Show S02E02 Wrong Show"),
        "Alpha.Show.S02.2160p-GRP": b"\x1a\x45\xdf\xa3\xff broken",
    }.items():
        (library.root / f"{name}.mkv").write_bytes(content)
    assert library.organize() == 0
    show = "Shows/Alpha Show (2015)/Season"
    assert library.files() == {
        f"{show} 02/Alpha Show (2015) S02E01 - Return.mkv",
        f"{show} 01/Alpha Show (2015) S01E02 - Second.mkv",
        "Alpha.Show.S01.720p-GRP.mkv",
        "Alpha.Show.S02.480p-GRP.mkv",
        "Alpha.Show.S02.2160p-GRP.mkv",
    }


def test_two_part_episodes_are_numbered_by_their_titles(
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    titles = ["Red Sweater", "Dog of Titans", "Beef!", "Rite of Pillage", "Pipe Down"]
    titles += ["Homecooked Meal", "Big Storm Part 1", "Big Storm Part 2"]
    episodes = [(1, number, title) for number, title in enumerate(titles, start=1)]
    monkeypatch.setitem(CATALOG, "Delta Kid", (9, "2004-01-23", episodes))
    library.add(
        "Delta.Kid.S01/Delta Kid - 1x03 - Red Sweater - The Dog of the Titans.mkv",
        "Delta.Kid.S01/Delta Kid - 1x02 - Rite of Pillage - Beef.mkv",
        "Delta.Kid.S01/Delta Kid - 1x07 - Home Cooked Meal.mkv",
        "Delta.Kid.S01/Delta Kid - 1x04 - Pipe Down - Red Sweater.mkv",
    )
    assert library.organize(full=True) == 0
    show = "Shows/Delta Kid (2004)/Season 01/Delta Kid (2004)"
    assert library.files() == {
        f"{show} S01E01-E02 - Red Sweater + Dog of Titans.mkv",
        f"{show} S01E03-E04 - Beef! + Rite of Pillage.mkv",
        f"{show} S01E06 - Homecooked Meal.mkv",
        "Delta.Kid.S01/Delta Kid - 1x04 - Pipe Down - Red Sweater.mkv",
    }
    assert 'S01E04 of Delta Kid (2004) is "Rite of Pillage"' in capsys.readouterr().out


def test_numbered_parts_are_different_titles() -> None:
    score = organize_plan._title_score
    assert score("The Big Storm", "Big Storm!") == 1
    assert score("Big Storm Part 3", "Big Storm Part 1") == 0
    assert 0.87 < score("Home Cooked Eds", "Homecooked Ed") < 1


def test_openings_and_endings_are_extras(library: Library) -> None:
    release = "[Group] Alpha Show (BD 1080p)/[Group] Alpha Show"
    show = "Shows/Alpha Show (2015)"
    tidy = f"{show}/Season 01/Alpha Show (2015) S01E01 - Pilot.mkv"
    library.add(tidy, f"{release} - NCOP1 (BD).mkv", f"{release} - NCED (BD).mkv")
    assert library.organize() == 0
    assert library.files() == {
        tidy,
        f"{show}/extras/[Group] Alpha Show - NCOP1 (BD).mkv",
        f"{show}/extras/[Group] Alpha Show - NCED (BD).mkv",
    }


def test_tv_movie_in_a_show_folder_goes_to_movies(library: Library) -> None:
    library.add(
        "Shows/Alpha Show/Alpha Show - Big Trip/Alpha Show - Big Trip [2002].MKV"
    )
    assert library.organize() == 0
    name = "Alpha Show - Big Trip (2002)"
    assert library.files() == {f"Movies/{name}/{name}.mkv"}


def test_show_folder_with_a_longer_name_is_reused(library: Library) -> None:
    show = "Shows/Alpha Show - The Long Subtitle (2015)"
    tidy = f"{show}/Season 01/Alpha Show - The Long Subtitle (2015) S01E01 - Pilot.mkv"
    spare = "Alpha.Show.S01E01.720p-GRP.mkv"
    library.add(tidy, spare, "Alpha.Show.S01E02.720p-GRP.mkv")
    assert library.organize() == 0
    second = "Alpha Show - The Long Subtitle (2015) S01E02 - Second.mkv"
    assert library.files() == {tidy, spare, f"{show}/Season 01/{second}"}


def test_organized_copy_wins_over_a_release_of_the_same_show(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    release = "Shows/Alpha.Show.S01E01.2160p-GRP/Alpha.Show.S01E01.2160p-GRP.mkv"
    library.add("Shows/alpha show/Season 01/alpha show S01E01 - Pilot.mkv", release)
    assert library.organize() == 0
    assert "another copy of Alpha Show (2015) S01E01 is kept" in capsys.readouterr().out
    assert library.files() == {
        "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015) S01E01 - Pilot.mkv",
        release,
    }


def test_half_episodes_stay_in_place(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        "Alpha.Show.S01E01a.mkv",
        "Alpha.Show.S01E01b.mkv",
        "Other Show [season 01][episod 20b] - Name.avi",
    }
    library.add(*files)
    assert library.organize() == 0
    assert library.files() == files
    assert "only part of an episode (20b)" in capsys.readouterr().out


def test_movie_is_not_renamed_only_for_its_id(library: Library) -> None:
    kept = {
        "Movies/Beta-Movie (1999) [tmdbid-12]/Beta-Movie (1999).mkv",
        "Movies/Beta-Movie (1999) [tmdbid-12]/Beta-Movie (1999).en.srt",
    }
    library.add(*kept, "Gamma.2001.720p-GRP/Gamma.2001.720p-GRP.mkv")
    library.add("Gamma.2001.720p-GRP/Gamma.2001.720p-GRP.mkv.nfo")
    assert library.organize() == 0
    assert library.files() == kept | {
        "Movies/Gamma (2001)/Gamma (2001).mkv",
        "Movies/Gamma (2001)/Gamma (2001).nfo",
    }


def test_movie_release_among_the_shows_goes_to_movies(library: Library) -> None:
    name = "Beta Movie 1999 BluRay 1080p-GRP"
    library.add(f"Shows/{name}/{name}.mkv", "Shows/Alpha Show/Season 1/02.mkv")
    assert library.organize() == 0
    assert "Movies/Beta Movie (1999)/Beta Movie (1999).mkv" in library.files()


def test_release_year_is_not_an_episode_title(library: Library) -> None:
    library.add("Unknown Show S00E01 2009 1080p BluRay-GRP.mkv")
    assert library.organize() == 0
    assert library.files() == {"Shows/Unknown Show/Season 00/Unknown Show S00E01.mkv"}


def test_files_in_a_torrent_stay_in_place(
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    shared = {"Beta.Movie.1999.1080p-GRP/b.mkv", "Beta.Movie.1999.1080p-GRP/b.srt"}
    library.add(*shared, "Gamma Movie (2003).mkv")
    paths = frozenset(library.root / path for path in shared)
    monkeypatch.setattr(organize_cli, "files_in_use", lambda: TorrentFiles(paths, 1))
    assert library.organize() == 0
    output = capsys.readouterr().out
    assert "b.mkv: qBittorrent still uses it for a torrent" in output
    assert "couldn't read part of qBittorrent's list" in output
    gamma = "Movies/Gamma Movie (2003)/Gamma Movie (2003).mkv"
    assert library.files() == shared | {gamma}
    assert library.organize(move_torrents=True) == 0
    assert "Movies/Beta Movie (1999)/Beta Movie (1999).mkv" in library.files()


def test_spare_copy_beside_a_torrent_file_stays_in_place(
    library: Library,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    episodes = [(1, number, f"Part {number}") for number in (1, 2, 3)]
    monkeypatch.setitem(CATALOG, "Vivid - Blue Eye's Song", (9, "2021-04-03", episodes))
    folder = "Shows/[Group] Vivid - Blue Eye's Song (WEB 1080p) [Dual-Audio]"
    name = "[Group] Vivid - Blue Eye's Song - {} (WEB 1080p) [3D66B938].mkv"
    shared = {f"{folder}/{name.format(number)}" for number in ("01v2", "02")}
    spare, missing = (f"{folder}/{name.format(number)}" for number in ("01", "03"))
    library.add(*shared, spare, missing)
    paths = frozenset(library.root / path for path in shared)
    monkeypatch.setattr(organize_cli, "files_in_use", lambda: TorrentFiles(paths))
    assert library.organize() == 0
    assert "which stays in place" in capsys.readouterr().out
    files = library.files()
    assert shared | {spare} <= files
    assert missing not in files


def test_skipping_a_spare_copy_still_moves_the_other(library: Library) -> None:
    library.add("Alpha Show S01E01 720p.mkv", "Alpha Show S01E01 1080p.mkv")
    assert library.organize(skip=["Alpha Show S01E01 720p.mkv"]) == 0
    files = library.files()
    assert "Alpha Show S01E01 720p.mkv" in files
    assert "Alpha Show S01E01 1080p.mkv" not in files


def test_skipped_organized_episode_still_counts(library: Library) -> None:
    tidy = "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015) S01E01 - Pilot.mkv"
    library.add(tidy, "Alpha.Show.S01E01.1080p.mkv", "Alpha.Show.S01E02.1080p.mkv")
    assert library.organize(skip=[tidy]) == 0
    assert library.files() == {
        tidy,
        "Alpha.Show.S01E01.1080p.mkv",
        "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015) S01E02 - Second.mkv",
    }


def test_skipped_paths_stay_in_place(library: Library) -> None:
    library.add("Keep/Beta Movie (1999).mkv", "Gamma Movie (2003).mkv")
    everything = library.files()
    absolute = str(library.root / "Gamma Movie (2003).mkv")
    assert library.organize(skip=["Keep", absolute]) == 0
    assert library.files() == everything
    with pytest.raises(OrganizeError, match="--skip path"):
        library.organize(skip=["Missing"])


def test_a_different_title_is_never_replaced(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    library.add(
        "Alpha.Show.S01E01.Some.Other.Story.720p.mkv",
        "Alpha Show S02 [1080p]/Alpha Show Ep 01 'Return' [1080p].mkv",
    )
    assert library.organize() == 0
    assert "has another title for this number" in capsys.readouterr().out
    show = "Shows/Alpha Show (2015)"
    assert library.files() == {
        f"{show}/Season 01/Alpha Show (2015) S01E01 - Some Other Story.mkv",
        f"{show}/Season 02/Alpha Show (2015) S02E01 - Return.mkv",
    }


def test_number_can_be_an_episode_title(library: Library) -> None:
    library.add("Unknown Show s01e14 - 11001001 DVD x264-GRP.mkv")
    assert library.organize() == 0
    assert library.files() == {
        "Shows/Unknown Show/Season 01/Unknown Show S01E14 - 11001001.mkv"
    }


def test_release_words_are_not_an_episode_title(library: Library) -> None:
    library.add(
        "Alpha.Show.S01E01.English.Dub.CR.WEB-DL.1080p.mkv",
        "Alpha Show - S01E02 - BD 1080p.mkv",
        "Unknown Show S01E03 Dual Audio AMZN WEB-DL.mkv",
    )
    assert library.organize() == 0
    show = "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015)"
    assert library.files() == {
        f"{show} S01E01 - Pilot.mkv",
        f"{show} S01E02 - Second.mkv",
        "Shows/Unknown Show/Season 01/Unknown Show S01E03.mkv",
    }


def test_double_episode_does_not_join_one_of_its_halves(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    kept = {
        "Shows/Unknown Show/Season 01/Unknown Show S01E01 - Pilot.mkv",
        "Shows/Unknown.Show.S01E01-E02.720p-GRP/Unknown.Show.S01E01-E02.720p-GRP.mkv",
    }
    library.add(*kept)
    assert library.organize() == 0
    assert library.files() == kept
    assert "part of it is already there as Unknown Show" in capsys.readouterr().out


def test_different_title_under_a_taken_number_is_explained(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    kept = {
        "Shows/Alpha Show (2015)/Season 01/Alpha Show (2015) S01E01 - Pilot.mkv",
        "Shows/New/Alpha.Show.S01E01.Some.Other.Story.720p.mkv",
    }
    library.add(*kept)
    assert library.organize() == 0
    assert library.files() == kept
    assert "already another file, with a different title" in capsys.readouterr().out


def test_archives_of_extracted_videos_are_not_called_packed(
    library: Library, capsys: pytest.CaptureFixture[str]
) -> None:
    show, movie = "Alpha.Show.S01E01.720p-GRP", "Beta.Movie.1999.1080p-GRP"
    library.add(
        f"{show}/alpha.show.101.rar",
        f"{show}/Alpha.Show.S01E01.720p-GRP.mkv",
        f"{movie}/beta.rar",
        f"{movie}/Beta.Movie.1999.1080p-GRP.mkv",
        "Alpha.Show.S01E02.720p-GRP/alpha.show.102.rar",
    )
    assert library.organize() == 0
    capsys.readouterr()
    assert library.organize() == 0
    output = capsys.readouterr().out
    assert "alpha.show.101.rar: its video is already extracted" in output
    assert "beta.rar: its video is already extracted" in output
    assert "alpha.show.102.rar: it's still packed" in output


def test_sub_series_joins_the_show_its_episodes_belong_to(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    titles = ["First Steps", "The Long Road", "Night Falls", "Last Light"]
    titles.append("A Shocking New Start")
    episodes = [(1, 1, "Pilot Story")] + [
        (7, number, title) for number, title in enumerate(titles, start=1)
    ]
    monkeypatch.setitem(CATALOG, "Gamma", (9, "1997-04-01", episodes))
    names = [*titles[:4], "Shocking Start"]
    for number, title in enumerate(names, start=1):
        library.add(f"Gamma New Travels S01E{number:02d} {title} 480p WEB-DL-GRP.mkv")
    library.add("Shows/Gamma (1997)/Season 07/Gamma (1997) S07E02 - The Long Road.mkv")
    tidy = (
        "Shows/Gamma New Travels/Season 01/Gamma New Travels S01E01 - First Steps.mkv"
    )
    library.add(tidy)
    assert library.organize() == 0
    show = "Shows/Gamma (1997)/Season 07/Gamma (1997)"
    assert library.files() == {
        f"{show} S07E01 - First Steps.mkv",
        f"{show} S07E02 - The Long Road.mkv",
        f"{show} S07E03 - Night Falls.mkv",
        f"{show} S07E04 - Last Light.mkv",
        f"{show} S07E05 - A Shocking New Start.mkv",
        "Gamma New Travels S01E02 The Long Road 480p WEB-DL-GRP.mkv",
        tidy,
    }


def test_sub_series_with_other_titles_stays_its_own_show(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(CATALOG, "Gamma", (9, "1997-04-01", [(1, 1, "Pilot Story")]))
    for number, title in enumerate(["Red Door", "Blue Door", "Green Door"], start=1):
        library.add(f"Gamma New Travels S01E{number:02d} {title} 480p WEB-DL-GRP.mkv")
    assert library.organize() == 0
    folder = "Shows/Gamma New Travels/Season 01/Gamma New Travels"
    assert library.files() == {
        f"{folder} S01E01 - Red Door.mkv",
        f"{folder} S01E02 - Blue Door.mkv",
        f"{folder} S01E03 - Green Door.mkv",
    }
