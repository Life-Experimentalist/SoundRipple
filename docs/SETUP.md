# Setting up AudioBridge

These steps are for people who do not write code. You will type a few commands into a terminal window.

## What a relay is

AudioBridge plays the sound of your phone or PC on AirPlay speakers. A relay is a small program that sits in the middle: your phone or PC sends the sound to it, and it passes the sound on to the speakers. It has to run on a computer that is on the same home network as the speakers.

## Do you need one?

- Windows app: no, as long as the PC is on the same network as the speakers. Choose "This PC" under "Send through" (see [the Windows guide](../windows/README.md)). You can stop reading here.
- Android app: yes. At the moment the Android app only works through a relay.

A relay is also useful when you want several devices to take turns on the same speakers, or when your PC cannot reach the speakers itself.

## Install it

These steps use the installer. It is made for a computer running Debian or Ubuntu Linux, such as a Raspberry Pi or a mini PC. For another computer, see [Running it by hand](#running-it-by-hand).

You need:

- That computer, switched on and on the same network as your speakers, with internet access during the install.
- Python 3.11 or newer on it. To check, run `python3 --version`.
- A copy of the whole AudioBridge folder on it.

Open a terminal on that computer, go into the AudioBridge folder and run this as your normal user (do not put `sudo` in front):

```bash
bash deploy/install.sh
```

The installer:

- creates a folder named `audiobridge` in your home folder and downloads what the relay needs into it,
- makes a token, which is the password your apps use to reach the relay, and saves it in `audiobridge/relay.env`,
- sets the relay up as a service named `audiobridge` and starts it. It may ask for your password, because this step uses `sudo`.

It prints your token at the end, so do not share a screenshot or a copy of that screen.

If you cannot or do not want to use `sudo`, run `bash deploy/install.sh --user`. If the installer then tells you to run one more `sudo` command, that command keeps the relay running after you log out and after a restart.

### Choose your speakers

To see the speakers the relay computer can find:

```bash
~/audiobridge/.venv/bin/python ~/audiobridge/relay.py --list
```

You can pick speakers inside the app. If you also want speakers that play when you pick none, run the installer again and name them:

```bash
bash deploy/install.sh --target "Living Room" --volume 20
```

Use `--target` once for each speaker. `--volume` is the speaker volume set when sound starts (20 if you leave it out). Running the installer again keeps your token. It replaces the other settings, so type every option you want to keep each time, including `--user`, `--port` or `--udp-ports` if you used them.

### Apple TV and pairing

Some receivers, an Apple TV for example, show a code and refuse sound until you pair once. Changing the Apple TV's AirPlay setting to allow anyone on the same network avoids pairing. To pair instead:

```bash
~/audiobridge/.venv/bin/python ~/audiobridge/pair.py "Receiver name" airplay
```

When the TV shows the code, save it in a file named `pair_pin.txt` in the `audiobridge` folder. Create the file after the command says it is waiting, using a second terminal window or a text editor. The command waits about two minutes. For example, if the code is 1234:

```bash
echo 1234 > ~/audiobridge/pair_pin.txt
```

The result is saved in `audiobridge/credentials.json`. Keep that file private. Then restart the relay so it reads it: `sudo systemctl restart audiobridge` (with `--user` installs: `systemctl --user restart audiobridge`).

## Find your address and token

On the relay computer, in a terminal window:

```bash
~/audiobridge/.venv/bin/python ~/audiobridge/relay.py --show-setup
```

It prints a warning and then one line for each home network address of that computer, like this:

```
ws://192.168.1.50:8765/?token=YOUR_TOKEN
```

Put one whole line into the "Relay addresses" box of the app. If there are several lines, use the one on the same network as your phone or PC: the first numbers usually match your phone's own address in its Wi-Fi settings. Then choose your speakers and press "Start casting".

Good to know:

- The line contains your secret token. Anyone who has it and can reach the relay can play on your speakers. Do not post it, send it in a chat (including to an AI assistant) or include it in a screenshot. To get it onto your phone, use a way only you can read, or type it in.
- If you installed with `--port`, add the same number: `--show-setup --port 9000`. The command does not look up the port the service uses, and shows 8765 unless you say otherwise.
- The token lives in the file `relay.env` next to `relay.py`, which after installing is `audiobridge/relay.env` in your home folder. It holds one line, `AUDIOBRIDGE_TOKEN=...`. Keep it private. `--show-setup` uses a token given with `--token` first, then the `AUDIOBRIDGE_TOKEN` environment setting, then this file.
- The command only writes to a terminal window. It refuses to write into a file, another program or a service log.
- If it finds no address, or not the one you need, name it yourself: `--show-setup --lan-address 192.168.1.50`. It finds only the usual home network addresses (IPv4, starting 10, 192.168, or 172.16 to 172.31) and skips connections that look like a VPN or a container.

Your router may give the relay computer a new address after a while. If the app suddenly cannot reach it, run the command again. A fixed (reserved) address in your router's settings prevents this.

## Firewall

Many home computers have no firewall that blocks this. If the relay computer has one that blocks incoming traffic by default, the app times out or speakers go missing. The installer does not change the firewall. It needs to allow:

- TCP on the relay port (8765 unless you changed it) from the devices that cast to it.
- UDP from your speakers. AirPlay speakers send timing and control packets back to the relay. The ports are picked at random unless you set a fixed range. For a narrow rule, install with `--udp-ports 6100-6115` and allow only that range. Each speaker playing at once uses two ports. Some replies used to find speakers may also arrive on random ports. This part has not been tested.

Limit every rule to your home network. How to add a rule depends on which firewall the computer uses, so follow that firewall's instructions. Test from a second device: a test run on the relay computer itself goes around the firewall.

## Keep it private

Do not give the relay a public web address and do not forward a port to it on your router. The connection (`ws://`) is not encrypted. To use the relay away from home, join your home network with a private VPN such as Tailscale or WireGuard. The main [README](../README.md#reaching-the-relay-from-outside) lists the options.

## Running it by hand

On a computer without the installer, you need [uv](https://docs.astral.sh/uv/). In a terminal, go into the `relay` folder inside the AudioBridge folder.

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

Starting `relay.py` with `--advertise` announces the relay on your home network (mDNS, service type `_audiobridge._tcp.local.`). It is off by default, and the installer does not turn it on. No AudioBridge app looks for this announcement yet, so you still have to enter the address yourself. The announcement holds a fixed service name, a made-up host name, the port and the home network addresses. It does not include your token. `--lan-address` chooses the addresses.

## When something goes wrong

First look at what the relay says. On an installed relay:

```bash
journalctl -u audiobridge -f
```

With a `--user` install: `journalctl --user -u audiobridge -f`. Press Ctrl+C to stop watching. For a relay started by hand, read its terminal window.

| What you see | What to try |
|---|---|
| The installer stops with an error | Read the last lines it printed, which usually name what is missing. Check `python3 --version` shows 3.11 or newer. Fix that and run it again. |
| `--show-setup` is an unknown option | The installed relay is an old copy. Run the installer from a newer AudioBridge folder, with your usual options. |
| The app times out or cannot reach the relay | Check the relay is running (`systemctl status audiobridge`, or `systemctl --user status audiobridge`). Check your phone is on the same network, the address and port are right, and the [firewall](#firewall) allows the TCP port. Guest Wi-Fi often keeps devices apart. |
| "The relay rejected the token" | Copy the whole line from `--show-setup` again. If you set `AUDIOBRIDGE_TOKEN` in that terminal yourself, it may differ from the one in `relay.env`. |
| The app says the speaker was not found, or the relay found none of the chosen speakers | Choose speakers in the app, or install with `--target`. Check the name with `--list`. |
| A speaker is missing from the list | Check it is on and on the same network. Wait a few seconds and open the speaker list again. |
| It connects but there is no sound | Check the firewall allows UDP from the speakers. An Apple TV may need [pairing](#apple-tv-and-pairing). On Android, some apps do not let their sound be captured. |
| The sound stutters | Raise the delay: use the delay setting in the app, or add `&delay=400` to the end of the address line. |
| The log says the address is already in use | Another program, or a second copy of the relay, is using the port. Stop it, or install with a different `--port`. |

## License

AudioBridge is under the Apache License 2.0, see [LICENSE](../LICENSE).
