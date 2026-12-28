# Jellyfin Media Organizer (JMO)

Point JMO at a messy folder of movies, shows, or both, and it sorts them into a layout Jellyfin can scan.

```text
jmo organize "D:\Media"
```

It looks through the folder, shows you what would move, and asks once. Then it moves and renames:

```text
Before                                            After
The.Movie.1999.1080p.BluRay.x264/movie.mkv        Movies/The Movie (1999)/The Movie (1999).mkv
Example.Show.S01E02.720p.mkv                      Shows/Example Show (2015)/Season 01/Example Show (2015) S01E02 - Second.mkv
```

- **Nothing is deleted or overwritten.** `jmo undo` puts every file back where it was.
- **Anything unclear stays where it is.** JMO tells you why, and the rest still gets organized.
- **Run it again any time** you add files. What is already in place is left alone.
- Subtitles, posters, and `.nfo` files go along with their movie or show.

Useful options: `--dry-run` only shows the moves, `--to FOLDER` puts the library somewhere else on the same drive, and `--yes` skips the question. Running `jmo` with nothing after it asks for the folder. See [Organize a folder](docs/organize.md) for the details.

## Quick start

You need Python 3.12 or newer. `jmo organize` is newer than the v0.4.1 release on PyPI, so install it from this repository for now.

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install "git+https://github.com/akjroller/jellyfin-media-organizer.git"
.\.venv\Scripts\jmo.exe organize "D:\Media"
```

macOS and Linux:

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install "git+https://github.com/akjroller/jellyfin-media-organizer.git"
./.venv/bin/jmo organize ~/Media
```

When it finishes, it prints the folders to add in Jellyfin under Dashboard > Libraries.

The rest of this page covers the step-by-step workflow for TV shows, where every decision is reviewed and approved by hash before anything moves.

## Try the reviewed workflow in five minutes (without your media)

The safest way to evaluate JMO is with its disposable synthetic demo. It never
reads your library, never calls a provider, and never changes files outside the
demo directory.

