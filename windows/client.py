"""Network side of the SoundRipple Windows client, free of GUI and audio code.

The wire format is the one the relay expects: binary WebSocket frames of raw
16 bit little endian PCM, 44100 Hz, 2 channels. The audio comes from a source
object (see capture.py) that calls Streamer.feed() with PCM bytes.
"""
import http.client
import json
import os
import queue
import threading
import time
from collections import namedtuple
from urllib.parse import quote, urlsplit, urlunsplit

import numpy as np
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

CONNECT_TIMEOUT = 3       # seconds to open one address
NEXT_ADDRESS_DELAY = 0.2  # pause between two addresses of the list
ROUND_DELAY = 3           # pause after a full round through the list
SILENCE_PAUSE = 3         # stop sending after this much digital silence
SILENT_PEAK = 8           # peak (of 32768) at or below this counts as silence
MAX_QUEUED_CHUNKS = 25    # about half a second of audio, more is dropped
MIN_DELAY, MAX_DELAY, DELAY_STEP, DEFAULT_DELAY = 100, 2000, 50, 200  # playout delay in ms

CLOSE_BAD_TOKEN = 4401
CLOSE_NO_SPEAKER = 4404
CLOSE_REPLACED = 4000

FATAL_MESSAGES = {
    CLOSE_BAD_TOKEN: "The relay rejected the token. Check the address.",
    CLOSE_NO_SPEAKER: "The relay found none of the chosen speakers. "
                      "Choose speakers again or use the relay default.",
    CLOSE_REPLACED: "Another client took over the relay. Stopped.",
}

NO_SPEAKER_HERE = "None of the chosen speakers was found on this network. Choose speakers again."

Status = namedtuple("Status", "text level error notice", defaults=(False,))


