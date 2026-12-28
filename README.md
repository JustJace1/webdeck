# webdeck — Stream Decks in your browser

Runs **several separate decks**, each on its own URL, with real `.sdPlugin`
plugins, folders, multi-actions and a proper configurator. Python + Node, no
pip packages, no kernel extensions, no disabled SIP.

```bash
git clone https://github.com/JustJace1/webdeck.git
cd webdeck
python3 -m webdeck run --open      # picker at http://127.0.0.1:8090
```

No install step — no pip packages, just Python (3.9+, what macOS ships) and Node
for plugins. To pick up changes later: `git pull`. CI runs the whole test suite on
Python 3.9 and 3.12.

MEDIA: docs/shot-landing.png · docs/shot-kiosk.png · docs/shot-config.png

---

## The three pages

| Page | What it's for |
|---|---|
| `/` | **Deck picker** — every deck you have, with its URL. Also where you create decks and import profiles. |
| `/<path>` | **The deck itself** — big keys, folder navigation, page tabs. This is what you open on a phone or a tablet. |
| `/views` | **Camera wall** — live preview tiles (OBS sources or PTZ cameras), kiosk-friendly. |
| `/config` | **The configurator** — edit decks, pages, keys, folders, multi-actions, OBS connection. Drag a key onto another to swap, onto an empty slot to move, or copy/paste (`⌘C` / `⌘V`, or Copy/Paste in the key's panel). |

They're deliberately separate: the deck page has no editing UI at all (nothing to
mis-click while performing), and the configurator is where you build.

## Kiosk mode — put the deck *inside* OBS

Add `?chrome=0` to any deck URL and the page becomes a bare deck: no top bar, no
page tabs, no hints, no scrollbars. Keys are sized to fit **both** dimensions of
whatever pane it lands in — so it works in a short, wide OBS dock as happily as in
a full browser window.

```
http://127.0.0.1:8090/streaming?chrome=0
```

| Flag | Same effect |
|---|---|
| `?chrome=0` | hide the top bar (recommended) |
| `?kiosk=1`, `?fullscreen=1`, `?embed=1`, `?dock=1` | aliases |
| `#kiosk` | alias, as a fragment |
| `?page=N` | start on page N (0-based) |
| `?deck=<id or path>` | pin a deck even if the path says otherwise |

**OBS:** *View ▸ Docks ▸ Custom Browser Docks…* → name it, paste the URL above,
apply. The dock is drag-resizable and the deck re-fits live; the ⤢ button in the
top bar toggles the same mode (so does <kbd>⌘F</kbd>).

**Getting out again:** kiosk hides every button, so there are three ways back —
the <kbd>⤢</kbd> toggle in the top bar, <kbd>Esc</kbd>, or the faint **✕** in the
top-right corner, which wakes when you move the pointer (it stays click-through
until then, so a key underneath still gets the tap). Leaving kiosk also cleans the
URL, so a refresh doesn't drop you back into it.

Folder keys still work in kiosk mode — a slim breadcrumb appears in the corner
while you're inside one, and the deck reserves space for it instead of covering
a key.

## Several decks, each on its own path

A deck named “Streaming” lives at `/streaming`; “Music” at `/music`. Paths are
slugified and made unique (`music`, `music-2`), reserved words (`config`, `api`,
`pi`, …) are avoided, and you can set the path by hand in the configurator
(Deck settings). Each deck keeps its own grid size (up to 8×8), pages and keys.

```bash
python3 -m webdeck decks
# Main            /main           5x3  1 page(s)   6 keys   (id 4a1f0c22)
# Streaming Demo  /streaming-demo 5x3  2 page(s)  11 keys   (id 89e63d8d)
```

## Several people, one server

A deck usually has more than one pair of hands: one person runs slides, another
pans a camera. Accounts let each of them sign in with their own password and see
only the decks they're allowed — the camera operator's phone never shows the
lyrics deck.

```bash
python3 -m webdeck users                       # who exists
python3 -m webdeck users add booth --decks main,streaming
python3 -m webdeck users add media --decks main --password …
python3 -m webdeck users add jace --admin      # owner: every deck + settings
python3 -m webdeck users remove booth
```

The same thing is in the configurator: **Users** in the top bar. Passwords are
stored as PBKDF2-SHA256 (120k rounds, per-user salt) and never shown again — a
blank field keeps the old one. Sign-in sets a 30-day cookie signed with a secret
generated once into the config; removing an account ends their session
immediately.

