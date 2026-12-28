"""Carry out, finish, and undo ``jmo organize`` runs.

Every move goes through the journaled apply and rollback engine, which never
overwrites or deletes media. Each run keeps its exact moves next to its
journal, so ``jmo undo`` works later and after an upgrade.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import cast

from .apply_contract import (
    ApplyContract,
    ApplyMember,
    ApplyMemberRole,
    ApplyOperationGroup,
)
from .apply_execution import ApplyExecutionError, PreparedApply, execute_apply
from .journal_io import read_journal_lines
from .models import SourceFingerprint
from .organize_plan import OrganizeError, OrganizePlan
from .rollback_execution import (
    RollbackExecutionError,
    execute_rollback,
    prepare_rollback,
)
from .run_provenance import detect_source_revision

_RUN_SCHEMA_VERSION = 1
_RUN_FILE = "run.json"
_JOURNAL_FILE = "moves.jsonl"
_UNDO_FILE = "undo.jsonl"
_UNDONE_FILE = "undone"
_FINISHED_FILE = "finished"
_NO_REVISION = "0" * 40


@dataclass(frozen=True, slots=True)
class OrganizeRun:
    """One saved run: its folders, its exact moves, and where they are logged."""

    directory: Path
    asked_root: Path
    source_root: Path
    destination_root: Path
    contract: ApplyContract
    revision: str

    @property
    def journal(self) -> Path:
        return self.directory / _JOURNAL_FILE

    @property
    def finished(self) -> bool:
        return (self.directory / _FINISHED_FILE).exists()

    def prepared(self, groups: tuple[ApplyOperationGroup, ...]) -> PreparedApply:
        return PreparedApply(
            contract=replace(self.contract, groups=groups),
            # There is no separate review step, so the plan stands in for it.
            review_session_sha256=self.contract.plan_sha256,
            source_revision=self.revision,
        )


@dataclass(frozen=True, slots=True)
class RunResult:
    moved_files: int
    failed: tuple[tuple[str, str], ...] = ()


def default_state_dir() -> Path:
    """A per-user folder for the lookup cache and undo records."""

    override = os.environ.get("JMO_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "").strip()
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "JMO"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "jmo"
    base = os.environ.get("XDG_STATE_HOME", "").strip()
    return (Path(base) if base else Path.home() / ".local" / "state") / "jmo"


def _contract_roots(plan: OrganizePlan) -> tuple[Path, str, Path, str]:
    """Roots and path prefixes for the move engine.

    When one folder holds the other, both sides use the outer one, so a file
    that is already in place is recognized as not moving.
    """

    source, destination = plan.source_root, plan.destination_root
    if source == destination:
        return source, "", destination, ""
    if destination.is_relative_to(source):
        return source, "", source, destination.relative_to(source).as_posix() + "/"
    if source.is_relative_to(destination):
        prefix = source.relative_to(destination).as_posix() + "/"
        return destination, prefix, destination, ""
    return source, "", destination, ""


def _groups_payload(groups: Iterable[ApplyOperationGroup]) -> list[object]:
    return [
        {
            "id": group.group_id,
            "files": [
                {
                    "role": member.role.value,
                    "from": member.source_relative_path,
                    "to": member.destination_relative_path,
                    "size": member.fingerprint.size,
                    "mtime_ns": member.fingerprint.mtime_ns,
                }
                for member in group.members
            ],
        }
        for group in groups
    ]


def _payload_hash(payload: object) -> str:
    canonical = json.dumps(
        payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _is_outside(path: Path, roots: Iterable[Path]) -> bool:
    return all(path != root and not path.is_relative_to(root) for root in roots)


def check_state_dir(state_dir: Path, roots: Iterable[Path]) -> Path:
    state = state_dir.expanduser().resolve(strict=False)
    if not _is_outside(state, roots):
        raise OrganizeError(
            f"that folder also contains JMO's own records ({state}). Point JMO at "
            "the media folder itself instead of a whole drive or home folder"
        )
    return state


def save_run(plan: OrganizePlan, state_dir: Path, preview: str) -> OrganizeRun:
    """Write the exact moves to disk before anything is moved."""

    source_root, source_prefix, destination_root, destination_prefix = _contract_roots(
        plan
    )
    separate = source_root != destination_root
    groups = tuple(
        ApplyOperationGroup(
            group_id=f"{index:06d}",
            members=tuple(
                ApplyMember(
                    role=(
                        ApplyMemberRole.VIDEO
                        if position == 0
                        else ApplyMemberRole.COMPANION
                    ),
                    source_relative_path=source_prefix + move.source.path,
                    destination_relative_path=destination_prefix + move.destination,
                    fingerprint=move.source.fingerprint,
                    separate_roots=separate,
                )
                for position, move in enumerate(title.moves)
            ),
        )
        for index, title in enumerate(plan.moves, start=1)
    )
    payload = _groups_payload(groups)
    revision = detect_source_revision().commit or _NO_REVISION
    body = {
        "schema_version": _RUN_SCHEMA_VERSION,
        "asked_root": str(plan.source_root),
        "source_root": str(source_root),
        "destination_root": str(destination_root),
        "revision": revision,
        "groups": payload,
        "sha256": _payload_hash(payload),
    }
    runs = state_dir / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    directory = runs / stamp
    directory.mkdir()
    (directory / "preview.txt").write_text(preview, encoding="utf-8", newline="\n")
    (directory / _RUN_FILE).write_text(
        json.dumps(body, ensure_ascii=True, indent=1) + "\n", encoding="utf-8"
    )
    return load_run(directory)


def load_run(directory: Path) -> OrganizeRun:
    path = directory / _RUN_FILE
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        if body["schema_version"] != _RUN_SCHEMA_VERSION:
            raise ValueError("unsupported version")
        if body["sha256"] != _payload_hash(body["groups"]):
            raise ValueError("the saved moves were changed")
        source_root = Path(cast(str, body["source_root"]))
        destination_root = Path(cast(str, body["destination_root"]))
        separate = source_root != destination_root
        groups = tuple(
            ApplyOperationGroup(
                group_id=group["id"],
                members=tuple(
                    ApplyMember(
                        role=ApplyMemberRole(item["role"]),
                        source_relative_path=item["from"],
                        destination_relative_path=item["to"],
                        fingerprint=SourceFingerprint(
                            size=item["size"], mtime_ns=item["mtime_ns"]
                        ),
                        separate_roots=separate,
                    )
                    for item in group["files"]
                ),
            )
            for group in body["groups"]
        )
        return OrganizeRun(
            directory=directory,
            asked_root=Path(cast(str, body["asked_root"])),
            source_root=source_root,
            destination_root=destination_root,
            contract=ApplyContract(
                plan_sha256=body["sha256"], groups=groups, separate_roots=separate
            ),
            revision=body["revision"],
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise OrganizeError(f"can't read the saved run {path}: {exc}") from exc


def saved_runs(state_dir: Path) -> list[OrganizeRun]:
    """Runs that moved something and were not undone, newest first."""

    runs = state_dir / "runs"
    if not runs.is_dir():
        return []
    directories = sorted((p for p in runs.iterdir() if p.is_dir()), reverse=True)
    return [
        load_run(directory)
        for directory in directories
        if (directory / _JOURNAL_FILE).is_file()
        and not (directory / _UNDONE_FILE).exists()
    ]


def _journal_events(run: OrganizeRun) -> list[dict[str, object]]:
    try:
        lines, _ = read_journal_lines(run.journal)
        return [cast(dict[str, object], json.loads(line)) for line in lines]
    except (OSError, ValueError) as exc:
        raise OrganizeError(f"can't read the move log {run.journal}: {exc}") from exc


def _groups_with(run: OrganizeRun, event: str) -> tuple[ApplyOperationGroup, ...]:
    ids = {
        entry.get("group_id")
        for entry in _journal_events(run)
        if entry.get("event") == event
    }
    return tuple(group for group in run.contract.groups if group.group_id in ids)


def _failed_group(run: OrganizeRun) -> tuple[str, str] | None:
    """The group a stopped run rolled back cleanly, or None if it isn't clean."""

    events = _journal_events(run)
    last = events[-1] if events else {}
    if last.get("event") == "group-failed" and last.get("result") == "rolled-back":
        return str(last["group_id"]), str(last.get("detail") or "unknown problem")
    return None


