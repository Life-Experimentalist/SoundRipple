"""Capture what this PC is playing (WASAPI loopback) as 44100 Hz stereo 16 bit PCM.

WASAPI loopback taps the audio before the Windows volume control, so the
volume slider does not change what is sent.
"""
import threading
import time

import numpy as np
import pyaudiowpatch as pyaudio
import soxr

TARGET_RATE = 44100
DEFAULT_LABEL = "System default output (follows what you hear)"
RETRY_DELAY = 2      # seconds before reopening after a failure
RECHECK_AFTER = 5    # while idle on the default output, look for a new default this often
IDLE_AFTER = 3       # no sound for this long counts as idle

# PortAudio crashes the app when two threads are in its setup or shutdown at once, and
# the window asks for the device list on a new thread each time.
_PORTAUDIO = threading.Lock()


def _default_loopback(p):
    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    speakers = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if speakers.get("isLoopbackDevice"):
        return speakers
    for dev in p.get_loopback_device_info_generator():
        if speakers["name"] in dev["name"]:
            return dev
    raise RuntimeError("No loopback device found for the default output")


def _named_loopback(p, name):
    for dev in p.get_loopback_device_info_generator():
        if dev["name"] == name:
            return dev
    raise RuntimeError(f"Audio device not found: {name}")


def list_devices():
    """Names of the loopback devices, one per output the PC can play on."""
    with _PORTAUDIO:
        p = pyaudio.PyAudio()
        try:
            return [d["name"] for d in p.get_loopback_device_info_generator()]
        finally:
            p.terminate()


class Capture:
    """Reads the chosen loopback device and passes PCM chunks of about 20 ms to feed().

    An empty device name means the system default output. The device is looked
    up again whenever the stream stops, and, for the default output, while
    nothing is playing, so a change of output device is followed.
    """

    def __init__(self, device=""):
        self.device = device
        self.error = ""
        self._feed = None
        self._stop = threading.Event()
        self._thread = None
        self._last_sound = 0.0

    def start(self, feed):
        self._feed = feed
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="soundripple-capture", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(2)  # let the stream close before the caller goes on

    def _run(self):
        while not self._stop.is_set():
            delay = 0.2  # a normal return means "look the device up again"
            try:
                self._capture_once()
            except Exception as exc:
                self.error = f"Audio capture problem: {exc}"
                delay = RETRY_DELAY
            self._stop.wait(delay)

    def _capture_once(self):
        with _PORTAUDIO:
            p = pyaudio.PyAudio()  # a new instance sees the current default output
        stream = None
        try:
            with _PORTAUDIO:
                dev = _named_loopback(p, self.device) if self.device else _default_loopback(p)
            rate = int(dev["defaultSampleRate"])
            channels = max(1, int(dev["maxInputChannels"]))
            resampler = soxr.ResampleStream(rate, TARGET_RATE, 2, dtype="int16") if rate != TARGET_RATE else None

            def on_audio(data, frames, info, status):
                a = np.frombuffer(data, dtype=np.int16).reshape(-1, channels)
                if channels == 1:
                    a = np.repeat(a, 2, axis=1)
                elif channels > 2:
                    a = a[:, :2]
                if a.any():
                    self._last_sound = time.monotonic()
                if resampler is not None:
                    a = resampler.resample_chunk(np.ascontiguousarray(a))
                self._feed(np.ascontiguousarray(a).tobytes())
                return (None, pyaudio.paContinue)

            with _PORTAUDIO:
                stream = p.open(format=pyaudio.paInt16, channels=channels, rate=rate, input=True,
                                input_device_index=dev["index"], frames_per_buffer=rate // 50,
                                stream_callback=on_audio)
            self.error = ""
            opened = self._last_sound = time.monotonic()
            while not self._stop.wait(0.5):
                if not stream.is_active():
                    return
                now = time.monotonic()
                if (not self.device and now - opened > RECHECK_AFTER
                        and now - self._last_sound > IDLE_AFTER):
                    return  # idle: reopen to pick up a changed default output
        finally:
            with _PORTAUDIO:
                if stream is not None:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass
                p.terminate()
