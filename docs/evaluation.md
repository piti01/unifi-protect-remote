# Which API, which library?

Evaluated in December 2026 against the official API specification 7.4.119, uiprotect 25.9.12 and the source code of
unifi-protect-backup.

## The official API is not enough

The [integration API](https://developer.ui.com/protect/v7.4.119/gettingstarted) works with an API key and is documented.
Its OpenAPI file has no endpoint for what a backup needs:

| Needed | Official API 7.4.119 | Private API |
| --- | --- | --- |
| List cameras | yes, `/v1/cameras` | yes |
| Learn about finished events | yes, `/v1/subscribe/events` | yes |
| List past events, e.g. after an outage | **no** | yes, `events` |
| Export recordings | **no**, only snapshots and live RTSPS streams | yes, `video/export` |

Recording the RTSPS streams ourselves would be possible, but it means permanent load and traffic for every camera and
loses everything that happens while the connection is down. So there is no way around the private API, which needs a
local user instead of an API key. Once the official API can list events and export video, `protect.py` should move to it.

## uiprotect is good, but not as a dependency

[uiprotect](https://github.com/uilibs/uiprotect) is actively maintained, reliable and the best reference there is.
It serves Home Assistant and models every device with every setting. We need five calls.

| | uiprotect | aiohttp and PyYAML only |
| --- | --- | --- |
| Installed size, including pip | 82 MB, 22 packages | 22 MB, 11 packages |
| Import | 2.0 s, 72 MB of memory | 0.4 s, 40 MB of memory |
| Releases, mid-July to December 2026 | 100, spanning 11 major versions | rare |

Measured on macOS with Python 3.15. PyAV alone, which brings FFmpeg for talking to cameras, takes 46 MB.

**Decision:** `protect_remote/protect.py` contains our own client of about 300 lines. It follows uiprotect for paths,
parameters and the WebSocket format. The price is that we have to notice changes of the private API ourselves. When
something breaks, compare with uiprotect first.

## Lessons from unifi-protect-backup

[unifi-protect-backup](https://github.com/ep1cman/unifi-protect-backup) covers more targets through rclone. Its issues
shaped this design:

| Problem there | Here |
| --- | --- |
| [#202](https://github.com/ep1cman/unifi-protect-backup/issues/202): with a broken target, it downloaded endlessly and crashed the console | Storage is checked before every download, and failures back off |
| [#248](https://github.com/ep1cman/unifi-protect-backup/issues/248): live updates with times hours ahead stalled downloads | A live update is only a wake-up call. Times always come from the event list, and waiting is capped |
| Clips are held in memory | Clips are streamed to disk, checked and then renamed |
