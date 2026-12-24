#!/usr/bin/env bash
# SoundRipple relay installer. Standalone: works on any Debian or Ubuntu machine
# on the same network as the HomePods (a Raspberry Pi, a mini PC, a Radxa).
#
# On the machine, from a copy of this repo:
#     bash deploy/install.sh --target "Living Room" --volume 20
# Or in one command, which downloads the source first:
#     curl -fsSL https://github.com/Life-Experimentalist/SoundRipple/raw/main/deploy/install.sh | bash -s -- --target "Living Room"
#
# It creates ~/soundripple with its own Python venv, writes a config file with a
# freshly generated token, and installs one systemd service called soundripple.
# It does not touch any other service on the machine.
set -euo pipefail
{ # read the whole script before running it, so a cut-off download does nothing

TARGETS=()
VOLUME="20"
PORT="8765"
USER_SERVICE=""
UDP_PORTS=""
NAME=""
while [ $# -gt 0 ]; do
  case "$1" in
    --target) TARGETS+=("$2"); shift 2 ;;
    --volume) VOLUME="$2"; shift 2 ;;
    --port)   PORT="$2";   shift 2 ;;
    --user)   USER_SERVICE=1; shift ;;
    --udp-ports) UDP_PORTS="$2"; shift 2 ;;
    --name)   NAME="$2";   shift 2 ;;
    *) echo "Unknown option: $1"; exit 2 ;;
  esac
done
# --target is the speaker played when a client does not choose one; repeat it for
# several. Leave it out and every client has to pick its own speakers.
TARGET_ARGS=""
for t in "${TARGETS[@]}"; do TARGET_ARGS="$TARGET_ARGS --target \"$t\""; done

SELF="${BASH_SOURCE[0]:-}"
SRC=""
if [ -n "$SELF" ]; then SRC="$(cd "$(dirname "$SELF")/.." && pwd)/relay"; fi
if [ ! -f "$SRC/relay.py" ]; then
  REPO="${SOUNDRIPPLE_REPO:-https://github.com/Life-Experimentalist/SoundRipple}"
  TMP="$(mktemp -d)"
  trap 'rm -rf "$TMP"' EXIT
  echo "Downloading SoundRipple from $REPO"
  curl -fsSL "$REPO/archive/refs/heads/main.tar.gz" | tar -xz -C "$TMP" --strip-components=1
  SRC="$TMP/relay"
fi
DEST="$HOME/soundripple"
mkdir -p "$DEST"
cp "$SRC/relay.py" "$SRC/live_pcm.py" "$SRC/join.py" "$SRC/pair.py" "$DEST/"

if [ ! -x "$DEST/.venv/bin/python" ]; then
  python3 -m venv "$DEST/.venv"
fi
"$DEST/.venv/bin/pip" install -q "pyatv>=0.18.0" "srptools==1.0.1" "websockets>=15"

if [ ! -f "$DEST/relay.env" ]; then
  TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  umask 077
  cat > "$DEST/relay.env" <<EOF
SOUNDRIPPLE_TOKEN=$TOKEN
EOF
  echo "Generated a new token in $DEST/relay.env"
fi

if [ -n "$USER_SERVICE" ]; then
  UNIT="$HOME/.config/systemd/user/soundripple.service"
  mkdir -p "$(dirname "$UNIT")"
  RUN_AS="" WANTED=default.target WRITE=(tee) CTL=(systemctl --user)
else
  UNIT=/etc/systemd/system/soundripple.service
  RUN_AS="User=$USER" WANTED=multi-user.target WRITE=(sudo tee) CTL=(sudo systemctl)
fi
"${WRITE[@]}" "$UNIT" >/dev/null <<EOF
[Unit]
Description=SoundRipple relay (phone and PC audio to AirPlay speakers)
After=network-online.target
Wants=network-online.target

[Service]
$RUN_AS
WorkingDirectory=$DEST
EnvironmentFile=$DEST/relay.env
ExecStart=$DEST/.venv/bin/python -u relay.py$TARGET_ARGS --port $PORT --volume $VOLUME${UDP_PORTS:+ --udp-ports $UDP_PORTS}${NAME:+ --name "$NAME"}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=$WANTED
EOF
"${CTL[@]}" daemon-reload
"${CTL[@]}" enable soundripple
"${CTL[@]}" restart soundripple
if [ -n "$USER_SERVICE" ] && [ "$(loginctl show-user "$USER" -p Linger --value)" != "yes" ]; then
  echo "To keep it running after logout and reboot, run once: sudo loginctl enable-linger $USER"
fi

echo
echo "Installed. Relay listens on port $PORT."
echo "Token (paste into the app): $(grep SOUNDRIPPLE_TOKEN "$DEST/relay.env" | cut -d= -f2)"
echo "Full address lines for the app: $DEST/.venv/bin/python $DEST/relay.py --show-setup --port $PORT"
echo "Away from home: see 'Away from home' in docs/SETUP.md"
echo "Logs: journalctl ${USER_SERVICE:+--user }-u soundripple -f"
exit 0
}
