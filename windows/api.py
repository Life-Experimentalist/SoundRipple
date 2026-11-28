"""The object the web page talks to (pywebview js_api). No GUI code in here.

Public methods are callable from JavaScript as pywebview.api.<name>(...).
Everything else starts with an underscore so pywebview leaves it alone.
"""
import math
import threading

import capture
import client

VERSION = "1.7"
NOT_CASTING = "Not casting"


class Api:
    def __init__(self, settings_file=None, source_factory=capture.Capture, list_devices=capture.list_devices,
                 title_bar=None):
        self._file = settings_file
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
        self._settings = merged
        try:
            client.save_settings(merged, self._file)
        except OSError:
            return False
        return True

    # Speakers

    def fetch_speakers(self, addresses, cf_id="", cf_secret=""):
        """Ask the relay which speakers it sees. Blocks for a few seconds, so call it with await."""
        found, error = client.fetch_devices(client.split_addresses(addresses or ""), cf_id or "", cf_secret or "")
        return {"devices": found, "error": error}

    # Start and stop

    def start(self, values):
        """Save the form and start sending. Returns an error text, or an empty string."""
        with self._lock:
            if self._streamer and self._streamer.running:
                return ""
            self.save_settings(values)
            s = self._settings
            addresses = client.split_addresses(s["addresses"])
            error = client.check_addresses(addresses)
            if error:
                self._message = (error, True)
                return error
            self._message = None
            self._meter = 0.0
            self._stopping = False
            self._streamer = client.Streamer(addresses, s["targets"], s["cf_id"], s["cf_secret"],
                                             source=self._source_factory(s["device"]))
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
