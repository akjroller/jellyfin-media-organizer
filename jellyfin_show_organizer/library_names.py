"""Read titles, years, and library folders out of messy file and folder names.

Everything here is pure string processing: no filesystem and no network. The
goal is a name Jellyfin can look up, so release tags are dropped and characters
that Windows forbids are replaced by readable ones instead of being encoded.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath

FIRST_FILM_YEAR = 1888

_MOVIE_LIBRARY_WORDS = frozenset({"movie", "movies", "film", "films"})
_SHOW_LIBRARY_NAMES = frozenset(
    {
        "anime",
        "cartoons",
        "series",
        "shows",
        "television",
        "tv",
        "tv series",
        "tv shows",
        "tvshows",
    }
)
# Words people put in front of a library name, such as "Kids Movies".
_LIBRARY_QUALIFIERS = frozenset(
    {
        "3d",
        "4k",
        "animated",
        "anime",
        "documentary",
        "family",
        "foreign",
        "hd",
        "kids",
        "my",
        "new",
        "old",
        "uhd",
    }
)
# Folders that say nothing about what is inside them.
_NEUTRAL_FOLDERS = frozenset(
    {
        "complete",
        "completed",
        "downloads",
        "download",
        "incoming",
        "jellyfin",
        "library",
        "media",
        "misc",
        "new",
        "new folder",
        "plex",
        "sort",
        "to sort",
        "torrents",
        "unsorted",
        "video",
        "videos",
    }
)
_SEASON_FOLDER = re.compile(
    r"^(?:season|series|staffel|saison|temporada|s)[ ._-]*(?P<season>\d{1,4})\b",
    re.IGNORECASE,
)
_NAMED_SEASON_FOLDER = re.compile(
    r"^(?P<title>.+?)[ ._\-(\[]+(?:season[ ._-]*|s)(?P<season>\d{1,2})"
    r"(?:[ ._-]*-[ ._-]*(?:season[ ._-]*|s)?\d{1,2})?(?=$|[ ._\-)\]])",
    re.IGNORECASE,
)
_SPECIALS_FOLDER = re.compile(r"^(?:specials?|season[ ._-]*0+)$", re.IGNORECASE)
_SUBTITLE_FOLDERS = frozenset({"sub", "subs", "subtitle", "subtitles"})
_EXTRA_FOLDERS = {
    "behind the scenes": "behind the scenes",
    "bonus": "extras",
    "bonus features": "extras",
    "clips": "clips",
    "deleted scenes": "deleted scenes",
    "extra": "extras",
    "extras": "extras",
    "featurette": "featurettes",
    "featurettes": "featurettes",
    "interviews": "interviews",
    "other": "other",
    "scenes": "scenes",
    "shorts": "shorts",
    "special features": "extras",
    "trailer": "trailers",
    "trailers": "trailers",
}
# Jellyfin's own filename endings for extras.
_EXTRA_SUFFIX = re.compile(
    r"(?:[ ._-](?P<trailer>trailer)|-(?P<kind>behindthescenes|clip|deleted|"
    r"deletedscene|extra|featurette|interview|other|scene|short))\d*$",
    re.IGNORECASE,
)
# Anime openings and endings without credits, as in "Show - NCOP1".
_CREDITLESS = re.compile(r"(?<![a-z0-9])nc(?:op|ed)[ ._-]*\d*[a-z]?(?![a-z0-9])", re.I)
_EXTRA_SUFFIX_FOLDERS = {
    "behindthescenes": "behind the scenes",
    "clip": "clips",
    "deleted": "deleted scenes",
    "deletedscene": "deleted scenes",
    "extra": "extras",
    "featurette": "featurettes",
    "interview": "interviews",
    "other": "other",
    "scene": "scenes",
    "short": "shorts",
    "trailer": "trailers",
}

_EDITIONS = (
    ("Directors Cut", r"director'?s[ ._-]+cut"),
    ("Extended", r"extended(?:[ ._-]+(?:cut|edition|version))?"),
    ("Theatrical", r"theatrical(?:[ ._-]+(?:cut|edition|version))?"),
    ("Final Cut", r"final[ ._-]+cut"),
    ("Ultimate Edition", r"ultimate[ ._-]+(?:cut|edition)"),
    ("Special Edition", r"special[ ._-]+edition"),
    ("Unrated", r"unrated"),
    ("Remastered", r"(?:4k[ ._-]+)?remastered"),
    ("IMAX", r"imax"),
)
# Editions can also be ordinary title words ("The Final Cut", "Unrated"), so
# they count only after a year or another release tag.
_EDITION = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    + "|".join(f"(?P<e{i}>{pattern})" for i, (_, pattern) in enumerate(_EDITIONS))
    + r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_RESOLUTION = re.compile(
    r"(?<![A-Za-z0-9])(?:(?P<lines>2160|1440|1080|720|576|540|480)[pi]"
    r"|(?P<uhd>4k|uhd)|\d{3,4}x(?P<height>\d{3,4}))(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SOURCE_TAG = re.compile(
    r"(?<![A-Za-z0-9])(?:blu[ ._-]?ray|b[dr][ ._-]?rip|bd[ ._-]?remux|remux|"
    r"web[ ._-]?dl|web[ ._-]?rip|hdtv|hd[ ._-]?rip|dvd[ ._-]?rip|dvd(?:scr|[59])|"
    r"x\.?26[45]|h\.?26[45]|hevc|xvid|divx|av1|10bit|aac\d?|ac3|e?ac3|ddp?5|dts|"
    r"truehd|atmos|hdr(?:10)?|yify|yts|proper|repack)(?![A-Za-z])",
    re.IGNORECASE,
)
_THREE_D = re.compile(
    r"(?<![A-Za-z0-9])3d(?:[ ._-]+(?P<layout>h?sbs|h?tab|ftab|fsbs|mvc))?"
    r"(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?<![A-Za-z0-9])(?P<year>(?:18|19|20)\d{2})(?![A-Za-z0-9])")
_BRACKETED_YEAR = re.compile(r"[(\[{](?P<year>(?:18|19|20)\d{2})[)\]}]")
_YEAR_RANGE = re.compile(r"(?:18|19|20)\d{2}\s*[-–]\s*(?:18|19|20)\d{2}")  # noqa: RUF001
_PART = re.compile(
    r"(?:(?<=[\])}])|[ ._-]+)[(\[]?(?P<kind>cd|dvd|part|pt|dis[ck])[ ._-]*"
    r"(?P<number>\d{1,2})[)\]]?$",
    re.IGNORECASE,
)
_PART_FOLDER = re.compile(r"^(?:cd|dvd|dis[ck])[ ._-]*(?P<number>\d{1,2})$", re.I)
_PROVIDER_ID = re.compile(
    r"[\[{(](?P<provider>imdb|tmdb|tvdb)(?:id)?[-= ](?P<value>tt\d+|\d+)[\]})]"
    r"|(?<![A-Za-z0-9])(?P<imdb>tt\d{7,9})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_LEADING_SITE = re.compile(
    r"^(?:\[[^\]]*\]|www\.[^ ]+\.[a-z]{2,6})[ ._-]*(?=\S)", re.IGNORECASE
)
_INITIALS = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]\.){3,}")
_SPACED_INITIALS = re.compile(r"(?<!\S)[A-Z](?: [A-Z]){2,}(?!\S)")
_TRAILING_ARTICLE = re.compile(r"^(?P<rest>.+), (?P<article>The|A|An)$", re.IGNORECASE)
# Only the characters that destination.py escapes, so "~2020" stays as it is.
_ESCAPE = re.compile(r"~(?:~|(?P<code>00(?:[01][0-9A-F]|2[02AEF]|3[ACEF]|5C|7C)))")
# "jmo apply" ends a name it had to shorten with a hash.
_CUT_NAME = re.compile(r"~h[0-9a-f]{10}$")
_WINDOWS_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com\d|lpt\d)(?=\.|$)", re.I)
MAX_COMPONENT = 180


@dataclass(frozen=True, slots=True)
class MovieName:
    """What one file or folder name says about a movie."""

    title: str
    year: int | None = None
    provider_tag: str | None = None
    label: str | None = None
    has_release_tags: bool = False
    part: int | None = None

    @property
    def folder_name(self) -> str:
        return safe_name(
            " ".join(
                value
                for value in (
                    self.title,
                    f"({self.year})" if self.year is not None else None,
                    self.provider_tag,
                )
                if value
            )
        )


def name_key(value: str) -> str:
    """A comparison key that ignores case, accents, and punctuation."""

    decomposed = unicodedata.normalize("NFKD", value.replace("&", " and "))
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    words = re.sub(r"['’`]", "", plain.casefold())  # noqa: RUF001
    return " ".join(re.findall(r"\w+", words.replace("_", " ")))


def path_identity(value: str) -> str:
    """Key under which two paths may be the same file on some filesystem."""

    return unicodedata.normalize("NFKC", value.replace("\\", "/")).casefold()


def shorten(text: str, room: int) -> str:
    """Cut a name to ``room`` characters, at the end of a word if possible."""

    if len(text) <= room:
        return text
    cut = text[:room]
    if not text[room].isspace() and " " in cut[room // 2 :]:
        cut = cut.rpartition(" ")[0]
    return cut.rstrip(" .-+")


def safe_name(value: str) -> str:
    """Make a readable name that Windows, macOS, and Linux all accept."""

    text = unicodedata.normalize("NFC", value)
    text = re.sub(r"\s*:\s+", " - ", text).replace(":", "-")
    text = text.replace('"', "'")
    text = re.sub(r"\s+[/\\|]\s*|[/\\|]\s+", " - ", text)
    text = re.sub(r"[/\\|]", "-", text)
    text = re.sub(r"(?<=\w)[?*]+(?=\w)", " ", text)
    text = re.sub(r"[<>?*\x00-\x1f]", "", text)
    text = shorten(re.sub(r"\s+", " ", text), MAX_COMPONENT).strip().rstrip(" .")
    if _WINDOWS_RESERVED.match(text):
        text = f"_{text}"
    return text or "Unknown"


def library_kind(folder: str) -> str | None:
    """``"movies"`` or ``"shows"`` when a folder name is a library, else None."""

    key = name_key(folder)
    if key in _SHOW_LIBRARY_NAMES:
        return "shows"
    words = key.split()
    if not words:
        return None
    if words[-1] in _MOVIE_LIBRARY_WORDS and all(
        word in _LIBRARY_QUALIFIERS for word in words[:-1]
    ):
        return "movies"
    for size in (1, 2):
        head, tail = words[:-size], " ".join(words[-size:])
        if (
            head
            and tail in _SHOW_LIBRARY_NAMES
            and all(word in _LIBRARY_QUALIFIERS for word in head)
        ):
            return "shows"
    return None


def is_neutral_folder(folder: str) -> bool:
    return name_key(folder) in _NEUTRAL_FOLDERS or library_kind(folder) is not None


def season_folder_number(folder: str) -> int | None:
    """Season number of a plain season folder such as ``Season 2`` or ``S02``."""

    if _SPECIALS_FOLDER.match(folder.strip()):
        return 0
    match = _SEASON_FOLDER.match(folder.strip())
    return int(match.group("season")) if match else None


def named_season_folder(folder: str) -> tuple[str, int] | None:
    """Title part and season of a folder such as ``Show.Name.S02.1080p``."""

    match = _NAMED_SEASON_FOLDER.match(folder.strip())
    if match is None:
        return None
    return match.group("title"), int(match.group("season"))


def is_subtitle_folder(folder: str) -> bool:
    return name_key(folder) in _SUBTITLE_FOLDERS


def extra_folder(folder: str) -> str | None:
    """Jellyfin's folder name for an extras folder, or None."""

    return _EXTRA_FOLDERS.get(name_key(folder))


