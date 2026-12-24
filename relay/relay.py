"""SoundRipple relay: phone audio in over WebSocket, AirPlay out to speakers.

Protocol: the client opens ws://host:PORT/?token=SECRET and sends binary
frames of raw 16 bit little endian PCM, 44100 Hz, 2 channels. Any number of
clients can stay connected. A client that starts playing gets a free speaker, or
one whose client has been silent for a few seconds, at once. A speaker another
client is playing on moves only after about three seconds of sound from the new
one, so a notification does not cut off music. The client that lost it does not
take it back while it keeps playing. The AirPlay session stays open through a
pause, so playing again is not delayed by setting up a new one. It ends when the
client disconnects, or after five minutes without sound (freeing the speaker for
other uses). Clients using different speakers do not affect each other.

When it changes, the relay tells each client, as a JSON text frame, which of its
speakers it cannot reach right now:
{"type": "speakers", "taken": [names in use by another client],
 "unreachable": [names whose AirPlay session failed, being retried]}
Both lists empty means everything is back to normal.

A speaker may also close a session itself while it still answers on the
network, most likely because something else (another phone, or its own sound)
took it over. The relay then leaves it alone until the client has been silent
for a few seconds and plays again, or connects anew. Such names are listed
under an extra key, "outside", present only when it is not empty, and also
under "taken" for apps that do not know the key. A speaker that stops playing
us without closing the session cannot be detected.

The client may add one or more &target=NAME parameters (a device name, IP
address or id) to choose which AirPlay receivers play; with none, the relay's
own --target defaults are used.

&delay=N sets that client's playout delay in ms (100 to 2000): higher rides out
more network trouble, lower plays sooner. The text frame {"type": "delay",
"ms": N} changes it while connected, which restarts the client's speaker
sessions. Without a delay the --latency-ms, --buffer-ms and --prebuffer-ms
options apply. GET /hello answers without a token with a short JSON body,
{"app": "soundripple", "kind": "relay", "protocol": 1, "name": "..."}, where name is
the display name (--name or SOUNDRIPPLE_NAME, else "SoundRipple relay"). It holds
nothing else about this machine or the network. With ?nonce=RANDOM (16 to 64 letters,
digits, - or _) the body also has "proof", the hex HMAC-SHA256 keyed with the token of
the nonce, a "|" and the Host header of the request. An app that knows the token
checks the proof, computed with the host:port it dialed, before it sends the token to
an address it found by itself, so a lookalike host never receives it. No proof is
given for a token shorter than 24 characters, for a Host that is not one of this
relay's own names or addresses (see --allowed-host), nor to a source address that
asks more than 20 times a minute (or when 200 proofs went out in the last minute).
GET /devices?token=SECRET returns the
receivers found on the network as JSON, for a client to offer as a choice. Each
has name, address, id, model, pairing, model_name (empty if unknown), port (its
AirPlay RAOP port), default (matches a --target) and in_use (a client of this
relay is playing on it).

The relay announces itself on the home network over mDNS as _soundripple._tcp.local.
with the display name in the record (never the token). --no-advertise turns that off.

The token must be at least 16 characters. A source address that sends 10 wrong
tokens within a minute is refused (HTTP 429, or a closed WebSocket) for five
minutes, even with the right token. Behind a reverse proxy on this machine, the
address comes from the CF-Connecting-IP or X-Forwarded-For header it sets.

--tls-cert and --tls-key (or SOUNDRIPPLE_TLS_CERT and SOUNDRIPPLE_TLS_KEY) serve
the same port over TLS, so clients use wss://. Without them it is plain ws://.

Run:  python relay.py --target "Entertainment Room" --token SECRET
      python relay.py --list
      python relay.py --show-setup     # the addresses to paste into an app
"""
import argparse
import asyncio
import errno
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import ssl
import subprocess
import sys
import time
from array import array
from collections import OrderedDict, deque
from http import HTTPStatus
from urllib.parse import parse_qs, quote, urlsplit

import pyatv
from pyatv import exceptions
from pyatv.const import DeviceModel, PairingRequirement, Protocol
from websockets.asyncio.server import serve

import join
import live_pcm

log = logging.getLogger("relay")
VERSION = "1.23"

# Bump when a client written for an older number would no longer work. 1 covers the
# text frames "speakers" and "delay" and the &target and &delay parameters.
PROTOCOL_VERSION = 1
HELLO = {"app": "soundripple", "kind": "relay", "protocol": PROTOCOL_VERSION}
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
NAME_LENGTH = 40
PROOF_MIN_TOKEN = 24  # a shorter, user-chosen token could be guessed offline from a proof


def _speakers(found):
    """Keep AirPlay audio receivers (HomePods, Apple TVs, AirPlay speakers)."""
    return [d for d in found if d.get_service(Protocol.RAOP) is not None]


def quiet_unreachable(loop, context):
    """pyatv leaves an unhandled error behind when a speaker asked by address has left
    the network. Hide only that one; everything else is reported as usual."""
    ex = context.get("exception")
    if isinstance(ex, OSError) and ex.errno in (errno.EHOSTUNREACH, errno.EHOSTDOWN):
        return
    loop.default_exception_handler(context)


def parse_udp_ports(text):
    """'FIRST-LAST' as (first, last). The range must hold at least one pair."""
    first, _, last = text.partition("-")
    first, last = int(first), int(last)
    if not 1024 <= first < last <= 65535:
        raise ValueError("expected FIRST-LAST between 1024 and 65535")
    return first, last


# The range a client's delay is held to, in ms. pyatv announces 250 ms as the least it
# supports, and values under the default of 200 have not been tried on a speaker.
MIN_DELAY_MS, MAX_DELAY_MS = 100, 2000


def clamp_delay(ms):
    return min(max(ms, MIN_DELAY_MS), MAX_DELAY_MS)


def query_delay(text):
    """The delay=N of a connect address, or None when absent or not a whole number."""
    try:
        return clamp_delay(int(text))
    except (TypeError, ValueError):
        return None


def frame_delay(message):
    """The delay in a {"type": "delay", "ms": N} text frame, or None for anything else."""
    try:
        data = json.loads(message)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("type") != "delay" or type(data.get("ms")) is not int:
        return None
    return clamp_delay(data["ms"])


def frame_volume(message):
    """The level in a {"type": "volume", "level": N} text frame, kept in 0..100, or None."""
    try:
        data = json.loads(message)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("type") != "volume" or type(data.get("level")) is not int:
        return None
    return max(0, min(100, data["level"]))


# Home networks use these private ranges.
LAN_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
# Container, VM and VPN interfaces use those ranges too, so they are skipped by name:
# these anywhere in the name or description, or those at the start of it.
NOT_LAN_PARTS = ("flannel", "cni", "docker", "veth", "tun", "tailscale", "warp", "vpn", "wireguard",
                 "zerotier", "virtual", "vmware", "hyper-v", "podman", "cilium", "kube")
NOT_LAN_STARTS = ("br-", "virbr", "wg", "zt", "tap", "ppp", "cali")


def lan_addresses(adapters=None):
    """This machine's IPv4 addresses on the home network."""
    if adapters is None:
        import ifaddr
        adapters = ifaddr.get_adapters()
    found = []
    for adapter in adapters:
        for ip in adapter.ips:
            # On Windows the adapter's name is an id, so the two descriptive names matter.
            names = [n.lower() for n in (adapter.name, adapter.nice_name, ip.nice_name)]
            if any(n.startswith(NOT_LAN_STARTS) or any(p in n for p in NOT_LAN_PARTS) for n in names):
                continue
            if isinstance(ip.ip, str) and any(  # IPv6 addresses are not strings
                    ipaddress.ip_address(ip.ip) in network for network in LAN_NETWORKS):
                found.append(ip.ip)
    return list(dict.fromkeys(found))


