"""The object the web page talks to (pywebview js_api). No GUI code in here.

Public methods are callable from JavaScript as pywebview.api.<name>(...).
Everything else starts with an underscore so pywebview leaves it alone.
"""
import math
import threading

import capture
import client
import engine

VERSION = "1.7"
NOT_CASTING = "Not casting"
NO_SPEAKER_CHOSEN = "Choose at least one speaker first"
LOOKING = "Looking for the relay"
ROUTE_KEYS = ("mode", "addresses", "cf_id", "cf_secret")  # what decides where sound goes


class Api:
    def __init__(self, settings_file=None, source_factory=capture.Capture, list_devices=capture.list_devices,
                 title_bar=None, local_engine=None):
        self._file = settings_file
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
        merged = dict(self._settings)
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
        return {"devices": found, "error": error, "via": via}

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
        st = self._streamer
        running = bool(st and st.running)
        if not running:
            self._stopping = False
        if st and (running or not self._message):
            status = st.status()
        elif self._message:
            status = client.Status(self._message[0], 0.0, self._message[1])
        else:
            status = client.Status(NOT_CASTING, 0.0, False)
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
                "level": round(self._meter if running else 0.0, 1), "path": self._path}

    def shutdown(self):
        """Called when the window closes."""
        self._closing = True
        if self._streamer:
            self._streamer.stop(wait=1)
        self._engine.drain()