def is_creditless(stem: str) -> bool:
    """Whether a file is an opening or ending such as ``Show - NCED1``."""

    match = _CREDITLESS.search(stem)
    return match is not None and match.start() > 0


def has_escapes(stem: str) -> bool:
    """Whether a name still has codes such as ``~003A``, or was cut short."""

    return _ESCAPE.search(stem) is not None or _CUT_NAME.search(stem) is not None


def is_cut_name(stem: str) -> bool:
    return _CUT_NAME.search(stem) is not None


def extra_from_filename(stem: str) -> str | None:
    """Jellyfin extras folder named by a filename ending such as ``-trailer``."""

    if is_creditless(stem):
        return "extras"
    match = _EXTRA_SUFFIX.search(stem)
    if match is None or match.start() == 0:
        return None
    return _EXTRA_SUFFIX_FOLDERS[
        (match.group("trailer") or match.group("kind")).casefold()
    ]


def part_folder_number(folder: str) -> int | None:
    match = _PART_FOLDER.match(folder.strip())
    return int(match.group("number")) if match else None


def has_year_after_number(stem: str) -> bool:
    """Whether a bracketed year marks ``10x10 (2018)`` as a title, not a code."""

    return _BRACKETED_YEAR.search(stem) is not None


def _without_leading_group(value: str) -> str:
    """Drop release-group and website prefixes such as ``[Group] Title``."""

    while (shorter := _LEADING_SITE.sub("", value, count=1)) != value:
        value = shorter
    return value


