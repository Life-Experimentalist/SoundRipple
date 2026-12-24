"""The object the web page talks to (pywebview js_api). No GUI code in here.

Public methods are callable from JavaScript as pywebview.api.<name>(...).
Everything else starts with an underscore so pywebview leaves it alone.
"""
import math
import threading
from urllib.parse import parse_qs, urlsplit

import capture
import client
import discover
import engine

VERSION = "1.23"
NOT_CASTING = "Not casting"
NO_SPEAKER_CHOSEN = "Choose at least one speaker first"
LOOKING = "Looking for the relay"
ROUTE_KEYS = ("mode", "addresses", "cf_id", "cf_secret")  # what decides where sound goes


def phone_relay(address):
    """One saved relay address, taken apart for the "Set up your phone" panel."""
    try:
        parts = urlsplit(address)
        host = parts.hostname or ""
        token = parse_qs(parts.query).get("token", [""])[0]
    except ValueError:
        host, token = "", ""
    only_here = host in ("localhost", "::1", "0.0.0.0") or host.startswith("127.")
    return {"name": client.host_of(address), "line": address, "token": token, "only_here": only_here}


class Api:
    def __init__(self, settings_file=None, source_factory=capture.Capture, list_devices=capture.list_devices,
                 title_bar=None, local_engine=None, finder=discover.find,
                 joiner=None):
        self._file = settings_file
        self._finder = finder      # looks for a relay near this PC (tests give a fake one)
        self._joiner = joiner      # joins a relay on the home network, None leaves it alone
        self._nearby = None        # the relay find_nearby last offered, for use_nearby
        self._engine = local_engine or engine.Engine()  # starts only when first used
        self._source_factory = source_factory
        self._list_devices = list_devices
        self._settings = client.load_settings(settings_file)
        self._streamer = None
        self._stopping = False
        self._message = None   # (text, is_error) shown when there is no stream to report
        self._meter = 0.0
        self._title_bar = title_bar
        self._lock = threading.Lock()
        self._save_lock = threading.RLock()  # the page and the tray both save; only ever held briefly
        self._starting = False    # inside start(), which may spend seconds looking
        self._speakers_rev = 0    # counts speaker ticks made in the tray, so the page can follow
        self._path = ""           # auto mode: which way sound goes, for the page
        self._cast_route = None   # (via, addresses, cf_id, cf_secret) of the cast
        self._closing = False

    # Startup

    def get_state(self):
        """Everything the page needs to draw itself the first time."""
        return {"version": VERSION, "settings": dict(self._settings), "default_label": capture.DEFAULT_LABEL,
                "default_speakers": "Relay default: the speakers the relay was started with"}

    def get_devices(self):
        """Names of the audio outputs this PC can capture, or an error text."""
        try:
            return {"names": self._list_devices(), "error": ""}
        except Exception:
            return {"names": [], "error": "Could not list the audio devices of this PC"}

    def title_bar_dark(self, dark):
        """The page tells the window whether it is showing dark colours."""
        if self._title_bar:
            self._title_bar(bool(dark))

    # Settings

    def save_settings(self, values):
        """Keep the known keys of a settings dict, with the right types, and write the file."""
        with self._save_lock:
            return self._merge_settings(values)

    def _merge_settings(self, values):
        merged = dict(self._settings)
        if isinstance(values, dict) and isinstance(values.get("addresses"), str):
            values = dict(values, addresses=discover.expand_setup_links(values["addresses"]))
        for key, default in client.DEFAULT_SETTINGS.items():
            value = values.get(key, merged[key]) if isinstance(values, dict) else merged[key]
            if type(value) is type(default):  # exact, so True does not pass for a number
                merged[key] = value.strip() if isinstance(value, str) and key != "addresses" else value
        merged["delay"] = client.clean_delay(merged["delay"])
        if merged["theme"] not in client.THEMES:
            merged["theme"] = "system"
        if merged["mode"] not in client.MODES:
            merged["mode"] = self._settings["mode"]
        if any(merged[key] != self._settings[key] for key in ROUTE_KEYS):
            self._path = ""
        self._settings = merged
        try:
            client.save_settings(merged, self._file)
        except OSError:
            return False
        return True

    def set_delay(self, delay):
        """The delay slider was let go. Save it and hand it to a running cast.
        Returns the value in use."""
        with self._lock:
            self.save_settings({"delay": delay})
            if self._streamer and self._streamer.running:
                self._streamer.set_delay(self._settings["delay"])
            return self._settings["delay"]

    # Which way the sound goes

    def _decide(self, mode, addresses, cf_id, cf_secret):
        """Returns (via, answering relay address, error text). via is "relay" or
        "direct". Only auto mode looks on the network, and it sets the path line."""
        if mode != "auto":
            return mode, None, ""
        found, error, why = None, None, "no relay address is set"
        relays = client.split_addresses(addresses)
        if relays:
            why = "no relay answered"
            error = client.check_addresses(relays)
            if not error:
                found, error = client.find_relay(relays, cf_id, cf_secret)
        if error:
            self._path = ""
            return "", None, error
        if found:
            self._path = f"Using the relay at {client.host_of(found)}"
            return "relay", found, ""
        self._path = f"Using This PC ({why})"
        return "direct", None, ""

    # Speakers

    def prepare(self):
        """When this PC will be the sender, start the engine early so it has found
        the speakers by the time someone asks for the list."""
        mode = self._settings["mode"]
        if mode == "direct" or (mode == "auto" and not self._settings["addresses"].strip()):
            try:
                self._engine.address()
            except RuntimeError:
                pass  # choosing speakers or starting reports it

    def fetch_speakers(self, addresses, cf_id="", cf_secret="", mode=""):
        """Ask the relay, or this PC's own engine, which speakers it sees. "via"
        in the answer says which of the two was asked.
        Blocks for a few seconds, so call it with await."""
        if self._streamer and self._streamer.running:
            via, relays, cf_id, cf_secret = self._cast_route  # no new decision mid-cast
        else:
            addresses, cf_id, cf_secret = addresses or "", cf_id or "", cf_secret or ""
            via, answering, error = self._decide(mode or self._settings["mode"], addresses, cf_id, cf_secret)
            if error:
                return {"devices": None, "error": error, "via": via}
            relays = [answering] if answering else client.split_addresses(addresses)
        if via == "direct":
            try:
                relays, cf_id, cf_secret = [self._engine.address()], "", ""
            except RuntimeError as exc:
                return {"devices": None, "error": str(exc), "via": via}
        found, error = client.fetch_devices(relays, cf_id, cf_secret)
        if found:  # an empty list is more likely a missed scan than no speakers at all
            self.save_settings({"known_speakers": {d["name"]: d.get("model") or "" for d in found}})
        return {"devices": found, "error": error, "via": via}

    # A relay nearby (home network or VPN), offered on launch

    def find_nearby(self):
        """Look for a relay this PC does not have yet. Returns None, or {name, host, state}:
        "ready" when it proved it knows the saved token (use_nearby then connects with one click),
        "needs_setup" when it was found but there is no token for it yet (paste its setup link).
        Blocks for a few seconds, so call it with await. The token is never sent to a host
        that did not prove it holds it."""
        saved = client.split_addresses(self._settings["addresses"])
        # Nothing saved yet: a relay on this network can be joined without any typing.
        if self._joiner and not saved and self._settings["mode"] != "direct":
            joined = self._join()
            if joined:
                return joined
        try:
            found = self._finder(saved)
        except Exception:
            return None
        known = {urlsplit(a).hostname for a in saved}
        found = [r for r in found if r["host"] not in known]
        if not found:
            self._nearby = None
            return None
        relay = found[0]
        login = discover.saved_login(saved)
        self._nearby = relay if relay["verified"] and login else None
        if self._nearby:
            self._nearby = dict(relay, line=discover.address_line(relay, login[0]))
        return {"name": relay["name"], "host": relay["host"],
                "state": "ready" if self._nearby else "needs_setup"}

    def _join(self):
        try:
            relay = self._joiner()
        except Exception:
            return None
        if not relay:
            return None
        with self._save_lock:
            if self._settings["addresses"].strip():  # typed in the meantime
                return None
            self._merge_settings({"addresses": relay["line"]})
        return {"name": relay["name"], "host": relay["host"], "state": "joined",
                "addresses": self._settings["addresses"]}

    def use_nearby(self):
        """Put the relay find_nearby offered first in the saved addresses. Returns the new
        addresses text, or an empty string when there is nothing to use."""
        if not self._nearby:
            return ""
        with self._save_lock:
            lines = [self._nearby["line"], *client.split_addresses(self._settings["addresses"])]
            text = "\n".join(lines)
            self._merge_settings({"addresses": text})
        return self._settings["addresses"]

    def import_setup(self, text):
        """The address box text with any soundripple:// setup link replaced by its address lines."""
        return discover.expand_setup_links(str(text))

    # Set up your phone

    def phone_setup(self, addresses):
        """The relay addresses in the box, as a phone would need them. This PC's own
        engine is never listed: it listens on 127.0.0.1 only. The answer holds
        tokens, so it goes to the page and nowhere else."""
        return [phone_relay(a) for a in client.split_addresses(str(addresses))
                if not client.check_addresses([a])]

    # Pairing (this PC's engine only; a separate relay is paired where it runs)

    def begin_pairing(self, name):
        """Make a receiver show its code. Returns an error text, or an empty string."""
        return self._pairing_step(self._engine.begin_pairing, name)

    def finish_pairing(self, code):
        return self._pairing_step(self._engine.finish_pairing, str(code).strip())

    def cancel_pairing(self):
        return self._pairing_step(self._engine.cancel_pairing)

    def _pairing_step(self, step, *args):
        try:
            step(*args)
        except RuntimeError as exc:
            return str(exc)
        except Exception as exc:
            return f"Pairing failed ({type(exc).__name__}). Press Pair to try again."
        return ""

    # Start and stop

    def start(self, values):
        """Save the form and start sending. Returns an error text, or an empty string."""
        with self._lock:
            if self._streamer and self._streamer.running:
                return ""
            self._starting = True
            try:
                return self._start(values)
            finally:
                self._starting = False

    def _start(self, values):
        self.save_settings(values)
        s = self._settings
        if s["mode"] == "auto":
            self._message = (LOOKING, False)
        via, answering, error = self._decide(s["mode"], s["addresses"], s["cf_id"], s["cf_secret"])
        addresses, cf_id, cf_secret, label = [], "", "", ""
        if via == "relay":
            addresses = client.split_addresses(s["addresses"])
            cf_id, cf_secret = s["cf_id"], s["cf_secret"]
            error = client.check_addresses(addresses)
        elif via == "direct":
            error = "" if s["targets"] else NO_SPEAKER_CHOSEN
            if not error:
                try:
                    addresses = [self._engine.address()]
                    label = ", ".join(s["targets"])
                except RuntimeError as exc:
                    error = str(exc)
        if self._closing:
            return ""  # the window closed while we were looking
        if error:
            self._message = (error, True)
            return error
        self._message = None
        self._meter = 0.0
        self._stopping = False
        # For listing speakers during the cast, the relay that answered goes first.
        listing = sorted(addresses, key=lambda a: a != answering)
        self._cast_route = (via, listing, cf_id, cf_secret)
        self._streamer = client.Streamer(addresses, s["targets"], cf_id, cf_secret,
                                         source=self._source_factory(s["device"]), label=label,
                                         delay=s["delay"])
        self._streamer.start()
        return ""

    def stop(self):
        with self._lock:
            if self._streamer and self._streamer.running:
                self._streamer.stop()
                self._stopping = True

    def get_status(self):
        """Polled by the page a few times a second."""
        status, running = self._current()
        if not running:
            self._stopping = False
        text, level, error, notice = status
        self._meter = max(math.sqrt(level) * 100, self._meter * 0.7)
        if error:
            state = "error"
        elif not running:
            state = "idle"
        elif notice:
            state = "notice"
        elif text.startswith("Streaming"):
            state = "streaming"
        elif text.endswith("nothing playing"):
            state = "quiet"
        else:
            state = "connecting"
        return {"text": text, "state": state, "running": running, "stopping": self._stopping,
                "level": round(self._meter if running else 0.0, 1), "path": self._path,
                "speakers_rev": self._speakers_rev}

    def _current(self):
        """The status to show now, and whether a cast is running."""
        st, message = self._streamer, self._message
        running = bool(st and st.running)
        if st and (running or not message):
            return st.status(), running
        if message:
            return client.Status(message[0], 0.0, message[1]), running
        return client.Status(NOT_CASTING, 0.0, False), running

    # For the tray (tray.py). It calls these on the window's GUI thread, so they
    # never take self._lock, which start() holds while it looks for a relay.

    def _tray_view(self):
        """What the tray icon and its menu show. Changes nothing."""
        status, running = self._current()
        targets = self._settings["targets"]
        names = list(self._settings["known_speakers"])
        names += [name for name in targets if name not in names]
        return {"status": "Starting to cast" if self._starting and not running else status.text,
                "running": running, "starting": self._starting and not running,
                "speakers": [(name, name in targets) for name in names]}

    def _toggle_speaker(self, name):
        """A tick in the tray menu. Not during a cast, which keeps the speakers it started with."""
        with self._save_lock:
            if self._starting or (self._streamer and self._streamer.running):
                return
            targets = [t for t in self._settings["targets"] if t != name]
            if name not in self._settings["targets"]:
                targets.append(name)
            models = {**self._settings["known_speakers"], **self._settings["target_models"]}
            self.save_settings({"targets": targets, "target_models": {t: models.get(t, "") for t in targets}})
            self._speakers_rev += 1

    def shutdown(self):
        """Called when the window closes."""
        self._closing = True
        if self._streamer:
            self._streamer.stop(wait=1)
        self._engine.drain()
