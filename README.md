# PIVOT — Procedural Interactive Voice Operations Trainer (Tactical)

A self-hosted, LAN-only application that simulates HF/VHF/UHF radio voice
communications. It is used to train military and emergency-services personnel in
voice procedure, net discipline, prowords and tactical message formats (SITREP,
SALUTE, MEDEVAC, …) without real radio equipment or live spectrum.

One person runs the headless server and acts as the instructor, controlling the
exercise from a password-protected page in a web browser. Trainees connect from
any device with a browser on the local network; nothing needs installing on
their side. Radios tune freely across HF, VHF and UHF. Nets are emergent: anyone
on the same frequency is on the same net, as with real radios. Tuning upward
cleans the audio up, from noisy low HF to near-clean UHF.

Licensed under Apache-2.0.

> **Status:** PIVOT is in active development. Prebuilt downloads are published on
> the [Releases](../../releases) page.

---

## Quickstart

PIVOT is a single self-contained download with no external dependencies. The
one exception is transcription: the Whisper model (`small` by default, chosen in
Settings) is downloaded from Hugging Face the first time it is needed, so the
server needs internet access once. Without it, transmissions are still recorded
but not transcribed.

Downloads have stable, version-agnostic names, so the same link always fetches
the newest build (the version is in the release notes and shown in-app).

### Windows

1. Download the latest
   [`PIVOT-Tactical-win64.zip`](../../releases/latest/download/PIVOT-Tactical-win64.zip)
   (or the [`PIVOT-Tactical-Setup.exe`](../../releases/latest/download/PIVOT-Tactical-Setup.exe)
   installer for a Start-menu entry and an uninstaller).
2. Unzip it anywhere (e.g. the desktop) and run **`PIVOT-Tactical.exe`**.

### Linux (x86_64)

Runs on common glibc-based distributions: Ubuntu 22.04+, Debian 12+, Fedora 36+,
Linux Mint 21+, Pop!\_OS and similar.

1. Download the latest
   [`PIVOT-Tactical-linux-x86_64.tar.gz`](../../releases/latest/download/PIVOT-Tactical-linux-x86_64.tar.gz).
2. Extract the archive:

   ```bash
   tar -xzf PIVOT-Tactical-linux-x86_64.tar.gz
   ```

3. Run it directly:

   ```bash
   ./PIVOT-Tactical/PIVOT-Tactical
   ```

   _(Or run `sudo ./PIVOT-Tactical/install.sh` to install it as a background systemd service)._

### Then

- The server prints the **LAN address** (e.g. `https://192.168.1.20:8080`).
  Everyone, instructor and trainees, opens that address in a browser. The
  browser will warn that the connection isn't private. That is expected: PIVOT
  signs its own certificate because there is no public CA for a LAN-only tool.
  Choose **Advanced → Proceed** once. HTTPS is what lets the browser grant
  microphone access; over plain `http://` at a LAN address, browsers won't even
  prompt for it. Plain `http://` requests to the same port are redirected to
  `https://`.
- Trainees enter a callsign. The instructor chooses **Log in as instructor** and
  enters the password (default `instructor` on first run; change it in Settings).

Your database, recordings and settings live in a `data` folder next to the
program (or in `/var/lib/pivot-tactical` for the Linux service) and survive
updates and rollbacks.

To uninstall the portable version, delete its folder. If you used the Windows
installer, remove PIVOT through Windows' installed-apps list (or its Start-menu
uninstaller). If you ran the Linux `install.sh`, run
`sudo ./PIVOT-Tactical/uninstall.sh` from the extracted archive to remove the
service and the program; add `--purge` to delete the data folder as well.
To upgrade the Linux service by hand, run the newer archive's `install.sh`; it
keeps your data.

## Using PIVOT

**Instructor (browser, password-protected).** Start a session, then operate one
or more radios on chosen frequencies, key up with the **PTT** button or its
keyboard shortcut, and toggle each radio between **Plain** and **Cypher**. A
live event log shows every transmission with its transcript and a play button
for the audio. Controls let you worsen or improve band conditions, inject
noise or jamming on a frequency or span, watch every connected terminal
(callsign, frequency, mode, status), kick a terminal, change settings, and change
the instructor password. Everything transmitted on the net is recorded and
transcribed, up to 10 minutes per transmission; a longer one still goes out live
but only its first 10 minutes are kept.

