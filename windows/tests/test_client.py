"""Tests for client.py against a mock relay. No audio device and no real relay is used.

Run from the windows folder:  uv run --with pytest python -m pytest tests -q
"""
import contextlib
import socket
import threading
import time

import numpy as np
import pytest

import client
from mock_relay import TOKEN, MockRelay

CHUNK_FRAMES = 882  # 20 ms at 44100 Hz


def loud_chunk():
    t = np.arange(CHUNK_FRAMES) / 44100
    wave = (8000 * np.sin(2 * np.pi * 440 * t)).astype("<i2")
    return np.repeat(wave[:, None], 2, axis=1).tobytes()


QUIET_CHUNK = bytes(CHUNK_FRAMES * 4)


class FakeSource:
    """Feeds a chunk every 20 ms. Set .loud to switch between music and digital silence."""

    def __init__(self, loud=True, silent_never=False):
        self.loud = loud
        self.error = ""
        self.quiet = silent_never  # True: send nothing at all, like loopback with nothing playing
        self._stop = threading.Event()

    def start(self, feed):
        def run():
            while not self._stop.wait(0.02):
                if not self.quiet:
                    feed(loud_chunk() if self.loud else QUIET_CHUNK)
        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        self._stop.set()


def wait_until(condition, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def dead_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def address(port, token=TOKEN, scheme="ws"):
    return f"{scheme}://127.0.0.1:{port}/?token={token}"


@contextlib.contextmanager
def relay(**kw):
    r = MockRelay(**kw).start()
    try:
        yield r
    finally:
        r.stop()


@contextlib.contextmanager
def running(addresses, source=None, **kw):
    """A started Streamer that records every status text, and checks none shows the token."""
    seen = []
    streamer = client.Streamer(addresses, source=source or FakeSource(), **kw)
    done = threading.Event()

    def watch():
        while not done.wait(0.01):
            seen.append(streamer.status())

    threading.Thread(target=watch, daemon=True).start()
    streamer.start()
    streamer.seen = seen
    try:
        yield streamer
    finally:
        streamer.stop()
        wait_until(lambda: not streamer.running, 5)
        done.set()
        for status in seen + [streamer.status()]:
            assert TOKEN not in status.text and "token=" not in status.text
        assert not streamer.running


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(client, "ROUND_DELAY", 0.4)


# Connecting and streaming

def test_streams_pcm_with_targets_and_cloudflare_headers():
    with relay(require_cf=("my-id", "my-secret")) as r:
        names = ["Living Room", "Kitchen & Bar", "Kök"]
        with running([address(r.port)], targets=names, cf_id="my-id", cf_secret="my-secret") as s:
            assert wait_until(lambda: r.total_bytes > 20000)
            assert wait_until(lambda: s.status().text == f"Streaming to 127.0.0.1:{r.port}")
            assert wait_until(lambda: s.status().level > 0.05)
        conn = r.connections[0]
        assert conn["query"]["token"] == [TOKEN]
        assert conn["query"]["target"] == names
        assert conn["headers"]["CF-Access-Client-Id"] == "my-id"
        assert conn["headers"]["CF-Access-Client-Secret"] == "my-secret"


def test_no_targets_means_no_target_param():
    with relay() as r:
        with running([address(r.port)]):
            assert wait_until(lambda: r.total_bytes > 0)
        assert "target" not in r.connections[0]["query"]


def test_falls_back_to_second_address():
    with relay() as r:
        with running([address(dead_port()), address(r.port)]) as s:
            assert wait_until(lambda: r.total_bytes > 0, 10)
            assert s.status().text.endswith(f"127.0.0.1:{r.port}")
        assert len(r.connections) == 1


def test_unreachable_address_reports_host_only():
    port = dead_port()
    with running([address(port)]) as s:
        assert wait_until(lambda: s.status().text.startswith(f"Cannot reach 127.0.0.1:{port}"), 10)
        assert s.status().error


def test_reconnects_after_drop_starting_from_the_first_address():
    with relay() as first, relay() as second:
        with running([address(first.port), address(second.port)]) as s:
            assert wait_until(lambda: first.total_bytes > 0)
            first.drop_all()
            assert wait_until(lambda: len(first.connections) == 2, 8)
            assert wait_until(lambda: first.connections[1]["bytes"] > 0, 8)
            assert s.running
        assert second.connections == []


def test_reconnects_when_the_relay_comes_back():
    port = dead_port()
    with running([address(port)]) as s:
        assert wait_until(lambda: s.status().text.startswith("Cannot reach"), 10)
        r = MockRelay()
        r._ready = threading.Event()
        # Bring a relay up on the same port: it must be found by the next round.
        import asyncio
        from websockets.asyncio.server import serve

        async def main():
            r._loop = asyncio.get_running_loop()
            r._stopped = asyncio.Event()
            async with serve(r._handler, "127.0.0.1", port, process_request=r._process_request):
                await r._stopped.wait()

        t = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
        t.start()
        try:
            assert wait_until(lambda: r.total_bytes > 0, 10)
        finally:
            r._loop.call_soon_threadsafe(r._stopped.set)
            t.join(5)


# Close codes, with a source that sends nothing (silence pause or nothing playing)

@pytest.mark.parametrize("code, words", [
    (4401, "rejected the token"),
    (4404, "none of the chosen speakers"),
    (4000, "took over"),
])
def test_special_close_codes_stop_retrying(code, words):
    with relay(close_code=code, close_delay=0.3) as r:
        with running([address(r.port)], source=FakeSource(silent_never=True)) as s:
            assert wait_until(lambda: not s.running, 5)
            status = s.status()
            assert words in status.text and status.error
            time.sleep(1.0)  # longer than a retry round: it must not reconnect
            assert len(r.connections) == 1


def test_wrong_token_is_rejected_by_the_relay():
    with relay() as r:
        with running([address(r.port, token="not-the-token")], source=FakeSource(silent_never=True)) as s:
            assert wait_until(lambda: not s.running, 5)
            assert "rejected the token" in s.status().text
        assert r.total_bytes == 0


# Silence

def test_stops_sending_after_silence_and_resumes(monkeypatch):
    monkeypatch.setattr(client, "SILENCE_PAUSE", 0.6)
    source = FakeSource(loud=False)
    with relay() as r:
        with running([address(r.port)], source=source) as s:
            assert wait_until(lambda: s.status().text.endswith("nothing playing"), 5)
            settled = r.total_bytes
            time.sleep(0.5)
            assert r.total_bytes == settled
            source.loud = True
            assert wait_until(lambda: r.total_bytes > settled + 10000)
            assert wait_until(lambda: s.status().text.startswith("Streaming to"))


def test_nothing_playing_when_the_source_delivers_nothing(monkeypatch):
    monkeypatch.setattr(client, "SILENCE_PAUSE", 0.5)
    with relay() as r:
        with running([address(r.port)], source=FakeSource(silent_never=True)) as s:
            assert wait_until(lambda: s.status().text == f"Connected to 127.0.0.1:{r.port}, nothing playing")
            assert r.total_bytes == 0


# Speaker notices

TAKEN_TEXT = "Another device is playing on Entertainment Room"


def connected(r, s):
    return wait_until(lambda: r._sockets and s.status().text.endswith(f"127.0.0.1:{r.port}"))


def test_speaker_notice_texts():
    frame = '{"type": "speakers", "taken": %s, "unreachable": %s}'
    assert client.speaker_notice(frame % ('["Entertainment Room"]', "[]")) == TAKEN_TEXT
    assert client.speaker_notice(frame % ("[]", '["Home Cinema"]')) == "Cannot reach Home Cinema, retrying"
    assert client.speaker_notice(frame % ('["A", "B", "C"]', '["D", "E"]')) == (
        "Another device is playing on A, B and C. Cannot reach D and E, retrying")
    assert client.speaker_notice(frame % ("[]", "[]")) == ""


def test_speaker_notice_when_something_else_took_the_speaker():
    frame = '{"type": "speakers", "taken": %s, "unreachable": [], "outside": %s}'
    back = "To take it back, pause for 5 seconds and play again"
    assert client.speaker_notice(frame % ('["Home Cinema"]', '["Home Cinema"]')) == (
        f"Home Cinema stopped taking this audio, probably for another device. {back}")
    assert client.speaker_notice(frame % ('["A", "B"]', '["A"]')) == (
        f"A stopped taking this audio, probably for another device. {back}. Another device is playing on B")
    assert client.speaker_notice(frame % ('["A"]', '"A"')) is None


@pytest.mark.parametrize("junk", [
    "not json", "", "[]", "null", "5", '"speakers"', pytest.param("[" * 100000, id="deeply-nested"),
    '{"type": "other", "taken": [], "unreachable": []}',
    '{"taken": ["A"], "unreachable": []}',
    '{"type": "speakers", "taken": ["A"]}',
    '{"type": "speakers", "taken": "Kitchen", "unreachable": []}',
    '{"type": "speakers", "taken": [1], "unreachable": []}',
    '{"type": "speakers", "taken": [], "unreachable": null}',
    b'{"type": "speakers", "taken": ["A"], "unreachable": []}',
])
def test_speaker_notice_ignores_other_frames(junk):
    assert client.speaker_notice(junk) is None


def test_speaker_notice_replaces_the_streaming_status_until_all_clear():
    with relay() as r:
        with running([address(r.port)]) as s:
            assert connected(r, s)
            r.send_speakers(taken=["Entertainment Room"])
            assert wait_until(lambda: s.status().notice)
            start, sent = len(s.seen), r.total_bytes
            time.sleep(0.5)  # audio keeps flowing, the notice must stay
            assert r.total_bytes > sent
            assert {(x.text, x.notice) for x in s.seen[start:]} == {(TAKEN_TEXT, True)}
            assert wait_until(lambda: s.status().level > 0.05)
            r.send_speakers(unreachable=["Home Cinema"])
            assert wait_until(lambda: s.status().text == "Cannot reach Home Cinema, retrying")
            r.send_speakers()
            assert wait_until(lambda: s.status().text == f"Streaming to 127.0.0.1:{r.port}")
            assert not s.status().notice


def test_speaker_notice_arrives_when_the_source_delivers_nothing(monkeypatch):
    monkeypatch.setattr(client, "SILENCE_PAUSE", 0.3)
    with relay() as r:
        with running([address(r.port)], source=FakeSource(silent_never=True)) as s:
            assert wait_until(lambda: r._sockets and s.status().text.endswith("nothing playing"))
            r.send_speakers(taken=["Entertainment Room"])
            assert wait_until(lambda: s.status().text == TAKEN_TEXT)
            time.sleep(0.5)
            assert s.status() == client.Status(TAKEN_TEXT, 0.0, False, True)
            r.send_speakers()
            assert wait_until(lambda: s.status().text.endswith("nothing playing"))
            assert r.total_bytes == 0


def test_junk_frames_neither_drop_the_connection_nor_clear_a_notice():
    with relay() as r:
        with running([address(r.port)]) as s:
            assert connected(r, s)
            r.send_speakers(taken=["Entertainment Room"])
            assert wait_until(lambda: s.status().text == TAKEN_TEXT)
            for junk in ["not json", "[]", '{"type": "other"}',
                         '{"type": "speakers", "taken": "x", "unreachable": []}', b"\x00\x01"]:
                r.send_all(junk)
            sent = r.total_bytes
            time.sleep(0.8)
            assert s.status().text == TAKEN_TEXT
            assert r.total_bytes > sent and len(r.connections) == 1


def test_speaker_notice_is_cleared_by_a_reconnect():
    with relay() as r:
        with running([address(r.port)]) as s:
            assert connected(r, s)
            r.send_speakers(unreachable=["Home Cinema"])
            assert wait_until(lambda: s.status().notice)
            r.drop_all()
            assert wait_until(lambda: len(r.connections) == 2 and r.connections[1]["bytes"] > 0)
            assert wait_until(lambda: s.status().text == f"Streaming to 127.0.0.1:{r.port}")
            assert not s.status().notice


def test_speaker_notice_is_cleared_by_stop():
    with relay() as r:
        with running([address(r.port)]) as s:
            assert connected(r, s)
            r.send_speakers(taken=["Entertainment Room"])
            assert wait_until(lambda: s.status().notice)
            s.stop()
            assert wait_until(lambda: not s.running)
            assert s.status() == client.Status("Stopped", 0.0, False, False)


# Stop and token safety

def test_stop_is_prompt_even_while_connecting():
    port = dead_port()
    s = client.Streamer([address(port)], source=FakeSource())
    s.start()
    time.sleep(0.2)
    start = time.monotonic()
    s.stop()
    assert time.monotonic() - start < 0.1
    assert wait_until(lambda: not s.running, 4)
    assert s.status().text == "Stopped"


@pytest.mark.parametrize("bad", ["ws://:99999/?token=" + TOKEN, "ws://[bad/?token=" + TOKEN,
                                 "wss://127.0.0.1:1/?token=" + TOKEN])
def test_token_never_shows_for_bad_addresses(bad):
    with running([bad]) as s:
        assert wait_until(lambda: s.status().text.startswith("Cannot reach"), 10)
        assert s.status().error


# Speakers

DEVICES = [{"name": "Kitchen", "address": "10.0.0.5", "id": "AA:BB", "model": "AudioAccessory5,1"},
           {"name": "TV", "address": "10.0.0.6", "id": "CC:DD", "model": ""}]


def test_fetch_devices_sends_token_and_cloudflare_headers_and_drops_target():
    with relay(devices=DEVICES, require_cf=("i", "s")) as r:
        found, error = client.fetch_devices([address(r.port) + "&target=Old"], "i", "s")
        assert error is None and found == DEVICES
        request = r.device_requests[0]
        assert request["query"] == {"token": [TOKEN]}
        assert request["headers"]["CF-Access-Client-Id"] == "i"


def test_fetch_devices_tries_each_address():
    with relay(devices=DEVICES) as r:
        found, error = client.fetch_devices([address(dead_port()), address(r.port)])
        assert found == DEVICES


def test_fetch_devices_errors():
    with relay(devices=DEVICES) as r:
        found, error = client.fetch_devices([address(r.port, token="wrong")])
        assert found is None and "rejected the token" in error
    with relay(require_cf=("i", "s")) as r:
        found, error = client.fetch_devices([address(r.port)])
        assert found is None and "403" in error
    with relay(devices_body="not json") as r:
        found, error = client.fetch_devices([address(r.port)])
        assert found is None and "Unreadable" in error
    found, error = client.fetch_devices([address(dead_port())])
    assert found is None and error.startswith("Cannot reach 127.0.0.1:")
    assert TOKEN not in error
    assert client.fetch_devices([])[0] is None


# Helpers and settings

def test_host_of_hides_the_token():
    assert client.host_of("ws://relay.example:9000/?token=abc") == "relay.example:9000"
    assert client.host_of("wss://relay.example/?token=abc") == "relay.example"
    assert client.host_of("ws://[::1]:9/?token=abc") == "[::1]:9"
    assert client.host_of("ws://[bad/?token=abc") == "relay"


def test_stream_url_and_devices_target():
    url = client.stream_url("ws://h:1/?token=a%20b", ["A B", "x&y=z", "Kök"])
    assert url == "ws://h:1/?token=a%20b&target=A%20B&target=x%26y%3Dz&target=K%C3%B6k"
    assert client.stream_url("ws://h:1/", []) == "ws://h:1/"
    assert client.devices_target("wss://h/x/?token=a&target=Z") == (True, "h", 443, "/devices?token=a")
    assert client.devices_target("ws://h:5/") == (False, "h", 5, "/devices")


def test_check_addresses():
    assert client.check_addresses([]) is not None
    assert client.check_addresses(["http://x"]) is not None
    assert client.check_addresses(["ws://x", "wss://y"]) is None


def test_settings_round_trip_and_bad_files(tmp_path):
    path = str(tmp_path / "SoundRipple" / "settings.json")
    assert client.load_settings(path) == client.DEFAULT_SETTINGS
    saved = {"mode": "direct", "addresses": "ws://a\nws://b","cf_id": "i", "cf_secret": "s", "targets": ["K"], "device": "D",
             "target_models": {"K": "AudioAccessory6,1"},
             "theme": "light", "delay": 350, "tour_seen": True,
             "keep_in_tray": True, "start_in_tray": True, "known_speakers": {"K": "AudioAccessory6,1"}}
    client.save_settings(saved, path)
    assert client.load_settings(path) == saved
    with open(path, "w") as f:
        f.write("{not json")
    assert client.load_settings(path) == client.DEFAULT_SETTINGS
    with open(path, "w") as f:
        f.write('{"targets": "wrong type", "device": "D"}')
    loaded = client.load_settings(path)
    assert loaded["targets"] == [] and loaded["device"] == "D" and loaded["theme"] == "system"
    with open(path, "w") as f:
        f.write('{"theme": "purple"}')
    assert client.load_settings(path)["theme"] == "system"


# Delay

@pytest.mark.parametrize("value, clean", [
    (200, 200), (100, 100), (2000, 2000), (99, 100), (-5, 100), (5000, 2000),
    (224, 200), (225, 250),                                     # steps of 50
    (True, 200), ("300", 200), (300.0, 200), (None, 200),       # not a whole number
])
def test_clean_delay(value, clean):
    assert client.clean_delay(value) == clean and type(client.clean_delay(value)) is int


@pytest.mark.parametrize("saved, delay", [("{}", 200), ('{"delay": 450}', 450), ('{"delay": 10}', 100),
                                          ('{"delay": true}', 200), ('{"delay": "900"}', 200)])
def test_saved_delay_is_cleaned(tmp_path, saved, delay):
    path = tmp_path / "settings.json"
    path.write_text(saved)
    assert client.load_settings(str(path))["delay"] == delay


def test_stream_url_carries_the_delay_in_place_of_one_in_the_address():
    assert client.stream_url("ws://h:1/?token=a", ["K"], 350) == "ws://h:1/?token=a&target=K&delay=350"
    assert client.stream_url("ws://h:1/?delay=900&token=a", [], 350) == "ws://h:1/?token=a&delay=350"
    assert client.stream_url("ws://h:1/?token=a&delay=900", []) == "ws://h:1/?token=a&delay=900"


def test_delay_goes_with_every_connect_and_a_change_is_sent_once():
    with relay() as r:
        with running([address(r.port)], delay=300) as s:
            assert wait_until(lambda: r.total_bytes > 0)
            assert r.connections[0]["query"]["delay"] == ["300"]
            assert r.connections[0]["texts"] == []
            s.set_delay(300)                                     # no change, nothing to send
            s.set_delay(650)
            assert wait_until(lambda: r.connections[0]["texts"])
            sent = r.total_bytes
            assert wait_until(lambda: r.total_bytes > sent + 20 * len(loud_chunk()))
            assert r.connections[0]["texts"] == ['{"type": "delay", "ms": 650}']
            r.drop_all()
            assert wait_until(lambda: len(r.connections) > 1 and r.connections[1]["bytes"] > 0)
            assert r.connections[1]["query"]["delay"] == ["650"] and r.connections[1]["texts"] == []


def test_delay_change_is_sent_while_nothing_plays():
    with relay() as r:
        with running([address(r.port)], source=FakeSource(silent_never=True)) as s:
            assert wait_until(lambda: r.connections and s.status().text.startswith(("Streaming", "Connected")))
            assert r.connections[0]["query"]["delay"] == ["200"]
            s.set_delay(500)
            assert wait_until(lambda: r.connections[0]["texts"] == ['{"type": "delay", "ms": 500}'])


def test_delay_changed_while_disconnected_goes_with_the_next_connect():
    port = dead_port()
    with running([address(port)]) as s:
        s.set_delay(800)
        assert s.delay == 800


# Looking for a relay (auto mode)

@contextlib.contextmanager
def tcp_server(reply):
    """Accepts connections and answers each with these bytes, or never answers when None."""
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(0.05)
    done = threading.Event()
    held = []

    def run():
        while not done.is_set():
            try:
                conn, _ = server.accept()
            except OSError:
                continue
            held.append(conn)
            if reply is not None:
                conn.settimeout(5)
                conn.recv(4096)
                conn.sendall(reply)
                conn.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1]
    finally:
        done.set()
        thread.join(5)
        for conn in held:
            conn.close()
        server.close()


