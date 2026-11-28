"""Tests for api.py, the layer the web page calls, against the mock relay."""
import json
import tomllib
from pathlib import Path

import pytest

import api as api_module
import client
from mock_relay import TOKEN
from test_client import DEVICES, FakeSource, address, relay, wait_until


class FakeEngine:
    """Stands in for the engine inside the app: its address is the mock relay."""

    def __init__(self, port=None):
        self.port = port
        self.starts = 0

    def address(self):
        self.starts += 1
        if self.port is None:
            raise RuntimeError("Could not start the AirPlay engine on this PC")
        return address(self.port)

    def drain(self):
        pass


def make_api(tmp_path, devices=lambda: ["Speakers", "Headset"], local_engine=None):
    return api_module.Api(str(tmp_path / "settings.json"), source_factory=lambda device: FakeSource(),
                          list_devices=devices, local_engine=local_engine or FakeEngine())


def test_start_streams_with_saved_settings_and_stop_ends(tmp_path):
    with relay() as r:
        a = make_api(tmp_path)
        form = {"mode": "relay", "addresses": address(r.port),"cf_id": "", "cf_secret": "", "targets": ["Kitchen", "TV"],
                "device": "", "theme": "dark"}
        assert a.start(form) == ""
        assert wait_until(lambda: a.get_status()["state"] == "streaming")
        status = a.get_status()
        assert status["running"] and status["text"] == f"Streaming to 127.0.0.1:{r.port}"
        assert wait_until(lambda: a.get_status()["level"] > 0)
        assert r.connections[0]["query"]["target"] == ["Kitchen", "TV"]
        saved = json.loads((tmp_path / "settings.json").read_text())
        assert saved["theme"] == "dark" and saved["targets"] == ["Kitchen", "TV"]
        a.stop()
        assert wait_until(lambda: not a.get_status()["running"])
        status = a.get_status()
        assert status["state"] == "idle" and status["level"] == 0 and not status["stopping"]
        assert TOKEN not in status["text"]


def test_speaker_notice_has_its_own_state(tmp_path):
    with relay() as r:
        a = make_api(tmp_path)
        assert a.start({"mode": "relay", "addresses": address(r.port)}) == ""
        assert wait_until(lambda: r._sockets and a.get_status()["state"] == "streaming")
        r.send_speakers(taken=["Entertainment Room"])
        assert wait_until(lambda: a.get_status()["state"] == "notice")
        assert a.get_status()["text"] == "Another device is playing on Entertainment Room"
        r.send_speakers()
        assert wait_until(lambda: a.get_status()["state"] == "streaming")
        r.send_speakers(unreachable=["Home Cinema"])
        assert wait_until(lambda: a.get_status()["state"] == "notice")
        a.stop()
        assert wait_until(lambda: not a.get_status()["running"])
        assert a.get_status()["state"] == "idle" and a.get_status()["text"] == "Stopped"


def test_start_with_a_bad_address_reports_it_and_does_not_run(tmp_path):
    a = make_api(tmp_path)
    assert a.get_status()["text"] == "Not casting"
    error = a.start({"mode": "relay", "addresses": "http://nope"})
    assert error == "Each relay address must start with ws:// or wss://"
    status = a.get_status()
    assert status["state"] == "error" and not status["running"] and status["text"] == error
    assert a.start({"addresses": ""}) == "Enter at least one relay address"


def test_save_settings_ignores_wrong_types_and_unknown_keys(tmp_path):
    a = make_api(tmp_path)
    a.save_settings({"addresses": "ws://a", "targets": "not a list", "theme": "purple", "extra": 1, "device": " D "})
    state = a.get_state()["settings"]
    assert state["addresses"] == "ws://a" and state["targets"] == [] and state["theme"] == "system"
    assert state["device"] == "D" and "extra" not in state
    assert client.load_settings(str(tmp_path / "settings.json")) == state


