from __future__ import annotations

import hashlib
import json
import os
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import cast

from . import __version__
from .destination import (
    DestinationPolicy,
    DestinationStatus,
    build_episode_destination,
    build_extra_destination,
)
from .duplicate_classifier import (
    DuplicateCandidate,
    DuplicateDisposition,
    DuplicatePreference,
    classify_duplicate_candidates,
)
from .episode_assignment import (
    AssignmentStatus,
    SourceEpisodeAssignment,
    SourceEpisodeInput,
    assign_episode_group_with_provider,
)
from .extra_classifier import ExtraClassification, ExtraDisposition, classify_extra
from .extra_naming import derive_extra_display_identity
from .inventory import (
    AuthorizedShowsRoot,
    InventoryRecord,
    InventoryStatus,
    authorize_shows_root,
    scan_videos,
    skipped_inventory_records,
)
from .models import (
    CacheSnapshot,
    CanonicalShow,
    CompanionPlanRecord,
    CompanionStatus,
    MatchEvidence,
    OrganizerPlan,
    ParseResult,
    PlanEpisode,
    PlanProvenance,
    PlanRecord,
    SourceFile,
    TerminalStatus,
)
from .overrides import EpisodeDecisionOverride, OverrideCatalog, load_overrides
from .preflight import (
    PreflightRecord,
    PreflightResult,
    PreflightStatus,
    authorize_destination_root,
    preflight_plan,
)
from .provider_aliases import TvmazeAliasProviderAdapter
from .provider_http import (  # re-exported for existing callers
    TVMAZE_MIN_INTERVAL_SECONDS,
    ProviderHttpError as ProviderHttpError,
    ThrottledJsonGetter,
)
from .providers import (
    AutoProviderAdapter,
    MetadataProvider,
    ProviderEpisode,
    TmdbProviderAdapter,
)
from .reports import AuditBundle, write_audit_bundle
from .run_provenance import (
    build_run_provenance,
    detect_source_revision,
    render_run_provenance,
)
from .schema import PLAN_SCHEMA_VERSION, stable_plan_hash
from .show_resolver import (
    ResolutionStatus,
    ShowResolution,
    resolve_show_group_with_provider,
)
from .sidecars import (
    AdjacentFile,
    SidecarDiscovery,
    companion_destinations,
    discover_sidecars,
)
from .tmdb_cache import TmdbCatalogCache, tmdb_http_getter
from .tvmaze_cache import (
    CacheRecord,
    CacheState,
    Clock,
    JsonGetter,
    TvmazeCatalogCache,
)


class PlanningConfigurationError(ValueError):
    """Raised when a requested plan cannot be run within the safety contract."""


@dataclass(frozen=True, slots=True)
class PlanningConfig:
    shows_root: Path
    destination_root: Path
    output_dir: Path
    cache_dir: Path
    overrides_path: Path | None = None
    offline: bool = False
    refresh: bool = False
    provider_strategy: str = "auto"
    max_path_length: int = 240
    max_component_length: int = 180

    def __post_init__(self) -> None:
        if self.offline and self.refresh:
            raise PlanningConfigurationError(
                "offline and refresh modes cannot be enabled together"
            )
        if self.provider_strategy not in {"auto", "tvmaze"}:
            raise PlanningConfigurationError("provider_strategy must be auto or tvmaze")
        DestinationPolicy(
            max_path_length=self.max_path_length,
            max_component_length=self.max_component_length,
        )

    @property
    def snapshot_id(self) -> str:
        payload = {
            "schema_version": 1,
            "destination_policy": {
                "include_year": True,
                "max_component_length": self.max_component_length,
                "max_path_length": self.max_path_length,
            },
            # Keep the existing config identity stable.  Auto mode only adds
            # optional evidence when a TMDb token is configured; the actual
            # cache snapshots and plan hash still bind the resulting run.
            "provider": "tvmaze",
        }
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True, slots=True)
class PlanningOutcome:
    plan: OrganizerPlan
    preflight: PreflightResult
    bundle: AuditBundle
    provider_failure: bool
    provider_strategy: str = "tvmaze"
    provider_names: tuple[str, ...] = ("tvmaze",)
    tmdb_available: bool = False
    skipped_inventory: tuple[InventoryRecord, ...] = ()


class TrackingTvmazeCatalogCache(TvmazeCatalogCache):
    def __init__(
        self,
        root: Path,
        *,
        offline: bool,
        refresh: bool,
        clock: Clock | None = None,
    ) -> None:
        if clock is None:
            super().__init__(root, offline=offline, refresh=refresh)
        else:
            super().__init__(root, offline=offline, refresh=refresh, clock=clock)
        self.records: dict[tuple[str, str], CacheRecord] = {}

    def _track(self, record: CacheRecord) -> CacheRecord:
        self.records[(record.kind.value, record.request_key)] = record
        return record

    def search_show(self, title: str, getter: JsonGetter) -> CacheRecord:
        return self._track(super().search_show(title, getter))

    def episode_catalog(self, tvmaze_id: int, getter: JsonGetter) -> CacheRecord:
        return self._track(super().episode_catalog(tvmaze_id, getter))


class TrackingTmdbCatalogCache(TmdbCatalogCache):
    def __init__(
        self, root: Path, *, offline: bool, refresh: bool, clock: Clock | None = None
    ) -> None:
        if clock is None:
            super().__init__(root, offline=offline, refresh=refresh)
        else:
            super().__init__(root, offline=offline, refresh=refresh, clock=clock)
        self.records: dict[tuple[str, str], CacheRecord] = {}

    def _track(self, record: CacheRecord) -> CacheRecord:
        self.records[(record.kind.value, record.request_key)] = record
        return record

    def search_show(self, title: str, getter: JsonGetter) -> CacheRecord:
        return self._track(super().search_show(title, getter))

    def episode_catalog(self, tmdb_id: int, getter: JsonGetter) -> CacheRecord:
        return self._track(super().episode_catalog(tmdb_id, getter))


