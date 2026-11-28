"""Tests for engine.py, the relay run inside the app. No network scan, no real pairing."""
import json
from urllib.parse import urlsplit

import pytest

import client
import engine as engine_module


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
