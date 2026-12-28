# Jellyfin Media Organizer (JMO) architecture

## Purpose

`jellyfin_show_organizer` is the standalone Python package that provides the core of Jellyfin Media Organizer (JMO). It builds a deterministic, auditable plan for TV-show media organization before any filesystem mutation is allowed.

The current project boundary is deliberately narrow:

1. authorize one Shows root;
2. inventory eligible video files read-only;
3. parse filename hints deterministically;
4. resolve each source show to one canonical provider identity;
5. resolve catalog/provider evidence through explicit data and cache layers;
6. classify explicit video extras before episode assignment;
7. assign episode identities from one canonical cached catalog per source-show group;
8. construct deterministic Jellyfin destination paths from canonical assignments and extra decisions;
9. build versioned plan records;
10. account for every inventoried video with an explained outcome: a terminal plan status, or a `skipped.csv` entry;
11. audit and explicitly review the completed plan;
12. optionally execute only its exact approved moving groups through the journaled apply boundary.

## Package layout

- `cli.py` — plan, review, and explicitly gated apply command surfaces.
- `planner.py` — end-to-end orchestration: inventory, show-group resolution and assignment, provenance, preflight, and the audit bundle.
- `plan_common.py`, `duplicate_planning.py`, `companion_planning.py`, and `plan_preflight.py` — the planning stages the planner calls: shared path keys and errors, duplicate recovery and decisions, companion and series-file planning, and preflight records.
- `inventory.py` and `sidecars.py` — authorized-root scanning, deterministic read-only video inventory, and adjacent companion discovery.
- `paths.py` — the single fail-closed symlink/junction check shared by inventory, sidecar discovery, preflight, apply, rollback, and quarantine.
- `filename_parser.py`, `extra_classifier.py`, and `extra_naming.py` — pure filename/path evidence, fail-closed extra classification, and extra display identity.
- `show_resolver.py` and `_show_resolver_core.py` — conservative show-level resolution, provider search, ranking, aliases, and catalog-backed rescue orchestration.
- `show_alias_evidence.py`, `show_structural_evidence.py`, `structural_root_title_fallback.py`, `parenthetical_aliases.py`, `release_prefix_fallback.py`, and `segment_counted_titles.py` — focused structural evidence strategies used by the resolver.
- `providers.py`, `provider_aliases.py`, `tvmaze_cache.py`, `tvmaze_alias_cache.py`, `tmdb_cache.py`, and `provider_http.py` — provider-neutral domain records, the TVMaze and optional TMDb adapters, the shared persistent cache, and rate-limited, retrying HTTP access.
- `episode_assignment.py`, `episode_assignment_strict.py`, `mixed_episode_assignment.py`, and `numbering_inference.py` — cached-catalog episode mapping, explicit numbering policy, mixed-evidence handling, and provider-episode identity protection.
- `destination.py` — deterministic Jellyfin-relative destination construction and cross-platform sanitization/collision keys.
- `duplicate_classifier.py` and `release_quality.py` — duplicate grouping and conservative winner evidence without deletion authority.
- `models.py` and `overrides.py` — typed cross-stage contracts and versioned local decisions.
- `review.py` and `reports.py` — review references/stubs and atomic audit-bundle serialization, including the complete terminal accounting in `summary.txt`, `remaining.csv`, and `skipped.csv`.
- `decision_hash.py`, `schema.py`, `_schema_v3_impl.py`, `run_provenance.py`, and `artifact_identity.py` — versioned manifest serialization and validation, stable plan/decision identity, path-free run context, and the build identity that ties an installed package to its source revision.
- `preflight.py` — whole-plan safety validation before review or mutation.
- `apply_contract.py`, `apply_validation.py`, `apply_execution.py`, and `apply_scope.py` — exact approval binding, status-gated operation groups, optional canary scopes, live-state validation, atomic no-overwrite moves, durable journaling, group rollback, resume, and final verification.
- `review_session.py`, `review_system.py`, `review_wizard.py`, `review_contract.py`, `review_overrides.py`, `review_identity.py`, and `review_execution.py` — hash-bound resumable review sessions, the interactive and answer-file review flows, compiling decisions into reviewed overrides, stable review references, and the reviewed planning path the CLI runs.
- `rollback_execution.py`, `quarantine_contract.py`, `quarantine_execution.py`, `quarantine_restore.py`, `prune_execution.py`, and `journal_io.py` — reversing a completed apply, reversible duplicate quarantine and restore, and removing (and restoring) source folders an apply left empty, with the journal reading and appending they share with apply.
- `jellyfin_server.py` — the single, explicitly invoked request that asks a Jellyfin server to rescan its libraries; the API key comes only from the environment and is never logged.
- `wizard.py`, `user_commands.py`, `audit_commands.py`, `summary_io.py`, and `api.py` — the guided wizard; the `init`, `demo`, and `doctor` commands; the read-only `inspect`, `review-status`, and `report` commands; shared `summary.txt` parsing; and the small read-only API for embedding applications.
- `data/` — versioned JSON/TOML contracts and synthetic default override examples.

