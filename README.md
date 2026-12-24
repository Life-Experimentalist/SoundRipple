# <img src="logo.svg" alt="" width="36" height="36" align="top"> SoundRipple

[![Latest release](https://img.shields.io/github/v/release/Life-Experimentalist/SoundRipple)](https://github.com/Life-Experimentalist/SoundRipple/releases/latest)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
![Android 10+](https://img.shields.io/badge/Android-10%2B-3ddc84)
![Windows](https://img.shields.io/badge/Windows-desktop%20app-0078d4)

Play your Android phone's or Windows PC's sound on AirPlay speakers (HomePod, Apple TV and other AirPlay receivers), with no Apple device in between.

[Website](https://life-experimentalist.github.io/SoundRipple/) · [Install](docs/INSTALL.md) · [Relay setup](docs/SETUP.md) · [FAQ](docs/FAQ.md) · [Releases](https://github.com/Life-Experimentalist/SoundRipple/releases)

```
phone / PC  --WebSocket, raw audio-->  relay  --AirPlay-->  speakers
Windows PC ("This PC" mode)  ----------AirPlay----------->  speakers
Android ("This phone" mode)  ----------AirPlay----------->  speakers
```

The relay is a small Python program that runs on any machine on the same network as the speakers: a Raspberry Pi, a mini PC, a NAS, a home server, or the PC you are casting from. The phone or PC only needs to reach the relay's address.

Neither app needs a separate relay when it is on the same network as the speakers, because each can run the relay code inside itself. The Windows app calls this This PC mode (see [windows/README.md](windows/README.md)); in its default Auto mode it uses your relay when one answers and This PC otherwise. The Android app calls it This phone (no relay).

## Why run a relay?

If one phone or PC on the same Wi-Fi as the speakers is all you have, you do not need one. A relay is a small always-on box next to the speakers, and it helps when:

- Your phone or PC is on another network, VLAN or guest Wi-Fi. The built-in modes need to be on the speakers' network. With a relay you only need to reach the relay, directly or over your own VPN.
- Several people or devices cast. They share one relay, which decides who plays on each speaker. This has been tested with fakes, not yet with two real devices taking turns.
- A speaker asks for a pairing code. You pair once on the relay instead of on every device. (A paired Apple TV has not played sound here yet.)

## Status

Early software. A solid list of what has and has not been tried is on the [website](https://life-experimentalist.github.io/SoundRipple/#tried). In short:

- An Android phone casting to HomePods, both through a relay and in This phone mode, has been used on real hardware.
- The Windows app is covered by automated tests, with no listening test on record.
- Pairing an Apple TV from the Android app has only been tried with fakes, and a paired Apple TV has not yet played sound here.

This phone mode runs the relay code inside the app with Python ([Chaquopy](https://chaquo.com/chaquopy/)) and pyatv 0.16.1, which is older than the version the relay uses. A speaker that needs pairing can be paired from the speaker list: tap it and type the code it shows. HomePods need no pairing. Building the app needs Python 3.13 on the build machine and a network connection, and it installs only on 64-bit ARM phones.

## Install the apps

Windows, one line in PowerShell:

```powershell
irm https://github.com/Life-Experimentalist/SoundRipple/releases/latest/download/install.ps1 | iex
```

Android has no published APK yet, so build it from `android/` with Android Studio. [docs/INSTALL.md](docs/INSTALL.md) covers installing, updating and what Windows or Android may warn about.

## Pieces

- `relay/`: the relay (Python 3.11 or newer, uses pyatv).
- `android/`: Android app (Android 10 or newer, 64-bit ARM). Captures other apps' audio with the system capture API and sends it through a relay or straight to the speakers.
- `windows/`: Windows app, sends what the PC is playing, straight to the speakers or through a relay.
- `deploy/install.sh`: installs the relay as a service on a Debian or Ubuntu machine.
- `install.ps1` and `tools/make_release.py`: install and update the Windows app from a release.

## Run the relay

New to this? [docs/SETUP.md](docs/SETUP.md) goes through it in plain steps. For help from Claude, there is a skill in [skills/soundripple-relay-setup](skills/soundripple-relay-setup/SKILL.md).

```bash
cd relay
uv run python relay.py --list                       # show the AirPlay speakers on the network
uv run python relay.py --target "Living Room" --token CHOOSE_A_LONG_SECRET
```

Useful options: `--target` (repeat for several speakers; used when a client does not pick any), `--volume 20`, `--port 8765`, `--latency-ms 200`. The token can also be set with `SOUNDRIPPLE_TOKEN`.

The token must be at least 16 characters. The relay refuses to start with a shorter one and says so. `uv run python -c "import secrets; print(secrets.token_urlsafe(32))"` makes a good one. A source address that sends 10 wrong tokens within a minute is refused for 5 minutes, even with the right token, and the relay logs only that address and the count, never a token. A relay behind a proxy on the same computer (cloudflared, for example) sees the proxy as the sender, so it reads the real address from the `CF-Connecting-IP` or `X-Forwarded-For` header, and without one all clients behind the proxy share one limit.

For encryption, give the relay a certificate with `--tls-cert cert.pem --tls-key key.pem` (or `SOUNDRIPPLE_TLS_CERT` and `SOUNDRIPPLE_TLS_KEY`). It then serves `wss://` instead of `ws://`, and `--show-setup` prints `wss://` lines. Give both files or neither. The certificate has to be one the phone trusts and has to match the name in the address, so a self-signed one will not work unless you install it on the phone. Without these options the relay serves plain `ws://`, as before.

`relay.py --show-setup` prints the address lines to paste into an app, then exits. It looks for your home network or hotspot, Tailscale or Headscale, Cloudflare WARP (Zero Trust only), WireGuard, ZeroTier, NetBird and other VPNs, and lists the home line first. A listed line has not been proven reachable from your phone. The lines include your secret token. It takes the token from `--token`, `SOUNDRIPPLE_TOKEN` or a `relay.env` next to `relay.py`; add `--port` if the relay does not use 8765. The relay announces itself on the home network over mDNS as `_soundripple._tcp.local.`, without the token, so the apps can find it; `--no-advertise` turns that off. `--lan-address IP` sets the address for both when the ones found are not right.

Some receivers, an Apple TV for example, refuse a stream until you pair once with a code shown on their screen:

```bash
uv run python pair.py "Receiver name" airplay
```

Type the code into `pair_pin.txt` next to `pair.py` when the TV shows it. The result is saved in `relay/credentials.json`. Keep that file private. Whether a receiver asks for this depends on the receiver and its AirPlay settings. Whether changing those settings removes the need to pair has not been tried here.

### As a service

On a Debian or Ubuntu machine:

```bash
bash deploy/install.sh --target "Living Room" --volume 20
```

It creates `~/soundripple`, a Python environment, a generated token in `relay.env` and a systemd service named `soundripple`. The token is printed at the end. Add `--user` to install it as a user service, which needs no `sudo` (the script tells you if one `sudo` command is still needed to keep it running after logout).

### If the relay machine has a firewall

A firewall that drops incoming traffic by default will stop the relay, and the symptoms are an app that times out or speakers that go missing. `deploy/install.sh` does not change the firewall. Allow:

- TCP on the relay port (8765 unless you changed it) from the devices that cast to it.
- UDP from your speakers. AirPlay speakers send timing and control packets back to the relay. By default those ports are picked at random for each session. To keep the rule narrow, give the relay a fixed range with `--udp-ports 6100-6115` (also accepted by `deploy/install.sh`), two ports for each speaker playing at once, and allow only that range. Some discovery replies may also arrive on random ports. Limit the rule to your home network.

Test from a second device. A check run on the relay machine itself goes around the firewall. Tried behind a Debian nftables firewall with a HomePod: with only the TCP port open the speaker never answered the setup request, and the stream started once the UDP range was allowed too. The part about discovery replies has not been tested.

## Use the apps

This section is about casting through a relay. For the Android app without one, see This phone mode near the top. For the Windows app without one, see [windows/README.md](windows/README.md).

Give the app the relay's address, one per line, tried in order:

```
ws://HOME_ADDRESS:8765/?token=YOUR_TOKEN
ws://relay.your-tailnet.ts.net:8765/?token=YOUR_TOKEN
```

Put the address on your home network first. At home it answers straight away. Away from home it fails fast and the next line is tried, which can be any route that reaches the relay (see below, private routes recommended). The app does not care how the address works, only that it is `ws://` or `wss://`.

The Speakers button asks the relay which AirPlay receivers it sees and lets you tick any number. With none ticked the relay's own `--target` speakers play.

Several phones and PCs can be connected to one relay at once, and the relay decides who plays on each speaker. A device that starts playing gets a free speaker straight away, and also one whose device has been silent for a few seconds. A speaker that someone else is playing on moves only after about three seconds of continuous sound from the new device, so a notification or a short ding does not cut off your music. Gaps of up to a second still count as continuous. The new device is heard a couple of seconds after that, while the speaker connection is set up again. The device that lost the speaker does not take it back while it keeps playing. It gets it again when the other one has been silent for a few seconds, or, if you pause it and play again, after about three seconds of sound. A speaker stays connected through a pause, so playing again starts without a new connection, and if nobody plays for five minutes the relay lets it go. Devices using different speakers never affect each other. The app says when another device is playing on a speaker you chose, and also when the relay cannot reach a speaker and is retrying. Something can also take a speaker without going through the relay, such as an iPhone playing to it directly. If the speaker then closes the relay's connection, the relay leaves it alone and the app says it stopped taking the audio; pause for 5 seconds and play again to take it back. This part has not been tried with a real speaker, and a speaker that keeps the connection open while playing something else would not be noticed.

This only works between devices that use the same relay. The Windows app's This PC mode and the Android app's This phone mode each run their own relay inside the app, which does not know what another relay is doing.

AirPlay discovery sometimes misses a speaker for a moment. The relay scans again before giving up and remembers speakers it saw in the last 10 minutes.

On Android, the cast does not send audio over mobile data or metered Wi-Fi until you switch on "Allow casting on mobile data". If Data Saver restricts the app, the cast also waits on metered networks. A waiting cast says why and carries on by itself when the network is allowed. This is not a strict data block: fetching the speaker list is not held back, a little audio may go out in the moment before Android reports that Wi-Fi dropped, and if the app cannot tell what the network is, it lets the cast run. There is also a Quick Settings tile named SoundRipple, which you add from the panel's edit screen. It shows what the cast is doing, stops it with a tap (also from the lock screen), or opens the app to start one. Android still asks for screen capture permission at each start. Neither the mobile data switch nor the tile has been tried on a phone yet.

## Reaching the relay from outside

Only the WebSocket needs to travel between networks. The AirPlay traffic stays on the relay's home network.

Keep the relay private: reach it over your own network, so there is nothing on the public internet for anyone to probe.

- Tailscale or Headscale on the relay machine and on the phone or PC: use the relay's tailnet name or address.
- WireGuard, ZeroTier or another VPN into your home network.
- A Cloudflare WARP private network: a Cloudflare Tunnel that routes the relay's private IP address to your enrolled WARP devices, with no public hostname. Check that your WARP split tunnel settings send that address through WARP.

Android runs one VPN at a time, so pick the one the phone can keep on when you are away.

A public hostname or a port forward also works, but then the token is the only thing between the internet and your speakers, so it is not recommended. If you do it anyway, use `wss://`, a long random token and access control in front (the apps accept a Cloudflare Access client ID and secret).

Plain `ws://` is not encrypted. Over a VPN the VPN encrypts it. On your home network, anyone who can watch that traffic can read the token and the audio.

## Latency

AirPlay receivers buffer on their own, so a floor of roughly a quarter of a second remains. The relay announces 200 ms, keeps at most 150 ms queued and waits for 80 ms of audio before starting. All three can be changed (`--latency-ms`, `--buffer-ms`, `--prebuffer-ms`).

A client can also choose its own delay, from 100 to 2000 ms, with `&delay=N` in the address or the delay setting in an app that has one. If the sound stutters, raise it. The number is what the relay announces to the speaker; the relay's own queue grows with it (it waits for 0.4 times the delay, between 40 and 600 ms, and keeps at most 70 ms more than that), so at 200 you get the defaults above. A client's delay replaces the three relay options for that client only. Changing it while playing restarts the speaker connection, so expect a gap of a couple of seconds. Values under 200 have not been tried, and pyatv announces 250 ms as the least it supports.

## Limits

- Several speakers play at once but are not sample-accurate with each other.
- Some apps mark their audio as not capturable. Android then delivers silence for them.
- The phone's own speaker keeps playing unless you silence it (the app has a switch for this, which turns the phone's media volume down to one step).

## License

Apache License 2.0, see [LICENSE](LICENSE). The libraries SoundRipple uses keep their own licenses.