# One shared, throttled getter keeps every planning, review, and wizard call
# within TVMaze's published rate limit for the whole process.
http_json_getter: JsonGetter = ThrottledJsonGetter(
    headers={"Accept": "application/json", "User-Agent": f"JMO/{__version__}"},
    min_interval=TVMAZE_MIN_INTERVAL_SECONDS,
)


def _path_key(value: str) -> tuple[str, str]:
    return unicodedata.normalize("NFKC", value).casefold(), value


def _operation_group_id(relative_path: str) -> str:
    normalized = unicodedata.normalize("NFKC", relative_path).casefold()
    return "op-" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:20]


def _show_group_key(source: SourceFile, classification: ExtraClassification) -> str:
    path = PurePosixPath(source.relative_path)
    if len(path.parts) > 1:
        return path.parts[0]
    if classification.parse.series_hint:
        return classification.parse.series_hint
    return path.stem


def _combine_evidence(*values: MatchEvidence) -> MatchEvidence:
    return MatchEvidence(
        method="+".join(value.method for value in values),
        confidence=min(value.confidence for value in values),
        reasons=tuple(reason for value in values for reason in value.reasons),
        candidates=tuple(
            candidate for value in values for candidate in value.candidates
        ),
    )


def _provider_season_parse(  # pragma: no cover - exercised through planning integration
    parse: ParseResult,
    season_map: Mapping[int, int],
) -> tuple[ParseResult, tuple[str, ...]]:
    """Translate an explicitly configured source season to provider numbering."""

    if parse.season is None or parse.season not in season_map:
        return parse, ()
    target = season_map[parse.season]
    return (
        replace(parse, season=target),
        (f"provider-season-remap:S{parse.season:02d}->S{target:02d}",),
    )


def _classification_evidence(classification: ExtraClassification) -> MatchEvidence:
    confidence = 1.0 if classification.disposition is ExtraDisposition.EXTRA else 0.0
    return MatchEvidence(
        method="extra-classification",
        confidence=confidence,
        reasons=classification.reasons,
    )


def _episode_decision_evidence(decision: EpisodeDecisionOverride) -> MatchEvidence:
    return MatchEvidence(
        method="episode-decision-override",
        confidence=1.0,
        reasons=(
            f"episode-decision-provider:{decision.show_provider_identity.key}",
            f"episode-decision-numbering-mode:{decision.numbering_mode.value}",
            *decision.reasons,
        ),
    )


def _reason(evidence: MatchEvidence) -> str:
    return "; ".join(evidence.reasons) or evidence.method


def _plan_episode(episode: ProviderEpisode) -> PlanEpisode:
    return PlanEpisode(
        provider_identity=episode.identity,
        season=episode.season,
        number=episode.number,
        title=episode.title,
        airdate=episode.airdate,
    )


_DUPLICATE_PROVIDER_EPISODE_PREFIX = "duplicate-provider-episode-assignment:"
_PROVIDER_EPISODE_DUPLICATE_CANDIDATE = "provider-episode-duplicate-candidate"


def _duplicate_provider_claims(
    assignment: SourceEpisodeAssignment,
) -> tuple[str, ...]:
    return tuple(
        sorted(
            reason.removeprefix(_DUPLICATE_PROVIDER_EPISODE_PREFIX)
            for reason in assignment.evidence.reasons
            if reason.startswith(_DUPLICATE_PROVIDER_EPISODE_PREFIX)
        )
    )


def _duplicate_claim_components(
    claims_by_source: Mapping[str, tuple[str, ...]],
) -> tuple[tuple[str, ...], ...]:
    remaining = set(claims_by_source)
    components: list[tuple[str, ...]] = []
    while remaining:
        seed = min(remaining, key=_path_key)
        component = {seed}
        frontier = [seed]
        remaining.remove(seed)
        while frontier:
            current = frontier.pop()
            current_claims = set(claims_by_source[current])
            connected = sorted(
                (
                    source
                    for source in remaining
                    if current_claims.intersection(claims_by_source[source])
                ),
                key=_path_key,
            )
            for source in connected:
                remaining.remove(source)
                component.add(source)
                frontier.append(source)
        components.append(tuple(sorted(component, key=_path_key)))
    return tuple(components)