Command adapters (`cli.py`, `entrypoint.py`, `apply_scope_cli.py`,
`quarantine_cli.py`, `prune_cli.py`, and `jellyfin_cli.py`) sit at the outer edge of the package.
`cli.build_parser` defines the core commands, and `entrypoint` passes the other
adapters' registration functions to it. Core modules may be
called by those adapters, but must not import them; the boundary is enforced by
`tests/local/test_module_boundaries.py`. Shareable output sanitization lives in
`privacy.py` so audit reports and review exports cannot drift into separate
redaction policies.

## Determinism

Equivalent input evidence should produce equivalent typed results and stable plan hashes. Run-local timestamps, machine paths, and other environment-specific metadata do not belong in the immutable plan contract.

Filename parsing, extra classification, and destination construction are pure and offline. Provider-backed matching consumes cached/provider-shaped evidence rather than hiding network access inside parsing, classification, or naming logic.

## Extra classification contract

Explicit video extras are isolated before provider-backed episode assignment. The normalized extra kinds are:

- `creditless-opening`
- `creditless-ending`
- `trailer`
- `featurette`
- `interview`
- `behind-the-scenes`
- `deleted-scene`
- `clip`
- `extra`

The classifier uses explicit filename markers and recognized immediate extra-folder names. Strong explicit extra markers may classify a file even when its name also contains unrelated numeric noise. Strong episode evidence combined with explicit extra evidence is not guessed in either direction; it becomes suspicious for review. Conflicting extra kinds are also suspicious. Ambiguous words such as `bonus`, `special`, or `ova` remain unresolved unless later pipeline evidence can handle them safely.

Classification returns its parsed filename evidence, normalized extra decision when one exists, and stable textual reasons so later plan/report stages can preserve why the decision was made. The classifier performs no filesystem or network access.

## Episode assignment contract

Episode assignment runs only after a source-show group has one canonical provider identity and explicit video extras have been removed from ordinary episode matching. The whole group consumes one cached episode catalog; assignment never performs an independent show search or provider lookup per source file.

Supported numbering policies are explicit:

- `aired` maps exact season/episode coordinates, including season zero without rewriting specials into season one;
- `absolute` and `parenthesized-absolute` map through deterministic regular-episode catalog order while leaving specials outside that sequence;
- `segment-title` preserves segment hints and requires exact normalized catalog-title evidence.

Multi-episode sources preserve every requested episode in deterministic source order and remain one source assignment. A missing member prevents a partial match. For a single parsed aired coordinate, a meaningful filename title that uniquely or strongly identifies a different catalog episode, or that contains multiple independent catalog episode titles, blocks the coordinate match. Technical-only labels and uncataloged release text do not create a contradiction, and an explicit exact-source episode decision remains authoritative. Mixed numbering evidence, configured-policy conflicts, conflicting provider identities, malformed or duplicate catalog entries, and distinct segments that collapse to the same provider episode fail closed as suspicious or unresolved with stable reasons.

Assignment evidence records the active numbering policy, cached catalog request identity, and provider episode mappings so later immutable plans and audit reports can explain the decision without rerunning provider discovery.

## Destination construction contract

Destination construction runs after episode/extra identity is known and never reparses source filenames. Its default series layout is Jellyfin-oriented and host-independent:

```text
Series Title (2024)/
  Season 00/
    Series Title (2024) S00E01 - Special Title.mkv
  Season 01/
    Series Title (2024) S01E01 - Episode Title.mkv
    Series Title (2024) S01E02-E03 - Part One + Part Two.mkv
  trailers/
    Trailer.mkv
  featurettes/
    Featurette.mkv
```

The year is included when known by default. Supported Jellyfin provider tags (`tmdb`, `tvdb`, and `imdb`) may be attached to the series folder when explicitly available. TVMaze remains JMO's canonical/audit identity and is not emitted as an invented Jellyfin provider tag.

Episodes use the canonical show title, assigned provider season/episode coordinates, provider episode title, and the normalized source extension. Season zero stays `Season 00`. A multi-episode source must represent one contiguous ascending range within one season; cross-season or gapped assignments fail closed instead of producing a misleading filename.

Extra decisions map to explicit Jellyfin-compatible folders. Known categories such as trailers, featurettes, interviews, behind-the-scenes material, deleted scenes, and clips receive stable folders; generic or currently unmapped extra kinds fall back to `extras` with an explanatory reason.

