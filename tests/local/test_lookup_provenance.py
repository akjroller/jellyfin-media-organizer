"""A plan records every metadata lookup it relied on, TMDb included."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from jellyfin_show_organizer import planner, review_execution
from jellyfin_show_organizer.planner import PlanningConfig, PlanningOutcome
from jellyfin_show_organizer.schema import stable_plan_hash
from jellyfin_show_organizer.tmdb_cache import TMDB_SEARCH_URL

pytestmark = pytest.mark.local

SHOW = "Harbor Lights"


def _tvmaze(url: str, params: Mapping[str, str] | None = None) -> object:
    del params
    if "search/shows" in url:
        # Two equally good answers, so TMDb is asked to break the tie.
        return [
            {"show": {"id": 7, "name": SHOW, "premiered": "2020-01-01"}},
            {"show": {"id": 8, "name": f"{SHOW} Tonight", "premiered": "2021-01-01"}},
        ]
    if url.endswith("/episodes"):
        return [
            {
                "id": 71,
                "season": 1,
                "number": 1,
                "name": "Chapter 1",
                "airdate": "2020-01-01",
                "type": "regular",
            }
        ]
    return []


@pytest.mark.parametrize(
    "execute", [planner.execute_plan, review_execution.execute_plan]
)
def test_tmdb_lookups_are_part_of_the_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    execute: Callable[..., PlanningOutcome],
) -> None:
    def tmdb(url: str, params: Mapping[str, str] | None = None) -> object:
        del params
        assert url == TMDB_SEARCH_URL
        return {
            "results": [{"id": 100, "name": SHOW, "first_air_date": "2020-01-01"}],
        }

    for module in (planner, review_execution):
        monkeypatch.setattr(module, "tmdb_http_getter", lambda _token: tmdb)
    monkeypatch.setenv("JMO_TMDB_ACCESS_TOKEN", "synthetic-token")
    video = tmp_path / "Shows" / SHOW / f"{SHOW} S01E01.mkv"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"fixture")
    (tmp_path / "Organized").mkdir()

    def run(name: str, *, offline: bool = False) -> PlanningOutcome:
        return execute(
            PlanningConfig(
                shows_root=tmp_path / "Shows",
                destination_root=tmp_path / "Organized",
                output_dir=tmp_path / name,
                cache_dir=tmp_path / "cache",
                offline=offline,
            ),
            _tvmaze,
        )

    outcome = run("audit")

    assert outcome.plan.provenance is not None
    snapshots = outcome.plan.provenance.cache_snapshots
    assert [
        (snapshot.provider, snapshot.kind)
        for snapshot in snapshots
        if snapshot.provider == "tmdb"
    ] == [("tmdb", "search")]
    assert {snapshot.provider for snapshot in snapshots} == {"tmdb", "tvmaze"}
    # Replaying the same lookups from the cache gives the same plan.
    assert stable_plan_hash(run("replay", offline=True).plan) == stable_plan_hash(
        outcome.plan
    )