def _recover_equivalent_provider_episode_duplicates(
    show: CanonicalShow,
    sources: tuple[SourceEpisodeInput, ...],
    assignments: Mapping[str, SourceEpisodeAssignment],
    provider: MetadataProvider,
) -> dict[str, SourceEpisodeAssignment]:
    """Recover only exact-set duplicate claims after the strict overlap guard fires.

    The normal group assignment remains fail-closed. Sources are re-evaluated one at
    a time solely to recover the provider episodes that the strict duplicate guard
    deliberately removed. A connected overlap component is promoted only when every
    member independently matches and every member has the exact same complete
    provider-episode identity set. Partial overlaps therefore remain suspicious.
    """

    claims_by_source = {
        source.source_key: claims
        for source in sources
        if (assignment := assignments.get(source.source_key)) is not None
        and assignment.status is AssignmentStatus.SUSPICIOUS
        and (claims := _duplicate_provider_claims(assignment))
    }
    if len(claims_by_source) < 2:
        return {}

    source_by_key = {source.source_key: source for source in sources}
    recovered: dict[str, SourceEpisodeAssignment] = {}
    for component in _duplicate_claim_components(claims_by_source):
        if len(component) < 2:
            continue

        individual: dict[str, SourceEpisodeAssignment] = {}
        complete_sets: set[tuple[str, ...]] = set()
        valid = True
        for source_key in component:
            result = assign_episode_group_with_provider(
                show,
                (source_by_key[source_key],),
                provider,
            )
            if len(result.assignments) != 1:
                valid = False
                break
            assignment = result.assignments[0]
            if (
                assignment.status is not AssignmentStatus.MATCHED
                or not assignment.episodes
            ):
                valid = False
                break
            complete_set = tuple(
                sorted(episode.identity.key for episode in assignment.episodes)
            )
            if len(complete_set) != len(set(complete_set)):
                valid = False
                break
            individual[source_key] = assignment
            complete_sets.add(complete_set)

        if not valid or len(individual) != len(component) or len(complete_sets) != 1:
            continue

        episode_set = next(iter(complete_sets))
        set_reason = "provider-episode-duplicate-set:" + ",".join(episode_set)
        for source_key in component:
            assignment = individual[source_key]
            original = assignments[source_key]
            duplicate_reasons = tuple(
                reason
                for reason in original.evidence.reasons
                if reason.startswith(_DUPLICATE_PROVIDER_EPISODE_PREFIX)
            )
            recovered[source_key] = replace(
                assignment,
                evidence=replace(
                    assignment.evidence,
                    reasons=(
                        *assignment.evidence.reasons,
                        *duplicate_reasons,
                        _PROVIDER_EPISODE_DUPLICATE_CANDIDATE,
                        set_reason,
                    ),
                ),
            )
    return recovered


def _unresolved_show_records(
    sources: tuple[SourceFile, ...],
    classifications: Mapping[str, ExtraClassification],
    resolution: ShowResolution,
) -> list[PlanRecord]:
    status = (
        TerminalStatus.SUSPICIOUS
        if resolution.status is ResolutionStatus.SUSPICIOUS
        else TerminalStatus.UNRESOLVED
    )
    return [
        PlanRecord(
            source=source,
            status=status,
            parse=classifications[source.relative_path].parse,
            evidence=resolution.evidence,
            operation_group_id=_operation_group_id(source.relative_path),
            reason=_reason(resolution.evidence),
        )
        for source in sources
    ]


def _plan_resolved_group(
    sources: tuple[SourceFile, ...],
    classifications: Mapping[str, ExtraClassification],
    resolution: ShowResolution,
    provider: MetadataProvider,
    destination_policy: DestinationPolicy,
    overrides: OverrideCatalog,
) -> list[PlanRecord]:
    assert resolution.show is not None
    show = resolution.show
    show_override = overrides.matching_show(
        show.source_key,
        tuple(
            classification.parse.series_hint
            for source in sources
            if (
                classification := classifications[source.relative_path]
            ).parse.series_hint
        ),
    )
    season_map = dict(show_override.season_map) if show_override is not None else {}
    records: list[PlanRecord] = []
    episode_sources: list[SourceEpisodeInput] = []
    decision_evidence: dict[str, MatchEvidence] = {}

    for source in sources:
        classification = classifications[source.relative_path]
        group_id = _operation_group_id(source.relative_path)
        decision = overrides.episode_decision_for(source.relative_path)
        if decision is not None:
            if classification.disposition is not ExtraDisposition.EPISODE_CANDIDATE:
                raise PlanningConfigurationError(
                    "episode decision source is not an episode candidate"
                )
            if decision.show_provider_identity != show.provider_identity:
                raise PlanningConfigurationError(
                    "episode decision provider identity conflicts with resolved show"
                )
            if decision.numbering_mode is not show.numbering_mode:
                raise PlanningConfigurationError(
                    "episode decision numbering mode conflicts with resolved show"
                )
        if classification.disposition in {
            ExtraDisposition.SUSPICIOUS,
            ExtraDisposition.UNRESOLVED,
        }:
            evidence = _combine_evidence(
                resolution.evidence,
                _classification_evidence(classification),
            )
            status = (
                TerminalStatus.SUSPICIOUS
                if classification.disposition is ExtraDisposition.SUSPICIOUS
                else TerminalStatus.UNRESOLVED
            )
            records.append(
                PlanRecord(
                    source=source,
                    status=status,
                    parse=classification.parse,
                    show=show,
                    evidence=evidence,
                    operation_group_id=group_id,
                    reason=_reason(evidence),
                )
            )
            continue

        if classification.disposition is ExtraDisposition.EXTRA:
            assert classification.decision is not None
            naming = derive_extra_display_identity(
                source.relative_path,
                classification.decision.kind,
                show_title=show.title,
                title_hint=classification.parse.title_hint,
            )
            destination = build_extra_destination(
                show,
                source_key=source.relative_path,
                extra=classification.decision,
                source_extension=source.extension,
                display_title=classification.parse.title_hint,
                policy=destination_policy,
            )
            evidence = _combine_evidence(
                resolution.evidence,
                _classification_evidence(classification),
                MatchEvidence(
                    method="extra-naming",
                    confidence=1.0,
                    reasons=naming.reasons,
                ),
            )
            if destination.status is DestinationStatus.READY:
                records.append(
                    PlanRecord(
                        source=source,
                        status=TerminalStatus.EXTRA,
                        parse=classification.parse,
                        show=show,
                        evidence=evidence,
                        destination=destination.relative_path,
                        extra=classification.decision,
                        operation_group_id=group_id,
                    )
                )
            else:
                records.append(
                    PlanRecord(
                        source=source,
                        status=TerminalStatus.UNRESOLVED,
                        parse=classification.parse,
                        show=show,
                        evidence=evidence,
                        extra=classification.decision,
                        operation_group_id=group_id,
                        reason="; ".join(destination.reasons),
                    )
                )
            continue

        effective_parse, season_remap_reasons = _provider_season_parse(
            classification.parse, season_map
        )
        if season_remap_reasons:
            decision_evidence[source.relative_path] = MatchEvidence(
                method="provider-season-remap",
                confidence=1.0,
                reasons=season_remap_reasons,
            )
        if decision is not None:
            effective_parse = decision.apply_to(effective_parse)
            decision_evidence[source.relative_path] = _episode_decision_evidence(
                decision
            )
        episode_sources.append(
            SourceEpisodeInput(
                source_key=source.relative_path,
                parse=effective_parse,
                explicit_decision=decision is not None,
            )
        )

    if not episode_sources:
        return records

    assignment_group = assign_episode_group_with_provider(
        show, episode_sources, provider
    )
    assignments = {
        assignment.source_key: assignment for assignment in assignment_group.assignments
    }
    assignments.update(
        _recover_equivalent_provider_episode_duplicates(
            show,
            tuple(episode_sources),
            assignments,
            provider,
        )
    )
    sources_by_path = {source.relative_path: source for source in sources}
    for source_input in episode_sources:
        source = sources_by_path[source_input.source_key]
        assignment = assignments[source.relative_path]
        evidence_parts = [resolution.evidence]
        local_decision_evidence = decision_evidence.get(source.relative_path)
        if local_decision_evidence is not None:
            evidence_parts.append(local_decision_evidence)
        evidence_parts.append(assignment.evidence)
        evidence = _combine_evidence(*evidence_parts)
        group_id = _operation_group_id(source.relative_path)
        if assignment.status is not AssignmentStatus.MATCHED:
            status = (
                TerminalStatus.SUSPICIOUS
                if assignment.status is AssignmentStatus.SUSPICIOUS
                else TerminalStatus.UNRESOLVED
            )
            records.append(
                PlanRecord(
                    source=source,
                    status=status,
                    parse=source_input.parse,
                    show=show,
                    evidence=evidence,
                    operation_group_id=group_id,
                    reason=_reason(evidence),
                )
            )
            continue

        destination = build_episode_destination(
            show,
            assignment,
            source.extension,
            policy=destination_policy,
        )
        if destination.status is not DestinationStatus.READY:
            records.append(
                PlanRecord(
                    source=source,
                    status=TerminalStatus.UNRESOLVED,
                    parse=source_input.parse,
                    show=show,
                    evidence=evidence,
                    operation_group_id=group_id,
                    provider_episodes=tuple(
                        _plan_episode(episode) for episode in assignment.episodes
                    ),
                    reason="; ".join(destination.reasons),
                )
            )
            continue

        records.append(
            PlanRecord(
                source=source,
                status=TerminalStatus.MATCHED,
                parse=source_input.parse,
                show=show,
                evidence=evidence,
                destination=destination.relative_path,
                operation_group_id=group_id,
                provider_episodes=tuple(
                    _plan_episode(episode) for episode in assignment.episodes
                ),
            )
        )
    return records


