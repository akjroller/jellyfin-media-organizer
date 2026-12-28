from __future__ import annotations

import os
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath

from .inventory import (
    UNSUPPORTED_VIDEO_EXTENSIONS,
    VIDEO_EXTENSIONS,
    AuthorizedShowsRoot,
)
from .models import SourceFile, SourceFingerprint
from .paths import is_link

SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"})
IGNORED_ADJACENT_EXTENSIONS = frozenset(
    {
        ".nfo",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".gif",
        ".bmp",
        ".tif",
        ".tiff",
    }
)
# Jellyfin's episode-level local files: "<video filename>.nfo" for metadata and
# "<video filename>-thumb.<image>" for the episode image. Series files are
# planned separately at the show folder level. Season files stay ignored.
EPISODE_METADATA_EXTENSION = ".nfo"
EPISODE_THUMBNAIL_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
)
EPISODE_THUMBNAIL_SUFFIX = "-thumb"
# Jellyfin's documented series-level local files.  Only files sitting directly
# in a top-level source show folder are considered; season folders are not.
SHOW_METADATA_NAMES = frozenset({"tvshow.nfo"})
SHOW_IMAGE_STEMS = frozenset(
    {
        "art",
        "backdrop",
        "background",
        "banner",
        "clearlogo",
        "cover",
        "fanart",
        "folder",
        "landscape",
        "logo",
        "poster",
        "show",
        "thumb",
    }
)
_RELEASE_PACKAGE_EXTENSIONS = frozenset({".rar", ".sfv", ".srr"})
_RAR_VOLUME_EXTENSION = re.compile(r"^\.r\d{2}$", re.IGNORECASE)
_RELEASE_MARKER_ARTIFACT = re.compile(
    r"(?:^|[ ._-])s\d{1,3}e\d{1,4}=proper$",
    re.IGNORECASE,
)
_EPISODE_GUIDE_DOCUMENT = re.compile(
    r"(?:^|[ ._-])(?:episode|season)[ ._-]+guides?(?=$|[ ._-])",
    re.IGNORECASE,
)
# Extensionless names that are never media; hidden files such as .DS_Store are
# recognized by their leading dot.
_DOCUMENT_NAMES = frozenset({"license", "readme"})
# Files Windows Explorer writes into folders by itself.
_SYSTEM_FILE_NAMES = frozenset({"desktop.ini", "ehthumbs.db", "thumbs.db"})
_LANGUAGE_TAG = re.compile(r"^[a-z]{2,3}(?:-[a-z]{2,4})?$", re.IGNORECASE)
_SUBTITLE_FLAGS = frozenset({"default", "forced", "sdh", "cc"})


class AdjacentDisposition(StrEnum):
    ASSOCIATED = "associated"
    IGNORED = "ignored"
    UNRESOLVED = "unresolved"


class CompanionKind(StrEnum):
    SUBTITLE = "subtitle"
    SUBTITLE_PAIR = "subtitle-pair"
    METADATA = "metadata"
    THUMBNAIL = "thumbnail"


@dataclass(frozen=True, slots=True)
class AdjacentFile:
    relative_path: str
    extension: str
    fingerprint: SourceFingerprint | None
    disposition: AdjacentDisposition
    reason: str


@dataclass(frozen=True, slots=True)
class CompanionGroup:
    source_video: str
    kind: CompanionKind
    suffix: str
    files: tuple[AdjacentFile, ...]

    def __post_init__(self) -> None:
        if not self.source_video:
            raise ValueError("companion group source_video cannot be empty")
        if not self.files:
            raise ValueError("companion groups require at least one file")
        if any(
            file.disposition is not AdjacentDisposition.ASSOCIATED
            for file in self.files
        ):
            raise ValueError("companion group files must be associated")
        if self.kind is CompanionKind.SUBTITLE_PAIR:
            extensions = {file.extension for file in self.files}
            if len(self.files) != 2 or extensions != {".idx", ".sub"}:
                raise ValueError(
                    "subtitle pairs require exactly one .idx and one .sub file"
                )


@dataclass(frozen=True, slots=True)
class SidecarDiscovery:
    companions: tuple[CompanionGroup, ...]
    unresolved: tuple[AdjacentFile, ...]
    ignored: tuple[AdjacentFile, ...]
    # Series-level files found directly in top-level source show folders; the
    # planner decides whether each can move with that show or stays in place.
    show_files: tuple[AdjacentFile, ...] = ()


