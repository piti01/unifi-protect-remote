---
name: release
description: Test, version, build and publish a release of UniFi Protect Remote. Use when asked to make, cut, build, prepare or publish a release or a new version, or to check whether the project is ready for one.
---

# Release

Versions are `YYYY-MM` of the current month. Further releases in the same month add a letter: `2026-12`,
`2026-12a`, `2026-12b`. The script derives the version from the git tags. Never choose one by hand.

Everything runs through `release.py` in this folder. Use the project's virtual environment:

```bash
python3 -m venv .venv && .venv/bin/pip install -q -e '.[dev]'   # only if .venv is missing
```

## Steps

1. **Fetch tags** if there is a remote: `git fetch --tags`.
2. **Dependencies.** Run the check of the `dependencies` skill. Tell the user about findings before you go on.
3. **Changelog.** Compare `git log <last tag>..HEAD` with `## Unreleased` in `CHANGELOG.md`. Add what users will
   notice, in plain English, and commit it. The release fails if that section is empty.
   If `protect_remote/static` changed visibly since `docs/animation.webp` was last rendered, render it again, see
   `docs/animation.md`.
4. **Build.** `.venv/bin/python .claude/skills/release/release.py build`
   - refuses a dirty working tree or a branch other than `main`
   - runs lint, format check and all tests
   - writes the version, builds the wheel into `dist/`, installs it into a fresh environment, starts it and
     checks that it answers
   - only then commits `Release <version>` and creates the tag. After a failure, the files are restored.
5. **Report** the version, the test result and the changelog section.
6. **Publish only after the user agreed**, because it is public and cannot be taken back cleanly:
   `git push --atomic origin main <version>`. The tag starts `.github/workflows/release.yml`, which tests again,
   pushes the image for amd64 and arm64 to ghcr.io and creates the GitHub release.

## Rules

- A failing check stops the release. Fix the cause; do not skip tests or edit the script to get past it.
- Never move or delete a published tag. Fix forward with the next letter.
- `release.py check` only tests, `release.py next` only prints the next version. Both change nothing.
