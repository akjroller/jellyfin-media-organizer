"""``jmo organize`` and ``jmo undo``: the simple way to use JMO."""

from __future__ import annotations

import argparse
import io
import os
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any, cast

from .apply_execution import ApplyExecutionError, probe_no_replace_rename
from .inventory import InventoryScanError
from .organize_plan import (
    MOVIES,
    SHOWS,
    OrganizeError,
    OrganizePlan,
    build_organize_plan,
)
from .organize_run import (
    carry_out,
    check_state_dir,
    default_state_dir,
    save_run,
    saved_runs,
    settle_interrupted,
    undo,
    unfinished_run,
)
from .paths import is_link
from .planner import http_json_getter
from .provider_aliases import TvmazeAliasProviderAdapter
from .providers import AutoProviderAdapter, MetadataProvider, TmdbProviderAdapter
from .tmdb_cache import TmdbCatalogCache, tmdb_http_getter
from .torrents import IN_TORRENT, files_in_use
from .tvmaze_cache import JsonGetter, TvmazeCatalogCache

ORGANIZE_FAILED_EXIT = 2
ORGANIZE_PARTIAL_EXIT = 3
_EXAMPLES = 8


class _OutageGuard:
    """Stop asking a provider that can't be reached, so no run hangs on it."""

    def __init__(self, getter: JsonGetter) -> None:
        self._getter = getter
        self.unavailable = False

    def __call__(self, url: str, params: Mapping[str, str] | None = None) -> object:
        if self.unavailable:
            raise ConnectionError("the provider was unreachable earlier in this run")
        try:
            return self._getter(url, params)
        except (ConnectionError, TimeoutError):
            self.unavailable = True
            raise


def _provider(cache_dir: Path, guard: _OutageGuard, offline: bool) -> MetadataProvider:
    tvmaze = TvmazeAliasProviderAdapter(
        TvmazeCatalogCache(cache_dir, offline=offline), guard
    )
    token = os.environ.get("JMO_TMDB_ACCESS_TOKEN", "").strip()
    if not token:
        return tvmaze
    return AutoProviderAdapter(
        tvmaze,
        TmdbProviderAdapter(
            TmdbCatalogCache(cache_dir / "tmdb", offline=offline),
            tmdb_http_getter(token),
        ),
    )


def clean_path_text(value: str) -> str:
    """Accept a path as people paste it: quoted, or dragged into the window."""

    text = value.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    # PowerShell turns "D:\My Media\" into a path that ends with a quote.
    return text.rstrip('"')


def _media_folder(value: str, what: str) -> Path:
    path = Path(clean_path_text(value)).expanduser()
    if not path.is_dir():
        raise OrganizeError(f"{what} doesn't exist or isn't a folder: {path}")
    if is_link(path):
        raise OrganizeError(
            f"{what} is a link: {path}. Use the real folder it points to instead"
        )
    return path.resolve(strict=True)


def _destination(value: str | None, source: Path) -> Path:
    if value is None:
        return source
    path = Path(clean_path_text(value)).expanduser()
    if not path.exists():
        if not path.parent.is_dir():
            raise OrganizeError(f"the folder {path.parent} doesn't exist")
        return path.parent.resolve(strict=True) / path.name
    return _media_folder(str(path), "the --to folder")


def _files_to_keep(
    source: Path, skip: Iterable[str], move_torrents: bool
) -> dict[Path, str]:
    """Paths that must stay put, each with the reason shown in the preview."""

    keep: dict[Path, str] = {}
    if not move_torrents:
        torrents = files_in_use()
        keep.update(dict.fromkeys(torrents.paths, IN_TORRENT))
        if torrents.unreadable:
            print(
                "Warning: couldn't read part of qBittorrent's list, so files it still "
                "shares may be in the moves below. Use --skip to keep them in place."
            )
    for value in skip:
        path = Path(clean_path_text(value)).expanduser()
        path = path if path.is_absolute() else source / path
        if not os.path.lexists(path):
            raise OrganizeError(f"the --skip path doesn't exist: {path}")
        keep[path.parent.resolve(strict=True) / path.name] = "you asked to skip it"
    return keep


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def render_plan(plan: OrganizePlan, *, limit: int | None) -> str:
    """Describe a plan; ``limit`` caps how many lines each section lists."""

    lines: list[str] = []
    for kind, heading, unit in (
        (MOVIES, "Movies", "movie"),
        (SHOWS, "Shows", "show"),
    ):
        moves = [title for title in plan.moves if title.kind == kind]
        if not moves:
            continue
        titles = len({title.title for title in moves})
        lines.append(
            f"{heading}: {_plural(titles, unit)}, {_plural(len(moves), 'video')}"
        )
        shown = moves
        if limit is not None and len(moves) > limit:
            # One line per title says more than eight episodes of one show.
            by_depth = sorted(
                moves, key=lambda m: m.video.destination.count("/"), reverse=True
            )
            firsts = {title.title: title for title in by_depth}
            shown = sorted(firsts.values(), key=lambda m: m.title.casefold())[:limit]
        for title in shown:
            lines.append(f"  {title.video.source.path}")
            note = f"   ({title.note})" if title.note else ""
            lines.append(f"    -> {title.video.destination}{note}")
            if limit is None:
                for move in title.companions:
                    lines.append(f"  {move.source.path}")
                    lines.append(f"    -> {move.destination}")
        if len(shown) < len(moves):
            lines.append(f"  ...and {len(moves) - len(shown)} more")
        lines.append("")
    extra_files = sum(len(title.companions) for title in plan.moves)
    if extra_files:
        lines.append(
            f"{_plural(extra_files, 'subtitle, picture, or info file')} "
            f"{'goes' if extra_files == 1 else 'go'} along with them."
        )
    if plan.already_placed:
        lines.append(f"Already in the right place: {plan.already_placed}")
    if plan.left_alone:
        lines.append(f"Leaving alone: {len(plan.left_alone)}")
        if limit is None or len(plan.left_alone) <= limit:
            lines.extend(f"  {item.path}: {item.reason}" for item in plan.left_alone)
        else:
            reasons = Counter(item.reason for item in plan.left_alone)
            for reason, count in reasons.most_common(limit):
                example = next(
                    item.path for item in plan.left_alone if item.reason == reason
                )
                lines.append(
                    f"  {example}: {reason}"
                    if count == 1
                    else f"  {count} files, such as {example}: {reason}"
                )
            if len(reasons) > limit:
                lines.append(
                    f"  ...and {len(reasons) - limit} other reasons "
                    "(--full lists every file)"
                )
    return "\n".join(lines).rstrip()