What each account gets:

| | owner (you, the token) | guest account |
| --- | --- | --- |
| decks in the picker | all | only theirs |
| open someone else's deck | yes | **403** |
| press keys / edit keys | yes | only on their decks |
| configurator, settings, imports | yes | **403** |
| camera wall (`/views`) | yes | yes (it's a view, not a control) |

`--host 127.0.0.1` servers stay wide open on loopback — there's nothing to
protect and plugin processes must keep working. As soon as you bind `0.0.0.0`
(which sets `WEBDECK_TOKEN`), everyone signs in: the token, or an account.

## Icons

Keys draw a glyph from the **Material Design Icons** font that ships with the
server (`webdeck/static/mdi`, ~730 kB, Pictogrammers licence in `LICENSE.txt`), so
there's no CDN and no internet needed at the booth.

Any key can carry an icon: press it in Configure and use **Icon** — type a name
(`mdi-play`, `mdi:play`, or just `play`) or press **Choose…** to search all 7,448.
Emojis still work if you paste one; a name that doesn't exist is drawn as text
rather than an invisible box. **Reset** goes back to the action's own icon.

```jsonc
{"kind": "builtin", "action": "obs.scene.set",
 "settings": {"scene": "Slides"}, "icon": "mdi:presentation"}
```

The list is also available as JSON for scripting: `GET /api/icons?q=camera`.

## Keys: the whole Stream Deck vocabulary

| Type | What it does |
|---|---|
| **Button** | The base Stream Deck key: droppable, titleable, runs nothing. |
| **Folder** | Opens a sub-deck of keys on the same grid; the deck shows a back bar, and a **Back** key inside leaves it. Folders nest as deep as you like. |
| **Multi action** | Runs several actions in order, each with its own delay. Steps can be built-ins *or* plugin actions. |
| **Back** | Leaves the current folder. |
| **Built-in actions** | Label, Run command, Open app, Open URL, Media control, Volume, Keystroke, Switch page, plus the OBS set below. |
| **Plugin actions** | Anything from an installed `.sdPlugin`, including its property inspector. |

OBS is one action per operation (record/stream start-stop-toggle, replay save,
virtual camera, scene, mute source, toggle source), with scene and source
**dropdowns filled live from OBS**.

## Importing profiles you already made

In the app: **`/` → Import an existing Stream Deck profile**, pick the
`.streamDeckProfile` you exported from Elgato's app. Or from the shell:

```bash
python3 -m webdeck import ~/Downloads/Streaming.streamDeckProfile
python3 -m webdeck import ~/Downloads/Streaming.streamDeckProfile --dry-run
```

It reads the ZIP, finds the manifest that holds the pages, and maps:

* pages (names kept) and key positions (`Coordinates` when the export has them,
  otherwise keys are laid out in order),
* **folders** (their child keys are read from the nested action dict),
* **multi-actions** (steps + delays),
* **Back**, open-app, open-URL, hotkey/text, media, volume, and
* any action id belonging to an installed plugin, settings included.

Anything it can't map is kept as a placeholder key carrying the original action
id, and the import reports what it did:

```
imported 6 keys across 2 page(s) → /streaming-demo
  note: used the key coordinates stored in the profile
  note: unmapped Elgato profile action com.elgato.streamdeck.profile.switchprofile
```

If a real export parses oddly, `python3 -m webdeck import file --dry-run` shows
the pages/stats/notes, and `POST /api/import/dump` lists the manifests and action
ids it found — send me that and the mapping gets adjusted.

## Built-in actions

| Action | What it does |
|---|---|
| **OBS: Record toggle / Start / Stop** | one action each, so every key is single purpose |
| **OBS: Stream toggle / Start / Stop** | ditto |
| **OBS: Save replay** | flush the replay buffer |
| **OBS: Virtual camera** | toggle virtual cam |
| **OBS: Scene** | switch program scene (dropdown from OBS) |
| **OBS: Mute source** | toggle mute on a source (dropdown from OBS) — the key shows the input's name and `live`/`muted` |
| **OBS: Scene + timer** | switch scene **and** start a countdown on the key |
| **OBS: Filter toggle** | enable/disable a filter on a source |
| **OBS: Filter + timer** | toggle a filter **and** start a countdown |
| **OBS: Source + timer** | show/hide a source **and** start a countdown |
| **OBS: Toggle source** | show/hide a source in a scene |
| **PTZ: Preset / Save preset** | recall or store a camera preset — no plugin needed |
| **PTZ: Home** | send the camera home |
| **PTZ: Move** | pan/tilt — **hold the key to move, release to stop** (or switch Mode to *nudge* for a fixed distance) |
| **PTZ: Zoom** | zoom in/out — hold to zoom, release to stop (or *nudge*) |
| **PTZ: Snap focus** | one-push autofocus — focus once on what's framed now, instead of hunting |
| **PTZ: Focus** | auto / manual / stop / snap |
| **PTZ: Auto tracking** | on / off / toggle — PTZOptics Move auto-tracking |
| **PTZ: Exposure** | exposure compensation up / down / reset |
| **Run command** | any shell command, foreground or background |
| **Open app / Open URL** | `open -a` / default browser |
| **Media control / Volume** | play-pause, next, previous / up, down, mute |
| **Keystroke** | keys with ⌘⇧⌥⌃ to the frontmost app |
| **Switch page**, **Label**, **Button**, **Back** | deck plumbing |

OBS connection (host/port/password) lives in **one place**: the configurator's
**OBS** button. The password is never sent back to the browser — the field says
“stored — leave blank to keep”, and there's a *clear stored password* checkbox.

## Camera previews

`/views` is a multiview wall: up to six tiles, each pulling a still roughly once a
second, with a red dot when a feed stops answering.

MEDIA: docs/shot-cameras-wall.png

**Paging.** A deck's pages live in the *browser*, so a **Switch page** key carries
its destination back to whichever client pressed it — the phone that taps it moves,
the OBS dock doesn't. Set the page field to a number (`1` = second page) or to
`next` / `prev` to cycle; `next` is the default, so one key can walk a service's
pages without renaming anything when you add a page.

Page keys label themselves: `→ Slides` for a numbered target, `Next ▸` / `◂ Prev`
for the cycling ones. Type anything in the key's **Label** field to override it —
`Lyrics`, `Cameras`, `Back to countdown` — so a row of page keys reads like a list
of what's on them instead of four identical icons.

**Arranging the wall.** Settings ▸ Cameras ▸ Layout picks how the tiles sit:
*fit as many columns as will fit* (the default), **balanced grid** (2×2 for four
cameras, 3×2 for five or six, one big tile for one), or a fixed 1/2/3 columns.
Anything can be overridden per window with `?layout=square` or `?layout=2` on the
wall URL — handy when a dock is short and wide and the deck is on a tall screen.

**Two cameras in one square.** A tile can be split: pick *2 side by side*, *2
stacked* or *4 (2×2)* on the tile, then give each pane its own source — a camera,
the OBS live output, an OBS source, or an MJPEG/RTSP stream. Four cameras in a 2×2
wall becomes eight panes without making anything smaller. Panes are addressed as
`/api/view/<tile>.<pane>.jpg`, so they poll and reconnect independently.

**Sub-columns.** Each tile has a width × height in cells (default 1×1, up to 4
wide and 3 tall), and the wall has a column count (`0` = work it out). So set
columns to 4 and give the program preview `2×2`: it becomes a big pane with the
cameras stacked two-deep beside it, which is usually what you want when one
picture matters more than the rest. `?cols=3` on the wall URL overrides the count
for a single window.

Each still tile asks for one frame at a time (never a second request while the
first is in flight) and backs off up to 10 s when a camera refuses, so a slow
camera keeps its picture instead of flickering. Stills (`obs`, `ptz`) refresh
about once a second; `mjpeg` and `rtsp` tiles are a
single long request and play as video, reconnecting themselves if the camera
drops. Use `python3 -m webdeck snapshot <ip>` to see which of the three a camera
actually offers — it prints still paths and flags any multipart stream it finds.

Set the tiles in **Cameras** in the configurator — a label plus either:

- **OBS source** — any source or scene name; the frame comes from OBS itself
  (`GetSourceScreenshot`), so it shows exactly what OBS shows, including PTZ
  cameras added as video-capture sources.
- **PTZ camera** — one of the cameras from the PTZ panel; the frame comes straight
  from the camera's own `/snapshot.jpg` (or a `snapshot.cgi` variant), so it works
  without OBS running. Polled stills, ~1/s.
- **MJPEG stream** — a camera URL like `http://192.168.1.185/mjpg/video.mjpg`.
  Real video: browsers play `multipart/x-mixed-replace` natively, so this is
  proxied straight through with no transcoding.
- **Clock** — big legible time with seconds (also available per split pane, so a
  camera can share its square with the time). 12-hour with AM/PM by default; set the
  tile's Format to 24-hour for the other. Drawn in the browser, so it costs nothing
  and keeps the booth on the same wall as the cameras.
- **OBS: current scene (live)** — no target needed; it screenshots whatever OBS is
  live right now, so the wall follows scene changes on its own.
- **Deck (controls)** — the target is a deck path (`/main`, or `/main?page=2`). The
  wall embeds that deck, chrome-less, so one page is both the eyes and the hands:
  press keys to switch scenes, mute, move cameras, and watch it happen in the
  previews next to it.
- **RTSP stream** — an `rtsp://…` URL. Check one first with
  `python3 -m webdeck stream rtsp://192.168.1.185/1` — it prints the codec and
  resolution, or the reason it got nothing. Browsers can't play RTSP, so the server
  relays it through **ffmpeg** into MJPEG (`ffmpeg` must be installed — `brew
  install ffmpeg`; override the binary with `WEBDECK_FFMPEG` or the
  `settings.views.ffmpeg` config key). The relay's size and frame rate are set in
  Settings ▸ Cameras (`stream_height`, default 480, and `stream_fps`, default 12) —
  a 1080p camera at 12 fps is plenty for a dock and costs far less CPU than 1080p.

Not every camera serves `/snapshot.jpg`. Find its still URL with:

```bash
python3 -m webdeck snapshot 192.168.1.185            # add --user/--password if it 401s
```

It tries a dozen known paths and prints what each one answered; the first that
returns a JPEG is the one to use. Put it in that camera's **snapshot path** field
(or rerun with `--save` to write it into the config), and it stops probing.

If a camera answers `401`, give that camera a **user** and **password** in the PTZ
panel — they're used for every HTTP request to it (stills, auto tracking, exposure).
Passwords are write-only: the settings API reports `has_password` and never echoes
the value back, and a blank password field keeps the saved one.

`?chrome=0` drops the header, so the wall can live in an OBS dock beside the deck.
It's stills polled on a timer, not video: no audio, no 30 fps, but nothing to
install and it behaves in Chromium's embedded browser. Poll rate is `?every=`
(default 1000 ms); the server caches a frame for 1.5 s so several viewers don't
hammer the camera.

## Live OBS state and countdowns

The deck subscribes to obs-websocket events, so keys show what OBS is actually
doing instead of what you last pressed:

- **Scene keys** light up while that scene is live (a scene key and a timed key
  for the same scene both light).
- **Mute keys** show the input's name with `live` or `muted` underneath, and dim
  while muted.
- **Filter keys** show the filter's name with `on`/`off` and light up while it's
  enabled.
- **Source keys** (`Toggle source`, `Source + timer`) show the source's name with
  `shown`/`hidden` for the live scene and light up while it's visible.
- Keys dim with a rust border when OBS isn't reachable.

MEDIA: docs/shot-church.png

**Countdown keys** (`OBS: Scene + timer`, `OBS: Filter + timer`,
`OBS: Source + timer`) switch, toggle or show/hide *and* start a timer in one
press: the key shows `m:ss` and a bar filling the bottom edge. **Press it again to
restart** — handy for "last five minutes" live counting. The timer lives on the
server, so it keeps running if you reload the deck or open it on a phone, and it
turns red at zero.

Every timed key has a **When it ends** choice:

| Key | Default | Options |
|---|---|---|
| **Scene + timer** | `nothing` | `previous` (back to whatever was live when you pressed, remembered across restarts), `another` + a scene dropdown |
| **Source + timer** | `revert` | `revert` puts the source back how it was (show 30s → hide), `nothing` leaves it |
| **Filter + timer** | `nothing` | `revert` switches the filter back, `nothing` leaves it |

The countdown reaches `0:00` exactly (and the bar empties) rather than stopping a
second short.

## PTZ cameras (instead of the PTZOptics plugin)

**Up to five cameras**, each with its own address, protocol and ports, set up in
**PTZ** in the configurator. Every PTZ key has a **Camera (1–5)** field, and each
key is worth a small **CAM n** label (top-left of the key, still visible in kiosk
mode) so you can tell at a glance which camera a row of keys drives.

MEDIA: docs/shot-cameras.png

Keys are single-purpose verbs: *PTZ: Preset 3*, *PTZ: Move left*, *PTZ: Zoom in*.

Two transports, both built in:

| Protocol | Use when | Notes |
|---|---|---|
| **VISCA over IP** (UDP 52381) | most PTZ cameras | enable "VISCA over IP" in the camera's web UI |
| **PTZOptics HTTP CGI** (port 80) | PTZOptics G2/G3 | `http://<ip>/cgi-bin/ptzctrl.cgi`, works out of the box |

**Auto tracking** uses the camera's web API (`post_image_value&autotrack&2` on,
`&3` off) because PTZOptics only documents it there — even when movement is going
over VISCA, set **Web port** (default 80) so those calls can reach the camera's web
UI. *toggle* remembers the last state it set; note the camera recalls preset 0 when
tracking is switched on, and forces exposure compensation to −3.