def test_state_and_devices(tmp_path):
    state = make_api(tmp_path).get_state()
    assert state["version"] == api_module.VERSION
    assert state["default_label"].startswith("System default output")
    assert make_api(tmp_path).get_devices() == {"names": ["Speakers", "Headset"], "error": ""}

    def broken():
        raise OSError("no audio")
    result = make_api(tmp_path, broken).get_devices()
    assert result["names"] == [] and "no audio" not in result["error"] and result["error"]


def test_fetch_speakers_through_the_api(tmp_path):
    with relay(devices=DEVICES, require_cf=("i", "s")) as r:
        a = make_api(tmp_path)
        res = a.fetch_speakers(address(r.port), "i", "s", "relay")
        assert res == {"devices": DEVICES, "error": None}
        res = a.fetch_speakers(address(r.port), mode="relay")
        assert res["devices"] is None and "403" in res["error"] and TOKEN not in res["error"]


def test_this_pc_mode_streams_to_the_engine_and_names_the_speakers(tmp_path):
    with relay() as r:
        a = make_api(tmp_path, local_engine=FakeEngine(r.port))
        form = {"mode": "direct", "addresses": "ws://saved-for-later", "cf_id": "i", "cf_secret": "s",
                "targets": ["Kitchen"]}
        assert a.start(form) == ""
        assert wait_until(lambda: a.get_status()["state"] == "streaming")
        assert a.get_status()["text"] == "Streaming to Kitchen"
        assert r.connections[0]["query"]["target"] == ["Kitchen"]
        assert "CF-Access-Client-Secret" not in r.connections[0]["headers"]
        a.stop()
        assert wait_until(lambda: not a.get_status()["running"])
        assert a.get_state()["settings"]["addresses"] == "ws://saved-for-later"


def test_this_pc_mode_needs_a_speaker_and_a_working_engine(tmp_path):
    engine = FakeEngine()
    a = make_api(tmp_path, local_engine=engine)
    assert a.start({"mode": "direct", "targets": []}) == api_module.NO_SPEAKER_CHOSEN
    assert engine.starts == 0
    assert "Could not start" in a.start({"mode": "direct", "targets": ["Kitchen"]})
    assert "Could not start" in a.fetch_speakers("", mode="direct")["error"]


def test_this_pc_mode_explains_a_missing_speaker_without_mentioning_a_relay(tmp_path):
    with relay(close_code=4404) as r:
        a = make_api(tmp_path, local_engine=FakeEngine(r.port))
        assert a.start({"mode": "direct", "targets": ["Gone"]}) == ""
        assert wait_until(lambda: a.get_status()["state"] == "error")
        assert a.get_status()["text"] == client.NO_SPEAKER_HERE


def test_this_pc_mode_lists_speakers_from_the_engine(tmp_path):
    with relay(devices=DEVICES) as r:
        a = make_api(tmp_path, local_engine=FakeEngine(r.port))
        assert a.fetch_speakers("ws://ignored", "i", "s", "direct") == {"devices": DEVICES, "error": None}
        assert "CF-Access-Client-Id" not in r.device_requests[0]["headers"]


def test_prepare_starts_the_engine_only_in_this_pc_mode(tmp_path):
    engine = FakeEngine(1)
    a = make_api(tmp_path, local_engine=engine)
    a.save_settings({"mode": "relay"})
    a.prepare()
    assert engine.starts == 0
    a.save_settings({"mode": "direct"})
    a.prepare()
    assert engine.starts == 1


@pytest.mark.parametrize("saved, mode", [
    (None, "direct"),                                      # a new install
    ({"addresses": "ws://relay:8765/?token=x"}, "relay"),  # an install that already uses a relay
    ({"addresses": "  "}, "direct"),
    ({"addresses": "ws://relay", "mode": "direct"}, "direct"),
    ({"mode": "something else"}, "direct"),
])
def test_which_mode_an_install_starts_in(tmp_path, saved, mode):
    if saved is not None:
        (tmp_path / "settings.json").write_text(json.dumps(saved))
    assert client.load_settings(str(tmp_path / "settings.json"))["mode"] == mode


def test_version_matches_pyproject():
    project = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    assert project["project"]["version"].startswith(api_module.VERSION)
