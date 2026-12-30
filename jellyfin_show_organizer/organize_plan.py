"""Plan a Jellyfin-ready layout for one folder of movies, shows, or both.

This is the planning half of ``jmo organize``. It reads names, asks the show
provider which episodes exist, and returns exact moves. It never changes a
file. Anything it cannot place with confidence is reported and left alone, so
one odd file never holds back the rest of a library.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath

from .destination import DestinationPolicy
from .extra_classifier import classify_extra
from .filename_parser import parse_video_path
from .inventory import (
    DISC_STRUCTURE_DIRECTORY_NAMES,
    UNSUPPORTED_VIDEO_EXTENSIONS,
    VIDEO_EXTENSIONS,
)
from .library_names import (
    MAX_COMPONENT,
    MovieName,
    clean_title,
    decode_escapes,
    extra_folder,
    extra_from_filename,
    has_escapes,
    has_year_after_number,
    is_creditless,
    is_cut_name,
    is_neutral_folder,
    is_sample,
    is_subtitle_folder,
    library_kind,
    name_key,
    named_season_folder,
    parse_movie_name,
    part_folder_number,
    path_identity,
    safe_name,
    season_folder_number,
    shorten,
    strip_part,
)
from .models import (
    CanonicalShow,
    ParseResult,
    PlanRecord,
    SourceFile,
    SourceFingerprint,
    TerminalStatus,
)
from .overrides import load_overrides
from .paths import is_link
from .planner import _plan_resolved_group
from .providers import MetadataProvider, ProviderEpisode, ProviderShow
from .release_quality import parse_release_quality
from .show_resolver import ShowResolution, resolve_show_group_with_provider
from .sidecars import SUBTITLE_EXTENSIONS, is_show_level_file
from .stored_title import stored_title
from .torrents import IN_TORRENT

MOVIES = "movies"
SHOWS = "shows"
DEFAULT_FOLDERS = {MOVIES: "Movies", SHOWS: "Shows"}
# Room for the whole path on Windows, where 260 characters is the usual limit.
MAX_FULL_PATH = 250

_SUBTITLES = SUBTITLE_EXTENSIONS | {".sup", ".mks", ".smi"}
_IMAGES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
_SYSTEM_FOLDERS = frozenset(
    {
        "$recycle.bin",
        "@eadir",
        "lost+found",
        "program files",
        "program files (x86)",
        "programdata",
        "system volume information",
        "windows",
    }
)
_SEASON_ARTWORK = re.compile(
    r"^season(?:\d{1,4}|-all|-specials)(?:-[a-z]+)?$", re.IGNORECASE
)
_LATER_VOLUME = re.compile(r"\.part(?!0*1\.)\d+\.rar$", re.IGNORECASE)
_SUBTITLE_ARCHIVE = re.compile(
    r"(?:^|[ ._-])subs?(?:titles?)?(?=[ ._-])", re.IGNORECASE
)
_LEADING_EPISODE = re.compile(
    r"^(?:e|ep|episode)?[ ._-]*(?P<episode>\d{1,3})(?!\d)", re.I
)
_ORGANIZED_EPISODE = re.compile(
    r"^(?P<show>.+?) S(?P<season>\d{2,4})E(?P<first>\d{2,4})"
    r"(?:-E(?P<last>\d{2,4}))?(?: - (?P<title>.+))?$"
)
_HALF_EPISODE = re.compile(
    r"(?<![a-z])(?:e|ep|episode?)[ ._-]*(?P<half>\d{1,4}[a-d])(?![a-z0-9])", re.I
)
# "s01e14 - 11001001": a title the filename parser takes for release noise.
_NUMBER_TITLE = re.compile(
    r"(?i)s\d{1,2}[ ._-]*e\d{1,3}[ ._-]+(?P<title>\d{5,})(?![a-z0-9])"
)
# "Show.S02.1080p.mkv": a season, but no episode.
_ONLY_SEASON = re.compile(r"(?i)(?<=[ ._-])s(?P<season>\d{2})(?=$|[ ._\-\])])")
_MARKED_EPISODE = re.compile(
    r"(?<![a-z])(?:ep|episode)[ ._-]*(?P<episode>\d{1,3})(?![a-z0-9])", re.I
)
_LANGUAGES = {
    "arabic": "ar",
    "chinese": "zh",
    "czech": "cs",
    "danish": "da",
    "dutch": "nl",
    "english": "en",
    "finnish": "fi",
    "french": "fr",
    "german": "de",
    "greek": "el",
    "hebrew": "he",
    "hindi": "hi",
    "hungarian": "hu",
    "indonesian": "id",
    "italian": "it",
    "japanese": "ja",
    "korean": "ko",
    "norwegian": "no",
    "polish": "pl",
    "portuguese": "pt",
    "romanian": "ro",
    "russian": "ru",
    "spanish": "es",
    "swedish": "sv",
    "thai": "th",
    "turkish": "tr",
    "ukrainian": "uk",
    "vietnamese": "vi",
}
_LANGUAGE_CODES = frozenset(_LANGUAGES.values()) | {
    "chi",
    "dut",
    "eng",
    "fre",
    "ger",
    "ita",
    "jpn",
    "kor",
    "pol",
    "por",
    "rus",
    "spa",
    "swe",
    "zho",
}
_SMALL_WORDS = frozenset(
    {"a", "an", "and", "at", "for", "in", "is", "it", "of", "on", "part", "the", "to"}
)
# Words that describe a release. A "title" made only of these isn't one.
_RELEASE_WORDS = frozenset(
    "adn amzn atvp audio bd bdrip cr dl dsnp dual dub dubbed dvd eng english hdtv "
    "hmax hulu japanese jpn multi nf pcok proper raw repack sub subbed subs tv "
    "uncensored web webrip".split()
)
_COUNTRY_WORDS = frozenset({"au", "ca", "nz", "uk", "us", "usa"})
_SUBTITLE_FLAGS = frozenset({"cc", "default", "forced", "sdh"})


class OrganizeError(RuntimeError):
    """Raised with a message meant for the person running the command."""


@dataclass(frozen=True, slots=True)
class MediaFile:
    path: str
    size: int
    mtime_ns: int
    device: int

    @property
    def pure(self) -> PurePosixPath:
        return PurePosixPath(self.path)

    @property
    def folder(self) -> str:
        return self.pure.parent.as_posix()

    @property
    def fingerprint(self) -> SourceFingerprint:
        return SourceFingerprint(size=self.size, mtime_ns=self.mtime_ns)


@dataclass(frozen=True, slots=True)
class FolderScan:
    videos: tuple[MediaFile, ...]
    others: tuple[MediaFile, ...]
    skipped: tuple[tuple[str, str], ...]
    packed: tuple[str, ...] = ()
    in_torrents: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Move:
    source: MediaFile
    destination: str


@dataclass(frozen=True, slots=True)
class TitleMove:
    """One video, where it goes, and the files that go with it."""

    kind: str
    title: str
    video: Move
    companions: tuple[Move, ...] = ()
    note: str | None = None

    @property
    def moves(self) -> tuple[Move, ...]:
        return (self.video, *self.companions)


@dataclass(frozen=True, slots=True)
class LeftAlone:
    path: str
    reason: str


@dataclass(frozen=True, slots=True)
class OrganizePlan:
    source_root: Path
    destination_root: Path
    moves: tuple[TitleMove, ...]
    already_placed: int
    left_alone: tuple[LeftAlone, ...]
    provider_unavailable: bool = False
    library_folders: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass(slots=True)
class _Episode:
    file: MediaFile
    prefix: str
    title: str
    year: int | None
    parse: ParseResult
    strong: bool
    season_folder: str | None
    show_folder: str | None
    organized: bool


@dataclass(slots=True)
class _Movie:
    file: MediaFile
    prefix: str
    name: MovieName
    folder: str | None


@dataclass(slots=True)
class _Placement:
    """A chosen video destination, before companions and collision checks."""

    kind: str
    title: str
    file: MediaFile
    destination: str
    title_folder: str
    source_folder: str | None
    note: str | None = None
    numbers: tuple[tuple[int, int], ...] = ()


@dataclass(slots=True)
class _Candidate:
    """One file that could become a given episode."""

    episode: _Episode
    destination: str
    title: str
    title_folder: str
    note: str | None
    numbers: tuple[tuple[int, int], ...] = ()


# --------------------------------------------------------------------------
# Scanning


def _packed_videos(folder: str, names: Iterable[str]) -> list[str]:
    """The first volume of each RAR set that seems to hold a missing video."""

    kept = [name for name in names if not name.startswith(".")]
    if is_subtitle_folder(PurePosixPath(folder).name) or any(
        PurePosixPath(name).suffix.casefold() in VIDEO_EXTENSIONS
        and not is_sample(f"{folder}/{name}" if folder else name)
        for name in kept
    ):
        return []
    return [
        name
        for name in kept
        if name.casefold().endswith(".rar")
        and not _LATER_VOLUME.search(name)
        and not _SUBTITLE_ARCHIVE.search(name)
    ]


def _path_key(path: str | Path) -> str:
    return path_identity(os.path.normpath(path))


def scan_folder(root: Path, keep: Mapping[str, str] | None = None) -> FolderScan:
    """List every file below ``root`` without following links.

    ``keep`` maps absolute paths, as ``_path_key`` spells them, to the reason
    that file or folder has to stay where it is.
    """

    keep = keep or {}

    videos: list[MediaFile] = []
    others: list[MediaFile] = []
    skipped: list[tuple[str, str]] = []
    archives: list[str] = []
    in_torrents: list[str] = []
    kept_videos: list[str] = []

    def walk(directory: Path, relative: str) -> None:
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda e: (e.name.casefold(), e.name))
        except OSError as exc:
            if directory == root:
                raise OrganizeError(f"can't read {root}: {exc.strerror}") from exc
            skipped.append((relative, "this folder can't be opened"))
            return
        disc = {e.name.casefold() for e in entries} & DISC_STRUCTURE_DIRECTORY_NAMES
        if disc:
            skipped.append(
                (relative or ".", "DVD/Blu-ray folders aren't supported yet")
            )
            return
        packed = set(_packed_videos(relative, (entry.name for entry in entries)))
        for entry in entries:
            path = f"{relative}/{entry.name}" if relative else entry.name
            extension = PurePosixPath(entry.name).suffix.casefold()
            is_video = extension in VIDEO_EXTENSIONS
            try:
                entry.name.encode("utf-8")
                if is_link(Path(entry.path), entry_is_symlink=entry.is_symlink()):
                    if is_video:
                        skipped.append((path, "it's a link, not a real file"))
                    continue
                kept = keep.get(_path_key(entry.path)) if keep else None
                if kept is not None:
                    if is_video or entry.is_dir(follow_symlinks=False):
                        skipped.append((path, kept))
                    if is_video and not is_sample(path):
                        kept_videos.append(path)
                        if kept == IN_TORRENT:
                            in_torrents.append(path)
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if (
                        not entry.name.startswith(".")
                        and entry.name.casefold() not in _SYSTEM_FOLDERS
                    ):
                        walk(Path(entry.path), path)
                    continue
                if entry.name.startswith(".") or not entry.is_file(
                    follow_symlinks=False
                ):
                    continue
                if entry.name in packed:
                    archives.append(path)
                    continue
                if extension in UNSUPPORTED_VIDEO_EXTENSIONS:
                    skipped.append((path, f"{extension} files aren't supported yet"))
                    continue
                # DirEntry.stat() reports no device number on Windows.
                stat = os.stat(entry.path, follow_symlinks=False)
            except UnicodeEncodeError:
                skipped.append(
                    (
                        path.encode("utf-8", "replace").decode("utf-8"),
                        "its name has characters that can't be read",
                    )
                )
                continue
            except OSError:
                skipped.append((path, "it can't be read"))
                continue
            item = MediaFile(path, stat.st_size, stat.st_mtime_ns, stat.st_dev)
            if not is_video:
                others.append(item)
            elif is_sample(path):
                skipped.append((path, "it's a sample clip"))
            else:
                videos.append(item)

    walk(root, "")
    return FolderScan(
        videos=tuple(videos),
        others=tuple(others),
        skipped=tuple(skipped),
        packed=tuple(archives),
        in_torrents=tuple(in_torrents),
        kept=tuple(kept_videos),
    )


# --------------------------------------------------------------------------
# Deciding what each video is


class _Layout:
    """Which destination folder each movie and show belongs in."""

    def __init__(self, source_root: Path, destination_root: Path) -> None:
        self.in_place = source_root == destination_root
        self.root_kind = library_kind(destination_root.name)
        self.source_kind = library_kind(source_root.name)
        existing: dict[str, str] = {}
        try:
            names = sorted(
                entry.name for entry in destination_root.iterdir() if entry.is_dir()
            )
        except OSError:
            names = []
        for name in names:
            kind = library_kind(name)
            if kind is not None and (
                kind not in existing or len(name_key(name)) < len(existing[kind])
            ):
                existing[kind] = name
        self.default = {
            kind: existing.get(kind, DEFAULT_FOLDERS[kind]) for kind in (MOVIES, SHOWS)
        }

    def prefix(self, file: MediaFile, kind: str) -> str | None:
        """Destination library folder, ``""`` for the root, or None if none fits."""

        if self.root_kind is not None:
            return "" if self.root_kind == kind else None
        first = file.pure.parts[0]
        if self.in_place and len(file.pure.parts) > 1 and library_kind(first) == kind:
            return first
        return self.default[kind]

    def context(self, file: MediaFile) -> str | None:
        """The library kind the file already sits in, if its folders say so."""

        for part in reversed(file.pure.parts[:-1]):
            kind = library_kind(part)
            if kind is not None:
                return kind
        return self.source_kind


@dataclass(frozen=True, slots=True)
class _Folders:
    """The folders above one video, with season and packaging folders removed."""

    season: int | None
    season_folder: str | None
    title: str | None
    title_folder: str | None
    pack_title: str | None
    extra: str | None
    part: int | None


def _read_folders(file: MediaFile) -> _Folders:
    parts = list(file.pure.parts[:-1])
    season: int | None = None
    season_folder: str | None = None
    pack_title: str | None = None
    extra: str | None = None
    part: int | None = None
    pack_folder: str | None = None
    while parts:
        folder = parts[-1]
        path = "/".join(parts)
        if extra is None and extra_folder(folder) is not None:
            extra = extra_folder(folder)
        elif part is None and part_folder_number(folder) is not None:
            part = part_folder_number(folder)
        elif (number := season_folder_number(folder)) is not None:
            if season is None:
                season, season_folder = number, path
        elif (pack := named_season_folder(folder)) is not None:
            if season is None:
                season, season_folder = pack[1], path
            pack_title = pack_title or pack[0]
            pack_folder = pack_folder or path
        else:
            break
        parts.pop()
    title = parts[-1] if parts and not is_neutral_folder(parts[-1]) else None
    return _Folders(
        season=season,
        season_folder=season_folder,
        title=title,
        title_folder="/".join(parts) if title is not None else pack_folder,
        pack_title=pack_title,
        extra=extra,
        part=part,
    )


def _split_show_title(value: str, latest_year: int) -> tuple[str, int | None]:
    parsed = parse_movie_name(value, latest_year=latest_year)
    return parsed.title, parsed.year


def _organized_parse(file: MediaFile, folders: _Folders) -> ParseResult | None:
    """What an already organized file says: ``Show/Season 01/Show S01E02 - Name``."""

    match = _ORGANIZED_EPISODE.match(file.pure.stem)
    if (
        match is None
        or folders.title is None
        or folders.season != int(match.group("season"))
        or name_key(decode_escapes(match.group("show")))
        != name_key(decode_escapes(folders.title))
    ):
        return None
    first = int(match.group("first"))
    last = int(match.group("last") or first)
    if not first <= last < first + 20:
        return None
    title = match.group("title")
    return replace(
        parse_video_path(file.pure.name),
        season=folders.season,
        episodes=tuple(range(first, last + 1)),
        absolute_episode=None,
        absolute_episodes=(),
        title_hint=decode_escapes(title) if title else None,
    )


def _taken_episodes(kept: Iterable[str]) -> dict[tuple[str, int, int], str]:
    """Episodes that an organized file already holds, although it was skipped."""

    taken: dict[tuple[str, int, int], str] = {}
    for path in kept:
        video = MediaFile(path, 0, 0, 0)
        info = _read_folders(video)
        parse = _organized_parse(video, info)
        if parse is None or parse.season is None or info.title_folder is None:
            continue
        for number in parse.episodes:
            key = (path_identity(info.title_folder), parse.season, number)
            taken[key] = video.pure.name
    return taken


def _episode_parse(file: MediaFile, folders: _Folders) -> tuple[ParseResult, bool]:
    """Episode numbers from the filename, with a season folder filling the gap."""

    parse = parse_video_path(file.pure.name)
    if parse.title_hint is None and (digits := _NUMBER_TITLE.search(file.pure.stem)):
        parse = replace(parse, title_hint=digits.group("title"))
    if parse.season is not None and parse.episodes:
        return parse, True
    if folders.season is not None:
        number = parse.absolute_episode
        title_hint = parse.title_hint
        leading = _LEADING_EPISODE.match(file.pure.stem)
        marked = _MARKED_EPISODE.search(file.pure.stem)
        if number is None and leading is None and marked is not None:
            leading = marked  # "Show Ep 05 'Name'"
        # In "05 - 13 Stitches" the first number is the episode, unless it is
        # the show itself, as in "24 - 05".
        numbered_first = name_key(parse.series_hint or "").isdigit() and name_key(
            parse.series_hint or ""
        ) != name_key(folders.title or "")
        if number is None or numbered_first:
            if leading is not None:
                number = int(leading.group("episode"))
                rest = file.pure.stem[leading.end() :].strip(" ._-")
                name = parse_movie_name(rest, latest_year=0).title if rest else ""
                title_hint = name.strip(" '\"") or None
        if number:
            # The show engine decides from the provider catalog whether such a
            # number counts within the season, so it stays a season-bound hint.
            return (
                replace(
                    parse,
                    season=folders.season,
                    episodes=(number,),
                    absolute_episode=number,
                    title_hint=title_hint,
                ),
                False,
            )
    return parse, False


def _looks_like_episode(
    file: MediaFile,
    parse: ParseResult,
    strong: bool,
    folders: _Folders,
    context: str | None,
    movie: MovieName,
) -> bool:
    stem = file.pure.stem
    if re.search(r"(?i)(?<![a-z0-9])s\d{1,4}[ ._-]*e\d{1,4}", stem):
        return True
    if strong:
        return not (has_year_after_number(stem) and context != SHOWS)
    if context == MOVIES:
        return False
    numbered = (
        parse.absolute_episode is not None
        or bool(parse.absolute_episodes)
        or parse.special_episode is not None
        or parse.episode_date is not None
    )
    if folders.season is None and not numbered and folders.title is not None:
        # A movie's own release folder that ended up among the shows.
        above = parse_movie_name(folders.title, latest_year=movie.year or 0)
        if (
            movie.year is not None
            and movie.has_release_tags
            and above.has_release_tags
            and (name_key(above.title), above.year)
            == (name_key(movie.title), movie.year)
        ):
            return False
        # "Show - The Movie/Show - The Movie [2002].mkv" inside the show's folder.
        if (
            movie.year is not None
            and above.year is None
            and len(file.pure.parts) > 3
            and name_key(above.title) == name_key(movie.title)
            and parse.season is None
        ):
            return False
    if context == SHOWS or folders.season is not None:
        return True
    if movie.year is None and _ONLY_SEASON.search(stem):
        return True
    if parse.episode_date is not None:
        return True
    return movie.year is None and (
        parse.absolute_episode is not None
        or bool(parse.absolute_episodes)
        or parse.special_episode is not None
    )


def _show_title(
    file: MediaFile,
    folders: _Folders,
    parse: ParseResult,
    latest_year: int,
) -> tuple[str, int | None] | None:
    hint = (
        (clean_title(parse.series_hint), parse.year)
        if parse.series_hint is not None
        else None
    )
    folder = (
        _split_show_title(folders.title, latest_year)
        if folders.title is not None
        and re.search(r"(?i)s\d{1,4}[ ._-]*e\d", folders.title) is None
        else None
    )
    pack = (
        _split_show_title(folders.pack_title, latest_year)
        if folders.pack_title is not None
        else None
    )
    chosen: tuple[str, int | None] | None
    if folders.pack_title is None and folders.season is not None and folder is not None:
        chosen = folder  # "Show Name/Season 1/..." names the show outright.
    else:
        # A folder such as "Show.Name.S01E02.720p-GROUP" usually spells the show
        # out when the file inside it is called "sn.s01e02.mkv".
        nested = (
            parse_video_path(folders.title + ".mkv")
            if folders.title is not None and folder is None
            else None
        )
        release = (
            (clean_title(nested.series_hint), nested.year)
            if nested is not None and nested.series_hint is not None
            else None
        )
        chosen = pack or release or hint or folder
    if chosen is None or not chosen[0]:
        return None
    if chosen[1] is None:
        for other in (folder, pack, hint):
            if (
                other is not None
                and other[1] is not None
                and name_key(other[0]) == name_key(chosen[0])
            ):
                return other
    return chosen


def _movie_name(
    file: MediaFile,
    folders: _Folders,
    videos_in_folder: int,
    context: str | None,
    latest_year: int,
) -> tuple[MovieName, str | None] | None:
    """The movie a file is, and the source folder that belongs to it alone."""

    base, part = strip_part(file.pure.stem)
    if part is not None and re.search(r"(?i)part|pt", file.pure.stem[len(base) :]):
        # "Deathly Hallows Part 1" is a title unless a year came first.
        if parse_movie_name(base, latest_year=latest_year).year is None:
            base, part = file.pure.stem, None
    own = replace(
        parse_movie_name(base, latest_year=latest_year), part=part or folders.part
    )
    if folders.title is not None:
        above = parse_movie_name(folders.title, latest_year=latest_year)
        same = name_key(above.title) == name_key(own.title)
        if above.year is not None and (
            (own.year is None and (same or videos_in_folder == 1))
            or (own.year == above.year and (same or videos_in_folder == 1))
        ):
            name = replace(
                above,
                provider_tag=above.provider_tag or own.provider_tag,
                label=own.label or above.label,
                part=own.part,
                has_release_tags=own.has_release_tags or above.has_release_tags,
            )
            return name, folders.title_folder
        if own.year is None and videos_in_folder == 1 and above.has_release_tags:
            return replace(above, part=own.part), folders.title_folder
        if same and videos_in_folder == 1:
            return own, folders.title_folder
    if own.year is None and not own.has_release_tags and context != MOVIES:
        return None
    if not name_key(own.title):
        return None
    alone = folders.title_folder if videos_in_folder == 1 else None
    return own, alone


# --------------------------------------------------------------------------
# Choosing destinations


def _place_movies(
    movies: Iterable[_Movie],
) -> tuple[list[_Placement], list[LeftAlone]]:
    placements: list[_Placement] = []
    left: list[LeftAlone] = []
    groups: dict[tuple[str, str, int | None], list[_Movie]] = defaultdict(list)
    for movie in movies:
        groups[(movie.prefix, name_key(movie.name.title), movie.name.year)].append(
            movie
        )
    for group in groups.values():
        spellings = Counter(movie.name.title for movie in group)
        title = max(spellings, key=lambda value: (spellings[value], value))
        tag = next(
            (m.name.provider_tag for m in group if m.name.provider_tag is not None),
            None,
        )
        folder = replace(group[0].name, title=title, provider_tag=tag).folder_name
        title_folder = _join(group[0].prefix, folder)
        # Files that would share a name are copies of the same version.
        versions: dict[str, list[_Movie]] = defaultdict(list)
        for movie in group:
            label = movie.name.label if _keeps_label(movie, group) else None
            stem = f"{folder} - {label}" if label else folder
            if movie.name.part is not None:
                stem = f"{stem}-part{movie.name.part}"
            extension = movie.file.pure.suffix.casefold()
            destination = _join(title_folder, stem) + extension
            if tag is not None and len(group) == 1:
                # The ID only has to be in the folder name.
                plain = replace(group[0].name, title=title, provider_tag=None)
                bare = plain.folder_name + stem[len(folder) :]
                if (movie.file.folder, movie.file.pure.stem) == (title_folder, bare):
                    destination = movie.file.path
            versions[destination].append(movie)
        by_stem: dict[str, list[tuple[str, _Movie]]] = defaultdict(list)
        for destination, candidates in versions.items():
            for movie in candidates:
                by_stem[destination.rpartition(".")[0]].append((destination, movie))
        for candidates_here in by_stem.values():
            winner = _best_copy(
                [(destination, movie.file) for destination, movie in candidates_here]
            )
            for destination, movie in candidates_here:
                if movie.file is not winner:
                    left.append(
                        LeftAlone(movie.file.path, f"another copy of {folder} is kept")
                    )
                    continue
                placements.append(
                    _Placement(
                        kind=MOVIES,
                        title=folder,
                        file=movie.file,
                        destination=destination,
                        title_folder=title_folder,
                        source_folder=movie.folder,
                        note=(
                            None
                            if movie.name.year is not None or tag is not None
                            else "no year in the name, so check that Jellyfin "
                            "picks the right movie"
                        ),
                    )
                )
    return placements, left


def _keeps_label(movie: _Movie, group: list[_Movie]) -> bool:
    """Label a file when it is one of several versions, or a special one."""

    label = movie.name.label
    if label is None:
        return False
    others = {other.name.label for other in group if other is not movie}
    return bool(others - {label}) or re.sub(r"\d+p", "", label).strip() != ""


def _best_copy(
    candidates: list[tuple[str, MediaFile]], organized: frozenset[str] = frozenset()
) -> MediaFile:
    """Prefer a file already in place or organized, then resolution, then size."""

    def rank(item: tuple[str, MediaFile]) -> tuple[object, ...]:
        destination, file = item
        quality = parse_release_quality(file.path)
        return (
            destination == file.path,
            file.path in organized,
            quality.resolution or 0,
            quality.remux,
            file.size,
            quality.revision_rank,
            [-ord(character) for character in file.path],
        )

    return max(candidates, key=rank)[1]


def _episode_token(season: int, episodes: tuple[int, ...]) -> str:
    token = f"S{season:02d}E{episodes[0]:02d}"
    if len(episodes) > 1:
        token += f"-E{episodes[-1]:02d}"
    return token


def _contiguous(episodes: tuple[int, ...]) -> bool:
    return episodes == tuple(range(episodes[0], episodes[0] + len(episodes)))


def _episode_title(parse: ParseResult) -> str | None:
    if parse.title_hint is None:
        return None
    title = parse_movie_name(parse.title_hint, latest_year=0).title
    if not name_key(title) or re.fullmatch(r"(?:19|20)\d{2}", title):
        return None  # A lone year is the release's, not a title.
    if set(name_key(title).split()) <= _RELEASE_WORDS:
        return None
    return title


def _episode_destination(
    title_folder: str,
    season: int,
    episodes: tuple[int, ...],
    episode_title: str | None,
    extension: str,
) -> str:
    show = PurePosixPath(title_folder).name
    stem = f"{show} {_episode_token(season, episodes)}"
    parts = (episode_title or "").split(" + ")
    while len(parts) > 1 and len(f"{stem} - {' + '.join(parts)}") > MAX_COMPONENT:
        parts.pop()  # Whole titles read better than half of the last one.
    if any(character.isalnum() for character in "".join(parts)):
        stem = f"{stem} - {' + '.join(parts)}"
    return f"{title_folder}/Season {season:02d}/{safe_name(stem)}{extension}"


class _ShowPlanner:
    """Look up each show once, then name its episodes."""

    def __init__(
        self,
        provider: MetadataProvider,
        progress: Callable[[int, int, str], None] | None,
    ) -> None:
        self.provider = provider
        self.progress = progress
        self.overrides = load_overrides()
        self.placements: list[_Placement] = []
        self.left: list[LeftAlone] = []
        self.candidates: dict[tuple[str, int, tuple[int, ...]], list[_Candidate]]
        self.candidates = defaultdict(list)
        self.winners: list[_Candidate] = []
        self.organized: set[str] = set()
        self.taken: dict[tuple[str, int, int], str] = {}

    def place(self, episodes: list[_Episode]) -> None:
        self.organized = {
            episode.show_folder
            for episode in episodes
            if episode.organized and episode.show_folder
        }
        groups = _group_shows(episodes)
        for index, group in enumerate(groups, start=1):
            if self.progress is not None:
                self.progress(index, len(groups), group[0].title)
            self._place_show(group)
        # Differently spelled folders can turn out to be one show, so copies are
        # compared only once every folder has been read.
        for (_, season, numbers), candidates in self.candidates.items():
            self._keep_best(_episode_token(season, numbers), candidates)
        self._drop_overlaps()

    def _resolve(
        self, key: str, title: str, parses: list[ParseResult]
    ) -> ShowResolution | None:
        """The one provider show these files belong to, or None if unsure."""

        def attempt(source_key: str, evidence: list[ParseResult]) -> ShowResolution:
            return resolve_show_group_with_provider(
                source_key, evidence, self.overrides, self.provider
            )

        found = attempt(key, parses)
        if found.show is not None and not _drops_words(title, found.show.title):
            return found
        # File names lose punctuation the provider keeps, as in "Its" or
        # "Marvels". Accept a title that differs only in that.
        same = {
            show.identity.key: show
            for show in self.provider.search_shows(title).shows
            if _compact(show.title) == _compact(title)
        }
        if len(same) != 1:
            return None
        (show,) = same.values()
        retitled = [replace(parse, series_hint=show.title) for parse in parses]
        found = attempt(safe_name(show.title), retitled)
        if found.show is None or found.show.provider_identity != show.identity:
            return None
        return found

    def _records(
        self, group: list[_Episode], title: str, year: int | None
    ) -> tuple[CanonicalShow | None, dict[str, PlanRecord]]:
        """Run the show engine over tidy virtual paths for this one show."""

        key = f"{safe_name(title)} ({year})" if year is not None else safe_name(title)
        sources: list[SourceFile] = []
        classifications = {}
        for index, episode in enumerate(group):
            season = episode.parse.season
            folder = f"{key}/Season {season:02d}" if season is not None else key
            virtual = f"{folder}/{index}/{episode.file.pure.name}"
            classification = classify_extra(virtual)
            parse = replace(
                episode.parse, series_hint=title, series_aliases=(), year=year
            )
            classifications[virtual] = replace(classification, parse=parse)
            sources.append(
                SourceFile(
                    relative_path=virtual,
                    extension=episode.file.pure.suffix.casefold(),
                    fingerprint=episode.file.fingerprint,
                )
            )
        resolution = self._resolve(
            key,
            title,
            [classifications[source.relative_path].parse for source in sources],
        )
        if resolution is None:
            return None, {}
        records = _plan_resolved_group(
            tuple(sources),
            classifications,
            resolution,
            self.provider,
            DestinationPolicy(),
            self.overrides,
        )
        by_virtual = {record.source.relative_path: record for record in records}
        return resolution.show, {
            episode.file.path: by_virtual[source.relative_path]
            for episode, source in zip(group, sources, strict=True)
        }

    def _parent_show(
        self, group: list[_Episode], title: str
    ) -> tuple[ProviderShow, dict[str, ProviderEpisode]] | None:
        """The longer show a sub-series belongs to, going by episode titles.

        "Pokemon Master Journeys" is one season of "Pokémon". The first words must
        name the show, and nearly all episode titles must be found in it.
        """

        titled = {
            episode.file.path: own
            for episode in group
            if (own := _episode_title(episode.parse)) and " " in own
        }
        words = title.split()
        if len(set(titled.values())) < 3:
            return None
        for size in range(len(words) - 1, 0, -1):
            start = _compact(" ".join(words[:size]))
            shows = {
                show.identity.key: show
                for show in self.provider.search_shows(" ".join(words[:size])).shows
                if _compact(show.title) == start
            }
            if len(shows) != 1:
                continue
            (show,) = shows.values()
            catalog = [
                episode
                for episode in self.provider.episode_catalog(show.identity).episodes
                if episode.number
            ]
            by_title: dict[str, list[ProviderEpisode]] = defaultdict(list)
            for entry in catalog:
                by_title[_compact(entry.title)].append(entry)
            found = {
                path: by_title[_compact(own)][0]
                for path, own in titled.items()
                if len(by_title[_compact(own)]) == 1
            }
            if len(found) >= 3 and len(found) >= 0.8 * len(group):
                self._add_near_titles(group, titled, catalog, found)
                return show, found
        return None

    @staticmethod
    def _add_near_titles(
        group: list[_Episode],
        titled: Mapping[str, str],
        catalog: Iterable[ProviderEpisode],
        found: dict[str, ProviderEpisode],
    ) -> None:
        """Place a slightly different title where its neighbours' numbers point."""

        shifts: dict[int | None, set[tuple[int, int]]] = defaultdict(set)
        for episode in group:
            match = found.get(episode.file.path)
            if match is not None and match.number and episode.parse.episodes:
                shifts[episode.parse.season].add(
                    (match.season, match.number - episode.parse.episodes[0])
                )
        numbered = {(entry.season, entry.number): entry for entry in catalog}
        for episode in group:
            path, shift = episode.file.path, shifts[episode.parse.season]
            if path in found or path not in titled or len(shift) != 1:
                continue
            if len(episode.parse.episodes) != 1:
                continue
            ((season, offset),) = shift
            entry = numbered.get((season, episode.parse.episodes[0] + offset))
            if entry is not None and not _titles_differ(titled[path], entry.title):
                found[path] = entry

    def _renumbered(
        self,
        group: list[_Episode],
        parent: tuple[ProviderShow, dict[str, ProviderEpisode]],
    ) -> list[_Episode]:
        """The group with its parent show's numbers; other files stay in place."""

        show, found = parent
        kept: list[_Episode] = []
        for episode in group:
            entry = found.get(episode.file.path)
            if entry is None or entry.number is None:
                self.left.append(
                    LeftAlone(
                        episode.file.path,
                        f"couldn't tell which episode of {show.title} this is",
                    )
                )
                continue
            parse = replace(
                episode.parse,
                season=entry.season,
                episodes=(entry.number,),
                absolute_episode=None,
                absolute_episodes=(),
                title_hint=entry.title,
            )
            kept.append(
                replace(
                    episode,
                    title=show.title,
                    year=show.year,
                    parse=parse,
                    strong=True,
                    show_folder=None,
                )
            )
        return kept

    def _place_show(self, group: list[_Episode]) -> None:
        title, year = group[0].title, next((e.year for e in group if e.year), None)
        show, records = self._records(group, title, year)
        loose = [episode for episode in group if not episode.organized]
        if show is None and (parent := self._parent_show(loose, title)) is not None:
            if organized := [episode for episode in group if episode.organized]:
                self._place_show(organized)
            title, year = parent[0].title, parent[0].year
            group = self._renumbered(loose, parent)
            show, records = self._records(group, title, year)
        name = f"{show.title if show else title}"
        show_year = show.year if show is not None and show.year is not None else year
        if show_year is not None and f"({show_year})" not in name:
            name = f"{name} ({show_year})"
        name = safe_name(name)
        title_folder = _join(group[0].prefix, name)
        if show_year is not None and not any(e.organized for e in group):
            title_folder = self._existing_folder(title_folder, show_year)
            name = PurePosixPath(title_folder).name

        for episode in group:
            record = records.get(episode.file.path)
            season: int | None = None
            numbers: tuple[int, ...] = ()
            episode_title = _episode_title(episode.parse)
            confirmed = record is not None and bool(record.provider_episodes)
            differs = renumbered = False
            if episode.organized:
                self._place_organized(show, episode, record, name, title_folder)
                continue
            if record is not None and record.provider_episodes:
                season = record.provider_episodes[0].season
                numbers = tuple(e.number for e in record.provider_episodes if e.number)
                titles = [e.title for e in record.provider_episodes if e.title]
                found_title = " + ".join(dict.fromkeys(titles)) or None
                differs = _titles_differ(episode_title, found_title)
                if not differs:
                    episode_title = found_title
            elif show is not None and (
                by_title := self._find_by_title(show, episode, episode_title)
            ):
                season = by_title[0].season
                numbers = tuple(e.number for e in by_title if e.number)
                episode_title = " + ".join(e.title for e in by_title)
                confirmed = renumbered = True
            elif (
                record is not None
                and record.status is TerminalStatus.SUSPICIOUS
                and not (episode.strong and episode.parse.season == 0)
            ):
                self.left.append(
                    LeftAlone(
                        episode.file.path,
                        self._misfit(show, episode, episode_title, name),
                    )
                )
                continue
            elif episode.strong or (
                # Without a catalog, a high number in a season folder may count
                # from the start of the show instead.
                show is None
                and episode.season_folder is not None
                and episode.parse.episodes[:1] < (100,)
            ):
                season, numbers = episode.parse.season, episode.parse.episodes
            if season is None or not numbers or not _contiguous(numbers):
                self.left.append(
                    LeftAlone(
                        episode.file.path,
                        f"couldn't tell which episode of {name} this is"
                        if show is not None or show_year is not None
                        else f"couldn't tell which {name} this is; try adding the "
                        f'year to its folder name, like "{name} (1999)"',
                    )
                )
                continue
            destination = _episode_destination(
                title_folder,
                season,
                numbers,
                episode_title,
                episode.file.pure.suffix.casefold(),
            )
            if not confirmed:
                destination = _current_name(
                    episode.file,
                    destination,
                    f"{name} {_episode_token(season, numbers)}",
                )
            self._offer(
                season,
                numbers,
                _Candidate(
                    episode=episode,
                    destination=destination,
                    title=name,
                    title_folder=title_folder,
                    note=(
                        "the TV database has another title for this number"
                        if differs
                        else "numbered by its title"
                        if renumbered
                        else _episode_note(season, confirmed)
                    ),
                ),
            )

    def _existing_folder(self, folder: str, year: int) -> str:
        """The folder this show already has under a longer name, if any.

        "Show (2023)" belongs in "Show - The Long Subtitle (2023)".
        """

        start = f"{folder.removesuffix(f' ({year})')} - ".casefold()
        longer = [
            other
            for other in self.organized
            if other.casefold().startswith(start) and other.endswith(f" ({year})")
        ]
        taken = folder.casefold() in {other.casefold() for other in self.organized}
        return longer[0] if len(longer) == 1 and not taken else folder

    def _numbered(self, show: CanonicalShow) -> list[ProviderEpisode]:
        identity = show.provider_identity
        if identity is None:
            return []
        catalog = self.provider.episode_catalog(identity)
        return [entry for entry in catalog.episodes if entry.number]

    def _find_by_title(
        self, show: CanonicalShow, episode: _Episode, title: str | None
    ) -> tuple[ProviderEpisode, ...]:
        """The episodes a file holds going by its title, when its number is off.

        Two short cartoons in one file often count as one episode in the file's
        name and as two in the TV database.
        """

        own = _title_letters(title or "")
        if len(own) < 5:
            return ()
        season = episode.parse.season
        numbered = {
            (entry.season, entry.number): entry
            for entry in self._numbered(show)
            if season is None or entry.season == season
        }
        scores: list[tuple[float, tuple[ProviderEpisode, ...]]] = []
        for start, number in numbered:
            run: list[ProviderEpisode] = []
            for step in range(3):
                entry = numbered.get((start, (number or 0) + step))
                if entry is None:
                    break
                run.append(entry)
                titles = [entry.title for entry in run]
                orders = {" ".join(titles), " ".join(reversed(titles))}
                score = max(_title_score(title or "", order) for order in orders)
                scores.append((score, tuple(run)))
        scores.sort(key=lambda item: item[0], reverse=True)
        if not scores:
            return ()
        best, found = scores[0]
        second = scores[1][0] if len(scores) > 1 else 0.0
        sure = second < 1 if best == 1 else best >= 0.87 and second <= best - 0.05
        return found if sure else ()

    def _misfit(
        self,
        show: CanonicalShow | None,
        episode: _Episode,
        title: str | None,
        name: str,
    ) -> str:
        """Say what doesn't fit, when the number belongs to another title."""

        season, numbers = episode.parse.season, episode.parse.episodes
        if show is not None and title is not None and season is not None:
            for entry in self._numbered(show):
                if (entry.season, entry.number) == (season, next(iter(numbers), None)):
                    token = _episode_token(season, numbers[:1])
                    return f'{token} of {name} is "{entry.title}", not "{title}"'
        return f"its number, date, or title doesn't fit {name}"

    def _place_organized(
        self,
        show: CanonicalShow | None,
        episode: _Episode,
        record: PlanRecord | None,
        name: str,
        title_folder: str,
    ) -> None:
        """Keep an organized file's number and title; only its show may change."""

        season, numbers = episode.parse.season, episode.parse.episodes
        assert season is not None
        title = episode.parse.title_hint
        found = (
            [(e.season, e.number, e.title) for e in record.provider_episodes]
            if record is not None
            else []
        )
        wanted = [(season, number) for number in numbers]
        matches = [entry[:2] for entry in found] == wanted
        cut = is_cut_name(episode.file.pure.stem)
        if cut and not matches and show is not None:
            found = [
                (entry.season, entry.number, entry.title)
                for entry in self._numbered(show)
                if (entry.season, entry.number) in wanted
            ]
            matches = len(found) == len(wanted)
        if (title is None or cut) and matches:
            title = " + ".join(dict.fromkeys(entry[2] for entry in found if entry[2]))
        destination = _episode_destination(
            title_folder,
            season,
            numbers,
            title,
            episode.file.pure.suffix.casefold(),
        )
        if (
            episode.parse.title_hint is not None
            and PurePosixPath(destination).parent.as_posix() == episode.file.folder
            and (not has_escapes(episode.file.pure.stem) or (cut and not matches))
        ):
            destination = episode.file.path
        self._offer(
            season,
            numbers,
            _Candidate(episode, destination, name, title_folder, None),
        )

    def _offer(
        self, season: int, numbers: tuple[int, ...], candidate: _Candidate
    ) -> None:
        candidate.numbers = tuple((season, number) for number in numbers)
        key = (path_identity(candidate.title_folder), season, numbers)
        self.candidates[key].append(candidate)

    def _keep_best(self, token: str, candidates: list[_Candidate]) -> None:
        winner = _best_copy(
            [(c.destination, c.episode.file) for c in candidates],
            frozenset(c.episode.file.path for c in candidates if c.episode.organized),
        )
        best = next(c for c in candidates if c.episode.file is winner)
        for candidate in candidates:
            episode = candidate.episode
            if episode.file is not winner:
                own, kept = (_episode_title(c.episode.parse) for c in (candidate, best))
                self.left.append(
                    LeftAlone(
                        episode.file.path,
                        f"{candidate.title} {token} is already another file, "
                        "with a different title"
                        if _titles_differ(own, kept)
                        else f"another copy of {candidate.title} {token} is kept",
                    )
                )
                continue
            self.winners.append(candidate)

    def _drop_overlaps(self) -> None:
        """Keep ``S01E01-E02`` from joining a folder that has ``S01E01``."""

        claimed = dict(self.taken)
        for candidate in sorted(
            self.winners,
            key=lambda c: (not c.episode.organized, len(c.numbers), c.destination),
        ):
            episode = candidate.episode
            keys = [
                (path_identity(candidate.title_folder), season, number)
                for season, number in candidate.numbers
            ]
            other = next((claimed[key] for key in keys if key in claimed), None)
            if other is not None and not episode.organized:
                self.left.append(
                    LeftAlone(
                        episode.file.path,
                        f"part of it is already there as {other}",
                    )
                )
                continue
            name = PurePosixPath(candidate.destination).name
            claimed.update(dict.fromkeys(keys, name))
            self.placements.append(
                _Placement(
                    kind=SHOWS,
                    title=candidate.title,
                    file=episode.file,
                    destination=candidate.destination,
                    title_folder=candidate.title_folder,
                    source_folder=episode.show_folder,
                    note=candidate.note,
                    numbers=candidate.numbers,
                )
            )


