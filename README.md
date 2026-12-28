# UniFi Protect Remote

A small service that copies UniFi Protect recordings to another machine in near real time. When the console is
broken, stolen, hacked or burnt, its footage is still there.

![The web interface: choosing a period on the timeline, watching a recording, switching between consoles, the storage in
the status, and the settings of a console](docs/animation.webp)

> [!NOTE]
> This is an independent open-source project. It is not affiliated with, endorsed by or supported by Ubiquiti Inc.
> UniFi and UniFi Protect are trademarks of Ubiquiti Inc.

- **Near real time.** The console reports a finished event, and the clip is downloaded seconds later.
- **Gentle on the console.** Few parallel downloads, a bandwidth limit and pauses. No polling storms, no endless
  retries.
- **Several consoles**, each with its own cameras, events, retention and alert recipients. Events can differ per camera.
- **Alerts by e-mail** when the connection is lost, no new recordings arrive, a camera
  does not deliver or the storage fails.
- **Web interface** in English and German to set everything up, find recordings on a timeline, watch them and download
  them, one by one or as a ZIP file.
- **Small.** Two Python dependencies, about 50 MB of memory, no database server, no ffmpeg, no rclone.

> [!IMPORTANT]
> This project uses the same private API as the Protect web application, because the official API cannot export
> recordings ([details](docs/evaluation.md)). A Protect update can break it. The e-mail alerts tell you if that happens.

## Installation

### Docker

```bash
git clone https://github.com/piti01/unifi-protect-remote.git && cd unifi-protect-remote
mkdir -p config backup && sudo chown 1000:1000 config backup
docker compose up -d
```

Open `http://localhost:8080` on this computer. The setup assistant does the rest. There is no login yet, so other
computers cannot connect at first. From another one, use `ssh -L 8080:localhost:8080 <server>`, a reverse proxy with a
login, or change `ports` in `compose.yaml` if everyone in your network may use it. Set your time zone in
`compose.yaml`; it is used in file names. To store recordings on a NAS, mount the share on the host and replace
`./backup` with its path. Keep `config` on a local disk, because it contains an SQLite file.

`compose.yaml` names the image of one release, for amd64 and arm64. To update, run
`git pull && docker compose pull && docker compose up -d`.

### Without Docker

Python 3.11 or newer is required.

```bash
sudo useradd --system protect-remote
sudo python3 -m venv /opt/protect-remote
sudo /opt/protect-remote/bin/pip install .
sudo install -d -o protect-remote /backup
sudo cp deploy/protect-remote.service /etc/systemd/system/
sudo systemctl enable --now protect-remote
```

If you store recordings elsewhere, change `ReadWritePaths` in the service file, too.

## Preparing the console

1. In UniFi OS, create an admin with **local access only**. Accounts with two-factor login do not work.
2. Give it access to Protect and all cameras that should be backed up. It must be allowed to view and download
   recordings. If downloads fail with "Permission denied", the role is too narrow; *Full Management* of Protect works.
3. Reach the console from the server through a **VPN**, such as WireGuard. Do not expose the console to the internet.

The first connection remembers the console's certificate. If it changes later, the service refuses to send the
password until you confirm the new certificate under *Settings → Address and login → Test connection*, then *Save*. If your
console changes its certificate often, set *Certificate check* to *Skip* (`tls: skip`), preferably only within a VPN.

## Configuration

Everything is in one file, `config.yaml`. Without it, the setup assistant starts. You can edit the file by hand and
restart the service, or use the web interface. [config.example.yaml](config.example.yaml) explains every setting.

