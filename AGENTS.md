# Guide for coding agents

UniFi Protect Remote copies recordings from UniFi Protect consoles to local storage, as a basis for disaster recovery.
Python 3.11+, aiohttp, PyYAML, SQLite. The web interface is plain JavaScript without a build step.

## Commands

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python .claude/skills/release/release.py check   # lint, format and tests, as in CI
.venv/bin/pytest tests/test_backup.py -k truncated         # a single test
.venv/bin/python tests/fake_protect.py                     # a console to try things with
```

To make a release, use the `release` skill in `.claude/skills/release`. Never set a version or tag by hand.

## Structure

| File | Responsibility |
| --- | --- |
| `config.py` | Settings as dataclasses; load, validate, save |
| `protect.py` | The only file that knows the private UniFi API |
| `store.py` | Files, SQLite index, retention |
| `backup.py` | One worker per console: find events, download them |
| `alerts.py` | Detect problems, send mail |
| `service.py` | Starts and restarts workers, housekeeping |
| `web.py`, `auth.py`, `static/` | JSON API, the hook for a future login, interface |

An event travels like this: a live update wakes `_sync_loop`, `sync()` reads the event list and queues clips in SQLite,
`_download_loop` fetches them newest first.

## Rules that must survive every change

1. **Protect the console.** Consoles often run at their limit. One download at a time, a pause in between, growing
   delays after errors, and no request while our own storage is unavailable.
2. **Never lose footage silently.** Live updates are hints only; `sync()` must find everything without them. `synced`
   moves forward only after a complete check. Unknown detection types are kept.
3. **A file with its final name is complete.** Write to `.part`, check, fsync, rename.
4. **Never delete because the console is silent.** Retention counts from the newest recording. Deletions on the
   console are not mirrored.
5. **An unmounted share is an error, not an empty folder.** Only `open_storage()` creates the marker file.
6. **File names are a public format.** The index is rebuilt from them, so `clip_path()` and `NAME` must agree, and old
   names must stay readable.
7. **Passwords never leave through the API**, nor go to an address other than the one they were entered for.
8. **In `static/app.js`, build nodes with `h()`.** No `innerHTML`: camera names come from outside.
9. **No blocking calls in the event loop** for storage, which may be a hanging network share. Use `asyncio.to_thread`.
   The SQLite index is on a local disk and is the exception.

## Style

- Keep it small. Prefer the standard library, and delete code rather than adding options.
- Comments explain why, not what. Documentation and interface text are in plain English.
- Every fixed bug gets a test. Tests talk to `FakeProtect` instead of mocking the client. Extend it when a real console
  behaves differently.
- The private API is undocumented. When unsure, look at [uiprotect](https://github.com/uilibs/uiprotect), and say what
  has not been tried on a real console.