def _logical_identity(record: PlanRecord) -> str:
    assert record.show is not None
    show_identity = record.show.provider_identity.key
    if record.provider_episodes:
        episodes = ",".join(
            episode.provider_identity.key for episode in record.provider_episodes
        )
        return f"{show_identity}:episodes:{episodes}"
    if record.extra is not None:
        naming = derive_extra_display_identity(
            record.source.relative_path,
            record.extra.kind,
            show_title=record.show.title,
            title_hint=record.parse.title_hint if record.parse is not None else None,
        )
        return f"{show_identity}:extra:{record.extra.kind}:{naming.identity_key}"
    return f"{show_identity}:source:{record.source.relative_path}"


def _provider_episode_duplicate_collision_key(record: PlanRecord) -> str | None:
    # Every resolved provider episode is a potential logical destination
    # collision, regardless of whether the resolver happened to annotate the
    # source with the duplicate-candidate evidence marker.  The marker is an
    # optimization used by the resolver for ambiguous assignment families;
    # relying on it here allowed two independently resolved releases (for
    # example an MKV and an MP4 of the same episode) to pass apply and only be
    # discovered as a collision on the next scan after they were managed.
    # Grouping all resolved episode sets is fail-closed: singleton groups do
    # not produce a duplicate result, while repeated provider coordinates are
    # forced through the normal reviewed duplicate decision path.
    if record.show is None or not record.provider_episodes:
        return None
    episode_ids = tuple(
        sorted(episode.provider_identity.key for episode in record.provider_episodes)
    )
    return (
        "provider-episode-collision:"
        f"{record.show.provider_identity.key}:" + ",".join(episode_ids)
    )