| Setting | Meaning |
| --- | --- |
| `favorite` | ID of the console that the web interface shows first. The first console is the favorite until you click the star of another one in the settings. |
| `storage` | Folder for recordings. Inside a console, it sets a separate folder for this console; empty means the one for all. Recordings that already exist stay in their old folder and remain available. |
| `min_free_gb` | The backup stops when less than this is free in the storage folder, 1 GB by default. |
| `hosts` | Names under which a reverse proxy publishes the web interface. Addresses and names that exist only in a local network, such as `nas` or `nas.local`, always work. Others are refused, so that no foreign website can pose as this server. |
| `cameras.mode: exclude` | Default. Everything except the listed cameras. New cameras are backed up automatically. |
| `cameras.mode: include` | Only the listed cameras. New ones have to be added by hand. |
| `events` | Which detections to back up. `access` is a fingerprint or card at a doorbell. Smart detections of a type that this version does not know are backed up as well. |
| `events: continuous` | Full footage of cameras that record *always*. Off by default: it needs a lot of space and keeps the console busy. |
| `camera_events` | Other events for single cameras, by camera ID. All others use `events`. |
| `skip_motion` | Off by default. Protect often lists the same moment twice, as motion and as a person, vehicle or other smart detection. With `true`, the motion is not saved if such a detection starts on the same camera at most `skip_motion_seconds` (3) before or after it. Only detections that are backed up themselves count, doorbell rings, fingerprints and cards do not. If the motion lasts longer than the detection, the rest of it is not saved. |
| `parallel_downloads` | Downloads at the same time, 2 by default. Set 1 for a console at its limit. |
| `max_mbit` | Bandwidth limit for all downloads of a console together, 100 Mbit/s by default. 0 is unlimited. |
| `language` | Language of e-mails, `en` or `de`. The web interface follows the browser and can be switched at the top. |
| `backfill_days` | How far back existing recordings are fetched at the first contact. 0 fetches only new ones. After an outage, everything that was missed is fetched. |
| `retention_days` | How long recordings are kept, counted back from the **newest recording**. |
| `max_gb` | Space for the recordings of a console. If it needs more, the oldest ones are deleted. 0, the default, is unlimited. |

Retention is counted from the newest recording on purpose. If the console is gone, nothing new arrives, and so
nothing expires. If the storage is full, recordings that wait for space count as well, so that old ones still make room.
Recordings that are deleted on the console are never deleted here.

When you remove a console or stop backing up a camera, the web interface asks whether to keep or delete the recordings.
Kept ones of a removed console no longer expire. Recordings that you delete here stay deleted: they are not fetched from
the console again, unless you remove the console and add it anew.

## Alerts

| Alert | When |
| --- | --- |
| Connection lost | The console has not answered for `offline_minutes`. |
| No new recordings | The newest recording is older than `no_video_hours`. Raise this for quiet places. |
| Recordings not fetched | The console did not deliver recordings, even after 8 attempts. Shown for a day. |
| Storage almost full | Only `low_space_percent` of the storage of this console is free, 10 by default. The backup continues, and the storage bar in the status changes color. |
| Storage problem | The share is not mounted, the disk is full or does not respond. |

Each console has its own recipients, and `send` chooses its e-mails; all are on by default. The status and `/healthz`
show problems even if their e-mail is switched off.

You get one mail per problem, a reminder once a day and a mail when it is resolved. A dead server cannot send mail,
so let a monitoring service check `http://<server>:8080/healthz`: it answers `{"ok": true}` when all is well.

## When disaster strikes

Open the web interface, choose the console, drag over the timeline to pick the period, and download what you need.
If only the disk is left, the files speak for themselves and play in any player:

```
/backup/home/front-door/2026-12-24/20261224T140322+0100_35s_person-vehicle_<camera id>_<event id>.mp4
        console camera  day        start and UTC offset duration events
```

If the server itself was lost, install the service again and choose the same storage folder in the setup assistant.
The index is rebuilt from the file names. Give the console the same name as before, so its recordings stay together.
Back up `config.yaml` separately; it contains passwords.

Recordings cannot be imported back into Protect. This is an archive, not an image of the console.

## Good to know

- **No login yet.** Anyone who can reach the port can watch recordings and change settings. Bind it to localhost and
  put a reverse proxy with authentication in front, or keep it in a VPN. See [SECURITY.md](SECURITY.md).
- **Storage marker.** The file `.protect-remote` in the storage folder proves that a share is mounted. If it is
  missing, nothing is written, so a lost mount never fills the system disk.
- **One folder per console.** With Docker, every folder has to be mounted in `compose.yaml`, for example
  `- /mnt/office:/office`; with systemd, add it to `ReadWritePaths`. Consoles that share a disk also share its free space.
- **H.265.** Cameras set to *Enhanced* encoding record H.265, which some browsers cannot play. Downloads still work.
- **Clips that are too short.** If the console delivers less than the whole event, the part is saved and fetched once more
  if the event is recent. The list then shows, for example, "0:12 of 0:30".
- **Clips that fail** are tried 8 times over about two hours. After that, *Status → Try again* repeats them.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the [MIT License](LICENSE). Not affiliated with
Ubiquiti Inc.
