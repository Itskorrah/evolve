# Product status

**Version 1.0.0, 30 December 2026.** What exists, and how each part has been checked.

| Capability | Automated tests | Exercised for real |
| --- | --- | --- |
| Ledger, freshness, gates, recheck, recovery | Yes | Synthetic Python project from the command line |
| `prove` and `probe` | Python, with TypeScript-style mutation unit tests | Python `unittest` and Node's test runner |
| `map`, `impact`, `scout` | Each supported language family | Click, Express and Django checkouts, read-only |
| Memory, brief, context, handoff | Yes | Synthetic project |
| Lanes | Yes, including conflicts and shared tests | Not yet by live agents |
| `loop` | Scripted stand-in agents | **Not run with a real agent** |
| Installer | Yes, including edits and unsafe paths | Temporary projects |
| Claude Code plugin | Manifest check | Installed with Claude Code 2.1.358; all six skills listed |
| Skills CLI | None | Discovery listed all six skills |

The test suite has been run on Linux with Python 3.10 and 3.13.

## Not established

- The 1.0 suite has not yet run on macOS or Windows. The CI matrix covers both; read its
  result before relying on them.
- No live agent session has been evaluated with version 1.0. An early version was tried
  once, on one small Python application. There is no measured claim that Evolve
  improves an agent's results.
- Invocation inside Codex, Cursor, OpenCode and other hosts is documented from their
  published formats, not tested here.
- Dependency edges for Go, Rust, Java, C/C++, Ruby and PHP rest on synthetic fixtures.

## Next

1. Compare matched agent sessions with and without Evolve on the
   [evaluation scenarios](tests/evaluations/README.md).
2. Run `loop` with real agents and tune its prompt from what goes wrong.
3. Check lead precision on more repositories, especially outside Python and JavaScript.
