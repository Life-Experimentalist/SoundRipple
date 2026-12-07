"""Finding the relay over a VPN or at home, and importing a setup link. No GUI code in here.

The design is in relay/DISCOVERY.md. In short: discovery finds an address, never the token.
Every probe is GET /hello?nonce=..., which needs no token. A host that was only found, never
told to us, gets the token only after its answer carries the right proof (an HMAC of the nonce
and the host:port we dialed, keyed with the token we already hold). A host that gives no proof,
or a wrong one, is never sent the token, however it was found. Only private and VPN addresses
are asked at all. The sources, in order: the well-known name "soundripple", the relay's own
mDNS announcement on the home network, the peers of the local Tailscale (or Headscale) client,
and the small subnet of another VPN adapter.
"""
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, quote, urlsplit

RELAY_PORT = 8765
WELL_KNOWN_NAME = "soundripple"
MDNS_TYPE = "_soundripple._tcp.local."
PROBE_TIMEOUT = 1.0     # seconds for one /hello
NAME_TIMEOUT = 2.0      # seconds for looking the well-known name up
MDNS_TIMEOUT = 1.5      # seconds spent listening for announcements
PROBE_WORKERS = 64
MAX_SWEEP_HOSTS = 254   # a /24 at most; bigger VPN networks are never swept
NAME_LENGTH = 40
LINK_PREFIX = "soundripple://"

# Adapters of VPNs that give a device a small subnet of its own. Tailscale is read from its
# client instead, WARP has no subnet to sweep, and containers and virtual machines are no VPN.
VPN_PARTS = ("wireguard", "zerotier", "netbird", "openvpn", "wintun", "tap-windows", "vpn")
VPN_STARTS = ("wg", "zt", "tap", "tun", "wt")
NOT_VPN_PARTS = ("tailscale", "warp", "docker", "vethernet", "vmware", "hyper-v", "virtualbox",
                 "wsl", "podman", "bluetooth", "loopback")
SKIP_RANGE = ipaddress.ip_network("100.64.0.0/10")  # what Tailscale uses: too big to sweep
DEVICE_KEY_RE = re.compile(r"(d-[0-9a-f]{12})\.[A-Za-z0-9_-]{32,64}")
PRIVATE_RANGES = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
# The only addresses discovery asks or sends the token to: private, or the VPN range (CGNAT).
# Never a public address, loopback or link-local.
ASKED_RANGES = PRIVATE_RANGES + (SKIP_RANGE,)
TAILSCALE_WINDOWS = r"C:\Program Files\Tailscale\tailscale.exe"
NO_WINDOW = 0x08000000  # keeps a console from flashing up when the app has no window of its own
SUFFIX = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")


def acceptable(host):
    """Whether discovery may ask this address: a private or VPN IPv4 address."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in network for network in ASKED_RANGES)


def clean_name(text):
    """A relay's display name for the page: printable, one space between words, short."""
    words = ("".join(c for c in word if c.isprintable()) for word in str(text or "").split())
    return " ".join(w for w in words if w)[:NAME_LENGTH].strip()


# Setup links

def parse_setup_link(text):
    """The relay address lines a soundripple://setup link stands for, or None when it is not
    a usable link. The lines hold the token, so they go to the settings and nowhere else."""
    try:
        parts = urlsplit(text.strip())
        query = parse_qs(parts.query)
    except ValueError:
        return None
    if parts.scheme != "soundripple" or parts.netloc != "setup" or query.get("v") != ["1"]:
        return None
    token = (query.get("token") or [""])[0]
    scheme = "wss" if query.get("tls") == ["1"] else "ws"
    lines = []
    for host in query.get("host", []):
        try:
            address, _, port = host.rpartition(":")
            if not address or not 0 < int(port) < 65536:
                continue
            urlsplit(f"//{host}").port  # raises for text that is no host and port
        except ValueError:
            continue
        if any(c in address for c in "/?#@ ") or not token:
            continue
        lines.append(f"{scheme}://{host}/?token={quote(token, safe='')}")
    return lines or None