**Trainees (browser).** Enter a callsign to join, tune the radio (type any
frequency to 100 Hz, such as `5.687` or `11.235`, or step up/down by 1 kHz on HF
and 12.5 kHz on VHF/UHF), choose Plain or Cypher, and **hold PTT** to transmit.
A live ops-room clock shows the configured time zone. Trainees only operate their
own radios; they have no access to settings or logs. Whether anyone hears you
depends on who else is tuned to your frequency and on their crypto mode.

**Add Radio** gives a trainee another radio on the same screen (up to nine in
all), each tuning, transmitting and listening on its own frequency, and **✕**
puts one away again.
With several nets open the noise floors stack up, so each radio also has a
**Focus** button: click it to mute every other radio while you read that one, and
click it again to bring them back. Instructor radios have no Focus button;
instead, **RX Noise** drops the channel noise from that radio's receive.

**Audio readiness.** Both radio screens show microphone status, a microphone
selector and an input-level meter. Choose a device, click **Test microphone**,
and speak to check the level. If permission is blocked or the device disconnects,
PTT is disabled until the microphone is ready; the status explains how to recover
and offers **Retry microphone**.

**Connection status.** A banner reports a lost connection while PIVOT reconnects
automatically. Radio controls are disabled until the connection and radio state
have been restored. Trainees see **ON NET** only after the server confirms their
connection.

**PTT keys.** By default, each trainee or instructor radio is keyed by the
**numpad key with its number**, from 1 to 9. Open **PTT keyboard shortcuts** to
assign a letter or a top-row number instead, including on laptops without a
numpad; the selection is saved in that browser. Each PTT control shows its key.
You can also focus a PTT button and hold **Space** or **Enter**. Release to stop;
PIVOT also releases PTT when the window loses focus, the tab is hidden, or a
pointer or touch gesture is cancelled. Keyboard shortcuts do not key a radio
while you are typing in a field.

**After Action Review (AAR).** Open the AAR from the browser to replay a session:
a timeline of every transmission with timestamp, callsign, frequency, who copied
it, crypto mode and the transcribed text (low-confidence lines flagged amber).
Filter transmissions by callsign, frequency or transcript confidence, then click
**Play** to open a recording with pause and seeking controls. Choose **Clean**
audio for the original microphone capture or **Dirty** for radio effects. With
Dirty audio, set the playback receiver to **Cypher** for decoded voice or **Plain** to hear cypher
transmissions as encrypted hash. Only one recording plays at a time. Export a
session as text, CSV, or a ZIP with all audio; exports include the whole session.

## Updating

PIVOT updates itself from this repository's GitHub Releases, from
**Settings → Updates**. A downloaded update only takes effect when the server
restarts, so it never interrupts a running exercise:

- **Check for updates** lists newer and older releases with their notes; update
  to the latest, update to a chosen release, or **downgrade** to an older one.
- **Roll back to previous** switches back to the last version you ran, with no
  download or internet needed.
- **Import update from file** lets air-gapped sites update with no internet. On
  another computer, download the package for the server's system
  (`PIVOT-Tactical-win64.zip` or `PIVOT-Tactical-linux-x86_64.tar.gz`) and the
  matching `.sig` file from the release, copy them over, and select both files.
  Releases from before this feature can't be imported.
- Every update, downloaded or imported, must carry a valid Ed25519 signature.
  Downloads are also checked by SHA-256.
- **Channels.** Settings → Updates offers _Stable only_ (default) or _Include
  prereleases_. Normal users stay on stable; testers can opt into the automatic
  `-dev.N` prerelease builds produced for each change (and turn on auto-update).

Updates only ever replace the program folder; your database and recordings live
outside it and are never touched.

## Configuration

Most settings live in the instructor's Settings page. A few bootstrap
settings are read from environment variables or command-line arguments at
startup:

