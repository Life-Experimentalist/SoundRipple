# AudioBridge for Windows

A small desktop client that sends the sound your PC is playing to an AudioBridge relay, which plays it on AirPlay speakers. It does the same job as the Android app: it captures audio, sends it as raw 16 bit PCM (44100 Hz, stereo) over a WebSocket, and reconnects by itself when the link drops.

The window is a local web page (the `ui` folder: HTML, CSS and JavaScript, no build step) shown with pywebview, which uses the Edge WebView2 runtime that comes with Windows 11. The look follows [Cloudflare Kumo](https://github.com/cloudflare/kumo): its colour tokens, radii and component shapes, written as plain CSS variables. Light and dark follow Windows, and a System / Light / Dark switch in the header overrides that.

## Files

- `audiobridge_win.py`: starts the window.
- `api.py`: what the page calls (start, stop, status, speakers, settings).
- `client.py`: the network side (addresses, reconnect, speakers fetch, settings file).
- `capture.py`: WASAPI loopback capture and resampling.
- `ui\`: `index.html`, `style.css`, `app.js`.

## Run

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

    uv run audiobridge_win.py

uv installs the dependencies (numpy, pyaudiowpatch, pywebview, soxr, websockets) on the first run.

## Build a single exe

    powershell -ExecutionPolicy Bypass -File build.ps1

This produces `dist\AudioBridge.exe`, a windowed exe with no console. The `ui` folder and pywebview are bundled into it.

## Point it at a relay

1. Type one relay address per line in "Relay", for example `ws://home-address:port/?token=YOUR_TOKEN`. The addresses are tried in order, so put private routes first: the relay's address on your home network, then its address on your own private network such as Tailscale or WARP. Each one gets 3 seconds to connect, and after a full round without success the client waits 3 seconds and starts again from the top.
2. If the relay sits behind Cloudflare Access, open "Advanced" and enter the client id and secret. They are sent as `CF-Access-Client-Id` and `CF-Access-Client-Secret` headers on every address.
3. Pick an audio source. The first entry follows whatever output device Windows is using; you can also pin one device.
4. Press "Choose speakers" to ask the relay which AirPlay speakers it can see and tick the ones to play on. With nothing chosen the relay plays on the speakers it was started with ("Relay default").
5. Press "Start casting".

The token is never shown in the window; only host and port appear in the status line. If the relay rejects the token or finds none of the chosen speakers, the client stops and says so instead of retrying. When another device takes the speakers, the client stays connected and shows a notice (see below). After 3 seconds of digital silence it stops sending and shows "nothing playing", and it resumes when sound returns. The settings fields are locked while casting.

## Speaker notices

The relay reports speakers it cannot play on right now, and the status line turns into an amber banner with their names: "Another device is playing on NAME" when another client is using a speaker, or "Cannot reach NAME, retrying" when its AirPlay session failed. The banner stays until the relay reports that all is well, the connection drops or you press Stop. The relay only sends these updates while it is receiving audio, so while the PC is silent the banner can be out of date; it catches up when sound plays again.

## Volume

Audio is captured before the Windows volume control, so the Windows volume slider does not change how loud the speakers are. Use the speakers' own volume.

## Settings

Saved to `%APPDATA%\AudioBridge\settings.json`: the addresses, Cloudflare id and secret, chosen speakers, audio source and colour theme. The file is plain text, so treat it as private.

## Version

The version shown next to the subtitle is `VERSION` in `api.py`. Keep it in step with `version` in `pyproject.toml` (a test checks this).

## Tests

The tests run against a mock relay on localhost and need no audio device and no real relay.

    uv run --with pytest python -m pytest tests -q