def _episode_note(season: int, confirmed: bool) -> str | None:
    if not confirmed:
        return "named from the file only"
    if season >= 1900:
        return "seasons are numbered by year, so Jellyfin may not find its details"
    return None


def _titles_differ(own: str | None, found: str | None) -> bool:
    """Whether a file's title is clearly not the one its number stands for."""

    if own is None or found is None:
        return False
    mine, theirs = (
        {word for word in name_key(title).split() if word not in _SMALL_WORDS}
        for title in (own, found)
    )
    return (
        len(mine) > 1
        and not mine & theirs
        and SequenceMatcher(None, _compact(own), _compact(found)).ratio() < 0.5
    )


def _title_letters(title: str) -> str:
    words = name_key(title).split()
    return "".join(word for word in words if word not in {"a", "an", "the"})


def _title_score(own: str, found: str) -> float:
    """How alike two titles are, with 1 for the same words."""

    mine, theirs = _title_letters(own), _title_letters(found)
    if mine == theirs:
        return 1.0
    last = [name_key(title).split()[-1:] for title in (own, found)]
    if last[0] != last[1] and any(word.isdigit() for words in last for word in words):
        return 0.0  # "Part 1" is not "Part 2".
    matcher = SequenceMatcher(None, mine, theirs)
    if matcher.real_quick_ratio() < 0.8 or matcher.quick_ratio() < 0.8:
        return 0.0
    return matcher.ratio()