| Variable / argument | Default | Purpose |
| --- | --- | --- |
| `PIVOT_HOST` / `--host` | `0.0.0.0` | Address to bind (all LAN interfaces) |
| `PIVOT_PORT` / `--port` | `8080` | Port to listen on |
| `PIVOT_DATA_DIR` / `--data-dir` | `data` next to the program | Database, recordings, logs and settings |
| `PIVOT_AMBIENT_NOISE` | `1` | `0` turns off the continuous band noise ("hash") on tuned channels, giving a silent-when-idle net |
| `PIVOT_DEFAULT_INSTRUCTOR_PASSWORD` | `instructor` | Instructor password seeded on first run only (`PIVOT_INSTRUCTOR_PASSWORD` also works) |
| `PIVOT_TRUSTED_PROXIES` | `127.0.0.1, ::1` | Comma-separated proxies whose `X-Forwarded-For` header is trusted |

Other command-line options: `--version`, `--no-tray` / `--tray` (Windows),
and `--rollback [TAG]` for recovering from a bad update (see
[`RELEASING.md`](RELEASING.md)).

## Running from source

Requires Python 3.11+ and Node.js 22.

```bash
cd frontend && npm ci && npm run build && cd ..   # served by the Python server
pip install -e "./server[audio,transcription,dev]"
python -m pivot                                    # then open the printed address
```

Tests: `pytest` in `server/` and `npm test` in `frontend/`. Lint with
`ruff check server/pivot`. The `audio` and `transcription` extras pull in
aiortc/PyAV and faster-whisper; the test suite runs without them. Release builds
leave out PyAV and aiortc for licensing reasons (see
[`THIRD-PARTY-LICENSES.md`](THIRD-PARTY-LICENSES.md)). Without the
`transcription` extra, transmissions are recorded but not transcribed.

## How it works

- **Per-listener audio.** One transmission can sound different to different
  receivers on the same frequency (clear voice, encrypted hash, or a garbled
  collision), so the server renders audio separately for each listener. Voice
  travels between browser and server as 16 kHz mono PCM over the same WebSocket
  that carries radio state. A WebRTC/Opus transport (`server/pivot/audio/router.py`)
  is scaffolded but not yet in use; see [`ROADMAP.md`](ROADMAP.md).
- **Continuous band model.** One processing chain whose noise and fading vary
  continuously with frequency (worst at low HF, near-clean at UHF). The mix of
  atmospheric, man-made and galactic noise follows ITU-R P.372-18, so low HF
  crackles with static and UHF is a smooth hiss. The instructor can add
  interference to a channel, clean it up, or jam it.
- **Per-radio crypto.** Plain/Cypher is a property of each radio, persists across
  retuning, and never auto-resets. A cypher-capable set decodes plain too; only a
  plain receiver hearing a cypher transmission gets the undecodable hash.
  Cypher-to-cypher voice is digital (MELP-style vocoder, AN/PRC-160
  baseline). It is cleaner than analog on a noisy channel and stays readable a
  few dB further into the noise, but past that point it clips out and garbles
  ("Donald Duck") instead of fading into hiss. Jamming still defeats it.

---

## Licensing & open-source compliance

PIVOT is released under the Apache License 2.0 (see [`LICENSE`](LICENSE)). The
project licence must not conflict with any dependency's licence, and the
dependency licences ship with every download.

- [`NOTICE`](NOTICE) — attribution for Apache-2.0 and bundled components.
- [`THIRD-PARTY-LICENSES.md`](THIRD-PARTY-LICENSES.md) — full dependency licence
  inventory and the allow/deny policy (enforced in CI).
- [`REBUILD-LGPL.md`](REBUILD-LGPL.md) — how to substitute or rebuild the LGPL
  component, satisfying the relink obligation.

The server is headless (no Qt/PySide6). Two components are weak copyleft:
**libsndfile** (LGPL-2.1, via `soundfile`), which is dynamically linked and
replaceable, and **tqdm** (MPL-2.0 and MIT), which is shipped unmodified.
No GPL/AGPL strong-copyleft library is linked into the distributed program.
PyInstaller (GPL with a linking exception) is a build tool only and is not
redistributed inside it. The audio engine uses only numpy and scipy (both BSD).