def _windows_path_key(relative_path: str) -> tuple[str, str]:
    return relative_path.casefold(), relative_path


def _fingerprint(entry: os.DirEntry[str]) -> SourceFingerprint:
    stat = entry.stat(follow_symlinks=False)
    return SourceFingerprint(size=stat.st_size, mtime_ns=stat.st_mtime_ns)


def _normalized_subtitle_suffix(raw_suffix: str) -> str | None:
    if not raw_suffix:
        return ""
    if not raw_suffix.startswith("."):
        return None

    tokens = raw_suffix[1:].split(".")
    if not tokens or any(not token for token in tokens):
        return None

    language_count = 0
    seen_flags: set[str] = set()
    normalized: list[str] = []
    for token in tokens:
        folded = token.casefold()
        if folded in _SUBTITLE_FLAGS:
            if folded in seen_flags:
                return None
            seen_flags.add(folded)
            normalized.append(folded)
            continue
        if _LANGUAGE_TAG.fullmatch(token):
            language_count += 1
            if language_count > 1:
                return None
            normalized.append(folded)
            continue
        return None

    return "." + ".".join(normalized)


def _casefold_prefix_end(value: str, folded_prefix: str) -> int | None:
    """Return the raw prefix boundary whose casefold equals folded_prefix."""

    for end in range(1, len(value) + 1):
        folded_candidate = value[:end].casefold()
        if folded_candidate == folded_prefix:
            return end
        if len(folded_candidate) > len(folded_prefix):
            return None
    return None


def _subtitle_candidates(
    sidecar_stem: str,
    videos: tuple[SourceFile, ...],
) -> tuple[tuple[SourceFile, str], ...]:
    folded_sidecar = sidecar_stem.casefold()
    candidates: list[tuple[SourceFile, str]] = []

    for video in videos:
        video_stem = PurePosixPath(video.relative_path).stem
        folded_video = video_stem.casefold()
        if folded_sidecar == folded_video:
            candidates.append((video, ""))
            continue

        prefix_end = _casefold_prefix_end(sidecar_stem, folded_video)
        if prefix_end is None:
            continue
        raw_suffix = sidecar_stem[prefix_end:]
        suffix = _normalized_subtitle_suffix(raw_suffix)
        if suffix is not None:
            candidates.append((video, suffix))

    return tuple(candidates)


def _episode_metadata_candidates(
    stem: str, extension: str, videos: tuple[SourceFile, ...]
) -> tuple[tuple[SourceFile, CompanionKind, str], ...] | None:
    """Return episode-file matches, or None when the file is not episode metadata.

    Matching is exact (case-insensitive) against the video's filename stem, as
    Jellyfin's own episode naming requires; no partial or fuzzy matches.
    """

    folded = stem.casefold()
    if extension == EPISODE_METADATA_EXTENSION:
        kind, suffix, video_stem = CompanionKind.METADATA, "", folded
    elif extension in EPISODE_THUMBNAIL_EXTENSIONS and folded.endswith(
        EPISODE_THUMBNAIL_SUFFIX
    ):
        kind = CompanionKind.THUMBNAIL
        suffix = EPISODE_THUMBNAIL_SUFFIX
        video_stem = folded[: -len(EPISODE_THUMBNAIL_SUFFIX)]
    else:
        return None
    return tuple(
        (video, kind, suffix)
        for video in videos
        if PurePosixPath(video.relative_path).stem.casefold() == video_stem
    )


def is_show_level_file(name: str) -> bool:
    """Whether a filename is one of Jellyfin's series-level local files."""

    folded = name.casefold()
    path = PurePosixPath(folded)
    if folded in SHOW_METADATA_NAMES:
        return True
    return path.suffix in EPISODE_THUMBNAIL_EXTENSIONS and path.stem in SHOW_IMAGE_STEMS


def _show_file(relative_path: str, fingerprint: SourceFingerprint) -> AdjacentFile:
    return AdjacentFile(
        relative_path=relative_path,
        extension=PurePosixPath(relative_path).suffix.casefold(),
        fingerprint=fingerprint,
        disposition=AdjacentDisposition.IGNORED,
        reason="show-level-file",
    )