Every path component is Unicode-normalized and sanitized against Windows-invalid characters, control characters, trailing dots/spaces, and reserved device names while remaining valid on POSIX. Invalid characters are encoded rather than merely dropped so unrelated logical names do not silently collapse to the same sanitized component. Literal escape characters are themselves escaped, making this mapping deterministic. Configurable component/path limits use deterministic hash-suffixed shortening. If the configured limits cannot produce a safe path, destination construction returns unresolved rather than guessing.

Each ready destination carries a Unicode-normalized, case-folded collision key. This means collisions are detected consistently during planning on Windows and POSIX, including case-only differences. Duplicate classification and preflight group sources by this key, so every set of sources converging on one logical destination is reported; destination construction itself does not choose winners or mutate files.

The destination layer performs no filesystem access, creates no directories, and writes no media.

## Safety boundary

The current implementation is Shows-only. A caller must authorize the exact Shows directory rather than a parent media-library root. Symlinks and junctions are not followed outside that boundary.

Inventory is video-led for `.mkv`, `.mp4`, `.avi`, `.m4v`, `.mov`, `.webm`, `.wmv`, `.ts`, `.m2ts`, `.mts`, `.mpg`, and `.mpeg`. The container never affects matching: duplicates are grouped by provider episode identity, so two containers of the same episode go through the normal reviewed-duplicate path. Disc images, DVD streams, anything inside a `BDMV`, `VIDEO_TS`, or `HVDVD_TS` folder, and rarer containers are recorded as `unsupported-video` samples as `excluded-sample`, and videos in folders skipped by name (such as `Movies`) as `ignored-folder`; none of them enter the plan, all are listed in the audit bundle's `skipped.csv`, and an unsupported file next to a planned video is an ignored companion that stays in place rather than blocking the plan. Supported subtitle companions and Jellyfin episode files (`<video filename>.nfo` and `<video filename>-thumb.<image>`, matched exactly) are discovered separately, joined to their video operation groups, renamed with the video, and included in preflight. Series-level files in a top-level show folder (`tvshow.nfo` and documented series image names) join the operation group of one deterministic anchor episode of that show, so they move into the organized show folder and roll back with it; collisions, mixed-show folders, folders with no moving episode, and files the organized show folder already has stay in place. Season-level artwork and metadata, Movies, and unrelated directories are not organizer inputs at this stage; they stay in place as ignored companions.

Planning and mutation remain separate. Generating a plan never implies approval, and approval must never be inferred from a successful scan or test run.

## Data-driven exceptions

Show-specific aliases and numbering behavior belong in versioned override data or focused strategy code. Generic parsing code must not accumulate hidden `if show == ...` branches.

Checked-in override examples and regression fixtures are synthetic. Deployment-specific aliases, provider IDs, years, filenames, and mappings belong in local untracked data.

## Public repository privacy

Source, tests, docs, examples, issues, and committed fixtures must not contain real environment details such as personal absolute paths, usernames, machine/host names, network addresses, share names, directory inventories, account identifiers, private filenames, production logs, or copied library metadata.

A problem found against a private library should be reduced to the smallest synthetic reproduction before it is committed.

Generated inventory exports, caches, manifests, plans, reports, copied media roots, and common video files are excluded by `.gitignore`.

## Testing

The committed test suite is deterministic and offline. Tests use synthetic names, temporary directories, zero-byte media stand-ins, and minimal provider-shaped fixtures.

The normal development gate is:

```bash
python -m pytest
python -m ruff check jellyfin_show_organizer tests
python -m ruff format --check jellyfin_show_organizer tests
jmo --version
jmo plan --help
jmo doctor --help
jmo inspect --help
```

The `organizer` console command remains a compatibility alias, and direct package execution remains supported.

The end-user workflow also includes the read-only `doctor` and `inspect`
commands, plus `config example` and `overrides example` helpers. These commands
are convenience layers around the same planner artifacts; they do not bypass
review, preflight, approval, journaling, or rollback requirements.

Embedding applications should use the narrow public surface in
`jellyfin_show_organizer.api`: `plan_library` returns the normal immutable
planning outcome, and `inspect_audit` returns structured counts from an audit
bundle. The API does not expose a media-mutation shortcut; integrations must
still use the explicit reviewed CLI apply contract.

## Upstream foundation

JMO began from the MIT-licensed `jkwill87/mnamer` project by Jessy Williams and has since diverged into a Jellyfin-focused architecture. The retained attribution and independence statement are documented in `ACKNOWLEDGMENTS.md`.

## License

MIT. The original upstream copyright and permission notice is retained in `LICENSE.txt`.