def _apply_duplicate_decisions(
    records: list[PlanRecord],
    sidecars: SidecarDiscovery,
    overrides: OverrideCatalog,
) -> list[PlanRecord]:
    companions_by_video: dict[str, list[str]] = defaultdict(list)
    for group in sidecars.companions:
        companions_by_video[group.source_video].extend(
            file.relative_path for file in group.files
        )

    candidate_records = tuple(
        record
        for record in records
        if record.status in {TerminalStatus.MATCHED, TerminalStatus.EXTRA}
        and record.destination is not None
        and record.show is not None
    )
    candidate_keys = {
        _path_key(record.source.relative_path)[0] for record in candidate_records
    }
    record_keys = {_path_key(record.source.relative_path)[0] for record in records}
    configured_keys = {
        _path_key(preference.source)[0]
        for preference in overrides.duplicate_preferences
    }
    # Reviewed duplicate-group winners are historical inputs. Once a winner
    # has been moved into the managed layout, its original source path is no
    # longer present on a same-root re-scan. Keep legacy/manual references
    # fail-closed, but allow these session-bound, already-consumed decisions to
    # become inactive instead of blocking every subsequent paper run.
    stale_reviewed_keys = {
        _path_key(preference.source)[0]
        for preference in overrides.duplicate_preferences
        if any(
            reason.startswith("reviewed-duplicate-ref:")
            for reason in preference.reasons
        )
        and _path_key(preference.source)[0] not in record_keys
    }
    if configured_keys - record_keys - stale_reviewed_keys:
        raise PlanningConfigurationError(
            "duplicate preference references an unknown source"
        )
    movable_configured_keys = configured_keys & candidate_keys

    provider_collision_counts: dict[str, int] = defaultdict(int)
    provider_collision_keys: dict[str, str] = {}
    for record in candidate_records:
        collision_key = _provider_episode_duplicate_collision_key(record)
        if collision_key is not None:
            source_key = _path_key(record.source.relative_path)[0]
            provider_collision_counts[collision_key] += 1
            provider_collision_keys[source_key] = collision_key

    provider_duplicate_keys: set[str] = set()
    candidates: list[DuplicateCandidate] = []
    for record in candidate_records:
        configured = overrides.duplicate_preference_for(record.source.relative_path)
        preference = (
            DuplicatePreference(
                rank=configured.rank,
                reasons=(
                    f"local duplicate preference for {configured.source}",
                    *configured.reasons,
                ),
            )
            if configured is not None
            else (
                DuplicatePreference(
                    rank=2_000_000,
                    reasons=(
                        "already-managed destination is the canonical duplicate winner",
                    ),
                )
                if _path_key(record.source.relative_path)[0]
                == _path_key(record.destination or "")[0]
                else None
            )
        )
        source_key = _path_key(record.source.relative_path)[0]
        collision_key = provider_collision_keys.get(source_key)
        if collision_key is not None and provider_collision_counts[collision_key] > 1:
            provider_duplicate_keys.add(source_key)
        else:
            collision_key = None
        candidates.append(
            DuplicateCandidate(
                operation_key=record.source.relative_path,
                members=(
                    record.source.relative_path,
                    *sorted(
                        companions_by_video.get(record.source.relative_path, ()),
                        key=_path_key,
                    ),
                ),
                destination=collision_key or cast(str, record.destination),
                logical_identity=_logical_identity(record),
                fingerprint=record.source.fingerprint,
                preference=preference,
            )
        )

    results = classify_duplicate_candidates(candidates)
    collision_keys = {
        _path_key(candidate.operation_key)[0]
        for result in results
        for candidate in result.candidates
    }
    if provider_duplicate_keys - collision_keys:
        raise PlanningConfigurationError(
            "provider-episode duplicate candidate did not form a complete collision"
        )
    if movable_configured_keys - collision_keys:
        raise PlanningConfigurationError(
            "duplicate preference source is not part of a destination collision"
        )

    by_source = {
        record.source.relative_path: index for index, record in enumerate(records)
    }
    for result in results:
        decision = result.decision
        for candidate in result.candidates:
            index = by_source[candidate.operation_key]
            record = records[index]
            if (
                result.disposition is DuplicateDisposition.SUSPICIOUS
                or decision.winner is None
            ):
                records[index] = replace(
                    record,
                    status=TerminalStatus.SUSPICIOUS,
                    duplicate=decision,
                    reason="; ".join(decision.evidence),
                )
            elif candidate.operation_key == decision.winner:
                records[index] = replace(record, duplicate=decision)
            else:
                records[index] = replace(
                    record,
                    status=TerminalStatus.DUPLICATE,
                    duplicate=decision,
                    reason="non-destructive duplicate loser",
                )
    return records


def _adjacent_record(
    file: AdjacentFile,
    status: CompanionStatus,
) -> CompanionPlanRecord:
    return CompanionPlanRecord(
        relative_path=file.relative_path,
        extension=file.extension,
        fingerprint=file.fingerprint,
        status=status,
        reason=file.reason,
    )


def _show_folder_anchors(
    records: tuple[PlanRecord, ...],
) -> dict[str, tuple[PlanRecord, str] | str]:
    """Pick, per top-level source folder, one moving episode and its show folder.

    The value is the anchor record and destination show folder, or the reason
    series-level files from that source folder must stay where they are.
    """

    by_folder: dict[str, list[PlanRecord]] = defaultdict(list)
    for record in records:
        parts = PurePosixPath(record.source.relative_path).parts
        if len(parts) > 1:
            by_folder[_path_key(parts[0])[0]].append(record)
    anchors: dict[str, tuple[PlanRecord, str] | str] = {}
    for folder, folder_records in by_folder.items():
        moving = [
            record
            for record in folder_records
            if record.status is TerminalStatus.MATCHED
            and record.destination is not None
            and record.operation_group_id is not None
            and record.show is not None
        ]
        if not moving:
            anchors[folder] = "show-folder-has-no-moving-episode"
            continue
        show_folders = {
            PurePosixPath(cast(str, record.destination)).parts[0] for record in moving
        }
        identities = {
            cast(CanonicalShow, record.show).provider_identity for record in moving
        }
        if len(show_folders) != 1 or len(identities) != 1:
            anchors[folder] = "show-folder-has-several-shows"
            continue
        anchor = min(moving, key=lambda record: _path_key(record.source.relative_path))
        anchors[folder] = (anchor, next(iter(show_folders)))
    return anchors


