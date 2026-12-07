# Setting up SoundRipple

These steps are for people who do not write code. You will type a few commands into a terminal window. If you would rather have an AI agent do the typing with you, see [AGENT_SETUP.md](AGENT_SETUP.md).

## Do you need a relay?

A relay is a small program on a computer at home. Your phone or PC sends the sound to it, and it passes the sound on to the speakers.

- Windows app: not if the PC is on the same network as the speakers. The app starts in Auto, which uses a relay when one answers and sends the sound itself (the "This PC" mode) when none does. See [the Windows guide](../windows/README.md). You can stop reading here.
- Android app: not if you choose "This phone (no relay)" and the phone is on the same Wi-Fi as the speakers. This mode is new. On one phone it has started and listed the speakers, but playing sound from it has not been confirmed, so treat it as untested. Pairing a speaker that asks for a code (see the [README](../README.md)) has only been tried with fakes, never on a real phone or TV. Away from that Wi-Fi you need a relay.

A relay also helps when several devices should take turns on the same speakers, or when your PC cannot reach the speakers itself.

## The short version

On the computer that will be the relay (switched on, on the same network as your speakers):

1. Put a copy of the whole SoundRipple folder on it. It needs Debian or Ubuntu Linux (a Raspberry Pi or a mini PC will do), Python 3.11 or newer (`python3 --version` shows it) and internet access during the install. For another system, see [Running it by hand](#running-it-by-hand).
2. In a terminal, go into that folder and run this as your normal user, without `sudo`:

   ```bash
   bash deploy/install.sh
   ```

3. Print your addresses:

   ```bash
   ~/soundripple/.venv/bin/python ~/soundripple/relay.py --show-setup
   ```

4. On a phone or PC on the same Wi-Fi, open the app. If it has nothing saved and finds one relay, it connects by itself ([details](#joining-without-the-token)). Otherwise copy the address lines into its "Relay addresses" box. Then choose your speakers and press "Start casting".
5. To also cast away from home, do [Away from home](#away-from-home) now, while you are still next to the relay and can test it.

The rest of this page explains each step and what to do when one fails.

## Step 2 in detail: the installer

The installer:

- creates a folder named `soundripple` in your home folder and downloads what the relay needs into it,
- makes a token, which is the password for the relay, and saves it in `soundripple/relay.env`,
- sets the relay up as a service named `soundripple` and starts it. It may ask for your password, because this step uses `sudo`.

It prints your token at the end, so do not share a screenshot or a copy of that screen.

If you cannot or do not want to use `sudo`, run `bash deploy/install.sh --user`. If the installer then tells you to run one more `sudo` command, that command keeps the relay running after you log out and after a restart.

### Choose your speakers

You can pick speakers inside the app. To see the ones the relay computer can find:

```bash
~/soundripple/.venv/bin/python ~/soundripple/relay.py --list
```

To also have speakers that play when you pick none, run the installer again and name them:

```bash
bash deploy/install.sh --target "Living Room" --volume 20
```

Use `--target` once for each speaker. `--volume` is the speaker volume set when sound starts (20 if you leave it out). Running the installer again keeps your token but replaces the other settings, so type every option you want to keep each time, including `--user`, `--port` or `--udp-ports` if you used them.

### Apple TV and pairing

Some receivers, an Apple TV for example, show a code and refuse sound until you pair once. HomePods need no pairing. Changing the Apple TV's AirPlay setting to allow anyone on the same network also avoids it. To pair instead:

```bash
~/soundripple/.venv/bin/python ~/soundripple/pair.py "Receiver name" airplay
```

When the TV shows the code, save it in a file named `pair_pin.txt` in the `soundripple` folder. Create the file after the command says it is waiting, using a second terminal window or a text editor. The command waits about two minutes. If the code is 1234:

```bash
echo 1234 > ~/soundripple/pair_pin.txt
```

The result is saved in `soundripple/credentials.json`. Keep that file private. Then restart the relay so it reads it: `sudo systemctl restart soundripple` (with `--user` installs: `systemctl --user restart soundripple`).

## Step 3 in detail: your address and token

`--show-setup` prints a warning, a list of the ways it found to reach the relay computer, and then one address line for each. The warning and a note are left out here:

```
  1. HOME_ADDRESS  Home network or hotspot (Wi-Fi or cable)
  2. VPN_ADDRESS  Tailscale

ws://HOME_ADDRESS:8765/?token=YOUR_TOKEN
ws://VPN_ADDRESS:8765/?token=YOUR_TOKEN
```

Copy all the address lines into the app. It tries them from the top and uses the first one that answers.

Good to know:

- The line contains your secret token. Anyone who has it and can reach the relay can play on your speakers. Do not post it, send it in a chat (including to an AI assistant) or include it in a screenshot. To get it onto your phone, use a way only you can read, or type it in.
- If you installed with `--port`, add the same number: `--show-setup --port 9000`. The command does not look up the port the service uses, and shows 8765 unless you say otherwise.
- The token lives in the file `relay.env` next to `relay.py`, which after installing is `soundripple/relay.env` in your home folder. It holds one line, `SOUNDRIPPLE_TOKEN=...`. Keep it private. `--show-setup` uses a token given with `--token` first, then the `SOUNDRIPPLE_TOKEN` environment setting, then this file.
- The command only writes to a terminal window. It refuses to write into a file, another program or a service log.
- It looks for IPv4 addresses on your home network (including a phone hotspot the relay computer has joined), on the computer's own hotspot, and on Tailscale, Headscale, Cloudflare WARP, WireGuard, ZeroTier, NetBird and other VPN connections. Connections used only by containers and virtual machines are left out. VPNs are recognised by the name of the connection, so one with an unusual name can be missed or get the wrong label.
- WARP is listed only when it is signed in to a Zero Trust organisation. The standard Cloudflare client, signed in to no team, cannot lead back to your computer. To tell Tailscale from Headscale, and a team sign-in from none, it asks the `tailscale` and `warp-cli` commands on that computer.
- A listed address has only been found on the relay computer. That does not show your phone can reach it: see [Check that the address works](#check-that-the-address-works).
- If it finds no address, or not the one you need, name it yourself: `--show-setup --lan-address HOME_ADDRESS`, with the relay computer's real address in place of `HOME_ADDRESS`.

Your router may give the relay computer a new address after a while. If the app suddenly cannot reach it, run the command again. A fixed (reserved) address in your router's settings prevents this.

If the relay computer has no screen, run the same command from another computer over SSH, with your own user name and address. The `-t` matters: without it the command refuses to print.

```bash
ssh -t USER@RELAY_ADDRESS "cd ~/soundripple && .venv/bin/python relay.py --show-setup"
```

## Away from home

Your home address only works at home. To cast over mobile data or from another network you need a private VPN between your phone or PC and the relay computer. Never open the relay to the internet instead.

- **No VPN yet:** use [Tailscale](#tailscale). It is the shortest path.
- **You already use Cloudflare WARP with your own Zero Trust organisation:** see [Cloudflare WARP](#cloudflare-warp).
- **You already use another VPN:** keep it and use the table below.

On Android, also turn on **Allow casting on mobile data** in the app. It is off by default, and without it a cast waits even when the VPN works. Then [check the address](#check-that-the-address-works) on mobile data.

### Tailscale

These steps have not been tried with SoundRipple by us.

1. On the relay computer, install Tailscale ([official instructions](https://tailscale.com/docs/install/linux)) and sign in under the name `soundripple`, which the apps look for:

   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up --hostname=soundripple
   ```

   If that computer is already on your tailnet, rename it with `sudo tailscale set --hostname=soundripple` instead. This changes its name for everything else that uses it.

2. Install the Tailscale app on your phone or PC and sign in to the same account.
3. Run `--show-setup` again (step 3 of the short version). It now lists a Tailscale address too. Put all the address lines, or the setup link, into the app.

### Which address to use

The token is the same everywhere. Only the address changes: it has to be an address of the relay computer that your phone or PC can reach from where it is right now. `--show-setup` lists the VPN addresses it finds on the relay computer. A typed VPN address has worked from a phone on one VPN. The other VPNs have not been tried.

| How you get home | Address to use | Where to find it if it is not listed |
|---|---|---|
| Tailscale or Headscale | The relay computer's tailnet address or its tailnet name | `tailscale ip -4` on the relay computer |
| WireGuard or another VPN | The home address if the VPN carries your home network, otherwise the relay computer's address inside the VPN | Your VPN settings |
| Cloudflare WARP, with WARP also on the relay computer | The relay computer's WARP address. Your Zero Trust settings have to let your devices reach each other, and send that address through WARP | `--show-setup` |
| Cloudflare WARP, through a tunnel at home | The address you added as a route, usually the home address itself (see below) | Cloudflare dashboard, **Networking** > **Routes** |

A line you add yourself looks like `ws://ADDRESS:8765/?token=YOUR_TOKEN`. Put it under your home line in "Relay addresses". The app tries them from the top. If your tunnel route is the home address, the line you already have is the one to use. A route to an address that is not on the relay computer cannot be found by `--show-setup`.

### Joining without the token

An app on your home network can join the relay with nothing to type. It gets a key of its own, which also works away from home. It does this only when it has no address saved.

This means anyone on your Wi-Fi can use your speakers, including guests on the same network, and a device pretending to be your relay could receive an app's sound. To require the token instead, add a line `SOUNDRIPPLE_JOIN=0` to `soundripple/relay.env` and restart the relay (`--no-join` for a relay started by hand).

See who joined, and remove one:

```bash
~/soundripple/.venv/bin/python ~/soundripple/relay.py --list-joined
~/soundripple/.venv/bin/python ~/soundripple/relay.py --forget ID
```

Restart the relay after removing one, so a connection it has open is cut.

### What the apps can find by themselves

Both apps look for a relay under the name `soundripple` and in the relay's announcement on the home network. The Windows app also asks a local Tailscale or Headscale client for its devices, and looks through the small network of another VPN adapter. If you name the relay computer `soundripple` in Tailscale or Headscale (MagicDNS), the phone can find it there too.

Finding a relay gives the app its address, never your token. The app sends a token or key only after the relay proves it holds the same one. For a first setup away from the home network, or with joining off, paste the `soundripple://setup` link that `--show-setup` prints: it carries the addresses and the token. Automatic finding and joining have not been tried on a real phone yet, so keep the setup link or the address lines as the sure way. If you reach the relay by another name, start it with `--allowed-host NAME`.

### Cloudflare WARP

Turning WARP on does not by itself connect your phone to your home. You need a Cloudflare Tunnel private network. An AI agent with access to your Cloudflare account can do it from [the recipe](../skills/soundripple-relay-setup/cloudflare.md). By hand, check menu names against Cloudflare's guide, [Connect an IP/CIDR](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/private-net/cloudflared/connect-cidr/). This has been set up once, but casting through it from a phone on mobile data is not yet confirmed. Do the steps in this order:

1. Route the relay computer's home address. The address the app already saved or found then works at home and away. The catch: on a device whose WARP profile carries that address, sound goes through Cloudflare even at home, which may add delay (turning WARP off at home avoids it). If you would rather keep home traffic direct, give the relay computer a second private address and route that one.
2. In Zero Trust, add Gateway network rules that allow your own user to reach that address on the relay port only, and block everything else to it. Network rules need the Gateway proxy to be on. Do this before the route exists, because a route alone opens every port on that address to your enrolled devices. The block also covers other services on that address, such as SSH over WARP.
3. Run a Cloudflare Tunnel (`cloudflared`) on a computer at home that can reach that address. Give it its own tunnel and service if the computer already runs another one. Add no public hostname.
4. In **Networking** > **Routes**, create a Tunnel CIDR route for that one address (`/32`) through that tunnel.
5. Make your phone's WARP device profile send that address through WARP. By default WARP leaves the private address ranges out, so your address is probably excluded. The setting is under **Zero Trust** > **Team & Resources** > **Devices** > **Device profiles**, then **Split Tunnels**. In Exclude mode, remove the range that holds your address and add back the rest of it. In Include mode, add the address.
6. Turn WARP off and on again on the phone so it picks up the change.

### Check that the address works

On the phone or PC, with the VPN in the state you want to test, open `http://ADDRESS:8765/devices` in a browser. Leave the token out.

- It shows `bad token`: the relay can be reached. Use this address in the app, with the token.
- It keeps loading or says the site cannot be reached: the problem is the network route or a firewall, not the token.

To test the away address, turn Wi-Fi off and use mobile data.

## Firewall

Many home computers have no firewall that blocks this. If the relay computer has one that blocks incoming traffic by default, the app times out or speakers go missing. The installer does not change the firewall. It needs to allow:

- TCP on the relay port (8765 unless you changed it) from the devices that cast to it.
- UDP from your speakers. AirPlay speakers send timing and control packets back to the relay. The ports are picked at random unless you set a fixed range. For a narrow rule, install with `--udp-ports 6100-6115` and allow only that range. Each speaker playing at once uses two ports. Some replies used to find speakers may also arrive on random ports. This part has not been tested.

Limit every rule to your home network. How to add a rule depends on which firewall the computer uses, so follow that firewall's instructions. Test from a second device: a test run on the relay computer itself goes around the firewall.

## Keep it private

Do not give the relay a public web address and do not forward a port to it on your router. The connection (`ws://`) is not encrypted.

The relay protects the token in two ways. It will not start with a token shorter than 16 characters, and it refuses a source address for 5 minutes after 10 wrong tokens within a minute (even if the next one is right). Its log then shows the address and the count, never a token. If you wait out a refusal and it comes back, check what is sending the wrong token. For a relay behind a proxy on the same computer, `--trust-proxy` makes it read the real address from the `CF-Connecting-IP` or `X-Forwarded-For` header. Without it, all clients behind the proxy share one limit.

If you do need `wss://` and have a certificate your phone trusts for the relay's name, start the relay with `--tls-cert FILE --tls-key FILE` (or set `SOUNDRIPPLE_TLS_CERT` and `SOUNDRIPPLE_TLS_KEY`). Give both or neither. Without them it serves plain `ws://`. A self-signed certificate is not trusted by the phone unless you install it there. For most homes a private VPN is simpler: join your home network with one such as Tailscale or WireGuard. The main [README](../README.md#reaching-the-relay-from-outside) lists the options.

## Running it by hand

On a computer without the installer, you need [uv](https://docs.astral.sh/uv/). In a terminal, go into the `relay` folder inside the SoundRipple folder.

1. Make a token and keep it somewhere private:

   ```bash
   uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. Find your speakers:

   ```bash
   uv run python relay.py --list
   ```

3. Start the relay, with your token in place of `YOUR_TOKEN`. Leave this window open: closing it stops the relay.

   ```bash
   uv run python relay.py --target "Living Room" --token YOUR_TOKEN
   ```

4. In a second terminal window, in the same folder:

   ```bash
   uv run python relay.py --show-setup --token YOUR_TOKEN
   ```

A relay started by hand does not read `relay.env`. Only `--show-setup` (and the installed service) read that file. On Windows use PowerShell or Command Prompt: in some other terminal windows, such as Git Bash, `--show-setup` may refuse to print.

## Announcing the relay on the network

The relay announces itself on your home network (mDNS, service type `_soundripple._tcp.local.`) so the apps can find it. `--no-advertise` turns that off. The announcement holds the display name (`SoundRipple relay` unless you set `--name`, or `--name` on the installer), a made-up host name, the port and the home network addresses. It does not include your token. `--lan-address` chooses the addresses. A relay also answers `GET /hello` without a token, so that apps can tell it is a SoundRipple relay.

## When something goes wrong

First look at what the relay says. On an installed relay:

```bash
journalctl -u soundripple -f
```

With a `--user` install: `journalctl --user -u soundripple -f`. Press Ctrl+C to stop watching. For a relay started by hand, read its terminal window.

| What you see | What to try |
|---|---|
| The installer stops with an error | Read the last lines it printed, which usually name what is missing. Check `python3 --version` shows 3.11 or newer. Fix that and run it again. |
| `--show-setup` is an unknown option | The installed relay is an old copy. Run the installer from a newer SoundRipple folder, with your usual options. |
| The app times out or cannot reach the relay | Check the relay is running (`systemctl status soundripple`, or `systemctl --user status soundripple`). Check your phone is on the same network, the address and port are right, and the [firewall](#firewall) allows the TCP port. Guest Wi-Fi often keeps devices apart. |
| "The relay rejected the token" | Copy the whole line from `--show-setup` again. If you set `SOUNDRIPPLE_TOKEN` in that terminal yourself, it may differ from the one in `relay.env`. |
| The app says the speaker was not found, or the relay found none of the chosen speakers | Choose speakers in the app, or install with `--target`. Check the name with `--list`. |
| A speaker is missing from the list | Check it is on and on the same network. Wait a few seconds and open the speaker list again. |
| It connects but there is no sound | Check the firewall allows UDP from the speakers. An Apple TV may need [pairing](#apple-tv-and-pairing). On Android, some apps do not let their sound be captured. |
| The sound stutters | Raise the delay: use the delay setting in the app, or add `&delay=400` to the end of the address line. |
| The log says the address is already in use | Another program, or a second copy of the relay, is using the port. Stop it, or install with a different `--port`. |

## License

SoundRipple is under the Apache License 2.0, see [LICENSE](../LICENSE).
