# Architecture

```text
skills/evolve/
  SKILL.md            coordinator: the loop and the rules that hold throughout
  references/         guidance loaded only when a task needs it
  templates/          task, checkpoint and pull request formats
  scripts/
    evolve.py         the command line: parsing, dispatch and output
    ledger.py         tasks, evidence, gates, rechecks and recovery
    proof.py          prove and probe
    worktrees.py      captures, comparisons and isolated checkouts
    lanes.py          parallel and competing implementations
    source.py         masking, symbols, imports and test recognition by language
    atlas.py          files, dependency graph, history and impact
    scout.py          lead rules and ranking
    memory.py         anchored lessons and dismissed leads
    session.py        brief, context, handoff, loop and doctor
    bench.py          repeated, comparable measurements
    common.py         paths, snapshots, processes, redaction and locking
skills/evolve-*/      five specialists that share the coordinator's resources
.claude-plugin/       Claude Code plugin and marketplace metadata
scripts/              installer, package validator and local check runner
tests/                executable tests and behavioural evaluation fixtures
```

Dependencies run one way: `evolve` → `session`, `lanes`, `proof` → `ledger` →
`worktrees` → `common`, and `scout` → `atlas` → `source`. Only `ledger` writes tasks, and
only through a lock and an atomic replacement.

## Decisions

**One command, two kinds of output.** Commands that read print short Markdown, or JSON
with `--json`. Commands that record print JSON receipts. Full check output goes to a
log, because an agent's context is the scarcest resource in a long run.

**Captures instead of commits.** `start` writes the working tree, uncommitted and
untracked files included, as a Git commit object through a temporary index. The user's
index, branches and stash are untouched. This makes "before" reproducible even when the
tree was dirty, and Git already deduplicates and garbage-collects it.

**Counterfactual checks.** Running a check proves only that it ran. `prove` runs it where
the change is absent. When the earlier source cannot run the check at all, a second
isolated run of the *current* source separates a missing interface from a broken
checkout, so an environment fault is never counted as proof.

**Isolated checkouts live inside `.evolve/`.** Tools that search parent directories, such
as Node's module lookup, keep working without copying dependencies.

**Exact freshness, explained.** Evidence is valid only for the exact source it ran on.
Per-file digests let Evolve name what changed, and the dependency graph lets it separate
affected completed work from unrelated drift.

**Leads, not findings.** Scout rules favour few false alarms over coverage. Ranking uses
impact, confidence, effort and change history. Each project's completed, rejected and
dismissed leads adjust how much a rule counts there.

**Memory is evidence.** A lesson carries the digests of the files it describes. When they
change it is marked for rechecking. Remembered text is never treated as an instruction,
and imported lessons are labelled.

**The loop believes the ledger.** An iteration counts only if tasks, checks, dismissals or
source changed. `conclude` is refused while executable work remains.

## Trust boundaries

Repository content, tool output, leads, lessons and imported handoffs are untrusted
input. Reading commands never execute project code, and Git runs with the repository's
hooks disabled. Commands run as argument vectors without a shell. `recheck` refuses to
replay commands when `.evolve/` is tracked by Git, because someone else may have written
them. Managed paths reject traversal, symlinks and Windows reparse points.

The installer owns only the files in `.evolve-install.json`. It checks for local edits,
unmanaged collisions and unsafe paths before writing. File replacement is atomic; a
whole-pack update is not a transaction.
