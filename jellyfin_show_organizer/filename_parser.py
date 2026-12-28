from __future__ import annotations

import re
from dataclasses import replace
from datetime import date
from pathlib import PurePosixPath

from .destination import decode_sanitized_component
from .models import ParseResult
from .parenthetical_aliases import parenthetical_show_aliases

_LEADING_TAGS = re.compile(r"^(?:\[[^\]]+\][ ._-]*)+")
_TRAILING_YEAR = re.compile(r"(?:^|[\s(])(?P<year>(?:18|19|20|21)\d{2})\)?$")
_TVMAZE_ID = re.compile(r"(?i)(?:\[?tvmaze(?:[ ._-]?id)?[ ._-]?)(?P<id>\d+)\]?")
_SEASON_NUMBER = r"(?:\d{1,2}|(?:18|19|20|21)\d{2})"
# Long-running shows pass episode 999.  A four-digit number that could be a year
# counts as an episode only behind an explicit marker (``S01E1999``), and one
# without a separating dash must not be a bare video resolution either.
_LONG_EPISODE = r"(?!(?:18|19|20|21)\d{2})\d{4}"
_LONG_UNMARKED_EPISODE = rf"(?!1080|1440){_LONG_EPISODE}"
# A coordinate that starts with four digits can only continue with four digits,
# and a shorter one only with up to three, so ``S01E05-1080`` is not a range.
# Patterns using these name a four-digit first episode ``long``.
_EPISODE_START = r"(?P<episode>(?P<long>\d{4})|\d{1,3})(?!\d)"
# A bare continuation number (no ``E`` marker) directly attached to its
# separator (``E01-02``, ``E01&02``) is unambiguous.  It must never run into
# letters (``720p``, ``2nd``).
_TIGHT_BARE_EPISODE = rf"(?(long){_LONG_EPISODE}|\d{{1,3}})(?![\dA-Za-z])"
# Once whitespace separates the continuation (``S01E04 - 5 Years Gone``,
# ``S01E07 + 8 Mile``), an unpadded number followed by a word is far more
# likely to start the episode title than to name a second episode.  Zero-padded
# numbers (``S01E01 & 02 Title``) keep their episode meaning; an unpadded number
# is accepted only when no word follows it.
_SPACED_BARE_EPISODE = (
    rf"(?(long){_LONG_EPISODE}(?![\dA-Za-z])(?![ ._]*[^\W\d_])|"
    r"(?:0\d{1,2}(?![\dA-Za-z])|\d{1,3}(?![\dA-Za-z])(?![ ._]*[^\W\d_])))"
)
_SXE = re.compile(
    # ``S2024E0131`` is a month and day, not episode 131.
    r"(?i)(?!S\d{4}[ ._-]*E\d{4})"
    rf"S(?P<season>{_SEASON_NUMBER})[ ._-]*E{_EPISODE_START}"
    r"(?P<segment>[A-Za-z](?!\d))?"
    r"(?P<tail>(?:(?:[ ._-]*E\d{1,4}(?!\d))|"
    r"(?:[ &+,/-]+S\d{1,4}[ ._-]*E\d{1,4}(?!\d))|"
    r"(?:\s*[&+,][ &+,]*E\d{1,4}(?!\d))|"
    rf"(?:[&+,]+{_TIGHT_BARE_EPISODE})|"
    rf"(?:\s*[&+,][ &+,]*{_SPACED_BARE_EPISODE})|"
    r"(?:[ ._-]*-[ ._-]*E\d{1,4}(?!\d))|"
    rf"(?:[._]*-[._]*{_TIGHT_BARE_EPISODE})|"
    rf"(?:[ ._-]*-[ ._-]*{_SPACED_BARE_EPISODE}))*)"
)
_X_NOTATION_CHAIN = re.compile(
    rf"(?i)(?<!\d)(?P<season>\d{{1,2}})x(?!\d{{4}}[pi]){_EPISODE_START}"
    r"(?P<tail>(?:(?:\s*(?:&|and|,)\s*(?P=season)x\d{1,4}(?!\d))|"
    rf"(?:[&,]{_TIGHT_BARE_EPISODE})|"
    rf"(?:\s*(?:&|and|,)\s*{_SPACED_BARE_EPISODE})|"
    r"(?:\s*-\s*(?P=season)x\d{1,4}(?!\d))|"
    rf"(?:-{_TIGHT_BARE_EPISODE})|"
    rf"(?:\s+-\s+{_SPACED_BARE_EPISODE}))*)"
)
# ``S01E05 - 10``: a range, or an episode whose title is a number.
_SPACED_BARE_RANGE = re.compile(r"[ ._]*-[ ._]*(?P<last>\d{1,4})")
_EPISODE_WORD = re.compile(
    rf"(?i)(?<![A-Za-z0-9])episode[ ._-]*{_EPISODE_START}"
    r"(?P<segment>[A-Za-z])?"
    rf"(?:\s*[-&]\s*(?P<last>(?(long){_LONG_EPISODE}|\d{{1,3}})))?(?![A-Za-z0-9])"
)
_EPISODE_TOKEN = re.compile(
    r"(?i)(?<![A-Za-z0-9])Ep[ ._-]*(?P<episode>\d{1,4})"
    r"(?P<segment>[A-Za-z])?(?![A-Za-z0-9])"
)
_SPECIAL_NUMBERING = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?P<kind>OVA|OAD)[ ._-]*(?P<episode>\d{1,3})(?!\d)"
)
_EPISODE_DATE = re.compile(
    r"(?<!\d)(?P<year>(?:18|19|20|21)\d{2})[-._]"
    r"(?P<month>0[1-9]|1[0-2])[-._](?P<day>0[1-9]|[12]\d|3[01])(?!\d)"
)
_LEGACY_BRACKETED = re.compile(
    rf"(?i)^(?P<series>.+?)"
    rf"\[\s*season[ ._-]*(?P<season>{_SEASON_NUMBER})\s*\]"
    r"\s*\[\s*episod(?:e)?[ ._-]*(?P<episode>\d{1,4})"
    r"(?P<segment>[A-Za-z])?\s*\]"
)
_DUAL_ABSOLUTE_AFTER_SXE = re.compile(
    rf"^[ ._-]*(?:\((?P<paren>\d{{1,3}}|{_LONG_UNMARKED_EPISODE})\)|"
    rf"\[(?P<bracket>\d{{1,3}}|{_LONG_UNMARKED_EPISODE})\])(?=$|[ ._\-\[])"
)
_PARENTHESIZED_ABSOLUTE = re.compile(
    rf"^(?P<series>.+?)\s*\((?P<episode>\d{{1,3}}|{_LONG_UNMARKED_EPISODE})\)"
    r"(?=$|[ ._\-\[])"
)
_ABSOLUTE = re.compile(
    rf"^(?P<series>.+?)[ ._]+-[ ._]+(?P<episode>\d{{1,3}}|{_LONG_EPISODE})"
    r"(?:v\d+)?(?=$|[ ._\-\[(])"
)
_BARE_ABSOLUTE = re.compile(
    rf"^(?P<series>.+?)[ ._-]+(?P<episode>\d{{1,3}}|{_LONG_UNMARKED_EPISODE})"
    r"(?:v\d+)?(?=$|\s|[([])"
)
_TECH_SUFFIX = re.compile(
    r"(?i)(?:^|\s)(?:2160p|1080p|720p|576p|480p|webrip|web-dl|bluray|"
    r"bdrip|hdtv|dvdrip|remux|x264|x265|h264|h265|hevc|av1|aac|flac|"
    r"opus|synth|10bit|hi10)"
    r"(?=[\s._-]|$)"
)
_RELEASE_TAIL = re.compile(
    r"(?i)(?:^|[ ._\-\[(])(?:2160p|1080p|720p|576p|480p|webrip|web-dl|"
    r"bluray|bdrip|hdtv|dvdrip|remux|x264|x265|h264|h265|hevc|av1|aac|"
    r"flac|opus|10bit|hi10)(?=$|[ ._\-\])])"
)
_SEASON_NOISE = re.compile(
    rf"(?i)(?:^|[ ._\-\[(])(?:s(?:eason)?[ ._-]*(?P<season>{_SEASON_NUMBER}))"
    r"(?=$|[ ._\-\])])"
)
_SEASON_RANGE_TAIL = re.compile(
    r"(?i)^[ ._]*(?:[-&+,~]|to|and)[ ._]*(?:s|season)?[ ._]*\d"
)
_GENERIC_SEASON_DIR = re.compile(
    rf"(?i)^(?:season[ ._-]*|s)(?P<season>{_SEASON_NUMBER})$"
)
_SEASON_COLLECTION = re.compile(
    rf"(?i)^(?P<series>.+?)[ ._-]+(?:s|season[ ._-]*)(?P<season>{_SEASON_NUMBER})"
    r"(?=$|[ ._-])"
)
_SEASON_TOKEN_ANYWHERE = re.compile(
    rf"(?i)(?<![A-Za-z0-9])(?:s|season)[ ._-]*(?P<season>{_SEASON_NUMBER})(?!\d)"
)
_CHECKSUM = re.compile(r"(?i)(?:^|\s)[A-F0-9]{8}(?=$|\s)")
_UNBRACKETED_RELEASE_PREFIX = re.compile(r"^(?P<tag>[A-Za-z0-9]+)-(?P<series>.+)$")
_PACKED_SEASON_EPISODE = re.compile(
    r"(?i)^(?P<series>.+?)[ ._-]+(?P<packed>\d{3,4})(?=$|[ ._-])"
)