def decode_escapes(value: str) -> str:
    """Undo the ``~003A`` spelling ``jmo apply`` uses for unsafe characters."""

    return _ESCAPE.sub(
        lambda m: "~" if m.group("code") is None else chr(int(m.group("code"), 16)),
        value,
    )


def clean_title(value: str) -> str:
    """Turn ``the.big_lebowski`` style text into a readable title."""

    text = decode_escapes(unicodedata.normalize("NFC", value))
    text = _without_leading_group(text)
    separated = "." in text or "_" in text
    if "_" in text:
        text = text.replace("_", " ")
    if " " not in text.strip():
        initials = [match.span() for match in _INITIALS.finditer(text)]
        text = "".join(
            character
            if character != "." or any(a <= i < b for a, b in initials)
            else " "
            for i, character in enumerate(text)
        )
        for _, end in reversed(initials):
            text = f"{text[:end]} {text[end:]}"
        # One hyphen between capitals belongs to the name, as in "Spider-Man".
        if not separated and (text.count("-") > 1 or text == text.casefold()):
            text = text.replace("-", " ")
    text = re.sub(r"\s+", " ", text).strip(" -([{,~")
    text = _SPACED_INITIALS.sub(lambda m: m.group().replace(" ", ".") + ".", text)
    article = _TRAILING_ARTICLE.match(text)
    if article is not None:
        text = f"{article.group('article')} {article.group('rest')}"
    if text and text == text.casefold():
        text = " ".join(word[:1].upper() + word[1:] for word in text.split(" "))
    return text


