"""Tests for api.py, the layer the web page calls, against the mock relay."""
import json
import tomllib
from pathlib import Path

import pytest

import api as api_module
import client
from mock_relay import TOKEN
from test_client import DEVICES, FakeSource, address, dead_port, relay, wait_until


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


def test_a_finished_tour_is_remembered_through_later_saves(tmp_path):
    a = api_module.Api(str(tmp_path / "settings.json"))
    assert a.get_state()["settings"]["tour_seen"] is False
    a.save_settings({"tour_seen": "yes"})
    assert a.get_state()["settings"]["tour_seen"] is False
    a.save_settings({"tour_seen": True})
    a.save_settings({"theme": "dark"})  # the page's usual saves leave the key out
    assert client.load_settings(str(tmp_path / "settings.json"))["tour_seen"] is True


def test_chosen_speaker_models_are_kept_for_their_pictures(tmp_path):
    a = make_api(tmp_path)
    a.save_settings({"targets": ["K"], "target_models": {"K": "AppleTV14,1"}})
    a.save_settings({"target_models": "not a map"})
    saved = client.load_settings(str(tmp_path / "settings.json"))
    assert saved["target_models"] == {"K": "AppleTV14,1"}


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
        assert res == {"devices": DEVICES, "error": None, "via": "relay"}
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
        res = a.fetch_speakers("ws://ignored", "i", "s", "direct")
        assert res == {"devices": DEVICES, "error": None, "via": "direct"}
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
    a.save_settings({"mode": "auto", "addresses": "ws://relay:1/?token=x"})
    a.prepare()
    assert engine.starts == 1                                 # a relay may answer, wait for Start
    a.save_settings({"addresses": "  "})
    a.prepare()
    assert engine.starts == 2


@pytest.mark.parametrize("saved, mode", [
    (None, "auto"),                                        # a new install
    ({"addresses": "ws://relay:8765/?token=x"}, "auto"),   # saved before there was a mode
    ({"addresses": "ws://relay", "mode": "direct"}, "direct"),
    ({"mode": "relay"}, "relay"),
    ({"mode": "something else"}, "auto"),
])
def test_which_mode_an_install_starts_in(tmp_path, saved, mode):
    if saved is not None:
        (tmp_path / "settings.json").write_text(json.dumps(saved))
    assert client.load_settings(str(tmp_path / "settings.json"))["mode"] == mode


def test_version_matches_pyproject():
    project = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    assert project["project"]["version"].startswith(api_module.VERSION)


def test_every_part_has_the_same_version():
    root = Path(__file__).parent.parent.parent
    for path, line in (("android/app/build.gradle", "versionName '{}'"),
                       ("relay/relay.py", 'VERSION = "{}"'),
                       ("relay/pyproject.toml", 'version = "{}.0"')):
        assert line.format(api_module.VERSION) in (root / path).read_text(encoding="utf-8"), path


def test_delay_is_saved_cleaned_and_reaches_a_running_cast(tmp_path):
    with relay() as r:
        a = make_api(tmp_path)
        assert a.get_state()["settings"]["delay"] == 200
        a.save_settings({"delay": True})
        assert a.get_state()["settings"]["delay"] == 200
        a.save_settings({"delay": 99999})
        assert a.get_state()["settings"]["delay"] == 2000
        assert a.start({"mode": "relay", "addresses": address(r.port), "delay": 400}) == ""
        assert wait_until(lambda: r.total_bytes > 0)
        assert r.connections[0]["query"]["delay"] == ["400"]
        assert a.set_delay(750) == 750
        assert wait_until(lambda: r.connections[0]["texts"] == ['{"type": "delay", "ms": 750}'])
        assert client.load_settings(str(tmp_path / "settings.json"))["delay"] == 750
        a.stop()
        assert wait_until(lambda: not a.get_status()["running"])
        assert a.set_delay(120) == 100                            # rounded to the step, kept for next time
        assert a.get_state()["settings"]["delay"] == 100


# Auto mode: the relay when one answers, this PC otherwise

