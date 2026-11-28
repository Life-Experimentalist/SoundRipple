"""Tests for api.py, the layer the web page calls, against the mock relay."""
import json
import tomllib
from pathlib import Path

import api as api_module
import client
from mock_relay import TOKEN
from test_client import DEVICES, FakeSource, address, relay, wait_until


def make_api(tmp_path, devices=lambda: ["Speakers", "Headset"]):
    return api_module.Api(str(tmp_path / "settings.json"), source_factory=lambda device: FakeSource(),
                          list_devices=devices)


def test_start_streams_with_saved_settings_and_stop_ends(tmp_path):
    with relay() as r:
        a = make_api(tmp_path)
        form = {"addresses": address(r.port), "cf_id": "", "cf_secret": "", "targets": ["Kitchen", "TV"],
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
        assert a.start({"addresses": address(r.port)}) == ""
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
    error = a.start({"addresses": "http://nope"})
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
        res = a.fetch_speakers(address(r.port), "i", "s")
        assert res == {"devices": DEVICES, "error": None}
        res = a.fetch_speakers(address(r.port))
        assert res["devices"] is None and "403" in res["error"] and TOKEN not in res["error"]


def test_version_matches_pyproject():
    project = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    assert project["project"]["version"].startswith(api_module.VERSION)
