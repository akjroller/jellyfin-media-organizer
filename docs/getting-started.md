# Getting started with JMO

> Just want your movies and shows sorted? Use `jmo organize`, described in
> [Organize a folder](organize.md). This guide covers the reviewed workflow for
> TV shows, where you approve an exact plan before anything moves.

Jellyfin Media Organizer (JMO) turns a messy **TV-show** library into a
Jellyfin-friendly layout. It is deliberately plan-first:

1. `plan` inventories and proposes changes without touching media.
2. `review` records explicit decisions for duplicates and held files.
3. A second `plan` compiles the reviewed state and runs preflight.
4. `apply --check-only` rechecks the live filesystem and prints a confirmation token.
5. Only an explicit `apply` command with that token moves files.

This workflow supports shows only. Point it at the exact Shows directory, not a
Movies directory, a mixed-media parent, or a drive root.

## Install

JMO requires Python 3.12 or newer. From a source checkout:

### Windows PowerShell

```powershell
git clone https://github.com/akjroller/jellyfin-media-organizer.git
Set-Location jellyfin-media-organizer
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\jmo.exe --version
```

### Linux or macOS

```bash
git clone https://github.com/akjroller/jellyfin-media-organizer.git
cd jellyfin-media-organizer
python3 -m venv .venv
./.venv/bin/python -m pip install .
./.venv/bin/jmo --version
```

The commands below use `jmo`. If the virtual environment is not activated,
replace it with `.\.venv\Scripts\jmo.exe` on PowerShell or
`./.venv/bin/jmo` on Linux/macOS.

## Find commands without shell completion

JMO uses argparse and does not ship a Bash or PowerShell completion script.
Start with the command list, then ask a subcommand for its options. These
examples only display help. They require no library, configuration or account.

```bash
./.venv/bin/jmo --help
./.venv/bin/jmo plan --help
./.venv/bin/jmo review --help
```

```powershell
.\.venv\Scripts\jmo.exe --help
.\.venv\Scripts\jmo.exe plan --help
.\.venv\Scripts\jmo.exe review --help
```

## Five-minute disposable walkthrough

Learn the workflow without pointing JMO at real media:

```text
jmo demo --output JMO-demo
jmo inspect JMO-demo/State/runs/demo-run --json
```

`demo` creates fabricated files, an offline cache, and an audit bundle that
intentionally contains a duplicate review group and an explicit held file. It
never reads or changes an existing directory and refuses to overwrite its
output. Because the demo already includes its own state and audit, do not run
`jmo init` against `JMO-demo`; use `init` for a separate library instead.

## Guided setup

If you do not want to assemble the paths and flags yourself, run the wizard:

```text
jmo wizard
```

The wizard asks for the Shows directory, destination, state directory, and
provider mode, shows the choices back to you, and requires confirmation before
creating state. It offers a safe default when it finds one likely `Shows`,
`TV`, or `Media` directory, but never silently chooses among multiple folders.
It runs the read-only doctor and paper plan, prints a plain-language summary of
what will move and what will stay untouched, offers guided review for duplicate
and held records, rebuilds the reviewed plan, and can run the read-only apply
check. The wizard stops after that check and prints the exact artifacts for the
explicit `jmo apply` command; it never performs a media mutation itself. If a
previous state directory is found, the wizard can resume it into a new
timestamped audit bundle without overwriting earlier evidence. The wizard
never moves, deletes, overwrites, or quarantines media. Only the explicit
`jmo apply` command can move the exact reviewed operation groups after all
apply-contract checks pass.

The default `auto` mode uses TVMaze first and consults TMDb only when the
TVMaze result is unresolved or ambiguous. TMDb comparison is enabled only when
`JMO_TMDB_ACCESS_TOKEN` is set; without it, auto mode behaves like the existing
TVMaze path and remains fully offline-safe.

For a new library, initialize a separate state directory and run the read-only
doctor check before planning:

```text
jmo init /path/to/Shows --destination-root /path/to/OrganizedShows --state-dir LocalState
jmo doctor /path/to/Shows --destination-root /path/to/OrganizedShows --output-dir LocalState/runs/initial --cache-dir LocalState/cache
jmo run --state-dir LocalState
```

After `jmo init`, `jmo run --state-dir LocalState` is the normal repeatable
command. It reads the saved roots and provider settings, creates a fresh
timestamped audit bundle, and never overwrites an earlier run.

