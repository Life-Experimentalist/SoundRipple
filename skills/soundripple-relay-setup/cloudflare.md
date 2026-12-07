# Reaching a relay over Cloudflare WARP

For a user who already has their own Cloudflare Zero Trust organisation with their phone enrolled. The result: the relay's private address is reachable from that phone anywhere, on one port, with no public hostname. How far it has been tried: the Gateway rules, a user service for the tunnel, the route and the device profile were set up once, over the API, with a tunnel that already existed. The `cloudflared tunnel login`, `create` and `route ip add` commands below come from Cloudflare's documentation and have not been run for this guide. Casting through the result from a phone on mobile data is not yet confirmed.

Rules: say what each step changes and wait for a yes. Never read or print a tunnel credentials file, `cert.pem`, a tunnel token or an API token. Do not edit an existing tunnel, rule or device profile when a new one will do (a tunnel configuration written over the API replaces all of it). Write down every id you create, so it can be removed.

Placeholders: `ACCOUNT`, `RELAY_IP` (the relay computer's home address), `PORT` (8765), `EMAIL` (the user's Zero Trust login). Check field names against the current Cloudflare API before writing.

## 0. Look first

- Which account is the user's, if they have several.
- Existing routes covering `RELAY_IP`, Gateway network rules, and which device profile the phone gets now, with its split tunnel list.
- That `RELAY_IP` is fixed (reserved in the router).

## 1. Gateway rules, before any route

`POST /accounts/ACCOUNT/gateway/rules`, both enabled with `"filters": ["l4"]`, the allow rule with the lower precedence number (lower numbers are evaluated first):

- allow: `"traffic": "net.dst.ip == RELAY_IP and net.dst.port == PORT"`, `"identity": "identity.email == \"EMAIL\""`
- block: `"traffic": "net.dst.ip == RELAY_IP"`

The Gateway proxy for TCP must be on. If it is off, stop and ask: turning it on affects the whole organisation.

## 2. Tunnel, on a computer at home

Install `cloudflared` if missing (ask first). The user runs the login, which opens a browser and asks them to pick a domain on the account, so this way needs one. It saves `cert.pem`, which can manage every tunnel in the account. With no domain, create the tunnel in the dashboard instead (**Networking** > **Tunnels**) and let the user run the install command it shows, which holds a secret token.

```bash
cloudflared tunnel login
cloudflared tunnel create soundripple
```

`create` saves a credentials file and prints the tunnel id. Write `~/.config/soundripple-tunnel/config.yml`:

```yaml
tunnel: TUNNEL_ID
credentials-file: /home/USER/.cloudflared/TUNNEL_ID.json
ingress:
  - service: http_status:404
```

And `~/.config/systemd/user/soundripple-tunnel.service`, with the real path of `cloudflared`:

```ini
[Unit]
Description=Private tunnel to the SoundRipple relay
After=network-online.target

[Service]
ExecStart=/usr/local/bin/cloudflared --no-autoupdate --config %h/.config/soundripple-tunnel/config.yml tunnel run
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now soundripple-tunnel
```

`sudo loginctl enable-linger USER` keeps it running after logout. Add no DNS record and no public hostname.

## 3. Route

```bash
cloudflared tunnel route ip add RELAY_IP/32 soundripple
```

## 4. Device profile

Make a new profile for the user's phone instead of editing the one their other devices use. `POST /accounts/ACCOUNT/devices/policy` with a `match` such as `identity.email == "EMAIL" and os.name == "android"`, a precedence that wins over the profile the phone gets now, the same settings as that profile, and `"enabled": false`.

Give it the same fallback domains and split tunnel list, with one difference. In Exclude mode, replace the range that holds `RELAY_IP` with everything in it except that address:

```bash
python3 -c "import ipaddress as i; [print(n) for n in i.ip_network('10.0.0.0/8').address_exclude(i.ip_network('RELAY_IP/32'))]"
```

(use `192.168.0.0/16` or `172.16.0.0/12` if the address is in one of those). In Include mode, add `RELAY_IP/32`. Read the profile back, compare it with the original, then enable it.

## 5. Test

The user turns WARP off and on, turns on "Allow casting on mobile data" in the app, turns Wi-Fi off and opens `http://RELAY_IP:PORT/devices`. `bad token` means it works. Otherwise check the Gateway network log for the block rule, and `cloudflared tunnel info soundripple`.

## Undo

Delete the device profile, the route, the tunnel service and tunnel, then both Gateway rules.