def test_auto_casts_through_a_relay_that_answers(tmp_path):
    with relay() as r:
        engine = FakeEngine()
        a = make_api(tmp_path, local_engine=engine)
        assert a.start({"mode": "auto", "addresses": address(r.port), "targets": []}) == ""
        assert wait_until(lambda: a.get_status()["state"] == "streaming")
        status = a.get_status()
        assert status["path"] == f"Using the relay at 127.0.0.1:{r.port}"
        assert status["text"] == f"Streaming to 127.0.0.1:{r.port}"
        assert "target" not in r.connections[0]["query"] and engine.starts == 0
        a.stop()
        assert wait_until(lambda: not a.get_status()["running"])


@pytest.mark.parametrize("addresses, why", [("", "no relay address is set"), ("dead", "no relay answered")])
def test_auto_casts_from_this_pc_without_a_reachable_relay(tmp_path, addresses, why):
    if addresses == "dead":
        addresses = address(dead_port())
    with relay() as r:
        a = make_api(tmp_path, local_engine=FakeEngine(r.port))
        form = {"mode": "auto", "addresses": addresses, "cf_id": "i", "cf_secret": "s", "targets": ["Kitchen"]}
        assert a.start(form) == ""
        assert wait_until(lambda: a.get_status()["state"] == "streaming")
        status = a.get_status()
        assert status["path"] == f"Using This PC ({why})" and status["text"] == "Streaming to Kitchen"
        assert "CF-Access-Client-Secret" not in r.connections[0]["headers"]
        a.stop()
        assert wait_until(lambda: not a.get_status()["running"])
        assert a.get_state()["settings"]["mode"] == "auto"


def test_auto_shows_a_rejected_token_and_does_not_fall_back(tmp_path):
    with relay() as r:
        engine = FakeEngine(r.port)
        a = make_api(tmp_path, local_engine=engine)
        form = {"mode": "auto", "addresses": address(r.port, token="wrong"), "targets": ["Kitchen"]}
        error = a.start(form)
        assert "rejected the token" in error and "wrong" not in error
        status = a.get_status()
        assert status["state"] == "error" and status["text"] == error and not status["running"]
        assert status["path"] == "" and engine.starts == 0 and not r.connections
        res = a.fetch_speakers(address(r.port, token="wrong"), mode="auto")
        assert res == {"devices": None, "error": error, "via": ""}
        assert engine.starts == 0


def test_auto_checks_the_address_and_needs_a_speaker_for_this_pc(tmp_path):
    engine = FakeEngine()
    a = make_api(tmp_path, local_engine=engine)
    assert "must start with" in a.start({"mode": "auto", "addresses": "http://nope", "targets": ["K"]})
    assert a.start({"mode": "auto", "addresses": "", "targets": []}) == api_module.NO_SPEAKER_CHOSEN
    assert a.get_status()["path"] == "Using This PC (no relay address is set)" and engine.starts == 0


def test_auto_lists_speakers_from_whichever_it_would_cast_through(tmp_path):
    engine_devices = [DEVICES[1]]
    with relay(devices=DEVICES) as r, relay(devices=engine_devices) as local:
        a = make_api(tmp_path, local_engine=FakeEngine(local.port))
        res = a.fetch_speakers(address(r.port), mode="auto")
        assert res == {"devices": DEVICES, "error": None, "via": "relay"}
        assert a.get_status()["path"] == f"Using the relay at 127.0.0.1:{r.port}"
        res = a.fetch_speakers(address(dead_port()), mode="auto")
        assert res == {"devices": engine_devices, "error": None, "via": "direct"}
        assert a.get_status()["path"] == "Using This PC (no relay answered)"


def test_auto_does_not_look_again_while_casting(tmp_path, monkeypatch):
    with relay(devices=DEVICES) as r:
        a = make_api(tmp_path, local_engine=FakeEngine())
        assert a.start({"mode": "auto", "addresses": address(r.port)}) == ""
        assert wait_until(lambda: a.get_status()["state"] == "streaming")
        monkeypatch.setattr(client, "find_relay", lambda *args: pytest.fail("looked during a cast"))
        assert a.fetch_speakers("", mode="auto") == {"devices": DEVICES, "error": None, "via": "relay"}
        assert a.start({"mode": "auto"}) == ""
        assert a.get_status()["path"] == f"Using the relay at 127.0.0.1:{r.port}"
        a.stop()
        assert wait_until(lambda: not a.get_status()["running"])


