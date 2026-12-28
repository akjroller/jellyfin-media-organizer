"""Files without an extension next to a video never crash planning."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from jellyfin_show_organizer.planner import (
    PlanningConfig,
    PlanningOutcome,
    execute_plan,
)
from jellyfin_show_organizer.schema import (
    LEGACY_PLAN_SCHEMA_VERSION,
    ManifestValidationError,
    load_plan_schema,
    plan_to_manifest,
    validate_manifest,
)

pytestmark = pytest.mark.local

VIDEO = "Harbor Lights/Harbor Lights S01E01.mkv"


def _getter(url: str, params: Mapping[str, str] | None = None) -> object:
    del params
    if "search/shows" in url:
        return [{"show": {"id": 7, "name": "Harbor Lights", "premiered": "2020-01-01"}}]
    if url.endswith("/episodes"):
        return [
            {
                "id": 71,
                "season": 1,
                "number": 1,
                "name": "Arrival",
                "airdate": "2020-01-01",
                "type": "regular",
            }
        ]
    return []


def _plan(tmp_path: Path, *neighbours: str) -> PlanningOutcome:
    shows = tmp_path / "Shows"
    organized = tmp_path / "Organized"
    organized.mkdir()
    for relative in (VIDEO, *(f"Harbor Lights/{name}" for name in neighbours)):
        path = shows / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
    return execute_plan(
        PlanningConfig(
            shows_root=shows,
            destination_root=organized,
            output_dir=tmp_path / "audit",
            cache_dir=tmp_path / "cache",
        ),
        _getter,
    )


def test_hidden_files_and_documents_are_left_alone(tmp_path: Path) -> None:
    names = (".DS_Store", "LICENSE", "README")

    outcome = _plan(tmp_path, *names)

    assert outcome.preflight.ready
    companions = {
        companion.relative_path.rpartition("/")[2]: companion
        for companion in outcome.plan.companions
    }
    assert set(companions) == set(names)
    for companion in companions.values():
        assert companion.extension == ""
        assert companion.status.value == "ignored"
        assert companion.reason == "known-non-media-file"
        assert companion.destination is None
    written = json.loads((tmp_path / "audit" / "plan.json").read_text("utf-8"))
    validate_manifest(written)


def test_an_unknown_file_without_extension_is_reported(tmp_path: Path) -> None:
    outcome = _plan(tmp_path, "mystery")

    assert not outcome.preflight.ready
    (companion,) = outcome.plan.companions
    assert companion.status.value == "unresolved"
    assert companion.reason == "unsupported-adjacent-file"


def test_only_the_current_plan_schema_allows_an_empty_extension(
    tmp_path: Path,
) -> None:
    manifest = plan_to_manifest(_plan(tmp_path, ".DS_Store").plan)
    validate_manifest(manifest)

    with pytest.raises(ManifestValidationError, match="companions"):
        validate_manifest({**manifest, "schema_version": LEGACY_PLAN_SCHEMA_VERSION})

    current = load_plan_schema()["$defs"]["companion"]
    legacy = load_plan_schema(LEGACY_PLAN_SCHEMA_VERSION)["$defs"]["companion"]
    assert current["required"] == legacy["required"]
    assert set(current["properties"]) == set(legacy["properties"])
