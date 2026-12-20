# viofosync

![CI](https://github.com/RobXYZ/viofosync/actions/workflows/ci.yml/badge.svg) ![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg) ![Docker](https://img.shields.io/docker/pulls/robxyz/viofosync)

Self-hosted web app for syncing, browsing, and exporting recordings from a Viofo dashcam over Wi-Fi. It should work with most current Viofo cameras. Runs as a single Docker container on a NAS or any always-on host on the same network as the dashcam.

## Features

- **Automatic Wi-Fi sync** - clips copy from the dashcam in your car when it joins your home wi-fi.
- **Download control** - skip clips you don't want, retry failed ones, and prioritise recent footage, all from the download queue.
- **GPS triage** - fetches each clip's GPS trace in seconds without downloading the full recording, so journeys, stops, and place names appear before the footage does — and the download queue can be organised around where you actually drove.
- **Sync filtering** - restrict syncing to locked (event) clips only, skip all parking or auto-skip anything recorded while parked at a named location such as home.
- **Archive browser** - clips grouped by day, played in your browser; hover a clip to scrub a quick preview. Nothing to install on your phone or laptop.
- **Journey maps** - automatic journey detection with each trip shown on a map with stops detected and place names looked up automatically.
- **Clip retention control** - mark any clip read-only to keep it indefinitely (protected from pruning and delete), or delete a clip straight off the camera's SD card once it's safely saved.
- **Video editor** - trim clips, cut between cameras, and add a picture-in-picture inset to any segment, then export a single video.
- **Flexible exports** - original clips, joined front/rear, picture-in-picture, or edited cuts; hardware-accelerated where your system supports it.
- **Storage management** - set a size or age limit and the oldest footage is pruned to fit; optional auto-delete clears the camera's SD card once a clip is safely saved.
- **Camera control** - read and adjust the dashcam's own settings (resolution-adjacent options, parking mode, watermarks, HDR, LEDs, GPS…) from a Camera tab, with destructive actions hard-blocked.
- **Easy browser-based setup** - a first-run wizard, then a settings page.
- **Home Assistant support** - over MQTT, with sync status, alerts, and action buttons.

### Coming Soon

- **Firmware mods** - patch management system. Add new camera features for thermal monitoring and power management. Keep wi-fi on in geofence but stop recording. Pause downlaods while camera is hot or power-off when downloads are complete.

![Timeline video editor](https://raw.githubusercontent.com/RobXYZ/viofosync/main/screenshots/timeline_editor.webp)![Download manager](https://raw.githubusercontent.com/RobXYZ/viofosync/main/screenshots/download_manager.webp)

## Contents

- [Features](#features)
- [Getting started](#getting-started)
  - [Proxmox LXC](#proxmox-lxc)
- [Configuration](#configuration)
- [Home Assistant](#home-assistant-via-mqtt)
- [Camera control](#camera-control)
- [Reference](#reference)
- [About](#about)

## Getting started

### Requirements

> [!NOTE]
> #### Most users will need
> - **Viofo Wi-Fi dashcam** connected to your LAN in station mode
> - **Viofo special firmware** to keep station mode always-on (supplied by Viofo support on request)
> - **Hardwire kit** (Viofo HK4) to keep the camera powered when parked - a dedicated dashcam battery is recommended for extended downloads
> - **Reserved IP** for the dashcam on your router, so it doesn't change
> - **NAS or always-on host** with large storage that can run Docker or a [Proxmox LXC](#proxmox-lxc)
> - **Optional: hardware video encoder + fast LAN** - recommended for the video editing features

### Tested cameras

viofosync targets any Viofo Wi-Fi dashcam that uses the standard `…F` / `…R` / `…T` / `…I` recording filenames, so most current Viofo cameras should work. The models below are known to have been used with it. Reports of others are welcome.

- Viofo A119 Mini 2
- Viofo A129 Pro
- Viofo A139 Pro
- Viofo A229 Plus
- Viofo A229 Pro
- Viofo A329
- Viofo A329S

Three-camera models are supported with either a telephoto (`T`) or interior/cabin (`I`) third lens.

Firmware differs in how it names recordings, and all four layouts seen so far are recognised: the standard `2026_0628_133416_0001PF.MP4`, `20260628_133416_0001PF.MP4` with no separator after the year, the sequence-less `2026_0820_045542_F.MP4`, and the compact single-channel `20260628133416_000123.MP4`. If your camera's clips are being skipped or re-downloaded every sync, the filename is the first thing to report.

### Quick start

```bash
docker run -d \
  --name viofosync \
  -p 8080:8080 \
  -e PUID=$(id -u) \
  -e PGID=$(id -g) \
  -e TZ=Europe/London \
  -v /path/to/config:/config \
  -v /path/to/recordings:/recordings \
  --restart unless-stopped \
  robxyz/viofosync
```

Or use the included `[docker-compose.yml](docker-compose.yml)`, which has the same settings plus a commented-out GPU passthrough block (see below).

Open `http://<host>:8080` and the first boot redirects you to a one-screen setup wizard.

Setting a **Home** location is optional but recommended. Journeys that start or end there are labelled from your own settings and those coordinates are never sent anywhere. Skip it and journeys are labelled by street name instead, which means your home address is one of the coordinates sent to Nominatim if you leave the lookup switched on. Home, and any other places, can be added later under **Settings → GPS**.

**GPS triage** is switched on for new installs by default, so journeys and place names appear before the footage finishes downloading.

After setup, every other setting lives on the **Settings** page in the UI.

> ⚠ **Setup window safety.** Until the wizard is submitted there is no auth on the container — the wizard self-disables after first submission and the route returns 404 thereafter. Don't expose the container to the public internet during this window.

### Hardware-accelerated exports

Exports (join, picture-in-picture, switched) and thumbnails use ffmpeg. At startup the app probes the host's encoders — QuickSync (Intel iGPU), VAAPI, NVENC, VideoToolbox — and falls back to software (libx264) if none work, so exports always run.

To use an Intel iGPU, pass the render node through:

```bash
docker run ... --device /dev/dri:/dev/dri robxyz/viofosync
```

The entrypoint auto-detects the render node's group and adds the app user to it. Some hosts (notably Synology DSM) need the group granted explicitly — find the GID and add it:

```bash
docker exec <container> sh -c 'stat -c %g /dev/dri/renderD128'   # often 937 on Synology
# docker run ... --group-add 937   (or group_add: ["937"] in docker-compose.yml)
```

Confirm it engaged with `docker exec <container> vainfo`, and check the startup log for `export encoder available: … qsv …`.

> [!NOTE]
> On arm64 hosts QuickSync won't probe-pass; exports degrade to VAAPI or software automatically.

### Proxmox LXC

[`proxmox/`](proxmox/) holds [community-scripts](https://community-scripts.org)-style scripts that install viofosync natively (no Docker) in a Debian 13 LXC. Run this in the Proxmox host's shell:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/RobXYZ/viofosync/main/proxmox/ct/viofosync.sh)"
```

Then open `http://<container-ip>:8080` for the setup wizard. Config is in `/var/lib/viofosync/config` and recordings in `/var/lib/viofosync/recordings`; logs are in `journalctl -u viofosync`. To update, run the same command in the container's console.

To keep recordings on a NAS, add the share under *Datacenter → Storage → Add → NFS*, with the export squashing users (Synology: *Map all users to admin*), then run this on the host:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/RobXYZ/viofosync/main/proxmox/viofosync-storage.sh)"
```

Keep the config folder on the container's own disk: SQLite on network storage can lock or corrupt.

### Serving video through nginx

If playback buffers, put nginx in front and let it serve the video files. Browsers fetch a playing video as a stream of separate requests (Safari makes several a second), and with nginx none of them wait on the app, however busy it is syncing, making thumbnails or exporting. This made the biggest difference for Safari on Docker Desktop for Mac.

When you play or download a clip, the app checks your login and sends the browser to the file's address on nginx, like `/media/2026-11-15/2026_1115_080000_0001F.MP4`. nginx sends the file from its own read-only mount of the recordings folder, and browsers keep using that address for every range request and seek. nginx asks the app whether the browser is logged in and remembers the answer for 30 seconds, so the app hears from it once in a while rather than on every request, and video never waits for it. Logging out, or changing the password with "log out other sessions", stops video within 30 seconds. While the app restarts (a new image, say), nginx goes on using the answers it has, so video that was playing keeps playing.

**1.** Copy [`nginx/viofosync.conf`](nginx/viofosync.conf) next to your `docker-compose.yml`, in an `nginx` folder.

**2.** Add the nginx service and move the published port from the app to nginx:

```yaml
services:
  viofosync:
    # ...as before, but with no "ports:" section

  nginx:
    image: nginx:1.27-alpine
    container_name: viofosync-nginx
    restart: unless-stopped
    depends_on:
      - viofosync
    ports:
      - "8080:8080"
    volumes:
      - ./nginx/viofosync.conf:/etc/nginx/conf.d/default.conf:ro
      - /path/to/recordings:/recordings:ro   # the same folder as the app's /recordings
```

**3.** `docker compose up -d`, then play a clip. `docker logs viofosync-nginx` should show one request to `/api/archive/clip/…/video` answered with `302`, then the `/media/…` requests answered with `206`.

There's nothing to set on the app: nginx marks the requests it passes on, and the app only sends browsers to `/media/` for those. Reached directly on its own port, the app sends video itself as before, so publishing that port as well doesn't break anything; it's just the slow way in.

- A `401` for `/media/…` means the browser isn't logged in (any more): log in again and reopen the clip.
- A `404` for `/media/…` means nginx's `/recordings` isn't the app's recordings folder. Mount the same folder at `/recordings` in both, or, if you've set `RECORDINGS` on the app to somewhere else, mount the folder it points to at `/recordings` in nginx. The app's log says which folder it links from.
- The config expects the service to be called `viofosync` and the app to listen on 8080, its default. Change `set $viofosync` in the config if yours differ.
- Behind nginx, every request reaches the app from nginx's address, so the login rate limit (5 tries a minute) is shared by all your devices.

## Configuration

The only Docker-level env vars are:

| Variable        | Description                                      | Default      |
| --------------- | ------------------------------------------------ | ------------ |
| `PUID` / `PGID` | Owner of `/config` and `/recordings` on the host | host UID/GID |
| `TZ`            | Timezone for log timestamps                      | UTC          |

App-level settings (sync interval, dashcam IP, encoder, geocoding email, web port, retention, password, auto-delete, etc.) are editable on the **Settings** page. Advanced users can hand-edit `/config/config.json` between restarts; the schema lives in `[web/settings_schema.py](web/settings_schema.py)`.

### Importing without Wi-Fi

Use **Import manually** in the web UI to ingest clips you already have on disk or the SD card. Two modes:

- **Upload** — pick a folder in your browser; clips upload one at a time and slot straight into the archive. On a quota-bound archive it makes room as it goes, evicting the oldest clips (never anything newer than what you're importing).
- **Folder** — copy clips into the `import` folder inside your recordings share, then **Scan** → **Ingest**. By default this is `recordings/import`; for a one-off import from a different path, type it in the Import dialog's Folder tab, or set a persistent default via the advanced `IMPORT_PATH` key in `/config/config.json`.

**From a USB drive / card reader:** bind-mount it into the container and set the import path to the mount, e.g.:

```bash
docker run ... -v /mnt/usb:/import robxyz/viofosync
# then type /import in the Import dialog, or set IMPORT_PATH=/import in /config/config.json
```

The source is only ever **read** — originals on the card/USB are never deleted. If you plug the drive in *after* the container starts, either restart the container or use shared mount propagation (`-v /mnt:/mnt:rshared`, with the host mount also shared) so the container sees it.

Imported clips are recognised by Viofo naming (`YYYY_MMDD_HHMMSS_NNNN[event][cam].MP4`); locked clips under an `RO/` folder keep their protected status. Non-matching files are left untouched.

### Alternative camera address

You can set an optional **Alternative address** (Settings → Dashcam) for the **same** dashcam.

This can be useful for reaching the camera on a second network:

- A Raspberry Pi running a VPN hotspot in the car, so you can reach the dashcam remotely.
- A site-to-site VPN to a second location the car is regularly parked at, where the camera sits on a different subnet/IP.

Each address has its own **download profile**: whether to run GPS triage over that link, and what to download — *Everything*, *Everything but parking*, *Read-only protected files only*, or *Nothing (GPS traces only)*. A typical split is "everything" at home and "GPS traces + read-only clips" over a VPN. "Download next" forces downloads regardless of the connection, and GPS locations flagged *exclude recordings* are never downloaded on any connection.

## Home Assistant via MQTT

viofosync can publish state and accept actions over MQTT, with full Home Assistant auto-discovery.

Enable on the Settings page → MQTT. You'll need:

- A reachable MQTT broker (Mosquitto, HA's built-in broker, EMQX, etc.).
- Broker host + port. Optional username, password, and TLS.
- A `Node ID` (default `viofosync`) — used as the topic prefix and as the `node_id` slot in HA discovery topics. Letters, digits, and `_` only. Set a distinct value per instance if you run more than one.

When MQTT is on, viofosync publishes:

- **Discovery configs** under `homeassistant/{component}/{node_id}/{object_id}/config` (retained) so HA picks them up immediately.
- **State** under `{node_id}/{object_id}/state` (retained, event-driven, no idle traffic).
- **Availability** to `{node_id}/availability` (`online` / `offline`), with LWT so HA marks every entity Unavailable within ~45s of an unclean disconnect.

### Sensors and buttons

Enabled by default in HA: dashcam connectivity, dashcam connection (`primary` / `alternative` / `offline`, with the live address as an `address` attribute), sync status (`downloading` / `waiting` / `paused` / `error`), queue pending, last downloaded clip, disk used, and six action buttons (start/pause/skip/refresh/retry-failed/rescan).

Disabled-by-default (still created — enable per-entity in HA): queue failed, queue downloading, current filename, current progress, total clips.

### Parameterised command

For "prioritize the last N hours", publish to `{node_id}/cmd/prioritize_recent` with payload `{"hours": 0.5}` (HA's `mqtt.publish` service works). `hours` must be in (0, 168].

### Security notes

- The MQTT password is stored in `config.json` in plaintext, alongside the bcrypt hash of the admin password and the session secret. The same access controls already apply to that file.

## Camera control

The **Camera** tab reads the dashcam's current settings and lets you change them over Wi-Fi — parking mode, watermarks, HDR, LEDs, GPS, beeps, time/date, loop length, bitrate, and so on. On/off settings are toggles; multi-choice settings are drop-downs populated with the camera's own option labels. Each change is validated, sent, and read back to confirm it applied.

![The Camera tab](https://raw.githubusercontent.com/RobXYZ/viofosync/main/screenshots/camera_control.webp)

This drives the undocumented Novatek **netapp** HTTP interface (`http://<cam>/?custom=1&cmd=<id>&par=<value>`). Because that protocol has no schema, the option labels and value enumerations come from a derived per-model command map (`viofosync_lib/data/command_map.json`); see [Command map data](#command-map-data).

**Safety model.** On this protocol a bare command is *not* always a harmless read — some ids are destructive actions. The control layer:

- **Hard-blocks destructive ids** (format SD, factory reset, firmware update, delete file, reboot, restart-Wi-Fi, SSD format/delete) — they are refused before any request is built and are never shown in the UI.
- **Allow-lists writes** to enumerated settings only, validates the value against the camera's option list, and **verifies** by reading the setting back.
- **Is gentle**: one request at a time with a short timeout, so it doesn't overrun the camera's single-threaded daemon.
- **Auto-pauses recording** for the few settings the camera only accepts when stopped (loop length, bitrate), then resumes — flagged in the UI as "paused recording".

**What it won't change.** Settings the camera refuses over Wi-Fi are shown read-only with the reason — e.g. *recording resolution* (changeable on the camera, not in station mode) and *exposure*. Settings for a lens that isn't attached (rear/interior HDR, video-merge, …) are read-only with "needs the rear/interior camera" and light up automatically once that lens is connected (detected via the live sensor count).

The command map covers 29 models — every current and recent VIOFO dashcam, from the `A119 MINI` and `G1W-S` up to the `A329` family, plus the `MT1`, `S330`, `S340`, `T130`, `VS1`, `WM1` and `WR1` — and the model is matched automatically from the camera's firmware string. Not all models are confirmed as tested, so a control that reads back wrong or shows as read-only when it shouldn't is worth reporting with its command id.

### Command map data

`viofosync_lib/data/command_map.json` is a plain reformatting of the *factual API data* (command ids, English keys, descriptions, and option enumerations) found in the official VIOFO Android app's `device-cmd-manager.db` asset. No app code or resources are included, and the original `.db` is not redistributed. Regenerate or extend it with `scripts/build_command_map.py` (see the script header for how to pull the asset from the APK).

## Reference

### Reverse geocoding

Journey and stop cards display their start/end as *"Street, Town"* via Nominatim (OpenStreetMap). Lookups are rate-limited to 1/second per [Nominatim's usage policy](https://operations.osmfoundation.org/policies/nominatim/) and cached in the `geocode_cache` table (coords rounded to 3 d.p., ≈110 m). Set **Nominatim email** in Settings → GPS & Geocoding to identify your install per OSM's terms; toggle the **GPS maps** filter off on the Archive page to skip the Leaflet + Nominatim machinery entirely for low-bandwidth browsing.

### XML vs HTML listing

By default the app scrapes the dashcam's HTML directory listings (`/DCIM/Movie`, `/DCIM/Movie/Parking`, `/DCIM/Movie/RO`), which is noticeably faster on some firmware than the XML API (`/?custom=1&cmd=3015&par=1`). Toggle off **Use HTML directory listing** in Settings → Dashcam to fall back to XML.

### Migrating from v1

Existing installs with a `viofosync.env` file are migrated automatically on first boot of the v2 image:

- Settings land in `/config/config.json`.
- The original `viofosync.env` is preserved with a deprecation header — safe to delete.
- The cron-style entry point is no longer the primary path; the web app's sync worker covers the same ground with live progress and queue control.

`PUID` / `PGID` / `TZ` env vars work the same as v1.

### Running without Docker

For development or for hosts that don't have Docker:

```bash
pip install -r requirements.txt
CONFIG_DIR=/path/to/config RECORDINGS=/path/to/archive \
  python3 -m web.launcher
```

`web.launcher` reads `WEB_HOST` / `WEB_PORT` from `config.json` (defaults `0.0.0.0:8080`) and re-execs into uvicorn. On first run, browse to `http://localhost:8080/setup`. `ffmpeg` must be on `$PATH` for thumbnails and exports.

## About

### AI Code

viofosync is an open-source project built with substantial AI assistance, intended for personal use on a home network. Its security model assumes a trusted LAN - a single password over plain HTTP - so keep it behind your network or a VPN rather than exposing it directly to the public internet.

### Credits

Camera control — reading and safely adjusting dashcam settings over Wi-Fi — was contributed by [@droomurray](https://github.com/droomurray) (#21).

Three-camera support (telephoto and interior lenses), the single-source camera registry and other improvements were contributed by [@jusii](https://github.com/jusii) (#17, #18, #20).

Single channel camera work by [@nittanygeek](https://github.com/nittanygeek) (#24).

Truthful archive deletes — including the unlock and confirm-through flow — and the web-serving performance work were contributed by [@Anonymouse6661](https://github.com/Anonymouse6661) (#30).

The GPX extraction logic uses the method described at [https://sergei.nz/extracting-gps-data-from-viofo-a119-and-other-novatek-powered-cameras/](https://sergei.nz/extracting-gps-data-from-viofo-a119-and-other-novatek-powered-cameras/).

This software is unaffiliated with Viofo or any other vendor.

> **v2 is a full rewrite.** v1 was a cron-driven CLI based on [BlackVueSync](https://github.com/acolomba/BlackVueSync). v2 uses the same dashcam protocol but ships a web UI, journey-detected GPS maps, a timeline video editor, ffmpeg exports, JSON-backed settings, a first-run setup wizard, and a UI-driven download manager. The v1 cron CLI is preserved on the `main` branch.

### License

MIT — see [LICENSE](LICENSE).