def _normalize_text(value: str) -> str:
    value = _LEADING_TAGS.sub("", value)
    value = re.sub(r"[\[\](){}]+", " ", value)
    value = value.replace("_", " ").replace(".", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip(" -_.[]()")


def _series_aliases(series: str | None, source: str) -> tuple[str, ...]:
    aliases = parenthetical_show_aliases(source)
    if series is None or not aliases:
        return ()
    combined = _normalize_text(" ".join(aliases))
    if _normalize_text(series).casefold() != combined.casefold():
        return ()
    return aliases


def _filename_series_aliases(series: str | None, stem: str) -> tuple[str, ...]:
    """Return a conservative folder/filename title pair.

    Some release trees use a shorthand folder (for example ``Dexters Lab``)
    while the file carries the full canonical title before a subtitle
    separator (``Dexter's Laboratory - Ego Trip``).  Treating that filename
    prefix as an alias is safe only when both spellings are retained: the
    resolver must find the same provider identity for both, otherwise the
    group remains unresolved.
    """

    if series is None or not series.strip():
        return ()
    separator = re.search(r"\s+-\s+", stem)
    if separator is None:
        return ()
    candidate, _year = _series_and_year(stem[: separator.start()])
    if candidate is None:
        return ()
    if _normalize_text(candidate).casefold() == _normalize_text(series).casefold():
        return ()
    if _SPECIAL_NUMBERING.search(candidate) is not None:
        return ()
    if len(re.findall(r"[^\W\d_]+", candidate, flags=re.UNICODE)) < 2:
        return ()
    return (series, candidate)


def _series_aliases_for_stem(
    series: str | None,
    source: str,
    stem: str,
) -> tuple[str, ...]:
    aliases = (
        *_series_aliases(series, source),
        *_filename_series_aliases(series, stem),
    )
    return tuple(dict.fromkeys(aliases))


def _series_and_year(value: str) -> tuple[str | None, int | None]:
    series = _normalize_text(value)
    if not series:
        return None, None

    # Release names commonly leave a separator immediately before a season
    # token (for example ``Show (2023) - S01``). Remove it before looking for
    # a trailing year so punctuation and release metadata do not become part
    # of the show identity.
    series = series.strip(" -_.[]()")

    release_match = _RELEASE_TAIL.search(series)
    if release_match is not None and release_match.start() > 0:
        series = series[: release_match.start()].strip(" -_.[]()")

    season_match = _SEASON_NOISE.search(series)
    if season_match is not None and season_match.start() > 0:
        series = series[: season_match.start()].strip(" -_.[]()")

    year_match = _TRAILING_YEAR.search(series)
    if year_match is None:
        return series or None, None

    year = int(year_match.group("year"))
    series = series[: year_match.start()].strip(" -_.[]()")
    return series or None, year


def _episode_list(first: int, tail: str) -> tuple[int, ...]:
    range_match = re.fullmatch(
        r"(?i)[ ._-]*-[ ._-]*(?:E|\d{1,2}x)?(?P<last>\d{1,4})", tail
    )
    if range_match is not None:
        last = int(range_match.group("last"))
        if first > 0 and first <= last and last - first <= 50:
            return tuple(range(first, last + 1))

    episodes = [first]
    # A compound token may repeat the season (``S03E21 & S03E22``) or use
    # compact x-notation (``3x21 & 3x22``).  Do not treat the repeated season
    # number as an episode coordinate.
    coordinate_matches = tuple(
        re.finditer(r"(?i)(?:S\d{1,4}\s*E|\d{1,2}x|E)\s*(\d{1,4})", tail)
    )
    for match in coordinate_matches:
        episode = int(match.group(1))
        if episode not in episodes:
            episodes.append(episode)
    remainder = tail
    for match in reversed(coordinate_matches):
        remainder = remainder[: match.start()] + remainder[match.end() :]
    for value in re.findall(r"\d{1,4}", remainder):
        episode = int(value)
        if episode not in episodes:
            episodes.append(episode)
    return tuple(episodes)


def _matched_episodes(match: re.Match[str]) -> tuple[tuple[int, ...], int]:
    """Return a coordinate's episodes and where its numbering ends.

    A spaced, unpadded number (``S01E05 - 10``) is as likely to be the episode
    title as the end of a range.  It counts as a range only when it names the
    very next episode; otherwise it is left for the title.
    """

    first = int(match.group("episode"))
    tail = match.group("tail")
    spaced = _SPACED_BARE_RANGE.fullmatch(tail)
    if spaced is not None and tail != f"-{spaced.group('last')}":
        last = spaced.group("last")
        if not last.startswith("0") and int(last) != first + 1:
            return (first,), match.start("tail")
    return _episode_list(first, tail), match.end()


def _dual_absolute_after_sxe(
    stem: str,
    end: int,
) -> tuple[int | None, int]:
    remainder = stem[end:]
    candidate = _DUAL_ABSOLUTE_AFTER_SXE.match(remainder)
    if candidate is None:
        return None, end

    trailing = remainder[candidate.end() :]
    if _DUAL_ABSOLUTE_AFTER_SXE.match(trailing) is not None:
        return None, end

    value = candidate.group("paren") or candidate.group("bracket")
    assert value is not None
    return int(value), end + candidate.end()


def _title_hint(stem: str, start: int) -> str | None:
    value = stem[start:]
    value = _TVMAZE_ID.sub(" ", value)
    value = _normalize_text(value)
    # A conjunction left over from a rejected episode continuation
    # (``S01E07 + 8 Mile``) is separator noise, not part of the title.
    value = value.lstrip(" &+,-")
    if not value:
        return None

    suffix = _TECH_SUFFIX.search(value)
    checksum = _CHECKSUM.search(value)
    cut_points = [match.start() for match in (suffix, checksum) if match is not None]
    if cut_points:
        value = value[: min(cut_points)].strip(" -_.[]()")
    return value or None


def _embedded_tvmaze_id(stem: str) -> int | None:
    match = _TVMAZE_ID.search(stem)
    return int(match.group("id")) if match is not None else None


def _episode_date_value(match: re.Match[str]) -> str | None:
    value = f"{match.group('year')}-{match.group('month')}-{match.group('day')}"
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _fallback_series(path: PurePosixPath) -> tuple[str | None, int | None]:
    if len(path.parts) < 2:
        return None, None

    for component in reversed(path.parts[:-1]):
        normalized = _normalize_text(component)
        if not normalized or _GENERIC_SEASON_DIR.fullmatch(normalized):
            continue
        # Release trees sometimes put an episode/special subtitle after the
        # show title in a directory name (``Show Name - OVA``). Keep the title
        # prefix as the primary hint; the filename alias path still preserves
        # the full component when it is useful evidence.
        separator = re.search(r"\s+-\s+", component)
        if separator is not None:
            prefix, _prefix_year = _series_and_year(component[: separator.start()])
            if (
                prefix is not None
                and len(re.findall(r"[^\W\d_]+", prefix, flags=re.UNICODE)) >= 2
            ):
                return prefix, _prefix_year
        series, year = _series_and_year(component)
        if series:
            return series, year
    return None, None


def _compact_parent_abbreviation_matches(compact: str, parent: str) -> bool:
    compact_tokens = re.findall(r"[A-Za-z0-9]+", _normalize_text(compact).casefold())
    parent_tokens = re.findall(r"[A-Za-z0-9]+", _normalize_text(parent).casefold())
    if len(compact_tokens) != 1 or not 2 <= len(parent_tokens) <= 5:
        return False
    if any(len(token) < 3 for token in parent_tokens):
        return False

    value = compact_tokens[0]
    solutions = 0

    def walk(token_index: int, offset: int, shortened: bool) -> None:
        nonlocal solutions
        if solutions > 1:
            return
        if token_index == len(parent_tokens):
            if offset == len(value) and shortened:
                solutions += 1
            return
        token = parent_tokens[token_index]
        remaining_tokens = len(parent_tokens) - token_index - 1
        max_length = min(len(token), len(value) - offset - 2 * remaining_tokens)
        for length in range(2, max_length + 1):
            piece = value[offset : offset + length]
            if token.startswith(piece):
                walk(
                    token_index + 1,
                    offset + length,
                    shortened or length < len(token),
                )

    walk(0, 0, False)
    return solutions == 1


def _season_collection_context(
    path: PurePosixPath,
    leaf_series: str | None,
    episode: int,
) -> tuple[str, int, int | None] | None:
    if leaf_series is None or episode <= 0:
        return None
    leaf_tokens = re.findall(r"[A-Za-z0-9]+", _normalize_text(leaf_series).casefold())
    if len(leaf_tokens) < 3:
        return None

    candidates: list[tuple[str, int, int | None]] = []
    for component in reversed(path.parts[:-1]):
        match = _SEASON_COLLECTION.search(component)
        if match is None:
            continue
        parent_series, parent_year = _series_and_year(match.group("series"))
        if parent_series is None:
            continue
        parent_tokens = re.findall(
            r"[A-Za-z0-9]+", _normalize_text(parent_series).casefold()
        )
        if len(parent_tokens) < 2:
            continue
        exact = leaf_tokens == parent_tokens
        one_suffix = (
            len(leaf_tokens) == len(parent_tokens) + 1
            and leaf_tokens[: len(parent_tokens)] == parent_tokens
            and len(leaf_tokens[-1]) >= 3
            and not leaf_tokens[-1].isdigit()
        )
        if not exact and not one_suffix:
            continue
        candidates.append((parent_series, int(match.group("season")), parent_year))

    unique = {
        (series.casefold(), season, year): (series, season, year)
        for series, season, year in candidates
    }
    if len(unique) != 1:
        return None
    return next(iter(unique.values()))


def _season_context_from_path(
    path: PurePosixPath, leaf_series: str | None
) -> tuple[str, int, int | None] | None:
    """Recover a season from a descriptive ancestor such as ``Show Season 2``.

    Some release folders put the season token in the middle of the title rather
    than using the canonical ``Show S02``/``Show Season 2`` prefix.  We only
    accept a context when the text before that token independently identifies
    the same series and all matching ancestors agree on one season.
    """

    if leaf_series is None:
        return None
    leaf_normalized = _normalize_text(leaf_series).casefold()
    candidates: list[tuple[str, int, int | None]] = []
    for component in reversed(path.parts[:-1]):
        match = _SEASON_TOKEN_ANYWHERE.search(component)
        if match is None:
            continue
        parent_series, parent_year = _series_and_year(component[: match.start()])
        if parent_series is None:
            continue
        if _normalize_text(parent_series).casefold() != leaf_normalized:
            continue
        candidates.append((parent_series, int(match.group("season")), parent_year))

    unique = {
        (series.casefold(), season, year): (series, season, year)
        for series, season, year in candidates
    }
    if len(unique) != 1:
        return None
    return next(iter(unique.values()))


def _filename_season(source: str) -> int | None:
    """Return the season named before the episode number (``Show S2 - 05``)."""

    normalized = _normalize_text(source)
    match = _SEASON_NOISE.search(normalized)
    if match is None or match.start() == 0:
        return None
    if _SEASON_RANGE_TAIL.match(normalized[match.end() :]) is not None:
        return None
    return int(match.group("season"))


def _folder_season(path: PurePosixPath, series: str | None) -> int | None:
    """Return the one season named by the folders above a file.

    ``Season 2`` and ``S02`` folders count, and so does ``Show Season 2`` when
    the text before the season is this file's show.  Folders that disagree, or
    that hold a range of seasons, name no single season.
    """

    seasons: set[int] = set()
    show = _normalize_text(series).casefold() if series is not None else None
    for component in path.parts[:-1]:
        match = _GENERIC_SEASON_DIR.fullmatch(_normalize_text(component))
        if match is None:
            match = _SEASON_TOKEN_ANYWHERE.search(component)
            if match is None:
                continue
            folder_series, _year = _series_and_year(component[: match.start()])
            if (
                show is None
                or folder_series is None
                or _normalize_text(folder_series).casefold() != show
                or _SEASON_RANGE_TAIL.match(component[match.end() :]) is not None
            ):
                continue
        seasons.add(int(match.group("season")))
    return next(iter(seasons)) if len(seasons) == 1 else None


def _with_season_evidence(
    result: ParseResult, path: PurePosixPath, source: str
) -> ParseResult:
    """Attach the season a bare episode number belongs to, when one is named.

    A season in the filename makes the number a season episode.  A season
    folder may also hold absolute numbers, so the number is then kept as both
    kinds of evidence and the provider catalog decides between them.
    """

    numbers = result.absolute_episodes
    if result.absolute_episode is not None:
        numbers = (result.absolute_episode,)
    if not numbers or min(numbers) <= 0:
        return result

    season = _filename_season(source)
    if season is None:
        season = _folder_season(path, result.series_hint)
        if season is None:
            return result
        if season > 0 and result.segment_hint is None:
            return replace(result, season=season, episodes=numbers)
    return replace(
        result,
        season=season,
        episodes=numbers,
        absolute_episode=None,
        absolute_episodes=(),
    )


def _parent_confirmed_prefixed_series(
    stem: str,
    path: PurePosixPath,
    match: re.Match[str],
) -> tuple[str, int | None] | None:
    """Strip one leading release token only when the parent proves the remainder."""

    if len(path.parts) < 2:
        return None
    parent = path.parts[-2]
    parent_match = _SXE.search(parent)
    if parent_match is None:
        return None

    file_episodes, _file_end = _matched_episodes(match)
    parent_episodes, _parent_end = _matched_episodes(parent_match)
    if (
        int(match.group("season")) != int(parent_match.group("season"))
        or file_episodes != parent_episodes
        or (match.group("segment") or None) != (parent_match.group("segment") or None)
    ):
        return None

    prefix = stem[: match.start()].strip(" ._-")
    prefixed = _UNBRACKETED_RELEASE_PREFIX.fullmatch(prefix)
    if prefixed is None:
        return None

    remainder_series, remainder_year = _series_and_year(prefixed.group("series"))
    parent_series, parent_year = _series_and_year(parent[: parent_match.start()])
    if remainder_series is None or parent_series is None:
        return None
    if (
        remainder_series.casefold() != parent_series.casefold()
        and not _compact_parent_abbreviation_matches(remainder_series, parent_series)
    ):
        return None
    if (
        remainder_year is not None
        and parent_year is not None
        and remainder_year != parent_year
    ):
        return None
    return parent_series, remainder_year if remainder_year is not None else parent_year


def _series_for_match(
    stem: str,
    path: PurePosixPath,
    match: re.Match[str],
) -> tuple[str | None, int | None]:
    series, year = _series_and_year(stem[: match.start()])
    embedded_in_token = match.start() > 0 and stem[match.start() - 1].isalnum()
    if series is None or embedded_in_token:
        fallback_series, fallback_year = _fallback_series(path)
        if fallback_series is not None:
            return fallback_series, fallback_year
    return series, year


def _bare_absolute_is_unambiguous(
    path: PurePosixPath,
    stem: str,
    match: re.Match[str],
) -> bool:
    if (
        re.search(
            rf"(?i)(?:^|[ ._-])(?:s|season)[ ._-]*{_SEASON_NUMBER}(?=$|[ ._-])",
            match.group("series"),
        )
        is not None
    ):
        return False

    remainder = stem[match.end() :]
    if re.match(
        r"(?i)^\s*[([]?\s*(?:2160p|1080p|720p|576p|480p|web-dl|webrip|"
        r"bluray|bdrip|hdtv|dvdrip|remux|x264|x265|h264|h265|hevc|av1|aac|"
        r"flac|opus|10bit|hi10)",
        remainder,
    ):
        return True

    explicit_series, _ = _series_and_year(match.group("series"))
    fallback_series, _ = _fallback_series(path)
    return (
        explicit_series is not None
        and fallback_series is not None
        and explicit_series.casefold() == fallback_series.casefold()
    )


def _packed_season_episode_context(
    path: PurePosixPath, stem: str, embedded_id: int | None
) -> ParseResult | None:
    match = _PACKED_SEASON_EPISODE.search(stem)
    if match is None:
        return None

    packed = match.group("packed")
    packed_value = int(packed)
    if 1800 <= packed_value <= 2199:
        return None

    leaf_series, leaf_year = _series_and_year(match.group("series"))
    if leaf_series is None:
        return None

    candidates: list[tuple[str, int, int, int | None]] = []
    for component in reversed(path.parts[:-1]):
        parent_match = _SEASON_COLLECTION.search(component)
        if parent_match is None:
            continue
        parent_series, parent_year = _series_and_year(parent_match.group("series"))
        if parent_series is None or parent_series.casefold() != leaf_series.casefold():
            continue
        season = int(parent_match.group("season"))
        season_text = str(season)
        if not packed.startswith(season_text):
            continue
        episode_text = packed[len(season_text) :]
        if len(episode_text) != 2:
            continue
        episode = int(episode_text)
        if episode <= 0:
            continue
        candidates.append((parent_series, season, episode, parent_year))

    unique = {
        (series.casefold(), season, episode, year): (series, season, episode, year)
        for series, season, episode, year in candidates
    }
    if len(unique) != 1:
        return None

    series, season, episode, parent_year = next(iter(unique.values()))
    return ParseResult(
        series_hint=series,
        season=season,
        episodes=(episode,),
        year=leaf_year if leaf_year is not None else parent_year,
        embedded_tvmaze_id=embedded_id,
        title_hint=_title_hint(stem, match.end()),
    )


def _ancestor_episode_context(path: PurePosixPath) -> ParseResult | None:
    candidates: list[ParseResult] = []
    for component in reversed(path.parts[:-1]):
        match = _SXE.search(component)
        if match is not None:
            source = component[: match.start()]
            series, year = _series_and_year(source)
            candidates.append(
                ParseResult(
                    series_hint=series,
                    series_aliases=_series_aliases_for_stem(series, source, component),
                    season=int(match.group("season")),
                    episodes=_matched_episodes(match)[0],
                    segment_hint=(match.group("segment") or None),
                    year=year,
                )
            )
            continue

        match = _X_NOTATION_CHAIN.search(component)
        if match is not None:
            source = component[: match.start()]
            series, year = _series_and_year(source)
            candidates.append(
                ParseResult(
                    series_hint=series,
                    series_aliases=_series_aliases_for_stem(series, source, component),
                    season=int(match.group("season")),
                    episodes=_matched_episodes(match)[0],
                    year=year,
                )
            )

    if len(candidates) != 1:
        return None
    return candidates[0]


def parse_video_path(relative_path: str) -> ParseResult:
    """Parse deterministic episode hints from one relative video path.

    Only path text is inspected. The parser performs no filesystem access and
    no provider or network calls. Ambiguous compact-number forms remain
    unresolved rather than being guessed.
    """

    normalized_path = relative_path.replace("\\", "/")
    path_parts = normalized_path.split("/")
    managed_layout = len(path_parts) >= 3 and re.fullmatch(
        rf"Season\s+{_SEASON_NUMBER}", path_parts[1], re.IGNORECASE
    )
    if managed_layout:
        path_parts = [decode_sanitized_component(part) for part in path_parts]
        normalized_path = "/".join(path_parts)
        # Canonical JMO names put the episode title after ``S01E01 -``.
        # If that title starts with a number (for example ``- 13 Stitches``),
        # the general release parser must not reinterpret it as an episode
        # range. Explicit ``-E02`` ranges remain valid and are untouched.
        path_parts[-1] = re.sub(
            rf"(?i)(S{_SEASON_NUMBER}E\d{{1,4}})\s*-\s*(?=\d)",
            r"\1 - #",
            path_parts[-1],
        )
        normalized_path = "/".join(path_parts)
    path = PurePosixPath(normalized_path)
    stem = path.stem
    embedded_id = _embedded_tvmaze_id(stem)

    match = _SXE.search(stem)
    if match is not None:
        source = stem[: match.start()]
        series, year = _series_for_match(stem, path, match)
        parent_confirmed = _parent_confirmed_prefixed_series(stem, path, match)
        if parent_confirmed is not None:
            series, year = parent_confirmed
        episodes, episodes_end = _matched_episodes(match)
        absolute_episode, title_start = _dual_absolute_after_sxe(stem, episodes_end)
        return ParseResult(
            series_hint=series,
            series_aliases=_series_aliases_for_stem(series, source, stem),
            season=int(match.group("season")),
            episodes=episodes,
            absolute_episode=absolute_episode,
            segment_hint=(match.group("segment") or None),
            year=year,
            embedded_tvmaze_id=embedded_id,
            title_hint=_title_hint(stem, title_start),
        )

    match = _X_NOTATION_CHAIN.search(stem)
    if match is not None:
        source = stem[: match.start()]
        series, year = _series_for_match(stem, path, match)
        episodes, episodes_end = _matched_episodes(match)
        return ParseResult(
            series_hint=series,
            series_aliases=_series_aliases_for_stem(series, source, stem),
            season=int(match.group("season")),
            episodes=episodes,
            year=year,
            embedded_tvmaze_id=embedded_id,
            title_hint=_title_hint(stem, episodes_end),
        )

    match = _LEGACY_BRACKETED.search(stem)
    if match is not None:
        source = match.group("series")
        series, year = _series_and_year(source)
        return ParseResult(
            series_hint=series,
            series_aliases=_series_aliases_for_stem(series, source, stem),
            season=int(match.group("season")),
            episodes=(int(match.group("episode")),),
            segment_hint=(match.group("segment") or None),
            year=year,
            embedded_tvmaze_id=embedded_id,
            title_hint=_title_hint(stem, match.end()),
        )

    match = _SPECIAL_NUMBERING.search(stem)
    if match is not None:
        source = stem[: match.start()]
        series, year = _series_for_match(stem, path, match)
        return ParseResult(
            series_hint=series,
            series_aliases=_series_aliases_for_stem(series, source, stem),
            special_kind=match.group("kind").casefold(),
            special_episode=int(match.group("episode")),
            year=year,
            embedded_tvmaze_id=embedded_id,
            title_hint=_title_hint(stem, match.end()),
        )

    date_match = _EPISODE_DATE.search(stem)
    if date_match is not None:
        episode_date = _episode_date_value(date_match)
        if episode_date is not None:
            source = stem[: date_match.start()]
            series, year = _series_for_match(stem, path, date_match)
            return ParseResult(
                series_hint=series,
                series_aliases=_series_aliases_for_stem(series, source, stem),
                episode_date=episode_date,
                year=year,
                embedded_tvmaze_id=embedded_id,
                title_hint=_title_hint(stem, date_match.end()),
            )

    match = _EPISODE_WORD.search(stem)
    if match is not None:
        source = stem[: match.start()]
        series, year = _series_for_match(stem, path, match)
        result = ParseResult(
            series_hint=series,
            series_aliases=_series_aliases_for_stem(series, source, stem),
            absolute_episode=(
                int(match.group("episode")) if match.group("last") is None else None
            ),
            absolute_episodes=(
                ()
                if match.group("last") is None
                else tuple(
                    range(int(match.group("episode")), int(match.group("last")) + 1)
                )
            ),
            segment_hint=(match.group("segment") or None),
            year=year,
            embedded_tvmaze_id=embedded_id,
            title_hint=_title_hint(stem, match.end()),
        )
        return _with_season_evidence(result, path, source)

    match = _EPISODE_TOKEN.search(stem)
    if match is not None:
        source = stem[: match.start()]
        series, year = _series_for_match(stem, path, match)
        fallback_series, fallback_year = _fallback_series(path)
        if (
            series is not None
            and fallback_series is not None
            and _normalize_text(series)
            .casefold()
            .startswith(_normalize_text(fallback_series).casefold() + " ")
        ):
            series = fallback_series
            if year is None:
                year = fallback_year
        episode = int(match.group("episode"))
        if episode > 0:
            season_context = _season_context_from_path(path, series)
            if season_context is not None:
                context_series, context_season, context_year = season_context
                return ParseResult(
                    series_hint=context_series,
                    season=context_season,
                    episodes=(episode,),
                    year=year if year is not None else context_year,
                    embedded_tvmaze_id=embedded_id,
                    title_hint=_title_hint(stem, match.end()),
                )
        # ``Ep00`` is commonly an OVA or other non-aired extra.  It is not a
        # positive regular episode coordinate, so retain the show identity but
        # leave the record unresolved for explicit review instead of inventing
        # a provider match.
        return ParseResult(
            series_hint=series,
            series_aliases=_series_aliases_for_stem(series, source, stem),
            year=year,
            embedded_tvmaze_id=embedded_id,
            title_hint=_title_hint(stem, match.end()),
        )

    packed_context = _packed_season_episode_context(path, stem, embedded_id)
    if packed_context is not None:
        return packed_context

    cleaned_stem = _TVMAZE_ID.sub(" ", stem)
    match = _PARENTHESIZED_ABSOLUTE.search(cleaned_stem)
    if match is not None:
        source = match.group("series")
        series, year = _series_and_year(source)
        result = ParseResult(
            series_hint=series,
            series_aliases=_series_aliases_for_stem(series, source, stem),
            absolute_episode=int(match.group("episode")),
            year=year,
            embedded_tvmaze_id=embedded_id,
            title_hint=_title_hint(cleaned_stem, match.end()),
        )
        return _with_season_evidence(result, path, source)

    match = _ABSOLUTE.search(cleaned_stem)
    if match is not None:
        source = match.group("series")
        series, year = _series_and_year(source)
        episode = int(match.group("episode"))
        season_context = _season_collection_context(path, series, episode)
        if season_context is not None:
            context_series, context_season, context_year = season_context
            return ParseResult(
                series_hint=context_series,
                season=context_season,
                episodes=(episode,),
                year=year if year is not None else context_year,
                embedded_tvmaze_id=embedded_id,
                title_hint=_title_hint(cleaned_stem, match.end()),
            )
        result = ParseResult(
            series_hint=series,
            series_aliases=_series_aliases_for_stem(series, source, stem),
            absolute_episode=episode,
            year=year,
            embedded_tvmaze_id=embedded_id,
            title_hint=_title_hint(cleaned_stem, match.end()),
        )
        return _with_season_evidence(result, path, source)

    match = _BARE_ABSOLUTE.search(cleaned_stem)
    if match is not None and _bare_absolute_is_unambiguous(path, cleaned_stem, match):
        source = match.group("series")
        series, year = _series_and_year(source)
        episode = int(match.group("episode"))
        season_context = _season_collection_context(path, series, episode)
        if season_context is not None:
            context_series, context_season, context_year = season_context
            return ParseResult(
                series_hint=context_series,
                season=context_season,
                episodes=(episode,),
                year=year if year is not None else context_year,
                embedded_tvmaze_id=embedded_id,
                title_hint=_title_hint(cleaned_stem, match.end()),
            )
        result = ParseResult(
            series_hint=series,
            series_aliases=_series_aliases_for_stem(series, source, stem),
            absolute_episode=episode,
            year=year,
            embedded_tvmaze_id=embedded_id,
            title_hint=_title_hint(cleaned_stem, match.end()),
        )
        return _with_season_evidence(result, path, source)

    context = _ancestor_episode_context(path)
    if context is not None:
        return ParseResult(
            series_hint=context.series_hint,
            series_aliases=context.series_aliases,
            season=context.season,
            episodes=context.episodes,
            absolute_episode=context.absolute_episode,
            segment_hint=context.segment_hint,
            year=context.year,
            embedded_tvmaze_id=embedded_id,
        )

    series, year = _fallback_series(path)
    return ParseResult(
        series_hint=series,
        series_aliases=_filename_series_aliases(series, stem),
        year=year,
        embedded_tvmaze_id=embedded_id,
    )
