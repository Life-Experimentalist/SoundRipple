"""Two clients sharing speakers: runs the real relay handler with a fake AirPlay layer."""
import asyncio
import contextlib
import errno
import hmac
import io
import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import struct
import sys
import tempfile
import types
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

import zeroconf.asyncio
from pyatv.const import DeviceModel, PairingRequirement
from pyatv.interface import DeviceInfo
from pyatv.protocols.raop.protocols import StreamContext
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus
from websockets.asyncio.server import serve

import relay as r


NO_PAIRING = types.SimpleNamespace(pairing=r.PairingRequirement.NotNeeded)


def dev(name):
    return types.SimpleNamespace(name=name, identifier=name.lower(), all_identifiers=[name.lower()], address="1.1.1.1",
                                 get_service=lambda protocol: NO_PAIRING)


events = []
failing = set()  # speakers whose AirPlay session dies straight away


async def fake_play(self, reader, name, conf, after=None):
    if after is not None:
        await asyncio.gather(after, return_exceptions=True)
    events.append(("start", name))
    if name in failing:
        return
    self.failed.discard(conf.identifier)
    got = 0
    while True:
        data = await reader.read(65536)
        if not data:
            break
        got += len(data)
    events.append(("stop", name))


def loud():
    return struct.pack("<h", 8000) * 4410 * 2


def quiet():
    return bytes(4410 * 4)


real_play = r.Relay._play  # kept before main() swaps in fake_play


class FakeAtv:
    """Stands in for a pyatv connection; the test decides when the speaker accepts or the stream ends."""

    def __init__(self):
        raop = types.SimpleNamespace(control_port=0, timing_port=0)
        self.settings = types.SimpleNamespace(protocols=types.SimpleNamespace(raop=raop))
        self.stream = self
        self.reader = None
        self.connected = False
        self.finish = asyncio.Event()

    async def stream_file(self, reader, volume=None):
        self.reader = reader
        await self.finish.wait()

    def ports(self):
        return (self.settings.protocols.raop.control_port, self.settings.protocols.raop.timing_port)

    def close(self):
        pass


def start_real(relay, name):
    """Run the real _play against a fake speaker."""
    atv = FakeAtv()

    async def connect_fake(conf):
        atv.connected = True
        return atv

    async def run():
        relay._connect = connect_fake
        await real_play(relay, asyncio.StreamReader(), name, dev(name))

    return atv, asyncio.create_task(run())


async def test_reachable_only_after_speaker_accepts():
    relay = r.Relay([], "tok")
    relay.failed = {"a"}
    atv, task = start_real(relay, "A")
    await asyncio.sleep(0.05)
    assert relay.failed == {"a"}, "still waiting for the speaker, so not reachable yet"
    atv.reader.on_open()  # live_pcm calls this once pyatv opens the audio source
    assert relay.failed == set(), relay.failed
    atv.finish.set(); await task


async def test_udp_ports():
    relay = r.Relay([], "tok", udp_ports=(6600, 6603))  # room for two speakers
    a, task_a = start_real(relay, "A")
    await asyncio.sleep(0.05)
    b, task_b = start_real(relay, "B")
    await asyncio.sleep(0.05)
    assert a.ports() == (6600, 6601) and b.ports() == (6602, 6603), (a.ports(), b.ports())
    c, task_c = start_real(relay, "C")
    await asyncio.sleep(0.05)
    assert task_c.done() and not c.connected, "no free ports: do not even connect to the speaker"
    a.finish.set(); await task_a
    d, task_d = start_real(relay, "D")
    await asyncio.sleep(0.05)
    assert d.ports() == (6600, 6601), d.ports()
    b.finish.set(); d.finish.set(); await task_b; await task_d

    free = r.Relay([], "tok")  # no range given: leave pyatv to pick
    e, task_e = start_real(free, "E")
    await asyncio.sleep(0.05)
    assert e.ports() == (0, 0), e.ports()
    e.finish.set(); await task_e


async def test_live_source_reports_open():
    """The other half of the status fix: the real hook pyatv calls must run on_open."""
    calls = []
    reader = asyncio.StreamReader()
    reader.on_open = lambda: calls.append(1)
    source = await r.live_pcm._open_live_source(reader, 44100, 2, 2)
    assert calls == [1], calls
    await source.close()
    plain = await r.live_pcm._open_live_source(asyncio.StreamReader(), 44100, 2, 2)  # no hook is fine
    await plain.close()


async def test_idle_source_does_not_lag():
    """With nothing coming in, silence must be handed out at once. pyatv does the pacing, so any
    wait longer than a packet (8 ms) makes a held session fall behind real time."""
    source = await r.live_pcm._open_live_source(asyncio.StreamReader(), 44100, 2, 2)
    start = time.monotonic()
    for _ in range(50):
        assert await source.readframes(352) == bytes(352 * 4)
    took = time.monotonic() - start
    assert took < 0.2, f"50 silent packets (0.4 s of sound) took {took:.2f} s"
    await source.close()