def expand_setup_links(text):
    """The text with every line that is a setup link replaced by the address lines it stands for.
    Anything else, and a link that cannot be read, stays as it was."""
    out = []
    for line in str(text).splitlines():
        lines = parse_setup_link(line) if line.strip().startswith(LINK_PREFIX) else None
        out.extend(lines or [line])
    return "\n".join(out)


# What the saved addresses say

def saved_login(addresses):
    """(token, port, secure) from the first saved address that carries a token, or None. Without
    a token nothing can be asked of a relay, so there is nothing to discover for."""
    for address in addresses:
        try:
            parts = urlsplit(address)
            token = parse_qs(parts.query).get("token", [""])[0]
            if token and parts.hostname:
                return token, parts.port or RELAY_PORT, parts.scheme == "wss"
        except ValueError:
            continue
    return None


# Probing

def probe_hello(host, port, secure=False, token=None, timeout=PROBE_TIMEOUT):
    """Ask GET /hello?nonce=... at host:port. None unless it answers as a SoundRipple relay.
    Otherwise {"name", "verified"}. With a token, the answer must carry the proof for the
    host:port dialed, and a missing or wrong proof gives None; verified is then True. Without
    one nothing can be checked and verified is False. The token itself is never sent."""
    dialed = f"{host}:{port}"
    nonce = secrets.token_hex(16)
    conn = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(host, port, timeout=timeout)
    try:
        # A key this app got by joining names itself, so the relay proves with that key.
        mine = DEVICE_KEY_RE.fullmatch(token or "")
        path = f"/hello?nonce={nonce}" + (f"&id={mine[1]}" if mine else "")
        conn.request("GET", path, headers={"Host": dialed})
        response = conn.getresponse()
        body = response.read(2048)
        if response.status != 200:
            return None  # a relay from before /hello answers 426, and gets no proof, so no token
        data = json.loads(body)
        if not (isinstance(data, dict) and data.get("app") == "soundripple" and data.get("kind") == "relay"):
            return None
        name = clean_name(data.get("name")) if isinstance(data.get("name"), str) else ""
        if token is None:
            return {"name": name, "verified": False, **({"join": True} if data.get("join") is True else {})}
        proof = data.get("proof")
        want = hmac.new(token.encode(), f"{nonce}|{dialed}".encode(), "sha256").hexdigest()
        if isinstance(proof, str) and hmac.compare_digest(proof.encode(), want.encode()):
            return {"name": name, "verified": True}
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        pass
    finally:
        conn.close()
    return None


def probe_all(targets, secure, token=None, probe=probe_hello, allowed=acceptable):
    """[(host, port, answer)] for the (host, port) pairs that answered, in the order given.
    Addresses that are not acceptable are not asked. Probes run side by side."""
    targets = [t for t in dict.fromkeys(targets) if allowed(t[0])]
    if not targets:
        return []
    with ThreadPoolExecutor(min(PROBE_WORKERS, len(targets))) as pool:
        answers = list(pool.map(lambda t: probe(t[0], t[1], secure, token), targets))
    return [(h, p, a) for (h, p), a in zip(targets, answers) if a]


# Where to look

def resolve_name(name=WELL_KNOWN_NAME, port=RELAY_PORT, timeout=NAME_TIMEOUT, lookup=socket.getaddrinfo):
    """IPv4 addresses of a name, or none. A name that is slow to answer gives up after timeout."""
    found = []

    def work():
        try:
            found.extend(info[4][0] for info in lookup(name, port, socket.AF_INET, socket.SOCK_STREAM))
        except (OSError, UnicodeError):
            pass

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    return list(dict.fromkeys(found)) if not thread.is_alive() else []


