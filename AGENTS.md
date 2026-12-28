# Guide for coding agents

UniFi Protect Remote copies recordings from UniFi Protect consoles to local storage, as a basis for disaster recovery.
Python 3.11+, aiohttp, PyYAML, SQLite. The web interface is plain JavaScript without a build step.

## Commands

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python .claude/skills/release/release.py check   # lint, format and tests, as in CI
.venv/bin/pytest tests/test_backup.py -k truncated         # a single test
.venv/bin/python tests/fake_protect.py                     # a console to try things with
.venv/bin/python docs/animation.py                         # render the animation in the README
```

To make a release, use the `release` skill in `.claude/skills/release`. Never set a version or tag by hand.

To check or update dependencies, use the `dependencies` skill in `.claude/skills/dependencies`. It also covers the most
fragile one, the private UniFi Protect API: it shows what changed in uiprotect since our last review. Use it before a
release and whenever a Protect update breaks something.

## Structure

| File | Responsibility |
| --- | --- |
| `config.py` | Settings as dataclasses; load, validate, save |
| `protect.py` | The only file that knows the private UniFi API |
| `store.py` | Files, SQLite index, retention |
| `backup.py` | One worker per console: find events, download them |
| `alerts.py` | Detect problems, send mail |
| `service.py` | Starts and restarts workers, housekeeping |
| `zips.py` | Temporary ZIP files for downloads |
| `web.py`, `auth.py` | JSON API, the hook for a future login |
| `i18n.py`, `static/de.json` | Translations for server and browser |
| `static/*.js` | Interface: `ui.js` helpers, `app.js` navigation and status, `recordings.js`, `settings.js`, `usage.js` storage chart |

An event travels like this: a live update wakes `_sync_loop`, `sync()` reads the event list and queues clips in SQLite,
`_download_loop`, running `parallel_downloads` times, fetches them newest first.

## Rules that must survive every change

1. **Protect the console.** Consoles often run at their limit. Never more than `parallel_downloads` at
   once, one shared bandwidth limit, a pause in between, growing delays after errors with a single download trying again,
   and no request while our own storage is unavailable.
2. **Never lose footage silently.** Live updates are hints only; `sync()` must find everything without them. `synced`
   moves forward only after a complete check. Unknown detection types are kept.
3. **A file with its final name is complete.** Write to `.part`, check, fsync, rename.
4. **Never delete because the console is silent.** Retention counts from the newest recording. Deletions on the
   console are not mirrored. What a user deletes stays in the index as `deleted`, or `sync()` would fetch it again.
5. **An unmounted share is an error, not an empty folder.** Only `open_storage()` creates the marker file, once for each
   folder. A console can have its own folder, and a clip stays in the folder it was saved to (`root` in the index), so
   always ask `root_of()` or `locate()`.
6. **File names are a public format.** The index is rebuilt from them, so `clip_path()` and `NAME` must agree, and old
   names must stay readable.
7. **Passwords never leave through the API**, nor go to an address other than the one they were entered for.
8. **In `static/`, build nodes with `h()`.** No `innerHTML`: camera names come from outside.
9. **No blocking calls in the event loop** for storage, which may be a hanging network share. Use `asyncio.to_thread`.
   The SQLite index is on a local disk and is the exception.
10. **The interface follows [docs/interface.md](docs/interface.md).** Read it before you touch `static/` or alerts, and
    go through its checklist before you say you are done. It is mandatory, not a suggestion.

11. **The animation in the README shows the current interface.** If something it shows looks or works differently, render it
    again with `.venv/bin/python docs/animation.py` in the same change, and follow [docs/animation.md](docs/animation.md).

12. **No temporary file stays behind.** ZIP files are unnamed files that vanish with the process. Every way out, such as
    done, cancelled, failed or forgotten, must close them, and `tests/test_zips.py` checks each one.

## Style

- Keep it small. Prefer the standard library, and delete code rather than adding options.
- Comments explain why, not what. Documentation and code are in plain English.
- Every text a user can see is translated: English is the key, `t()` in the browser, plain English in Python, and an
  entry in `static/de.json`. `tests/test_i18n.py` finds what is missing.
- Every fixed bug gets a test. Tests talk to `FakeProtect` instead of mocking the client. Extend it when a real console
  behaves differently.
- The private API is undocumented. When unsure, look at [uiprotect](https://github.com/uilibs/uiprotect), and say what
  has not been tried on a real console.