**Exposure compensation** moves one step per press: over VISCA it sends the native
step commands (`81 01 04 0E 02/03/00 FF`); over HTTP it reads the camera's `bright`
level, moves it, and writes it back (range 0–14, so the keys clamp at the ends
instead of failing). Reset returns it to 7.

**Test camera** in that panel sends a real inquiry (VISCA pan/tilt-position) or a
`get_imageattr` request and reports what answered. Move and zoom keys are **press-and-hold** by default: the camera starts moving
on key-down and stops on key-up, so you pan by feel instead of guessing
durations. Switch the key's *Mode* to `nudge` for a fixed step.

A held key can't leave a camera drifting: key-up always sends a stop, the deck
releases everything it holds if the tab loses focus or is hidden (which is what
happens when an OBS dock is closed), and the server arms a 20-second watchdog
in case the browser never comes back.

## Plugins

webdeck finds `*.sdPlugin` bundles in the Stream Deck app's own folder, so
plugins you already installed appear with no copying:

```
~/Library/Application Support/com.elgato.StreamDeck/Plugins
~/AppData/Roaming/Elgato/StreamDeck/Plugins
~/.local/share/com.elgato.StreamDeck/Plugins
./plugins
~/.webdeck/plugins
```

plus `--plugin-dir <dir>` (repeatable). Plugins are launched the way the real app
launches them (`-port -pluginUUID -registerEvent -info`), speak the same
WebSocket protocol, and their property inspectors load in an iframe with
`connectElgatoStreamDeckSocket()` injected.