def _top_level_show_files(
    root: AuthorizedShowsRoot,
    videos: tuple[SourceFile, ...],
    scanned: set[str],
) -> list[AdjacentFile]:
    """Series-level files in top-level show folders that hold no videos directly.

    These files were never planned before, so anything unreadable or unusual is
    simply skipped rather than reported as a blocker.
    """

    folders = sorted(
        {
            PurePosixPath(video.relative_path).parts[0]
            for video in videos
            if len(PurePosixPath(video.relative_path).parts) > 1
        }
        - scanned,
        key=lambda value: (value.casefold(), value),
    )
    found: list[AdjacentFile] = []
    for folder in folders:
        directory = root.path / folder
        if is_link(directory):
            continue
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda e: (e.name.casefold(), e.name))
            for entry in entries:
                if not is_show_level_file(entry.name):
                    continue
                if is_link(Path(entry.path), entry_is_symlink=entry.is_symlink()):
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                found.append(_show_file(f"{folder}/{entry.name}", _fingerprint(entry)))
        except OSError:
            continue
    return found


def _ignored_adjacent_reason(path: Path, extension: str) -> str | None:
    if not extension and (
        path.name.startswith(".") or path.name.casefold() in _DOCUMENT_NAMES
    ):
        return "known-non-media-file"
    if path.name.casefold() in _SYSTEM_FILE_NAMES:
        return "known-system-file"
    if extension in IGNORED_ADJACENT_EXTENSIONS:
        return "explicitly-ignored-adjacent-file"
    if extension in UNSUPPORTED_VIDEO_EXTENSIONS:
        # A video container JMO cannot plan yet is reported by the inventory
        # (skipped.csv).  It stays where it is; it is not a companion of the
        # neighbouring planned videos and must not block their plan.
        return "unsupported-video-container"
    if (
        extension in _RELEASE_PACKAGE_EXTENSIONS
        or _RAR_VOLUME_EXTENSION.fullmatch(extension) is not None
    ):
        return "known-release-package-artifact"
    if _RELEASE_MARKER_ARTIFACT.search(path.name) is not None:
        return "known-release-marker-artifact"
    if extension == ".txt" and _EPISODE_GUIDE_DOCUMENT.search(path.stem) is not None:
        return "known-episode-guide-document"
    if extension == ".txt":
        return "text-document"
    return None


MetadataKey = tuple[str, CompanionKind, str, str]


def _route_episode_metadata(
    relative_path: str,
    extension: str,
    fingerprint: SourceFingerprint,
    videos: tuple[SourceFile, ...],
    metadata_files: dict[MetadataKey, list[AdjacentFile]],
    ignored: list[AdjacentFile],
) -> bool:
    """Collect an episode .nfo or thumbnail; return False if it is neither."""

    matches = _episode_metadata_candidates(
        PurePosixPath(relative_path).stem, extension, videos
    )
    if not matches:
        return False
    if len(matches) == 1:
        video, kind, suffix = matches[0]
        metadata_files.setdefault(
            (video.relative_path, kind, suffix, extension), []
        ).append(
            AdjacentFile(
                relative_path=relative_path,
                extension=extension,
                fingerprint=fingerprint,
                disposition=AdjacentDisposition.ASSOCIATED,
                reason="deterministic-episode-metadata-association",
            )
        )
    else:
        # Several videos share this stem (for example an .mkv and an .m4v of
        # one episode).  Leave the file where it is.
        ignored.append(
            AdjacentFile(
                relative_path=relative_path,
                extension=extension,
                fingerprint=fingerprint,
                disposition=AdjacentDisposition.IGNORED,
                reason="ambiguous-episode-metadata",
            )
        )
    return True


def _episode_metadata_groups(
    metadata_files: dict[MetadataKey, list[AdjacentFile]],
    ignored: list[AdjacentFile],
) -> list[CompanionGroup]:
    groups: list[CompanionGroup] = []
    for (source_video, kind, suffix, _extension), files in sorted(
        metadata_files.items(),
        key=lambda item: (
            item[0][0].casefold(),
            item[0][1].value,
            item[0][2],
            item[0][3],
            item[0][0],
        ),
    ):
        if len(files) != 1:
            # Case-only variants on a case-sensitive filesystem cannot share one
            # destination; keep them all in place rather than guess.
            ignored.extend(
                AdjacentFile(
                    relative_path=file.relative_path,
                    extension=file.extension,
                    fingerprint=file.fingerprint,
                    disposition=AdjacentDisposition.IGNORED,
                    reason="duplicate-episode-metadata",
                )
                for file in files
            )
            continue
        groups.append(
            CompanionGroup(
                source_video=source_video,
                kind=kind,
                suffix=suffix,
                files=tuple(files),
            )
        )
    return groups


