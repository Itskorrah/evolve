# Tool guide

Set `EVOLVE_ROOT` to the installed `evolve` skill folder, for example
`/path/to/app/.agents/skills/evolve`. Below, `evolve` stands for:

```sh
python3 "$EVOLVE_ROOT/scripts/evolve.py"
```

Commands work from any directory in the repository, or with `--project /path/to/app`
before the command. Exit codes: **0** success, **1** a check, gate or threshold failed,
**2** invalid input or a missing precondition. Errors are JSON on standard error.
`evolve <command> --help` lists every option.

## Understand

| Command | Purpose |
| --- | --- |
| `evolve map` | Languages, instructions, candidate checks, areas and hotspots. `--files` lists included and excluded files. |
| `evolve impact src/save.py` | Dependants, tests that reach the file, companions from history and documents that mention it. Defaults to uncommitted changes; `--task E001` uses the task's changes. |
| `evolve scout --limit 10` | Ranked leads. Filter with `--category` or `--rule`. |
| `evolve dismiss --lead L1a2b3 --reason "intentional"` | Hides a lead permanently and lowers its rule's rank here. |
| `evolve context --task E001` | The task's working set. `--review` prints an independent reviewer's packet with the diff. |
| `evolve brief --budget 1200` | Progress, gaps, affected work, lessons and the next step. |

A hotspot's heat combines commits, branching and the share of commits that read as fixes
over 24 months. It ranks attention, not quality. A shallow clone understates it.

Scout looks for swallowed errors, shared mutable defaults, unsafe calls, missing
timeouts, stubs, focused and disabled tests, broken links and commands in documentation,
untested hotspots, repeatedly fixed files, tangled functions, import cycles, hidden
coupling, copied blocks and unused modules.

## Tasks

```sh
evolve init --goal "Improve reliability"
evolve add --lead L1a2b3 --criterion regression --require-proof
evolve add --title "Repair save cancellation" --evidence "Observed lost edits" --category correctness --criterion regression --file src/save.py
evolve start --task E001
evolve gate --task E001
evolve finish --task E001 --summary "Cancelling a save keeps edits"
evolve move --task E002 --status blocked --reason "Needs a test account"
evolve delivery --task E001 --status merged --ref "https://example.invalid/pull/1"
evolve status
evolve next
evolve conclude --reason "Remaining leads are intentional"
```

`add` accepts `--impact`, `--effort` and `--risk` from 1 to 5, `--confidence`, and repeated
`--criterion`, `--file` and `--depends-on`. `next` orders eligible tasks by
impact × confidence / effort. `delivery` and `init --delivery` record facts; they perform
no Git action and grant no permission.

## Evidence

```sh
evolve run --task E001 --criterion regression --timeout 120 -- python3 -m unittest
evolve prove --task E001 --criterion regression --link .venv -- .venv/bin/pytest tests/test_save.py
evolve probe --task E001 --max 12 --budget 90 -- python3 -m unittest
evolve observe --task E001 --criterion review --artifact .evolve/review.md --detail "Checked recovery" --outcome pass
evolve recheck
evolve reconcile
```

Commands are argument vectors; there is no shell. One execution is limited to an hour and
512 KiB of captured output.

`prove` verdicts:

| Verdict | Counts | Meaning |
| --- | --- | --- |
| proven | yes | Fails on the earlier source, passes now |
| structural | yes | The earlier source could not load or compile the check |
| vacuous | no | Passes on the earlier source too |
| inconclusive | no | Timed out, or cannot run in an isolated checkout |
| failing | no | Does not pass on the current source |

`structural` is recognised from common error messages, so an unusual toolchain may be
reported as `proven`; read `base_output_tail`. A Python project installed in editable mode
could load the original source from the isolated checkout. Evolve puts the checkout
first on `PYTHONPATH` to prevent that.

`probe` changes comparisons, boolean and arithmetic operators, constants and Python
return values in lines the task changed, one at a time, in an isolated checkout and within `--budget` seconds.
Give it the narrowest relevant test command. A fault that breaks compilation counts as noticed. It exits 1 only when `--max-survivors`
is exceeded.

## Memory

```sh
evolve learn --kind pitfall --text "Totals are integers in pence" --file src/totals.py
evolve recall totals rounding
evolve recall --file src/totals.py
evolve forget --id M1a2b3
```

## Lanes

```sh
evolve lane open --task E001 --name batch --approach "Batch the lookups"
evolve lane list
evolve lane compare --task E001 -- npm test
evolve lane take --lane E001-batch
evolve lane close --lane E001-other --reason "Slower"
```

`compare` uses the project's copy of every test, old or new. A lane's edits to those
tests are ignored and listed; tests that only the lane has still run.
`take` merges without committing and writes nothing on conflict.

## Sessions

```sh
evolve loop --max-iterations 8 --patience 2 --timeout 3600 -- your-agent --its-flags
evolve doctor --repair
evolve export --output handoff.json
evolve import --input handoff.json
```

The loop sends its prompt on standard input, or replaces `{prompt}` in an argument. An
iteration may last up to six hours. Exit code 1 means it stopped without progress.

## Benchmarks

```sh
evolve bench run --name cli-load --workload sample-1000 --machine "runner-id" --runtime "actual-version" --mode release --samples 7 --warmups 1 --output .evolve/load-before.json -- your-app load sample-file
evolve bench compare .evolve/load-before.json .evolve/load-after.json --max-regression 5
```

`run` records process wall-clock time, including startup, from a stable source snapshot.
It refuses failed commands and existing output files. For internal latency, memory or
frame time, export samples from a profiler or instrumented workload in this format:

```json
{
  "name": "typing-latency",
  "unit": "ms",
  "direction": "lower",
  "workload": "synthetic-document-1000-paragraphs",
  "environment": {"machine": "runner-id", "runtime": "actual-version", "mode": "release"},
  "samples": [12.1, 12.4, 12.2]
}
```

These numbers show the format; they are not Evolve measurements. Records compare only
when name, unit, direction, workload and environment match. The median change is
descriptive, not a significance test.
