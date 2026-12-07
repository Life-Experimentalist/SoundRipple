# SoundRipple, notes for coding agents

SoundRipple plays an Android phone's or a Windows PC's sound on AirPlay speakers.

- To set up a relay for someone, follow [skills/soundripple-relay-setup/SKILL.md](skills/soundripple-relay-setup/SKILL.md). It is plain Markdown and works with any agent. Its rules apply: ask before installing anything or changing a firewall, keep the relay private, and never read or print the token.
- The same steps for people: [docs/SETUP.md](docs/SETUP.md). Installing the apps: [docs/INSTALL.md](docs/INSTALL.md).
- Tests: `uv run python test_sharing.py` in `relay/`, and `uv run --with pytest python -m pytest tests -q` in `windows/`.
- Never commit `relay.env`, `credentials.json`, `devices.json` or a signing key.
