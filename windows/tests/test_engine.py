"""Tests for engine.py, the relay run inside the app. No network scan, no real pairing."""
import asyncio
import json
import threading
from urllib.parse import urlsplit

import pytest

import api as api_module
import client
import engine as engine_module
from test_client import FakeSource


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def nothing(*args, **kwargs):
        return []
    monkeypatch.setattr(engine_module.relay.pyatv, "scan", nothing)


def test_engine_listens_only_on_this_pc_and_wants_its_own_token(tmp_path):
    e = engine_module.Engine(str(tmp_path / "credentials.json"))
    address = e.address()
    parts = urlsplit(address)
    assert parts.hostname == "127.0.0.1" and parts.port
    assert len(parts.query.removeprefix("token=")) >= 24
    assert e.address() == address  # started once
    assert client.fetch_devices([address]) == ([], None)
    devices, error = client.fetch_devices([f"ws://127.0.0.1:{parts.port}/?token=guess"])
    assert devices is None and "token" in error


class FakeHandler:
    device_provides_pin = True

    def __init__(self, right_code="1234"):
        self.right_code = right_code
        self.code = None
        self.has_paired = False
        self.closed = False
        self.service = type("Service", (), {"credentials": "secret-credentials"})()

    async def begin(self):
        pass

    def pin(self, code):
        self.code = code

    async def finish(self):
        self.has_paired = self.code == self.right_code

    async def close(self):
        self.closed = True


class FakeConf:
    identifier = "AA:BB"

    def __init__(self):
        self.credentials = []

    def set_credentials(self, protocol, credentials):
        self.credentials.append((protocol.name, credentials))


@pytest.fixture
def pairing(tmp_path, monkeypatch):
    conf, handlers = FakeConf(), []

    async def pair(config, protocol, loop):
        assert config is conf and protocol.name == "AirPlay"
        handlers.append(FakeHandler())
        return handlers[-1]

    async def resolve(self, names):
        return [(n, conf) for n in names if n == "TV"]

    monkeypatch.setattr(engine_module.pyatv, "pair", pair)
    monkeypatch.setattr(engine_module.relay.Relay, "resolve", resolve)
    file = tmp_path / "new folder" / "credentials.json"
    return engine_module.Engine(str(file)), conf, handlers, file


def test_pairing_with_the_right_code_saves_the_credentials(pairing):
    e, conf, handlers, file = pairing
    e.begin_pairing("TV")
    e.finish_pairing("1234")
    assert json.loads(file.read_text()) == {"AA:BB": {"protocol": "AirPlay", "credentials": "secret-credentials"}}
    assert conf.credentials == [("RAOP", "secret-credentials")] and handlers[0].closed
    assert engine_module.relay.load_credentials(str(file))["AA:BB"]["credentials"] == "secret-credentials"


def test_pairing_failures_save_nothing(pairing):
    e, conf, handlers, file = pairing
    with pytest.raises(RuntimeError, match="not found"):
        e.begin_pairing("Nobody")
    with pytest.raises(RuntimeError, match="Press Pair"):
        e.finish_pairing("1234")
    e.begin_pairing("TV")
    with pytest.raises(RuntimeError, match="not accepted"):
        e.finish_pairing("0000")
    e.begin_pairing("TV")
    e.cancel_pairing()
    assert all(h.closed for h in handlers) and not file.exists() and not conf.credentials


def test_closing_the_window_waits_for_the_speaker_session_to_end(tmp_path, monkeypatch):
    playing, ended = threading.Event(), threading.Event()

    async def resolve(self, names):
        return [(n, FakeConf()) for n in names]

    async def play(self, reader, name, conf, after=None):
        playing.set()
        while await reader.read(65536):
            pass
        await asyncio.sleep(0.6)  # pyatv still sends its padding and then TEARDOWN
        ended.set()

    monkeypatch.setattr(engine_module.relay.Relay, "resolve", resolve)
    monkeypatch.setattr(engine_module.relay.Relay, "_play", play)
    a = api_module.Api(str(tmp_path / "settings.json"), source_factory=lambda device: FakeSource(),
                       local_engine=engine_module.Engine(str(tmp_path / "credentials.json")))
    assert a.start({"mode": "direct", "targets": ["Kitchen"]}) == ""
    assert playing.wait(10)
    a.shutdown()
    assert ended.is_set()  # the process exits right after this, killing the engine thread


def test_closing_does_not_start_an_engine_that_never_ran(tmp_path):
    e = engine_module.Engine(str(tmp_path / "credentials.json"))
    e.drain()
    assert e._thread is None