def _show_progress(index: int, total: int, title: str) -> None:
    if sys.stderr.isatty():
        end = "\n" if index == total else ""
        text = f"Looking up shows: {index}/{total} {title}"[:78]
        print(f"\r{text:<78}", end=end, file=sys.stderr, flush=True)


def _confirm(question: str, input_fn: Callable[[str], str]) -> bool | None:
    """The answer, or None when nobody is there to give one."""

    try:
        return input_fn(f"{question} [y/N] ").strip().casefold() in {"y", "yes"}
    except EOFError:
        print()
        return None


def _print_jellyfin_hint(plan: OrganizePlan) -> None:
    print("\nIn Jellyfin, use these folders (Dashboard > Libraries):")
    for kind, content_type in ((MOVIES, "Movies"), (SHOWS, "Shows")):
        for folder in plan.library_folders.get(kind, ()):
            path = plan.destination_root / PurePosixPath(folder)
            print(f"  {content_type}: {path}")


def organize(
    folder: str,
    *,
    to: str | None = None,
    assume_yes: bool = False,
    dry_run: bool = False,
    offline: bool = False,
    skip: Iterable[str] = (),
    move_torrents: bool = False,
    full: bool = False,
    state_dir: Path | None = None,
    getter: JsonGetter = http_json_getter,
    input_fn: Callable[[str], str] | None = None,
) -> int:
    """Plan, show, confirm, and move. Returns a process exit code."""

    source = _media_folder(folder, "that folder")
    destination = _destination(to, source)
    state = check_state_dir(state_dir or default_state_dir(), (source, destination))
    if not dry_run:
        stopped = unfinished_run(state, source)
        if stopped is not None:
            settle_interrupted(stopped)
            print("The last run stopped partway. Tidied it up; carrying on from there.")

    print(f"Looking through {source} ...")
    keep = _files_to_keep(source, skip, move_torrents)
    guard = _OutageGuard(getter)
    cache = state / "cache"
    plan = build_organize_plan(
        source,
        destination,
        _provider(cache, guard, offline),
        progress=_show_progress,
        keep=keep,
    )
    if not plan.moves and not plan.already_placed and not plan.left_alone:
        print("No videos found there.")
        return 0
    print()
    print(render_plan(plan, limit=None if full else _EXAMPLES))
    if guard.unavailable:
        print(
            "\nCouldn't reach the TV database, so some shows are named from their "
            "files only. Run this again later to fill in episode titles."
        )
    if not plan.moves:
        print("\nNothing to move.")
        if plan.already_placed:
            _print_jellyfin_hint(plan)
        return 0

    files = sum(len(title.moves) for title in plan.moves)
    if dry_run:
        print("\nPreview only. Nothing was moved.")
        return 0
    created_destination = not destination.exists()
    preview = render_plan(plan, limit=None) + "\n"
    run = save_run(plan, state, preview)
    print(f"\nFull list: {run.directory / 'preview.txt'}")
    if not assume_yes:
        if input_fn is None and not sys.stdin.isatty():
            print("Nothing was moved. Add --yes to move without being asked.")
            return 0
        print("Nothing gets deleted or overwritten, and `jmo undo` puts it all back.")
        answer = _confirm(f"Move {_plural(files, 'file')}?", input_fn or input)
        if not answer:
            hint = " Add --yes to move without being asked." if answer is None else ""
            print(f"Nothing was moved.{hint}")
            return 0
    if created_destination:
        destination.mkdir()
    try:
        probe_no_replace_rename(destination)
        result = carry_out(run)
    except (ApplyExecutionError, OrganizeError) as exc:
        if created_destination:
            try:
                destination.rmdir()
            except OSError:
                pass
        raise OrganizeError(
            f"{exc}. Run the same command again to carry on, or `jmo undo` to put "
            "back what was moved"
        ) from exc
    print(f"\nDone. Moved {_plural(result.moved_files, 'file')}.")
    for path, _ in result.failed:
        print(f"  Couldn't move {path} (is it open somewhere?). It's where it was.")
    _print_jellyfin_hint(plan)
    print("\nChanged your mind? Run: jmo undo")
    return ORGANIZE_PARTIAL_EXIT if result.failed else 0


