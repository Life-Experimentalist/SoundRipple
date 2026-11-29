"""Live raw PCM audio source for pyatv's RAOP/AirPlay streamer.

The phone sends 16 bit little endian PCM at the rate and channel count the
AirPlay session asks for (44100 Hz stereo). Data arrives in an
asyncio.StreamReader. If the stream runs dry we play silence so the HomePod
session stays alive; when the sender disconnects (EOF) and the buffer is
empty the stream ends cleanly.
"""
import asyncio
import contextvars
import logging
import sys
import time
from array import array

import pyatv.protocols.raop as raop
from pyatv.protocols.raop.audio_source import AudioSource
from pyatv.support.metadata import EMPTY_METADATA

log = logging.getLogger("relay")

# Cap on buffered audio: anything older is dropped, so this is also the most
# delay the relay itself can add. Set with enable(buffer_ms=...).
MAX_BUFFER_SECONDS = 0.15
# Audio to collect before playback starts, and again after any under-run.
PREBUFFER_SECONDS = 0.08
# Playout delay in ms for the AirPlay session run by the current task, when the client
# asked for one. None keeps the delay given to enable().
session_delay_ms = contextvars.ContextVar("session_delay_ms", default=None)
# What happened to the control connection of the AirPlay session run by the current task.
session_watch = contextvars.ContextVar("session_watch", default=None)


class SessionWatch:
    """What happened to one speaker session's control connection. pyatv keeps sending
    audio without noticing that the speaker has closed it."""

    def __init__(self, name=""):
        self.name = name
        self.accepted = False  # the relay sets this once the speaker has taken the session
        self.lost = False      # the connection ended without us closing it
        self.error = None      # what ended it; None when the speaker closed it normally
        self._feedback = 200

    @property
    def closed_by_speaker(self):
        """The far end closed it, as opposed to the network dropping out."""
        return self.lost and (self.error is None or isinstance(self.error, ConnectionResetError))

    def attach(self, connection):
        original_lost, send = connection.connection_lost, connection.send_and_receive

        def connection_lost(exc):
            ours = connection.transport is None  # pyatv's close() clears it before this runs
            original_lost(exc)
            if not ours:
                self.lost, self.error = True, exc
                log.warning("%s: connection lost, %s", self.name,
                            "closed by the speaker" if exc is None else repr(exc))

        async def send_and_receive(method, uri, *args, **kwargs):
            # pyatv ignores what comes back from its keep-alive, so log when that changes.
            try:
                response = await send(method, uri, *args, **kwargs)
            except Exception as ex:
                if uri == "/feedback":
                    self._keepalive(type(ex).__name__)
                raise
            if uri == "/feedback":
                self._keepalive(response.code)
            return response

        connection.connection_lost = connection_lost
        connection.send_and_receive = send_and_receive

    def _keepalive(self, outcome):
        if outcome != self._feedback:
            self._feedback = outcome
            log.info("%s: keep-alive answer is now %s", self.name, outcome)


def watch_connections():
    """Have pyatv's AirPlay control connections report to session_watch."""
    original = getattr(raop, "http_connect", None)
    if original is None:
        log.warning("This pyatv version cannot tell when a speaker closes a session")
        return
    if getattr(original, "watched", False):
        return

    async def http_connect(address, port):
        connection = await original(address, port)
        watch = session_watch.get()
        if watch is not None:
            watch.attach(connection)
        return connection

    http_connect.watched = True
    raop.http_connect = http_connect


def buffering_for(delay_ms):
    """(most audio kept queued, audio collected before playing) in seconds for a client's
    delay. 200 ms gives the tuned 0.15 and 0.08."""
    prebuffer = min(max(delay_ms * 0.4, 40), 600)
    return (prebuffer + 70) / 1000, prebuffer / 1000


def _to_network_order(data):
    """AirPlay wants 16 bit samples big endian; pyatv's own sources swap too."""
    samples = array("h", data)
    if sys.byteorder == "little":
        samples.byteswap()
    return samples.tobytes()


