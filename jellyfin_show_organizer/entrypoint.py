from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast

from . import cli
from .apply_execution import ApplyExecutionError, prepare_apply
from .apply_scope import ApplyScopeError
from .apply_scope_cli import bind_optional_scope, register_apply_scope_commands
from .apply_validation import ApplyFilesystemError, validate_apply_roots
from .jellyfin_cli import register_jellyfin_commands
from .organize_cli import register_organize_commands, run_simple_start
from .prune_cli import register_prune_commands
from .quarantine_cli import register_quarantine_commands
from .rollback_execution import (
    RollbackExecutionError,
    execute_rollback,
    prepare_rollback,
    rollback_token,
    total_rollback_members,
)
from .run_provenance import detect_source_revision

CommandHandler = Callable[[argparse.Namespace], int]
ROLLBACK_FAILED_EXIT = 31


def build_parser() -> argparse.ArgumentParser:
    """The full CLI: organize and undo, plus every step of the reviewed flow."""

    return cli.build_parser(
        extensions=(
            register_organize_commands,
            register_apply_scope_commands,
            _register_rollback_command,
            register_quarantine_commands,
            register_prune_commands,
            register_jellyfin_commands,
        )
    )


def _register_rollback_command(subparsers: Any) -> None:
    rollback_parser = subparsers.add_parser(
        "rollback",
        help="Reverse one completed apply journal with a separate durable journal.",
        description=(
            "Verify one completed apply journal and atomically restore every approved "
            "member to its original source path in reverse operation order."
        ),
    )
    rollback_parser.add_argument("plan", type=Path)
    rollback_parser.add_argument("--preflight", type=Path, required=True)
    rollback_parser.add_argument("--run-provenance", type=Path, required=True)
    rollback_parser.add_argument("--apply-journal", type=Path, required=True)
    rollback_parser.add_argument("--source-root", type=Path, required=True)
    rollback_parser.add_argument("--destination-root", type=Path, required=True)
    rollback_parser.add_argument("--rollback-journal", type=Path)
    rollback_parser.add_argument("--approve-plan-sha256", required=True)
    rollback_parser.add_argument("--approve-review-session-sha256", required=True)
    rollback_parser.add_argument("--approve-source-revision", required=True)
    rollback_parser.add_argument(
        "--scope",
        type=Path,
        help="Same immutable apply-scope artifact used by the scoped apply journal.",
    )
    rollback_parser.add_argument(
        "--approve-scope-sha256",
        help="Exact SHA-256 of the supplied immutable apply-scope artifact.",
    )
    rollback_parser.add_argument(
        "--confirm-rollback",
        help=(
            "Exact confirmation token printed by --check-only. If omitted, an "
            "interactive terminal must type the displayed token."
        ),
    )
    rollback_parser.add_argument(
        "--check-only",
        action="store_true",
        help=(
            "Verify the completed apply journal and every live destination fingerprint "
            "without restoring any media."
        ),
    )
    rollback_parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume only from the exact existing rollback journal.",
    )
    rollback_parser.add_argument("--json", action="store_true", dest="json_output")
    rollback_parser.set_defaults(handler=_run_rollback)