def discover_sidecars(
    root: AuthorizedShowsRoot,
    videos: tuple[SourceFile, ...],
) -> SidecarDiscovery:
    """Discover deterministic same-directory companions for video-led inventory.

    Only directories containing supplied source videos are inspected. No files are
    created, modified, deleted, renamed, or moved.
    """

    if not isinstance(root, AuthorizedShowsRoot):
        raise TypeError(
            "discover_sidecars requires an explicitly authorized Shows root"
        )

    by_directory: dict[str, list[SourceFile]] = {}
    seen_video_paths: set[str] = set()
    for video in videos:
        relative = PurePosixPath(video.relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("source video path must stay within the authorized root")
        key = video.relative_path.casefold()
        if key in seen_video_paths:
            raise ValueError("source video paths must be unique case-insensitively")
        seen_video_paths.add(key)
        by_directory.setdefault(relative.parent.as_posix(), []).append(video)

    companions: list[CompanionGroup] = []
    unresolved: list[AdjacentFile] = []
    ignored: list[AdjacentFile] = []
    subtitle_files: dict[tuple[str, str], list[AdjacentFile]] = {}
    metadata_files: dict[tuple[str, CompanionKind, str, str], list[AdjacentFile]] = {}
    show_files: list[AdjacentFile] = []

    for directory_name in sorted(
        by_directory,
        key=lambda value: (value.casefold(), value),
    ):
        directory = root.path / directory_name
        videos_here = tuple(by_directory[directory_name])
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(
                    iterator,
                    key=lambda entry: (entry.name.casefold(), entry.name),
                )
        except OSError as exc:
            raise RuntimeError("cannot enumerate authorized sidecar directory") from exc

        for entry in entries:
            path = Path(entry.path)
            extension = path.suffix.casefold()
            if extension in VIDEO_EXTENSIONS:
                continue

            relative_path = path.relative_to(root.path).as_posix()
            try:
                is_directory = entry.is_dir(follow_symlinks=False)
            except OSError as exc:
                unresolved.append(
                    AdjacentFile(
                        relative_path=relative_path,
                        extension=extension,
                        fingerprint=None,
                        disposition=AdjacentDisposition.UNRESOLVED,
                        reason=f"entry-type-error:{type(exc).__name__}",
                    )
                )
                continue
            if is_directory:
                continue

            if is_link(path, entry_is_symlink=entry.is_symlink()):
                unresolved.append(
                    AdjacentFile(
                        relative_path=relative_path,
                        extension=extension,
                        fingerprint=None,
                        disposition=AdjacentDisposition.UNRESOLVED,
                        reason="symlink-or-junction",
                    )
                )
                continue

            try:
                if not entry.is_file(follow_symlinks=False):
                    fingerprint = None
                else:
                    fingerprint = _fingerprint(entry)
            except OSError as exc:
                unresolved.append(
                    AdjacentFile(
                        relative_path=relative_path,
                        extension=extension,
                        fingerprint=None,
                        disposition=AdjacentDisposition.UNRESOLVED,
                        reason=f"stat-error:{type(exc).__name__}",
                    )
                )
                continue

            if fingerprint is None:
                unresolved.append(
                    AdjacentFile(
                        relative_path=relative_path,
                        extension=extension,
                        fingerprint=None,
                        disposition=AdjacentDisposition.UNRESOLVED,
                        reason="not-a-regular-file",
                    )
                )
                continue

            if _route_episode_metadata(
                relative_path,
                extension,
                fingerprint,
                videos_here,
                metadata_files,
                ignored,
            ):
                continue

            if (
                "/" not in directory_name
                and directory_name != "."
                and (is_show_level_file(path.name))
            ):
                show_files.append(_show_file(relative_path, fingerprint))
                continue

            ignored_reason = _ignored_adjacent_reason(path, extension)
            if ignored_reason is not None:
                ignored.append(
                    AdjacentFile(
                        relative_path=relative_path,
                        extension=extension,
                        fingerprint=fingerprint,
                        disposition=AdjacentDisposition.IGNORED,
                        reason=ignored_reason,
                    )
                )
                continue

            if extension not in SUBTITLE_EXTENSIONS:
                unresolved.append(
                    AdjacentFile(
                        relative_path=relative_path,
                        extension=extension,
                        fingerprint=fingerprint,
                        disposition=AdjacentDisposition.UNRESOLVED,
                        reason="unsupported-adjacent-file",
                    )
                )
                continue

            candidates = _subtitle_candidates(path.stem, videos_here)
            if len(candidates) != 1:
                unresolved.append(
                    AdjacentFile(
                        relative_path=relative_path,
                        extension=extension,
                        fingerprint=fingerprint,
                        disposition=AdjacentDisposition.UNRESOLVED,
                        reason=(
                            "ambiguous-subtitle-association"
                            if candidates
                            else "no-deterministic-video-association"
                        ),
                    )
                )
                continue

            video, suffix = candidates[0]
            adjacent = AdjacentFile(
                relative_path=relative_path,
                extension=extension,
                fingerprint=fingerprint,
                disposition=AdjacentDisposition.ASSOCIATED,
                reason="deterministic-subtitle-association",
            )
            subtitle_files.setdefault((video.relative_path, suffix), []).append(
                adjacent
            )

    for (source_video, suffix), files in sorted(
        subtitle_files.items(),
        key=lambda item: (item[0][0].casefold(), item[0][1], item[0][0]),
    ):
        by_extension: dict[str, list[AdjacentFile]] = {}
        for file in files:
            by_extension.setdefault(file.extension, []).append(file)

        duplicate_extensions = {
            extension for extension, matches in by_extension.items() if len(matches) > 1
        }
        if duplicate_extensions:
            for file in files:
                unresolved.append(
                    AdjacentFile(
                        relative_path=file.relative_path,
                        extension=file.extension,
                        fingerprint=file.fingerprint,
                        disposition=AdjacentDisposition.UNRESOLVED,
                        reason="duplicate-companion-extension",
                    )
                )
            continue

        idx = by_extension.pop(".idx", [])
        sub = by_extension.pop(".sub", [])
        if idx:
            if sub:
                pair_files = tuple(
                    sorted((idx[0], sub[0]), key=lambda file: file.extension)
                )
                companions.append(
                    CompanionGroup(
                        source_video=source_video,
                        kind=CompanionKind.SUBTITLE_PAIR,
                        suffix=suffix,
                        files=pair_files,
                    )
                )
            else:
                file = idx[0]
                unresolved.append(
                    AdjacentFile(
                        relative_path=file.relative_path,
                        extension=file.extension,
                        fingerprint=file.fingerprint,
                        disposition=AdjacentDisposition.UNRESOLVED,
                        reason="idx-subtitle-missing-sub-pair",
                    )
                )
        elif sub:
            by_extension[".sub"] = sub

        for _extension, matches in sorted(by_extension.items()):
            file = matches[0]
            companions.append(
                CompanionGroup(
                    source_video=source_video,
                    kind=CompanionKind.SUBTITLE,
                    suffix=suffix,
                    files=(file,),
                )
            )

    companions.extend(_episode_metadata_groups(metadata_files, ignored))
    show_files.extend(_top_level_show_files(root, videos, set(by_directory)))

    companions.sort(
        key=lambda group: (
            group.source_video.casefold(),
            group.source_video,
            group.suffix,
            tuple(file.extension for file in group.files),
        )
    )
    unresolved.sort(key=lambda file: _windows_path_key(file.relative_path))
    ignored.sort(key=lambda file: _windows_path_key(file.relative_path))
    show_files.sort(key=lambda file: _windows_path_key(file.relative_path))
    return SidecarDiscovery(
        companions=tuple(companions),
        unresolved=tuple(unresolved),
        ignored=tuple(ignored),
        show_files=tuple(show_files),
    )


def companion_destinations(
    video_destination: str,
    group: CompanionGroup,
) -> tuple[str, ...]:
    """Derive companion destinations from an already-chosen video destination."""

    destination = PurePosixPath(video_destination.replace("\\", "/"))
    if not destination.name or not destination.suffix:
        raise ValueError("video destination must include a filename extension")

    base = destination.with_suffix("")
    return tuple(
        base.with_name(f"{base.name}{group.suffix}{file.extension}").as_posix()
        for file in group.files
    )
