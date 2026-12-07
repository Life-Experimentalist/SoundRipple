"""Joining from the home network: an app gets its own key without anyone typing the token.

The key is the app's identity (never its MAC address, which phones change). It is
"d-<id>.<secret>" and works wherever the token works. The rules are in DISCOVERY.md.
Keys are secrets like the token: never log or print the secret part.
"""
import ipaddress
import json
import os
import re
import secrets
import time

KEY_RE = re.compile(r"(d-[0-9a-f]{12})\.[A-Za-z0-9_-]{32,64}")
ID_RE = re.compile(r"d-[0-9a-f]{12}")
HEADER = "X-SoundRipple-Join"  # a web page cannot send it without a preflight, which fails
# Any of these means a proxy or a web browser is in the way, so the peer is not the app.
NOT_DIRECT = ("CF-Connecting-IP", "CF-Ray", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP",
              "Forwarded", "Via", "Origin", "Referer", "Sec-Fetch-Site", "Sec-Fetch-Mode")


def gateways(path="/proc/net/route"):
    """The routers of this machine (Linux; empty elsewhere). A router that forwards VPN or
    outside traffic under its own address would otherwise look like a device at home."""
    found = set()
    try:
        with open(path, encoding="ascii") as f:
            for line in f.readlines()[1:]:
                value = int(line.split()[2], 16)
                if value:  # little endian in the file
                    found.add(str(ipaddress.ip_address(value.to_bytes(4, "little"))))
    except (OSError, ValueError, IndexError, OverflowError):
        pass
    return found


def eligible(peer, headers, lan, own, routers=frozenset()):
    """Whether a request comes straight from a device on the home network. lan is this
    machine's home addresses as (address, prefix length); own is every address it has.
    Only the TCP peer counts: a header can say anything."""
    if any(headers.get(h) is not None for h in NOT_DIRECT):
        return False
    try:
        ip = ipaddress.ip_address(str(peer[0]).split("%")[0])
        host = str(headers.get("Host") or "")
        host = ipaddress.ip_address(host.rsplit(":", 1)[0] if host.count(":") == 1 else host)
    except (TypeError, IndexError, ValueError):
        return False
    # Our own address is where a tunnel or proxy on this machine connects from.
    if ip.is_loopback or str(ip) in own or str(ip) in routers:
        return False
    # The app must have dialed a home address of ours, and sit on that same network.
    return any(str(host) == address and ip in ipaddress.ip_network(f"{address}/{prefix}", strict=False)
               for address, prefix in lan)


class Devices:
    """The apps that joined, in a file only the owner can read. The file is read again when it
    changes, so removing a device takes effect without a restart."""
    MOST = 50
    PER_SOURCE = 5   # joins from one address in an hour
    PER_HOUR = 20    # joins from everyone in an hour

    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        self.table = {}   # id -> {"key", "name", "joined", "seen"}
        self.stamp = None
        self.recent = []  # (when, source) of joins in the last hour

    def _load(self):
        try:
            stat = os.stat(self.path)
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            self.table, self.stamp = {}, None
            return
        if stamp == self.stamp:
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            self.table = {i: d for i, d in data.items() if ID_RE.fullmatch(i)
                          and isinstance(d, dict) and KEY_RE.fullmatch(str(d.get("key", "")))}
        except (OSError, ValueError, AttributeError, RecursionError):
            self.table = {}
        self.stamp = stamp

    def _save(self):
        temp = self.path + ".tmp"
        with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(self.table, f, indent=1)
        os.replace(temp, self.path)
        self.stamp = None

    def add(self, name, source):
        """A new key for an app, or None when there are too many."""
        self._load()
        now = self.clock()
        self.recent = [(t, s) for t, s in self.recent if now - t < 3600]
        if (len(self.table) >= self.MOST or len(self.recent) >= self.PER_HOUR
                or sum(s == source for _, s in self.recent) >= self.PER_SOURCE):
            return None
        ident = "d-" + secrets.token_hex(6)
        key = f"{ident}.{secrets.token_urlsafe(32)}"
        self.table[ident] = {"key": key, "name": name, "joined": int(now), "seen": int(now)}
        self._save()
        self.recent.append((now, source))
        return key

    def key_of(self, ident):
        self._load()
        entry = self.table.get(ident)
        return entry["key"] if entry else None

    def accepts(self, supplied):
        """Whether this is the key of a joined app. Notes the day it was last used."""
        match = KEY_RE.fullmatch(supplied)
        key = match and self.key_of(match[1])
        if not key or not secrets.compare_digest(key, supplied):
            return False
        entry = self.table[match[1]]
        now = int(self.clock())
        if now - int(entry.get("seen", 0)) > 86400:
            entry["seen"] = now
            try:
                self._save()
            except OSError:
                pass
        return True

    def listing(self):
        """(id, name, joined, seen) of every device, no keys."""
        self._load()
        return [(i, d.get("name", ""), d.get("joined", 0), d.get("seen", 0)) for i, d in self.table.items()]

    def forget(self, ident):
        self._load()
        if self.table.pop(ident, None) is None:
            return False
        self._save()
        return True
