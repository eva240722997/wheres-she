# Where Is My Kid — Apple Watch + AirTag tracker

A Home Toolbox card that shows where my kid is on a map. It reads two sources:

| Source | How it's read | How fresh | How precise |
|---|---|---|---|
| **The kid's Apple Watch** (Family Setup, cellular) | iCloud Find My with Family Sharing (`pyicloud`). The tracker *asks the watch for a fresh fix*, then reads it back. | Every 5 min when the kid is away/moving, 15 min at a saved place, 60 min at a place in quiet hours, or ~2 min of hard locating on **📡 Locate now** | GPS 5–20 m; Wi-Fi 20–100 m; cell 100 m+ |
| **The AirTag** | Apple's Find My network (`FindMy.py`) with the AirTag's own key | Every 5 min. A report exists only when a stranger's iPhone passed by | The passer-by iPhone's own position, ±10–100 m |

**Best guess** (the purple dot): every fix is a circle (accuracy radius). An old circle grows with its age, because the kid may have moved: ~0.15 m/s while still, 1.4 m/s or faster while moving. When the kid is standing still, it averages the circles that agree. When the kid is moving, it uses only the freshest fix, so the dot doesn't lag behind her. A circle that disagrees is left out. A large circle means "somewhere in here". The page shows how far off each fix may be and how it was measured, so you can tell a GPS fix from a cell-tower guess.

It can't be more precise than the fixes Apple has. What it adds over the Find My app: fresh-fix requests on a schedule, a "Locate now" that keeps asking until GPS settles, filtering of rough fixes, the AirTag's reports beside the watch's, a trail and history, and arrive/leave alerts.

## Setup (once, in Terminal on the Mac)

Passwords and 2FA codes are typed in Terminal, never on the web page.

```bash
cd ~/workspace/home-swiss-tools/tracker

# 1. AirTag key. macOS 26 can't hand out AirTag keys, so this pulls them from iCloud.
#    Before you start, look at Settings → your name → device list (so you can spot the
#    new entry afterwards). You'll need: Apple ID password, SMS code, your iPhone's passcode.
./tracker export-airtag

#    Afterwards: remove the new fake "iPhone" from your Apple ID device list, and
#    consider changing your Apple ID password (do it now, before steps 2-3).

# 2. The kid's watch: your Apple ID (family organiser) + 2FA, then pick the kid's watch from the list.
./tracker login-icloud

# 3. AirTag reports: an Apple account session for FindMy.py (same Apple ID is fine).
./tracker login-airtag
```

Then open **http://home.local:15250** (or the card on http://home.local):
- **Places**: tap ＋ Add place, tap the map at home and at school, and set a radius (100–150 m suits a school).
- **Settings**: the kid's name, polling intervals, and (optionally) phone alerts.

`./tracker status` shows what's set up. `./tracker forget` signs out and deletes the saved passwords.

### Phone alerts while you're out

home.local only works at home, so alerts go through [ntfy](https://ntfy.sh):
1. Install the ntfy app.
2. Subscribe to a long random topic.
3. Paste `https://ntfy.sh/<topic>` in Settings, then press "Send a test alert".

Only "<name> arrived at 🏫 School · 08:02 · ±20 m" is sent, never coordinates. You can also use Apple's own **Find My → People → your kid → Notify Me**, which works without this tracker.

## The AirTag exporter (vendor/export-findmy)

[thisiscam/export-findmy](https://github.com/thisiscam/export-findmy) was reviewed before use. Nothing sent credentials anywhere but Apple. The anisette server (`ani.sidestore.io`) only sees device-provisioning headers and your IP address. Local changes:
- Its new iCloud Keychain escrow record used the public string `findmy-export` as its secret. It now uses a random, never-stored one (`src/main.rs`).
- Its dependencies are pinned to the reviewed commit `9919063c` instead of a moving branch (`Cargo.toml`).

`./tracker export-airtag` runs it in a private temporary folder and deletes everything except the AirTag key it imports. That includes `keystore.plist`, which holds the new keychain identity's private keys.

Rebuild (needs `brew install rust protobuf`; one submodule is listed with an SSH URL):

```bash
cd vendor/export-findmy
CARGO_NET_GIT_FETCH_WITH_CLI=true GIT_CONFIG_COUNT=1 \
  GIT_CONFIG_KEY_0=url.https://github.com/.insteadOf GIT_CONFIG_VALUE_0=git@github.com: \
  cargo build --release
```

## What's where

| Path | |
|---|---|
| `app/server.py` | aiohttp web server. Listens on 127.0.0.1:5250, and the hub bridges it to Wi-Fi on :15250. It only answers for this Mac's names, and changes need the page's `X-Tracker` header. |
| `app/engine.py` | Polling loops, the locate burst, place arrive/leave, ntfy push |
| `app/geo.py` | Best guess, motion (still/moving), place in/out with hysteresis |
| `app/watch.py`, `app/airtag.py` | The two sources |
| `app/cli.py` | `./tracker …` setup commands |
| `web/` | The page (Leaflet + OpenStreetMap tiles) |
| `data/` (0700) | `tracker.db` (every fix, places, events), `config.json`, the `icloud/` session, `findmy-account.json` (password stripped: it's in the Keychain as `home-tracker-findmy`), `airtags/*.plist` (**AirTag private keys**: anyone with them can track the AirTag) |

What leaves the Mac:
- Apple: iCloud Find My, and the Find My network.
- OpenStreetMap: the map tiles of the area you're viewing.
- ntfy: only if you set it up, and only the place name and time.
- The exporter's anisette server: only while you run `export-airtag`.

## Troubleshooting

- **Card says "Sign-in needed"**: the iCloud session expired (usually after a few weeks, or after a password change). Run `./tracker login-icloud` (or `login-airtag`). The tracker notices on its own; no restart needed.
- **"Pick the watch"**: Settings → Kid's watch, or re-run `./tracker login-icloud`.
- **The dot jumps or the circle is huge**: the watch reported Wi-Fi or cell positioning. Press **📡 Locate now**: the watch usually switches to GPS within a minute or two.
- **Battery**: each fresh-fix request wakes location services on the watch (and briefly on the family's other devices). Raise the intervals in Settings if the watch's battery doesn't last the day.
- Log: the card's Log button, or `~/workspace/home-swiss-tools/logs/tracker.log`.
