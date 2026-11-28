# AudioBridge for Windows

A small desktop app that plays the sound of your PC on AirPlay speakers. It works in two modes, picked with the "Send through" switch:

- **This PC** (what a fresh install starts in): the app sends AirPlay itself, so no separate relay has to be installed or running. The PC and the speakers must be on the same network.
- **Relay**: the app sends the sound to an AudioBridge relay on another computer, which plays it on the speakers. Use it when this PC cannot reach them itself, or so that your devices take turns on the speakers.

In both modes the app captures audio, sends it as raw 16 bit PCM (44100 Hz, stereo) over a WebSocket, and reconnects by itself when the link drops. In This PC mode the other end of that WebSocket is the relay code (`..\relay`) running inside the app. It listens only on 127.0.0.1, on a port picked at random, and asks for a token made fresh each run.

The relay inside the app and a separate relay do not know about each other, so they do not take turns on a speaker the way apps connected to one relay do.

Settings saved by an earlier version that have relay addresses open in Relay mode.

The window is a local web page (the `ui` folder: HTML, CSS and JavaScript, no build step) shown with pywebview, which uses the Edge WebView2 runtime that comes with Windows 11. The look follows [Cloudflare Kumo](https://github.com/cloudflare/kumo): its colour tokens, radii and component shapes, written as plain CSS variables. Light and dark follow Windows, and a System / Light / Dark switch in the header overrides that.

## Files

- `audiobridge_win.py`: starts the window.
- `api.py`: what the page calls (start, stop, status, speakers, pairing, settings).
- `engine.py`: This PC mode. Runs the relay inside the app and handles pairing.
- `client.py`: the network side (addresses, reconnect, speakers fetch, settings file).
- `capture.py`: WASAPI loopback capture and resampling.
- `ui\`: `index.html`, `style.css`, `app.js`.

## Run

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

    uv run audiobridge_win.py

uv installs the dependencies (numpy, pyatv, pyaudiowpatch, pywebview, soxr, srptools, websockets) on the first run. When run from source, `engine.py` loads the relay from `..\relay`, so keep the two folders next to each other.

## Build a single exe

    powershell -ExecutionPolicy Bypass -File build.ps1

This produces `dist\AudioBridge.exe`, a windowed exe with no console. The `ui` folder, pywebview and the relay code are bundled into it.

## Cast from this PC

1. Leave "Send through" on "This PC".
2. Pick an audio source. The first entry follows whatever output device Windows is using; you can also pin one device.
3. Press "Choose speakers", tick one or more and press Save. At least one speaker has to be chosen; there is no relay default in this mode.
4. Press "Start casting".

The app starts looking for speakers as soon as it opens in this mode. If one is missing from the list, wait a few seconds and press "Choose speakers" again. The status line shows the speaker names instead of a relay address.

## Pair an Apple TV

Some receivers, an Apple TV for example, refuse a stream until you pair once with a code they show on screen. In This PC mode the speaker list marks them "needs pairing" and gives them a "Pair" button:

1. Press "Pair" and wait for the receiver to show its code.
2. Type the code and press "Confirm" (or Enter). A paired speaker is ticked for you.
3. Press Save.

If the code is not accepted, press "Pair" again to get a new one. A receiver that does not show a code cannot be paired from the app.

The credentials are saved to `%APPDATA%\AudioBridge\credentials.json` and used again on later runs. The file is plain text, so keep it private. Pairing done here covers This PC mode only. In Relay mode the list says "needs pairing on the relay", and you pair on the relay machine (see the main README).

## Cast through a relay

Switch "Send through" to "Relay", then:

1. Type one relay address per line in "Relay addresses", for example `ws://home-address:port/?token=YOUR_TOKEN`. The addresses are tried in order, so put private routes first: the relay's address on your home network, then its address on your own private network such as Tailscale or WARP. Each one gets 3 seconds to connect, and after a full round without success the client waits 3 seconds and starts again from the top.
2. If the relay sits behind Cloudflare Access, open "Advanced" and enter the client id and secret. They are sent as `CF-Access-Client-Id` and `CF-Access-Client-Secret` headers on every address.
3. Pick an audio source. The first entry follows whatever output device Windows is using; you can also pin one device.
4. Press "Choose speakers" to ask the relay which AirPlay speakers it can see and tick the ones to play on. With nothing chosen the relay plays on the speakers it was started with ("Relay default").
5. Press "Start casting".

The status line never shows the token; for a relay it shows only host and port (the address box shows what you typed). If the relay rejects the token or finds none of the chosen speakers, the client stops and says so instead of retrying. When another device takes the speakers, the client stays connected and shows a notice (see below). After 3 seconds of digital silence it stops sending and shows "nothing playing", and it resumes when sound returns. The settings fields are locked while casting.

## Speaker notices

The relay (in This PC mode, the one inside the app) reports speakers it cannot play on right now, and the status line turns into an amber banner with their names: "Another device is playing on NAME" when another client is using a speaker, or "Cannot reach NAME, retrying" when its AirPlay session failed. The banner stays until the relay reports that all is well, the connection drops or you press Stop. The relay checks about once a second, also while the PC is silent. In This PC mode this app is the only one using the relay inside it, so the "Another device" notice does not come up there.

## Volume

Audio is captured before the Windows volume control, so the Windows volume slider does not change how loud the speakers are. Use the speakers' own volume.

## Closing the window

Closing the window stops casting. In This PC mode the app first waits, for up to 3 seconds, for its AirPlay sessions to end.

## Settings

Saved to `%APPDATA%\AudioBridge\settings.json`: the mode, addresses, Cloudflare id and secret, chosen speakers, audio source and colour theme. The chosen speakers are one list shared by both modes. The file is plain text, so treat it as private. Apple TV pairing credentials are in `credentials.json` in the same folder.

## Version

The version shown next to the subtitle is `VERSION` in `api.py`. Keep it in step with `version` in `pyproject.toml` (a test checks this).

## Tests

The tests run against a mock relay and the app's own engine on localhost. They need no audio device, separate relay or speaker; the tests that would scan or pair use fakes instead.

    uv run --with pytest python -m pytest tests -q
