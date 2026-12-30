# Testing

```sh
python3 scripts/check.py
```

This runs the package validator, then each test file in its own process. It fails if a
file runs no tests. It covers only the current interpreter and platform. The same steps
run separately:

```sh
python3 scripts/validate.py
python3 -m unittest discover -s tests -v
```

The validator checks skill metadata, links, JSON, Python syntax, matching versions, and
every `evolve` command and option in the documentation against the real parser.

The tests build temporary Git repositories. They cover evidence freshness and ordering,
proof verdicts, isolation faults mistaken for proof, mutation probes, dependency edges
for each supported language family, lead precision, learned ranking, memory, lanes and
merge conflicts, loops with scripted agents, crash recovery, state upgrades, handoffs,
benchmarks and the installer. They call no model and use no network.

GitHub Actions runs both steps on Linux, macOS and Windows with Python 3.10 to 3.13.
Read the actual run before relying on it. Symlink tests skip where links are unavailable.

## Behavioural evaluation

Whether an agent makes good decisions with Evolve is a separate question. Use the
[evaluation scenarios](../tests/evaluations/README.md) after substantial changes to the
skills: give a fresh agent the installed pack, a realistic request and a generated
project, without the expected answer. Record host, model, revision, outcome and limits.
Nothing here runs a paid model for you, and one good session is not general evidence.
