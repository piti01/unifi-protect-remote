# Changelog

## Unreleased

## 2026-12j

- Fingerprints and cards at a doorbell are backed up, as the event `access`. It is switched on if all events were
  backed up before, otherwise choose it in the settings.
- Recordings that are shorter than their event are noticed: recent ones are fetched once more, and the list shows how much
  is there.
- Older versions of Protect no longer lose line crossings because they do not know newer events.

## 2026-12i

- The player is as wide as the video, without black bars at its sides.

## 2026-12h

**Before you update**

- `compose.yaml` publishes the port only on this computer (`127.0.0.1`), because there is no login yet. Change `ports`
  if others in your network should connect. It also names an exact version now instead of `latest`.
- Behind a reverse proxy that passes on its own host name, add this name to `hosts` in `config.yaml`. Unknown names are
  refused, so that foreign websites cannot pose as this server.

**Recordings**

- Fixed: with `backfill_days: 0`, nothing was ever saved. It now means "only new ones".
- Fixed: after an outage longer than `backfill_days`, older recordings were missing without a notice.
- Fixed: once the storage was full, nothing expired any more, and the backup never continued by itself.
- New alert when the console does not deliver recordings even after several attempts. It is on by default.
- New limits: `max_gb` for the recordings of a console, and `min_free_gb` for the space that always stays free.
- "Try again" starts at once, also after failed downloads.

**Security**

- The certificate of a console is always checked, also if `fingerprint` is empty in a file written by hand.
- A stored password must be entered again before it is used without a certificate check or encryption.
- Symbolic links in the storage are not followed. All input is checked, also the answers of a console.
- A folder that was used before is not marked as mounted again when you switch back to it.
- E-mail passwords with umlauts work, and every failed e-mail is shown in the status.
- A web port that cannot work is refused. The health check of the container uses the configured port.

**Web interface**

- ZIP files are streamed again, without a temporary file and without a limit. Several recordings are still read at once.
  `zip_max_gb` is gone.
- Lists show up to 1000 recordings per page instead of all. The status is updated every 5 seconds.
- Large archives no longer slow down the status.
- Clearer buttons when you are asked whether to keep or delete recordings.

## 2026-12g

- ZIP files are made on the server first and then downloaded at full speed. Several recordings are read at once, which is
  much faster if they are on a network share. Making and downloading can both be cancelled.
- The temporary ZIP file has no name on the disk, so that not even a crash leaves it behind. It is deleted after the
  download, when cancelled, or after ten minutes without a download.
- The largest ZIP file can be set (`zip_max_gb`), 1 GB by default.
- The play button of a recording is now next to the download button. Lists always start with 50 recordings per page.

## 2026-12f

- Recordings are shown in pages of 25, 50, 100 or all at once.
- Select single recordings or a whole page, and download them as a ZIP file or delete them. A ring shows how far the ZIP
  file is. This replaces “Download all”.
- When you remove a console or stop backing up a camera, you are asked whether to keep or delete its recordings.
- Recordings that you delete here are not fetched from the console again.
- The settings of a console have the same compact tabs on every screen.

## 2026-12e

- Each console can have its own folder for recordings (`storage` of the console). Existing recordings stay where they are.
- The status shows the storage of each console, and a chart of what takes up the space, by camera or by event.
- Alerts about full or missing storage are checked for each console separately. A slow share no longer delays others.
- Clearer player and settings on phones.
- The status no longer jumps while a console connects, looks for recordings or downloads.
- Fixed: after choosing another storage folder, older recordings could no longer be played.

## 2026-12d

- Optional for each console: a motion is not saved if a smart detection on the same camera starts at most 3 seconds
  before or after it, so that the same moment is not stored twice (`skip_motion`, `skip_motion_seconds`).
- The recordings page has clear buttons to switch between consoles, with the number of recordings of each one.
- One console is the favorite and is shown first (`favorite`). Choose it with the star in the settings.
- Requires aiohttp 3.14.4 or newer, because older versions have known vulnerabilities.

## 2026-12c

- The tabs of a console are centered, and the switch for new cameras stands out above the list of cameras.

## 2026-12b

- E-mail alerts can be switched on and off one by one for each console (`alerts.send`). All are on by default.
- New alert when storage space runs low, by default when only 10% is free (`alerts.low_space_percent`). The storage bar
  in the status changes color at the same limit. `/healthz` reports it as a problem, too.
- The settings of a console are divided into tabs, with clearer names and evenly aligned fields.
- Fixed: "No new recordings" was reported as resolved when the connection to the console was lost.

## 2026-12a

- The web interface and e-mails are available in English and German. The interface follows the browser and can be
  switched at the top.
- Recordings are shown per console, with a timeline that shows when something was recorded. Drag over it to choose a period.
- A new or changed connection is checked before it is saved, and a new console starts right away. The status tells
  connecting, looking for recordings, connected and not connected apart, and has a button to reconnect at once.
- Events can be chosen per camera, with a default for the console (`camera_events`).
- Several recordings are downloaded at the same time, 2 per console by default (`parallel_downloads`).
- The bandwidth limit is 100 Mbit/s by default. Existing configurations keep their saved value, which was unlimited.
- Fixed: removing a console only took effect after saving the settings. It now stops at once, also during downloads.
  Archives stay visible after the last console was removed.
- Folder names write German umlauts out: a new console or camera "Büro" is stored as `buero` instead of `b-ro`.
- Clearer look of all pages, and a note that this project is not affiliated with Ubiquiti.

## 2026-12

- First version: near real-time backup of events and, optionally, continuous footage from several UniFi Protect
  consoles, a web interface with setup assistant, player and ZIP download, retention, and e-mail alerts.
- The console's certificate is remembered at first contact. The check can also require a public authority or be skipped.
- Docker image for amd64 and arm64.
- Known limitation: tested against a simulated console only, not yet against a real one. Please report differences.
