"""Android only: the relay run inside the app ("This phone" mode), so no separate relay is needed.

Like windows/engine.py, it listens only on 127.0.0.1, with a token made fresh each run,
and the app talks to it the same way it talks to a relay somewhere else. It never
advertises itself and never pairs.
"""
import asyncio
import functools
import logging
import os
import secrets
import threading

# protobuf has no compiled part for Android, so ask for its pure Python one before
# anything imports it.
os.environ["PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION"] = "python"

import pyatv.const

import live_pcm
import relay

log = logging.getLogger("relay")

LATENCY_MS = 200    # relay.py's default
START_TIMEOUT = 15  # seconds for the engine to start listening
DRAIN_TIMEOUT = 3   # seconds stop() waits for speaker sessions to end properly
STOP_TIMEOUT = 8    # seconds stop() then waits for the engine's thread
OPEN_TIMEOUT = 30   # seconds a request may take to be answered, /devices included

# relay.run() keeps websockets' limit of 10 s, and /devices is answered inside it. Waiting
# for the background scan and then scanning again takes longer, and the request was dropped.
# An open_timeout given by relay.run() itself would win over this one.
relay.serve = functools.partial(relay.serve, open_timeout=OPEN_TIMEOUT)

_lock = threading.Lock()
_engine = None
_hooked = False


def _describe(ex):
    text = str(ex)
    return f"{type(ex).__name__}: {text}" if text else type(ex).__name__


class _Relay(relay.Relay):
    """Keeps why the latest scan failed: /devices only answers "error 500" then, and the
    app has to show the reason."""
    scan_error = ""

    async def scan(self, force=False):
        try:
            devices = await super().scan(force)
        except Exception as ex:
            self.scan_error = _describe(ex)
            raise
        self.scan_error = ""
        return devices


class _Engine:
    """One run of the relay on its own thread."""

    def __init__(self):
        self.address = None
        self.failure = ""
        self.relay = None
        self.loop = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, name="audiobridge-engine", daemon=True)

    def _run(self):
        try:
            asyncio.run(self._main())
        except asyncio.CancelledError:
            pass  # stop()
        except BaseException as ex:
            self.failure = _describe(ex)
            log.exception("The engine stopped")
        finally:
            self.ready.set()

    async def _main(self):
        global _hooked
        if not _hooked:
            live_pcm.enable(LATENCY_MS)  # wraps pyatv again on every call, so only once
            _hooked = True
        token = secrets.token_urlsafe(24)
        self.relay = _Relay([], token)
        self.loop = asyncio.get_running_loop()

        def listening(port):
            self.address = f"ws://127.0.0.1:{port}/?token={token}"
            self.ready.set()

        await relay.run(self.relay, "127.0.0.1", 0, listening)

    def stop(self):
        if self.thread.is_alive() and self.loop is not None:
            try:
                waiting = asyncio.run_coroutine_threadsafe(self._drained(), self.loop)
                try:
                    waiting.result(DRAIN_TIMEOUT)
                except TimeoutError:
                    waiting.cancel()
                    log.warning("Stopping before every speaker session ended")
                self.loop.call_soon_threadsafe(self._cancel_all)
            except RuntimeError:
                pass  # the loop closed by itself
        self.thread.join(STOP_TIMEOUT)

    def _cancel_all(self):
        # Not only the main task: closing the server waits for its handlers, and one still
        # looking for a speaker would go on scanning for half a minute.
        for task in asyncio.all_tasks():
            task.cancel()

    async def _drained(self):
        while self.relay.clients:  # the relay has not yet seen the app disconnect
            await asyncio.sleep(0.05)
        tasks = [slot.task for slot in self.relay.slots.values()] + list(self.relay.closing.values())
        if tasks:
            await asyncio.wait(tasks)


def pyatv_version():
    return pyatv.const.__version__


def start():
    """The engine's ws:// address, starting it first if needed. Raises with the reason."""
    global _engine
    with _lock:
        if _engine is None or not _engine.thread.is_alive():
            _engine = _Engine()
            _engine.thread.start()
            _engine.ready.wait(START_TIMEOUT)
        if not (_engine.address and _engine.thread.is_alive()):
            raise RuntimeError(_engine.failure or "The relay did not start listening in time")
        return _engine.address


def stop():
    global _engine
    with _lock:
        if _engine is not None:
            _engine.stop()
            _engine = None


def last_error():
    """Why the latest scan failed; empty when it worked."""
    engine = _engine  # no lock: start() and stop() can hold it for seconds
    return engine.relay.scan_error if engine is not None and engine.relay is not None else ""
