# Evolve

**Give your coding agent an existing repository. Get back better software, with proof.**

Evolve is a skill pack and a local engine for coding agents. The skills teach an
agent how to improve an application. The engine handles what agents do badly on their
own: knowing where to look, showing that a test really covers a fix, remembering
what earlier sessions learned, and continuing until the work is finished.

It is Python's standard library plus Git. No service, account, API key or dependency.

```text
brief → map → scout → add → start → build → prove → probe → finish → learn → next task
```

## Why it is different

Agents often write a fix, write a test, see green and report success. The test may
pass without the fix. Evolve checks:

```console
$ evolve prove --task E001 --criterion regression -- python3 -m unittest discover -s tests
  "status": "fail",
  "verdict": "vacuous",
  "explanation": "The check also passes without the change, so it does not demonstrate it. …"
```

`prove` runs the check against the source as it was before the task started, carrying
over only the tests. It must fail there and pass now. After the agent writes a test
that covers the bug, the same command reports `"verdict": "proven"`.

`probe` then plants small faults in the changed lines and lists the ones no check
notices:

```text
cart.ts:4: if (i.qty > 0 && i.price >= 0) …  →  if (i.qty > 0 || i.price >= 0) …
```

| Command | What it gives the agent |
| --- | --- |
| `map`, `impact` | Structure, hotspots, dependants, the tests that reach a file, and files that usually change with it |
| `scout` | Ranked leads from code, Git history and documentation; dismissed ones stay dismissed, and rules that mislead are trusted less |
| `prove`, `probe` | Evidence that a check depends on the change, using whatever test command the project has |
| `recheck` | Replays past checks affected by new changes and reopens work that regressed |
| `lane` | Isolated checkouts for parallel work, or competing solutions judged by the same tests |
| `learn`, `recall` | Lessons anchored to files and flagged when those files change |
| `brief`, `context` | A resume point or working set within a token budget |
| `loop` | Fresh agent sessions until the ledger shows that work ended or stopped moving |

Dependency edges cover Python, JavaScript/TypeScript, Go, Rust, Java, Kotlin, Scala,
C/C++, Ruby and PHP. Other languages still get history, documentation and text leads,
and `map` says what is missing.

## Install

**Claude Code**

```sh
claude plugin marketplace add Itskorrah/evolve
claude plugin install evolve@evolve
```

**Codex, Claude Code or another agent, into one project** (Python 3.10+)

```sh
git clone https://github.com/Itskorrah/evolve.git
cd evolve
python3 scripts/install.py install --host codex --project "/path/to/your-app"
```

Use `--host claude` for `.claude/skills`, `--scope global` instead of `--project` for
every project, or `--target "/path/to/skills"` for any other agent.

**Skills CLI:** `npx skills add Itskorrah/evolve`. Include `evolve` itself; the
specialists use its tools.

## Use

Open your application in the agent and ask:

```text
Use $evolve to improve this application. Focus on reliability and usability. Implement
and prove complete improvements, and keep going through the next useful tasks. Keep
changes local.
```

Codex invokes `$evolve`. Claude Code uses `/evolve`, or `/evolve:evolve` when installed as
a plugin. Elsewhere, ask the agent to follow `evolve/SKILL.md`.

You decide how far it goes by saying so: keep changes **local**, **commit** them, open
a **pull request**, or **merge** after required checks pass. Installing Evolve or saving
a mode never grants permission, and deployment is always separate. For findings only,
use `$evolve-audit`. There are [more examples](docs/examples.md) and
[Codex prompts to copy](prompts/codex/setup-and-run.md).

### Keep going unattended

```sh
python3 "$EVOLVE_ROOT/scripts/evolve.py" loop --max-iterations 8 -- \
  claude -p --permission-mode acceptEdits --allowedTools "Bash(python3:*)"
```

`EVOLVE_ROOT` is the installed `evolve` skill folder. Each iteration is a new process
with a fresh context and the current brief. The loop ends when the agent concludes with
no open work, or after two iterations in which the ledger and source did not change,
whatever the agent claims. You supply the agent command, so you choose its permissions
and pay for its usage. Create `.evolve/stop` to end it early.

## The six skills

| Skill | Purpose |
| --- | --- |
| **evolve** | Runs the improvement loop, priorities, shared state and integration |
| **evolve-audit** | Investigates and verifies findings without changing the application |
| **evolve-build** | Completes a selected improvement through its real execution path |
| **evolve-design** | Improves actual product flows and interfaces |
| **evolve-verify** | Challenges a change independently against its criteria |
| **evolve-ship** | Delivers verified changes within your GitHub authorisation |

## What it stores and runs

- Working records stay in `.evolve/` in your repository, which ignores itself. "Before"
  states are private Git objects under `refs/evolve/`, which normal pushes do not send.
  To delete them, remove `.evolve/` and run
  `git for-each-ref --format="delete %(refname)" refs/evolve | git update-ref --stdin`.
- Reading commands never execute project code. Only `run`, `prove`, `probe`, `recheck`,
  `lane compare`, `bench` and `loop` execute anything, and only commands you or your
  agent supplied.
- Logs are redacted on a best-effort basis. Read anything before you share it.
- `export` writes a handoff for another machine without logs, commands or permission.

## Limits

Proof shows that a check depends on a change. It does not show that the requirement
was right, that a workflow is pleasant or that no other defect exists. Leads are
heuristics and need confirmation. Dependency edges outside Python come from patterns
and can miss dynamic loading. Evolve cannot extend your agent's limits, and results
depend on the model using it.

[Tool guide](docs/tools.md) · [Architecture](docs/architecture.md) ·
[Host compatibility](docs/compatibility.md) · [Testing](docs/testing.md) ·
[Product status](PRODUCT_STATUS.md) · [Changelog](CHANGELOG.md)

## Update and remove

Pull the checkout and repeat the install command to update. The installer refuses to
overwrite edited or unmanaged files.

```sh
python3 scripts/install.py verify --host codex --project "/path/to/your-app"
python3 scripts/install.py uninstall --host codex --project "/path/to/your-app"
```

## Contribute

```sh
python3 scripts/check.py
```

This validates the package, checks every documented command against the real one and
runs the tests. See [CONTRIBUTING.md](CONTRIBUTING.md).

[MIT](LICENSE). Built and maintained by [Itskorrah](https://github.com/Itskorrah).
Applications improved with Evolve keep their own licences and attribution.
