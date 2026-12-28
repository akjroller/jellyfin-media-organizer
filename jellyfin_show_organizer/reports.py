from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .decision_hash import stable_decision_hash
from .inventory import InventoryRecord, InventoryStatus
from .models import (
    CompanionPlanRecord,
    CompanionStatus,
    DuplicateDecision,
    OrganizerPlan,
    PlanRecord,
    TerminalStatus,
)
from .preflight import PreflightResult, summarize_preflight
from .privacy import path_free_text
from .review import stable_review_ref
from .schema import (
    canonical_companions,
    canonical_manifest_bytes,
    canonical_records,
    stable_plan_hash,
)

_DUPLICATE_REVIEW_FAMILY = "duplicate-review"

CSV_HEADER = (
    "source",
    "review_ref",
    "status",
    "review_family",
    "destination",
    "show_title",
    "provider",
    "provider_id",
    "tvmaze_id",
    "numbering_mode",
    "season",
    "episodes",
    "absolute_episode",
    "absolute_episodes",
    "match_method",
    "confidence",
    "reasons",
    "extra_kind",
    "duplicate_winner",
    "operation_group_id",
    "provider_episode_ids",
    "reason",
)

DUPLICATE_CSV_HEADER = (
    "duplicate_ref",
    "destination_key",
    "destination",
    "decision_state",
    "candidate_count",
    "candidates",
    "candidate_review_refs",
    "winner",
    "winner_review_ref",
    "losers",
    "loser_review_refs",
    "confidence",
    "evidence",
    "record_statuses",
    "record_sources",
    "operation_group_ids",
)

COMPANION_CSV_HEADER = (
    "source",
    "status",
    "source_video",
    "operation_group_id",
    "destination",
    "kind",
    "reason",
)

REMAINING_CSV_HEADER = (
    "kind",
    "source",
    "review_ref",
    "status",
    "readiness_impact",
    "post_apply_disposition",
    "source_video",
    "destination",
    "operation_group_id",
    "reason",
)


@dataclass(frozen=True, slots=True)
class AuditBundle:
    """Immutable rendered audit outputs derived from one finalized plan."""

    plan_json: bytes
    mapping_csv: bytes
    summary_txt: bytes
    plan_sha256: bytes
    decision_sha256: bytes
    unresolved_csv: bytes
    extras_csv: bytes
    duplicates_csv: bytes
    sidecars_csv: bytes
    remaining_csv: bytes
    run_provenance_json: bytes | None = None
    preflight_json: bytes | None = None
    preflight_txt: bytes | None = None
    skipped_csv: bytes | None = None

    def files(self) -> tuple[tuple[str, bytes], ...]:
        files = [
            ("mapping.csv", self.mapping_csv),
            ("unresolved.csv", self.unresolved_csv),
            ("extras.csv", self.extras_csv),
            ("duplicates.csv", self.duplicates_csv),
            ("sidecars.csv", self.sidecars_csv),
            ("remaining.csv", self.remaining_csv),
        ]
        if self.skipped_csv is not None:
            files.append(("skipped.csv", self.skipped_csv))
        files += [
            ("summary.txt", self.summary_txt),
            ("plan.sha256", self.plan_sha256),
            ("decision.sha256", self.decision_sha256),
        ]
        if self.preflight_json is not None:
            files.append(("preflight.json", self.preflight_json))
        if self.preflight_txt is not None:
            files.append(("preflight.txt", self.preflight_txt))
        if self.run_provenance_json is not None:
            files.append(("run-provenance.json", self.run_provenance_json))
        files.append(("plan.json", self.plan_json))
        return tuple(files)


def _record_review_family(record: PlanRecord) -> str:
    """Return report-only review classification without changing plan status."""

    if (
        record.status is TerminalStatus.SUSPICIOUS
        and record.duplicate is not None
        and record.duplicate.winner is None
    ):
        return _DUPLICATE_REVIEW_FAMILY
    return ""


