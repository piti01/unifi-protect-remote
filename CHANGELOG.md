# Changelog

## Unreleased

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