def _find_year(text: str, limit: int, latest_year: int) -> re.Match[str] | None:
    ranges = [match.span() for match in _YEAR_RANGE.finditer(text)]

    def usable(match: re.Match[str]) -> bool:
        return FIRST_FILM_YEAR <= int(match.group("year")) <= latest_year and not any(
            start <= match.start() < end for start, end in ranges
        )

    bracketed = [m for m in _BRACKETED_YEAR.finditer(text) if usable(m) and m.start()]
    if bracketed:
        return bracketed[-1]
    plain = [
        m
        for m in _YEAR.finditer(text)
        if usable(m) and 0 < m.start() < limit and clean_title(text[: m.start()])
    ]
    return plain[-1] if plain else None


def _label(tail: str) -> str | None:
    """Edition, resolution, and 3D markers worth keeping in a movie filename."""

    parts: list[str] = []
    for match in _EDITION.finditer(tail):
        for index, (name, _) in enumerate(_EDITIONS):
            if match.group(f"e{index}") and name not in parts:
                parts.append(name)
    resolution = _RESOLUTION.search(tail)
    if resolution is not None:
        lines = resolution.group("lines") or (
            "2160" if resolution.group("uhd") else resolution.group("height")
        )
        parts.append(f"{lines}p")
    three_d = _THREE_D.search(tail)
    if three_d is not None:
        layout = three_d.group("layout")
        parts.append(f"3D {layout.upper()}" if layout else "3D")
    return " ".join(parts) or None


def _provider_tag(text: str) -> str | None:
    match = _PROVIDER_ID.search(text)
    if match is None:
        return None
    if match.group("imdb"):
        return f"[imdbid-{match.group('imdb').casefold()}]"
    provider = match.group("provider").casefold()
    value = match.group("value").casefold()
    if (provider == "imdb") != value.startswith("tt"):
        return None
    return f"[{provider}id-{value}]"


def strip_part(stem: str) -> tuple[str, int | None]:
    """Split ``Movie-cd2`` into its base name and part number."""

    match = _PART.search(stem)
    if match is None or match.start() == 0:
        return stem, None
    return stem[: match.start()], int(match.group("number"))


def parse_movie_name(name: str, *, latest_year: int) -> MovieName:
    """Read a movie title, year, and version from one file stem or folder name."""

    name = decode_escapes(name)
    provider_tag = _provider_tag(name)
    text = _without_leading_group(_PROVIDER_ID.sub(" ", name).strip())
    tags = [
        match
        for pattern in (_RESOLUTION, _SOURCE_TAG)
        for match in pattern.finditer(text)
        if match.start() > 0
    ]
    first_tag = min((match.start() for match in tags), default=len(text))
    year_match = _find_year(text, first_tag, latest_year)
    end = year_match.start() if year_match is not None else first_tag
    edition = _EDITION.search(text[:end])
    if (
        edition is not None
        and (tags or "cut" in edition.group().casefold())
        and name_key(text[: edition.start()]) not in {"", "a", "an", "the"}
    ):
        end = edition.start()
    three_d = _THREE_D.search(text)
    if three_d is not None and 0 < three_d.start() < end and (year_match or tags):
        end = three_d.start()
    tail = text[end:]
    # In "Show (BD 1080p)" the bracket opens before the first known tag.
    opened = re.sub(r"[\[({][^\])}]*$", "", text[:end])
    title = clean_title(opened if name_key(opened) else text[:end])
    if year_match is None and not tags:
        title = clean_title(text)
        tail = ""
    return MovieName(
        title=title,
        year=int(year_match.group("year")) if year_match is not None else None,
        provider_tag=provider_tag,
        label=_label(tail),
        has_release_tags=bool(tags),
    )


def is_sample(relative_path: str) -> bool:
    path = PurePosixPath(relative_path)
    return any(
        name_key(part) in {"sample", "samples"} for part in path.parts[:-1]
    ) or bool(re.search(r"(?:^|[ ._-])sample(?:$|[ ._-])", path.stem, re.IGNORECASE))