def _compact(title: str) -> str:
    return name_key(title).replace(" ", "")


def _drops_words(asked: str, found: str) -> bool:
    """Whether a match ignores part of the name, as "Alpha" for "Alpha Beta"."""

    asked_words, found_words = name_key(asked).split(), name_key(found).split()
    extra = asked_words[len(found_words) :]
    return (
        asked_words[: len(found_words)] == found_words
        and bool(extra)
        and not all(word in _COUNTRY_WORDS or word.isdigit() for word in extra)
    )


def _current_name(file: MediaFile, destination: str, stem: str) -> str:
    """Keep a file that already has this episode's name, title included.

    Without the provider there is no better title, so an organized file must
    not be renamed just because a later run could not look it up.
    """

    folder = PurePosixPath(destination).parent.as_posix()
    current = file.pure.stem
    if (file.folder == folder or file.folder.endswith(f"/{folder}")) and (
        current == stem or current.startswith(f"{stem} - ")
    ):
        return f"{folder}/{file.pure.name}"
    return destination


def _group_shows(episodes: list[_Episode]) -> list[list[_Episode]]:
    years: dict[tuple[str, str], set[int]] = defaultdict(set)
    for episode in episodes:
        if episode.year is not None:
            years[(episode.prefix, name_key(episode.title))].add(episode.year)
    groups: dict[tuple[str, str, int | None], list[_Episode]] = defaultdict(list)
    for episode in episodes:
        key = (episode.prefix, name_key(episode.title))
        year = episode.year
        if year is None and len(years[key]) == 1:
            year = next(iter(years[key]))
        groups[(*key, year)].append(episode)
    return [
        groups[key] for key in sorted(groups, key=lambda k: (k[0], k[1], k[2] or 0))
    ]


