"""Tests for the tray: what api.py hands it and what tray.py makes of it.

The menu is a real Windows Forms menu, but nothing is put on screen.
"""
import ctypes
import threading
from types import SimpleNamespace

import pytest

import client
import tray
from test_api import make_api
from test_client import DEVICES, address, relay, wait_until


def menu_of(api):
    t = tray.Tray(api, window=None, icon_file="")
    t._menu = tray.WinForms.ContextMenuStrip()
    t._fill_menu()
    return t


def lines(t):
    """(text, enabled, ticked) of every menu entry, leaving out the separators."""
    return [(i.Text, i.Enabled, i.Checked) for i in t._menu.Items if isinstance(i, tray.WinForms.ToolStripMenuItem)]


def test_the_last_speaker_list_is_remembered_for_the_next_run(tmp_path):
    with relay(devices=DEVICES) as r:
        assert make_api(tmp_path).fetch_speakers(address(r.port), mode="relay")["devices"] == DEVICES
    names = [name for name, _ in make_api(tmp_path)._tray_view()["speakers"]]
    assert names == [d["name"] for d in DEVICES]


def test_an_empty_or_failed_list_keeps_the_remembered_one(tmp_path):
    a = make_api(tmp_path)
    a.save_settings({"known_speakers": {"Kitchen": ""}})
    with relay(devices=[]) as r:
        a.fetch_speakers(address(r.port), mode="relay")
    a.fetch_speakers("ws://127.0.0.1:1/?token=x", mode="relay")
    assert a._tray_view()["speakers"] == [("Kitchen", False)]


def test_ticking_a_speaker_saves_it_and_tells_the_page(tmp_path):
    a = make_api(tmp_path)
    a.save_settings({"known_speakers": {"Kitchen": "AudioAccessory5,1", "TV": ""}, "targets": ["Gone"]})
    before = a.get_status()["speakers_rev"]
    a._toggle_speaker("Kitchen")
    assert a._tray_view()["speakers"] == [("Kitchen", True), ("TV", False), ("Gone", True)]
    saved = client.load_settings(str(tmp_path / "settings.json"))
    assert saved["targets"] == ["Gone", "Kitchen"]
    assert saved["target_models"] == {"Gone": "", "Kitchen": "AudioAccessory5,1"}
    assert a.get_status()["speakers_rev"] == before + 1
    a._toggle_speaker("Gone")
    assert a._tray_view()["speakers"] == [("Kitchen", True), ("TV", False)]


def test_the_menu_starts_and_stops_with_the_saved_settings(tmp_path):
    with relay() as r:
        a = make_api(tmp_path)
        a.save_settings({"mode": "relay", "addresses": address(r.port), "targets": ["Kitchen"],
                         "known_speakers": {"Kitchen": "", "Bed & Bath": ""}})
        t = menu_of(a)
        assert lines(t) == [("Not casting", False, False), ("Start casting", True, False),
                            ("Kitchen", True, True), ("Bed && Bath", True, False),
                            ("Open AudioBridge", True, False), ("Quit", True, False)]
        t._menu.Items[1].PerformClick()
        assert wait_until(lambda: a.get_status()["state"] == "streaming")
        assert r.connections[0]["query"]["target"] == ["Kitchen"]
        t._fill_menu()
        assert ("Stop casting", True, False) in lines(t)
        assert ("Kitchen", False, True) in lines(t)  # fixed while casting
        assert ("Stop casting to change speakers", False, False) in lines(t)
        a._toggle_speaker("Kitchen")
        assert a._tray_view()["speakers"][0] == ("Kitchen", True)
        t._menu.Items[1].PerformClick()
        assert wait_until(lambda: not a.get_status()["running"])


def test_a_tick_in_the_menu_reaches_the_settings(tmp_path):
    a = make_api(tmp_path)
    a.save_settings({"known_speakers": {"Bed & Bath": ""}})
    t = menu_of(a)
    next(i for i in t._menu.Items if i.Text == "Bed && Bath").PerformClick()
    assert a._tray_view()["speakers"] == [("Bed & Bath", True)]


