"""The relay engine run inside this app ("This PC" mode), so no separate relay is needed.

It listens only on 127.0.0.1, with a token made fresh each run, and the rest of
the app talks to it the same way it talks to a relay somewhere else.
"""
import asyncio
import json
import logging
import os
import secrets
import sys
import threading

if not getattr(sys, "frozen", False):  # the built exe has the relay modules inside it
    sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "relay"))

import pyatv
from pyatv.const import Protocol

import client
import live_pcm
import relay

log = logging.getLogger("relay")

LATENCY_MS = 200     # relay.py's default
START_TIMEOUT = 15   # seconds for the engine to start listening
PAIR_TIMEOUT = 30    # seconds for one pairing step
DRAIN_TIMEOUT = 3    # seconds closing the window waits for speaker sessions to end


def credentials_path():
    return os.path.join(os.path.dirname(client.settings_path()), "credentials.json")


class Engine:
    def __init__(self, credentials_file=None):
        self._file = credentials_file or credentials_path()
        self._lock = threading.Lock()
        self._thread = None
        self._loop = None
        self._address = None
        self._relay = None
        self._pairing = None  # (device config, pyatv pairing handler)

    def address(self):
        """The engine's ws:// address, starting it on first use."""
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                ready = threading.Event()
                self._address = None
                self._thread = threading.Thread(target=self._run, args=(ready,),
                                                name="soundripple-engine", daemon=True)
                self._thread.start()
                ready.wait(START_TIMEOUT)
            if not self._address:
                raise RuntimeError("Could not start the AirPlay engine on this PC")
            return self._address

    def _run(self, ready):
        try:
            asyncio.run(self._main(ready))
        except Exception:
            log.exception("The AirPlay engine stopped")
        finally:
            ready.set()

    async def _main(self, ready):
        token = secrets.token_urlsafe(24)
        live_pcm.enable(LATENCY_MS)
        self._relay = relay.Relay([], token, credentials=relay.load_credentials(self._file))
        self._loop = asyncio.get_running_loop()

        def listening(port):
            self._address = f"ws://127.0.0.1:{port}/?token={token}"
            ready.set()

        await relay.run(self._relay, "127.0.0.1", 0, listening)

    def drain(self, timeout=DRAIN_TIMEOUT):
        """Give open AirPlay sessions time to end properly. The engine thread is
        a daemon, so it is cut off as soon as the app exits."""
        if not (self._loop and self._thread and self._thread.is_alive()):
            return
        waiting = asyncio.run_coroutine_threadsafe(self._drained(), self._loop)
        try:
            waiting.result(timeout)
        except TimeoutError:
            waiting.cancel()
            log.warning("Closing before every speaker session ended")

    async def _drained(self):
        while self._relay.clients:  # the engine has not yet seen the app disconnect
            await asyncio.sleep(0.05)
        tasks = [slot.task for slot in self._relay.slots.values()] + list(self._relay.closing.values())
        if tasks:
            await asyncio.wait(tasks)

    # Pairing, for receivers that show a code (Apple TV)

    def begin_pairing(self, name):
        """Ask the receiver to show its code. Raises when that fails."""
        self._call(self._begin(name))

    def finish_pairing(self, code):
        """Send the code the receiver shows and keep the credentials. Raises when that fails."""
        self._call(self._finish(code))

    def cancel_pairing(self):
        if self._pairing:
            self._call(self._close_pairing())

    def _call(self, coroutine):
        try:
            self.address()
        except RuntimeError:
            coroutine.close()
            raise
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result(PAIR_TIMEOUT)

    async def _begin(self, name):
        await self._close_pairing()
        found = await self._relay.resolve([name])
        if not found:
            raise RuntimeError(f"{name} was not found on this network")
        conf = found[0][1]
        handler = await pyatv.pair(conf, Protocol.AirPlay, asyncio.get_running_loop())
        self._pairing = (conf, handler)
        try:
            await handler.begin()
            if not handler.device_provides_pin:
                raise RuntimeError(f"{name} does not show a code, so this app cannot pair with it")
        except BaseException:
            await self._close_pairing()
            raise

    async def _finish(self, code):
        if not self._pairing:
            raise RuntimeError("Press Pair again to get a new code")
        conf, handler = self._pairing
        try:
            handler.pin(code)
            await handler.finish()
            if not handler.has_paired:
                raise RuntimeError("The code was not accepted")
            saved = {"protocol": "AirPlay", "credentials": handler.service.credentials}
            self._relay.credentials[conf.identifier] = saved
            self._relay.rejected.discard(conf.identifier)
            conf.set_credentials(Protocol.RAOP, saved["credentials"])
            self._save_credentials()
        finally:
            await self._close_pairing()

    async def _close_pairing(self):
        if self._pairing:
            handler = self._pairing[1]
            self._pairing = None
            await handler.close()

    def _save_credentials(self):
        os.makedirs(os.path.dirname(self._file), exist_ok=True)
        tmp = self._file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._relay.credentials, f, indent=2)
        os.replace(tmp, self._file)
