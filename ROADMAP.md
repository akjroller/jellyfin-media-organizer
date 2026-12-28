# Roadmap

Jellyfin Media Organizer is a plan-first, fail-closed tool for organizing media libraries across operating systems and provider configurations.

## Current release: v0.4.1

The current release includes deterministic planning, hash-bound review sessions, guided first-run setup and the repeatable `jmo run`, check-only apply validation, the explicitly gated `jmo apply` with recovery journals, rollback, and reversible duplicate quarantine, redacted inspection and diagnostic reports, and the optional TMDb provider alongside TVMaze. Changes merged since then are listed under **Unreleased** in the [changelog](CHANGELOG.md).

## Priorities

- **First-run and onboarding:** keep `init`, `doctor`, `demo`, and `inspect` useful on clean installs with synthetic, portable examples.
- **Review UX:** show totals, percentages, movable and untouched records, failure categories, and evidence together; preserve resumable hash-bound decisions.
- **Provider and cache improvements:** make identity, freshness, offline replay, and provider failures clear without leaking credentials or caches.
- **Cross-platform packaging:** test supported Python versions and Windows, macOS, and Linux without machine-specific assumptions.
- **Recovery and rollback:** strengthen journal verification, resume, rollback, and uncertain-state diagnostics while keeping mutation explicit.
- **One-command use:** keep `jmo organize` working on messy real-world folders of movies and shows with no setup. Next: disc folders (`BDMV`, `VIDEO_TS`), moves between drives, and optional online lookup for movies without a year.

## Proposing work

Use the issue templates with synthetic examples. Never attach real inventories, private paths, provider caches, credentials, approval tokens, or raw private filenames.