def _record_row(record: PlanRecord) -> dict[str, str]:
    parse = record.parse
    show = record.show
    evidence = record.evidence
    return {
        "source": record.source.relative_path,
        "review_ref": stable_review_ref(record.source.relative_path),
        "status": record.status.value,
        "review_family": _record_review_family(record),
        "destination": record.destination or "",
        "show_title": show.title if show is not None else "",
        "provider": show.provider if show is not None else "",
        "provider_id": show.provider_id if show is not None else "",
        "tvmaze_id": (
            show.provider_id if show is not None and show.provider == "tvmaze" else ""
        ),
        "numbering_mode": show.numbering_mode.value if show is not None else "",
        "season": str(parse.season)
        if parse is not None and parse.season is not None
        else "",
        "episodes": (
            "|".join(str(episode) for episode in parse.episodes)
            if parse is not None
            else ""
        ),
        "absolute_episode": (
            str(parse.absolute_episode)
            if parse is not None and parse.absolute_episode is not None
            else ""
        ),
        "absolute_episodes": (
            "|".join(str(episode) for episode in parse.absolute_episodes)
            if parse is not None
            else ""
        ),
        "match_method": evidence.method if evidence is not None else "",
        "confidence": (
            format(evidence.confidence, ".6g") if evidence is not None else ""
        ),
        "reasons": "; ".join(evidence.reasons) if evidence is not None else "",
        "extra_kind": record.extra.kind if record.extra is not None else "",
        "duplicate_winner": (
            record.duplicate.winner
            if record.duplicate is not None and record.duplicate.winner is not None
            else ""
        ),
        "operation_group_id": record.operation_group_id or "",
        "provider_episode_ids": "|".join(
            episode.provider_id for episode in record.provider_episodes
        ),
        "reason": record.reason or "",
    }


def _render_record_csv(records: tuple[PlanRecord, ...]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=CSV_HEADER, lineterminator="\n")
    writer.writeheader()
    for record in records:
        writer.writerow(_record_row(record))
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


def _duplicate_key(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value.replace("\\", "/"))
    return normalized.casefold()


def stable_duplicate_ref(decision: DuplicateDecision) -> str:
    """Return a stable local review reference for one duplicate collision."""

    identity = {
        "destination_key": _duplicate_key(decision.destination_key),
        "candidates": sorted(_duplicate_key(value) for value in decision.candidates),
    }
    payload = json.dumps(
        identity,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:16]
    return f"duplicate-{digest}"


def _duplicate_groups(
    plan: OrganizerPlan,
) -> tuple[tuple[DuplicateDecision, tuple[PlanRecord, ...]], ...]:
    grouped: dict[str, tuple[DuplicateDecision, list[PlanRecord]]] = {}
    for record in canonical_records(plan):
        decision = record.duplicate
        if decision is None:
            continue
        key = _duplicate_key(decision.destination_key)
        existing = grouped.get(key)
        if existing is None:
            grouped[key] = decision, [record]
            continue
        existing_decision, records = existing
        if existing_decision != decision:
            raise ValueError(
                "conflicting duplicate decisions for destination key: "
                f"{decision.destination_key}"
            )
        records.append(record)

    return tuple(
        (decision, tuple(records))
        for _key, (decision, records) in sorted(grouped.items())
    )


def _duplicate_row(
    decision: DuplicateDecision,
    records: tuple[PlanRecord, ...],
) -> dict[str, str]:
    candidates = decision.candidates
    losers = decision.losers
    destinations = sorted(
        {record.destination for record in records if record.destination is not None},
        key=lambda value: (_duplicate_key(value), value),
    )
    statuses = sorted({record.status.value for record in records})
    sources = tuple(record.source.relative_path for record in records)
    operation_group_ids = sorted(
        {
            record.operation_group_id
            for record in records
            if record.operation_group_id is not None
        }
    )
    return {
        "duplicate_ref": stable_duplicate_ref(decision),
        "destination_key": decision.destination_key,
        "destination": "|".join(destinations),
        "decision_state": "winner-selected"
        if decision.winner is not None
        else "review-required",
        "candidate_count": str(len(candidates)),
        "candidates": "|".join(candidates),
        "candidate_review_refs": "|".join(
            stable_review_ref(value) for value in candidates
        ),
        "winner": decision.winner or "",
        "winner_review_ref": (
            stable_review_ref(decision.winner) if decision.winner is not None else ""
        ),
        "losers": "|".join(losers),
        "loser_review_refs": "|".join(stable_review_ref(value) for value in losers),
        "confidence": format(decision.confidence, ".6g"),
        "evidence": "; ".join(decision.evidence),
        "record_statuses": "|".join(statuses),
        "record_sources": "|".join(sources),
        "operation_group_ids": "|".join(operation_group_ids),
    }