def test_the_path_shown_is_dropped_when_the_route_settings_change(tmp_path):
    a = make_api(tmp_path)
    a.start({"mode": "auto", "addresses": "", "targets": []})
    a.save_settings({"theme": "dark", "targets": ["K"]})
    assert a.get_status()["path"]
    a.save_settings({"addresses": "ws://new"})
    assert a.get_status()["path"] == ""


def test_looking_for_the_relay_is_shown_and_closing_meanwhile_starts_nothing(tmp_path, monkeypatch):
    a = make_api(tmp_path)
    seen = []

    def find(*args):
        seen.append(a.get_status()["text"])
        a.shutdown()                                          # the window closes during the look
        return "ws://127.0.0.1:1/?token=x", None

    monkeypatch.setattr(client, "find_relay", find)
    a.start({"mode": "auto", "addresses": "ws://127.0.0.1:1/?token=x"})
    assert seen == [api_module.LOOKING]
    assert not a.get_status()["running"] and a._streamer is None


# A relay found nearby on launch

NEARBY_LINK = "soundripple://setup?v=1&token=" + "t" * 30 + "&tls=0&host=100.64.0.7%3A8765"


def finder(*relays):
    asked = []

    def find(saved):
        asked.append(list(saved))
        return list(relays)
    find.asked = asked
    return find


def nearby_api(tmp_path, *relays, saved=""):
    a = api_module.Api(str(tmp_path / "settings.json"), local_engine=FakeEngine(), finder=finder(*relays))
    a.save_settings({"addresses": saved})
    return a


def seen(host="100.64.0.7", verified=True, name="Test relay"):
    return {"host": host, "port": 8765, "secure": False, "name": name, "verified": verified}


def test_a_verified_relay_is_offered_and_one_call_connects(tmp_path):
    old = "ws://192.168.1.50:8765/?token=" + "t" * 30
    a = nearby_api(tmp_path, seen(), saved=old)
    assert a.find_nearby() == {"name": "Test relay", "host": "100.64.0.7", "state": "ready"}
    assert a._finder.asked == [[old]]
    text = a.use_nearby()
    assert text.split() == ["ws://100.64.0.7:8765/?token=" + "t" * 30, old]
    assert a.get_state()["settings"]["addresses"] == text
    assert a.find_nearby() is None, "now it is saved, so it is not offered again"


def test_a_relay_without_a_token_is_listed_but_not_connected(tmp_path):
    a = nearby_api(tmp_path, seen(verified=False))
    assert a.find_nearby() == {"name": "Test relay", "host": "100.64.0.7", "state": "needs_setup"}
    assert a.use_nearby() == "" and a.get_state()["settings"]["addresses"] == ""
    # A relay that did not prove the token is never turned into an address, even with a saved token.
    b = nearby_api(tmp_path, seen(verified=False), saved="ws://h:1/?token=" + "t" * 30)
    assert b.find_nearby()["state"] == "needs_setup" and b.use_nearby() == ""


def test_nothing_nearby_or_a_failing_search_offers_nothing(tmp_path):
    assert nearby_api(tmp_path).find_nearby() is None
    a = nearby_api(tmp_path, seen(), saved="ws://100.64.0.7:8765/?token=" + "t" * 30)
    assert a.find_nearby() is None and a.use_nearby() == ""

    def broken(saved):
        raise OSError("no network")
    a._finder = broken
    assert a.find_nearby() is None


def test_a_setup_link_in_the_address_box_becomes_address_lines(tmp_path):
    a = nearby_api(tmp_path)
    assert a.import_setup(NEARBY_LINK) == "ws://100.64.0.7:8765/?token=" + "t" * 30
    assert a.import_setup("ws://h:1/?token=x") == "ws://h:1/?token=x"
    a.save_settings({"addresses": NEARBY_LINK})
    assert a.get_state()["settings"]["addresses"] == "ws://100.64.0.7:8765/?token=" + "t" * 30
    assert a.find_nearby() is None  # the finder has nothing, and saving the link did not look anywhere
