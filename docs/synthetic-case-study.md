# Synthetic case study: a messy Shows folder

This case study is entirely fabricated. It demonstrates the kind of evidence
JMO is designed to expose before an apply operation. It contains no real paths,
provider caches, credentials, or private filenames.

## Input

```text
Shows/
  Example Show/
    Example.Show.S01E01.1080p.WEB-DL.mkv
    Example.Show.S01E01.720p.WEB-DL.mkv
    Example.Show.S01E02.mkv
    Example.Show.S01E02.en.srt
    Example.Show.Sample.mkv
    poster.jpg
  Mystery Collection/
    Mystery Collection 01.mkv
```

The synthetic provider identifies `Example Show` unambiguously. The folder
contains two releases of episode 1, a subtitle for episode 2, a poster and a
sample. The provider cannot safely identify the title in `Mystery Collection`.

## Plan summary

```text
records=4
matched=2
extra=0
duplicate=1
held=0
suspicious=0
unresolved=1
companions=2
companion_associated=2
companion_ignored=0
skipped_samples=1
preflight_ready=false
preflight_findings=1
```

What that means:

- The higher-quality episode 1 release is the proposed winner.
- The other episode 1 release is a duplicate loser and stays untouched.
- The subtitle follows episode 2 and keeps its `.en.srt` suffix.
- The sample appears in `skipped.csv` and stays in place.
- The poster follows the selected episode 1 release into the show folder.
- `Mystery Collection 01.mkv` is unresolved, so the whole plan remains blocked.

## Review decision

Review records the decision and its evidence; it does not move anything.

```text
duplicate group: Example Show / S01E01
winner: 1080p WEB-DL
loser: 720p WEB-DL
reason: higher verified release quality; destination collision remains protected

held source: Mystery Collection 01.mkv
decision: leave untouched
reason: no unique provider title and coordinate evidence
```

After the unresolved file is explicitly held, the reviewed plan can become
apply-ready. The duplicate and held source stay in place even though the
duplicate video retains the winning destination in the audit record.

## Check-only apply

```text
check_only=true
groups_total=2
groups_completed=0
members_moved=0
members_recovered=0
preflight_ready=true
```

That is the complete safety boundary: people can inspect the plan, review
ambiguous evidence, and run check-only validation without changing their media.
See [the apply safety contract](apply-safety-contract.md) for the final gated
mutation path.