def render_duplicates_csv(plan: OrganizerPlan) -> bytes:
    """Render one deterministic spreadsheet row per duplicate collision group."""

    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=DUPLICATE_CSV_HEADER,
        lineterminator="\n",
    )
    writer.writeheader()
    for decision, records in _duplicate_groups(plan):
        writer.writerow(_duplicate_row(decision, records))
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


def _companion_row(record: CompanionPlanRecord) -> dict[str, str]:
    return {
        "source": record.relative_path,
        "status": record.status.value,
        "source_video": record.source_video or "",
        "operation_group_id": record.operation_group_id or "",
        "destination": record.destination or "",
        "kind": record.kind or "",
        "reason": record.reason,
    }


def render_sidecars_csv(plan: OrganizerPlan) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=COMPANION_CSV_HEADER,
        lineterminator="\n",
    )
    writer.writeheader()
    for record in canonical_companions(plan):
        writer.writerow(_companion_row(record))
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


def render_mapping_csv(plan: OrganizerPlan) -> bytes:
    """Render a stable UTF-8-with-BOM spreadsheet-friendly mapping report."""

    return _render_record_csv(canonical_records(plan))


def _remaining_video_row(record: PlanRecord) -> dict[str, str] | None:
    dispositions = {
        TerminalStatus.DUPLICATE: (
            "intentional",
            "unchanged by apply; separate reversible quarantine requires approval",
        ),
        TerminalStatus.HELD: ("intentional", "retained intentionally"),
        TerminalStatus.SUSPICIOUS: ("blocking", "review required before apply"),
        TerminalStatus.UNRESOLVED: ("blocking", "resolution required before apply"),
    }
    disposition = dispositions.get(record.status)
    if disposition is None:
        return None
    impact, post_apply = disposition
    return {
        "kind": "video",
        "source": record.source.relative_path,
        "review_ref": stable_review_ref(record.source.relative_path),
        "status": record.status.value,
        "readiness_impact": impact,
        "post_apply_disposition": post_apply,
        "source_video": "",
        "destination": record.destination or "",
        "operation_group_id": record.operation_group_id or "",
        "reason": record.reason or "",
    }


def _remaining_companion_row(record: CompanionPlanRecord) -> dict[str, str] | None:
    dispositions = {
        CompanionStatus.DUPLICATE: (
            "intentional",
            "unchanged by apply; may move only with separately approved duplicate quarantine",
        ),
        CompanionStatus.IGNORED: ("intentional", "retained intentionally"),
        CompanionStatus.UNRESOLVED: (
            "blocking",
            "resolution required before apply",
        ),
    }
    disposition = dispositions.get(record.status)
    if disposition is None:
        return None
    impact, post_apply = disposition
    return {
        "kind": "companion",
        "source": record.relative_path,
        "review_ref": stable_review_ref(record.relative_path),
        "status": record.status.value,
        "readiness_impact": impact,
        "post_apply_disposition": post_apply,
        "source_video": record.source_video or "",
        "destination": record.destination or "",
        "operation_group_id": record.operation_group_id or "",
        "reason": record.reason,
    }


def remaining_rows(plan: OrganizerPlan) -> tuple[dict[str, str], ...]:
    """Return deterministic records intentionally left behind or blocking apply."""

    rows: list[dict[str, str]] = []
    for record in canonical_records(plan):
        row = _remaining_video_row(record)
        if row is not None:
            rows.append(row)
    for companion in canonical_companions(plan):
        row = _remaining_companion_row(companion)
        if row is not None:
            rows.append(row)
    return tuple(
        sorted(
            rows,
            key=lambda row: (
                row["kind"],
                row["source"].replace("\\", "/").casefold(),
                row["source"],
            ),
        )
    )


