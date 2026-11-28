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
            if isinstance(value, type(default)):
                merged[key] = value.strip() if isinstance(value, str) and key != "addresses" else value
        if merged["theme"] not in client.THEMES:
            merged["theme"] = "system"
        if merged["mode"] not in client.MODES:
            merged["mode"] = self._settings["mode"]
        self._settings = merged
        try:
            client.save_settings(merged, self._file)
        except OSError:
            return False
        return True

    # Speakers

    def prepare(self):
        """In "This PC" mode, start the engine early so it has found the speakers
        by the time someone asks for the list."""
        if self._settings["mode"] == "direct":
            try:
                self._engine.address()
            except RuntimeError:
                pass  # choosing speakers or starting reports it

    def fetch_speakers(self, addresses, cf_id="", cf_secret="", mode=""):
        """Ask the relay, or this PC's own engine, which speakers it sees.
        Blocks for a few seconds, so call it with await."""
        if (mode or self._settings["mode"]) == "direct":
            try:
                addresses, cf_id, cf_secret = self._engine.address(), "", ""
            except RuntimeError as exc:
                return {"devices": None, "error": str(exc)}
        found, error = client.fetch_devices(client.split_addresses(addresses or ""), cf_id or "", cf_secret or "")
        return {"devices": found, "error": error}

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
            cf_id, cf_secret, label = s["cf_id"], s["cf_secret"], ""
            if s["mode"] == "direct":
                addresses, cf_id, cf_secret = [], "", ""
                error = "" if s["targets"] else NO_SPEAKER_CHOSEN
                if not error:
                    try:
                        addresses = [self._engine.address()]
                        label = ", ".join(s["targets"])
                    except RuntimeError as exc:
                        error = str(exc)
            else:
                addresses = client.split_addresses(s["addresses"])
                error = client.check_addresses(addresses)
            if error:
                self._message = (error, True)
                return error
            self._message = None
            self._meter = 0.0
            self._stopping = False
            self._streamer = client.Streamer(addresses, s["targets"], cf_id, cf_secret,
                                             source=self._source_factory(s["device"]), label=label)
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
                "level": round(self._meter if running else 0.0, 1)}

    def shutdown(self):
        """Called when the window closes."""
        if self._streamer:
            self._streamer.stop(wait=1)
        self._engine.drain()