PyPI is the preferred installation source, and the current
[v0.4.1 release](https://pypi.org/project/jellyfin-media-organizer/0.4.1/)
is available there. Start in a writable working directory with Python 3.12
installed (or adjust `-3.12` to a newer installed version). No environment
activation is needed.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install "jellyfin-media-organizer==0.4.1"
```

After installation succeeds, run the same disposable demo workflow:

```powershell
.\.venv\Scripts\jmo.exe demo --output .\jmo-demo
.\.venv\Scripts\jmo.exe doctor .\jmo-demo\Shows --destination-root .\jmo-demo\OrganizedShows --output-dir .\jmo-demo\State\runs\initial --cache-dir .\jmo-demo\State\cache
.\.venv\Scripts\jmo.exe inspect .\jmo-demo\State\runs\demo-run
```

The `jmo-demo` directory must not already exist; choose a new `--output` path
for another run. The demo's `README.txt` also prints commands with the exact
paths. `inspect` takes the generated audit bundle (`State/runs/demo-run`),
not the parent state directory. On macOS/Linux, use `python3` to create the
environment and `.venv/bin/python` / `.venv/bin/jmo` for its executables.
See [package publishing](docs/publishing.md) for the maintainer setup and trust
boundary.

If you prefer a source checkout, follow [Install](#install) below first.
The demo creates a deterministic synthetic plan with a matched episode, a
duplicate review group, and an explicit held file. A simple ready-plan summary
looks like this:

```text
records=1
matched=1
extra=0
duplicate=0
held=0
suspicious=0
unresolved=0
preflight_ready=true
apply_safe=true
```

The complete fabricated walkthrough, including duplicate, held, extra, sidecar,
and ambiguous examples, is in the [synthetic case study](docs/synthetic-case-study.md).
To report a problem safely, see [Getting help](docs/getting-started.md#getting-help-and-reporting-problems).

The reviewed workflow covers TV shows only. It is for people who want to inspect
and approve a proposed Jellyfin layout record by record before anything can move.

For a real library, the simplest way into it is the guided wizard:

```powershell
.\.venv\Scripts\jmo.exe wizard
```

The wizard walks through setup, doctor, planning, review, and the
read-only apply check. The wizard stops there and prints the exact artifacts for
the explicit `jmo apply` command; it never performs a media mutation itself.
Advanced users and automation can continue to use the explicit `plan`, `review`,
`inspect`, and `apply` commands.

This workflow is intentionally conservative: planning and review remain non-mutating, while `jmo apply` is an explicitly gated executor for one exact reviewed plan. Apply permits only same-filesystem, atomic, no-overwrite renames for `matched` and `extra` operation groups. It never copies across filesystems, overwrites, deletes, quarantines, or moves duplicate/held/ignored records.

## Current capabilities

- deterministic parsing of common season/episode, absolute, special/OVA-OAD, and date-based filename patterns;
- read-only inventory scanning for `.mkv`, `.mp4`, `.avi`, `.m4v`, `.mov`, `.webm`, `.wmv`, `.ts`, `.m2ts`, `.mts`, `.mpg`, and `.mpeg` files, with disc images, Blu-ray/DVD
  folder structures, rarer containers, and samples reported in `skipped.csv`
  instead of being silently dropped;
- explicit handling of samples, unreadable entries, blocked links, extras, and ambiguous evidence;
- versioned organizer plan models and immutable JSON schema contracts;
- data-driven aliases and numbering policies;
- persistent TVMaze cache primitives for deterministic/offline replay;
- canonical TVMaze show resolution with fail-closed ambiguity handling;
- a namespaced metadata-provider boundary with TVMaze and optional TMDb support;
- end-to-end, show-grouped plan generation with cached provider metadata;
- companion planning for subtitles, Jellyfin episode files (`<episode>.nfo` and
  `<episode>-thumb.jpg`), and series files (`tvshow.nfo`, `poster.jpg`, ...),
  with duplicate-safe operation groups;
- immutable JSON/CSV/text audit bundles with provenance and stable hashes;
- whole-plan preflight that blocks unresolved, colliding, or unsafe plans;
- session-bound, resumable **non-mutating review** for duplicate groups and held sources;
- exact-hash, revision, and root-bound apply confirmation;
- append-only durable apply journals with group rollback, resume, and verification;
- optional, separately confirmed cleanup of source folders an apply left empty, with a restore step for rollback;
- an explicit `jmo jellyfin-refresh` command that asks your Jellyfin server to rescan after a move;
- synthetic regression fixtures for ambiguous and adversarial cases.

`jmo plan` is operational and remains strictly non-mutating. It inventories one explicit Shows root, resolves each show through the persistent provider cache, constructs destinations, classifies duplicates and companions, runs preflight, and writes an immutable audit bundle. It never moves, copies, renames, overwrites, or deletes media.

For first-time setup, run `jmo doctor` before planning and `jmo inspect` after a
run to get a concise status summary. `jmo config example` and `jmo overrides
example` generate starter files for reusable local configuration. `jmo init`
creates that state layout in one step, and `jmo demo` creates a disposable
synthetic workspace for learning the workflow without real media.

After initialization, use `jmo run --state-dir <state>` for normal repeatable
paper runs. It loads the saved roots and provider settings and creates a fresh
timestamped audit bundle without overwriting prior runs.

Provider details, including the optional TMDb adapter and its credential-safe
cache behavior, are documented in [providers](docs/providers.md).

`jmo review` consumes a fresh plan-schema-v3 manifest and records explicit review decisions into a resumable session plus a new reviewed override contract. Review can resolve duplicate decisions and held sources as provider-confirmed episodes/specials or explicit extras, but it is also strictly non-mutating: quarantine choices are markers only, and review never moves, deletes, or quarantines media. See the [non-mutating review workflow](docs/review-workflow.md) before using it.

`jmo apply` consumes the already-reviewed `plan.json`, `preflight.json`, and `run-provenance.json`. It does not rerun parsing or make review decisions. Start with `--check-only`; an actual run additionally requires an external journal and the exact confirmation token bound to the plan hash, review-session hash, clean source revision, source root, and destination root. See the [apply safety contract](docs/apply-safety-contract.md).

## Requirements

- Python 3.12+
- CI is configured for Linux on Python 3.12, 3.13, and 3.14, plus Windows and macOS on Python 3.12. Installed wheel/sdist workflows run on all three operating systems; consult the CI results for the revision you install.
- Project metadata advertises Python 3.12, 3.13, and 3.14 support.

The runtime package currently has no third-party dependencies.

## Repository identity

The standalone project is maintained in the `jellyfin-media-organizer` repository, matching the installable project name. This repository name is the intentional long-term identity for JMO rather than a temporary fork-era name.

Maintained project metadata points to this repository and its issue tracker. Packaging or documentation changes should not reintroduce obsolete upstream package/repository URLs as JMO's own project metadata; historical upstream credit remains in the acknowledgments and license sections below.

## Install

From a source checkout:

```bash
git clone https://github.com/akjroller/jellyfin-media-organizer.git
cd jellyfin-media-organizer
python -m venv .venv
./.venv/bin/python -m pip install .
./.venv/bin/jmo --version
./.venv/bin/jmo plan --help
```

Windows PowerShell does not require virtual-environment activation or an execution-policy change:

```powershell
git clone https://github.com/akjroller/jellyfin-media-organizer.git
cd jellyfin-media-organizer
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\jmo.exe --version
.\.venv\Scripts\jmo.exe plan --help
```

A minimal planning run uses separate existing source and destination roots, plus generated-state locations outside both media roots:

```bash
./.venv/bin/jmo plan ExampleMedia/Shows \
  --destination-root ExampleMedia/OrganizedShows \
  --output-dir LocalState/audit-001 \
  --cache-dir LocalState/cache
```

In PowerShell, use `.\.venv\Scripts\jmo.exe` instead of `./.venv/bin/jmo` and put the arguments on one line (Bash backslashes are not PowerShell continuations).

For a complete first-time sequence, see [Getting started](docs/getting-started.md). Other documentation uses `jmo` as shorthand for the executable in your environment; activation is optional.

Normal wheels and source distributions carry a file-verified build revision. They do not need a Git checkout at runtime. Builds made from dirty checkouts remain ineligible for apply, and altered or unstamped installations fail closed. Reinstall after pulling changes: `pip install .` installs a snapshot, not a live view of the checkout. Build metadata verifies integrity, not publisher authenticity; install artifacts only from a trusted source.

Review `plan.json`, `plan.sha256`, `decision.sha256`, `run-provenance.json`, `preflight.json`, `preflight.txt`, and the CSV reports in the output directory. A ready plan exits `0`; configuration, provider, unresolved, and preflight failures use distinct nonzero exit codes.

Use `--offline` for a hard zero-provider-call replay from a warmed cache and `--refresh` for a deliberate refresh. Local override files are passed explicitly with `--overrides`. `--json` emits the versioned machine-readable summary; `--verbose` opts into additional local diagnostic detail.

The historical `organizer` command remains available as a compatibility alias:

```bash
organizer --version
organizer plan --help
```

You can also run the package directly:

```bash
python -m jellyfin_show_organizer --version
python -m jellyfin_show_organizer plan --help
```

Embedding applications can import the deliberately small read-only API:

```python
from jellyfin_show_organizer.api import inspect_audit, plan_library
```

The API exposes planning and audit inspection only. It does not bypass review,
preflight, approval, journaling, or rollback requirements.

## Safety boundary

`jmo organize` handles movies and shows. It uses the same journaled, no-overwrite moves as `jmo apply`, but asks one plain question instead of requiring hash approvals.

The reviewed workflow (`plan`, `review`, `apply`) is **Shows-only**. Do not point it at a Movies directory, a mixed media root, or a parent directory containing unrelated media.

Planning, review, preflight, and `jmo apply --check-only` are read-only with respect to media. A successful plan or completed review is not authorization to mutate files. In this workflow, mutation requires the explicit `apply` subcommand, three exact approval values, a root-bound confirmation token, a journal outside the media roots, and successful live revalidation.

Apply eligibility is status-based. Only `matched` and `extra` video records plus their `associated` companions may move. A duplicate loser can retain the collided destination as audit evidence, so implementations and operators must never interpret a non-null destination as movement eligibility.

Repository examples and tests use synthetic paths and fixtures. Real library inventories, provider caches, manifests, reports, media files, deployment-specific overrides, machine-specific paths, and other environment-specific data should remain local and untracked.

## Documentation

Using JMO:

- [Organize a folder](docs/organize.md): the one-command way, for movies and shows
- [Getting started](docs/getting-started.md): install, plan, review, apply, and getting help
- [Non-mutating review workflow](docs/review-workflow.md)
- [Apply safety contract](docs/apply-safety-contract.md): approval, recovery, rollback, quarantine, and folder cleanup
- [Local overrides](docs/local-overrides.md), including duplicate winner preferences
- [Troubleshooting safely](docs/troubleshooting.md)
- [Synthetic case study](docs/synthetic-case-study.md)

How it works:

- [Architecture](docs/jellyfin-show-organizer-architecture.md)
- [Operational runbook](docs/jellyfin-show-organizer-runbook.md)
- [How JMO matches shows and episodes](docs/matching.md)
- [Metadata providers, cache, and offline policy](docs/providers.md)

Maintaining JMO:

- [Contributor workflow](docs/contributing.md)
- [Release and versioning policy](docs/releasing.md)
- [Package publishing](docs/publishing.md)
- [Plan-only release-candidate validation](docs/release-candidate-validation.md)
- [Security policy](SECURITY.md), [Changelog](CHANGELOG.md), [Roadmap](ROADMAP.md), [Upstream acknowledgments](ACKNOWLEDGMENTS.md)

## Development

The quickest complete local validation is:

```bash
python tools/run_checks.py
```

It runs the same constraints, lint, format, type, test, and repository-safety
gates used by CI. Use the individual commands below when iterating on one
check.

```bash
python -m pip install -e ".[dev]"
python tools/check_ci_constraints.py
python -m ruff check jellyfin_show_organizer tests tools
python -m ruff format --check jellyfin_show_organizer tests tools
python -m mypy jellyfin_show_organizer tests
python -m pytest
python tools/check_repository_safety.py
```

Public regression tests use fabricated data and offline provider fixtures. See the [contributor workflow](docs/contributing.md) before adding parser, matcher, numbering, destination, sidecar, override, or provider behavior.

## Project layout

```text
jellyfin_show_organizer/   core application package
  data/                    versioned schemas and generic packaged defaults
tests/
  fixtures/                synthetic deterministic fixtures
  local/                   offline test suite
docs/                      architecture and operating guidance
```

## Releases

JMO uses Semantic Versioning. Pull-request CI builds and verifies both wheel and source-distribution installs in isolated environments. Verified artifacts can be built by the deliberate release-artifact workflow or a matching version tag; the repository does not automatically publish packages to a package registry.

The `v0.1.0` version tag was the first verified release. The `v0.1.1` patch release added the reviewed-duplicate winner fix, `v0.2.0` added onboarding, review-status, reporting, and contributor-workflow foundations, `v0.3.0` added guided review workflows and quarantine hardening, `v0.3.1` added the protected PyPI publication path, `v0.4.0` added guided run plus the optional second provider, and `v0.4.1` corrected provider reporting in the live CLI. A GitHub Release is published separately from the tag and does not itself approve or authorize any media run. The presence of `jmo apply` in source remains subject to the explicit apply safety contract.

See the [release policy](docs/releasing.md) for the version source of truth, supported runtime matrix, tag rules, artifact verification process, and privacy boundary.

## Project history and credit

JMO began as a fork of [`jkwill87/mnamer`](https://github.com/jkwill87/mnamer), created and maintained by Jessy Williams. That MIT-licensed project provided the original media-organizing groundwork from which this project started.

JMO has since diverged into its own Jellyfin-focused, plan-first design. The upstream project and its maintainers are not responsible for JMO's current behavior or support. See [ACKNOWLEDGMENTS.md](ACKNOWLEDGMENTS.md) for the retained attribution.

## License

MIT. The original upstream copyright and permission notice is retained in `LICENSE.txt`.