# --------------------------------------------------------------------------
# Files that go with a video


def _subtitle_suffix(stem: str) -> str:
    """Language and flags at the end of a loose subtitle name, as ``.en.sdh``."""

    language: str | None = None
    flags: list[str] = []
    for token in re.split(r"[ ._()\[\]-]+", stem.casefold()):
        if token in _SUBTITLE_FLAGS and token not in flags:
            flags.append(token)
        elif token in _LANGUAGES:
            language = _LANGUAGES[token]
        elif token in _LANGUAGE_CODES and len(token) == 3:
            language = token
    last = re.split(r"[ ._()\[\]-]+", stem.casefold())[-1]
    if language is None and last in _LANGUAGE_CODES:
        language = last
    return "".join(f".{value}" for value in (language, *flags) if value)


class _Companions:
    """Match subtitles, artwork, and metadata files to the videos they serve."""

    def __init__(self, scan: FolderScan) -> None:
        self.by_folder: dict[str, list[MediaFile]] = defaultdict(list)
        for file in scan.others:
            self.by_folder[file.folder].append(file)
        self.subfolders: dict[str, set[str]] = defaultdict(set)
        for folder in self.by_folder:
            parts = PurePosixPath(folder).parts
            for size in range(1, len(parts) + 1):
                parent = "/".join(parts[: size - 1]) or "."
                self.subfolders[parent].add("/".join(parts[:size]))
        self.videos_by_folder: dict[str, list[MediaFile]] = defaultdict(list)
        for video in scan.videos:
            self.videos_by_folder[video.folder].append(video)
        self.used: set[str] = set()

    def _owns(self, video: MediaFile, file: MediaFile) -> bool:
        """Whether ``video`` has the longest stem that starts this file's name."""

        stem = file.pure.name.casefold()

        def starts(candidate: MediaFile) -> bool:
            head = candidate.pure.stem.casefold()
            return stem.startswith(head) and stem[len(head) : len(head) + 1] in set(
                ". _-"
            )

        return starts(video) and not any(
            starts(other) and len(other.pure.stem) > len(video.pure.stem)
            for other in self.videos_by_folder[video.folder]
        )

    def _subtitle_folders(self, folder: str) -> list[str]:
        return sorted(
            child
            for child in self.subfolders[folder]
            if is_subtitle_folder(PurePosixPath(child).name)
        )

    def for_video(self, placement: _Placement) -> list[Move]:
        video = placement.file
        base = placement.destination[: -len(video.pure.suffix)]
        only_video = all(
            other is video or extra_from_filename(other.pure.stem) is not None
            for other in self.videos_by_folder[video.folder]
        )
        moves: list[Move] = []
        loose: list[MediaFile] = []
        for file in self.by_folder[video.folder]:
            extension = file.pure.suffix.casefold()
            if extension not in _SUBTITLES | _IMAGES | {".nfo"}:
                continue
            if self._owns(video, file):
                rest = file.pure.stem[len(video.pure.stem) :]
                if rest.casefold() == video.pure.suffix.casefold():
                    rest = ""  # "Movie.mkv.nfo" belongs to "Movie.mkv".
                if extension in _SUBTITLES:
                    rest = _exact_subtitle_suffix(rest)
                moves.append(Move(file, f"{base}{rest}{extension}"))
            elif extension in _SUBTITLES and only_video:
                loose.append(file)
        for folder in self._subtitle_folders(video.folder):
            for file in self.by_folder[folder]:
                if file.pure.suffix.casefold() not in _SUBTITLES:
                    continue
                if self._owns(video, file):
                    rest = _exact_subtitle_suffix(
                        file.pure.stem[len(video.pure.stem) :]
                    )
                    moves.append(Move(file, f"{base}{rest}{file.pure.suffix.lower()}"))
                elif only_video:
                    loose.append(file)
            for child in sorted(self.subfolders[folder]):
                if PurePosixPath(child).name.casefold() == video.pure.stem.casefold():
                    loose.extend(
                        file
                        for file in self.by_folder[child]
                        if file.pure.suffix.casefold() in _SUBTITLES
                    )
        moves.extend(self._loose_subtitles(loose, base, moves))
        self.used.update(move.source.path for move in moves)
        return moves

    @staticmethod
    def _loose_subtitles(
        files: list[MediaFile], base: str, taken_by: list[Move]
    ) -> list[Move]:
        taken = {path_identity(move.destination) for move in taken_by}
        stems: dict[tuple[str, str], list[MediaFile]] = defaultdict(list)
        for file in files:
            # An .idx and .sub pair shares one stem and must keep sharing it.
            stems[(file.folder, file.pure.stem)].append(file)
        moves: list[Move] = []
        for (_, stem), members in sorted(stems.items()):
            suffix = _subtitle_suffix(stem)
            number = 1
            while True:
                extra = "" if number == 1 else f".{number}"
                names = [
                    f"{base}{extra}{suffix}{file.pure.suffix.casefold()}"
                    for file in members
                ]
                if not any(path_identity(name) in taken for name in names):
                    break
                number += 1
            taken.update(path_identity(name) for name in names)
            moves.extend(
                Move(file, name) for file, name in zip(members, names, strict=True)
            )
        return moves

    def for_title(self, placement: _Placement) -> list[Move]:
        """Posters and metadata in a folder that belongs to one movie or show."""

        folder = placement.source_folder
        if folder is None:
            return []
        moves = []
        for file in self.by_folder[folder]:
            name = file.pure.name.casefold()
            wanted = is_show_level_file(name) and name != "tvshow.nfo"
            if placement.kind == MOVIES:
                wanted = wanted or name == "movie.nfo"
            else:
                wanted = (
                    wanted
                    or name == "tvshow.nfo"
                    or (
                        file.pure.suffix.casefold() in _IMAGES
                        and _SEASON_ARTWORK.match(file.pure.stem) is not None
                    )
                )
            if wanted and file.path not in self.used:
                self.used.add(file.path)
                moves.append(Move(file, f"{placement.title_folder}/{name}"))
        return moves


