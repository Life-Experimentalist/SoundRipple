"""Pairing in the Android engine (android/app/src/main/python/direct_engine.py).

Fakes only: pyatv.pair, pyatv.scan and zeroconf are replaced, so nothing here talks to a
real speaker or TV, and no code is ever shown on one. The engine itself runs for real on
127.0.0.1, the way the app runs it."""
import asyncio
import inspect
import io
import json
import logging
import os
import re
import sys
import tempfile
import types
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir,
                                "android", "app", "src", "main", "python"))

import pyatv
import zeroconf.asyncio
from pyatv import exceptions
from pyatv.const import PairingRequirement, Protocol
from pyatv.interface import DeviceInfo
from pyatv.protocols.airplay.pairing import AirPlayPairingHandler

import direct_engine as d

real_pair = pyatv.pair  # before main() swaps in the fake

PIN = "7391"
SECRET = "hap-credentials-made-up-for-this-test"
TV = "tv-id"

handlers = []   # every pairing handler the fake pyatv.pair made
confs = []      # every receiver a fake scan returned


class FakeConf:
    """A receiver as pyatv's scan returns it: a new object every scan."""

    def __init__(self):
        self.name, self.identifier, self.all_identifiers = "TV", TV, [TV]
        self.address = "10.0.0.9"
        self.device_info = DeviceInfo({})
        self.credentials = {}
        confs.append(self)

    def get_service(self, protocol):
        return types.SimpleNamespace(port=7000, pairing=PairingRequirement.Mandatory)

    def set_credentials(self, protocol, credentials):
        self.credentials[protocol] = credentials


class FakeHandler:
    """What pyatv.pair gives back, with the calls the engine makes."""

    def __init__(self, conf, shows_pin=True):
        self.conf, self.device_provides_pin = conf, shows_pin
        self.began = self.closed = self.has_paired = False
        self.code = None
        self.service = types.SimpleNamespace(credentials=SECRET)
        handlers.append(self)

    async def begin(self):
        self.began = True

    def pin(self, code):
        self.code = code

    async def finish(self):
        if self.code != PIN:
            raise exceptions.PairingError("the speaker said no")
        self.has_paired = True

    async def close(self):
        self.closed = True


behaviour = {"shows_pin": True, "pair_error": None}


async def fake_pair(conf, protocol, loop, **kwargs):
    assert protocol == Protocol.AirPlay
    if behaviour["pair_error"]:
        raise behaviour["pair_error"]
    return FakeHandler(conf, behaviour["shows_pin"])


async def fake_scan(loop, timeout=5, **kwargs):
    return [] if "hosts" in kwargs else [FakeConf()]


def no_zeroconf(**kwargs):
    raise OSError("no multicast in this test")  # the engine then uses the plain (fake) scan


def devices(address):
    """/devices of the running engine, which is how the app reads the pairing state."""
    url = address.replace("ws://", "http://").replace("/?", "/devices?")
    with urllib.request.urlopen(url, timeout=10) as response:
        return json.loads(response.read())


def pairing_state(address):
    return {row["id"]: row["pairing"] for row in devices(address)}[TV]


