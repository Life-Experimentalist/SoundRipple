# How an app finds the relay over a VPN

Status: decided 7 Dec 2026. The relay side (`GET /hello`, the setup link) and the Windows side are built. Android takes the setup link only.

## The problem

At home the relay can announce itself over mDNS (`--advertise`), but mDNS is multicast and no VPN carries it: Tailscale, Headscale, WireGuard, WARP/Zero Trust, ZeroTier and NetBird all route unicast only. So away from home an app cannot "look around". It has to be told, or guess from things a VPN does expose.

## Rules

1. Discovery finds an address, never the token. The token reaches an app once, through the setup link or by hand. After that, discovery only repairs an address that moved or a saved list that no longer answers.
2. Every probe is `GET /hello`. It needs no token, so a probe can never trip the wrong-token limit, and the token is sent only to a host that answered hello.
3. A host counts as a relay when `/hello` returns `{"app": "soundripple", "kind": "relay", "protocol": N}`. A relay from before `/hello` answers 426 (it only speaks WebSocket). That is accepted from the sources below that name one specific machine (the well-known name, VPN peers), and never from a subnet sweep, where a 426 could be any WebSocket server. The token check (`/devices` with the token) still decides in the end.
4. Probes are short (about 1 s), run in parallel, and stop at the first relay.

## What an app tries, in order

1. Its saved addresses. Nothing else runs while one of them answers.
2. The well-known name `soundripple` on the relay port. It works with Tailscale MagicDNS (the short name resolves when the relay machine is called `soundripple` in the tailnet), with Headscale's MagicDNS, and with any DNS or hosts entry the user adds. It costs one lookup.
3. On a desktop with the Tailscale client (Headscale uses the same client): run `tailscale status --json`, take each online peer (`Peer.*.TailscaleIPs`, `DNSName`) and probe it on the relay port. This works for every tailnet, whatever the machine is called. The client is found only in the folders of PATH and the standard install folder, never in the current folder.
4. The small subnet of a VPN adapter (WireGuard, ZeroTier, NetBird, other tunnels): only when the adapter's network is a /24 or smaller (254 hosts at most). Bigger ranges, and the 100.64.0.0/10 range Tailscale uses, are never swept. WARP and Zero Trust give a device no subnet it could sweep, so they rely on the saved addresses (the Cloudflare route address, see docs/SETUP.md) or the name.

An app on a phone has no `tailscale` command, so it uses steps 1 and 2 plus the setup link. A later version can ask the Tailscale app's local API if that proves worth it.

Not done on purpose: asking a cloud service, a public rendezvous or any relay "registry". Nothing leaves the user's own VPN.

## The setup link

`relay.py --show-setup` prints one line above the address lines:

    soundripple://setup?v=1&token=TOKEN&tls=0&host=ADDRESS:PORT&host=ADDRESS:PORT

It carries every address the relay found on itself (home, Tailscale, WireGuard and so on) and the token, so an app that imports it has a full list in one step. `tls=1` makes the app use `wss://`. An app turns it into the same `ws://ADDRESS:PORT/?token=TOKEN` lines it stores today, so nothing else changes. The link holds the token: like the address lines it prints only to a terminal window, and must not be posted.

A QR code of the same link is left out for now. It needs a QR library on the relay for little gain, since the link can be pasted into the Windows app or opened on the phone from a message to oneself. Add it if people ask.

## Several devices on one relay

One relay serves any number of apps with the one token. A speaker has one player at a time: a free speaker goes to whoever plays first, and a speaker in use moves only after about three seconds of sound from another device. The device that lost it is told in the `speakers` status frame, which the apps already show. Other speakers and the speaker list (`/devices`) are available to everyone at once. This is tested in `relay/test_sharing.py` (`test_two_devices_share_one_relay`).

## What `/hello` holds, and does not

Fixed text only: the app name, the word `relay`, and a protocol number. No host name, no speaker names, no addresses, no token. Anyone who can reach the port learns that a SoundRipple relay is there, which is the point; it still refuses everything else without the token.

## Open questions for the owner

- A mode where the relay skips the token for clients on the VPN interface only. Default taken: no. The token stays required, discovery only finds the address.