def _exact_subtitle_suffix(rest: str) -> str:
    """Keep what follows the video name, spelled the way Jellyfin reads it."""

    if not rest:
        return ""
    tokens = [token for token in re.split(r"[ ._-]+", rest) if token]
    return "".join(f".{_LANGUAGES.get(token.casefold(), token)}" for token in tokens)


# --------------------------------------------------------------------------
# Putting it together


def _join(*parts: str) -> str:
    return "/".join(part for part in parts if part)


class _Planner:
    def __init__(
        self,
        source_root: Path,
        destination_root: Path,
        provider: MetadataProvider,
        progress: Callable[[int, int, str], None] | None,
        latest_year: int,
        keep: Mapping[str, str],
    ) -> None:
        self.keep = keep
        self.source_root = source_root
        self.destination_root = destination_root
        self.provider = provider
        self.progress = progress
        self.latest_year = latest_year
        self.layout = _Layout(source_root, destination_root)
        self.left: list[LeftAlone] = []

    def _wrong_library(self, file: MediaFile, kind: str) -> None:
        library = self.destination_root.name
        what = "a movie" if kind == MOVIES else "a TV episode"
        self.left.append(
            LeftAlone(
                file.path,
                f"it looks like {what}, but {library} holds the other kind; "
                "use --to to pick a folder for both",
            )
        )

    def _sort_videos(
        self, scan: FolderScan
    ) -> tuple[list[_Movie], list[_Episode], list[tuple[MediaFile, _Folders, str]]]:
        movies: list[_Movie] = []
        episodes: list[_Episode] = []
        extras: list[tuple[MediaFile, _Folders, str]] = []
        folders = {video.path: _read_folders(video) for video in scan.videos}
        mains: Counter[str | None] = Counter()
        for video in scan.videos:
            info = folders[video.path]
            if info.extra is None and extra_from_filename(video.pure.stem) is None:
                base, _ = strip_part(video.pure.stem)
                part_of = info.part is not None or base != video.pure.stem
                mains[info.title_folder] += 0 if part_of else 1
        for video in scan.videos:
            info = folders[video.path]
            context = self.layout.context(video)
            movie = parse_movie_name(video.pure.stem, latest_year=self.latest_year)
            organized = _organized_parse(video, info)
            parse, strong = (
                (organized, True) if organized else _episode_parse(video, info)
            )
            extra = info.extra or extra_from_filename(video.pure.stem)
            stored = False
            if extra is None and not strong:
                parse, stored = self._stored_parse(video, info, parse)
                strong = stored
            if extra is not None and (not strong or is_creditless(video.pure.stem)):
                extras.append((video, info, extra))
                continue
            if stored or _looks_like_episode(
                video, parse, strong, info, context, movie
            ):
                half = _HALF_EPISODE.search(video.pure.stem)
                if half is not None and organized is None:
                    self.left.append(
                        LeftAlone(
                            video.path,
                            f"it's only part of an episode ({half.group('half')}), "
                            "which Jellyfin can't number",
                        )
                    )
                    continue
                self._add_episode(
                    episodes, video, info, parse, strong, organized is not None
                )
                continue
            named = _movie_name(
                video,
                info,
                max(1, mains[info.title_folder]),
                context,
                self.latest_year,
            )
            if named is None:
                self.left.append(
                    LeftAlone(video.path, "couldn't tell what movie or show this is")
                )
                continue
            prefix = self.layout.prefix(video, MOVIES)
            if prefix is None:
                self._wrong_library(video, MOVIES)
                continue
            movies.append(_Movie(video, prefix, named[0], named[1]))
        return movies, episodes, extras

    def _stored_parse(
        self, video: MediaFile, info: _Folders, parse: ParseResult
    ) -> tuple[ParseResult, bool]:
        """Find a missing episode number in the title inside the video.

        In "Show.S02.1080p.mkv" the name gives only the season. The stored title
        counts only when it names the same show and season.
        """

        season = parse.season if parse.season is not None else info.season
        if season is None and (only := _ONLY_SEASON.search(video.pure.stem)):
            season = int(only.group("season"))
        if (
            season is None
            or parse.episodes
            or parse.absolute_episode is not None
            or parse.absolute_episodes
            or parse.special_episode is not None
            or parse.episode_date is not None
        ):
            return parse, False
        text = stored_title(self.source_root / video.path)
        show = _show_title(video, info, parse, self.latest_year)
        if text is None or show is None:
            return parse, False
        inside = parse_video_path(re.sub(r"[/\\]", " ", text) + ".mkv")
        if (
            inside.season != season
            or not inside.episodes
            or inside.series_hint is None
            or _compact(_split_show_title(inside.series_hint, self.latest_year)[0])
            != _compact(show[0])
        ):
            return parse, False
        return replace(
            parse,
            season=season,
            episodes=inside.episodes,
            title_hint=inside.title_hint,
        ), True

    def _leave_spares(
        self, episodes: list[_Episode], in_torrents: Iterable[str]
    ) -> list[_Episode]:
        """Drop spare copies that sit beside a copy that a torrent uses.

        Moving only the spare would split one episode off from its show.
        """

        def key(folder: str, title: str, parse: ParseResult) -> tuple[object, ...]:
            numbers = parse.episodes or parse.absolute_episodes
            if not numbers and parse.absolute_episode is not None:
                numbers = (parse.absolute_episode,)
            return folder, name_key(title), parse.season, numbers

        staying: dict[tuple[object, ...], str] = {}
        for path in in_torrents:
            video = MediaFile(path, 0, 0, 0)
            info = _read_folders(video)
            parse, _ = _episode_parse(video, info)
            title = _show_title(video, info, parse, self.latest_year)
            if title is not None:
                staying[key(video.folder, title[0], parse)] = video.pure.name
        moving: list[_Episode] = []
        for episode in episodes:
            own = key(episode.file.folder, episode.title, episode.parse)
            if own[-1] and own in staying and not episode.organized:
                self.left.append(
                    LeftAlone(
                        episode.file.path,
                        f"it's another copy of {staying[own]}, which stays in place",
                    )
                )
            else:
                moving.append(episode)
        return moving

    def _add_episode(
        self,
        episodes: list[_Episode],
        video: MediaFile,
        info: _Folders,
        parse: ParseResult,
        strong: bool,
        organized: bool,
    ) -> None:
        title = _show_title(video, info, parse, self.latest_year)
        if title is None:
            self.left.append(
                LeftAlone(video.path, "couldn't tell which show this belongs to")
            )
            return
        prefix = self.layout.prefix(video, SHOWS)
        if prefix is None:
            self._wrong_library(video, SHOWS)
            return
        folder_title = (
            _split_show_title(info.title, self.latest_year)[0] if info.title else ""
        )
        episodes.append(
            _Episode(
                file=video,
                prefix=prefix,
                title=title[0],
                year=title[1],
                parse=parse,
                strong=strong,
                season_folder=info.season_folder,
                show_folder=(
                    info.title_folder
                    if name_key(folder_title) == name_key(title[0])
                    else None
                ),
                organized=organized,
            )
        )

    def _place_extras(
        self,
        extras: list[tuple[MediaFile, _Folders, str]],
        placements: list[_Placement],
    ) -> list[_Placement]:
        """Extras follow the one movie or show whose folder they sit in."""

        owners: dict[str, set[tuple[str, str, str]]] = defaultdict(set)
        for placement in placements:
            for folder in {placement.file.folder, placement.source_folder or ""}:
                if folder:
                    owners[folder].add(
                        (placement.kind, placement.title, placement.title_folder)
                    )
        by_name: dict[str, set[tuple[str, str, str]]] = defaultdict(set)
        for placement in placements:
            if placement.kind == SHOWS:
                title = _split_show_title(placement.title, self.latest_year)[0]
                by_name[name_key(title)].add(
                    (placement.kind, placement.title, placement.title_folder)
                )
        placed: list[_Placement] = []
        for video, info, folder in extras:
            found = owners.get(info.title_folder or video.folder, set())
            if not found:
                # Its episodes may have moved out of the release folder before.
                named = _show_title(
                    video, info, parse_video_path(video.pure.name), self.latest_year
                )
                found = by_name.get(name_key(named[0]), set()) if named else set()
            if len(found) != 1:
                self.left.append(
                    LeftAlone(video.path, "couldn't tell which title this extra is for")
                )
                continue
            kind, title, title_folder = next(iter(found))
            name = safe_name(video.pure.stem) + video.pure.suffix.casefold()
            placed.append(
                _Placement(
                    kind=kind,
                    title=title,
                    file=video,
                    destination=f"{title_folder}/{folder}/{name}",
                    title_folder=title_folder,
                    source_folder=None,
                )
            )
        return placed

    def _fit(self, destination: str) -> str | None:
        """Shorten an episode title that would make the path too long."""

        room = MAX_FULL_PATH - len(str(self.destination_root)) - 1
        if len(destination) <= room:
            return destination
        path = PurePosixPath(destination)
        head, dash, tail = path.stem.rpartition(" - ")
        keep = len(path.stem) - (len(destination) - room)
        if not dash or not tail or keep < len(head):
            return None
        whole = path.stem[: keep + 1].rpartition(" + ")[0]
        stem = whole if len(whole) > len(head) else shorten(path.stem, keep)
        return path.with_name(f"{stem}{path.suffix}").as_posix()

    def _same_file(self, move: Move) -> bool:
        """A move that changes nothing a case-blind filesystem would notice."""

        source = self.source_root / move.source.path
        destination = self.destination_root / move.destination
        if source == destination:
            return True
        try:
            return path_identity(str(source)) == path_identity(
                str(destination)
            ) and os.path.samefile(source, destination)
        except OSError:
            return False

    def _movable(self, file: MediaFile) -> bool:
        """Whether the move engine can address this name exactly as stored."""

        if "\\" in file.path or re.match(r"[A-Za-z]:", file.path):
            return False
        composed = unicodedata.normalize("NFC", file.path)
        return composed == file.path or os.path.lexists(self.source_root / composed)

    def _device(self, destination: str) -> int | None:
        current = self.destination_root / destination
        while True:
            try:
                return os.stat(current).st_dev
            except OSError:
                if current == current.parent:
                    return None
                current = current.parent

    def _finish(
        self, placements: list[_Placement], companions: _Companions
    ) -> tuple[list[TitleMove], int]:
        """Check every destination and attach the files that go along."""

        taken: set[str] = set()
        moves: list[TitleMove] = []
        in_place = 0
        fitted: list[tuple[_Placement, Move, bool]] = []
        for placement in placements:
            destination = self._fit(placement.destination)
            if destination is None:
                self.left.append(
                    LeftAlone(placement.file.path, "its new path would be too long")
                )
                continue
            placement = replace(placement, destination=destination)
            move = Move(placement.file, destination)
            fitted.append((placement, move, self._same_file(move)))
        # Files already in place claim their names before anything new does.
        fitted.sort(key=lambda item: not item[2])
        for placement, move, same in fitted:
            key = path_identity(move.destination)
            problem = None
            if not same and not self._movable(placement.file):
                problem = "its name uses characters that can't be moved safely"
            elif key in taken:
                problem = "another file here would get the same name"
            elif not same and os.path.lexists(self.destination_root / move.destination):
                problem = f"{move.destination} already exists"
            elif not same and self._device(move.destination) != move.source.device:
                problem = "it's on a different drive from the destination"
            if problem is not None:
                self.left.append(LeftAlone(placement.file.path, problem))
                continue
            taken.add(key)
            extra_moves = []
            for companion in (
                *companions.for_video(placement),
                *companions.for_title(placement),
            ):
                companion_key = path_identity(companion.destination)
                target = self.destination_root / companion.destination
                if (
                    companion_key in taken
                    or self._same_file(companion)
                    or os.path.lexists(target)
                    or len(str(target)) > MAX_FULL_PATH
                    or companion.source.device != move.source.device
                    or not self._movable(companion.source)
                ):
                    continue
                taken.add(companion_key)
                extra_moves.append(companion)
            if same:
                in_place += 1
                if not extra_moves:
                    continue
            moves.append(
                TitleMove(
                    kind=placement.kind,
                    title=placement.title,
                    video=move,
                    companions=tuple(extra_moves),
                    note=placement.note,
                )
            )
        return moves, in_place

    def _report_archives(
        self, archives: Iterable[str], placements: Iterable[_Placement]
    ) -> None:
        """List packed videos, telling apart those that were extracted before."""

        present: set[tuple[str, int | None, int | None]] = set()
        for placement in placements:
            name = parse_movie_name(placement.title, latest_year=self.latest_year)
            key = name_key(name.title)
            if placement.kind == MOVIES:
                present.add((key, None, name.year))
            present.update(
                (key, season, episode) for season, episode in placement.numbers
            )
        for path in archives:
            pure = PurePosixPath(path)
            extracted = False
            wanted: set[tuple[str, int | None, int | None]]
            for text in (pure.stem, pure.parent.name):
                parse = parse_video_path(f"{text}.mkv")
                if parse.season is not None and parse.episodes:
                    title = name_key(clean_title(parse.series_hint or ""))
                    wanted = {(title, parse.season, e) for e in parse.episodes}
                else:
                    movie = parse_movie_name(text, latest_year=self.latest_year)
                    if movie.year is None:
                        continue
                    wanted = {(name_key(movie.title), None, movie.year)}
                extracted = extracted or wanted <= present
            self.left.append(
                LeftAlone(
                    path,
                    "its video is already extracted"
                    if extracted
                    else "it's still packed, so extract it first",
                )
            )

    def run(self) -> OrganizePlan:
        scan = scan_folder(self.source_root, self.keep)
        if self.layout.source_kind is None and any(
            len(video.pure.parts) > 1
            and season_folder_number(video.pure.parts[0]) is not None
            for video in scan.videos
        ):
            raise OrganizeError(
                f"{self.source_root.name} looks like the folder of one show. "
                f"Point JMO at the folder above it: {self.source_root.parent}"
            )
        self.left.extend(LeftAlone(path, reason) for path, reason in scan.skipped)
        movies, episodes, extras = self._sort_videos(scan)
        episodes = self._leave_spares(episodes, scan.in_torrents)
        placements, left = _place_movies(movies)
        self.left.extend(left)
        shows = _ShowPlanner(self.provider, self.progress)
        shows.taken = _taken_episodes(scan.kept)
        shows.place(episodes)
        self.left.extend(shows.left)
        placements.extend(shows.placements)
        placements.extend(self._place_extras(extras, placements))
        self._report_archives(scan.packed, placements)
        moves, in_place = self._finish(placements, _Companions(scan))
        libraries = {
            kind: tuple(
                sorted(
                    {
                        PurePosixPath(p.title_folder).parent.as_posix()
                        for p in placements
                        if p.kind == kind
                    }
                )
            )
            for kind in (MOVIES, SHOWS)
        }
        return OrganizePlan(
            source_root=self.source_root,
            destination_root=self.destination_root,
            moves=tuple(
                sorted(
                    moves, key=lambda m: (m.kind, path_identity(m.video.destination))
                )
            ),
            already_placed=in_place,
            left_alone=tuple(
                sorted(self.left, key=lambda item: path_identity(item.path))
            ),
            library_folders=libraries,
        )


def build_organize_plan(
    source_root: Path,
    destination_root: Path,
    provider: MetadataProvider,
    *,
    progress: Callable[[int, int, str], None] | None = None,
    today: date | None = None,
    keep: Mapping[Path, str] | None = None,
) -> OrganizePlan:
    """Plan every move needed to turn ``source_root`` into Jellyfin libraries.

    ``keep`` names files and folders that must stay put, each with the reason.
    """

    latest_year = (today or date.today()).year + 1
    return _Planner(
        source_root,
        destination_root,
        provider,
        progress,
        latest_year,
        {_path_key(path): reason for path, reason in (keep or {}).items()},
    ).run()
