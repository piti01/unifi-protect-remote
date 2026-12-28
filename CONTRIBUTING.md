# Contributing

Bug reports and pull requests are welcome. The goal is a small and dependable tool, so the best change is often one
that removes something. Please open an issue before starting on a larger feature.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest
```

You don't need a console. This starts a fake one with sample events, which reports a new event every 20 seconds:

```bash
.venv/bin/python tests/fake_protect.py --video some.mp4
.venv/bin/protect-remote -c /tmp/demo/config.yaml
```

Then set up `127.0.0.1`, port `7443`, user `backup`, password `secret`.

## Pull requests

- Add a test that fails without your change.
- Describe user-visible changes under `## Unreleased` in [CHANGELOG.md](CHANGELOG.md).
- Changes to the web interface or alerts must follow the [interface guidelines](docs/interface.md). They are mandatory
  for people and AI assistants alike, and checked in CI and in review. Add a screenshot, and render the
  [animation in the README](docs/animation.md) again if it shows what you changed.
- Say which Protect version and console you tested with if you touched `protect.py`.
- New dependencies need a very good reason. To see whether the existing ones and the Protect API are current, run
  `.venv/bin/python .claude/skills/dependencies/dependencies.py check`.

[AGENTS.md](AGENTS.md) explains the structure and the rules the code relies on. It is worth reading for humans, too.

## Releases

Versions are `YYYY-MM`, followed by a letter for further releases in the same month: `2026-12`, `2026-12a`,
`2026-12b`. Maintainers use the skill in [.claude/skills/release](.claude/skills/release/SKILL.md), which works
without an AI assistant as well: `.venv/bin/python .claude/skills/release/release.py build`.