# Containers and virtual machines: nothing outside this computer reaches these.
INSIDE_PARTS = ("docker", "veth", "podman", "cni", "flannel", "cilium", "kube", "vmware",
                "hyper-v", "virtualbox")
INSIDE_STARTS = ("br-", "virbr", "cali")
# VPNs and their relatives also use this range (Tailscale, Headscale, WARP).
VPN_NETWORKS = LAN_NETWORKS + (ipaddress.ip_network("100.64.0.0/10"),)
HOME_LABEL = "Home network or hotspot (Wi-Fi or cable)"


def find_tool(name):
    """A command's full path, from the absolute folders in PATH only. On Windows shutil.which
    also searches the current folder, where anyone who can drop a file there could plant one."""
    file = name + ".exe" if os.name == "nt" else name
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        path = os.path.join(folder, file)
        if os.path.isabs(folder) and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def cli_output(*command):
    """What a command line tool prints, or "" when it is missing, fails or hangs."""
    path = find_tool(command[0])
    if not path:
        return ""
    try:
        done = subprocess.run([path, *command[1:]], capture_output=True, text=True, errors="replace",
                              stdin=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def tailscale_label(run):
    """Headscale uses the Tailscale client, so only the control server tells them apart."""
    try:
        url = json.loads(run("tailscale", "debug", "prefs")).get("ControlURL") or ""
        host = urlsplit(url).hostname or ""
    except (ValueError, AttributeError):
        return "Tailscale or Headscale"
    if not url or host.endswith(".tailscale.com"):
        return "Tailscale"
    return "Headscale or another control server of your own"


def warp_label(run):
    """None for the standard Cloudflare client signed in to no team, which cannot lead back to this computer."""
    # The rest of this output identifies the account, so only this one line is looked at.
    if re.search(r"^\s*Account type:\s*Team\s*$", run("warp-cli", "registration", "show"), re.MULTILINE):
        return "Cloudflare WARP (Zero Trust)"
    return None


def other_route(names, run):
    """(place in the order, label) for an adapter that is not the home network, or None."""
    def has(*parts):
        return any(part in name for name in names for part in parts)

    def starts(*prefixes):
        return any(name.startswith(prefixes) for name in names)

    if has("wi-fi direct"):  # Windows' own hotspot; its name also says "virtual"
        return 1, "This computer's own hotspot or Wi-Fi Direct"
    if has(*INSIDE_PARTS) or starts(*INSIDE_STARTS):
        return None
    if has("tailscale"):
        return 2, tailscale_label(run)
    if has("warp"):
        label = warp_label(run)
        return (3, label) if label else None
    if has("wireguard") or starts("wg"):
        return 4, "WireGuard"
    if has("zerotier") or starts("zt"):
        return 4, "ZeroTier"
    if has("netbird") or "wt0" in names:
        return 4, "NetBird"
    if has("vpn", "tun") or starts("tap", "ppp"):
        return 5, "Another VPN"
    return None


def find_routes(adapters=None, run=cli_output):
    """(label, IPv4 address) for each way found to reach this machine, in the order to try them.
    Finding an address does not show that another device can reach it."""
    if adapters is None:
        import ifaddr
        adapters = ifaddr.get_adapters()
    adapters = list(adapters)
    home = lan_addresses(adapters)
    found = [(0, HOME_LABEL, address) for address in home]
    for adapter in adapters:
        usable = [ip for ip in adapter.ips if isinstance(ip.ip, str) and ip.ip not in home
                  and any(ipaddress.ip_address(ip.ip) in network for network in VPN_NETWORKS)]
        if not usable:
            continue
        names = {n.lower() for n in (adapter.name, adapter.nice_name, *(ip.nice_name for ip in usable))}
        kind = other_route(names, run)
        if kind:
            found += [(kind[0], kind[1], ip.ip) for ip in usable]
    routes = {}
    for _, label, address in sorted(found, key=lambda route: route[0]):
        routes.setdefault(address, label)
    return [(label, address) for address, label in routes.items()]


def parse_lan_address(text):
    return str(ipaddress.IPv4Address(text))


MDNS_TYPE = "_soundripple._tcp.local."


def clean_name(text):
    """A display name: no control characters, one space between words, at most NAME_LENGTH long.
    An empty result falls back to a fixed name."""
    words = ("".join(c for c in word if c.isprintable()) for word in str(text or "").split())
    name = " ".join(w for w in words if w)[:NAME_LENGTH].strip()
    return name or "SoundRipple relay"


def own_addresses():
    """Every IPv4 address of this machine."""
    try:
        import ifaddr
        return {ip.ip for adapter in ifaddr.get_adapters() for ip in adapter.ips if isinstance(ip.ip, str)}
    except Exception:
        return set()


def lan_networks(adapters=None):
    """This machine's home addresses as (address, prefix length), for joining."""
    if adapters is None:
        import ifaddr
        adapters = list(ifaddr.get_adapters())
    wanted = set(lan_addresses(adapters))
    return [(ip.ip, ip.network_prefix) for a in adapters for ip in a.ips
            if isinstance(ip.ip, str) and ip.ip in wanted]


def host_part(value):
    """The host name or address of a Host header value, lower case, without port or brackets."""
    value = str(value or "").strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else ""
    if value.count(":") == 1:
        value = value.split(":")[0]
    return value.rstrip(".")


async def advertise(port, host, named=None, name=None):
    """Announce the relay over mDNS until cancelled. A failure is logged, never raised.
    The record holds a fixed service name, a made-up host name, LAN addresses, the port and
    the display name (never the token, and not this machine's own host name unless that
    is the display name)."""
    try:
        from zeroconf import IPVersion
        from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf

        # With --host naming one address, only that one reaches the relay.
        addresses = named or [a for a in lan_addresses() if host in ("", "0.0.0.0", a)]
        if not addresses:
            log.warning("Not advertising: no home network address to use (see --lan-address)")
            return
        # Not this machine's host name, which can carry its owner's name.
        info = AsyncServiceInfo(MDNS_TYPE, "SoundRipple relay." + MDNS_TYPE, port=port,
                                parsed_addresses=addresses,
                                properties={"name": clean_name(name), "protocol": str(PROTOCOL_VERSION)},
                                server=f"soundripple-{secrets.token_hex(4)}.local.")
        zc = AsyncZeroconf(interfaces=addresses, ip_version=IPVersion.V4Only)
        try:
            await (await zc.async_register_service(info, allow_name_change=True))
            log.info("Advertising %s port %d on %s", MDNS_TYPE, port, ", ".join(addresses))
            await asyncio.Future()
        finally:
            await zc.async_close()
    except Exception:
        log.exception("Could not advertise the relay, which keeps running without it")


def find_token(given, environ, env_path):
    """The token from --token, else SOUNDRIPPLE_TOKEN, else the relay.env file, else None."""
    token = given or environ.get("SOUNDRIPPLE_TOKEN")
    if token:
        return token
    try:
        with open(env_path, encoding="utf-8-sig") as f:
            for line in f:
                key, _, value = line.strip().partition("=")
                if key == "SOUNDRIPPLE_TOKEN":
                    token = value.strip().strip("\"'")
    except FileNotFoundError:
        pass
    return token or None


NO_TOKEN = """No token found. A token is the password your apps use to reach the relay.
Make one:
    python3 -c "import secrets; print(secrets.token_urlsafe(32))"
Then save it in a file named relay.env next to relay.py, as one line:
    SOUNDRIPPLE_TOKEN=the-text-you-got
A relay you start by hand does not read relay.env: give it the same token with --token."""

MIN_TOKEN_LENGTH = 16


def token_problem(token):
    """Why this token cannot be used, or "" if it can. Never repeats the token."""
    if len(token) < MIN_TOKEN_LENGTH:
        return (f"The token is too short: it needs at least {MIN_TOKEN_LENGTH} characters, "
                "so it cannot be guessed. Make one with:\n"
                '    python3 -c "import secrets; print(secrets.token_urlsafe(32))"')
    return ""


def make_ssl_context(cert, key):
    """A server TLS context from a certificate chain file and its private key file."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    return context


def source_address(peer, headers, trust_proxy=False):
    """Who a request is from, as a string. A direct peer is taken as it is (an IPv6 one as
    its /64, since one machine holds a whole range). With trust_proxy (--trust-proxy), a
    proxy on this machine connects from loopback, so the address it passes on is used
    instead. Without it the headers are never read: anyone can send them."""
    try:
        ip = ipaddress.ip_address(str(peer[0]).split("%")[0])
    except (TypeError, IndexError, ValueError):
        return "unknown"
    if ip.is_loopback and trust_proxy:
        passed = headers.get("CF-Connecting-IP") or (headers.get("X-Forwarded-For") or "").split(",")[0]
        try:
            ip = ipaddress.ip_address(passed.strip())
        except ValueError:
            pass
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


class ProofLimit:
    """How often /hello may give a proof, in memory only: LIMIT times per source address and
    GLOBAL_LIMIT times in all, within WINDOW_S seconds. The table holds at most MAX_ADDRESSES
    addresses, the one used longest ago dropped first, and old times are dropped as they
    are met, so nothing a client sends makes it grow past those bounds."""
    LIMIT = 20
    GLOBAL_LIMIT = 200
    WINDOW_S = 60
    MAX_ADDRESSES = 1000

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.asked = OrderedDict()  # address -> times of its recent proofs, least recently used first
        self.given = deque()        # times of the proofs given to anyone

    def allow(self, address):
        """Whether a proof may be given now. If so, it is counted."""
        now = self.clock()
        while self.given and now - self.given[0] >= self.WINDOW_S:
            self.given.popleft()
        if len(self.given) >= self.GLOBAL_LIMIT:
            return False
        times = self.asked.get(address)
        if times is None:
            times = self.asked[address] = deque()
            while len(self.asked) > self.MAX_ADDRESSES:
                self.asked.popitem(last=False)
        else:
            self.asked.move_to_end(address)
        while times and now - times[0] >= self.WINDOW_S:
            times.popleft()
        if len(times) >= self.LIMIT:
            return False
        times.append(now)
        self.given.append(now)
        return True


class BadTokens:
    """Wrong tokens per source address, in memory only. An address that sends LIMIT of them
    within WINDOW_S seconds is refused for COOLDOWN_S seconds, even with the right token,
    so the token cannot be guessed quickly."""
    LIMIT = 10
    WINDOW_S = 60
    COOLDOWN_S = 300
    MAX_ADDRESSES = 1000

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.misses = {}  # address -> times of its recent wrong tokens
        self.until = {}   # address -> clock time its refusal ends

    def refused(self, address):
        end = self.until.get(address)
        if end is None:
            return False
        if self.clock() >= end:
            del self.until[address]
            self.misses.pop(address, None)
            return False
        return True

    def miss(self, address):
        """Note a wrong token from this address."""
        now = self.clock()
        recent = [t for t in self.misses.get(address, []) if now - t < self.WINDOW_S]
        recent.append(now)
        self.misses[address] = recent
        self._forget_old(now)
        if len(recent) >= self.LIMIT and address not in self.until:
            self.until[address] = now + self.COOLDOWN_S
            log.warning("Refusing %s for %d s after %d wrong tokens", address, self.COOLDOWN_S, len(recent))

    def _forget_old(self, now):
        for address in [a for a, end in self.until.items() if end <= now]:
            del self.until[address]
            self.misses.pop(address, None)
        if len(self.misses) > self.MAX_ADDRESSES:
            for address in [a for a, times in self.misses.items()
                            if a not in self.until and now - times[-1] >= self.WINDOW_S]:
                del self.misses[address]
        while len(self.misses) > self.MAX_ADDRESSES:  # still too many: the oldest go first
            self.misses.pop(next(iter(self.misses)))


def setup_link(token, routes, port, secure=False):
    """One soundripple://setup link carrying the token and every address, for an app to import.
    It holds the token, so it is only ever printed to a terminal (see show_setup)."""
    hosts = "".join(f"&host={quote(address + ':' + str(port), safe='')}" for _, address in routes)
    return f"soundripple://setup?v=1&token={quote(token, safe='')}&tls={int(secure)}{hosts}"


def show_setup(token, routes, port, out, secure=False):
    """Print the address lines to paste into an app. They hold the token, so they go
    only to a terminal window: never to a service log, a pipe or a file."""
    if not out.isatty():
        raise SystemExit("--show-setup prints your secret token, so it only writes to a terminal window. "
                         "Run it there yourself, without a pipe or a file.")
    if not token:
        raise SystemExit(NO_TOKEN)
    if not routes:
        raise SystemExit("No network address found. If you know this machine's address, "
                         "add --lan-address followed by that address.")
    print("Warning: these lines contain your secret token. Do not share or post them.", file=out)
    print("Ways found to reach this computer. Whether your phone can use one depends on your network:",
          file=out)
    for number, (label, address) in enumerate(routes, 1):
        print(f"  {number}. {address}  {label}", file=out)
    print("Apps that import a setup link (paste it into the app) can use this one line instead:", file=out)
    print(setup_link(token, routes, port, secure), file=out)
    print('Or copy all the lines below into "Relay addresses". The apps try them from the top.\n', file=out)
    # Nothing but address lines from here on, so the whole block can be pasted into an app.
    for _, address in routes:
        print(f"{'wss' if secure else 'ws'}://{address}:{port}/?token={quote(token, safe='')}", file=out)


class Client:
    def __init__(self, websocket, label, delay_ms=None):
        self.websocket = websocket
        self.label = label
        self.delay_ms = delay_ms           # None: the relay's own latency settings
        self.volume = None                 # speaker volume it asked for; None: leave the speaker's own
        self.last_audible = float("-inf")  # loop time of the last non-silent audio
        self.audible_since = 0.0           # loop time the current run of sound started
        self.restarted_at = 0.0            # loop time sound last began after more than IDLE_S without
        self.targets = []                  # (name, config) pairs this client plays to
        self.feed = None                   # shared audio, when it plays to several
        self.told = ([], [], [])           # the speaker status last sent to it


class Slot:
    """What is playing on one speaker right now."""
    def __init__(self, owner, reader, task, since, conf=None):
        self.conf = conf
        self.owner = owner
        self.reader = reader
        self.task = task
        self.since = since  # loop time the owner got the speaker


class Relay:
    SCAN_MAX_AGE = 20      # seconds a scan result is reused
    SILENCE_LEVEL = 50     # peak below this (of 32768) counts as silence
    IDLE_S = 4.0           # silent this long and another client can have the speaker
    HOLD_S = 300           # silent this long and the AirPlay session ends if nobody took it
    RECLAIM_GAP_S = 1.0    # silent this long and playing again counts as a fresh start
    TAKEOVER_S = 3.0       # sound this long from another client takes a speaker that is playing
    RETRY_S = 5.0         # wait after a failed AirPlay session before trying that speaker again
    KEEP_S = 600           # a speaker no scan finds stays known this long
    ASK_S = 2              # wait for a missed speaker to answer when asked at its own address
    REFRESH_S = 90         # background rescan interval, keeps the known speakers current
    SEARCH_S = 15          # rescan interval while a wanted speaker is still missing
    REMIND_S = 600         # how often the log repeats that a wanted speaker is still missing
    # Scans may disturb the audio, so space them out while a speaker session is open.
    # Stays well under KEEP_S, so one missed scan after a long cast drops nobody.
    STREAMING_REFRESH_S = 300
    RESCANS = 4            # scans tried before a requested speaker counts as not found
    # The zeroconf service types a browser listens to for AirPlay (pyatv reads what it heard).
    BROWSE_TYPES = ("_raop._tcp.local.", "_airplay._tcp.local.", "_device-info._tcp.local.")
    BROWSE_WARM_S = 1.5    # a new browser listens this long before the first scan reads it
    BROWSE_SCAN_S = 2      # longest a scan from the browser waits for a speaker that is slow to answer

    def __init__(self, default_targets, token, volume=None, credentials=None, udp_ports=None, browse=False,
                 known_file=None, name=None, allowed_hosts=(), own_hosts=own_addresses, trust_proxy=False, devices=None, lan=lan_networks):
        self.devices_joined = devices  # join.Devices, or None when joining is off
        self.lan = lan
        self.name = clean_name(name)  # a fixed name unless the operator gives one (--name)
        self.trust_proxy = trust_proxy  # read the source address from proxy headers (--trust-proxy)
        # Host header values that may get a /hello proof: "soundripple" (the well-known name the apps
        # try, on purpose), the names the operator gave, and this machine's addresses. Neither the
        # display name nor the host name is allowed by itself. Loopback is checked apart.
        self.allowed_hosts = {host_part(h) for h in allowed_hosts} | {"soundripple"}
        self.own_hosts = own_hosts
        self._own = (float("-inf"), frozenset())
        # With browse, a zeroconf browser stays open between scans, so a scan reads what it
        # has already heard instead of listening for five seconds every time.
        self.browse = browse
        self.aiozc = None
        self.browser = None
        self.bad_tokens = BadTokens()
        self.proof_limit = ProofLimit()
        self.volume = volume
        self.volume_tasks = set()  # keeps them from being garbage collected
        # Unused (control, timing) UDP port pairs. None leaves pyatv to pick random ports.
        self.free_ports = None if udp_ports is None else {
            (port, port + 1) for port in range(udp_ports[0], udp_ports[1], 2)}
        self.credentials = credentials or {}  # device id -> pairing credentials
        self.default_targets = default_targets
        self.token = token
        self.slots = {}      # device id -> Slot
        self.clients = set()
        self.closing = {}    # device id -> task of a released session that may still be closing
        self.retry_at = {}   # device id -> loop time before which a failed speaker is left alone
        self.failed = set()  # device ids whose last session failed and has not recovered
        self.rejected = set()  # device ids that refused the saved pairing
        self.dropped = {}    # device id -> loop time the speaker closed a session it had accepted
        self.checks = set()  # tasks asking such a speaker whether it is still there
        self.seen = {}       # device id -> (config, when a scan last found it)
        self.devices = []    # pyatv configs known now
        self.scanned_at = 0.0
        self.scan_lock = asyncio.Lock()
        # Addresses of speakers found before, kept in a file so a restart can ask them directly.
        self.known_file = known_file
        self.known = load_known(known_file)  # device id -> {"name", "address"}
        self.missing_since = None            # loop time a wanted speaker went missing, or None
        self.reminded_at = 0.0

    async def scan(self, force=False):
        async with self.scan_lock:
            if not force and self.devices and time.monotonic() - self.scanned_at < self.SCAN_MAX_AGE:
                return self.devices
            loop = asyncio.get_running_loop()
            found = await self._browse_scan(loop) if self.browse else []
            if not found:  # no browser, or it heard nothing: ask the whole network
                found = _speakers(await pyatv.scan(loop, timeout=5))
            asked = await self._ask_missed(loop, found)
            found += asked
            now = time.monotonic()
            for d in found:
                saved = self.credentials.get(d.identifier)
                if saved:
                    d.set_credentials(Protocol.RAOP, saved["credentials"])
                self.seen[d.identifier] = (d, now)
            # A receiver that is still there can go unanswered for a while.
            self.seen = {i: (d, at) for i, (d, at) in self.seen.items() if at == now or now - at < self.KEEP_S}
            self.devices = [d for d, _ in self.seen.values()]
            self.scanned_at = now
            self._remember(found)
            log.info("Found %d AirPlay receivers (%d by asking directly): %s", len(found), len(asked),
                     ", ".join(d.name for d in found))
            return self.devices

    async def _browse_scan(self, loop):
        """Speakers the open browser has heard. Starts the browser on first use. Any failure
        turns the browser off for good, and the plain scan takes over."""
        try:
            if self.aiozc is None:
                from zeroconf import IPVersion
                from zeroconf.asyncio import AsyncServiceBrowser, AsyncZeroconf

                self.aiozc = AsyncZeroconf(ip_version=IPVersion.V4Only)
                self.browser = AsyncServiceBrowser(self.aiozc.zeroconf, list(self.BROWSE_TYPES),
                                                    handlers=[lambda **_: None])
                await asyncio.sleep(self.BROWSE_WARM_S)
            return _speakers(await pyatv.scan(loop, timeout=self.BROWSE_SCAN_S,
                                              protocol={Protocol.RAOP, Protocol.AirPlay}, aiozc=self.aiozc))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("The open speaker browser failed, using plain scans instead")
            self.browse = False
            await self.close()
            return []

    async def close(self):
        """Stop the speaker browser, if one is open."""
        browser, aiozc = self.browser, self.aiozc
        self.browser = self.aiozc = None
        try:
            if browser is not None:
                await browser.async_cancel()
            if aiozc is not None:
                await aiozc.async_close()
        except Exception:
            log.exception("Closing the speaker browser failed")

    async def _ask_missed(self, loop, found):
        """Network-wide (multicast) discovery often misses a speaker that still answers
        when asked at its own address, so ask the known ones it just missed. After a
        restart nothing has been seen yet, so the addresses saved from earlier runs are
        asked too, but only while a wanted speaker is still missing: asking an address
        that has left the network keeps knocking on it until it expires."""
        answered = {d.identifier for d in found}
        now = time.monotonic()
        hosts = {str(d.address) for i, (d, at) in self.seen.items()
                 if i not in answered and now - at < self.KEEP_S}
        if self._wanted_missing(found + self.devices):
            hosts |= {k["address"] for i, k in self.known.items() if i not in answered and i not in self.seen}
        hosts = sorted(hosts)
        if not hosts:  # pyatv would treat an empty list as another network-wide scan
            return []
        try:
            replies = _speakers(await pyatv.scan(loop, timeout=self.ASK_S, hosts=hosts))
        except Exception:
            log.exception("Asking %s directly failed", ", ".join(hosts))
            return []
        return [d for d in replies if d.identifier not in answered]

    def _wanted_missing(self, devices):
        """Whether a speaker the relay is meant to play on is not among these devices. With no
        --target, any speaker will do, so only an empty list counts as missing."""
        if not self.default_targets:
            return not devices
        return any(self._match(w, devices) is None for w in self.default_targets)

    def _remember(self, found):
        """Save the addresses of the speakers just found, if any changed."""
        changed = False
        for d in found:
            entry = {"name": d.name, "address": str(d.address)}
            if self.known.get(d.identifier) != entry:
                self.known[d.identifier] = entry
                changed = True
        if changed and self.known_file:
            try:
                save_known(self.known_file, self.known)
            except OSError as ex:
                log.warning("Could not save the speaker addresses (%s)", ex)

    def _match(self, wanted, devices=None):
        """A device by name (any case), IP address or identifier."""
        w = wanted.strip().lower()
        for d in self.devices if devices is None else devices:
            ids = [d.identifier.lower()] + [i.lower() for i in d.all_identifiers]
            if w == d.name.lower() or w == str(d.address) or w in ids:
                return d
        return None

    async def resolve(self, wanted_names):
        """Turn requested names into device configs, rescanning while one is unknown."""
        if not self.devices:
            await self.scan()
        found = {n: self._match(n) for n in wanted_names}
        for _ in range(self.RESCANS):
            if all(found.values()):
                break
            await self.scan(force=True)
            found = {n: self._match(n) for n in wanted_names}
        for n, d in found.items():
            if d is None:
                log.error("AirPlay target not found: %s", n)
        return [(n, d) for n, d in found.items() if d is not None]

    async def _connect(self, conf):
        """Connect using the cached scan result, rescanning if that fails."""
        loop = asyncio.get_running_loop()
        try:
            return await asyncio.wait_for(pyatv.connect(conf, loop), timeout=8)
        except Exception as ex:
            log.info("Cached target %s failed (%s), rescanning", conf.name, ex)
        await self.scan(force=True)
        fresh = self._match(conf.identifier)
        if fresh is None:
            return None
        return await pyatv.connect(fresh, loop)

    async def _play(self, reader, name, conf, after=None):
        if after is not None:
            await asyncio.gather(after, return_exceptions=True)  # let the previous session close first
        ports = None
        if self.free_ports is not None:
            if not self.free_ports:
                log.error("No free UDP ports for %s, give --udp-ports a wider range", name)
                return
            ports = min(self.free_ports)
            self.free_ports.remove(ports)

        watch = getattr(reader, "watch", None)

        def accepted():
            client = getattr(reader, "owner", None)
            if client is not None:
                task = asyncio.create_task(self._tell_volume(client, reader.atv))
                self.volume_tasks.add(task)
                task.add_done_callback(self.volume_tasks.discard)
            if watch is not None:
                watch.accepted = True
            log.info("Streaming to %s", name)
            self.failed.discard(conf.identifier)

        try:
            atv = await self._connect(conf)
            if atv is None:
                return
            try:
                if ports:
                    raop = atv.settings.protocols.raop
                    raop.control_port, raop.timing_port = ports
                reader.on_open = accepted  # live_pcm calls it once the speaker has accepted
                # This runs in the session's own task, so other sessions keep their own delay.
                live_pcm.session_delay_ms.set(getattr(reader, "delay_ms", None))
                live_pcm.session_watch.set(watch)
                reader.atv = atv
                wanted = getattr(getattr(reader, "owner", None), "volume", None)
                if wanted is None:
                    wanted = self.volume
                if wanted is not None:
                    await self._volume_on(atv, name, wanted)  # stream_file takes no volume itself
                log.info("Connecting to %s", name)
                await atv.stream.stream_file(reader)
            finally:
                atv.close()
                log.info("Stopped streaming to %s", name)
        except Exception as ex:
            if watch is not None and watch.lost:
                log.info("Playback to %s ended after its connection was lost (%r)", name, ex)
            elif isinstance(ex, exceptions.AuthenticationError) and conf.identifier in self.credentials:
                self.rejected.add(conf.identifier)
                log.error("%s did not accept the saved pairing, pair it again", name)
            else:
                log.exception("Playback to %s failed", name)
        finally:
            if ports:
                self.free_ports.add(ports)

    async def _volume_on(self, atv, name, level):
        try:
            await atv.audio.set_volume(float(level))
        except Exception as ex:
            log.info("Could not set the volume of %s (%r)", name, ex)

    async def _tell_volume(self, client, atv):
        """Say how loud a speaker is, so the sender's slider starts from there."""
        try:
            level = client.volume if client.volume is not None else round(atv.audio.volume)
            await client.websocket.send(json.dumps({"type": "volume", "level": level}))
        except Exception as ex:
            log.debug("No volume to report (%r)", ex)

    def _set_volume(self, client, level):
        """Apply to every speaker this client is playing on; later sessions get it too."""
        client.volume = level
        for name, conf in client.targets:
            slot = self.slots.get(conf.identifier)
            atv = getattr(getattr(slot, "reader", None), "atv", None)
            if slot is not None and slot.owner is client and atv is not None:
                task = asyncio.create_task(self._volume_on(atv, name, level))
                self.volume_tasks.add(task)
                task.add_done_callback(self.volume_tasks.discard)

    def _token_ok(self, query):
        supplied = (query.get("token") or [""])[0]
        # As bytes: compare_digest refuses text that is not plain ASCII.
        if hmac.compare_digest(supplied.encode(), self.token.encode()):
            return True
        return self.devices_joined is not None and self.devices_joined.accepts(supplied)

    def _may_join(self, connection, request):
        """Whether this request comes from a device on the home network and joining is on.
        Behind a proxy (--trust-proxy) nobody can tell where a request came from."""
        if self.devices_joined is None or self.trust_proxy:
            return False
        try:
            return join.eligible(connection.remote_address, request.headers, self.lan(), self.own_hosts(), join.gateways())
        except Exception:
            log.exception("Could not read this machine's network addresses")
            return False

    def _who(self, connection, request):
        return source_address(connection.remote_address, request.headers, self.trust_proxy)

    @staticmethod
    def _loopback(connection):
        """Whether the TCP peer itself (not a header) is this machine."""
        try:
            return ipaddress.ip_address(str(connection.remote_address[0]).split("%")[0]).is_loopback
        except (TypeError, IndexError, ValueError):
            return False

    def _host_allowed(self, value, from_loopback=False):
        """Whether a Host header names this relay: a name it was told, or an address of this machine.
        A loopback name or address counts only for a request that came from this machine."""
        host = host_part(value)
        if not host:
            return False
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        if loopback:
            return from_loopback
        if host in self.allowed_hosts:
            return True
        now = time.monotonic()
        if now - self._own[0] > 60:
            self._own = (now, frozenset(self.own_hosts()))
        return host in self._own[1]

    def _tried(self, connection, request, query):
        """Check a request's token. "limited" means its source address is being refused,
        "bad" that the token is wrong (which counts against that address)."""
        who = self._who(connection, request)
        if self.bad_tokens.refused(who):
            return "limited"
        if self._token_ok(query):
            return "ok"
        self.bad_tokens.miss(who)
        return "bad"

    async def process_request(self, connection, request):
        """Plain HTTP: GET /hello says what this is, GET /devices lists the receivers; everything
        else is the WebSocket."""
        parts = urlsplit(request.path)
        if self.bad_tokens.refused(self._who(connection, request)):
            return connection.respond(HTTPStatus.TOO_MANY_REQUESTS, "too many wrong tokens, try again later\n")
        if parts.path == "/hello":
            query = parse_qs(parts.query)
            hello = dict(HELLO, name=self.name)
            if self._may_join(connection, request):
                hello["join"] = True
            nonce = query.get("nonce", [""])[0]
            host = request.headers.get("Host")
            ident = query.get("id", [""])[0]
            # The proof is keyed with what the app holds: the token, or its own device key.
            secret = self.token
            if ident:
                secret = (self.devices_joined and self.devices_joined.key_of(ident)) or ""
            if (NONCE_RE.fullmatch(nonce) and len(secret) >= PROOF_MIN_TOKEN
                    and self._host_allowed(host, self._loopback(connection))
                    and self.proof_limit.allow(self._who(connection, request))):
                hello["proof"] = hello_proof(secret, nonce, host)
            response = connection.respond(HTTPStatus.OK, json.dumps(hello))
            del response.headers["Content-Type"]  # respond() adds text/plain, and setting another would be a second
            response.headers["Content-Type"] = "application/json"
            return response
        if parts.path == "/join":
            return self._join(connection, request, parts)
        if parts.path != "/devices":
            return None
        query = parse_qs(parts.query)
        if self._tried(connection, request, query) != "ok":
            return connection.respond(HTTPStatus.UNAUTHORIZED, "bad token\n")
        devices = await self.scan(force="refresh" in query)
        defaults = {m.identifier for m in map(self._match, self.default_targets) if m is not None}
        now = asyncio.get_running_loop().time()
        body = json.dumps([
            {"name": d.name, "address": str(d.address), "id": d.identifier,
             "model": d.device_info.raw_model or "", "pairing": self._pairing_state(d),
             "model_name": "" if d.device_info.model == DeviceModel.Unknown else d.device_info.model_str,
             "port": d.get_service(Protocol.RAOP).port,
             "default": d.identifier in defaults,
             "in_use": self._in_use(d.identifier, now)}
            for d in sorted(devices, key=lambda d: d.name.lower())
        ])
        response = connection.respond(HTTPStatus.OK, body)
        response.headers["Content-Type"] = "application/json"
        return response

    def _join(self, connection, request, parts):
        """GET /join?name=...: a new key for an app on the home network."""
        if request.headers.get(join.HEADER) != "1" or not self._may_join(connection, request):
            return connection.respond(HTTPStatus.FORBIDDEN, "joining is only for apps on the home network\n")
        name = clean_name(parse_qs(parts.query).get("name", [""])[0])
        try:
            key = self.devices_joined.add(name, self._who(connection, request))
        except OSError:
            log.exception("Could not save a joined device")
            return connection.respond(HTTPStatus.INTERNAL_SERVER_ERROR, "could not save the new device\n")
        if key is None:
            return connection.respond(HTTPStatus.TOO_MANY_REQUESTS, "too many devices joined\n")
        log.info("Joined: %s (%s) from %s", name, key.split(".")[0], self._who(connection, request))
        response = connection.respond(HTTPStatus.OK, json.dumps({"key": key, "name": self.name}))
        del response.headers["Content-Type"]
        response.headers["Content-Type"] = "application/json"
        return response

    def _in_use(self, identifier, now):
        """Whether a client is playing on a speaker. A session held through a pause does not count."""
        slot = self.slots.get(identifier)
        return slot is not None and not slot.task.done() and now - slot.owner.last_audible <= self.IDLE_S

    def _pairing_state(self, conf):
        """"needed" (shows a code, not paired yet), "paired", "unsupported" or "none"."""
        wanted = conf.get_service(Protocol.RAOP).pairing
        if wanted in (PairingRequirement.Unsupported, PairingRequirement.Disabled):
            return "unsupported"
        if conf.identifier in self.rejected:
            return "needed"  # the saved pairing no longer works
        if conf.identifier in self.credentials:
            return "paired"
        return "needed" if wanted == PairingRequirement.Mandatory else "none"

    def _claim(self, client, name, conf):
        """Make this client the one playing on a speaker. The previous player is cut off first."""
        old = self.slots.get(conf.identifier)
        after = self.closing.pop(conf.identifier, None)
        since = asyncio.get_running_loop().time()
        if old is not None:
            old.reader.feed_eof()
            after = old.task
            if old.owner is client:
                since = old.since  # a restart, the speaker did not change hands
            else:
                log.info("%s taken from %s by %s", name, old.owner.label, client.label)
        self.dropped.pop(conf.identifier, None)
        reader = asyncio.StreamReader()
        reader.delay_ms = client.delay_ms
        reader.owner = client
        reader.shared = client.feed
        reader.watch = live_pcm.SessionWatch(name)
        task = asyncio.create_task(self._play(reader, name, conf, after))
        self.slots[conf.identifier] = Slot(client, reader, task, since, conf)

    def _may_claim(self, client, slot, now):
        """Whether a client that is playing now gets a speaker. A free or paused one is
        its at once. One that someone else is playing on takes TAKEOVER_S of sound, so a
        notification does not cut off music. A client that was already playing when it
        lost the speaker waits: only sound that started after the owner got it counts."""
        if slot is None:
            return True
        if slot.owner is client:
            return False
        if now - slot.owner.last_audible > self.IDLE_S:
            return True
        return client.audible_since >= slot.since and now - client.audible_since >= self.TAKEOVER_S

    def _may_retake(self, client, identifier, now):
        """A speaker that closed our session is left to whoever took it. Only a client
        that has since gone quiet and started again, or a new one, gets it back, so
        music that just keeps playing does not grab it."""
        since = self.dropped.get(identifier)
        if since is None:
            return True
        return (client.restarted_at >= since and client.audible_since >= since
                and now - client.audible_since >= self.TAKEOVER_S)

    def _release(self, identifier):
        slot = self.slots.pop(identifier, None)
        if slot is not None:
            slot.reader.feed_eof()
            self.closing[identifier] = slot.task
            return slot.task
        return None

    def _reap(self, identifier):
        """Drop a session that ended by itself. Takeover and release remove their
        slot first, so a finished task still listed here ended without the relay
        asking. While its player was playing, that means the speaker failed."""
        slot = self.slots.get(identifier)
        if slot is None or not slot.task.done():
            return
        del self.slots[identifier]
        now = asyncio.get_running_loop().time()
        watch = getattr(slot.reader, "watch", None)
        if watch is not None and watch.accepted and watch.closed_by_speaker:
            self.dropped[identifier] = now
            log.warning("%s closed our session, probably to play something else. Waiting for "
                        "the sender to pause and play again.", watch.name)
            task = asyncio.create_task(self._check_dropped(slot.conf, now))
            self.checks.add(task)
            task.add_done_callback(self.checks.discard)
            return
        if now - slot.owner.last_audible > self.IDLE_S:
            # Held through a pause, so something else may simply have taken the speaker.
            log.info("Session on %s ended during a pause", identifier)
            return
        self.failed.add(identifier)
        self.retry_at[identifier] = now + self.RETRY_S
        log.warning("Session on %s ended unexpectedly, retrying in %.0f s", identifier, self.RETRY_S)

    async def _check_dropped(self, conf, since):
        """A speaker that closed our session but no longer answers has gone away rather
        than been taken over, so it goes back to being retried."""
        loop = asyncio.get_running_loop()
        try:
            replies = _speakers(await pyatv.scan(loop, timeout=self.ASK_S, hosts=[str(conf.address)]))
        except Exception:
            log.exception("Asking %s directly failed", conf.address)
            return
        ident = conf.identifier
        if self.dropped.get(ident) != since or any(d.identifier == ident for d in replies):
            return
        del self.dropped[ident]
        self.failed.add(ident)
        self.retry_at[ident] = loop.time() + self.RETRY_S
        log.warning("%s no longer answers, retrying in %.0f s", conf.name, self.RETRY_S)

    def _status(self, client, targets):
        now = asyncio.get_running_loop().time()
        outside = [n for n, c in targets if c.identifier in self.dropped]
        taken = [n for n, c in targets
                 if n in outside
                 or c.identifier in self.slots and self.slots[c.identifier].owner is not client
                 and now - self.slots[c.identifier].owner.last_audible <= self.IDLE_S]
        unreachable = [n for n, c in targets
                       if (c.identifier in self.failed or self._pairing_state(c) == "needed")
                       and n not in taken]
        return taken, unreachable, outside

    async def _tell(self, client):
        """Send the client its speaker status if that changed."""
        status = self._status(client, client.targets)
        if status == client.told:
            return
        client.told = status
        body = {"type": "speakers", "taken": status[0], "unreachable": status[1]}
        if status[2]:
            body["outside"] = status[2]
        message = json.dumps(body)
        try:
            await asyncio.wait_for(client.websocket.send(message), timeout=1)
        except Exception as ex:  # a closing or stuck client must not hold up the rest
            log.info("Could not send status to %s: %s", client.label, ex)

    async def janitor(self):
        """End sessions nobody has played on for a long time, and report changes."""
        while True:
            await asyncio.sleep(1)
            now = asyncio.get_running_loop().time()
            for ident, slot in list(self.slots.items()):
                if slot.task.done():
                    self._reap(ident)
                elif now - slot.owner.last_audible > self.HOLD_S:
                    log.info("%s idle, freeing speaker", slot.owner.label)
                    self._release(ident)
            # Clients stop sending during silence, so changes are reported from here too.
            for client in list(self.clients):
                await self._tell(client)

    async def refresher(self):
        """Discovery misses speakers now and then, so keep looking while idle too. While a
        wanted speaker is still missing, look more often and say so in the log."""
        warm_up = self.RESCANS  # quick scans first, so the speaker list is full soon after a start
        while True:
            missing = self._wanted_missing(self.devices)
            await asyncio.sleep(0 if warm_up > 0 else self.SEARCH_S if missing else self.REFRESH_S)
            warm_up -= 1
            if self.slots and time.monotonic() - self.scanned_at < self.STREAMING_REFRESH_S:
                continue
            try:
                await self.scan(force=True)
            except Exception:
                log.exception("Background scan failed")
            self._report_search()

    def _report_search(self):
        """Log when a wanted speaker goes missing or comes back, and now and then while it stays missing."""
        now = time.monotonic()
        if not self._wanted_missing(self.devices):
            if self.missing_since is not None:
                log.info("Found the speakers again after %d s", now - self.missing_since)
            self.missing_since = None
            return
        if self.missing_since is None:
            self.missing_since = self.reminded_at = now
            log.warning("No AirPlay receiver found for %s. Still looking every %d s. Check that the speaker "
                        "is on and on the same network as this computer.",
                        ", ".join(self.default_targets) or "this relay", self.SEARCH_S)
        elif now - self.reminded_at >= self.REMIND_S:
            self.reminded_at = now
            log.warning("Still no AirPlay receiver for %s after %d s",
                        ", ".join(self.default_targets) or "this relay", now - self.missing_since)

    def _set_delay(self, client, delay_ms):
        """A running session cannot change its delay, so start the client's sessions again.
        Each speaker stays this client's throughout, so no other client can slip in."""
        if delay_ms is None or delay_ms == client.delay_ms:
            return
        client.delay_ms = delay_ms
        log.info("%s set the delay to %d ms", client.label, delay_ms)
        for name, conf in client.targets:
            self._reap(conf.identifier)
            if getattr(self.slots.get(conf.identifier), "owner", None) is client:
                self._claim(client, name, conf)

    async def handler(self, websocket):
        query = parse_qs(urlsplit(websocket.request.path).query)
        tried = self._tried(websocket, websocket.request, query)
        if tried != "ok":
            await websocket.close(code=4429 if tried == "limited" else 4401,
                                  reason="too many wrong tokens" if tried == "limited" else "bad token")
            return
        wanted = query.get("target") or self.default_targets
        label = "%s:%s" % tuple(websocket.remote_address[:2]) if websocket.remote_address else "client"
        log.info("Client connected: %s, targets: %s", label, wanted)

        targets = await self.resolve(wanted) if wanted else []
        if not targets:
            await websocket.close(code=4404, reason="no matching speaker")
            return

        client = Client(websocket, label, query_delay((query.get("delay") or [None])[0]))
        client.targets = targets
        if len(targets) > 1:
            client.feed = live_pcm.SharedFeed()
        self.clients.add(client)
        loop = asyncio.get_running_loop()
        total = 0
        peak = 0
        last = loop.time()
        # Debug aid: set SOUNDRIPPLE_DUMP to a file path to keep the raw PCM received.
        dump_path = os.environ.get("SOUNDRIPPLE_DUMP")
        dump = open(dump_path, "wb") if dump_path else None
        try:
            async for message in websocket:
                if not isinstance(message, bytes):
                    level = frame_volume(message)
                    if level is not None:
                        self._set_volume(client, level)
                    else:
                        self._set_delay(client, frame_delay(message))
                    continue
                if dump:
                    dump.write(message)
                total += len(message)
                samples = array("h")
                samples.frombytes(message[: len(message) // 2 * 2])
                level = 0
                if samples:
                    sparse = samples[::4]
                    level = max(max(sparse), -min(sparse))
                    peak = max(peak, level)
                now = loop.time()
                for _, conf in targets:
                    self._reap(conf.identifier)
                if level >= self.SILENCE_LEVEL:
                    if now - client.last_audible > self.RECLAIM_GAP_S:
                        client.audible_since = now
                    if now - client.last_audible > self.IDLE_S:
                        client.restarted_at = now
                    client.last_audible = now
                    for name, conf in targets:
                        if self._pairing_state(conf) == "needed":
                            continue  # it cannot play until paired
                        if now < self.retry_at.get(conf.identifier, 0):
                            continue
                        if not self._may_retake(client, conf.identifier, now):
                            continue
                        if self._may_claim(client, self.slots.get(conf.identifier), now):
                            self._claim(client, name, conf)
                if client.feed is not None:
                    client.feed.add(message)
                for _, conf in targets:
                    slot = self.slots.get(conf.identifier)
                    if slot is not None and slot.owner is client:
                        slot.reader.feed_data(message)
                await self._tell(client)
                if now - last >= 2:
                    log.info("%s: %d bytes so far, peak level %d%% over last 2s",
                             label, total, peak * 100 // 32768)
                    peak = 0
                    last = now
        except Exception as ex:  # connection dropped
            log.info("Client error: %s", ex)
        finally:
            self.clients.discard(client)
            if dump:
                dump.close()
            tasks = [t for t in (self._release(conf.identifier) for _, conf in targets
                                 if getattr(self.slots.get(conf.identifier), "owner", None) is client) if t]
            await asyncio.gather(*tasks)
            # With nobody left using a speaker, an old failure must not greet the next app.
            in_use = {conf.identifier for other in self.clients for _, conf in other.targets}
            gone = {conf.identifier for _, conf in targets} - in_use
            self.failed -= gone
            for identifier in gone:
                self.dropped.pop(identifier, None)
            log.info("Client disconnected: %s", label)


def load_credentials(path):
    """Pairing credentials saved by pair.py, keyed by device id. Missing file means none."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def hello_proof(token, nonce, host):
    """What /hello?nonce=... returns: it shows the relay knows the token without saying it.
    The host:port the client dialed is part of it, so a proof fetched through another
    address does not fit (a proxy that rewrites the Host header gets round that; wss with
    a pinned certificate is what stops it)."""
    return hmac.new(token.encode(), f"{nonce}|{host}".encode(), "sha256").hexdigest()


def load_known(path):
    """Speaker addresses saved by an earlier run: device id -> {"name", "address"}. A missing,
    unreadable or malformed file means none, and entries that are not usable are skipped."""
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        return {}
    known = {}
    for ident, entry in (data.items() if isinstance(data, dict) else ()):
        try:
            address = str(ipaddress.ip_address(entry["address"]))
            known[str(ident)] = {"name": str(entry.get("name", "")), "address": address}
        except (KeyError, TypeError, ValueError, AttributeError):
            pass
    return known


def save_known(path, known):
    """Write the saved speaker addresses in one step, so a crash cannot leave half a file."""
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(known, f, indent=1)
    os.replace(temp, path)


async def list_devices():
    found = _speakers(await pyatv.scan(asyncio.get_running_loop(), timeout=5))
    if not found:
        print("No AirPlay receivers found. Is this machine on the same network as the speakers?")
    for d in sorted(found, key=lambda d: d.name.lower()):
        print(f"{d.name}\t{d.address}\t{d.device_info.raw_model or ''}\t{d.identifier}")


async def run(relay, host, port, listening=None, ssl_context=None):
    """Serve until cancelled. listening(port) is told the port actually in use. With an
    ssl_context the port speaks TLS (wss://)."""
    asyncio.get_running_loop().set_exception_handler(quiet_unreachable)
    background = [asyncio.create_task(relay.janitor()), asyncio.create_task(relay.refresher())]
    try:
        # /devices is answered during the opening handshake, and waiting for one scan then
        # making another takes longer than the 10 s that websockets allows by default.
        async with serve(relay.handler, host, port, max_size=2**20, close_timeout=2,
                         open_timeout=30, process_request=relay.process_request,
                         ssl=ssl_context) as server:
            used = server.sockets[0].getsockname()[1]
            log.info("SoundRipple relay %s listening on %s:%d%s", VERSION, host, used, " (TLS)" if ssl_context else "")
            if listening:
                listening(used)
            await asyncio.Future()
    finally:
        for task in background:
            task.cancel()
        await relay.close()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", action="append", default=[],
                    help="AirPlay receiver (name, IP or id) used when a client names none; repeat for several")
    ap.add_argument("--list", action="store_true", help="show the AirPlay receivers found and exit")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--volume", type=float, default=None,
                    help="speaker volume 1-100 set when streaming starts (default: leave as is)")
    ap.add_argument("--latency-ms", type=int, default=200,
                    help="playout delay announced to the speaker (default 200; pyatv uses 1500)")
    ap.add_argument("--buffer-ms", type=int, default=150,
                    help="most audio the relay keeps queued, older is dropped (default 150)")
    ap.add_argument("--prebuffer-ms", type=int, default=80,
                    help="audio collected before playback starts (default 80)")
    ap.add_argument("--udp-ports", type=parse_udp_ports, default=None, metavar="FIRST-LAST",
                    help="UDP ports for AirPlay timing and control, two per speaker playing at once, "
                         "so a firewall rule can stay narrow (default: random)")
    ap.add_argument("--credentials", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "credentials.json"),
                    help="pairing credentials saved by pair.py, for receivers that ask for a code")
    ap.add_argument("--token", default=os.environ.get("SOUNDRIPPLE_TOKEN"),
                    help=f"the password apps use, at least {MIN_TOKEN_LENGTH} characters")
    ap.add_argument("--tls-cert", default=os.environ.get("SOUNDRIPPLE_TLS_CERT"), metavar="FILE",
                    help="certificate chain (PEM) to serve over TLS, so apps use wss:// (default: plain ws://)")
    ap.add_argument("--tls-key", default=os.environ.get("SOUNDRIPPLE_TLS_KEY"), metavar="FILE",
                    help="private key (PEM) for --tls-cert")
    ap.add_argument("--advertise", action=argparse.BooleanOptionalAction, default=True,
                    help="announce the relay on the home network over mDNS, with its display name "
                         "(default: on, --no-advertise turns it off)")
    ap.add_argument("--name", default=os.environ.get("SOUNDRIPPLE_NAME"),
                    help="display name apps show for this relay (default: SoundRipple relay; the machine's "
                         "host name is never sent unless you give it here)")
    ap.add_argument("--allowed-host", action="append", default=[], metavar="NAME",
                    help="a host name apps reach this relay by (a MagicDNS or VPN name), so /hello may "
                         "prove the token for it; repeat for several. This machine's own addresses and "
                         "--lan-address are allowed already")
    ap.add_argument("--trust-proxy", action="store_true",
                    help="read the source address from CF-Connecting-IP or X-Forwarded-For when a proxy "
                         "on this machine passes it on (default: never believe those headers)")
    ap.add_argument("--lan-address", action="append", type=parse_lan_address, metavar="IP",
                    help="address for --advertise (home network) and --show-setup, instead of the "
                         "ones found; repeat for several")
    ap.add_argument("--join", action=argparse.BooleanOptionalAction,
                    default=os.environ.get("SOUNDRIPPLE_JOIN", "1") != "0",
                    help="let apps on the home network join without the token, each with its own key "
                         "(default: on, --no-join turns it off)")
    ap.add_argument("--list-joined", action="store_true", help="show the apps that joined and exit")
    ap.add_argument("--forget", metavar="ID", help="remove a joined app (see --list-joined) and exit")
    ap.add_argument("--show-setup", action="store_true",
                    help="print the addresses to paste into an app, secret token included, and exit")
    args = ap.parse_args()
    if bool(args.tls_cert) != bool(args.tls_key):
        raise SystemExit("Give both --tls-cert and --tls-key, or neither.")
    if args.show_setup:
        env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "relay.env")
        token = find_token(args.token, os.environ, env_path)
        if token and token_problem(token):
            raise SystemExit(token_problem(token))
        show_setup(token,
                   [("Address you gave", a) for a in args.lan_address] if args.lan_address else find_routes(),
                   args.port, sys.stdout, secure=bool(args.tls_cert))
        return
    if args.list:
        await list_devices()
        return
    devices = join.Devices(os.path.join(os.path.dirname(os.path.abspath(args.credentials)), "devices.json"))
    if args.list_joined:
        for ident, name, joined, seen in devices.listing():
            days = [time.strftime("%Y-%m-%d", time.localtime(t)) for t in (joined, seen)]
            print(f"{ident}\t{name}\tjoined {days[0]}\tlast used {days[1]}")
        return
    if args.forget:
        if not devices.forget(args.forget):
            raise SystemExit("No joined app has that id.")
        print("Removed. Restart the relay to cut off a connection it has open now.")
        return
    if not args.token:
        raise SystemExit("Set --token or SOUNDRIPPLE_TOKEN")
    if token_problem(args.token):
        raise SystemExit(token_problem(args.token))
    ssl_context = None
    if args.tls_cert:
        try:
            ssl_context = make_ssl_context(args.tls_cert, args.tls_key)
        except (OSError, ssl.SSLError) as ex:
            raise SystemExit(f"Could not load the TLS certificate and key: {ex}")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    asyncio.get_running_loop().set_exception_handler(quiet_unreachable)
    live_pcm.enable(args.latency_ms, args.buffer_ms, args.prebuffer_ms)
    known_file = os.path.join(os.path.dirname(os.path.abspath(args.credentials)), "known_speakers.json")
    relay = Relay(args.target, args.token, args.volume, load_credentials(args.credentials), args.udp_ports,
                  browse=True, known_file=known_file, name=args.name,
                  allowed_hosts=[*args.allowed_host, *(args.lan_address or []),
                                 *([args.host] if args.host not in ("", "0.0.0.0", "::") else [])],
                  trust_proxy=args.trust_proxy, devices=devices if args.join else None)
    try:
        await relay.scan()
    except Exception:
        log.exception("The first search for speakers failed, the relay keeps searching")
    adverts = []

    def listening(port):
        if args.advertise:
            adverts.append(asyncio.create_task(advertise(port, args.host, args.lan_address, relay.name)))

    try:
        await run(relay, args.host, args.port, listening, ssl_context)
    finally:
        for task in adverts:
            task.cancel()
        await asyncio.gather(*adverts, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