def browse_mdns(timeout=MDNS_TIMEOUT):
    """[(address, port)] announced as _soundripple._tcp on the home network. What an announcement
    says is only a place to ask: the name and the token check come from /hello."""
    found = []
    try:
        from zeroconf import IPVersion, ServiceBrowser, Zeroconf

        class Listener:
            def add_service(self, zc, type_, name):
                info = zc.get_service_info(type_, name, timeout=1000)
                if info and isinstance(info.port, int) and 0 < info.port < 65536:
                    found.extend((ip, info.port) for ip in info.parsed_addresses(IPVersion.V4Only))

            def update_service(self, zc, type_, name):
                self.add_service(zc, type_, name)

            def remove_service(self, zc, type_, name):
                pass

        zc = Zeroconf(ip_version=IPVersion.V4Only)
        try:
            ServiceBrowser(zc, MDNS_TYPE, Listener())
            time.sleep(timeout)
        finally:
            zc.close()
    except Exception:
        pass
    return list(dict.fromkeys(found))


def find_tool(name):
    """A command's full path from the absolute folders of PATH, or the standard Windows install
    folder. Never the current folder, where a planted file would be run."""
    file = name + ".exe" if os.name == "nt" else name
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        path = os.path.join(folder, file)
        if os.path.isabs(folder) and os.path.isfile(path):
            return path
    if os.name == "nt" and name == "tailscale" and os.path.isfile(TAILSCALE_WINDOWS):
        return TAILSCALE_WINDOWS
    return None


def cli_output(*command):
    """What a command prints, or "" when it is missing, fails or hangs."""
    path = find_tool(command[0])
    if not path:
        return ""
    try:
        done = subprocess.run([path, *command[1:]], capture_output=True, text=True, errors="replace",
                              stdin=subprocess.DEVNULL, timeout=5, creationflags=NO_WINDOW if os.name == "nt" else 0)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout if done.returncode == 0 else ""