def test_the_menu_says_when_no_speakers_are_known(tmp_path):
    assert any(text.startswith("No speakers listed yet") for text, _, _ in lines(menu_of(make_api(tmp_path))))


def test_the_tray_never_waits_for_a_start_that_is_still_looking(tmp_path, monkeypatch):
    a = make_api(tmp_path)
    looking, let_go = threading.Event(), threading.Event()

    def slow_look(*args):
        looking.set()
        let_go.wait(5)
        return None, "nothing there"

    monkeypatch.setattr(client, "find_relay", slow_look)
    a.save_settings({"known_speakers": {"Kitchen": ""}})
    starter = threading.Thread(target=a.start, args=({"mode": "auto", "addresses": "ws://relay.test"},))
    starter.start()
    try:
        assert looking.wait(5)
        t = menu_of(a)  # would hang here if it needed the lock start() holds
        assert lines(t)[:3] == [("Starting to cast", False, False), ("Starting...", False, False),
                                ("Kitchen", False, False)]
        a._toggle_speaker("Kitchen")
        assert a._tray_view()["speakers"] == [("Kitchen", False)]
    finally:
        let_go.set()
        starter.join(5)
    assert not a._tray_view()["starting"]


def test_reading_for_the_tray_leaves_the_page_status_alone(tmp_path):
    a = make_api(tmp_path)
    a._stopping, a._meter = True, 50.0
    a._tray_view()
    assert a._stopping and a._meter == 50.0


def test_tooltip_fits_what_windows_allows():
    assert tray.tooltip("Not casting") == "AudioBridge: Not casting"
    long = tray.tooltip("Streaming to " + "a very long speaker name, " * 5)
    assert len(long) == tray.TOOLTIP_LIMIT and long.endswith("...")


@pytest.mark.parametrize("keep, icon, quitting, reason, hides", [
    (True, True, False, "UserClosing", True),
    (False, True, False, "UserClosing", False),       # the default: Close quits
    (True, False, False, "UserClosing", False),       # no icon, so no way back
    (True, True, True, "UserClosing", False),         # Quit in the tray menu
    (True, True, False, "WindowsShutDown", False),
    (True, True, False, "TaskManagerClosing", False),
])
def test_when_closing_goes_to_the_tray(tmp_path, keep, icon, quitting, reason, hides):
    a = make_api(tmp_path)
    a.save_settings({"keep_in_tray": keep})
    done = []
    a.shutdown = lambda: done.append("shutdown")
    t = tray.Tray(a, window=None, icon_file="")
    t._icon = object() if icon else None
    t._quitting = quitting
    t._form = SimpleNamespace(Hide=lambda: done.append("hide"))
    t._forget_close_reason = lambda: None  # needs a real form, covered below
    args = SimpleNamespace(Cancel=False, CloseReason=getattr(tray.WinForms.CloseReason, reason))
    t._form_closing(None, args)
    assert args.Cancel == hides
    assert done == (["hide"] if hides else ["shutdown"])


def test_a_close_from_outside_still_quits_after_the_window_went_to_the_tray(tmp_path):
    a = make_api(tmp_path)
    a.save_settings({"keep_in_tray": True})
    done = []
    a.shutdown = lambda: done.append("shutdown")
    form = tray.WinForms.Form()  # given a window handle, never shown
    handle = ctypes.c_void_p(form.Handle.ToInt64())
    t = tray.Tray(a, window=None, icon_file="")
    t._icon, t._form = object(), form
    form.FormClosing += t._form_closing
    send = ctypes.windll.user32.SendMessageW
    send(handle, 0x112, 0xF060, 0)  # WM_SYSCOMMAND SC_CLOSE: the title bar X
    assert done == [] and not form.IsDisposed
    send(handle, 0x10, 0, 0)        # a bare WM_CLOSE: Task Manager and the like
    assert done == ["shutdown"]
    form.Dispose()


def test_tray_settings_default_off():
    assert client.DEFAULT_SETTINGS["keep_in_tray"] is False
    assert client.DEFAULT_SETTINGS["start_in_tray"] is False