def _video_source(group: ApplyOperationGroup) -> str:
    return next(
        member.source_relative_path
        for member in group.members
        if member.role is ApplyMemberRole.VIDEO
    )


def carry_out(run: OrganizeRun) -> RunResult:
    """Move everything in a run, skipping titles whose files can't be moved.

    The engine restores a title whose move fails, for example because a player
    has the file open. The run then continues without that title.
    """

    groups = run.contract.groups
    failed: list[tuple[str, str]] = []
    resume = run.journal.is_file() and bool(_journal_events(run))
    while True:
        try:
            execute_apply(
                run.prepared(groups),
                run.source_root,
                run.destination_root,
                journal_path=run.journal,
                resume=resume,
            )
            break
        except ApplyExecutionError as exc:
            failure = _failed_group(run) if run.journal.is_file() else None
            if failure is None or not any(g.group_id == failure[0] for g in groups):
                raise OrganizeError(str(exc)) from exc
            bad = next(group for group in groups if group.group_id == failure[0])
            failed.append((_video_source(bad), failure[1]))
            groups = tuple(group for group in groups if group is not bad)
            resume = True
    (run.directory / _FINISHED_FILE).touch()
    _remove_empty_parents(
        run.source_root,
        [m.source_relative_path for g in groups for m in g.moving_members],
        keep=run.asked_root,
    )
    return RunResult(
        moved_files=sum(len(group.moving_members) for group in groups),
        failed=tuple(failed),
    )