def render_remaining_csv(plan: OrganizerPlan) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=REMAINING_CSV_HEADER,
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(remaining_rows(plan))
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


SKIPPED_CSV_HEADER = ("source", "extension", "status", "reason")


def render_skipped_csv(skipped: tuple[InventoryRecord, ...]) -> bytes:
    """List video-like files the inventory saw but deliberately did not plan."""

    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=SKIPPED_CSV_HEADER, lineterminator="\n")
    writer.writeheader()
    for record in sorted(
        skipped, key=lambda item: (item.relative_path.casefold(), item.relative_path)
    ):
        writer.writerow(
            {
                "source": record.relative_path,
                "extension": record.extension,
                "status": record.status.value,
                "reason": record.reason or "",
            }
        )
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


def _readiness_summary(
    plan: OrganizerPlan, preflight: PreflightResult | None
) -> tuple[str, tuple[dict[str, str], ...]]:
    remaining = remaining_rows(plan)
    blocking = sum(row["readiness_impact"] == "blocking" for row in remaining)
    if preflight is None:
        state = "not-evaluated"
    elif preflight.ready and blocking == 0:
        state = "apply-ready"
    else:
        state = "blocked"
    return state, remaining


def _held_group_label(record: PlanRecord) -> str:
    """Return a user-facing show label without falling back to a source path."""

    parse = record.parse
    if parse is not None:
        for value in (parse.series_hint, parse.title_hint, *parse.series_aliases):
            if value and value.strip():
                return path_free_text(value.strip())
    return "<unidentified-show>"


def _held_triage_lines(records: tuple[PlanRecord, ...]) -> list[str]:
    held = tuple(record for record in records if record.status is TerminalStatus.HELD)
    if not held:
        return ["held_triage=none"]
    by_show = Counter(_held_group_label(record) for record in held)
    by_reason = Counter(
        path_free_text(record.reason or "unspecified") for record in held
    )
    total = len(held)

    def _rows(values: Counter[str]) -> list[str]:
        return [
            f"{label}={count}:{count / total:.1%}"
            for label, count in sorted(
                values.items(), key=lambda item: (-item[1], item[0].casefold(), item[0])
            )
        ]

    return [
        f"held_triage_total={total}",
        "held_triage_by_show=" + "|".join(_rows(by_show)),
        "held_triage_by_reason=" + "|".join(_rows(by_reason)),
    ]