def tailscale_status(run=cli_output):
    """The parsed `tailscale status --json` of the local client (Headscale uses the same one), or
    {} when it is missing, stopped or says something unreadable."""
    try:
        data = json.loads(run("tailscale", "status", "--json"))
    except (ValueError, TypeError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def tailscale_peers(status):
    """IPv4 addresses of the online peers in a tailscale_status."""
    found = []
    try:
        for peer in status["Peer"].values():
            if peer.get("Online") is not True:
                continue
            for ip in peer.get("TailscaleIPs") or []:
                if ipaddress.ip_address(ip).version == 4:
                    found.append(str(ip))
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    return found


def well_known_names(status):
    """The names asked for the relay, fully qualified so that no search domain is appended:
    soundripple. and, when the client reports its MagicDNS suffix, soundripple.SUFFIX."""
    names = [WELL_KNOWN_NAME + "."]
    suffix = status.get("MagicDNSSuffix") or (status.get("CurrentTailnet") or {}).get("MagicDNSSuffix")
    if isinstance(suffix, str) and SUFFIX.fullmatch(suffix.strip(".").lower()):
        names.append(f"{WELL_KNOWN_NAME}.{suffix.strip('.').lower()}.")
    return names


def vpn_subnets(adapters=None):
    """Hosts of the small private networks that VPN adapters of this PC are on, own address left out.
    Only /24 or smaller, and never the Tailscale range: sweeping more is not cheap."""
    if adapters is None:
        try:
            import ifaddr
            adapters = ifaddr.get_adapters()
        except Exception:
            return []
    hosts = []
    for adapter in adapters:
        names = [n.lower() for n in (adapter.name, adapter.nice_name) if isinstance(n, str)]
        if any(p in n for n in names for p in NOT_VPN_PARTS):
            continue
        if not any(p in n for n in names for p in VPN_PARTS) and not any(n.startswith(VPN_STARTS) for n in names):
            continue
        for ip in adapter.ips:
            if not isinstance(ip.ip, str):  # IPv6 addresses are not strings
                continue
            try:
                own = ipaddress.ip_address(ip.ip)
                network = ipaddress.ip_network(f"{ip.ip}/{ip.network_prefix}", strict=False)
            except ValueError:
                continue
            if (network.prefixlen < 24 or own in SKIP_RANGE
                    or not any(own in private for private in PRIVATE_RANGES)):
                continue
            hosts += [str(h) for h in network.hosts() if h != own][:MAX_SWEEP_HOSTS]
    return list(dict.fromkeys(hosts))


# Putting it together

def find(addresses, resolve=resolve_name, run=cli_output, adapters=None, probe=probe_hello, browse=browse_mdns,
         allowed=acceptable):
    """Relays found without being told where, best source first: a list of {"host", "port", "secure",
    "name", "verified"}. The first source with an answer wins.

    With a saved token only relays that proved they know it are returned (verified is True), and
    nothing else is ever asked of the rest. Without one (a first setup) the hosts that say hello
    are listed unverified, to show that a relay is near: nothing can be sent to them."""
    login = saved_login(addresses)
    token, port, secure = login if login else (None, RELAY_PORT, False)
    status = None

    def tailscale():  # asked once, and only when a source needs it
        nonlocal status
        if status is None:
            status = tailscale_status(run)
        return status

    sources = (
        lambda: [(h, port) for n in well_known_names(tailscale()) for h in resolve(n, port)],
        lambda: browse(),
        lambda: [(h, port) for h in tailscale_peers(tailscale())],
        lambda: [(h, port) for h in vpn_subnets(adapters)],
    )
    for source in sources:
        found = probe_all(source(), secure, token, probe, allowed)
        if found:
            return [{"host": h, "port": p, "secure": secure, "name": a["name"], "verified": a["verified"]}
                    for h, p, a in found]
    return []


# Joining: on the home network a relay gives each app its own key, so nothing is typed

def attached(host, adapters=None):
    """Whether host is on a network this PC is plugged into or has on Wi-Fi, not behind a VPN."""
    if adapters is None:
        try:
            import ifaddr
            adapters = ifaddr.get_adapters()
        except Exception:
            return False
    try:
        there = ipaddress.ip_address(host)
    except ValueError:
        return False
    if not any(there in private for private in PRIVATE_RANGES):
        return False
    for adapter in adapters:
        names = [n.lower() for n in (adapter.name, adapter.nice_name) if isinstance(n, str)]
        if any(p in n for n in names for p in VPN_PARTS + NOT_VPN_PARTS) or any(
                n.startswith(VPN_STARTS) for n in names):
            continue
        for ip in adapter.ips:
            if isinstance(ip.ip, str) and ip.ip != host and there in ipaddress.ip_network(
                    f"{ip.ip}/{ip.network_prefix}", strict=False):
                return True
    return False


def ask_to_join(host, port, name, timeout=3.0):
    """The key the relay at host:port gives this app, or None."""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("GET", f"/join?name={quote(name, safe='')}",
                     headers={"Host": f"{host}:{port}", "X-SoundRipple-Join": "1"})
        response = conn.getresponse()
        body = response.read(2048)
        if response.status == 200:
            key = json.loads(body).get("key")
            if isinstance(key, str) and DEVICE_KEY_RE.fullmatch(key):
                return key
    except (OSError, http.client.HTTPException, ValueError, AttributeError, RecursionError):
        pass
    finally:
        conn.close()
    return None


def join_home(name=None, browse=browse_mdns, probe=probe_hello, ask=ask_to_join, near=attached):
    """Join the one relay on the home network that offers it: {"host", "port", "name", "line"},
    or None. Only announcements from a directly attached network count, and with offers from two
    addresses nothing is joined (a copied name proves nothing)
    so a person should choose."""
    found = probe_all(browse(), False, None, probe, near)
    offering = [(h, p, a) for h, p, a in found if a.get("join")]
    if len({(h, p) for h, p, _ in offering}) != 1:
        return None
    host, port, answer = offering[0]
    key = ask(host, port, clean_name(name or socket.gethostname()))
    if key is None:
        return None
    line = address_line({"host": host, "port": port, "secure": False}, key)
    return {"host": host, "port": port, "name": answer["name"], "line": line}


def address_line(relay, token):
    """The ws:// line, token included, for a relay returned by find."""
    return f"{'wss' if relay['secure'] else 'ws'}://{relay['host']}:{relay['port']}/?token={quote(token, safe='')}"


def candidates(addresses, **kw):
    """Address lines (with the saved token) of the relays that proved they know that token, or []."""
    login = saved_login(addresses)
    if login is None:
        return []
    return [address_line(r, login[0]) for r in find(addresses, **kw) if r["verified"]]
