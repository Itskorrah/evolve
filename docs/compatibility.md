# Host compatibility

The skills are Markdown. The engine needs Python 3.10+ and Git. To implement changes, a
host needs file and terminal access. Browsers, subagents and GitHub access are used
when the host has them.

| Host | Installation | Invocation |
| --- | --- | --- |
| Claude Code | Plugin, or `--host claude` into `.claude/skills/` | `/evolve:evolve` as a plugin, otherwise `/evolve` |
| Codex | `--host codex` into `.agents/skills/` | `$evolve` |
| Agent Skills hosts | `--host agents` into `.agents/skills/` | The host's own skill loader |
| Anything else | `--host portable --target /path/to/skills` | Ask the agent to follow the installed `SKILL.md` |

These are installation targets, not certified behaviour. [Product status](../PRODUCT_STATUS.md)
records what has actually been exercised. References:
[OpenAI skills](https://developers.openai.com/api/docs/guides/tools-skills),
[Claude Code skills](https://code.claude.com/docs/en/skills),
[OpenCode skills](https://opencode.ai/docs/skills/).

Python may be `python3`, `python` or `py -3`. Quote paths. On Windows use PowerShell
variables or explicit paths.

## Installation behaviour

Selecting a specialist also installs the coordinator, which holds the shared tools.
The installer does not change models, permissions, hooks or host settings. Reload skills
if the host does not list new files.

`.evolve-install.json` records the checksums of owned files. Updates and removal refuse
edited files, unmanaged collisions, unsafe paths, symlinks and Windows reparse points.
Files you add, including empty folders, stay. Each file is replaced atomically, but a
whole update is not a transaction; after an interruption, preserve the folder and
reinstall. `.evolve-install.lock` serialises installers. After a crash, confirm that no
installer is running before you remove it.

`verify` separates `integrity` (managed files are unedited) from `outdated` (this
checkout differs). It does not test whether a host loads the skill.

## Upgrading from before 1.0

Install over the old version. An existing `.evolve/state.json` upgrades on its next write
and leaves a backup at `.evolve/state.v1.json`. `inventory.py` is gone; use `map --files`.
Tasks that were already active have no captured "before", so requeue and start them again
to use `prove`.