def _plan_show_files(
    show_files: tuple[AdjacentFile, ...],
    records: tuple[PlanRecord, ...],
    destination_root: Path | None,
) -> list[CompanionPlanRecord]:
    """Move series-level files with one episode of their show, or leave them.

    A file moves only when its source folder resolves to exactly one show with
    a moving episode, no other source folder brings a file with the same name
    to that show, and the organized show folder does not already have it.
    Every other case leaves the file in place with a reason; none blocks a plan.
    """

    anchors = _show_folder_anchors(records)
    proposals: list[tuple[AdjacentFile, PlanRecord, str]] = []
    planned: list[CompanionPlanRecord] = []

    def stay(file: AdjacentFile, reason: str) -> None:
        planned.append(
            CompanionPlanRecord(
                relative_path=file.relative_path,
                extension=file.extension,
                fingerprint=file.fingerprint,
                status=CompanionStatus.IGNORED,
                reason=reason,
            )
        )

    for file in show_files:
        source = PurePosixPath(file.relative_path)
        decision = anchors.get(
            _path_key(source.parts[0])[0], "show-folder-has-no-moving-episode"
        )
        if isinstance(decision, str):
            stay(file, decision)
            continue
        anchor, show_folder = decision
        proposals.append((file, anchor, f"{show_folder}/{source.name.casefold()}"))

    destination_counts = Counter(
        destination.casefold() for _, _, destination in proposals
    )
    for file, anchor, destination in proposals:
        if destination_counts[destination.casefold()] > 1:
            stay(file, "show-file-collision")
        elif destination_root is not None and os.path.lexists(
            destination_root / destination
        ):
            stay(file, "destination-show-file-exists")
        else:
            planned.append(
                CompanionPlanRecord(
                    relative_path=file.relative_path,
                    extension=file.extension,
                    fingerprint=file.fingerprint,
                    status=CompanionStatus.ASSOCIATED,
                    reason="series-level-file-moves-with-show",
                    source_video=anchor.source.relative_path,
                    operation_group_id=anchor.operation_group_id,
                    destination=destination,
                    kind="show-metadata"
                    if file.extension == ".nfo"
                    else "show-artwork",
                )
            )
    return planned


def _plan_companions(
    discovery: SidecarDiscovery,
    records: tuple[PlanRecord, ...],
    destination_root: Path | None = None,
) -> tuple[CompanionPlanRecord, ...]:
    by_source = {record.source.relative_path: record for record in records}
    planned: list[CompanionPlanRecord] = []
    for group in discovery.companions:
        video = by_source[group.source_video]
        group_id = video.operation_group_id or _operation_group_id(group.source_video)
        if (
            video.status in {TerminalStatus.MATCHED, TerminalStatus.EXTRA}
            and video.destination is not None
        ):
            destinations = companion_destinations(video.destination, group)
            for file, destination in zip(group.files, destinations, strict=True):
                planned.append(
                    CompanionPlanRecord(
                        relative_path=file.relative_path,
                        extension=file.extension,
                        fingerprint=file.fingerprint,
                        status=CompanionStatus.ASSOCIATED,
                        reason=file.reason,
                        source_video=group.source_video,
                        operation_group_id=group_id,
                        destination=destination,
                        kind=group.kind.value,
                    )
                )
            continue

        if video.status is TerminalStatus.DUPLICATE:
            status = CompanionStatus.DUPLICATE
        elif video.status is TerminalStatus.HELD:
            status = CompanionStatus.IGNORED
        else:
            status = CompanionStatus.UNRESOLVED
        for file in group.files:
            planned.append(
                CompanionPlanRecord(
                    relative_path=file.relative_path,
                    extension=file.extension,
                    fingerprint=file.fingerprint,
                    status=status,
                    reason=f"source-video-status:{video.status.value}",
                    source_video=group.source_video,
                    operation_group_id=group_id,
                    kind=group.kind.value,
                )
            )

    planned.extend(
        _adjacent_record(file, CompanionStatus.UNRESOLVED)
        for file in discovery.unresolved
    )
    planned.extend(
        _adjacent_record(file, CompanionStatus.IGNORED) for file in discovery.ignored
    )
    planned.extend(_plan_show_files(discovery.show_files, records, destination_root))
    return tuple(sorted(planned, key=lambda record: _path_key(record.relative_path)))


def _cache_snapshots(
    cache: TrackingTvmazeCatalogCache | TrackingTmdbCatalogCache,
) -> tuple[CacheSnapshot, ...]:
    return tuple(
        CacheSnapshot(
            provider=record.provider,
            kind=record.kind.value,
            request_key=record.request_key,
            snapshot_id=record.snapshot_id,
            state=record.state.value,
        )
        for record in sorted(
            cache.records.values(),
            key=lambda item: (item.provider, item.kind.value, item.request_key),
        )
    )


def _configured_episode_decision_keys(overrides: OverrideCatalog) -> set[str]:
    return {_path_key(decision.source)[0] for decision in overrides.episode_decisions}


def _configured_source_hold_keys(overrides: OverrideCatalog) -> set[str]:
    return {_path_key(hold.source)[0] for hold in overrides.source_holds}


def _validate_source_hold_sources(
    sources: tuple[SourceFile, ...],
    overrides: OverrideCatalog,
) -> None:
    configured = _configured_source_hold_keys(overrides)
    available = {_path_key(source.relative_path)[0] for source in sources}
    if configured - available:
        raise PlanningConfigurationError("source hold references an unknown source")


def _validate_episode_decision_sources(
    sources: tuple[SourceFile, ...],
    overrides: OverrideCatalog,
) -> None:
    configured = _configured_episode_decision_keys(overrides)
    available = {_path_key(source.relative_path)[0] for source in sources}
    if configured - available:
        raise PlanningConfigurationError(
            "episode decision references an unknown source"
        )


def _validate_episode_decision_consumption(
    records: list[PlanRecord],
    overrides: OverrideCatalog,
) -> None:
    configured = _configured_episode_decision_keys(overrides)
    if not configured:
        return
    consumed = {
        _path_key(record.source.relative_path)[0]
        for record in records
        if record.evidence is not None
        and "episode-decision-override" in record.evidence.method.split("+")
    }
    if configured - consumed:
        raise PlanningConfigurationError(
            "episode decision could not be consumed safely"
        )


