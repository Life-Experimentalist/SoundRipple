# How an app finds the relay over a VPN

Status: decided 7 Dec 2026. The relay side (`GET /hello`, the proof, the setup link) and the Windows and Android sides are built. Joining from the home network (below) replaces the token step at home.

## The problem

At home the relay can announce itself over mDNS (`--advertise`), but mDNS is multicast and no VPN carries it: Tailscale, Headscale, WireGuard, WARP/Zero Trust, ZeroTier and NetBird all route unicast only. So away from home an app cannot "look around". It has to be told, or guess from things a VPN does expose.

## Rules

1. Discovery finds an address, never the token. An app gets in by joining on the home network (its own key, see below) or with the token from the setup link or typed by hand. After that, discovery only repairs an address that moved or a saved list that no longer answers.
2. Every probe is `GET /hello?nonce=RANDOM`. It needs no token, so a probe can never trip the wrong-token limit.
3. A host found by discovery gets the token only after it proves it already knows it. The relay answers `/hello?nonce=N` with `proof`, the hex HMAC-SHA256, keyed with the token, of `N|HOST:PORT`, where `HOST:PORT` is the Host header of that request. The app sends the Host header itself, as the host and port it dialed, computes the same value and compares it in constant time. A wrong or missing proof means the token is never sent there, however the host was found. The proof is not the token and cannot be turned back into it.
4. A relay from before `/hello` answers 426 and gives no proof, so discovery never sends it the token. It stays reachable through a saved address or a setup link, as before. The same goes for a relay whose token is under 24 characters: it gives no proof, because a short chosen token could be guessed offline from one. Tokens made by the relay are far longer.
5. Only these addresses are probed or accepted, whatever source named them: 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 and 100.64.0.0/10 (Tailscale). Never a public address, loopback or link-local.
6. With nothing saved (a first setup) there is no proof to check, so the app sends no secret. It may join (below); otherwise it waits for a setup link.
7. Probes are short (about 1 s), run in parallel, and the first source with an answer wins.

## Joining from the home network

On a first setup, an app on the same network as the relay can join with nothing to type. It gets a key of its own, `d-ID.SECRET`, which works wherever the token works, also away from home. The identity is that key, never the MAC address, which phones change.

- `/hello` carries `"join": true` only for a request that could join.
- `GET /join?name=DEVICE` with the header `X-SoundRipple-Join: 1` answers with the key. A web page cannot send that header without a preflight, which the relay does not answer.
- The relay refuses unless the TCP connection comes straight from its home subnet and the Host header is one of its home addresses. It refuses loopback, its own addresses, its router (Linux), proxy headers and browser headers, and it does not join anyone when started with `--trust-proxy`.
- At most 50 devices, 5 joins an hour from one address and 20 an hour in all.
- `/hello?nonce=N&id=d-ID` proves with that device's key, so a joined app can find the relay at a new address.
- Keys are kept in `devices.json` beside `credentials.json`, readable by the owner only. They are secrets like the token.
- An app joins by itself only when nothing is saved, only on a private network it is directly on (not a VPN or mobile data), and only when exactly one relay offers it.

What this trusts: everyone on your home network.

- Any device on your Wi-Fi, a guest's phone included if guests share it, can join and then use your speakers and the pairing the relay holds.
- A device on that network that pretends to be the only relay would receive the sound of an app that joins it. There is no confirmation step.
- A router that forwards VPN or outside connections under a home address can make them look local. Its own address is refused on Linux; other forwarders cannot be told apart.

If that is not what you want, turn it off with `--no-join`, or with a line `SOUNDRIPPLE_JOIN=0` in `relay.env` for an installed relay (then restart it). `relay.py --list-joined` shows who joined and `relay.py --forget ID` removes one; restart the relay to also cut a connection it has open.

## What an app tries, in order

1. Its saved addresses. Nothing else runs while one of them answers.
2. The well-known name `soundripple` on the relay port, asked as fully qualified names so a search domain cannot be appended: `soundripple.` and, when the Tailscale client reports its MagicDNS suffix, `soundripple.SUFFIX.`. It works when the relay machine is called `soundripple` in the tailnet (Tailscale or Headscale) and with any DNS or hosts entry the user adds. It costs a lookup, which gives up after two seconds. A name can be made to point anywhere, so an answer only gets probed like any other address.
3. On the home network, the mDNS announcement `_soundripple._tcp.local.` (on by default, `--no-advertise` turns it off), browsed for about a second and a half. Each answer gives an address and the relay's own port, and is probed like any other address, so a made-up announcement gets nothing. mDNS does not cross a VPN, so this only finds a relay on the same network as the app.
4. On a desktop with the Tailscale client (Headscale uses the same client): run `tailscale status --json`, take each online peer (`Peer.*.TailscaleIPs`, `DNSName`) and probe it on the relay port. This works for every tailnet, whatever the machine is called. The client is found only in the folders of PATH and the standard install folder, never in the current folder.
5. The small subnet of a VPN adapter (WireGuard, ZeroTier, NetBird, other tunnels): only when the adapter's network is a /24 or smaller (254 hosts at most). Bigger ranges, and the 100.64.0.0/10 range Tailscale uses, are never swept. WARP and Zero Trust give a device no subnet it could sweep, so they rely on the saved addresses (the Cloudflare route address, see docs/SETUP.md) or the name.