def test_find_relay_takes_the_first_address_that_answers():
    assert client.find_relay([]) == (None, None)
    assert client.find_relay([address(dead_port()), "ws://[bad", "ws://"]) == (None, None)
    with relay() as r:
        assert client.find_relay([address(dead_port()), address(r.port)]) == (address(r.port), None)
        assert r.device_requests[0]["query"] == {"token": [TOKEN]} and not r.connections


@pytest.mark.parametrize("relay_kw, token, words", [
    ({}, "wrong", "rejected the token"),
    ({"require_cf": ("i", "s")}, TOKEN, "HTTP 403"),
])
def test_find_relay_stops_at_a_relay_that_refuses(relay_kw, token, words):
    with relay(**relay_kw) as refusing, relay() as willing:
        found, error = client.find_relay([address(refusing.port, token), address(willing.port)])
        assert found is None and words in error and f"127.0.0.1:{refusing.port}" in error
        assert "token=" not in error and not willing.device_requests


def test_find_relay_sends_the_cloudflare_headers():
    with relay(require_cf=("i", "s")) as r:
        assert client.find_relay([address(r.port)], "i", "s") == (address(r.port), None)


@pytest.mark.parametrize("reply", [
    b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n",   # a tunnel whose relay is off
    b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n",     # some other web server
    b"SSH-2.0-OpenSSH\r\n",
    b"",
])
def test_find_relay_passes_over_what_is_not_a_relay(reply):
    with tcp_server(reply) as port, relay() as r:
        assert client.find_relay([address(port), address(r.port)]) == (address(r.port), None)


def test_find_relay_counts_a_slow_answer_as_a_relay(monkeypatch):
    """With the right token a relay may still be scanning; a wrong one is refused at once."""
    monkeypatch.setattr(client, "CONNECT_TIMEOUT", 0.3)
    with tcp_server(None) as port:
        started = time.monotonic()
        assert client.find_relay([address(port)]) == (address(port), None)
        assert time.monotonic() - started < 2
