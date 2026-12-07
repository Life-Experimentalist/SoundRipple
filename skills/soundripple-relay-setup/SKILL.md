---
name: soundripple-relay-setup
description: Guide someone who does not code through setting up a SoundRipple relay, so a phone or PC can play on AirPlay speakers. Use when asked to install or fix a SoundRipple relay, or to connect the SoundRipple app to one.
license: Apache-2.0
---

# Set up a SoundRipple relay

The user may not know what a terminal is. Give one step at a time, say what it does in plain words, and wait for the result. `docs/SETUP.md` in the SoundRipple folder has the user-facing steps and the troubleshooting table. `deploy/install.sh` and `relay/relay.py` are the source of truth: read them before giving a command that is not written here or in that document.

## Rules

1. Ask before installing anything. That includes the installer, uv, Python and any system package. Say what will change and wait for a yes.
2. Ask before touching a firewall. Show the exact rule or command, say what it opens and to whom, and wait for a yes. Never disable a firewall, flush its rules or restart it to test something. Keep rules limited to the home network. The same goes for restarting or changing other services.
3. Keep the relay private. No public hostname, no router port forward, no public tunnel. For use away from home, use a private VPN (step 8). If the user asks for public access anyway, explain that the token would then be the only thing protecting the speakers, and advise against it.
4. Never handle the token. Never repeat it, or any line containing it, in chat. Do not ask the user to paste it. Do not open or print `relay.env`, `credentials.json`, `devices.json` or the app's settings file, and do not run commands that would show them.
5. The user runs the two commands that print the token, in their own terminal, not through your tools: `deploy/install.sh` (prints it near the end) and `relay.py --show-setup`. Tell them not to paste that output back. Ask only whether it worked, or for an error message with any token removed. Do not work around the refusal that `--show-setup` gives when its output is not a terminal window.
6. If the user pastes a token anyway, do not quote it. Tell them it is now in the chat history and how to replace it: delete `~/soundripple/relay.env`, run the installer again with the same options (it makes a new token), then update every app. For a relay started by hand, make a new token and restart it with that one.
7. VPN and tunnel secrets are handled like the token: never read, print or ask for tunnel credential files, tunnel tokens, Cloudflare API tokens or Tailscale auth keys. Ask before installing Tailscale or cloudflared, and before any change to a VPN or Cloudflare account.

## Steps

### 1. Find out whether a relay is needed

Ask what they cast from, and whether they also want to cast away from home (if so, step 8 is part of the setup). The Windows app works without a separate relay when the PC is on the same network as the speakers: choose "This PC" under "Send through" and stop here. The Android app can also work without one ("This phone (no relay)"), on the same network as the speakers. That mode is new, playing sound from it is not confirmed, and pairing a speaker that asks for a code has only been tried with fakes, never on a real phone or TV.

### 2. Find the relay computer

It must stay on and be on the same network as the speakers. The installer is for Debian or Ubuntu and needs Python 3.11 or newer (`python3 --version`) and a copy of the SoundRipple folder. For another system, use "Running it by hand" in `docs/SETUP.md`, which needs uv.

Check whether a relay is already installed before installing: look for the `~/soundripple` folder and run `systemctl status soundripple` or `systemctl --user status soundripple`. Running the installer again keeps the token but replaces the service settings, so find the current options first. The service's `ExecStart` line (`systemctl cat soundripple`, or `systemctl --user cat soundripple`) shows them. In a service made by the installer it holds no token. If the service was made another way, its command line may include `--token`, which `status` and `cat` would print, so have the user look themselves.

### 3. Install

Explain that the installer creates `~/soundripple`, downloads Python packages into it, makes a token if there is none, and creates, enables and starts a service named `soundripple`. By default it uses `sudo` for the service. With `--user` it makes a user service instead, and may ask for one `sudo` command to keep it running after logout.

After they agree, have them run it themselves from the SoundRipple folder, as their normal user:

```bash
bash deploy/install.sh
```

Options: `--target "NAME"` (repeatable, the speakers used when the app picks none), `--volume 1-100` (default 20), `--port N` (default 8765), `--user`, `--udp-ports FIRST-LAST`.

### 4. Check the speakers

This prints no secret:

```bash
~/soundripple/.venv/bin/python ~/soundripple/relay.py --list
```

If speakers are missing, check the power, the network and the firewall. If a receiver needs pairing (an Apple TV for example), follow "Apple TV and pairing" in `docs/SETUP.md`. The saved result is a secret file.

### 5. Firewall, only if needed

If the app times out or speakers go missing, find out whether a firewall is active and which one. Looking may need `sudo`, so say why first. The relay needs TCP on its port from the casting devices, and UDP from the speakers. A fixed range set with `--udp-ports 6100-6115` (two ports per speaker playing at once) keeps the UDP rule narrow. Whether speaker discovery needs further ports has not been tested. Follow rule 2. Test from a second device, because a test on the relay computer goes around the firewall.

### 6. Connect the app

Ask the user to run this in their own terminal, adding `--port N` if the service does not use 8765:

```bash
~/soundripple/.venv/bin/python ~/soundripple/relay.py --show-setup
```

It lists what it found (home network or hotspot, then VPNs such as Tailscale, Headscale or Cloudflare WARP on Zero Trust). They copy all the address lines into the app's "Relay addresses" box, choose speakers and press "Start casting". The app tries the lines from the top. A listed line is not proof that the phone can reach it: for each way they want to use, have them open `http://ADDRESS:8765/devices` on the phone, without the token, and look for `bad token`. A typed VPN address has worked from a phone on one VPN. The other VPNs have not been tried. If no suitable address appears, add `--lan-address THE.RIGHT.IP.ADDRESS`.

### 7. Check it works

Ask the user to play something and say whether they hear it. Do not play sound yourself. For problems, read the log with `journalctl -u soundripple -f` (add `--user` for a user service; without `-f`, `-n 100` shows the last lines and ends) and use the troubleshooting table in `docs/SETUP.md`.

An app with nothing saved, on the same Wi-Fi as the relay, joins it by itself with its own key. Tell the user this also lets anyone on that Wi-Fi use their speakers, and that `SOUNDRIPPLE_JOIN=0` in `relay.env` (then a restart) turns it off. When joining does not happen, the user gets the address and token into the app by pasting the `soundripple://setup` link from `--show-setup`.

### 8. Away from home

Do this during setup, while the user is next to the relay and can test. Use the VPN they already have. With none, follow "Tailscale" in `docs/SETUP.md` (not yet tried with SoundRipple, so say that). With Cloudflare WARP on their own Zero Trust organisation, follow [cloudflare.md](cloudflare.md).

Then, on Android, have them turn on "Allow casting on mobile data" in the app, turn Wi-Fi off, open `http://ADDRESS:8765/devices` (no token) and look for `bad token`, then cast. Do not call remote access working until they have heard sound this way.