Every path is an example. Replace it with paths appropriate to your operating
system; keep state, cache, and audit output outside both media roots.

## Configure once, then reuse

To manage the configuration yourself instead of using `jmo init`, create a
state directory outside both media roots and save this as
`LocalState/planning.toml`:

```toml
schema_version = 1

[plan]
destination_root = "../OrganizedShows"
output_dir = "./audit"
cache_dir = "./cache"
provider_mode = "auto"
max_path_length = 240
max_component_length = 180
```

Paths in the config are relative to the config file. The destination directory
must already exist and be on the same filesystem as the source. The state and
cache paths must be outside both media roots. Command-line options override the
config file.

An empty override file is optional for a first run. If you use one, create and
validate it explicitly:

```text
schema_version = 4
```

```text
jmo overrides validate LocalState/base-overrides.toml
```

## The safe first run

Use a disposable copy or a small representative subset first. Replace the
example paths with your own exact directories:

Before the first plan, run the read-only environment check:

```text
jmo doctor /path/to/Shows \
  --destination-root /path/to/OrganizedShows \
  --output-dir LocalState/audit \
  --cache-dir LocalState/cache
```

Every check must pass before planning. This catches missing roots, cross-volume
destinations, and state directories accidentally placed inside the media tree.

```text
jmo plan /path/to/Shows --config LocalState/planning.toml --overrides LocalState/base-overrides.toml
```

For a large library, add `--progress` to show inventory and show-resolution
progress on stderr. Progress is suppressed for `--json` so automation receives
machine-readable output only.

PowerShell example:

```powershell
.\.venv\Scripts\jmo.exe plan "D:\Media\Shows" --config "C:\JMO\LocalState\planning.toml" --overrides "C:\JMO\LocalState\base-overrides.toml" --json
```

Inspect the generated `summary.txt`, `preflight.txt`, `mapping.csv`,
`duplicates.csv`, `extras.csv`, `unresolved.csv`, and `sidecars.csv`. A plan can
finish successfully while still leaving intentional held files or duplicate
losers at the source. `preflight_ready=true` means the approved movable subset
is safe; it does not mean every file will move.

For a quick overview without opening the report files individually:

```text
jmo inspect LocalState/audit
```

For a shareable machine-readable summary, omit the local audit path:

```text
jmo inspect LocalState/audit --json --redact-paths
```

This reports counts, readiness, and the plan identity without exposing local
directory names.

To generate the starter files from the installed version instead of copying
them from this guide:

```text
jmo config example --output LocalState/planning.toml
jmo overrides example --output LocalState/base-overrides.toml
```

If the plan contains duplicate or held review items, run:

```text
jmo review LocalState/audit/plan.json \
  --overrides LocalState/base-overrides.toml \
  --output LocalState/reviewed-overrides.toml \
  --session LocalState/review-session.json \
  --cache-dir LocalState/cache \
  --online
```

On PowerShell, put the command on one line or use PowerShell's backtick for
continuation; Bash `\` line continuations do not work in PowerShell. Review
decisions are persisted and resumable. Review never moves or deletes media.

Compile the reviewed plan into a new output directory:

```text
jmo plan /path/to/Shows --config LocalState/planning.toml --output-dir LocalState/reviewed-plan \
  --overrides LocalState/reviewed-overrides.toml \
  --review-session LocalState/review-session.json