An app on a phone has no `tailscale` command, so it uses steps 1 to 3 plus the setup link. A later version can ask the Tailscale app's local API if that proves worth it.

The Windows app runs steps 2 to 5 on every launch and, when a relay answers that is not in its saved list, shows `Relay found: NAME` (the name comes from `/hello`). If that relay proved the saved token, one click puts its address first and starts casting. If nothing is saved yet and the relay does not offer a join, it only says the relay was found and asks for the setup link, which can be pasted into the address box.

Not done on purpose: asking a cloud service, a public rendezvous or any relay "registry". Nothing leaves the user's own VPN.

## The setup link

`relay.py --show-setup` prints one line above the address lines:

    soundripple://setup?v=1&token=TOKEN&tls=0&host=ADDRESS:PORT&host=ADDRESS:PORT

It carries every address the relay found on itself (home, Tailscale, WireGuard and so on) and the token, so an app that imports it has a full list in one step. `tls=1` makes the app use `wss://`. An app turns it into the same `ws://ADDRESS:PORT/?token=TOKEN` lines it stores today, so nothing else changes. The link holds the token: like the address lines it prints only to a terminal window, and must not be posted.

A QR code of the same link is left out for now. It needs a QR library on the relay for little gain, since the link can be pasted into the Windows app or opened on the phone from a message to oneself. Add it if people ask.

## Several devices on one relay

One relay serves any number of apps with the one token. A speaker has one player at a time: a free speaker goes to whoever plays first, and a speaker in use moves only after about three seconds of sound from another device. The device that lost it is told in the `speakers` status frame, which the apps already show. Other speakers and the speaker list (`/devices`) are available to everyone at once. This is tested in `relay/test_sharing.py` (`test_two_devices_share_one_relay`).

## What `/hello` holds, and does not

The app name, the word `relay`, a protocol number and the relay's display name (`--name`, or `SOUNDRIPPLE_NAME`, default the fixed text `SoundRipple relay`). No speaker names, no addresses, no token. Anyone who can reach the port learns that a SoundRipple relay is there and what it is called, which is the point; it still refuses everything else without the token or a joined device's key (a home device can ask for one, see above). The same name is in the mDNS record. The machine's host name is never sent unless the operator gives it as the name, because a host name can carry a person's name. With a nonce it adds the proof described above, under the limits in the next section.

## What the proof does and does not give

The relay gives a proof only when all of these hold: the nonce is 16 to 64 letters, digits, `-` or `_`; the token is at least 24 characters; the Host header names this relay (the host part is one of the machine's own addresses, `soundripple`, a `--lan-address`, the `--host` it was bound to, or a `--allowed-host` name; `localhost`, `127.0.0.1` and `::1` count only when the request itself comes from this machine). The host name and the display name are not on that list by default, so an operator who wants a proof for a name such as a MagicDNS name adds it with `--allowed-host`. `soundripple` is on the list on purpose: it is the well-known name the apps query, and a VPN's DNS can map it to the relay; the source address has asked fewer than 20 times in the last minute; and fewer than 200 proofs went out to everyone in the last minute. The address table holds at most 1000 sources, the least recently used dropped first. The source address is the peer address. `CF-Connecting-IP` and `X-Forwarded-For` are believed only with `--trust-proxy`, and only from a proxy on the relay's own machine. A relay behind a local proxy such as a tunnel needs `--trust-proxy`, or every visitor looks like one source and shares one wrong-token limit.

It stops a host that merely sits at a guessed or resolved address (a name pointed elsewhere, a lookalike service on a VPN peer) from collecting the token: it cannot produce the proof without knowing the token. Binding the proof to the dialed `HOST:PORT` stops a host from forwarding the app's nonce to the real relay and handing back the real answer, as long as the real relay sees the address the app dialed.

The Host check narrows which dialed addresses a relay will vouch for, so a copy of the relay under a name or address it was never given gets no proof. It does not stop an attacker who sits on the path and can rewrite the Host header while proxying to a name the relay accepts: they can ask the real relay with the Host the app used and pass its answer on. Over plain `ws://` such an attacker also reads the token off the wire after the check. The fix for that is TLS with a pinned certificate (`wss://`), which anyone who uses the relay over a path that is not a private VPN should turn on. Behind a reverse proxy that rewrites the Host header the proof does not match, so discovery fails closed; saved addresses still work.

Anyone who can reach the port can collect nonce and proof pairs and test token guesses offline, which is why a token under 24 characters gets no proof. Do not choose a short token.

## Open questions for the owner

- Joining over a VPN. Default taken: no. Join once at home; the key then works away from home.
