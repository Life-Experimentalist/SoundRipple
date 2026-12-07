"""Android only: the relay run inside the app ("This phone" mode), so no separate relay is needed.

Like windows/engine.py, it listens only on 127.0.0.1, with a token made fresh each run,
and the app talks to it the same way it talks to a relay somewhere else. It never
advertises itself. It pairs only when the app asks, with a receiver that shows a code
(an Apple TV): the pairing is kept in the file the app names, which lives in storage
that Android does not back up.

The pairing functions return "" when they worked and a sentence the app can show when
they did not. Nothing secret (the code, the saved pairing) is logged or put in a message.
"""
import asyncio
import json
import logging
import os
import secrets
import threading

# protobuf has no compiled part for Android, so ask for its pure Python one before
# anything imports it.
os.environ["PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION"] = "python"

import pyatv
import pyatv.const
from pyatv import exceptions
from pyatv.const import Protocol

import live_pcm
import relay

# Chaquopy sends stderr to the Android log, where "Share debug log" reads it. Without
# this only warnings get there. Stay at INFO: websockets logs request lines, token
# included, at DEBUG.
logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s: %(message)s")
log = logging.getLogger("relay")

LATENCY_MS = 200    # relay.py's default
START_TIMEOUT = 15  # seconds for the engine to start listening
DRAIN_TIMEOUT = 3   # seconds stop() waits for speaker sessions to end properly
PAIR_TIMEOUT = 30   # seconds for one pairing step
NOT_ACCEPTED = "That code was not accepted. Start again to get a new one."
STOP_TIMEOUT = 8    # seconds stop() then waits for the engine's thread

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


class PairingError(Exception):
    """A pairing step that failed for a reason the person can act on. The text is shown as is."""


def _read_credentials(path):
    """The saved pairings, keyed by device id. A missing or unreadable file means none."""
    if not path:
        return {}
    try:
        saved = relay.load_credentials(path)
        if isinstance(saved, dict):
            return saved
    except (OSError, ValueError):
        pass
    log.warning("The saved pairings could not be read, starting without them")
    return {}