```

For a deterministic replay, repeat with `--offline` and a different output
directory. Plan and decision hashes should match the online run.

## Reading the results

Every audit bundle includes `remaining.csv`. It is the authoritative list of entries that `jmo apply` deliberately leaves at the source or that still block apply. Matched videos, extras, and associated companions are excluded because they are apply-movable.

`remaining.csv` marks each row as `intentional` or `blocking`:

- duplicate loser videos and duplicate companions are intentional leftovers from apply; reversible quarantine is a separate approval;
- held videos and ignored companions are intentional leftovers;
- suspicious or unresolved videos and unresolved companions are blocking leftovers.

`skipped.csv` lists video files the inventory found but did not plan: samples, disc images and files inside Blu-ray/DVD folder structures (`BDMV`, `VIDEO_TS`), rarer containers JMO does not organize yet (such as `.flv` or `.rmvb`), and everything in folders named `Artwork`, `Metadata`, `Movies`, `Quarantine`, or `Subtitles`. They are never moved. `summary.txt` counts them as `skipped_samples`, `skipped_unsupported_videos`, and `skipped_in_ignored_folders`, and `jmo plan` prints a warning for the last two. If a show has one of those folder names, rename its folder and plan again.

`summary.txt` reports `readiness_state=not-evaluated|apply-ready|blocked`, `apply_safe`, `library_fully_organized`, and remaining totals. `apply_safe=true` means the approved movement subset may cross the apply boundary. It does **not** mean the source tree becomes empty. `library_fully_organized=true` is only reported when no planned leftovers remain at all.

### Which files follow an episode?

Check `sidecars.csv` before approving a move. Suppose a folder contains
`Alpha Series S01E01.1080p.WEB-DL.mkv` and a 720p copy of the same episode.
If the plan selects the 1080p copy, read the rows like this.

| File in the source folder | Status | Planned destination |
| --- | --- | --- |
| `Alpha Series S01E01.1080p.WEB-DL.en.srt` | `associated` | Beside the selected video, with its new name and the `.en.srt` suffix |
| The same 1080p stem with `.nfo` or `-thumb.jpg` | `associated` | Beside the video, keeping the respective suffix |
| The 720p copy's subtitle, NFO and thumbnail | `duplicate` | None. They stay with the duplicate copy |
| `season.nfo` | `ignored` | None. It stays in place |

At the top of a source show folder, `tvshow.nfo` and recognized artwork such
as `poster.jpg` follow one moving episode into the organized **show** folder.
They stay in place if the show is ambiguous, no episode moves, or the file
would collide with another show file.

A held video's companions are `ignored`. An ambiguous subtitle match is
`unresolved` and blocks the plan. Check `source_video` and `status` before
using the destination column. A duplicate video can still list the same
destination as the winner.

## Before the first move

Read the reviewed `summary.txt`, `remaining.csv`, and `preflight.txt`. Keep an
independent backup. Then run the exact reviewed artifacts with `--check-only`:

```text
jmo apply LocalState/reviewed-plan/plan.json \
  --preflight LocalState/reviewed-plan/preflight.json \
  --run-provenance LocalState/reviewed-plan/run-provenance.json \
  --source-root /path/to/Shows \
  --destination-root /path/to/OrganizedShows \
  --approve-plan-sha256 PLAN_HASH \
  --approve-review-session-sha256 SESSION_HASH \
  --approve-source-revision REVISION \
  --check-only
```

Check-only moves nothing. It reports the operation counts and prints the exact
confirmation token. The real move additionally requires that token and a new
journal path outside both media roots. Duplicate losers, held sources, ignored
companions, unresolved records, and suspicious records are never moved by
`apply`.

For interruption or recovery, keep the plan, review session, provenance,
preflight, approval values, and journal together. Use `--resume` with the same
artifacts; do not generate a replacement plan over a partially moved library.
See [the apply safety contract](apply-safety-contract.md) for rollback and
duplicate-quarantine procedures.

## After the move: let Jellyfin rescan

Jellyfin picks up the organized files on its next scheduled scan. To ask it to
rescan right away, create an API key in the Jellyfin dashboard (Dashboard >
API Keys), then:

```bash
export JMO_JELLYFIN_API_KEY='your-api-key'
jmo jellyfin-refresh --server http://localhost:8096
```

PowerShell:

```powershell
$env:JMO_JELLYFIN_API_KEY = 'your-api-key'
jmo jellyfin-refresh --server http://localhost:8096
```

`--server` can also come from `JMO_JELLYFIN_URL`. The command sends one
`POST /Library/Refresh` request and changes nothing on disk. The API key is read
only from the environment, so it never lands in your shell history or in any
JMO output, report, or log.

## Getting help and reporting problems

`jmo report LocalState/audit --output LocalState/report` writes a path-free
bundle that is safe to attach to a public issue. Do not publish a real library
listing or private filenames. A useful report contains:

- JMO version (`jmo --version`), operating system, and Python version;
- the command and its exit code;
- counts from `summary.txt` or `jmo inspect` and the relevant `preflight.txt`
  lines;
- the plan, decision, and review-session hashes;
- whether the run was online or offline;
- a minimal fabricated filename that reproduces the problem.

Use the issue templates for reproducible defects and feature proposals, and
GitHub Discussions for questions and workflow feedback. Never share provider
credentials, cache contents, approval tokens, journals, or unsanitized
real-library paths.