class LivePcmSource(AudioSource):
    def __init__(self, reader, sample_rate, channels, sample_size):
        self._reader = reader
        self._rate = sample_rate
        self._channels = channels
        self._size = sample_size
        self._buf = bytearray()
        self._eof = False
        self._data = asyncio.Event()
        self._primed = False
        delay_ms = getattr(reader, "delay_ms", None)  # set by the relay when the client chose one
        buffer_s, prebuffer_s = ((MAX_BUFFER_SECONDS, PREBUFFER_SECONDS) if delay_ms is None
                                 else buffering_for(delay_ms))
        self._limit = int(sample_rate * channels * sample_size * buffer_s) // 4 * 4
        self._prebuffer = int(sample_rate * channels * sample_size * prebuffer_s)
        self._underruns = 0
        self._dropped = 0
        self._reads = 0
        self._last_log = time.monotonic()
        log.info("AirPlay negotiated: %d Hz, %d channels, %d bytes per sample",
                 sample_rate, channels, sample_size)
        self._pump_task = asyncio.ensure_future(self._pump())

    async def _pump(self):
        try:
            while True:
                chunk = await self._reader.read(16384)
                if not chunk:
                    break
                self._buf += chunk
                if len(self._buf) > self._limit:
                    # Drop the oldest audio to stay close to live.
                    self._dropped += len(self._buf) - self._limit
                    del self._buf[: len(self._buf) - self._limit]
                self._data.set()
        finally:
            self._eof = True
            self._data.set()

    async def close(self):
        self._pump_task.cancel()

    async def readframes(self, nframes):
        watch = getattr(self._reader, "watch", None)
        if watch is not None and watch.lost:
            return AudioSource.NO_FRAMES  # nobody is listening, so let pyatv end the session
        need = nframes * self._channels * self._size
        self._reads += 1
        now = time.monotonic()
        if now - self._last_log >= 2:
            log.info("Source: %d reads, %d under-runs, %d bytes dropped, buffer %d bytes",
                     self._reads, self._underruns, self._dropped, len(self._buf))
            self._last_log = now
        if self._primed and len(self._buf) < need and not self._eof:
            # Ride out network jitter, only while playing. pyatv does the pacing, so with
            # nothing coming in a wait here would make a held session fall behind.
            self._data.clear()
            try:
                await asyncio.wait_for(self._data.wait(), timeout=0.02)
            except asyncio.TimeoutError:
                pass
        else:
            await asyncio.sleep(0)  # let the pump run even when pyatv is catching up
        if not self._primed:
            # Hold back until a cushion is built so network jitter does not cause gaps.
            if len(self._buf) >= self._prebuffer or self._eof:
                self._primed = True
            else:
                return bytes(need)
        if len(self._buf) >= need:
            out = bytes(self._buf[:need])
            del self._buf[:need]
            return _to_network_order(out)
        if self._eof:
            if not self._buf:
                return AudioSource.NO_FRAMES
            out = bytes(self._buf[: len(self._buf) // 2 * 2])
            self._buf.clear()
            return _to_network_order(out)
        # Under-run: play silence for this packet and keep the session alive.
        self._underruns += 1
        self._primed = False
        return bytes(need)

    async def get_metadata(self):
        return EMPTY_METADATA

    @property
    def sample_rate(self):
        return self._rate

    @property
    def channels(self):
        return self._channels

    @property
    def sample_size(self):
        return self._size

    @property
    def duration(self):
        return 0


async def _open_live_source(source, sample_rate, channels, sample_size):
    # pyatv opens the source only after the speaker has accepted the session.
    on_open = getattr(source, "on_open", None)
    if on_open:
        on_open()
    return LivePcmSource(source, sample_rate, channels, sample_size)


def enable(latency_ms=None, buffer_ms=None, prebuffer_ms=None):
    """Make atv.stream.stream_file(StreamReader) read raw PCM from the reader.

    latency_ms overrides the playout delay pyatv announces to the receiver
    (pyatv's default is 1500 ms; this relay defaults to 200 ms, set in relay.py).
    Lower means less delay but less room for network jitter.
    """
    global MAX_BUFFER_SECONDS, PREBUFFER_SECONDS
    if buffer_ms is not None:
        MAX_BUFFER_SECONDS = buffer_ms / 1000
    if prebuffer_ms is not None:
        PREBUFFER_SECONDS = prebuffer_ms / 1000
    raop.open_source = _open_live_source
    watch_connections()
    if latency_ms is not None:
        from pyatv.protocols.raop.protocols import StreamContext

        original_reset = StreamContext.reset

        def reset(self):
            original_reset(self)
            wanted = session_delay_ms.get()
            if wanted is None:
                wanted = latency_ms
            self.latency = int(self.sample_rate * wanted / 1000)
            log.info("Playout latency set to %d ms (%d frames)", wanted, self.latency)

        StreamContext.reset = reset