def _build_plan(
    source_root: AuthorizedShowsRoot,
    config: PlanningConfig,
    overrides: OverrideCatalog,
    cache: TrackingTvmazeCatalogCache,
    provider: MetadataProvider,
    *,
    extra_cache_snapshots: tuple[CacheSnapshot, ...] = (),
    progress: Callable[[str, int, int], None] | None = None,
    inventory: tuple[InventoryRecord, ...] | None = None,
) -> OrganizerPlan:
    if inventory is None:
        inventory = scan_videos(source_root)
    blocked = tuple(
        record
        for record in inventory
        if record.status in {InventoryStatus.BLOCKED_LINK, InventoryStatus.UNREADABLE}
    )
    if blocked:
        raise PlanningConfigurationError(
            "inventory contains blocked or unreadable video entries"
        )
    sources = tuple(
        record.to_source_file()
        for record in inventory
        if record.status is InventoryStatus.INCLUDED
    )
    if not sources:
        raise PlanningConfigurationError("no included video files were found")
    if progress is not None:
        progress("inventory", len(sources), len(inventory))
    _validate_episode_decision_sources(sources, overrides)
    _validate_source_hold_sources(sources, overrides)
    sidecars = discover_sidecars(source_root, sources)
    classifications = {
        source.relative_path: classify_extra(source.relative_path) for source in sources
    }
    groups: dict[str, list[SourceFile]] = defaultdict(list)
    held_records: list[PlanRecord] = []
    for source in sources:
        hold = overrides.source_hold_for(source.relative_path)
        if hold is not None:
            evidence = MatchEvidence(
                method="source-hold-override",
                confidence=1.0,
                reasons=hold.reasons,
            )
            held_records.append(
                PlanRecord(
                    source=source,
                    status=TerminalStatus.HELD,
                    parse=classifications[source.relative_path].parse,
                    evidence=evidence,
                    operation_group_id=_operation_group_id(source.relative_path),
                    reason=_reason(evidence),
                )
            )
            continue
        groups[_show_group_key(source, classifications[source.relative_path])].append(
            source
        )

    destination_policy = DestinationPolicy(
        max_path_length=config.max_path_length,
        max_component_length=config.max_component_length,
    )
    records: list[PlanRecord] = list(held_records)
    ordered_groups = sorted(groups, key=_path_key)
    for index, source_key in enumerate(ordered_groups, start=1):
        group = tuple(
            sorted(groups[source_key], key=lambda item: _path_key(item.relative_path))
        )
        resolution = resolve_show_group_with_provider(
            source_key,
            (classifications[source.relative_path].parse for source in group),
            overrides,
            provider,
        )
        if progress is not None:
            progress("resolving", index, len(ordered_groups))
        if resolution.status is not ResolutionStatus.MATCHED:
            records.extend(_unresolved_show_records(group, classifications, resolution))
            continue
        records.extend(
            _plan_resolved_group(
                group,
                classifications,
                resolution,
                provider,
                destination_policy,
                overrides,
            )
        )

    _validate_episode_decision_consumption(records, overrides)
    records = _apply_duplicate_decisions(records, sidecars, overrides)
    ordered_records = tuple(
        sorted(records, key=lambda item: _path_key(item.source.relative_path))
    )
    companions = _plan_companions(
        sidecars,
        ordered_records,
        config.destination_root.expanduser().resolve(strict=False),
    )
    provenance = PlanProvenance(
        tool_version=__version__,
        config_snapshot_id=config.snapshot_id,
        overrides_snapshot_id=overrides.snapshot_id,
        cache_snapshots=(*_cache_snapshots(cache), *extra_cache_snapshots),
    )
    return OrganizerPlan(
        schema_version=PLAN_SCHEMA_VERSION,
        overrides_version=overrides.schema_version,
        records=ordered_records,
        provenance=provenance,
        companions=companions,
    )


def _numbering_identity(record: PlanRecord) -> str | None:
    if record.provider_episodes:
        return ",".join(
            f"S{episode.season:02d}E{episode.number:02d}"
            if episode.number is not None
            else f"S{episode.season:02d}:{episode.provider_identity.key}"
            for episode in record.provider_episodes
        )
    if record.extra is not None:
        return f"extra:{record.extra.kind}"
    return None


def _video_preflight_status(record: PlanRecord) -> PreflightStatus:
    if record.status is TerminalStatus.SUSPICIOUS:
        return PreflightStatus.SUSPICIOUS
    if record.status is TerminalStatus.UNRESOLVED:
        return PreflightStatus.UNRESOLVED
    if record.status in {TerminalStatus.DUPLICATE, TerminalStatus.HELD}:
        return PreflightStatus.NON_MOVING
    if (
        record.destination is not None
        and _path_key(record.destination)[0]
        == _path_key(record.source.relative_path)[0]
    ):
        return PreflightStatus.NON_MOVING
    return PreflightStatus.MATCHED