def settle_interrupted(run: OrganizeRun) -> tuple[ApplyOperationGroup, ...]:
    """Bring a stopped run to a clean state and return what it has moved.

    Only the title that was being moved when the run stopped is completed. If
    that fails, the engine puts it back.
    """

    if not run.journal.is_file():
        return ()
    events = _journal_events(run)
    if not events:
        return ()
    if any(entry.get("event") == "run-completed" for entry in events):
        return _groups_with(run, "group-completed")
    for event in ("group-started", "group-completed"):
        groups = _groups_with(run, event)
        try:
            execute_apply(
                run.prepared(groups),
                run.source_root,
                run.destination_root,
                journal_path=run.journal,
                resume=True,
            )
        except ApplyExecutionError as exc:
            if event == "group-completed" or _failed_group(run) is None:
                raise OrganizeError(
                    f"an earlier run stopped partway and needs a look: {exc}"
                ) from exc
            continue
        (run.directory / _FINISHED_FILE).touch()
        return groups
    raise AssertionError("unreachable")  # pragma: no cover


def undo(run: OrganizeRun) -> int:
    """Put every file of one run back where it was; return how many moved."""

    groups = settle_interrupted(run)
    moved = [member for group in groups for member in group.moving_members]
    if not moved:
        (run.directory / _UNDONE_FILE).touch()
        return 0
    for member in moved:
        parent = run.source_root / PurePosixPath(member.source_relative_path).parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OrganizeError(f"can't recreate the folder {parent}: {exc}") from exc
    journal = run.directory / _UNDO_FILE
    try:
        prepared = prepare_rollback(run.prepared(groups), run.journal)
        execute_rollback(
            prepared,
            run.source_root,
            run.destination_root,
            rollback_journal_path=journal,
            resume=journal.is_file() and journal.stat().st_size > 0,
        )
    except (ApplyExecutionError, RollbackExecutionError, OSError) as exc:
        raise OrganizeError(str(exc)) from exc
    (run.directory / _UNDONE_FILE).touch()
    created = {
        str(entry.get("destination_directory"))
        for entry in _journal_events(run)
        if entry.get("event") == "directory-created"
    }
    for directory in sorted(created, key=len, reverse=True):
        _remove_if_empty(run.destination_root / directory)
    return len(moved)


def _remove_if_empty(directory: Path) -> bool:
    try:
        directory.rmdir()  # Refuses to remove a folder that has anything in it.
    except OSError:
        return False
    return True


def _remove_empty_parents(root: Path, moved: Iterable[str], *, keep: Path) -> None:
    """Remove source folders the moves emptied, and nothing else."""

    folders = {PurePosixPath(path).parent for path in moved}
    for folder in sorted(folders, key=lambda path: len(path.parts), reverse=True):
        current = root / folder
        while current not in (root, keep) and _remove_if_empty(current):
            current = current.parent


def unfinished_run(state_dir: Path, root: Path) -> OrganizeRun | None:
    """An earlier run on the same folder that stopped partway."""

    for run in saved_runs(state_dir):
        if run.asked_root == root and not run.finished:
            return run
    return None