def _name_list(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def speaker_notice(message):
    """The status text for a relay "speakers" frame: "" when all is well again,
    None for any other or malformed frame."""
    if not isinstance(message, str):
        return None
    try:
        data = json.loads(message)
        if data["type"] != "speakers":
            return None
        taken, unreachable = data["taken"], data["unreachable"]
        outside = data.get("outside", [])  # older relays never send it
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    for names in (taken, unreachable, outside):
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            return None
    taken = [n for n in taken if n not in outside]  # outside names are listed in both
    parts = []
    if outside:
        parts.append(f"{_name_list(outside)} stopped taking this audio, probably for another device. "
                     "To take it back, pause for 5 seconds and play again")
    if taken:
        parts.append(f"Another device is playing on {_name_list(taken)}")
    if unreachable:
        parts.append(f"Cannot reach {_name_list(unreachable)}, retrying")
    return ". ".join(parts)


def split_addresses(text):
    return text.split()


def check_addresses(addresses):
    """Return an error message for a bad address list, or None."""
    if not addresses:
        return "Enter at least one relay address"
    for a in addresses:
        if not a.startswith(("ws://", "wss://")):
            return "Each relay address must start with ws:// or wss://"
    return None


def host_of(address):
    """Host and port only, so the token in the query is never shown."""
    try:
        parts = urlsplit(address)
        host = parts.hostname or "relay"
        if ":" in host:
            host = f"[{host}]"
        return f"{host}:{parts.port}" if parts.port else host
    except ValueError:
        return "relay"


def cf_headers(cf_id, cf_secret):
    if not cf_id:
        return {}
    return {"CF-Access-Client-Id": cf_id, "CF-Access-Client-Secret": cf_secret or ""}


def clean_delay(value):
    """A usable playout delay in ms: a whole number in range and on a step, else the default."""
    if type(value) is not int:  # not a bool either: the relay wants a JSON integer
        return DEFAULT_DELAY
    return min(max((value + DELAY_STEP // 2) // DELAY_STEP * DELAY_STEP, MIN_DELAY), MAX_DELAY)


def stream_url(address, targets, delay=None):
    """The address with one &target=NAME per chosen speaker added, and &delay=N,
    which replaces any delay written in the address."""
    parts = urlsplit(address)
    query = parts.query
    if delay is not None:
        query = "&".join(p for p in query.split("&") if not p.startswith("delay="))
    for name in targets:
        query += ("&" if query else "") + "target=" + quote(name, safe="")
    if delay is not None:
        query += ("&" if query else "") + f"delay={delay}"
    return urlunsplit(parts._replace(query=query))


def devices_target(address):
    """(https flag, host, port, path with query) of GET /devices for a ws address."""
    parts = urlsplit(address)
    pairs = [p for p in parts.query.split("&") if p and not p.startswith("target=")]
    secure = parts.scheme == "wss"
    port = parts.port or (443 if secure else 80)
    path = "/devices" + ("?" + "&".join(pairs) if pairs else "")
    return secure, parts.hostname, port, path


def describe_error(exc):
    """A short reason for a failed connection. Never the raw message: some
    websockets errors repeat the full address, token included."""
    if isinstance(exc, InvalidStatus):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, TimeoutError):
        return "timed out"
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror.rstrip(".").lower()
    return "failed"


def fetch_devices(addresses, cf_id="", cf_secret=""):
    """Ask the relay for its AirPlay speakers, trying each address in turn.

    Returns (list of {"name","address","id","model"}, None) or (None, error text).
    """
    error = "Enter a relay address first"
    headers = cf_headers(cf_id, cf_secret)
    for address in addresses:
        try:
            secure, host, port, path = devices_target(address)
            conn_class = http.client.HTTPSConnection if secure else http.client.HTTPConnection
            conn = conn_class(host, port, timeout=4)
        except ValueError:
            continue
        try:
            conn.connect()
            conn.sock.settimeout(15)  # the relay may need a few seconds to scan
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            body = response.read()
            if response.status == 401:
                error = "The relay rejected the token"
            elif response.status != 200:
                error = f"Relay answered {response.status}"
            else:
                try:
                    devices = json.loads(body)
                    return [d for d in devices if "name" in d], None
                except (ValueError, TypeError):
                    error = "Unreadable speaker list from the relay"
        except OSError as exc:
            error = f"Cannot reach {host}:{port} ({describe_error(exc)})"
        finally:
            conn.close()
    return None, error


def find_relay(addresses, cf_id="", cf_secret=""):
    """Auto mode: is there a relay this PC can cast through right now?

    Tries each address in turn. Returns (address, None) for the first relay that
    answers, (None, error text) when one answers and refuses this PC, and
    (None, None) when none of them answers as a relay.
    """
    headers = cf_headers(cf_id, cf_secret)
    for address in addresses:
        try:
            secure, host, port, path = devices_target(address)
            if not host:
                continue
            conn_class = http.client.HTTPSConnection if secure else http.client.HTTPConnection
            conn = conn_class(host, port, timeout=CONNECT_TIMEOUT)
        except ValueError:
            continue
        try:
            conn.connect()
            conn.request("GET", path, headers=headers)
            try:
                status = conn.getresponse().status
            except TimeoutError:
                # A relay refuses a bad token at once. With a good one it may
                # still be looking for speakers before it answers.
                return address, None
        except (OSError, http.client.HTTPException, ValueError):
            continue
        finally:
            conn.close()
        if status == 200:
            return address, None
        if status == 401:
            return None, f"The relay at {host_of(address)} rejected the token. Check the address."
        if status == 403:
            return None, (f"The relay at {host_of(address)} refused the connection (HTTP 403). "
                          "Check the Cloudflare Access settings.")
    return None, None


def peak_of(pcm):
    samples = np.frombuffer(pcm, dtype="<i2")
    if samples.size == 0:
        return 0
    return max(int(samples.max()), -int(samples.min()))


class Streamer:
    """Sends audio to the first reachable relay address and keeps it connected.

    start() launches a worker thread; stop() returns at once. The worker never
    touches the GUI: the GUI reads status() now and then.
    """

    def __init__(self, addresses, targets=(), cf_id="", cf_secret="", source=None, label="",
                 delay=DEFAULT_DELAY):
        self.addresses = list(addresses)
        self.delay = delay    # set_delay() changes it while running; only the worker sends it
        self.label = label    # shown instead of host:port, for the engine inside this app
        self.targets = list(targets)
        self.headers = cf_headers(cf_id, cf_secret)
        self.source = source  # has start(feed), stop() and an error attribute
        self.chunks = queue.Queue(maxsize=MAX_QUEUED_CHUNKS)
        self._stop = threading.Event()
        self._thread = None
        self._text = "Starting"
        self._error = False
        self._where = None    # host:port while connected
        self._notice = ""     # speaker problem the relay last reported, "" when all is well
        self._level = 0.0
        self._level_at = 0.0
        self._last_loud = 0.0

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        self._last_loud = time.monotonic()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="soundripple-net", daemon=True)
        self._thread.start()
        if self.source:
            self.source.start(self.feed)

    def stop(self, wait=0):
        """Ask the worker to finish; with wait, also give it that many seconds to do so."""
        self._stop.set()
        if wait and self._thread:
            self._thread.join(wait)

    def set_delay(self, delay):
        """Use another playout delay, on the open connection and after a reconnect."""
        self.delay = delay

    def feed(self, pcm):
        """Called from the capture thread with each chunk of PCM."""
        peak = peak_of(pcm)
        now = time.monotonic()
        self._level, self._level_at = peak / 32768, now
        if peak > SILENT_PEAK:
            self._last_loud = now
        if self._where is None or now - self._last_loud > SILENCE_PAUSE:
            return
        try:
            self.chunks.put_nowait(bytes(pcm))
        except queue.Full:
            pass

    def status(self):
        now = time.monotonic()
        if self._where is None:
            return Status(self._text, 0.0, self._error)
        notice = self._notice
        problem = getattr(self.source, "error", "")
        if problem:
            return Status(f"{notice or 'Connected to ' + self._where}. {problem}", 0.0, True, bool(notice))
        if now - self._last_loud > SILENCE_PAUSE:
            return Status(notice or f"Connected to {self._where}, nothing playing", 0.0, False, bool(notice))
        level = self._level if now - self._level_at < 0.3 else 0.0
        return Status(notice or f"Streaming to {self._where}", level, False, bool(notice))

    def _set(self, text, error=False):
        self._text, self._error, self._where = text, error, None

    def _run(self):
        index = 0
        try:
            while not self._stop.is_set():
                address = self.addresses[index]
                where = self.label or host_of(address)
                self._set(f"Connecting to {where}")
                code, error = self._connect_once(address, where)
                if error:
                    self._set(f"Cannot reach {where} ({error})", error=True)
                    index = (index + 1) % len(self.addresses)
                    self._stop.wait(ROUND_DELAY if index == 0 else NEXT_ADDRESS_DELAY)
                    continue
                if code in FATAL_MESSAGES:
                    local = self.label and code == CLOSE_NO_SPEAKER
                    self._set(NO_SPEAKER_HERE if local else FATAL_MESSAGES[code], error=True)
                    return
                index = 0  # after a drop, start again with the nearest address
                if not self._stop.is_set():
                    self._set("Disconnected, retrying")
                    self._stop.wait(NEXT_ADDRESS_DELAY)
        finally:
            if self.source:
                self.source.stop()
            if self._stop.is_set():
                self._set("Stopped")

    def _connect_once(self, address, where):
        """Connect and stream until the connection ends. Returns (close code, None),
        or (None, reason) when the address could not be opened at all."""
        opened = False
        delay = self.delay
        try:
            with connect(stream_url(address, self.targets, delay),
                         additional_headers=self.headers or None,
                         open_timeout=CONNECT_TIMEOUT, close_timeout=2,
                         ping_interval=15, ping_timeout=15,
                         max_size=None, compression=None, proxy=None) as ws:
                opened = True
                return self._send_loop(ws, where, delay), None
        except Exception as exc:
            return None, (None if opened else describe_error(exc))

    def _send_loop(self, ws, where, delay):
        """Send until the connection ends. Returns the close code, or None.
        delay is the one the relay already has from the address."""
        while True:  # old audio is not worth sending after a reconnect
            try:
                self.chunks.get_nowait()
            except queue.Empty:
                break
        self._notice = ""  # a new connection starts with no known speaker problem
        self._where = where
        try:
            while not self._stop.is_set():
                # Read once per pass (at least every 50 ms, audio or not): the
                # relay sends speaker notices and close frames.
                try:
                    notice = speaker_notice(ws.recv(timeout=0))
                    if notice is not None:
                        self._notice = notice
                except TimeoutError:
                    pass
                wanted = self.delay
                if wanted != delay:
                    ws.send(json.dumps({"type": "delay", "ms": wanted}))
                    delay = wanted
                try:
                    pcm = self.chunks.get(timeout=0.05)
                except queue.Empty:
                    continue
                ws.send(pcm)
        except ConnectionClosed:
            pass
        finally:
            self._where = None
            self._notice = ""
            try:
                ws.close()
            except Exception:
                pass
        return ws.close_code


def settings_path():
    return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                        "SoundRipple", "settings.json")


DEFAULT_SETTINGS = {"mode": "auto", "addresses": "", "cf_id": "", "cf_secret": "", "targets": [],
                    "target_models": {}, "device": "", "theme": "system", "delay": DEFAULT_DELAY, "tour_seen": False,
                    "keep_in_tray": False, "start_in_tray": False,
                    "known_speakers": {}}  # name: model, from the last speaker list, for the tray menu
THEMES = ("system", "light", "dark")
# auto: a relay when one answers, else this PC. direct: this PC sends AirPlay itself.
MODES = ("auto", "direct", "relay")


def load_settings(path=None):
    try:
        with open(path or settings_path(), encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    settings = {k: saved.get(k, v) if isinstance(saved.get(k, v), type(v)) else v
                for k, v in DEFAULT_SETTINGS.items()}
    settings["delay"] = clean_delay(saved.get("delay"))
    if settings["theme"] not in THEMES:
        settings["theme"] = "system"
    if settings["mode"] not in MODES:
        settings["mode"] = "auto"
    return settings


def save_settings(settings, path=None):
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
    os.replace(tmp, path)