def saved(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def test_real_handler_has_what_the_engine_uses():
    """Checked on the real pyatv in use (0.16.1 in the app, newer on the desktop)."""
    assert list(inspect.signature(real_pair).parameters)[:3] == ["config", "protocol", "loop"]
    for name in ("begin", "pin", "finish", "close"):
        assert callable(getattr(AirPlayPairingHandler, name)), name
    for name in ("has_paired", "device_provides_pin", "service"):
        assert hasattr(AirPlayPairingHandler, name), name
    assert hasattr(exceptions, "PairingError") and hasattr(exceptions, "AuthenticationError")


async def step(function, *args):
    return await asyncio.to_thread(function, *args)


async def test_the_whole_flow():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "no_backup", "credentials.json")  # its folder does not exist yet
        address = await step(d.start, path)
        assert pairing_state(address) == "needed"

        # The speaker shows its code.
        assert await step(d.begin_pairing, TV) == ""
        first = handlers[-1]
        assert first.began and not first.closed

        # A code that is not four digits is refused here, nothing is sent, the same code still works.
        for bad in ("", "12", "12345", "12a4", "١٢٣٤"):
            assert "four digits" in await step(d.finish_pairing, bad), bad
        assert first.code is None and not first.closed and not os.path.exists(path)

        # A wrong code ends this pairing and keeps nothing.
        assert await step(d.finish_pairing, "0000") == d.NOT_ACCEPTED
        assert first.closed and not os.path.exists(path) and pairing_state(address) == "needed"
        assert "expired" in await step(d.finish_pairing, PIN)

        # Retry: a fresh code, and this time it is right.
        assert await step(d.begin_pairing, TV) == ""
        second = handlers[-1]
        assert second is not first and second.began
        assert await step(d.finish_pairing, " " + PIN + " ") == ""
        assert second.closed
        assert saved(path) == {TV: {"protocol": "AirPlay", "credentials": SECRET}}
        assert confs[-1].credentials[Protocol.RAOP] == SECRET
        assert pairing_state(address) == "paired"
        assert not os.path.exists(path + ".tmp")

        # After an app restart the pairing is still there.
        d.stop()
        address = await step(d.start, path)
        assert pairing_state(address) == "paired"
        assert confs[-1].credentials[Protocol.RAOP] == SECRET, "applied to the speaker it finds"

        # Forgetting removes it from memory, from the file and from the speaker object.
        assert await step(d.forget_pairing, TV) == ""
        assert saved(path) == {} and pairing_state(address) == "needed"
        assert confs[-1].credentials[Protocol.RAOP] is None
        assert await step(d.forget_pairing, TV) == "", "forgetting what is not there is fine"

        # Cancel closes the pairing, and a code typed afterwards goes nowhere.
        assert await step(d.begin_pairing, TV) == ""
        pending = handlers[-1]
        assert await step(d.cancel_pairing) == "" and pending.closed
        assert "expired" in await step(d.finish_pairing, PIN)
        assert await step(d.cancel_pairing) == "", "cancelling twice is fine"

        # Beginning again drops a code that was left open.
        await step(d.begin_pairing, TV)
        left = handlers[-1]
        await step(d.begin_pairing, TV)
        assert left.closed and not handlers[-1].closed

        # Stopping the engine does not leave a code on the screen.
        d.stop()
        assert handlers[-1].closed
        assert "not running" in await step(d.begin_pairing, TV)
        assert "not running" in await step(d.finish_pairing, PIN)


async def test_what_goes_wrong():
    with tempfile.TemporaryDirectory() as folder:
        address = await step(d.start, os.path.join(folder, "credentials.json"))

        assert "not found" in await step(d.begin_pairing, "no-such-speaker")

        behaviour["shows_pin"] = False
        try:
            assert "does not show a code" in await step(d.begin_pairing, TV)
            assert handlers[-1].closed
        finally:
            behaviour["shows_pin"] = True

        # An unexpected error says its type only, never its text.
        behaviour["pair_error"] = RuntimeError("secret detail " + PIN)
        try:
            message = await step(d.begin_pairing, TV)
        finally:
            behaviour["pair_error"] = None
        assert message == "Pairing failed (RuntimeError). Try again." and PIN not in message, message
        d.stop()

        # A pairing that cannot be saved is not kept either.
        blocker = os.path.join(folder, "a-file")
        open(blocker, "w").close()
        address = await step(d.start, os.path.join(blocker, "credentials.json"))
        await step(d.begin_pairing, TV)
        assert "could not be saved" in await step(d.finish_pairing, PIN)
        assert pairing_state(address) == "needed"
        d.stop()

        # A damaged file means no pairings, not an engine that will not start.
        broken = os.path.join(folder, "broken.json")
        with open(broken, "w", encoding="utf-8") as f:
            f.write("{not json")
        address = await step(d.start, broken)
        assert pairing_state(address) == "needed"
        d.stop()


async def main():
    log = io.StringIO()
    handler = logging.StreamHandler(log)
    handler.setLevel(logging.DEBUG)
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.DEBUG)
    saved_functions = pyatv.pair, pyatv.scan, zeroconf.asyncio.AsyncZeroconf, d.live_pcm.enable
    pyatv.pair, pyatv.scan, zeroconf.asyncio.AsyncZeroconf = fake_pair, fake_scan, no_zeroconf
    d.live_pcm.enable = lambda *args: None
    try:
        test_real_handler_has_what_the_engine_uses()
        await test_the_whole_flow()
        await test_what_goes_wrong()
    finally:
        d.stop()
        pyatv.pair, pyatv.scan, zeroconf.asyncio.AsyncZeroconf, d.live_pcm.enable = saved_functions
        logging.getLogger().removeHandler(handler)
    text = log.getvalue()
    assert SECRET not in text, "the saved pairing reached the log"
    assert not re.search(r"\b%s\b" % PIN, text), "the code reached the log"
    print("ok")


asyncio.run(main())