def _preflight_records(plan: OrganizerPlan) -> tuple[PreflightRecord, ...]:
    videos = {record.source.relative_path: record for record in plan.records}
    records: list[PreflightRecord] = []
    for record in plan.records:
        records.append(
            PreflightRecord(
                record_id=f"video:{record.source.relative_path}",
                source_relative_path=record.source.relative_path,
                status=_video_preflight_status(record),
                operation_group_id=record.operation_group_id,
                provider_identity=(
                    record.show.provider_identity.key
                    if record.show is not None
                    else None
                ),
                numbering_identity=_numbering_identity(record),
                destination_relative_path=record.destination,
                source_fingerprint=record.source.fingerprint,
                duplicate=record.duplicate,
            )
        )

    for companion in plan.companions:
        video = videos.get(companion.source_video or "")
        if companion.status is CompanionStatus.ASSOCIATED:
            status = (
                PreflightStatus.NON_MOVING
                if companion.destination is not None
                and _path_key(companion.destination)[0]
                == _path_key(companion.relative_path)[0]
                else PreflightStatus.MATCHED
            )
        elif companion.status in {CompanionStatus.DUPLICATE, CompanionStatus.IGNORED}:
            status = PreflightStatus.NON_MOVING
        else:
            status = PreflightStatus.UNRESOLVED
        records.append(
            PreflightRecord(
                record_id=f"companion:{companion.relative_path}",
                source_relative_path=companion.relative_path,
                status=status,
                operation_group_id=companion.operation_group_id,
                provider_identity=(
                    video.show.provider_identity.key
                    if video is not None and video.show is not None
                    else None
                ),
                numbering_identity=(
                    _numbering_identity(video) if video is not None else None
                ),
                destination_relative_path=companion.destination,
                source_fingerprint=companion.fingerprint,
                duplicate=video.duplicate if video is not None else None,
                source_video=companion.source_video,
            )
        )
    return tuple(records)


def _is_inside(path: Path, root: Path) -> bool:
    return path == root or path.is_relative_to(root)


def _external_state_path(path: Path, roots: tuple[Path, ...], label: str) -> Path:
    resolved = path.expanduser().resolve(strict=False)
    if any(_is_inside(resolved, root) for root in roots):
        raise PlanningConfigurationError(f"{label} must be outside media roots")
    return resolved


# Public orchestration seams used by the review pipeline.  The implementation
# remains in this module for now, but callers should depend on these names
# rather than reaching through planner's private namespace.  The underscored
# names remain as compatibility aliases for older local integrations/tests.
plan_episode = _plan_episode
path_key = _path_key
apply_duplicate_decisions = _apply_duplicate_decisions
plan_companions = _plan_companions
build_plan = _build_plan
preflight_records = _preflight_records
external_state_path = _external_state_path


def execute_plan(
    config: PlanningConfig,
    getter: JsonGetter = http_json_getter,
    *,
    clock: Clock | None = None,
) -> PlanningOutcome:
    source_root = authorize_shows_root(config.shows_root)
    destination_root = authorize_destination_root(config.destination_root)
    roots = tuple({source_root.path, destination_root.path})
    output_dir = _external_state_path(config.output_dir, roots, "output directory")
    cache_dir = _external_state_path(config.cache_dir, roots, "cache directory")
    if output_dir.exists():
        raise PlanningConfigurationError("output directory already exists")
    if not output_dir.parent.is_dir():
        raise PlanningConfigurationError("output directory parent does not exist")

    overrides = load_overrides(config.overrides_path)
    cache = TrackingTvmazeCatalogCache(
        cache_dir,
        offline=config.offline,
        refresh=config.refresh,
        clock=clock,
    )
    tvmaze_provider = TvmazeAliasProviderAdapter(cache, getter)
    tmdb_cache: TrackingTmdbCatalogCache | None = None
    tmdb_token = os.environ.get("JMO_TMDB_ACCESS_TOKEN", "").strip()
    if config.provider_strategy == "auto" and tmdb_token:
        tmdb_cache = TrackingTmdbCatalogCache(
            cache_dir / "tmdb",
            offline=config.offline,
            refresh=config.refresh,
            clock=clock,
        )
        provider: MetadataProvider = AutoProviderAdapter(
            tvmaze_provider,
            TmdbProviderAdapter(tmdb_cache, tmdb_http_getter(tmdb_token)),
        )
    else:
        provider = tvmaze_provider
    tmdb_snapshots = _cache_snapshots(tmdb_cache) if tmdb_cache is not None else ()
    inventory = scan_videos(source_root)
    skipped = skipped_inventory_records(inventory)
    plan = _build_plan(
        source_root,
        config,
        overrides,
        cache,
        provider,
        extra_cache_snapshots=tmdb_snapshots,
        inventory=inventory,
    )
    plan_hash = stable_plan_hash(plan)
    preflight = preflight_plan(
        plan_hash,
        _preflight_records(plan),
        source_root=source_root,
        destination_root=destination_root,
        max_path_length=config.max_path_length,
        max_component_length=config.max_component_length,
    )
    cache_records = list(cache.records.values())
    if tmdb_cache is not None:
        cache_records.extend(tmdb_cache.records.values())
    provider_failure = any(
        record.state is not CacheState.OK for record in cache_records
    )
    provider_mode = (
        "offline" if config.offline else "refresh" if config.refresh else "online"
    )
    actual_provider_strategy = config.provider_strategy
    actual_provider_names = (
        ("tvmaze", "tmdb") if tmdb_cache is not None else ("tvmaze",)
    )
    run_provenance = build_run_provenance(
        plan,
        source_revision=detect_source_revision(),
        provider_mode=provider_mode,
        provider_failure=provider_failure,
        max_path_length=config.max_path_length,
        max_component_length=config.max_component_length,
        overrides_configured=config.overrides_path is not None,
        preflight_ready=preflight.ready,
        preflight_finding_count=len(preflight.findings),
        provider_strategy=actual_provider_strategy,
        provider_names=actual_provider_names,
    )
    bundle = write_audit_bundle(
        output_dir,
        plan,
        preflight,
        run_provenance_json=render_run_provenance(run_provenance),
        skipped=skipped,
    )
    return PlanningOutcome(
        plan=plan,
        preflight=preflight,
        bundle=bundle,
        provider_failure=provider_failure,
        provider_strategy=actual_provider_strategy,
        provider_names=actual_provider_names,
        tmdb_available=tmdb_cache is not None,
        skipped_inventory=skipped,
    )