def test_parse_udp_ports():
    assert r.parse_udp_ports("6600-6619") == (6600, 6619)
    for bad in ("6600", "6600-6600", "6619-6600", "0-9", "65535-65536", "a-b"):
        try:
            r.parse_udp_ports(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


async def notices(ws):
    """Every status message waiting on this client's socket."""
    found = []
    while True:
        try:
            found.append(json.loads(await asyncio.wait_for(ws.recv(), 0.1)))
        except asyncio.TimeoutError:
            return found


async def test_notice_without_audio():
    """Apps stop sending during silence, so the relay has to report changes by itself."""
    events.clear()
    relay = r.Relay([], "tok")
    relay.devices = [dev("A")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.IDLE_S = 1.0
    relay.TAKEOVER_S = 0
    janitor = asyncio.create_task(relay.janitor())
    async with serve(relay.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}/?token=tok&target=A"
        phone = await connect(url)
        await phone.send(loud()); await asyncio.sleep(0.05)
        laptop = await connect(url)
        await laptop.send(loud()); await asyncio.sleep(0.05)
        await phone.send(loud()); await asyncio.sleep(0.05)
        got = await notices(phone)
        assert got == [{"type": "speakers", "taken": ["A"], "unreachable": []}], got
        await asyncio.sleep(2.2)  # neither client sends anything now
        got = await notices(phone)
        assert got == [{"type": "speakers", "taken": [], "unreachable": []}], got
        await phone.close(); await laptop.close()
    janitor.cancel()


async def test_pause_keeps_the_session():
    """A pause must not end the AirPlay session: a new one drops the first seconds of sound."""
    events.clear()
    relay = r.Relay([], "tok")
    relay.devices = [dev("A")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.IDLE_S = 0.5
    relay.HOLD_S = 3.5
    janitor = asyncio.create_task(relay.janitor())
    async with serve(relay.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}/?token=tok&target=A"
        phone = await connect(url)
        await phone.send(loud()); await asyncio.sleep(1.8)  # longer than IDLE_S, shorter than HOLD_S
        assert "a" in relay.slots and events == [("start", "A")], (events, relay.slots)
        phone_client = relay.slots["a"].owner
        # a second app that plays nothing is not told the speaker is in use
        laptop = await connect(url)
        await laptop.send(quiet()); await asyncio.sleep(0.05)
        assert await notices(laptop) == []
        # playing again uses the same session
        await phone.send(loud()); await asyncio.sleep(0.8)
        assert events == [("start", "A")], events
        # but it can be taken at once, and only then is the phone told
        await laptop.send(loud()); await asyncio.sleep(0.05)
        assert relay.slots["a"].owner is not phone_client
        await phone.send(quiet()); await asyncio.sleep(0.05)
        got = await notices(phone)
        assert got == [{"type": "speakers", "taken": ["A"], "unreachable": []}], got
        # nobody playing for longer than the hold time frees the speaker
        await asyncio.sleep(5)
        assert not relay.slots, relay.slots
        await phone.close(); await laptop.close()
    janitor.cancel()


async def test_held_session_ending_is_not_a_failure():
    """Something else may take a speaker during a pause. That is not an unreachable speaker."""
    events.clear()
    relay = r.Relay([], "tok")
    relay.devices = [dev("A")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.IDLE_S = 0.5
    janitor = asyncio.create_task(relay.janitor())
    async with serve(relay.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        phone = await connect(f"ws://127.0.0.1:{port}/?token=tok&target=A")
        await phone.send(loud()); await asyncio.sleep(0.8)
        relay.slots["a"].reader.feed_eof()  # the session ends without the relay releasing it
        await asyncio.sleep(1.2)
        assert not relay.slots and relay.failed == set() and relay.retry_at == {}, (relay.failed, relay.retry_at)
        assert await notices(phone) == []
        await phone.send(loud()); await asyncio.sleep(0.05)
        assert events == [("start", "A"), ("stop", "A"), ("start", "A")], ("no wait before reconnecting", events)
        await phone.close()
    janitor.cancel()


async def test_dead_speaker():
    events.clear()
    failing.add("A")
    relay = r.Relay([], "tok")
    relay.devices = [dev("A")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.RETRY_S = 0.5
    async with serve(relay.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        phone = await connect(f"ws://127.0.0.1:{port}/?token=tok&target=A")
        for _ in range(4):
            await phone.send(loud()); await asyncio.sleep(0.05)
        assert not relay.slots, "a dead session must be dropped, not fed"
        assert events == [("start", "A")], ("no reconnect inside the backoff", events)
        got = await notices(phone)
        assert got == [{"type": "speakers", "taken": [], "unreachable": ["A"]}], got
        for _ in range(8):
            await phone.send(loud()); await asyncio.sleep(0.05)
        assert events == [("start", "A")] * 2, ("one retry per backoff", events)
        failing.clear()
        for _ in range(14):
            await phone.send(loud()); await asyncio.sleep(0.05)
        assert "a" in relay.slots and not relay.slots["a"].task.done(), relay.slots
        got = await notices(phone)
        assert got[-1] == {"type": "speakers", "taken": [], "unreachable": []}, got
        await phone.close(); await asyncio.sleep(0.2)


async def test_unreachable_mark_ends_with_its_users():
    """A failure must not greet the next app that connects."""
    events.clear()
    failing.add("A")
    relay = r.Relay([], "tok")
    relay.devices = [dev("A")]
    relay.scanned_at = time.monotonic() + 1e9
    async with serve(relay.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}/?token=tok&target=A"
        phone = await connect(url)
        laptop = await connect(url)
        for _ in range(4):
            await phone.send(loud()); await asyncio.sleep(0.05)
        assert relay.failed == {"a"}, relay.failed
        await phone.close(); await asyncio.sleep(0.2)
        assert relay.failed == {"a"}, "the laptop still uses it"
        await laptop.close(); await asyncio.sleep(0.2)
        assert relay.failed == set(), relay.failed
    failing.clear()


def receiver(name, address=None):
    return types.SimpleNamespace(name=name, identifier=name.lower(), all_identifiers=[name.lower()],
                                 address=address or "10.0.0.%d" % ord(name), get_service=lambda protocol: NO_PAIRING)


async def test_scan_miss():
    """One scan that misses a speaker must not make it unknown."""
    answers = [[receiver("A"), receiver("B")], [receiver("B")], [receiver("B")]]

    async def fake_scan(loop, timeout, hosts=None):
        if hosts:
            return []  # nothing answers when asked directly
        return answers.pop(0)

    real, r.pyatv.scan = r.pyatv.scan, fake_scan
    try:
        relay = r.Relay([], "tok")
        await relay.scan(force=True)
        await relay.scan(force=True)
        assert sorted(d.name for d in relay.devices) == ["A", "B"], relay.devices
        relay.KEEP_S = 0
        await relay.scan(force=True)
        assert [d.name for d in relay.devices] == ["B"], relay.devices
        # a speaker that only shows up on the third scan is still found
        answers[:] = [[receiver("B")], [receiver("B")], [receiver("A"), receiver("B")]]
        found = await relay.resolve(["A"])
        assert [n for n, _ in found] == ["A"], found
        assert not answers, answers
    finally:
        r.pyatv.scan = real


async def test_asks_missed_speakers_directly():
    """Network-wide discovery often misses a speaker that answers when asked at its own address."""
    a, b = receiver("A"), receiver("B")
    multicast = [a, b]
    reachable = {a.address: a, b.address: b}  # who answers when asked at an address
    asked = []
    broken = []  # holds an error for the direct question to raise

    async def fake_scan(loop, timeout, hosts=None):
        if hosts is None:
            return list(multicast)
        assert hosts, "an empty list would make pyatv run a second network-wide scan"
        asked.append(hosts)
        if broken:
            raise broken[0]
        return [reachable[h] for h in hosts if h in reachable]

    def age(seconds):
        relay.seen = {i: (d, at - seconds) for i, (d, at) in relay.seen.items()}

    def known():
        return sorted(d.name for d in relay.devices)

    real, r.pyatv.scan = r.pyatv.scan, fake_scan
    try:
        relay = r.Relay([], "tok")
        await relay.scan(force=True)  # first scan: nothing known yet, so nobody to ask
        assert known() == ["A", "B"] and asked == [], (known(), asked)
        await relay.scan(force=True)  # nothing missed
        assert asked == [], asked

        multicast[:] = [b]
        for _ in range(3):  # far longer than KEEP_S without A in the network-wide scan
            age(relay.KEEP_S * 0.6)
            await relay.scan(force=True)
        assert known() == ["A", "B"], known()
        assert asked == [[a.address]] * 3, ("only the missed speaker is asked", asked)

        broken.append(OSError("no route"))  # the direct question failing keeps the other results
        await relay.scan(force=True)
        assert known() == ["A", "B"], known()
        broken.clear()

        del reachable[a.address]  # A really gone: expires, and its address is dropped
        age(relay.KEEP_S + 1)
        asked.clear()
        await relay.scan(force=True)
        assert known() == ["B"] and asked == [] and "a" not in relay.seen, (known(), asked, relay.seen)

        moved = receiver("B", "10.0.0.200")  # a new address replaces the old one
        multicast[:] = [moved]
        await relay.scan(force=True)
        assert [str(d.address) for d in relay.devices] == ["10.0.0.200"], relay.devices
    finally:
        r.pyatv.scan = real


async def test_fewer_scans_while_streaming():
    """The background scan runs often while idle and rarely while a speaker session is open."""
    relay = r.Relay([], "tok")
    relay.RESCANS, relay.REFRESH_S = 0, 0.01
    relay.devices = [receiver("A")]  # something is found, so this is the idle rate
    scans = []

    async def fake_scan(force=False):
        scans.append(force)

    relay.scan = fake_scan
    task = asyncio.create_task(relay.refresher())
    try:
        await asyncio.sleep(0.1)
        assert scans, "idle: scans run"

        relay.slots = {"a": object()}
        relay.scanned_at = time.monotonic()
        scans.clear()
        await asyncio.sleep(0.1)
        assert not scans, ("streaming: no scan soon after the last one", scans)

        relay.scanned_at = time.monotonic() - relay.STREAMING_REFRESH_S
        await asyncio.sleep(0.1)
        assert scans, "streaming: scans still run, only rarely"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_known_speakers_survive_a_restart():
    """After a restart a speaker the network-wide scan misses is asked at its saved address."""
    a, b = receiver("A"), receiver("B")
    reachable = {a.address: a, b.address: b}
    multicast, asked = [b], []

    async def fake_scan(loop, timeout, hosts=None):
        if hosts is None:
            return list(multicast)
        asked.append(hosts)
        return [reachable[h] for h in hosts if h in reachable]

    real, r.pyatv.scan = r.pyatv.scan, fake_scan
    try:
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "known_speakers.json")
            first = r.Relay(["A"], "tok", known_file=path)
            multicast[:] = [a, b]
            await first.scan(force=True)
            assert sorted(r.load_known(path)) == ["a", "b"] and asked == [], (r.load_known(path), asked)

            multicast[:] = [b]  # a restart: A is missed by the scan and nothing has been seen yet
            second = r.Relay(["A"], "tok", known_file=path)
            await second.scan(force=True)
            assert sorted(d.name for d in second.devices) == ["A", "B"], second.devices
            assert asked == [[a.address, b.address]] or asked == [[a.address]], asked

            # With every wanted speaker in the scan, the saved addresses are left alone.
            asked.clear()
            multicast[:] = [a, b]
            third = r.Relay(["A"], "tok", known_file=path)
            await third.scan(force=True)
            assert asked == [], asked

            # A relay with no file never writes one and never asks anyone.
            asked.clear()
            multicast[:] = [b]
            plain = r.Relay(["A"], "tok")
            await plain.scan(force=True)
            assert asked == [] and [d.name for d in plain.devices] == ["B"], (asked, plain.devices)

            # A bad file means no saved addresses, and the relay still works.
            for text in ("", "not json", "[1, 2]", '{"a": 5, "b": {"address": "nope"}, "c": {"address": "10.0.0.9"}}'):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                known = r.load_known(path)
                assert set(known) <= {"c"}, (text, known)
            assert r.load_known(os.path.join(folder, "missing.json")) == {}
            assert r.load_known(None) == {}

            # An unwritable place is logged, not raised.
            blocked = os.path.join(folder, "folder")
            os.mkdir(blocked)
            stuck = r.Relay(["A"], "tok", known_file=blocked)
            multicast[:] = [a, b]
            await stuck.scan(force=True)
            assert [d.name for d in stuck.devices] == ["A", "B"]
    finally:
        r.pyatv.scan = real


class Records(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append((record.levelno, record.getMessage()))


async def test_keeps_searching_until_found():
    """With a wanted speaker missing the relay rescans quickly, says so once, and says when it is back."""
    relay = r.Relay(["Den"], "tok")
    relay.RESCANS, relay.SEARCH_S, relay.REFRESH_S = 0, 0.01, 30
    scans = []
    outcomes = [OSError("network down"), None, None, "found"]

    async def fake_scan(force=False):
        scans.append(force)
        outcome = outcomes.pop(0) if outcomes else "found"
        if isinstance(outcome, Exception):
            raise outcome
        if outcome == "found":
            relay.devices = [receiver("Den", "10.0.0.7")]

    relay.scan = fake_scan
    records = Records()
    logging.getLogger("relay").addHandler(records)
    logging.getLogger("relay").setLevel(logging.INFO)
    task = asyncio.create_task(relay.refresher())
    try:
        await asyncio.sleep(0.5)
        assert len(scans) >= 4 and not outcomes, scans
        assert not task.done(), "a failed scan must not end the search"
        warnings = [m for level, m in records.lines if level == logging.WARNING and "No AirPlay receiver" in m]
        assert len(warnings) == 1 and "Den" in warnings[0], records.lines
        assert any("Found the speakers again" in m for _, m in records.lines), records.lines
        assert relay.missing_since is None
        count = len(scans)
        await asyncio.sleep(0.2)  # found: back to the slow rate
        assert len(scans) == count, (count, len(scans))
    finally:
        logging.getLogger("relay").removeHandler(records)
        logging.getLogger("relay").setLevel(logging.NOTSET)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_wanted_missing():
    relay = r.Relay(["Den", "10.0.0.5"], "tok")
    assert relay._wanted_missing([])
    assert relay._wanted_missing([receiver("Den", "10.0.0.7")])
    assert not relay._wanted_missing([receiver("Den", "10.0.0.7"), receiver("Other", "10.0.0.5")])
    anything = r.Relay([], "tok")  # no --target: any speaker will do
    assert anything._wanted_missing([]) and not anything._wanted_missing([receiver("A")])


def test_quiet_unreachable():
    """Only pyatv's leftover 'host unreachable' error is hidden."""
    passed = []
    loop = types.SimpleNamespace(default_exception_handler=passed.append)
    r.quiet_unreachable(loop, {"exception": OSError(errno.EHOSTUNREACH, "no route")})
    r.quiet_unreachable(loop, {"exception": OSError(errno.EHOSTDOWN, "down")})
    assert passed == [], passed
    others = [{"exception": OSError(errno.ECONNREFUSED, "refused")}, {"exception": ValueError()}, {"message": "x"}]
    for context in others:
        r.quiet_unreachable(loop, context)
    assert passed == others, passed


async def test_delay_is_per_session():
    """Two sessions running at once keep their own delay, through the real _play and the
    same StreamContext.reset that pyatv calls when a stream starts."""
    from pyatv.protocols.raop.protocols import StreamContext

    saved = StreamContext.reset, r.live_pcm.raop.open_source
    r.live_pcm.enable(200)
    go = asyncio.Event()

    class Announcing(FakeAtv):
        async def stream_file(self, reader, volume=None):
            await go.wait()  # both sessions have set their delay before either announces it
            context = StreamContext()
            context.reset()
            self.latency = context.latency

    async def session(delay_ms):
        relay = r.Relay([], "tok")
        atv = Announcing()

        async def connect_fake(conf):
            return atv

        relay._connect = connect_fake
        reader = asyncio.StreamReader()
        reader.delay_ms = delay_ms
        await real_play(relay, reader, "A", dev("A"))
        return atv.latency

    try:
        tasks = [asyncio.create_task(session(d)) for d in (500, 1500, None)]
        await asyncio.sleep(0.05)
        go.set()
        got = await asyncio.gather(*tasks)
        assert got == [22050, 66150, 8820], got  # None keeps enable()'s 200 ms
        outside = StreamContext()
        outside.reset()
        assert outside.latency == 8820, outside.latency
    finally:
        StreamContext.reset, r.live_pcm.raop.open_source = saved


async def test_speakers_of_one_sender_play_the_same_sample_at_the_same_time():
    """Two sessions start at different moments and one of them stalls. Whatever each sends
    for a given play-out time must still be the same audio."""
    from pyatv.protocols.raop.protocols import StreamContext

    feed = r.live_pcm.SharedFeed()
    now = 1_000_000
    for i in range(100):  # one second of sound, each frame different
        feed.add(b"".join((i * 441 + n).to_bytes(4, "little") for n in range(441)), now=now + i * 441)

    async def session(start_ts, packets, stall_after=None):
        context = StreamContext()
        context.start_ts = start_ts
        r.live_pcm.session_context.set(context)
        reader = asyncio.StreamReader()
        reader.shared = feed
        source = await r.live_pcm._open_live_source(reader, 44100, 2, 2)
        heard = {}
        for k in range(packets):
            if k == stall_after:
                await asyncio.sleep(0.05)
            heard[start_ts + k * 352] = await source.readframes(352)
        await source.close()
        return heard

    early, late = await asyncio.gather(session(now + 8000, 40), session(now + 8000 + 352 * 10, 40, stall_after=5))
    both = set(early) & set(late)
    assert len(both) == 30, len(both)
    assert all(early[ts] == late[ts] and any(early[ts]) for ts in both)


async def test_delay_sets_the_buffering():
    for delay_ms, queued, before_start in ((None, 0.15, 0.08), (200, 0.15, 0.08), (100, 0.11, 0.04),
                                           (1000, 0.47, 0.4), (2000, 0.67, 0.6)):
        reader = asyncio.StreamReader()
        reader.delay_ms = delay_ms
        source = await r.live_pcm._open_live_source(reader, 44100, 2, 2)
        assert abs(source._limit - 176400 * queued) < 8, (delay_ms, source._limit)
        assert abs(source._prebuffer - 176400 * before_start) < 8, (delay_ms, source._prebuffer)
        await source.close()


def test_parse_delay():
    for text, want in (("500", 500), ("5", 100), ("999999", 2000), ("-3", 100),
                       (None, None), ("", None), ("abc", None), ("1.5", None)):
        assert r.query_delay(text) == want, (text, r.query_delay(text))
    for message, want in (('{"type": "delay", "ms": 700}', 700), ('{"type": "delay", "ms": 1}', 100),
                          ('{"type": "delay", "ms": 9000}', 2000), ('{"type": "delay", "ms": "700"}', None),
                          ('{"type": "delay", "ms": true}', None), ('{"type": "delay", "ms": NaN}', None),
                          ('{"type": "delay"}', None), ('{"type": "other", "ms": 700}', None),
                          ("[1]", None), ("nonsense", None), ("[" * 100000, None)):
        assert r.frame_delay(message) == want, (message[:40], r.frame_delay(message))


async def test_changing_the_delay_restarts_the_session():
    events.clear()
    relay = r.Relay([], "tok")
    relay.devices = [dev("A")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.TAKEOVER_S = 0
    async with serve(relay.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}/?token=tok&target=A"
        phone = await connect(url + "&delay=500")
        await phone.send(loud()); await asyncio.sleep(0.05)
        first = relay.slots["a"]
        assert first.reader.delay_ms == 500, first.reader.delay_ms
        # unchanged or unreadable values leave the session alone
        for message in ('{"type": "delay", "ms": 500}', "nonsense", '{"type": "delay", "ms": "x"}'):
            await phone.send(message)
        await asyncio.sleep(0.1)
        assert relay.slots["a"] is first and events == [("start", "A")], events
        await phone.send('{"type": "delay", "ms": 900}'); await asyncio.sleep(0.1)
        second = relay.slots["a"]
        assert second is not first and second.owner is first.owner and second.reader.delay_ms == 900
        assert events == [("start", "A"), ("stop", "A"), ("start", "A")], events
        # a client that lost the speaker and is still playing must not get it from the restart
        laptop = await connect(url)
        await laptop.send(loud()); await asyncio.sleep(0.05)
        owner = relay.slots["a"].owner
        assert owner is not first.owner and relay.slots["a"].reader.delay_ms is None
        await laptop.send('{"type": "delay", "ms": 300}')
        for _ in range(3):
            await phone.send(loud()); await asyncio.sleep(0.05)
        assert relay.slots["a"].owner is owner and relay.slots["a"].reader.delay_ms == 300
        # the one without the speaker only stores its new value
        before = relay.slots["a"]
        await phone.send('{"type": "delay", "ms": 400}'); await asyncio.sleep(0.05)
        assert relay.slots["a"] is before and first.owner.delay_ms == 400
        await phone.close(); await laptop.close(); await asyncio.sleep(0.2)


async def test_takeover_needs_sustained_sound():
    """A short sound must not cut off another client's music, and the client that loses a
    speaker must not take it straight back."""
    events.clear()
    relay = r.Relay([], "tok")
    relay.devices = [dev("A"), dev("B")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.IDLE_S = 1.0
    relay.RECLAIM_GAP_S = 0.3
    relay.TAKEOVER_S = 0.8
    async with serve(relay.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}/?token=tok&target=A"
        phone = await connect(url)
        laptop = await connect(url + "&target=B")

        async def play(seconds, *clients):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                for ws in clients:
                    await ws.send(loud())
                await asyncio.sleep(0.05)

        def owner():
            return relay.slots["a"].owner

        await play(0.2, phone)
        phone_client = owner()
        await play(0.3, phone, laptop)  # a ding: too short for A, but the free B is the laptop's at once
        assert owner() is phone_client and relay.slots["b"].owner is not phone_client, relay.slots
        got = await notices(laptop)
        assert got == [{"type": "speakers", "taken": ["A"], "unreachable": []}], got
        await play(0.6, phone)
        await play(0.4, phone, laptop)  # a second ding does not add to the first
        assert owner() is phone_client
        await play(0.6, phone)
        await play(1.3, phone, laptop)  # music: A moves to the laptop
        laptop_client = owner()
        assert laptop_client is not phone_client
        await play(1.2, phone, laptop)  # the phone never stopped, so it waits
        assert owner() is laptop_client
        await play(0.6, laptop)         # the phone pauses, then plays again
        await play(0.4, laptop, phone)
        assert owner() is laptop_client, "it needs the same sustained sound"
        await play(0.8, laptop, phone)
        assert owner() is phone_client
        # the laptop kept playing all along, so now it waits until the phone goes quiet
        await play(1.0, laptop, phone)
        assert owner() is phone_client
        await play(1.4, laptop)
        assert owner() is laptop_client
        await phone.close(); await laptop.close(); await asyncio.sleep(0.2)


def speaker(name, address, port, info):
    service = types.SimpleNamespace(port=port, pairing=PairingRequirement.NotNeeded)
    return types.SimpleNamespace(name=name, identifier="id-" + name, all_identifiers=["id-" + name, "alt-" + name],
                                 address=address, device_info=DeviceInfo(info), get_service=lambda protocol: service)


async def test_watching_a_real_connection():
    """Checked against pyatv's own connection class over a real socket: a close from the
    far end is noticed, and our own close is not mistaken for it."""
    accepted = []

    async def serve_one(reader, writer):
        accepted.append(writer)

    server = await asyncio.start_server(serve_one, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    raop = r.live_pcm.raop
    saved = raop.http_connect
    try:
        r.live_pcm.watch_connections()
        patched = raop.http_connect
        r.live_pcm.watch_connections()
        assert raop.http_connect is patched, "patching twice must not stack"

        for far_end_closes in (True, False):
            accepted.clear()
            watch = r.live_pcm.SessionWatch("A")
            r.live_pcm.session_watch.set(watch)
            connection = await raop.http_connect("127.0.0.1", port)
            await asyncio.sleep(0.1)
            assert not watch.lost
            if far_end_closes:
                accepted[0].close()
            else:
                connection.close()
            await asyncio.sleep(0.2)
            assert watch.lost == far_end_closes, (far_end_closes, watch.lost, watch.error)
            assert watch.closed_by_speaker == far_end_closes, watch.error
            if far_end_closes:  # pyatv says goodbye to a dead connection; that must only raise
                try:
                    await connection.send_and_receive("POST", "/feedback")
                except Exception:
                    pass
                else:
                    raise AssertionError("sending on a lost connection should fail")
                connection.close()
            else:
                accepted[0].close()
    finally:
        r.live_pcm.session_watch.set(None)
        raop.http_connect = saved
        server.close()

    network = r.live_pcm.SessionWatch()
    network.lost, network.error = True, OSError("network is unreachable")
    assert not network.closed_by_speaker


async def test_source_ends_when_the_connection_is_lost():
    reader = asyncio.StreamReader()
    reader.watch = r.live_pcm.SessionWatch("A")
    source = await r.live_pcm._open_live_source(reader, 44100, 2, 2)
    reader.feed_data(loud())
    assert await source.readframes(352)  # silence or sound, but the session goes on
    reader.watch.lost = True
    assert await source.readframes(352) == r.live_pcm.AudioSource.NO_FRAMES
    await source.close()


async def play(ws, seconds):
    for _ in range(round(seconds / 0.05)):
        await ws.send(loud()); await asyncio.sleep(0.05)


async def lose_session(relay, error=None):
    """The speaker's end of the connection goes away under a running session."""
    slot = relay.slots["a"]
    slot.reader.watch.accepted = True
    slot.reader.watch.lost, slot.reader.watch.error = True, error
    slot.reader.feed_eof()  # what live_pcm's NO_FRAMES does to the real session
    await slot.task


async def test_speaker_taken_from_outside():
    """Something outside the relay takes a speaker, which closes our session. Music that
    keeps playing must not grab it back; pausing and playing again, or a new cast, does.
    A network failure, or a speaker that has gone, is still retried."""
    answering = [True]

    async def fake_scan(loop, timeout, hosts=None):
        assert hosts == ["1.1.1.1"], hosts
        return [receiver("A")] if answering[0] else []

    relay = r.Relay([], "tok")
    relay.devices = [dev("A")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.IDLE_S = 0.6
    relay.RECLAIM_GAP_S = 0.2
    relay.TAKEOVER_S = 0.3
    relay.RETRY_S = 0.4
    saved = r.pyatv.scan
    r.pyatv.scan = fake_scan
    events.clear()
    janitor = asyncio.create_task(relay.janitor())
    try:
        async with serve(relay.handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            url = f"ws://127.0.0.1:{port}/?token=tok&target=A"
            phone = await connect(url)
            await play(phone, 0.2)
            await lose_session(relay)
            await play(phone, 1.5)
            await phone.send(quiet()); await asyncio.sleep(0.3)  # shorter than IDLE_S
            await play(phone, 0.8)
            assert not relay.slots and events.count(("start", "A")) == 1, events
            got = await notices(phone)
            assert got == [{"type": "speakers", "taken": ["A"], "unreachable": [],
                            "outside": ["A"]}], got
            await asyncio.sleep(0.9)  # a real pause
            await play(phone, 0.1)
            assert not relay.slots, "a short sound after a pause must not grab it either"
            await play(phone, 0.6)
            assert "a" in relay.slots and relay.dropped == {}, (relay.slots, relay.dropped)
            got = await notices(phone)
            assert got[-1] == {"type": "speakers", "taken": [], "unreachable": []}, got

            # a new cast takes it back too, with nothing left over from the old one
            await lose_session(relay)
            await play(phone, 0.2)
            assert relay.dropped
            await phone.close(); await asyncio.sleep(0.2)
            assert relay.dropped == {}, relay.dropped
            phone = await connect(url)
            await play(phone, 0.2)
            assert "a" in relay.slots, relay.slots

            # the network dropping out is retried while the music plays on
            await lose_session(relay, OSError("network is unreachable"))
            await play(phone, 1.2)
            assert "a" in relay.slots and relay.dropped == {}, (relay.slots, relay.dropped)

            # so is a speaker that closed the session and then stopped answering
            answering[0] = False
            await notices(phone)
            await lose_session(relay)
            await play(phone, 1.2)
            assert "a" in relay.slots and relay.dropped == {}, (relay.slots, relay.dropped)
            await phone.close(); await asyncio.sleep(0.2)
    finally:
        janitor.cancel()
        r.pyatv.scan = saved


async def get_devices(port, token="tok"):
    def fetch():
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/devices?token={token}", timeout=5) as response:
            return json.loads(response.read())
    return await asyncio.to_thread(fetch)


async def test_devices_fields():
    relay = r.Relay(["ALT-Kitchen", "10.0.0.3", "not there"], "tok")
    relay.devices = [speaker("Den", "10.0.0.1", 7000, {DeviceInfo.MODEL: DeviceModel.HomePodMini,
                                                       DeviceInfo.RAW_MODEL: "AudioAccessory5,1"}),
                     speaker("Kitchen", "10.0.0.2", 7001, {DeviceInfo.RAW_MODEL: "SomeBox1,1"}),
                     speaker("Office", "10.0.0.3", 5000, {})]
    relay.scanned_at = time.monotonic() + 1e9
    relay.IDLE_S = 0.5
    async with serve(relay.handler, "127.0.0.1", 0, process_request=relay.process_request) as server:
        port = server.sockets[0].getsockname()[1]
        got = await get_devices(port)
        assert got[0] == {"name": "Den", "address": "10.0.0.1", "id": "id-Den", "model": "AudioAccessory5,1",
                          "pairing": "none", "model_name": "HomePod Mini", "port": 7000,
                          "default": False, "in_use": False}, got[0]
        assert [(d["model"], d["model_name"], d["port"], d["default"]) for d in got[1:]] == [
            ("SomeBox1,1", "", 7001, True), ("", "", 5000, True)], got
        phone = await connect(f"ws://127.0.0.1:{port}/?token=tok&target=Den")
        await phone.send(loud()); await asyncio.sleep(0.05)
        assert [d["in_use"] for d in await get_devices(port)] == [True, False, False]
        await asyncio.sleep(0.7)  # paused: the session is held, but nobody is playing
        assert "id-Den" in relay.slots
        assert not any(d["in_use"] for d in await get_devices(port))
        await phone.close(); await asyncio.sleep(0.2)


def adapter(name, *ips, description=None, friendly=None):
    return types.SimpleNamespace(name=name, nice_name=description or name,
                                 ips=[types.SimpleNamespace(ip=ip, nice_name=friendly or name) for ip in ips])


def test_lan_addresses():
    skipped = ["docker0", "br-1a2b3c", "veth99", "flannel.1", "cni0", "tun0", "utun3", "tailscale0",
               "CloudflareWARP", "warp0", "wg0", "ztabc123", "virbr0", "tap0", "ppp0", "cali1234",
               "kube-ipvs0", "podman0", "cilium_host"]
    adapters = [adapter(name, "172.18.0.1") for name in skipped]
    adapters += [
        adapter("lo", "127.0.0.1"),
        adapter("eth0", ("fd00::1", 0, 0), "192.168.1.50", "169.254.3.4", "203.0.113.7", "100.100.1.1"),
        adapter("br0", "10.1.2.3"),
        adapter("wlan0", "172.20.0.9", "192.168.1.50"),
        # Windows: the name is an id, the others are descriptions.
        adapter("{A}", "10.9.0.1", description="Wintun Userspace Tunnel", friendly="Work"),
        adapter("{B}", "172.16.0.2", description="Cloudflare WARP Interface Tunnel", friendly="CloudflareWARP"),
        adapter("{C}", "172.30.0.1", description="Hyper-V Virtual Ethernet Adapter", friendly="vEthernet (WSL)"),
        adapter("{D}", "10.64.0.1", description="Some Adapter", friendly="Tailscale"),
        adapter("{E}", "192.168.0.20", description="Intel(R) Wi-Fi 6E AX211 160MHz", friendly="Wi-Fi"),
    ]
    got = r.lan_addresses(adapters)
    assert got == ["192.168.1.50", "10.1.2.3", "172.20.0.9", "192.168.0.20"], got


class FakeZeroconf:
    made = []

    def __init__(self, interfaces, ip_version):
        self.interfaces, self.info, self.closed = interfaces, None, False
        FakeZeroconf.made.append(self)

    async def async_register_service(self, info, allow_name_change=False):
        self.info = info

        async def announced():
            pass

        return announced()

    async def async_close(self):
        self.closed = True


class NoZeroconf(FakeZeroconf):
    async def async_register_service(self, info, allow_name_change=False):
        raise OSError("mDNS is not available")


async def test_advertise():
    real = zeroconf.asyncio.AsyncZeroconf, r.lan_addresses
    zeroconf.asyncio.AsyncZeroconf = FakeZeroconf
    r.lan_addresses = lambda: ["192.168.1.50", "10.1.2.3"]
    try:
        for host, named, want in (("0.0.0.0", None, ["192.168.1.50", "10.1.2.3"]),
                                  ("10.1.2.3", None, ["10.1.2.3"]),
                                  ("0.0.0.0", ["10.7.7.7"], ["10.7.7.7"])):
            FakeZeroconf.made.clear()
            task = asyncio.create_task(r.advertise(8765, host, named, "Test  relay\x07 one"))
            await asyncio.sleep(0.05)
            zc, = FakeZeroconf.made
            info = zc.info
            assert zc.interfaces == want and info.parsed_addresses() == want, (zc.interfaces, want)
            assert (info.type, info.name, info.port) == (
                "_soundripple._tcp.local.", "SoundRipple relay._soundripple._tcp.local.", 8765), info
            # the display name and the protocol number, nothing else: no token, no addresses
            assert info.properties == {b"name": b"Test relay one", b"protocol": b"1"}, info.properties
            assert re.fullmatch(r"soundripple-[0-9a-f]{8}\.local\.", info.server), info.server
            assert not zc.closed
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert zc.closed
        FakeZeroconf.made.clear()
        await asyncio.wait_for(r.advertise(8765, "127.0.0.1"), 1)  # only this machine: nothing to announce
        assert not FakeZeroconf.made
        zeroconf.asyncio.AsyncZeroconf = NoZeroconf
        await asyncio.wait_for(r.advertise(8765, "0.0.0.0"), 1)  # returns, does not raise
        assert FakeZeroconf.made[-1].closed
    finally:
        zeroconf.asyncio.AsyncZeroconf, r.lan_addresses = real


async def test_failed_advertisement_leaves_the_relay_running():
    """Through main(). The credentials path does not exist, so no real file is read."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    tried = []

    def broken(**kwargs):
        tried.append(kwargs["interfaces"])
        raise OSError("mDNS is not available")

    async def nothing(loop, timeout, hosts=None):
        return []

    saved = zeroconf.asyncio.AsyncZeroconf, r.pyatv.scan, sys.argv, r.live_pcm.raop.open_source
    reset = StreamContext.reset
    zeroconf.asyncio.AsyncZeroconf, r.pyatv.scan = broken, nothing
    try:
        for extra, expected in (([], [["10.0.0.5"]]), (["--advertise"], [["10.0.0.5"]]), (["--no-advertise"], [])):
            tried.clear()
            sys.argv = ["relay.py", "--token", "tok-0123456789abc", "--host", "127.0.0.1", "--port", str(port),
                        "--credentials", os.path.join(tempfile.gettempdir(), "soundripple-test-no-such-file"),
                        "--lan-address", "10.0.0.5"] + extra
            task = asyncio.create_task(r.main())
            await asyncio.sleep(0.5)
            assert not task.done() and await get_devices(port, "tok-0123456789abc") == []
            assert tried == expected, ("advertising is on unless turned off", tried)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
        zeroconf.asyncio.AsyncZeroconf, r.pyatv.scan, sys.argv, r.live_pcm.raop.open_source = saved
        StreamContext.reset = reset


class Terminal(io.StringIO):
    def isatty(self):
        return True


def test_find_token():
    """Uses a temporary relay.env with made-up tokens only."""
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "relay.env")
        assert r.find_token(None, {}, path) is None
        with open(path, "w", encoding="utf-8-sig") as f:  # Notepad may add this mark
            f.write('SOUNDRIPPLE_TOKEN="fake-file"\n')
        assert r.find_token(None, {}, path) == "fake-file"
        assert r.find_token(None, {"SOUNDRIPPLE_TOKEN": "fake-environ"}, path) == "fake-environ"
        assert r.find_token("fake-given", {"SOUNDRIPPLE_TOKEN": "fake-environ"}, path) == "fake-given"
        with open(path, "w", encoding="utf-8") as f:
            f.write("# SOUNDRIPPLE_TOKEN=old\nOTHER=1\nSOUNDRIPPLE_TOKEN=\n")
        assert r.find_token(None, {}, path) is None


def refusal(*args):
    try:
        r.show_setup(*args)
    except SystemExit as ex:
        return str(ex)
    raise AssertionError("did not stop")


def test_find_routes():
    def run(prefs, account):
        def fake(*command):
            return {"tailscale": prefs, "warp-cli": account}[command[0]]
        return fake

    hosted = '{"ControlURL": "https://controlplane.tailscale.com"}'
    team = "Account type: Team\nOrganization: made-up\n"
    adapters = [
        adapter("{1}", "100.96.0.9", description="Cloudflare WARP Interface Tunnel", friendly="CloudflareWARP"),
        adapter("{2}", "100.101.102.103", description="Tailscale Tunnel", friendly="Tailscale"),
        adapter("{3}", "10.0.0.12", description="Intel Wi-Fi 6", friendly="Wi-Fi"),
        adapter("{4}", "192.168.137.1", description="Microsoft Wi-Fi Direct Virtual Adapter #2"),
        adapter("{5}", "172.20.0.1", description="Hyper-V Virtual Ethernet Adapter",
                friendly="vEthernet (WSL (Hyper-V firewall))"),
        adapter("docker0", "172.17.0.1"), adapter("br-12ab", "172.18.0.1"),
        adapter("wg0", "10.200.0.2"), adapter("zt5u4abc", "10.147.0.3"), adapter("tun0", "10.8.0.4"),
        adapter("tailscale1", "169.254.1.1"),  # not connected
    ]
    got = r.find_routes(adapters, run(hosted, team))
    assert got == [(r.HOME_LABEL, "10.0.0.12"),
                   ("This computer's own hotspot or Wi-Fi Direct", "192.168.137.1"),
                   ("Tailscale", "100.101.102.103"), ("Cloudflare WARP (Zero Trust)", "100.96.0.9"),
                   ("WireGuard", "10.200.0.2"), ("ZeroTier", "10.147.0.3"), ("Another VPN", "10.8.0.4")], got
    # A client signed in to no team, or no warp-cli at all, gives no WARP line.
    for account in ("Account type: Free\n", "Account type: Unlimited\n", ""):
        got = r.find_routes(adapters, run(hosted, account))
        assert "100.96.0.9" not in [a for _, a in got] and len(got) == 6, got
    own = r.find_routes(adapters, run('{"ControlURL": "https://head.example.net"}', team))
    assert ("Headscale or another control server of your own", "100.101.102.103") in own, own
    assert "head.example.net" not in str(own)
    unknown = r.find_routes(adapters, run("", team))
    assert ("Tailscale or Headscale", "100.101.102.103") in unknown, unknown
    assert r.cli_output("soundripple-no-such-tool") == ""
    # A file planted in the current folder is not run, only one in an absolute PATH folder.
    name = "soundripple-planted"
    was_here, was_path = os.getcwd(), os.environ.get("PATH", "")
    with tempfile.TemporaryDirectory() as folder:
        planted = os.path.join(folder, name + (".exe" if os.name == "nt" else ""))
        open(planted, "w").close()
        os.chmod(planted, 0o755)
        try:
            os.chdir(folder)
            os.environ["PATH"] = os.pathsep.join(["", "."])
            assert r.find_tool(name) is None
            os.environ["PATH"] = folder
            assert r.find_tool(name) == planted
        finally:
            os.chdir(was_here)
            os.environ["PATH"] = was_path


def test_show_setup():
    out = Terminal()
    r.show_setup("fake&a b+c", [("Home", "10.0.0.5"), ("Tailscale", "100.64.0.7")], 9000, out)
    lines = out.getvalue().splitlines()
    assert lines[0].startswith("Warning:") and lines[-2:] == [
        "ws://10.0.0.5:9000/?token=fake%26a%20b%2Bc", "ws://100.64.0.7:9000/?token=fake%26a%20b%2Bc"], lines
    assert "  2. 100.64.0.7  Tailscale" in lines and lines[-3] == "", lines
    assert parse_qs(urlsplit(lines[-1]).query)["token"] == ["fake&a b+c"], "the relay must read it back"
    link = [line for line in lines if line.startswith("soundripple://")]
    assert len(link) == 1 and lines.index(link[0]) < lines.index("ws://10.0.0.5:9000/?token=fake%26a%20b%2Bc")
    setup = parse_qs(urlsplit(link[0]).query)
    assert setup == {"v": ["1"], "token": ["fake&a b+c"], "tls": ["0"],
                     "host": ["10.0.0.5:9000", "100.64.0.7:9000"]}, setup
    assert "tls=1" in r.setup_link("t" * 16, [("Home", "10.0.0.5")], 8765, secure=True)
    one = [("Home", "10.0.0.5")]
    log_file = io.StringIO()  # a service log, a pipe or a file is not a terminal
    assert "fake-token" not in refusal("fake-token", one, 9000, log_file) and not log_file.getvalue()
    assert "relay.env" in refusal(None, one, 9000, Terminal())
    assert "--lan-address" in refusal("fake-token", [], 9000, Terminal())


async def test_show_setup_command():
    """--show-setup prints and exits without scanning, serving or logging the token."""
    async def must_not_scan(*args, **kwargs):
        raise AssertionError("scanned")

    logged = io.StringIO()
    handler = logging.StreamHandler(logged)
    logging.getLogger().addHandler(handler)
    saved = r.pyatv.scan, sys.argv
    r.pyatv.scan = must_not_scan
    sys.argv = ["relay.py", "--show-setup", "--token", "fake-token-1234567", "--lan-address", "10.0.0.5"]
    out = Terminal()
    try:
        with contextlib.redirect_stdout(out):
            await asyncio.wait_for(r.main(), 2)
    finally:
        r.pyatv.scan, sys.argv = saved
        logging.getLogger().removeHandler(handler)
    assert out.getvalue().splitlines()[-1] == "ws://10.0.0.5:8765/?token=fake-token-1234567", out.getvalue()
    assert "fake-token" not in logged.getvalue()


def test_token_length():
    assert r.token_problem("a" * 15) and not r.token_problem("a" * 16)
    assert "zq9wvx" not in r.token_problem("zq9wvx"), "the message must not repeat the token"


async def test_short_token_is_refused():
    async def must_not_scan(*args, **kwargs):
        raise AssertionError("scanned")

    saved = r.pyatv.scan, sys.argv
    r.pyatv.scan = must_not_scan
    try:
        for flags in (["--token", "zq9wvx"], ["--show-setup", "--token", "zq9wvx"]):
            sys.argv = ["relay.py"] + flags
            try:
                await r.main()  # not wrapped in a task: SystemExit must reach this test
            except SystemExit as ex:
                assert "at least 16" in str(ex) and "zq9wvx" not in str(ex), ex
            else:
                raise AssertionError("a short token was accepted")
    finally:
        r.pyatv.scan, sys.argv = saved


def test_bad_token_counter():
    now = [0.0]
    counter = r.BadTokens(clock=lambda: now[0])
    for _ in range(r.BadTokens.LIMIT - 1):
        counter.miss("1.2.3.4")
        now[0] += 1
    assert not counter.refused("1.2.3.4")
    counter.miss("1.2.3.4")
    assert counter.refused("1.2.3.4") and not counter.refused("5.6.7.8")
    now[0] += r.BadTokens.COOLDOWN_S - 1
    assert counter.refused("1.2.3.4")
    counter.miss("1.2.3.4")  # more wrong tokens while refused do not push the end out
    now[0] += 2
    assert not counter.refused("1.2.3.4") and "1.2.3.4" not in counter.misses
    # Misses spread over more than the window never add up.
    for _ in range(3 * r.BadTokens.LIMIT):
        counter.miss("9.9.9.9")
        now[0] += r.BadTokens.WINDOW_S / 3
    assert not counter.refused("9.9.9.9")
    # Memory stays bounded.
    for i in range(3 * r.BadTokens.MAX_ADDRESSES):
        counter.miss(f"10.{i // 250}.{i % 250}.1")
    assert len(counter.misses) <= r.BadTokens.MAX_ADDRESSES


def test_source_address():
    assert r.source_address(("203.0.113.5", 1234), {}) == "203.0.113.5"
    # A header is believed only with --trust-proxy, and then only from a proxy on this machine.
    assert r.source_address(("203.0.113.5", 1234), {"CF-Connecting-IP": "198.51.100.1"}, True) == "203.0.113.5"
    assert r.source_address(("127.0.0.1", 1), {"CF-Connecting-IP": "198.51.100.1"}) == "127.0.0.1"
    assert r.source_address(("127.0.0.1", 1), {"CF-Connecting-IP": "198.51.100.1"}, True) == "198.51.100.1"
    assert r.source_address(("::1", 1, 0, 0), {"X-Forwarded-For": "198.51.100.2, 10.0.0.1"}, True) == "198.51.100.2"
    assert r.source_address(("127.0.0.1", 1), {"X-Forwarded-For": "not an address"}, True) == "127.0.0.1"
    assert r.source_address(("2001:db8:1:2:aaaa::1", 1, 0, 0), {}) == "2001:db8:1:2::/64"
    assert r.source_address(None, {}) == "unknown"


def http_status(port, token, scheme="http", context=None, headers=None):
    def fetch():
        request = urllib.request.Request(f"{scheme}://127.0.0.1:{port}/devices?token={token}",
                                         headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=5, context=context) as response:
                return response.status
        except urllib.error.HTTPError as ex:
            return ex.code
    return asyncio.to_thread(fetch)


async def test_wrong_tokens_are_limited():
    relay = r.Relay([], "right-token-123456")
    relay.devices = [speaker("Den", "10.0.0.1", 7000, {})]
    relay.scanned_at = time.monotonic() + 1e9
    logged = io.StringIO()
    handler = logging.StreamHandler(logged)
    logging.getLogger().addHandler(handler)
    try:
        async with serve(relay.handler, "127.0.0.1", 0, process_request=relay.process_request) as server:
            port = server.sockets[0].getsockname()[1]
            # A token that is not plain ASCII is wrong, not an error.
            assert await http_status(port, "%C3%A9") == 401
            for i in range(r.BadTokens.LIMIT - 3):
                assert await http_status(port, f"guess{i}") == 401
            async with connect(f"ws://127.0.0.1:{port}/?token=wsguess") as ws:
                await ws.wait_closed()
                assert ws.close_code == 4401, ws.close_code
            # Nine wrong so far: the right token still works.
            assert await http_status(port, "right-token-123456") == 200
            assert await http_status(port, "guess-last") == 401  # the tenth wrong one
            # From here on the address is refused, even with the right token.
            assert await http_status(port, "right-token-123456") == 429
            try:
                async with connect(f"ws://127.0.0.1:{port}/?token=right-token-123456"):
                    raise AssertionError("a refused address got a WebSocket")
            except InvalidStatus as ex:
                assert ex.response.status_code == 429, ex.response.status_code
            # Proxy headers are not believed unless --trust-proxy is given: still the same source.
            assert await http_status(port, "right-token-123456", headers={"CF-Connecting-IP": "198.51.100.7"}) == 429
            # With it, another source behind a proxy on this machine is not affected.
            relay.trust_proxy = True
            assert await http_status(port, "right-token-123456", headers={"CF-Connecting-IP": "198.51.100.7"}) == 200
    finally:
        logging.getLogger().removeHandler(handler)
    text = logged.getvalue()
    assert text.count("Refusing 127.0.0.1") == 1, text
    for secret in ("right-token-123456", "guess0", "guess-last", "wsguess"):
        assert secret not in text, "a token reached the log"


async def test_responses_never_hold_the_token():
    relay = r.Relay([], "right-token-123456")
    relay.devices = [speaker("Den", "10.0.0.1", 7000, {})]
    relay.scanned_at = time.monotonic() + 1e9
    async with serve(relay.handler, "127.0.0.1", 0, process_request=relay.process_request) as server:
        port = server.sockets[0].getsockname()[1]

        def bad():
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/devices?token=guess-body", timeout=5)
            except urllib.error.HTTPError as ex:
                return ex.read().decode() + str(ex.headers)
        body = await asyncio.to_thread(bad)
        assert "guess-body" not in body and "right-token" not in body, body
        async with connect(f"ws://127.0.0.1:{port}/?token=guess-ws") as ws:
            await ws.wait_closed()
            assert "guess-ws" not in (ws.close_reason or ""), ws.close_reason


async def test_two_devices_share_one_relay():
    """Two devices on one relay: a speaker has one player at a time and the loser is told,
    other speakers are free for anyone, and the speaker list serves both."""
    events.clear()
    relay = r.Relay([], "tok")
    relay.devices = [speaker("A", "10.0.0.1", 7000, {}), speaker("B", "10.0.0.2", 7001, {})]
    for d in relay.devices:
        d.identifier = d.name.lower()
    relay.scanned_at = time.monotonic() + 1e9
    relay.IDLE_S, relay.RECLAIM_GAP_S, relay.TAKEOVER_S = 1.0, 0.3, 0.8
    async with serve(relay.handler, "127.0.0.1", 0, process_request=relay.process_request) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}/?token=tok"
        phone = await connect(url + "&target=A")
        laptop = await connect(url + "&target=A&target=B")

        async def play(seconds, *clients):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                for ws in clients:
                    await ws.send(loud())
                await asyncio.sleep(0.05)

        await play(0.2, phone)
        phone_client = relay.slots["a"].owner
        # The laptop starts playing on both: A is taken, so it gets B only, and is told so.
        await play(0.3, laptop)
        assert relay.slots["a"].owner is phone_client and relay.slots["b"].owner is not phone_client
        assert await notices(laptop) == [{"type": "speakers", "taken": ["A"], "unreachable": []}]
        assert await notices(phone) == []
        # Both can read the speaker list while playing, and see what is in use.
        assert {d["name"]: d["in_use"] for d in await get_devices(port)} == {"A": True, "B": True}
        # Sustained sound from the laptop moves A over, and the phone is told.
        await play(1.3, phone, laptop)
        assert relay.slots["a"].owner is not phone_client
        assert await notices(phone) == [{"type": "speakers", "taken": ["A"], "unreachable": []}]
        assert await notices(laptop) == [{"type": "speakers", "taken": [], "unreachable": []}]
        # Every speaker used by at most one device: never two slots for one speaker.
        assert len({id(s) for s in relay.slots.values()}) == len(relay.slots)
        await phone.close(); await laptop.close(); await asyncio.sleep(0.3)
        assert not relay.slots, relay.slots


async def test_hello():
    """GET /hello needs no token, says only what this is, and does not count as a wrong token."""
    relay = r.Relay([], "right-token-123456", name="Test relay")
    assert r.Relay([], "t").name == "SoundRipple relay", "a fixed name unless one is given"
    assert socket.gethostname().lower() not in json.dumps(dict(r.HELLO, name=r.Relay([], "t").name)).lower()
    async with serve(relay.handler, "127.0.0.1", 0, process_request=relay.process_request) as server:
        port = server.sockets[0].getsockname()[1]

        def get(path):
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as response:
                return response.status, response.headers["Content-Type"], response.read().decode()
        for _ in range(r.BadTokens.LIMIT + 5):  # more than the wrong-token limit allows
            status, kind, body = await asyncio.to_thread(get, "/hello")
            assert status == 200 and kind == "application/json", (status, kind)
        assert json.loads(body) == dict(r.HELLO, name="Test relay"), body
        assert r.PROTOCOL_VERSION == 1 and "token" not in body
        assert not relay.bad_tokens.misses, relay.bad_tokens.misses
        assert not relay.bad_tokens.refused("127.0.0.1")
        # A relay without /hello (the one before this change) answered 426 to a plain GET.
        old = r.Relay([], "tok")
        async with serve(old.handler, "127.0.0.1", 0) as other:
            def plain():
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{other.sockets[0].getsockname()[1]}/hello", timeout=5)
                except urllib.error.HTTPError as ex:
                    return ex.code
            assert await asyncio.to_thread(plain) == 426


async def test_hello_proof():
    """/hello?nonce= proves the relay knows the token, for the host:port the client dialed, and only
    to a token worth proving, and only so often."""
    token = "a-long-enough-token-of-24+chars"
    relay = r.Relay([], token, name="Test relay", allowed_hosts=["gate-1.example"],
                    own_hosts=lambda: {"10.1.2.3"})
    async with serve(relay.handler, "127.0.0.1", 0, process_request=relay.process_request) as server:
        port = server.sockets[0].getsockname()[1]
        dialed = f"127.0.0.1:{port}"

        def get(path, host=None):
            request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Host": host} if host else {})
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.loads(response.read().decode()), response.read()

        nonce = "a1b2c3d4e5f6a7b8"
        hello, _ = await asyncio.to_thread(get, f"/hello?nonce={nonce}")
        want = hmac.new(token.encode(), f"{nonce}|{dialed}".encode(), "sha256").hexdigest()
        assert hello["proof"] == want and r.hello_proof(token, nonce, dialed) == want
        assert token not in json.dumps(hello)
        assert {k: v for k, v in hello.items() if k not in ("proof", "name")} == r.HELLO
        other, _ = await asyncio.to_thread(get, "/hello?nonce=" + "b" * 16)
        assert other["proof"] != want, "a new nonce gives a new proof"
        # The proof belongs to the address asked for: one fetched under another Host does not fit.
        # Hosts of this relay get a proof, bound to what was asked; others get none.
        for allowed in ("10.1.2.3:8765", "10.1.2.3", "Gate-1.example:8765", "LOCALHOST:1", "[::1]:8765", "soundripple"):
            hello, _ = await asyncio.to_thread(get, f"/hello?nonce={nonce}", allowed)
            assert hello["proof"] == r.hello_proof(token, nonce, allowed) != want, allowed
        for refused in ("10.9.9.9:8765", "evil.example", "10.1.2.30:8765", "gate-1.example.evil.net",
                        "soundripple.evil.net"):
            hello, _ = await asyncio.to_thread(get, f"/hello?nonce={nonce}", refused)
            assert "proof" not in hello, refused
        for bad in ("short", "x" * 65, "a%20b" * 8, "a%2Fb" * 8, ""):
            hello, _ = await asyncio.to_thread(get, f"/hello?nonce={bad}")
            assert "proof" not in hello, bad
        # Asking too often gets no proof (and the plain hello still answers).
        relay.proof_limit = r.ProofLimit()
        got = [("proof" in (await asyncio.to_thread(get, f"/hello?nonce={nonce}"))[0]) for _ in range(r.ProofLimit.LIMIT + 3)]
        assert got == [True] * r.ProofLimit.LIMIT + [False] * 3, got
        assert (await asyncio.to_thread(get, "/hello"))[0] == dict(r.HELLO, name="Test relay")
    # A user-chosen token under 24 characters could be guessed offline from a proof: none is given.
    weak = r.Relay([], "x" * 23)
    async with serve(weak.handler, "127.0.0.1", 0, process_request=weak.process_request) as server:
        port = server.sockets[0].getsockname()[1]
        hello, _ = await asyncio.to_thread(get, f"/hello?nonce={nonce}")
        assert "proof" not in hello and {k: v for k, v in hello.items() if k != "name"} == r.HELLO
    assert r.PROOF_MIN_TOKEN == 24 and r.MIN_TOKEN_LENGTH < r.PROOF_MIN_TOKEN


def test_host_allowlist_defaults():
    """By default only "soundripple", the machine's own addresses and what the operator named count.
    The host name and the display name are not added; loopback counts only from this machine."""
    host = socket.gethostname()
    relay = r.Relay([], "a-long-enough-token-of-24+chars", name="Display", own_hosts=lambda: {"10.1.2.3", "127.0.0.1"})
    assert relay.allowed_hosts == {"soundripple"}, relay.allowed_hosts
    assert relay._host_allowed("soundripple:8765") and relay._host_allowed("10.1.2.3:8765")
    for refused in ("display", "Display:8765", host, f"{host}:8765", "10.9.9.9", "evil.example"):
        for loopback in (False, True):
            assert not relay._host_allowed(refused, loopback), refused
    named = r.Relay([], "t", name="Display", allowed_hosts=["Gate-1.example", "10.5.5.5"], own_hosts=lambda: set())
    assert named._host_allowed("gate-1.example:1") and named._host_allowed("10.5.5.5") and not named._host_allowed("display")


def test_loopback_host_needs_a_loopback_peer():
    relay = r.Relay([], "a-long-enough-token-of-24+chars", own_hosts=lambda: {"10.1.2.3", "127.0.0.1", "127.0.1.1"})
    for value in ("localhost", "LOCALHOST:8765", "127.0.0.1", "127.0.0.1:8765", "127.0.1.1", "[::1]:8765", "::1"):
        assert relay._host_allowed(value, True), value
        assert not relay._host_allowed(value, False), value
        assert not relay._host_allowed(value), value
    assert relay._host_allowed("10.1.2.3", False), "a LAN address does not depend on the peer"
    peer = lambda ip: types.SimpleNamespace(remote_address=(ip, 5000))
    assert r.Relay._loopback(peer("127.0.0.1")) and r.Relay._loopback(peer("::1"))
    assert not r.Relay._loopback(peer("10.1.2.3")) and not r.Relay._loopback(peer("2001:db8::1"))
    assert not r.Relay._loopback(types.SimpleNamespace(remote_address=None))


def test_proof_limit_window():
    now = [0.0]
    limit = r.ProofLimit(clock=lambda: now[0])
    assert all(limit.allow("a") for _ in range(r.ProofLimit.LIMIT))
    assert not limit.allow("a") and limit.allow("b"), "per source address"
    now[0] += r.ProofLimit.WINDOW_S + 1
    assert limit.allow("a"), "the window slides"


def test_proof_limit_memory_and_global_budget():
    now = [0.0]
    limit = r.ProofLimit(clock=lambda: now[0])
    # Many distinct sources cannot grow the table past its cap, whatever the time does.
    for i in range(r.ProofLimit.MAX_ADDRESSES * 3):
        limit.allow(f"198.51.{i // 250}.{i % 250}")
        now[0] += 0.001
        assert len(limit.asked) <= r.ProofLimit.MAX_ADDRESSES and len(limit.given) <= r.ProofLimit.GLOBAL_LIMIT
    assert all(len(times) <= r.ProofLimit.LIMIT for times in limit.asked.values())
    # The least recently used address is the one dropped.
    limit = r.ProofLimit(clock=lambda: now[0])
    limit.allow("keep")
    for i in range(r.ProofLimit.MAX_ADDRESSES - 1):
        limit.allow(f"x{i}")
        limit.allow("keep")
        now[0] += 0.4  # slow enough that the budget for everyone is not what stops it
    limit.allow("new")
    assert "keep" in limit.asked and "x0" not in limit.asked and len(limit.asked) == r.ProofLimit.MAX_ADDRESSES
    # The budget for everyone together trips, then recovers as the window passes.
    limit = r.ProofLimit(clock=lambda: now[0])
    granted = sum(limit.allow(f"s{i}") for i in range(r.ProofLimit.GLOBAL_LIMIT + 50))
    assert granted == r.ProofLimit.GLOBAL_LIMIT and not limit.allow("another")
    now[0] += r.ProofLimit.WINDOW_S + 1
    assert limit.allow("another")


def test_names_and_hosts():
    assert r.clean_name("  My\tRelay \x00 two ") == "My Relay two"
    assert r.clean_name("x" * 100) == "x" * r.NAME_LENGTH
    assert r.clean_name("") == r.clean_name(None) == r.clean_name("\x00\x01") == "SoundRipple relay"
    for text, want in (("Gate:8765", "gate"), ("10.0.0.5:8765", "10.0.0.5"), ("[::1]:8765", "::1"),
                       ("host.example.:80", "host.example"), ("soundripple", "soundripple"), ("[bad", ""),
                       ("", ""), (None, "")):
        assert r.host_part(text) == want, text


def make_certificate(folder):
    """A throwaway self-signed certificate for 127.0.0.1, made for this test only."""
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1)).not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                  serialization.NoEncryption()))
    return cert_path, key_path


async def listen(relay, ssl_context=None):
    """Run the relay on a free port; returns (task, port)."""
    ports = []
    task = asyncio.create_task(r.run(relay, "127.0.0.1", 0, ports.append, ssl_context))
    for _ in range(100):
        if ports:
            return task, ports[0]
        await asyncio.sleep(0.05)
    raise AssertionError("the relay did not start")


async def test_tls():
    async def no_speakers(*args, **kwargs):
        return []

    saved = r.pyatv.scan
    r.pyatv.scan = no_speakers  # run() starts background scans
    tasks = []
    try:
        with tempfile.TemporaryDirectory() as folder:
            cert, key = make_certificate(folder)
            context = r.make_ssl_context(cert, key)
            trust = ssl.create_default_context(cafile=cert)
            for bad in ((cert, os.path.join(folder, "missing.pem")), (os.path.join(folder, "missing.pem"), key)):
                try:
                    r.make_ssl_context(*bad)
                except OSError:
                    pass
                else:
                    raise AssertionError("loaded a missing file")
            task, port = await listen(r.Relay([], "right-token-123456"), context)
            tasks.append(task)
            assert await http_status(port, "right-token-123456", "https", trust) == 200
            assert await http_status(port, "wrong", "https", trust) == 401
            async with connect(f"wss://127.0.0.1:{port}/?token=right-token-123456", ssl=trust) as ws:
                await asyncio.wait_for(ws.wait_closed(), 5)  # no speaker named: the relay ends the session
                assert ws.close_code == 4404, ws.close_code
            try:  # the same port does not answer plain ws://
                async with connect(f"ws://127.0.0.1:{port}/?token=right-token-123456", open_timeout=3):
                    raise AssertionError("plain ws:// worked on a TLS port")
            except AssertionError:
                raise
            except Exception:
                pass
            # Without a certificate nothing changes: plain ws://.
            task, port = await listen(r.Relay([], "right-token-123456"))
            tasks.append(task)
            assert await http_status(port, "right-token-123456") == 200
            async with connect(f"ws://127.0.0.1:{port}/?token=right-token-123456") as ws:
                await asyncio.wait_for(ws.wait_closed(), 5)
                assert ws.close_code == 4404, ws.close_code
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        r.pyatv.scan = saved


async def test_tls_flags():
    saved = sys.argv
    try:
        sys.argv = ["relay.py", "--token", "right-token-123456", "--tls-cert", "only-a-cert.pem"]
        try:
            await r.main()  # not wrapped in a task: SystemExit must reach this test
        except SystemExit as ex:
            assert "both" in str(ex), ex
        else:
            raise AssertionError("one TLS file was accepted")
        sys.argv = ["relay.py", "--token", "right-token-123456",
                    "--tls-cert", "no-such.pem", "--tls-key", "no-such-key.pem"]
        try:
            await r.main()  # not wrapped in a task: SystemExit must reach this test
        except SystemExit as ex:
            assert "TLS" in str(ex) and "right-token" not in str(ex), ex
        else:
            raise AssertionError("missing TLS files were accepted")
        sys.argv = ["relay.py", "--show-setup", "--token", "right-token-123456", "--lan-address", "10.0.0.5",
                    "--tls-cert", "c.pem", "--tls-key", "k.pem"]
        out = Terminal()
        with contextlib.redirect_stdout(out):
            await r.main()  # not wrapped in a task: SystemExit must reach this test
        assert out.getvalue().splitlines()[-1] == "wss://10.0.0.5:8765/?token=right-token-123456", out.getvalue()
    finally:
        sys.argv = saved


class BrowserZeroconf:
    """Stands in for zeroconf: records that a browser was opened and closed."""
    made = []

    def __init__(self, ip_version=None):
        self.zeroconf, self.closed, self.browsers = object(), False, []
        BrowserZeroconf.made.append(self)

    async def async_close(self):
        self.closed = True


class FakeBrowser:
    def __init__(self, zc, types, handlers=None):
        assert handlers, "zeroconf needs a handler"
        self.types, self.cancelled = types, False
        BrowserZeroconf.made[-1].browsers.append(self)

    async def async_cancel(self):
        self.cancelled = True


class BrokenZeroconf(BrowserZeroconf):
    def __init__(self, ip_version=None):
        raise OSError("no multicast here")


async def test_open_browser():
    """The browser stays open between scans, and a plain scan covers for it."""
    calls = []
    browser_hears, network_hears = [], []

    async def fake_scan(loop, timeout=5, **kwargs):
        calls.append(kwargs)
        if "hosts" in kwargs:
            return []
        return list(browser_hears if "aiozc" in kwargs else network_hears)

    def open_relay():
        relay = r.Relay([], "tok", browse=True)
        relay.BROWSE_WARM_S = 0
        return relay

    real = zeroconf.asyncio.AsyncZeroconf, zeroconf.asyncio.AsyncServiceBrowser, r.pyatv.scan
    zeroconf.asyncio.AsyncZeroconf, zeroconf.asyncio.AsyncServiceBrowser = BrowserZeroconf, FakeBrowser
    r.pyatv.scan = fake_scan
    try:
        browser_hears.append(speaker("Den", "10.0.0.1", 7000, {}))
        relay = open_relay()
        assert [d.name for d in await relay.scan(force=True)] == ["Den"]
        zc, = BrowserZeroconf.made
        assert zc.browsers[0].types == list(r.Relay.BROWSE_TYPES)
        assert calls[0]["aiozc"] is zc and r.Protocol.RAOP in calls[0]["protocol"], calls
        await relay.scan(force=True)
        assert len(BrowserZeroconf.made) == 1, "the browser must stay open between scans"
        assert all("aiozc" in c for c in calls), "no plain scan while the browser hears speakers"
        await relay.close()
        assert zc.closed and zc.browsers[0].cancelled and relay.aiozc is None
        await relay.close()  # closing twice is harmless

        # A browser that hears nothing falls back to asking the network.
        browser_hears.clear()
        network_hears.append(speaker("Den", "10.0.0.1", 7000, {}))
        calls.clear()
        relay = open_relay()
        assert [d.name for d in await relay.scan(force=True)] == ["Den"]
        assert any("aiozc" not in c for c in calls), calls
        assert relay.browse, "an empty answer is not a failure"
        await relay.close()

        # A browser that cannot start is given up for good.
        zeroconf.asyncio.AsyncZeroconf = BrokenZeroconf
        calls.clear()
        relay = open_relay()
        assert [d.name for d in await relay.scan(force=True)] == ["Den"]
        assert relay.browse is False and all("aiozc" not in c for c in calls), calls

        # Off by default, so nothing else changes.
        zeroconf.asyncio.AsyncZeroconf = BrowserZeroconf
        BrowserZeroconf.made.clear()
        await r.Relay([], "tok").scan(force=True)
        assert not BrowserZeroconf.made
    finally:
        zeroconf.asyncio.AsyncZeroconf, zeroconf.asyncio.AsyncServiceBrowser, r.pyatv.scan = real
        BrowserZeroconf.made.clear()


def test_who_may_join():
    lan, own = [("192.168.1.10", 24)], {"192.168.1.10", "100.64.0.1", "127.0.0.1"}
    host = {"Host": "192.168.1.10:8765"}

    def may(peer, headers=host):
        return r.join.eligible((peer, 1), headers, lan, own)

    assert may("192.168.1.20")
    assert not may("127.0.0.1")          # a tunnel or proxy on this machine
    assert not may("192.168.1.10")       # the same, by our own address
    assert not may("192.168.2.20")       # another network, routed in
    assert not may("100.64.0.9")         # a VPN
    assert not may("8.8.8.8")
    assert not may("192.168.1.20", {})
    assert not may("192.168.1.20", {"Host": "soundripple:8765"})   # a name could be rebound
    assert not may("192.168.1.20", {"Host": "192.168.1.11:8765"})
    for header in r.join.NOT_DIRECT:
        assert not may("192.168.1.20", dict(host, **{header: "x"})), header
    assert not r.join.eligible(("192.168.1.1", 1), host, lan, own, {"192.168.1.1"})  # the router
    with tempfile.TemporaryDirectory() as folder:
        table = os.path.join(folder, "route")
        with open(table, "w") as f:
            print("Iface Destination Gateway", "eth0 00000000 0101A8C0", "eth0 0001A8C0 00000000", sep=chr(10), file=f)
        assert r.join.gateways(table) == {"192.168.1.1"}
    adapter = types.SimpleNamespace(
        name="eth0", nice_name="eth0", ips=[types.SimpleNamespace(ip="192.168.1.10", network_prefix=24, nice_name="eth0")])
    assert r.lan_networks([adapter]) == lan


def test_joined_devices_file():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "devices.json")
        now = [1000.0]
        devices = r.join.Devices(path, clock=lambda: now[0])
        keys = [devices.add("Phone", "192.168.1.20") for _ in range(devices.PER_SOURCE + 1)]
        assert keys[-1] is None and len(set(keys[:-1])) == devices.PER_SOURCE
        again = r.join.Devices(path)
        assert again.accepts(keys[0]) and not again.accepts(keys[0][:-1] + "!") and not again.accepts("")
        assert all(key not in str(again.listing()) for key in keys[:-1])
        assert devices.forget(keys[0].split(".")[0])
        assert not again.accepts(keys[0]) and again.accepts(keys[1])  # no restart needed
        devices.MOST = len(devices.listing())
        now[0] += 7200
        assert devices.add("Another", "192.168.1.21") is None


async def test_join_over_http():
    with tempfile.TemporaryDirectory() as folder:
        devices = r.join.Devices(os.path.join(folder, "devices.json"))
        relay = r.Relay([], "t" * 32, devices=devices)

        async def get(port, path, headers=None):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            lines = [f"GET {path} HTTP/1.1", f"Host: 127.0.0.1:{port}", "Connection: close"]
            lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
            writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
            head, _, body = (await reader.read()).partition(b"\r\n\r\n")
            writer.close()
            return int(head.split()[1]), body.decode()

        async with serve(relay.handler, "127.0.0.1", 0, process_request=relay.process_request) as server:
            port = server.sockets[0].getsockname()[1]
            asked = {r.join.HEADER: "1"}
            # This computer is not the home network, so the real check refuses it.
            assert (await get(port, "/join?name=x", asked))[0] == 403
            assert json.loads((await get(port, "/hello"))[1]).get("join") is None
            relay._may_join = lambda connection, request: True
            assert (await get(port, "/join?name=x"))[0] == 403  # a web page cannot send the header
            status, body = await get(port, "/join?name=Kitchen+phone", asked)
            assert status == 200
            key = json.loads(body)["key"]
            assert [d[1] for d in devices.listing()] == ["Kitchen phone"]
            hello = json.loads((await get(port, f"/hello?nonce={'n' * 32}&id={key.split('.')[0]}"))[1])
            assert hello["proof"] == r.hello_proof(key, "n" * 32, f"127.0.0.1:{port}")
            unknown = json.loads((await get(port, f"/hello?nonce={'n' * 32}&id=d-000000000000"))[1])
            assert "proof" not in unknown
            assert relay._token_ok({"token": [key]}) and relay._token_ok({"token": ["t" * 32]})
            devices.forget(key.split(".")[0])
            assert not relay._token_ok({"token": [key]})


async def test_volume():
    atvs = []

    def speaker():
        atv = FakeAtv()
        atv.set = []

        async def set_volume(level):
            atv.set.append(level)
            atv.audio.volume = level

        atv.audio = types.SimpleNamespace(volume=33.0, set_volume=set_volume)
        atvs.append(atv)
        return atv

    async def connect_fake(conf):
        return speaker()

    relay = r.Relay([], "tok")
    relay.devices = [dev("A"), dev("B")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.TAKEOVER_S = 0
    relay._connect = connect_fake
    swapped, r.Relay._play = r.Relay._play, real_play
    try:
        async with serve(relay.handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            phone = await connect(f"ws://127.0.0.1:{port}/?token=tok&target=A&target=B")
            await phone.send(loud()); await asyncio.sleep(0.1)
            assert len(atvs) == 2 and not any(a.set for a in atvs), "volume touched without being asked"
            atvs[0].reader.on_open()
            told = json.loads(await asyncio.wait_for(phone.recv(), 2))
            while told["type"] != "volume":
                told = json.loads(await asyncio.wait_for(phone.recv(), 2))
            assert told["level"] == 33, told
            await phone.send('{"type": "volume", "level": 250}'); await asyncio.sleep(0.1)
            assert [a.set for a in atvs] == [[100.0], [100.0]], [a.set for a in atvs]
            await phone.send('{"type": "volume", "level": 20}')
            await phone.send('{"type": "delay", "ms": 900}'); await asyncio.sleep(0.05)
            for atv in atvs[:2]:
                atv.finish.set()  # the fake does not end on its own when its audio does
            await asyncio.sleep(0.1)
            assert [a.set for a in atvs[2:]] == [[20.0], [20.0]], "a restarted session lost the volume"
            await phone.close()
            for atv in atvs:
                atv.finish.set()
            await asyncio.sleep(0.1)
    finally:
        r.Relay._play = swapped


async def main():
    r.Relay._play = fake_play
    relay = r.Relay([], "tok")
    relay.devices = [dev("A"), dev("B")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.IDLE_S = 1.0
    relay.TAKEOVER_S = 0  # these checks are about who ends up with what, not how fast
    asyncio.create_task(relay.janitor())
    async with serve(relay.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}/?token=tok"
        phone = await connect(url + "&target=A&target=B")
        laptop = await connect(url + "&target=A")
        # phone plays on A and B
        for _ in range(3):
            await phone.send(loud()); await asyncio.sleep(0.05)
        assert ("start", "A") in events and ("start", "B") in events, events
        # laptop connected but silent: phone keeps A
        for _ in range(3):
            await laptop.send(quiet()); await phone.send(loud()); await asyncio.sleep(0.05)
        assert relay.slots["a"].owner.label != "", relay.slots
        phone_client = relay.slots["b"].owner
        assert relay.slots["a"].owner is phone_client
        # laptop starts playing: takes A only, phone keeps B
        for _ in range(3):
            await laptop.send(loud()); await phone.send(loud()); await asyncio.sleep(0.05)
        assert relay.slots["a"].owner is not phone_client
        assert relay.slots["b"].owner is phone_client
        got = await notices(phone)
        assert got == [{"type": "speakers", "taken": ["A"], "unreachable": []}], got
        # phone keeps playing continuously: it must not steal A back
        for _ in range(5):
            await laptop.send(loud()); await phone.send(loud()); await asyncio.sleep(0.05)
        assert relay.slots["a"].owner is not phone_client
        # laptop goes silent past the idle time: A is freed, then phone (still audible) takes it
        for _ in range(30):
            await phone.send(loud()); await asyncio.sleep(0.05)
        assert relay.slots["a"].owner is phone_client, relay.slots
        got = await notices(phone)
        assert got == [{"type": "speakers", "taken": [], "unreachable": []}], got
        # phone disconnects: everything it held is freed
        await phone.close(); await asyncio.sleep(0.3)
        assert not relay.slots, relay.slots
        await laptop.close()
    await test_notice_without_audio()
    await test_pause_keeps_the_session()
    await test_held_session_ending_is_not_a_failure()
    await test_dead_speaker()
    await test_unreachable_mark_ends_with_its_users()
    await test_scan_miss()
    await test_asks_missed_speakers_directly()
    await test_fewer_scans_while_streaming()
    await test_known_speakers_survive_a_restart()
    await test_keeps_searching_until_found()
    test_wanted_missing()
    test_quiet_unreachable()
    await test_reachable_only_after_speaker_accepts()
    await test_udp_ports()
    await test_live_source_reports_open()
    await test_idle_source_does_not_lag()
    test_parse_udp_ports()
    await test_delay_is_per_session()
    await test_speakers_of_one_sender_play_the_same_sample_at_the_same_time()
    await test_delay_sets_the_buffering()
    test_parse_delay()
    await test_changing_the_delay_restarts_the_session()
    await test_volume()
    await test_takeover_needs_sustained_sound()
    await test_watching_a_real_connection()
    await test_source_ends_when_the_connection_is_lost()
    await test_speaker_taken_from_outside()
    await test_devices_fields()
    test_lan_addresses()
    await test_advertise()
    test_find_token()
    test_find_routes()
    test_show_setup()
    await test_show_setup_command()
    await test_failed_advertisement_leaves_the_relay_running()
    test_token_length()
    await test_short_token_is_refused()
    test_bad_token_counter()
    test_source_address()
    await test_wrong_tokens_are_limited()
    await test_responses_never_hold_the_token()
    await test_two_devices_share_one_relay()
    await test_hello()
    await test_hello_proof()
    test_proof_limit_window()
    test_proof_limit_memory_and_global_budget()
    test_names_and_hosts()
    await test_tls()
    await test_tls_flags()
    await test_open_browser()
    test_who_may_join()
    test_joined_devices_file()
    await test_join_over_http()
    print("ok")


asyncio.run(main())