```bash
python3 -m webdeck plugins     # what was found, with action UUIDs
```

Manifests are read in whatever encoding the author saved them in (UTF-8 with or
without BOM, UTF-16/32, cp1251, cp1252). A bundle that still cannot be parsed is
skipped — never fatal — and reported with the reason and a hex preview:

```
[plugins] skipping Empty.sdPlugin: …/manifest.json: manifest is empty (0 bytes)
[plugins] skipping Bad.sdPlugin:   …/manifest.json: not valid JSON in any known
          encoding (…); first bytes: 00 01 02 6e 6f 74 20 6a 73 6f 6e
```

**Marketplace plugins ship a binary manifest.** Some bundles (OBS Studio,
PTZOptics Control, …) have a `manifest.json` that starts with the bytes
`ELGATO` — a container, not JSON, and its payload may be encrypted. webdeck
detects that and says so instead of failing to parse. Two ways to fix it:

```bash
# 1. best: read the plain JSON out of the plugin's own installer (.streamDeckPlugin
#    is just a zip) and drop it next to the binary one as a sidecar
python3 -m webdeck manifest ~/Downloads/com.elgato.obsstudio.streamDeckPlugin \
        --write --into "$HOME/Library/Application Support/com.elgato.StreamDeck/Plugins/com.elgato.obsstudio.sdPlugin"

# 2. or inspect what we can recover from the container itself
python3 -m webdeck manifest <path/to/plugin.sdPlugin>
```