def run_undo(
    *,
    assume_yes: bool = False,
    state_dir: Path | None = None,
    input_fn: Callable[[str], str] | None = None,
) -> int:
    """Undo the newest run that hasn't been undone."""

    state = (state_dir or default_state_dir()).expanduser().resolve(strict=False)
    runs = saved_runs(state)
    if not runs:
        print("Nothing to undo.")
        return 0
    run = runs[0]
    print(f"Last run: {run.asked_root}")
    if not assume_yes:
        if input_fn is None and not sys.stdin.isatty():
            print("Nothing was changed. Add --yes to undo without being asked.")
            return 0
        answer = _confirm("Put its files back where they were?", input_fn or input)
        if not answer:
            hint = " Add --yes to undo without being asked." if answer is None else ""
            print(f"Nothing was changed.{hint}")
            return 0
    count = undo(run)
    print(f"Done. Put {_plural(count, 'file')} back.")
    return 0


def _guarded(action: Callable[[], int]) -> int:
    for stream in (sys.stdout, sys.stderr):
        # A redirected Windows console can't spell every title. Printing "?"
        # there is better than stopping.
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
    try:
        return action()
    except KeyboardInterrupt:
        print(
            "\nStopped. Run the same command again to carry on, or `jmo undo` to put "
            "back what was moved.",
            file=sys.stderr,
        )
        return 130
    except (InventoryScanError, OSError, OrganizeError, ValueError) as exc:
        print(f"Couldn't do that: {exc}", file=sys.stderr)
        return ORGANIZE_FAILED_EXIT


def _run_organize(args: argparse.Namespace) -> int:
    return _guarded(
        lambda: organize(
            cast(str, args.folder),
            to=cast(str | None, args.to),
            assume_yes=bool(args.yes),
            dry_run=bool(args.dry_run),
            skip=cast(list[str], args.skip),
            move_torrents=bool(args.move_torrents),
            full=bool(args.full),
            offline=bool(args.offline),
            state_dir=cast(Path | None, args.state_dir),
        )
    )


def _run_undo(args: argparse.Namespace) -> int:
    return _guarded(
        lambda: run_undo(
            assume_yes=bool(args.yes), state_dir=cast(Path | None, args.state_dir)
        )
    )


def run_simple_start(input_fn: Callable[[str], str] = input) -> int:
    """What a bare ``jmo`` does: ask for a folder, then organize it."""

    print("Which folder has your movies and shows? Paste its path, or drag it here.")
    try:
        folder = input_fn("Folder: ")
    except (EOFError, KeyboardInterrupt):
        print("\nNothing was changed.")
        return 0
    if not clean_path_text(folder):
        print("No folder given. Nothing was changed. For all commands: jmo --help")
        return 0
    return _guarded(lambda: organize(folder, input_fn=input_fn))


def register_organize_commands(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "organize",
        help="Sort a folder of movies and shows into a layout Jellyfin can scan.",
        description=(
            "Look through a folder of movies, shows, or both, show what would move, "
            "ask, and then move it into Movies and Shows folders named the way "
            "Jellyfin expects. Nothing is deleted or overwritten."
        ),
    )
    parser.add_argument("folder", help="Folder with your movies and shows.")
    parser.add_argument(
        "--to",
        metavar="FOLDER",
        help="Put the organized library here instead (it must be on the same drive).",
    )
    parser.add_argument("--yes", "-y", action="store_true", help="Move without asking.")
    parser.add_argument(
        "--dry-run", action="store_true", help="Show what would move, then stop."
    )
    parser.add_argument(
        "--full", action="store_true", help="List every file, not just examples."
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Don't look shows up online; use earlier lookups and the file names.",
    )
    parser.add_argument(
        "--skip",
        metavar="PATH",
        action="append",
        default=[],
        help="Leave this file or folder where it is. Can be used more than once.",
    )
    parser.add_argument(
        "--move-torrents",
        action="store_true",
        help="Also move files that qBittorrent still uses, which stops their torrents.",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        help="Where to keep lookups and undo records (default: a per-user folder).",
    )
    parser.set_defaults(handler=_run_organize)

    undo_parser = subparsers.add_parser(
        "undo",
        help="Put back everything the last organize moved.",
        description=(
            "Reverse the newest organize run that hasn't been undone. Run it again "
            "to undo the one before."
        ),
    )
    undo_parser.add_argument("--yes", "-y", action="store_true", help="Don't ask.")
    undo_parser.add_argument("--state-dir", type=Path)
    undo_parser.set_defaults(handler=_run_undo)