def render_summary(
    plan: OrganizerPlan,
    preflight: PreflightResult | None = None,
    *,
    skipped: tuple[InventoryRecord, ...] = (),
) -> bytes:
    """Render a concise, path-free status summary tied to both plan fingerprints."""

    counts = Counter(record.status for record in plan.records)
    duplicate_review = sum(
        _record_review_family(record) == _DUPLICATE_REVIEW_FAMILY
        for record in plan.records
    )
    readiness_state, remaining = _readiness_summary(plan, preflight)
    remaining_videos = sum(row["kind"] == "video" for row in remaining)
    remaining_companions = sum(row["kind"] == "companion" for row in remaining)
    remaining_intentional = sum(
        row["readiness_impact"] == "intentional" for row in remaining
    )
    remaining_blocking = len(remaining) - remaining_intentional
    lines = [
        f"plan_sha256={stable_plan_hash(plan)}",
        f"decision_sha256={stable_decision_hash(plan)}",
        f"records={len(plan.records)}",
    ]
    lines.extend(f"{status.value}={counts[status]}" for status in TerminalStatus)
    lines.extend(
        f"{status.value}_pct={counts[status] / len(plan.records):.1%}"
        if plan.records
        else f"{status.value}_pct=0.0%"
        for status in TerminalStatus
    )
    lines.extend(_held_triage_lines(plan.records))
    lines.extend(
        (
            f"duplicate_review={duplicate_review}",
            "suspicious_excluding_duplicate_review="
            f"{counts[TerminalStatus.SUSPICIOUS] - duplicate_review}",
        )
    )
    companion_counts = Counter(record.status for record in plan.companions)
    lines.append(f"companions={len(plan.companions)}")
    lines.extend(
        f"companion_{status.value}={companion_counts[status]}"
        for status in CompanionStatus
    )
    lines.extend(
        (
            f"readiness_state={readiness_state}",
            f"apply_safe={str(readiness_state == 'apply-ready').lower()}",
            f"library_fully_organized={str(len(remaining) == 0).lower()}",
            f"remaining_total={len(remaining)}",
            f"remaining_videos={remaining_videos}",
            f"remaining_companions={remaining_companions}",
            f"remaining_intentional={remaining_intentional}",
            f"remaining_blocking={remaining_blocking}",
        )
    )
    skipped_counts = Counter(record.status for record in skipped)
    lines.extend(
        (
            f"skipped_samples={skipped_counts[InventoryStatus.EXCLUDED_SAMPLE]}",
            "skipped_unsupported_videos="
            f"{skipped_counts[InventoryStatus.UNSUPPORTED_VIDEO]}",
            "skipped_in_ignored_folders="
            f"{skipped_counts[InventoryStatus.IGNORED_FOLDER]}",
        )
    )
    if preflight is not None:
        lines.append(f"preflight_ready={str(preflight.ready).lower()}")
        lines.append(f"preflight_findings={len(preflight.findings)}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def render_audit_bundle(
    plan: OrganizerPlan,
    preflight: PreflightResult | None = None,
    *,
    run_provenance_json: bytes | None = None,
    skipped: tuple[InventoryRecord, ...] = (),
) -> AuditBundle:
    """Render every public audit artifact from the same immutable plan object.

    ``skipped`` lists inventory entries deliberately left out of the plan
    (samples, unsupported video containers, and folders skipped by name).  They are reported in
    ``skipped.csv`` and ``summary.txt`` only; ``skipped.csv`` is not part of
    ``plan.json``, so it does not feed the plan or decision hashes.
    """

    plan_hash = stable_plan_hash(plan)
    decision_hash = stable_decision_hash(plan)
    records = canonical_records(plan)
    unresolved = tuple(
        record
        for record in records
        if record.status in {TerminalStatus.SUSPICIOUS, TerminalStatus.UNRESOLVED}
    )
    extras = tuple(record for record in records if record.extra is not None)
    preflight_json = None
    preflight_txt = None
    if preflight is not None:
        preflight_json = (
            json.dumps(
                preflight.to_dict(),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        preflight_txt = (summarize_preflight(preflight) + "\n").encode("utf-8")

    return AuditBundle(
        plan_json=canonical_manifest_bytes(plan) + b"\n",
        mapping_csv=render_mapping_csv(plan),
        unresolved_csv=_render_record_csv(unresolved),
        extras_csv=_render_record_csv(extras),
        duplicates_csv=render_duplicates_csv(plan),
        sidecars_csv=render_sidecars_csv(plan),
        remaining_csv=render_remaining_csv(plan),
        run_provenance_json=run_provenance_json,
        summary_txt=render_summary(plan, preflight, skipped=skipped),
        skipped_csv=render_skipped_csv(skipped),
        plan_sha256=f"{plan_hash}\n".encode("ascii"),
        decision_sha256=f"{decision_hash}\n".encode("ascii"),
        preflight_json=preflight_json,
        preflight_txt=preflight_txt,
    )


def _atomic_write(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def write_audit_bundle(
    output_dir: Path,
    plan: OrganizerPlan,
    preflight: PreflightResult | None = None,
    *,
    run_provenance_json: bytes | None = None,
    skipped: tuple[InventoryRecord, ...] = (),
) -> AuditBundle:
    """Publish an audit bundle without leaving a half-valid plan on failure.

    The output directory is created with ``exist_ok=False``. Report files are
    written atomically, and ``plan.json`` is published last as the completion
    marker. Any ordinary exception removes the newly created output directory.
    """

    bundle = render_audit_bundle(
        plan, preflight, run_provenance_json=run_provenance_json, skipped=skipped
    )
    output_dir.mkdir(parents=False, exist_ok=False)
    try:
        for name, data in bundle.files():
            _atomic_write(output_dir / name, data)
    except Exception:
        shutil.rmtree(output_dir, ignore_errors=True)
        raise
    return bundle
