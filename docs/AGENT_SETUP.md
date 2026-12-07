# Setting up a relay with an AI agent

You can let a coding agent walk you through the relay setup in [SETUP.md](SETUP.md). The agent reads the steps, runs the harmless checks, and asks you before it changes anything. This works with Claude Code, Codex, Gemini CLI, Cursor or any agent that can read files and run commands in a folder.

This page is a convenience, not a tested path. Whether an agent follows the rules below is up to the agent, so watch what it asks to run and say no to anything you do not understand.

## Before you start

- Run the agent on the computer that will be the relay, or on one that can reach it over SSH. The relay computer must stay on, sit on the same network as your speakers, run Debian or Ubuntu Linux for the installer, and have Python 3.11 or newer.
- Open the agent inside the SoundRipple folder, so it can read `docs/SETUP.md` and `skills/soundripple-relay-setup/SKILL.md`.
- Codex and Cursor read the `AGENTS.md` in that folder by themselves. Claude Code and Gemini CLI may not, so the prompt below names the file itself.

| Agent | How to start it in the folder |
|---|---|
| Claude Code | Open a terminal in the SoundRipple folder and run `claude` |
| Codex | Open a terminal in the folder and run `codex` |
| Gemini CLI | Open a terminal in the folder and run `gemini` |
| Cursor | Open the SoundRipple folder, then open the Agent chat |

## What the agent will not do

These rules come from [skills/soundripple-relay-setup/SKILL.md](../skills/soundripple-relay-setup/SKILL.md), and the prompts below repeat them so the agent has them even if it does not read that file.

- It asks before it installs anything: the installer, uv, Python or a system package.
- It asks before it touches a firewall, shows you the exact rule first, and never turns a firewall off.
- It keeps the relay private: no public web address, no router port forward, no public tunnel.
- It never reads or prints your token. You run the two commands that print it yourself, in your own terminal, and you do not paste their output back.
- It treats VPN and tunnel secrets the same way: it does not read or print tunnel credential files, `cert.pem`, API tokens or Tailscale auth keys, and you do the sign-ins yourself.

If you do paste a token into the chat by mistake, treat it as leaked. Delete `~/soundripple/relay.env`, run the installer again with the same options (it makes a new token), then enter the new one in every app.

## Prompt 1: set up a relay

Copy everything in the box and paste it into the agent.

```text
Help me set up a SoundRipple relay so my phone or PC can play sound on my AirPlay speakers (HomePod and similar). I do not write code, so give me one step at a time, say in plain words what each step does, and wait for the result before the next.

First read skills/soundripple-relay-setup/SKILL.md and docs/SETUP.md in this folder and follow them. deploy/install.sh and relay/relay.py are the source of truth: read them before giving me a command that is not in those two files.

Rules you must follow:
1. Ask before you install anything (the installer, uv, Python, any system package). Say what will change and wait for my yes.
2. Ask before you touch a firewall. Show me the exact rule or command, say what it opens and to whom, and wait for my yes. Never disable, flush or restart a firewall to test something. Keep rules limited to my home network.
3. Keep the relay private. No public hostname, no router port forward, no public tunnel. If I want it away from home too, that is part of this setup: use a private VPN (step 8 of the skill).
4. Never read, print or repeat my token. Do not open relay.env, credentials.json, devices.json or the app settings file, and do not run commands that would show them. I will run deploy/install.sh and "relay.py --show-setup" myself in my own terminal, because they print the token. Do not ask me to paste their output. Ask only whether it worked, or for an error message with any token removed.
5. Do not play sound yourself. Ask me to play something and tell you whether I hear it.
6. An app on the same Wi-Fi as the relay joins it by itself, with no token. Tell me that this lets anyone on my Wi-Fi use my speakers and how to turn it off (SOUNDRIPPLE_JOIN=0 in relay.env). If it does not join, I paste the setup link from "relay.py --show-setup".
7. Never read, print or repeat a VPN or tunnel secret either: tunnel credential files, cert.pem, API tokens, Tailscale auth keys. I do the sign-ins myself.

Start by asking what I want to cast from (Windows PC or Android phone), whether I want to use it only at home or also away from home, and whether a relay is already installed on the relay computer. Some setups need no relay, and docs/SETUP.md says which.
```

## Prompt 2: the relay is installed but something does not work

```text
My SoundRipple relay is installed but the app cannot reach it, finds no speakers, or plays no sound. Read docs/SETUP.md in this folder, especially "When something goes wrong", "Firewall" and "Check that the address works". Help me find the cause one check at a time.

Rules: ask before installing anything or changing any setting. Ask before touching a firewall, show me the exact rule first, and never disable or restart a firewall. Never read, print or repeat my token, and do not open relay.env, credentials.json or the app settings file. The same goes for VPN and tunnel secrets (tunnel credential files, cert.pem, API tokens, auth keys). I will run any command that prints the token myself and will not paste its output. On the home network the app may join the relay by itself; otherwise it needs the setup link.

Start by asking what the app shows, what device I am casting from, and whether I am at home or away.
```

## Away from home

The apps can find a relay by the name `soundripple`, by its announcement at home and, on Windows, through Tailscale or another VPN network. They still need the token once, from the setup link. [What the apps can find by themselves](SETUP.md#what-the-apps-can-find-by-themselves) has the details.

Remote access is part of the setup, so tell the agent you want it. It will use a private VPN you already have, such as Tailscale, Headscale, WireGuard, ZeroTier or a Cloudflare WARP private network, and with none it will suggest [Tailscale](SETUP.md#tailscale). A typed VPN address has worked from a phone on one VPN. The other VPNs have not been tried. The agent should have you check each address on the phone with the test in [Check that the address works](SETUP.md#check-that-the-address-works).
