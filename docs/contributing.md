# Contributing to JMO

Jellyfin Media Organizer is a public, plan-first project. Contributions should remain deterministic, machine-neutral, synthetic, and non-mutating unless a future issue explicitly owns the gated apply path.

## Development setup

Python 3.12 or newer is required. From a source checkout:

```bash
python -m venv .venv
./.venv/bin/python -m pip install -e ".[dev]"
./.venv/bin/python -m pytest
./.venv/bin/python -m ruff check jellyfin_show_organizer tests tools setup.py
./.venv/bin/python -m ruff format --check jellyfin_show_organizer tests tools setup.py
./.venv/bin/python -m mypy jellyfin_show_organizer tests
./.venv/bin/python tools/check_repository_safety.py
```

On Windows PowerShell, activation is optional:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check jellyfin_show_organizer tests tools setup.py
.\.venv\Scripts\python.exe -m ruff format --check jellyfin_show_organizer tests tools setup.py
.\.venv\Scripts\python.exe -m mypy jellyfin_show_organizer tests
.\.venv\Scripts\python.exe tools\check_repository_safety.py
```

### Run one test file first

From the repository root, use the Python 3.12+ environment created above.
The filename parser tests use synthetic inputs and need no media, provider
credentials or network calls. Disable coverage for this focused run because
the default coverage threshold applies to the entire package.

```bash
./.venv/bin/python -m pytest --no-cov -q tests/local/test_filename_parser.py
```

```powershell
.\.venv\Scripts\python.exe -m pytest --no-cov -q tests/local/test_filename_parser.py
```

### Validate the whole change

Use Ruff's `check` for lint, `format --check` to check formatting without
writing files, and mypy for type errors. Remove `--check` from the formatting
command to apply formatting locally. Review the diff before committing.

After installing the development extras, the complete local gate can also be
run with one command:

```bash
./.venv/bin/python tools/run_checks.py
```

On Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe tools\run_checks.py
```

The wrapper runs the checks in the same order as pull-request CI and stops at
the first failure. The individual commands above remain useful when iterating
on one layer.

CI also checks Linux on Python 3.12, 3.13, and 3.14, Windows on Python 3.12, and macOS on Python 3.12. It also checks repository safety, branch coverage, and clean wheel/source-distribution installs on all three operating systems.

## Synthetic fixtures

Use fabricated titles, filenames, provider payloads, and temporary directory trees in public tests. When a real library reveals a defect, reduce it to the smallest synthetic reproduction before changing code.

Generated inventories, caches, plans, reports, override catalogs, and media files remain local and untracked.

## Filename parsing and matchers

Parser rules should recognize structural evidence rather than specific shows. Ambiguous numeric forms remain unresolved unless an explicit policy makes the interpretation unique.

Matchers consume typed parse/catalog evidence and return explicit method, confidence, and reasons. Provider access stays outside parser and matcher logic. Add fabricated regression coverage for the supported form and its ambiguity boundary.

## Aliases and overrides

Packaged defaults live under `jellyfin_show_organizer/data/` and must remain generic. Deployment-specific aliases, years, provider identities, numbering choices, and title preferences belong in explicit local override files.

Do not add a one-off title check in Python when the behavior belongs in typed configuration or an override contract.

## Numbering policies

Current modes include aired, absolute, parenthesized absolute, segment-title, special/OVA-OAD, and date-based matching.

New ordering behavior must be represented through typed parse/model/override/provider evidence. One source-show group cannot silently mix numbering policies, and provider-backed mappings fail closed when no unique destination exists.

See `docs/matching.md`.

## Destination policies

Destination construction consumes already-resolved logical identity. It must not reparse filenames or perform provider lookup.

Changes must remain deterministic across Windows and POSIX semantics and retain coverage for reserved names, forbidden characters, trailing-dot/space hazards, Unicode/case convergence, path-length limits, multi-episode names, specials, and collision keys.

A sanitization collision is evidence for duplicate/preflight handling, not permission to overwrite a destination.

## Sidecars

Sidecars are companions to a resolved video, not standalone episodes. A new rule must define deterministic association, destination derivation, collision behavior, and ambiguous/unsupported handling.

Unsupported adjacent files remain untouched unless a later explicit feature handles them.

## Metadata providers

TVMaze remains the primary provider, with optional TMDb support selected by the
provider-neutral adapter boundary. Provider-specific response shapes belong
behind `jellyfin_show_organizer/providers.py`.

Use `ProviderIdentity`, normalized provider show/episode models, provider-scoped snapshots, and the `MetadataProvider` protocol rather than spreading raw provider fields through parser, assignment, destination, duplicate, report, or preflight code.

Adding a second provider should require an adapter plus fabricated offline fixtures, not show-specific parser branches or planner-wide rewrites.

## Plan, reports, and preflight

The immutable plan is the source of truth. Reports derive from the same canonical records used for hashing and preflight.

Planning and preflight do not move, copy, rename, overwrite, or delete media and do not create planned destination directories. Any blocking invariant rejects the whole plan.

## Apply boundary

Media mutation must remain isolated in `apply_execution.py` and the explicit `apply` CLI path; it must never appear incidentally in parser, provider, report, documentation, or cleanup work.

Apply changes must preserve exact plan/review/revision/root approval, status-gated operation groups, immediate live revalidation, no-overwrite atomic renames, durable journal events, conservative rollback/resume, and synthetic fault-injection coverage.

## Documentation and releases

Keep examples copy/pasteable and platform-neutral. Windows examples should invoke the virtual environment executables directly rather than requiring PowerShell activation or execution-policy changes.

Normal pull-request CI verifies installable artifacts but does not publish packages. The `v0.1.0` version tag was the first verified release, `v0.1.1` was the reviewed-duplicate patch release, `v0.2.0` added onboarding/reporting, `v0.3.0` added guided review workflows, `v0.3.1` added protected PyPI publication, `v0.4.0` added guided run plus the optional second provider, and `v0.4.1` corrected provider reporting in the live CLI. Publishing a GitHub Release remains a separate deliberate step. No release authorizes media mutation outside the apply safety contract.

See `docs/releasing.md` for version, tag, and artifact rules.
