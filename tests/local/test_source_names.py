"""Names that already exist on disk do not have to follow JMO's naming rules."""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Mapping
from pathlib import Path

import pytest

from jellyfin_show_organizer.apply_contract import (
    ApplyContract,
    ApplyMember,
    ApplyMemberRole,
    ApplyOperationGroup,
)
from jellyfin_show_organizer.apply_execution import PreparedApply, execute_apply
from jellyfin_show_organizer.models import TerminalStatus
from jellyfin_show_organizer.paths import has_drive_prefix
from jellyfin_show_organizer.planner import (
    PlanningConfig,
    PlanningOutcome,
    execute_plan,
)
from jellyfin_show_organizer.preflight import _source_path_codes
from jellyfin_show_organizer.rollback_execution import (
    execute_rollback,
    prepare_rollback,
)

pytestmark = pytest.mark.local

SHOW = "Harbor Caf\u00e9"
DECOMPOSED = unicodedata.normalize("NFD", SHOW)
posix_names = pytest.mark.skipif(
    os.name == "nt", reason="Windows does not allow these names"
)


def _library(tmp_path: Path, *relative_paths: str) -> dict[str, bytes]:
    (tmp_path / "Organized").mkdir()
    contents = {}
    for index, relative in enumerate(relative_paths):
        path = tmp_path / "Shows" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        contents[relative] = f"fixture {index}".encode()
        path.write_bytes(contents[relative])
    return contents


def _plan(tmp_path: Path, show: str = SHOW) -> PlanningOutcome:
    def getter(url: str, params: Mapping[str, str] | None = None) -> object:
        del params
        if "search/shows" in url:
            return [{"show": {"id": 7, "name": show, "premiered": "2020-01-01"}}]
        if not url.endswith("/episodes"):
            return []
        return [
            {
                "id": number,
                "season": 1,
                "number": number,
                "name": f"Chapter {number}",
                "airdate": f"2020-01-0{number}",
                "type": "regular",
            }
            for number in (1, 2)
        ]

    return execute_plan(
        PlanningConfig(
            shows_root=tmp_path / "Shows",
            destination_root=tmp_path / "Organized",
            output_dir=tmp_path / "audit",
            cache_dir=tmp_path / "cache",
        ),
        getter,
    )


def _prepared(outcome: PlanningOutcome) -> PreparedApply:
    (record,) = outcome.plan.records
    assert record.destination is not None
    members = [
        ApplyMember(
            role=ApplyMemberRole.VIDEO,
            source_relative_path=record.source.relative_path,
            destination_relative_path=record.destination,
            fingerprint=record.source.fingerprint,
        )
    ]
    for companion in outcome.plan.companions:
        assert companion.destination is not None and companion.fingerprint is not None
        members.append(
            ApplyMember(
                role=ApplyMemberRole.COMPANION,
                source_relative_path=companion.relative_path,
                destination_relative_path=companion.destination,
                fingerprint=companion.fingerprint,
            )
        )
    return PreparedApply(
        contract=ApplyContract(
            plan_sha256=outcome.preflight.plan_hash,
            groups=(ApplyOperationGroup(group_id="op-1", members=tuple(members)),),
        ),
        review_session_sha256="b" * 64,
        source_revision="c" * 40,
    )


@pytest.mark.parametrize(
    ("show", "folder", "stem"),
    [
        pytest.param(SHOW, DECOMPOSED, DECOMPOSED, id="decomposed"),
        pytest.param(
            "Who Knows", "Who Knows?", "Who Knows?", id="question", marks=posix_names
        ),
        pytest.param(
            "Harbor: Lights",
            "Harbor: Lights",
            'Harbor: "Lights"',
            id="colon",
            marks=posix_names,
        ),
        pytest.param("H.A.R.B.", "H.A.R.B.", "H.A.R.B.", id="dot", marks=posix_names),
        pytest.param("M: Files", "M: Files", "M: Files", id="drive", marks=posix_names),
    ],
)
def test_existing_names_are_planned_applied_and_rolled_back(
    tmp_path: Path,
    show: str,
    folder: str,
    stem: str,
) -> None:
    video = f"{folder}/{stem} S01E01.mkv"
    subtitle = f"{folder}/{stem} S01E01.en.srt"
    contents = _library(tmp_path, video, subtitle)

    outcome = _plan(tmp_path, show)

    (record,) = outcome.plan.records
    assert record.source.relative_path == video
    assert record.status is TerminalStatus.MATCHED
    assert outcome.preflight.ready, outcome.preflight.findings
    # The new name still follows every portable naming rule.
    assert record.destination is not None
    assert unicodedata.is_normalized("NFC", record.destination)
    assert not set('<>:"|?*') & set(record.destination)

    shows, organized = tmp_path / "Shows", tmp_path / "Organized"
    prepared = _prepared(outcome)
    journal = tmp_path / "apply.jsonl"
    execute_apply(prepared, shows, organized, journal_path=journal)
    assert (organized / record.destination).read_bytes() == contents[video]
    assert not (shows / video).exists()

    execute_rollback(
        prepare_rollback(prepared, journal),
        shows,
        organized,
        rollback_journal_path=tmp_path / "rollback.jsonl",
    )
    for relative, content in contents.items():
        assert (shows / relative).read_bytes() == content


def test_two_spellings_of_one_name_are_refused(tmp_path: Path) -> None:
    _library(tmp_path, f"{SHOW}/{SHOW} S01E01.mkv", f"{SHOW}/{DECOMPOSED} S01E01.mkv")
    if len(list((tmp_path / "Shows" / SHOW).iterdir())) == 1:
        pytest.skip("this filesystem treats both spellings as one file")

    with pytest.raises(ValueError, match="supplied more than once"):
        _plan(tmp_path)


@pytest.mark.parametrize(
    ("name", "codes"),
    [
        ("Show?/a.mkv", ("source-component-forbidden-character",)),
        ("Show./a.mkv", ("source-component-trailing-dot-space",)),
        ("Con/a.mkv", ("source-component-windows-reserved",)),
        (f"{DECOMPOSED}/a.mkv", ()),
    ],
)
def test_windows_still_refuses_names_it_cannot_hold(
    name: str, codes: tuple[str, ...]
) -> None:
    assert _source_path_codes(name, windows=True) == codes
    assert _source_path_codes(name, windows=False) == ()


@pytest.mark.parametrize("windows", [True, False])
@pytest.mark.parametrize(
    "name", ["/abs.mkv", "../a.mkv", "a/../../b.mkv", "C:/a.mkv", "C:a.mkv"]
)
def test_paths_that_leave_the_root_are_refused_everywhere(
    name: str, windows: bool
) -> None:
    assert "source-root-escape" in _source_path_codes(name, windows=windows)


def test_only_windows_reads_a_spaced_letter_and_colon_as_a_drive() -> None:
    assert has_drive_prefix("M: Files/a.mkv", windows=True)
    assert not has_drive_prefix("M: Files/a.mkv", windows=False)
    assert has_drive_prefix("M:/a.mkv", windows=False)
    assert not has_drive_prefix("Show: Files/a.mkv", windows=True)
