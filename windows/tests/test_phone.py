"""Tests for what the "Set up your phone" panel is given. Every token here is made up."""
from urllib.parse import quote

from test_api import make_api


def test_each_saved_address_comes_with_its_token(tmp_path):
    token = "made up+token/with&odd=signs"
    home = "ws://192.168.1.50:8765/?token=" + quote(token, safe="")  # as --show-setup writes it
    away = "wss://relay.example.com/?token=other-fake"
    assert make_api(tmp_path).phone_setup(f"  {home}\n\n{away}\n") == [
        {"name": "192.168.1.50:8765", "line": home, "token": token, "only_here": False},
        {"name": "relay.example.com", "line": away, "token": "other-fake", "only_here": False},
    ]


def test_an_address_that_means_this_pc_is_marked(tmp_path):
    relays = make_api(tmp_path).phone_setup(
        "ws://127.0.0.1:8765/?token=a ws://localhost/?token=b ws://[::1]:9000/?token=c ws://[fd00::2]:9000/?token=d")
    assert [r["only_here"] for r in relays] == [True, True, True, False]
    assert relays[2]["name"] == "[::1]:9000"


def test_half_typed_and_wrong_lines_do_no_harm(tmp_path):
    a = make_api(tmp_path)
    assert a.phone_setup("") == []
    assert a.phone_setup("http://host/?token=a relay.local ws:") == []
    assert a.phone_setup("ws://host") == [{"name": "host", "line": "ws://host", "token": "", "only_here": False}]
    assert a.phone_setup("ws://[half") == [{"name": "relay", "line": "ws://[half", "token": "", "only_here": False}]


def test_this_pcs_own_relay_is_never_offered(tmp_path):
    a = make_api(tmp_path)
    a.save_settings({"mode": "direct", "targets": ["Kitchen"]})
    assert a.phone_setup("") == []