A `manifest.webdeck.json` in the bundle always wins over `manifest.json`, so the
original install stays untouched. If neither works (encrypted payload and no
installer), the plugin simply doesn't load — its keys stay as placeholders.

If a bundle is skipped, `python3 -m webdeck plugins` lists it under
“skipped (unreadable)”; paste that line (the hex helps) and the reader gets
extended.

## Options

```
python3 -m webdeck run [--host 127.0.0.1] [--port 8090] [--ws-port 8091]
                       [--token SECRET] [--config PATH] [--plugin-dir DIR]
                       [--open] [-v]
python3 -m webdeck decks | plugins | actions | manifest | doctor | selftest
python3 -m webdeck import FILE [--name N] [--path P] [--dry-run]
```

## Use it from your phone or another machine

```bash
python3 -m webdeck run --host 0.0.0.0 --token "$(python3 -c 'import secrets;print(secrets.token_urlsafe(12))')"
```

It prints the addresses you can actually open, LAN IP first (never `0.0.0.0`):

```
[webdeck] open this on your phone / another machine:
[webdeck] UI           http://192.168.1.20:8090/?t=<token>
[webdeck]              http://127.0.0.1:8090/?t=<token> (this machine)
```

Open the LAN one once and it sets a cookie. **Always pass `--token` when binding to `0.0.0.0`**: a `Run command` key
is code execution for anyone who can load the page. Local plugin processes and
same-machine browsers are exempt (they're loopback); remote browsers aren't.
`webdeck doctor --host 0.0.0.0` warns if you forget.

Keys resize to the viewport (52–104 px), so a phone in landscape is a usable
deck. Plain HTTP on the LAN, no TLS — trusted networks only.

## Config file

`~/.webdeck/profiles.json`, plain JSON:

```json
{
  "version": 2,
  "settings": { "obs": { "host": "127.0.0.1", "port": 4455, "password": "…" } },
  "decks": [
    { "id": "a1b2", "name": "Streaming", "path": "streaming",
      "grid": { "cols": 5, "rows": 3 },
      "pages": [ { "name": "Live", "keys": [ … ] } ] }
  ]
}
```

A key is `{"kind": "builtin"|"plugin"|"folder"|"multi", …}` — folders carry a
`keys` array of the same shape, multi-actions carry `steps`. v1 configs (pages at
the top level) are migrated automatically on load.

## How it works

```
browser ──HTTP──▶ webdeck HTTP  (picker, deck, configurator, /api, /pi, assets)
   ▲                  │
   └──WebSocket───────┤  per-client deck state + navigation hints
                      ├─▶ plugin processes (node) via the Stream Deck WS protocol
                      └─▶ runtime: decks, pages, folders, multi, action execution
                              └─▶ built-ins (shell, osascript, obs-websocket)
```

`webdeck/ws.py` is a hand-rolled RFC 6455 implementation (server + client, the
client also being the OBS transport), `webdeck/plugins.py` is the plugin host,
`webdeck/importer.py` the profile importer.

## Also in this repo

[`linuxdrive/`](linuxdrive/README.md) is a separate Windows app that reads ext2/3/4 drives.

## Limits

* Keys only — no dials/touch-strip UI, so `Stream Deck +` plugins only get their
  key actions.
* One action per key (multi-actions are the way to chain).
* No drag-and-drop of `.streamDeckProfile` onto a key; import creates a deck.
* Plugin installs are folder copies, not the plugin store.
* Plugin `willAppear` fires when a key is added or its deck shown, not at launch.

## Tests

```bash
python3 -m webdeck selftest      # 180 tests, ~40s
```

Coverage: WebSocket framing/handshake/fragmentation, plugin manifests in odd
encodings (UTF-8/16/32, cp1251) including Elgato's binary `ELGATO` container and
sidecar overrides, a **real Node plugin** end-to-end (press → setTitle/setImage → PI
push), every OBS operation plus a fake obs-websocket server, the settings API
(password masking, `__clear__`), multi-deck CRUD and routing, folders (nested
two deep, back navigation, state), multi-actions (order, delays, plugin steps),
profile import in all three manifest shapes (zip, directory, bare JSON, folders,
multi-actions, hotkeys, unmapped ids), token auth for LAN use, and the HTTP API.

### Not verified yet

* Import against a profile exported by *your* Stream Deck app — the parser
  handles the three manifest shapes seen in the wild, but Elgato's exports vary;
  `--dry-run` / `/api/import/dump` are there to close that gap in one round trip.
* macOS-only built-ins (`osascript` media/volume/keystroke, `open -a`) were
  exercised on their Linux fallbacks.
* OBS actions against a real OBS instance (protocol-accurate fake only).
