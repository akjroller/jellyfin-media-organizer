# Troubleshooting JMO safely

Jellyfin Media Organizer is **Shows-only** and plan-first. Troubleshooting should never require moving media by hand, weakening preflight, bypassing the exact apply confirmation, or publishing a real library listing.

All examples below are fabricated. Replace them locally with your own paths, but do not paste private inventories, generated plans, provider caches, machine names, usernames, network addresses, or full production logs into public issues.

## PowerShell says script execution is disabled

JMO does not require virtual-environment activation. Use the environment's Python or console executable directly:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\jmo.exe plan --help
```

Do not change PowerShell execution policy just to run JMO.

## Planning fails before an audit bundle is produced

First confirm that the selected source is the exact Shows root and that destination/cache/output locations are separate from it:

```text
ExampleMedia/
  Shows/
  OrganizedShows/
LocalState/
  cache/
  audit-001/
```

A Movies directory, mixed-media parent, symlinked/junction source root, missing required path, invalid configuration value, or unsafe generated-state location is expected to fail closed.

Run `jmo plan --help` and compare the command with the current public options. Add `--verbose` only when you intentionally want more local diagnostic detail on your own machine.

## Provider data is unavailable

A warmed cache can be replayed with a hard zero-provider-call contract:

```bash
jmo plan ExampleMedia/Shows \
  --destination-root ExampleMedia/OrganizedShows \
  --output-dir LocalState/audit-offline \
  --cache-dir LocalState/cache \
  --offline
```

Use `--refresh` only when you deliberately want to refresh provider data. `--offline` and `--refresh` are mutually exclusive.

Do not publish the contents of a real provider cache to diagnose a bug. Reduce the behavior to a fabricated provider-shaped test fixture instead.

### Why did an offline lookup miss?

Check that `--cache-dir` points to the same directory as the earlier plan.
TVMaze keeps title searches in `search/` and episode catalogs in `episodes/`.
A search hit alone cannot supply a missing episode list. Optional TMDb data
lives under `tmdb/` and does not fill a TVMaze cache miss.

| Mode | What happens to a TVMaze lookup |
| --- | --- |
| `--offline` | Replays cached results without network access. A miss stays a miss. |
| `--online` | Can fetch missing results. An existing stale entry can still be replayed. |
| `--refresh` | Allows replacement of stale or failed entries. A fresh success can be reused. |

If offline operation is required, leave the item unresolved. Otherwise run
a new plan with the same cache and a new output directory. Choose one mode
and inspect the new audit before review. Uncertain records stay untouched.

For a completed audit, export a sanitized report to a new directory:

```sh
jmo report LocalState/audit-offline --output LocalState/offline-report
```

Inspect the export before sharing. Keep the original cache and audit private.
See [cache and offline policy](providers.md#cache-and-offline-policy).

## The plan is unresolved or suspicious

This is a normal fail-closed outcome, not permission to force a mapping. Review the immutable audit bundle, especially the mapping/unresolved reports and `preflight.txt`.

If a deterministic local correction is appropriate, put it in an untracked override file and validate it first:

```bash
jmo overrides validate LocalState/example-overrides.toml
```

Then pass it explicitly to planning:

```bash
jmo plan ExampleMedia/Shows \
  --destination-root ExampleMedia/OrganizedShows \
  --output-dir LocalState/audit-with-overrides \
  --cache-dir LocalState/cache \
  --overrides LocalState/example-overrides.toml
```

An override must not be used to bypass a whole-plan preflight block.

## A destination collision or unsafe path is reported

Do not manually move one file to make the warning disappear. JMO intentionally treats case convergence, Unicode convergence, reserved names, path-length hazards, existing destinations, and unrelated sources that sanitize to the same destination as planning problems.

Keep the media unchanged, reduce the collision to a synthetic reproduction, and fix the relevant parser, numbering, destination, override, duplicate, or preflight policy.

## A subtitle or adjacent file is not associated

Subtitle association is conservative. Supported subtitle extensions are `.srt`, `.ass`, `.ssa`, `.vtt`, `.sub`, and `.idx`; `.idx` + `.sub` pairs stay together. Language/default/forced/SDH/CC suffixes are preserved when the association is deterministic.

Jellyfin episode files move with their video when they match its filename exactly: `<video filename>.nfo` and `<video filename>-thumb.<jpg|jpeg|png|webp|gif|bmp|tif|tiff>`. They are renamed to the new episode filename. Series-level files directly in a top-level show folder (`tvshow.nfo`, and `poster`, `folder`, `cover`, `show`, `fanart`, `backdrop`, `background`, `art`, `banner`, `logo`, `clearlogo`, `landscape`, or `thumb` images) move into the organized show folder together with one episode of that show, and roll back with it. They stay in place, as ignored companions with a reason, when the folder's episodes do not resolve to exactly one moving show (`show-folder-has-no-moving-episode`, `show-folder-has-several-shows`), when two source folders bring the same file to one show (`show-file-collision`), or when the organized show folder already has that file (`destination-show-file-exists`); existing organized artwork is never replaced. Season files (`season.nfo`, artwork inside season folders), a plain `<video filename>.jpg`, and episode files shared by two videos with the same filename (for example an `.mkv` and an `.m4v`) stay in place as ignored companions.

Hidden files without an extension (such as `.DS_Store`) and files named `README` or `LICENSE` stay in place as ignored companions and do not block a plan. The same goes for text files (`.txt`) and the files Windows creates by itself (`Thumbs.db`, `ehthumbs.db`, `desktop.ini`).

Ambiguous sidecars remain unresolved. Unsupported adjacent files remain untouched rather than being silently deleted. Do not rename or delete the source files merely to force the current planner to accept them.

## Apply check fails

Do not bypass the failure or move files manually. A changed plan/review hash, dirty or different source revision, stale fingerprint, existing destination, provider/preflight mismatch, unsafe root, or cross-filesystem target intentionally invalidates apply approval.

Regenerate and review the plan when its inputs changed. Use `jmo apply --check-only` again with the final clean revision and exact artifacts. It must succeed immediately before obtaining a new confirmation token.

### "this filesystem does not support atomic no-overwrite rename"

Apply only moves files with a rename that refuses to replace an existing file. Many network mounts (NFS, SMB/CIFS, and FUSE filesystems such as rclone or sshfs) do not support that on Linux, so JMO stops before moving anything. Do not work around it by copying files manually. Run JMO on the machine that hosts the library, where the files are on a local filesystem, or move the library to a filesystem that supports it. If the error mentions a writable destination instead, check permissions on the destination root. A leftover `.jmo-rename-probe-*` directory can only remain after a crash; it contains nothing but probe files and is safe to delete.

## Apply was interrupted

Keep the journal and adjacent lock file. The lock file is persistent, but its operating-system lock is released when the process exits. Run the same exact command with the same artifacts, approval values, roots, journal, and confirmation token, adding `--resume`.

Resume verifies completed destinations and will not repeat a recorded move. If the journal and filesystem cannot prove one state, JMO stops with the affected source/destination identity. Inspect that group and preserve both sides; do not delete either copy or edit the journal to force progress.

## Reporting a bug publicly

Create the smallest fabricated reproduction that demonstrates the behavior. Good reports contain:

- a synthetic filename or temporary directory tree;
- the JMO version from `jmo --version`;
- the command shape with fabricated paths;
- the expected terminal status or safety outcome;
- the minimal error/reason text needed to identify the defect.

Do not include real media names, directory listings, plans, reports, caches, override catalogs, host/network details, or copied terminal sessions containing identifying paths. If a defect was discovered on a private library, translate it into a synthetic regression before posting it.
