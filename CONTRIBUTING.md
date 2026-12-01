# Contributing to SoundRipple

This is a hobby project, not a company's product, so response times vary. Still, patches, bug reports and testing on hardware we don't have (Macs, paired HomePods, Apple TVs that need pairing) are welcome.

## Before sending a change

- For anything beyond a small fix, open an issue first and describe what you want to do. It saves you from spending time on something that won't be accepted.
- This project cares about not overclaiming. If you add or change a doc claim (README, FAQ, SETUP, INSTALL), only write what you have actually tried. If you haven't tried it, say so, the way the existing docs do.
- Match the style of the file you're editing rather than your own preferences.

## Setting up and testing

- `relay/`: Python 3.11+, managed with [uv](https://docs.astral.sh/uv/). Run `uv run python test_sharing.py` from that folder.
- `windows/`: run `uv run --with pytest python -m pytest tests -q` from that folder.
- `android/`: open `android/` in Android Studio. Needs Android 10 or newer on a 64-bit ARM device to run.

See [docs/SETUP.md](docs/SETUP.md) for setting up a relay, and [AGENTS.md](AGENTS.md) for the short version aimed at coding agents.

## What never goes in a commit or a pull request

- `relay.env`, `credentials.json`, or any signing key.
- Telemetry, analytics, crash reporting, or anything else that phones home. SoundRipple doesn't have any, and it should stay that way.
- Real tokens, real local IP addresses, or anyone's real name, taken from a private setup.

## License

SoundRipple is licensed under [Apache-2.0](LICENSE). By sending a pull request, you agree your contribution is licensed under the same terms.
