# Changelog

## 1.0.0 — 2026-12-30

Evolve becomes an engine as well as a set of instructions.

### Added

- **Proof.** `prove` runs a check on the source from before the task, where it must fail.
  `probe` plants small faults in changed lines and reports the ones no check notices.
  Tasks can require proof, and finished work records its strength.
- **Repository intelligence.** `map`, `impact` and `scout` build a dependency graph and
  read history to find hotspots, relevant tests, companions and ranked leads.
- **Memory.** `learn` and `recall` keep lessons anchored to files. Dismissed leads stay
  dismissed and lower the rank of rules that mislead in that project.
- **Regression guard.** `recheck` replays affected checks and reopens regressed work.
- **Lanes.** Isolated checkouts for parallel tasks or competing solutions, judged by the
  project's own tests and merged all or nothing.
- **Continuation.** `brief`, `context`, `conclude`, `loop`, `doctor`, `export` and `import`.
- A Claude Code plugin and marketplace manifest.
- Validation of documented commands and options against the real command line.

### Changed

- One command, `evolve.py`, works from any subdirectory.
- Check output goes to `.evolve/logs/`; replies carry only the relevant tail.
- Stale evidence names the files that changed, and `reconcile` separates affected work
  from unrelated drift.
- `.evolve/` ignores itself, so projects need no ignore rule.
- Ledgers from earlier versions upgrade in place and leave a backup.
- The coordinator skill is shorter and routes to the engine.

### Fixed

- Checks no longer inherit standard input, so one that reads it cannot hang a run.

### Removed

- `inventory.py`; use `map --files`.
- Dated decision and validation records, replaced by the architecture guide and product
  status.