def _run_rollback(args: argparse.Namespace) -> int:
    try:
        plan_path = cast(Path, args.plan).expanduser().resolve(strict=True)
        preflight_path = cast(Path, args.preflight).expanduser().resolve(strict=True)
        provenance_path = (
            cast(Path, args.run_provenance).expanduser().resolve(strict=True)
        )
        apply_journal_path = (
            cast(Path, args.apply_journal).expanduser().resolve(strict=True)
        )
        source_root, destination_root = validate_apply_roots(
            cast(Path, args.source_root).expanduser(),
            cast(Path, args.destination_root).expanduser(),
        )
        rollback_journal_arg = cast(Path | None, args.rollback_journal)
        rollback_journal_path = (
            rollback_journal_arg.expanduser().resolve(strict=False)
            if rollback_journal_arg is not None
            else None
        )
        if apply_journal_path in {plan_path, preflight_path, provenance_path}:
            raise RollbackExecutionError(
                "apply journal must be distinct from plan/provenance inputs"
            )
        if rollback_journal_path is not None and rollback_journal_path in {
            plan_path,
            preflight_path,
            provenance_path,
            apply_journal_path,
        }:
            raise RollbackExecutionError(
                "rollback journal must be distinct from every rollback input"
            )

        prepared_apply = prepare_apply(
            plan_path,
            preflight_path,
            provenance_path,
            approved_plan_sha256=cast(str, args.approve_plan_sha256).casefold(),
            approved_review_session_sha256=cast(
                str, args.approve_review_session_sha256
            ).casefold(),
            approved_source_revision=cast(str, args.approve_source_revision).casefold(),
            separate_roots=source_root != destination_root,
        )
        prepared_apply = bind_optional_scope(args, prepared_apply)
        current_revision = detect_source_revision()
        if current_revision.state != "git":
            raise RollbackExecutionError(
                "rollback requires a verifiable clean Git source revision"
            )
        if current_revision.dirty:
            raise RollbackExecutionError(
                "rollback refuses to run from a dirty source checkout"
            )
        if current_revision.commit != prepared_apply.source_revision:
            raise RollbackExecutionError(
                "running source revision does not match the approved plan"
            )

        prepared = prepare_rollback(prepared_apply, apply_journal_path)
        token = rollback_token(prepared, source_root, destination_root)
        check_only = bool(args.check_only)
        if check_only:
            result = execute_rollback(
                prepared,
                source_root,
                destination_root,
                rollback_journal_path=None,
                check_only=True,
                resume=False,
            )
        else:
            supplied = cast(str | None, args.confirm_rollback)
            if supplied is None:
                if not sys.stdin.isatty():
                    raise RollbackExecutionError(
                        "non-interactive rollback requires --confirm-rollback"
                    )
                print(
                    "Exact rollback approval required. This will atomically restore "
                    f"{total_rollback_members(prepared)} files in "
                    f"{len(prepared.prepared_apply.contract.groups)} operation groups."
                )
                print(f"Source root:       {source_root}")
                print(f"Destination root:  {destination_root}")
                if prepared_apply.apply_scope_sha256 is not None:
                    print(f"Apply scope SHA:   {prepared_apply.apply_scope_sha256}")
                print(f"Apply journal SHA: {prepared.apply_journal_sha256}")
                print(f"Confirmation token:\n{token}")
                supplied = input("Type the exact rollback confirmation token: ").strip()
            if supplied != token:
                raise RollbackExecutionError(
                    "rollback confirmation does not match the exact plan, review, "
                    "revision, apply journal, scope, and roots"
                )
            result = execute_rollback(
                prepared,
                source_root,
                destination_root,
                rollback_journal_path=rollback_journal_path,
                check_only=False,
                resume=bool(args.resume),
            )
    except KeyboardInterrupt:
        print(
            "Rollback interrupted; leave restored source files in place and use "
            "--resume only with the exact rollback journal after checking the reported "
            "state.",
            file=sys.stderr,
        )
        return 130
    except (
        ApplyExecutionError,
        ApplyFilesystemError,
        ApplyScopeError,
        RollbackExecutionError,
        OSError,
        UnicodeError,
        ValueError,
    ) as exc:
        print(f"Rollback failed safely: {exc}", file=sys.stderr)
        return ROLLBACK_FAILED_EXIT

    payload = result.to_dict()
    if prepared_apply.apply_scope_sha256 is not None:
        payload["apply_scope_sha256"] = prepared_apply.apply_scope_sha256
    if bool(args.json_output):
        if check_only:
            payload["confirmation_token"] = token
        print(json.dumps(payload, sort_keys=True, separators=(",", ":")))
    elif check_only:
        print(
            "Rollback check ready: "
            f"plan={result.plan_sha256} groups={result.groups_total} "
            f"members={total_rollback_members(prepared)}"
        )
        if prepared_apply.apply_scope_sha256 is not None:
            print(f"Apply scope SHA-256: {prepared_apply.apply_scope_sha256}")
        print(f"Apply journal SHA-256: {prepared.apply_journal_sha256}")
        print(f"Confirmation token:\n{token}")
    else:
        print(
            "Rollback complete: "
            f"plan={result.plan_sha256} groups={result.groups_completed}/"
            f"{result.groups_total} restored={result.members_restored} "
            f"recovered={result.members_recovered} "
            f"journal={result.rollback_journal_path}"
        )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    # A bare `jmo` is the friendly first-run entrypoint: it asks for a folder and
    # organizes it. `jmo wizard` is the step-by-step setup for the reviewed flow.
    effective_argv = list(sys.argv[1:] if argv is None else argv)
    if not effective_argv:
        return run_simple_start()
    parser = build_parser()
    args = parser.parse_args(effective_argv)
    handler = cast(CommandHandler, args.handler)
    return handler(args)
