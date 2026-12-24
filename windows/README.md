# SoundRipple for Windows

A small desktop app that plays the sound of your PC on AirPlay speakers. The "Send through" switch picks one of three modes:

- **Auto** (what a fresh install starts in): uses your relay when one answers, and This PC otherwise (see below).
- **This PC**: the app sends AirPlay itself, so no separate relay has to be installed or running. The PC and the speakers must be on the same network.
- **Relay**: the app sends the sound to a SoundRipple relay on another computer, which plays it on the speakers. Use it when this PC cannot reach them itself, or so that your devices take turns on the speakers.

In every mode the app captures audio, sends it as raw 16 bit PCM (44100 Hz, stereo) over a WebSocket, and reconnects by itself when the link drops. When this PC sends the sound, the other end of that WebSocket is the relay code (`..\relay`) running inside the app. It listens only on 127.0.0.1, on a port picked at random, and asks for a token made fresh each run.

Settings saved before there was a mode setting open in Auto. A mode you have already saved is kept.

The window is a local web page (the `ui` folder: HTML, CSS and JavaScript, no build step) shown with pywebview, which uses the Edge WebView2 runtime that comes with Windows 11. The look follows [Cloudflare Kumo](https://github.com/cloudflare/kumo): its colour tokens, radii and component shapes, written as plain CSS variables. Light and dark follow Windows, and a System / Light / Dark switch in the header overrides that.

## Files

- `soundripple_win.py`: starts the window.
- `api.py`: what the page calls (start, stop, status, speakers, pairing, settings).
- `tray.py`: the tray icon, its menu, and what closing the window does.
- `single.py`: keeps it to one running copy.
- `engine.py`: this PC sending. Runs the relay inside the app and handles pairing.
- `client.py`: the network side (addresses, reconnect, speakers fetch, settings file).
- `capture.py`: WASAPI loopback capture and resampling.
- `ui\`: `index.html`, `style.css`, `app.js`, and the generated `logo.svg` and `icon.ico`.
- `make_icon.py`: makes those two from `..\logo.svg`.

## Install

To use the app without building anything, install it from a release: see [docs/INSTALL.md](../docs/INSTALL.md). That also covers automatic updates and Windows warnings. The sections below are for running it from the source.

## Run

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

    uv run soundripple_win.py

uv installs the dependencies (numpy, pyatv, pyaudiowpatch, pywebview, soxr, srptools, websockets) on the first run. When run from source, `engine.py` loads the relay from `..\relay`, so keep the two folders next to each other.

## Build a single exe

    powershell -ExecutionPolicy Bypass -File build.ps1

This produces `dist\SoundRipple.exe`, a windowed exe with no console. The `ui` folder, pywebview and the relay code are bundled into it, and `ui\icon.ico` is the exe's icon (the window uses it too).

The logo is `logo.svg` in the folder above. After changing it, run `uv run python make_icon.py` before building. It draws the icon with Microsoft Edge in the background. A test fails while `ui\logo.svg` differs from the original.

## Auto: relay or This PC

Two copies of SoundRipple can only take turns on a speaker when both send through the same relay. The relay inside this app is a second relay: it knows nothing about a relay on another machine, or about the one inside another copy. So when you have a relay, Auto sends through it, and the relay settles who plays, for example between your phone and this PC.

Auto looks when you press "Start casting" or "Choose speakers". It tries the relay addresses in order, allowing 3 seconds for each:

- An address answers and accepts the token: the app sends through the relay. An address that connects but then takes more than 3 seconds to reply counts too, because a relay turns a wrong token away at once and is slower only while it scans for speakers.
- An address rejects the token (HTTP 401) or refuses with HTTP 403 (check the Cloudflare Access settings): the app shows that error and stops there. It does not try the next address or fall back to This PC.
- Anything else counts as no answer: no connection, a failed secure connection, a dropped or unreadable reply, or another HTTP status such as a gateway error or a redirect to a login page. The next address is tried.
- No addresses are set, or none answers: this PC sends the sound. At least one speaker then has to be chosen.

The line under the status says which way is in use, for example "Using the relay at host:port" or "Using This PC (no relay answered)". A running cast stays on the way it started with. If the relay drops mid cast, the app keeps retrying the relay and does not switch to This PC; press Stop and Start to look again. A badly written address is reported as an error.

**Limit:** two copies that both use This PC cannot see each other. Neither can a copy that fell back to This PC because the relay was briefly unreachable, while another device is using the relay. If the line says This PC and you expected your relay, press Stop, check the relay and start again. What the speakers do when two senders collide like this has not been tested.

## Delay

The "Delay" slider sets how much sound is held back before the speakers play it, from 100 to 2000 ms in steps of 50. It starts at 200 and the app remembers it. A higher value means fewer stutters but the sound lags more, so raise it if you hear dropouts. Below 200 is untested.

You can move it while casting. The value is sent when you let go, and the speakers restart, which leaves a gap of a couple of seconds. It works the same way with This PC and with a relay. This app always sends its delay, so a relay's own latency options (see "Latency" in the main README) do not apply to it.

## Cast from this PC

1. Switch "Send through" to "This PC". (Auto does the same when no relay is set or none answers.)
2. Pick an audio source. The first entry follows whatever output device Windows is using; you can also pin one device.
3. Press "Choose speakers", tick one or more and press Save. At least one speaker has to be chosen; there is no relay default in this mode.
4. Press "Start casting".

The app starts looking for speakers as soon as it opens in this mode, or in Auto with no relay address set. If one is missing from the list, wait a few seconds and press "Choose speakers" again. The status line shows the speaker names instead of a relay address.

## Pair an Apple TV

Some receivers, an Apple TV for example, refuse a stream until you pair once with a code they show on screen. When this PC is the sender, the speaker list marks them "needs pairing" and gives them a "Pair" button:

1. Press "Pair" and wait for the receiver to show its code.
2. Type the code and press "Confirm" (or Enter). A paired speaker is ticked for you.
3. Press Save.

If the code is not accepted, press "Pair" again to get a new one. A receiver that does not show a code cannot be paired from the app.

The credentials are saved to `%APPDATA%\SoundRipple\credentials.json` and used again on later runs. The file is plain text, so keep it private. Pairing done here covers only this PC as the sender. When the list comes from a relay it says "needs pairing on the relay", and you pair on the relay machine (see the main README).

## Cast through a relay

Leave "Send through" on "Auto", or switch it to "Relay" to use only the relay and never fall back to This PC. Then:

1. Type one relay address per line in "Relay addresses", for example `ws://home-address:port/?token=YOUR_TOKEN`. The addresses are tried in order, so put private routes first: the relay's address on your home network, then its address on your own private network such as Tailscale or WARP. Each one gets 3 seconds to connect, and after a full round without success the client waits 3 seconds and starts again from the top.
2. If the relay sits behind Cloudflare Access, open "Advanced" and enter the client id and secret. They are sent as `CF-Access-Client-Id` and `CF-Access-Client-Secret` headers on every address.
3. Pick an audio source. The first entry follows whatever output device Windows is using; you can also pin one device.
4. Press "Choose speakers" to ask the relay which AirPlay speakers it can see and tick the ones to play on. With nothing chosen the relay plays on the speakers it was started with ("Relay default").
5. Press "Start casting".

The status line never shows the token; for a relay it shows only host and port (the address box shows what you typed). If the relay rejects the token or finds none of the chosen speakers, the client stops and says so instead of retrying. When another device takes the speakers, the client stays connected and shows a notice (see below). After 3 seconds of digital silence it stops sending and shows "nothing playing", and it resumes when sound returns. The settings fields are locked while casting.

## Set up your phone

The "Set up your phone" card shows what to type into the phone app to use the same relay as this PC. It lists the host and port of each saved relay address. "Show address and token" reveals the whole line and the token, with copy buttons. The line holds the token, so treat it like a password. The card also tells where to find these on the relay computer.

This PC mode cannot serve a phone: the relay inside the app listens only on 127.0.0.1 and makes a new token each run. The card says so, and the app does not open it to the network. There is no QR code.

## Speaker notices

The relay (with This PC, the one inside the app) reports speakers it cannot play on right now, and the status line turns into an amber banner with their names: "Another device is playing on NAME" when another client is using a speaker, or "Cannot reach NAME, retrying" when its AirPlay session failed. The banner stays until the relay reports that all is well, the connection drops or you press Stop. The relay checks about once a second, also while the PC is silent.

A free speaker, or one whose client has been silent for a few seconds, is yours as soon as you play. While another device is actively playing on it, the speaker moves to this PC only after about 3 seconds of sound from the PC, so a short notification does not cut off music. The banner can therefore appear and then clear a few seconds later. The exception: if this PC had the speaker and another device took it over, the PC does not get it back while it keeps playing. With This PC, this app is the only one using the relay inside it, so the "Another device" notice does not come up there.

## Volume

Audio is captured before the Windows volume control, so the Windows volume slider does not change how loud the speakers are. Use the speakers' own volume.

## Tray icon

While the app is open it has an icon next to the clock (Windows may keep it behind the arrow there). Pointing at it shows the status. A left click opens the window. A right click gives a menu with the status, Start or Stop casting, a tick for each speaker, Open SoundRipple and Quit.

The speakers in the menu are the ones from the last list the app fetched, plus any that are chosen. Press "Choose speakers" in the window once to fill it. They can only be changed while nothing is casting. Start casting in the menu uses the saved settings, and opens the window if it cannot start.

Two settings under "This app", both off at first:

- **Keep running in the tray when the window is closed.** Close then hides the window and a cast carries on. Quit in the tray menu ends the app.
- **Start minimised to tray.** The app opens with only the icon. It needs the first setting.

SoundRipple does not start itself when you sign in to Windows.

Only one copy runs at a time. Starting it again opens the window of the copy that is already running, also when that one is in the tray. The two find each other through a named object inside your Windows session, so nothing is opened on the network.

## Closing the window

Unless the first setting above is on, closing the window stops casting and ends the app. Quit in the tray menu does the same, and so do signing out, shutting down and ending the app from Task Manager, whatever the settings say. When this PC is the sender, the app first waits, for up to 3 seconds, for its AirPlay sessions to end.

## Settings

Saved to `%APPDATA%\SoundRipple\settings.json`: the mode, addresses, Cloudflare id and secret, chosen speakers, audio source, delay, colour theme, the two tray settings and the last speaker list (for the tray menu). A delay outside 100 to 2000 or between two steps is corrected to an allowed value, and one that is not a number becomes 200. The chosen speakers are one list shared by all modes. The file is plain text, so treat it as private. Apple TV pairing credentials are in `credentials.json` in the same folder.

## Version

The version shown next to the subtitle is `VERSION` in `api.py`. The Windows app, the Android app and the relay share one version number. To raise it, change `VERSION` in `api.py` and `relay.py`, `version` in both `pyproject.toml` files, and `versionName` in `android/app/build.gradle` (a test checks these agree), and raise `versionCode` too.

## Tests

The tests run against a mock relay and the app's own engine on localhost. They need no audio device, separate relay or speaker; the tests that would scan or pair use fakes instead.

    uv run --with pytest python -m pytest tests -q