class _Engine:
    """One run of the relay on its own thread."""

    def __init__(self, credentials_file=""):
        self.file = credentials_file
        self.pairing = None  # (device config, pyatv pairing handler) while a code is on screen
        self.address = None
        self.failure = ""
        self.relay = None
        self.loop = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, name="soundripple-engine", daemon=True)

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
        self.relay = _Relay([], token, credentials=_read_credentials(self.file), browse=True)
        self.loop = asyncio.get_running_loop()

        def listening(port):
            self.address = f"ws://127.0.0.1:{port}/?token={token}"
            self.ready.set()

        await relay.run(self.relay, "127.0.0.1", 0, listening)

    def stop(self):
        if self.thread.is_alive() and self.loop is not None:
            try:
                if self.pairing:  # do not leave a code on someone's screen
                    try:
                        asyncio.run_coroutine_threadsafe(self._close_pairing(), self.loop).result(DRAIN_TIMEOUT)
                    except Exception:
                        pass  # stopping anyway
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

    # Pairing, as in windows/engine.py

    async def begin_pairing(self, device):
        """Ask the receiver to show its code."""
        await self._close_pairing()
        found = await self.relay.resolve([device])
        if not found:
            raise PairingError("That speaker was not found on this network. Try again.")
        conf = found[0][1]
        if conf.get_service(Protocol.AirPlay) is None:
            raise PairingError("This speaker cannot be paired from this app.")
        handler = await pyatv.pair(conf, Protocol.AirPlay, asyncio.get_running_loop())
        self.pairing = (conf, handler)
        try:
            await handler.begin()
            if not handler.device_provides_pin:
                raise PairingError("This speaker does not show a code, so this app cannot pair with it.")
        except BaseException:
            await self._close_pairing()
            raise

    async def finish_pairing(self, code):
        """Send the code the receiver shows and keep what comes back. A wrong code ends this
        pairing: the receiver shows a new code the next time."""
        if not self.pairing:
            raise PairingError("The code has expired. Start again to get a new one.")
        code = code.strip()
        if not (code.isascii() and code.isdigit() and len(code) == 4):
            raise PairingError("The code has four digits.")  # nothing was sent, so the same code still works
        conf, handler = self.pairing
        try:
            handler.pin(code)
            try:
                await handler.finish()
            except (exceptions.PairingError, exceptions.AuthenticationError):  # what a wrong code gives
                raise PairingError(NOT_ACCEPTED)
            if not handler.has_paired:
                raise PairingError(NOT_ACCEPTED)
            self._keep(conf.identifier, handler.service.credentials, conf)
        finally:
            await self._close_pairing()

    async def forget_pairing(self, device):
        """Remove the saved pairing for the device with this id."""
        self._keep(device, None)

    async def cancel_pairing(self):
        await self._close_pairing()

    def _keep(self, device, credentials, conf=None):
        """Remember (or, with None, forget) a pairing, in memory and in the file. If the file
        cannot be written nothing changes."""
        saved = self.relay.credentials
        before = saved.get(device)
        if credentials:
            saved[device] = {"protocol": "AirPlay", "credentials": credentials}
        else:
            saved.pop(device, None)
        try:
            self._write()
        except OSError:
            if before:
                saved[device] = before
            else:
                saved.pop(device, None)
            raise PairingError("The pairing could not be saved on this phone.")
        self.relay.rejected.discard(device)
        known = self.relay.seen.get(device)
        for entry in {id(c): c for c in (conf, known[0] if known else None) if c is not None}.values():
            entry.set_credentials(Protocol.RAOP, credentials or None)

    def _write(self):
        if not self.file:
            return
        os.makedirs(os.path.dirname(self.file), exist_ok=True)
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.relay.credentials, f)
        os.replace(tmp, self.file)

    async def _close_pairing(self):
        if self.pairing:
            handler = self.pairing[1]
            self.pairing = None
            await handler.close()


def pyatv_version():
    return pyatv.const.__version__


def start(credentials_file=""):
    """The engine's ws:// address, starting it first if needed. Raises with the reason.
    credentials_file is where pairings are kept; the app gives a path in storage that is
    not backed up."""
    global _engine
    with _lock:
        if _engine is None or not _engine.thread.is_alive():
            _engine = _Engine(credentials_file)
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


def _pairing_step(work):
    """Run one pairing step on the engine's thread. "" means it worked, anything else is
    for the person to read."""
    engine = _engine  # no lock: start() and stop() can hold it for seconds
    if engine is None or engine.relay is None or engine.loop is None or not engine.thread.is_alive():
        return "The speaker engine is not running. Close this and open the list again."

    async def guarded():
        try:
            await work(engine)
            return ""
        except PairingError as ex:
            return str(ex)
        except Exception as ex:  # the type only: pyatv's own text could name what was typed
            log.warning("Pairing step failed (%s)", type(ex).__name__)
            return f"Pairing failed ({type(ex).__name__}). Try again."

    waiting = asyncio.run_coroutine_threadsafe(guarded(), engine.loop)
    try:
        return waiting.result(PAIR_TIMEOUT)
    except TimeoutError:
        waiting.cancel()
        return "The speaker did not answer in time. Try again."
    except Exception as ex:
        log.warning("Pairing step failed (%s)", type(ex).__name__)
        return f"Pairing failed ({type(ex).__name__}). Try again."


def begin_pairing(device):
    """Make the speaker with this id show its code. "" when it does."""
    return _pairing_step(lambda engine: engine.begin_pairing(device))


def finish_pairing(code):
    """Send the code shown on the speaker. "" when the speaker accepted it and the pairing is kept."""
    return _pairing_step(lambda engine: engine.finish_pairing(code))


def cancel_pairing():
    return _pairing_step(lambda engine: engine.cancel_pairing())


def forget_pairing(device):
    """Remove the saved pairing for the speaker with this id."""
    return _pairing_step(lambda engine: engine.forget_pairing(device))
