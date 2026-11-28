"""Two clients sharing speakers: runs the real relay handler with a fake AirPlay layer."""
import asyncio
import errno
import json
import struct
import types
import time

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

import relay as r


def dev(name):
    return types.SimpleNamespace(name=name, identifier=name.lower(), all_identifiers=[name.lower()], address="1.1.1.1")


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
                                 address=address or "10.0.0.%d" % ord(name), get_service=lambda protocol: 1)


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


async def main():
    r.Relay._play = fake_play
    relay = r.Relay([], "tok")
    relay.devices = [dev("A"), dev("B")]
    relay.scanned_at = time.monotonic() + 1e9
    relay.IDLE_S = 1.0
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
    test_quiet_unreachable()
    await test_reachable_only_after_speaker_accepts()
    await test_udp_ports()
    await test_live_source_reports_open()
    await test_idle_source_does_not_lag()
    test_parse_udp_ports()
    print("ok")


asyncio.run(main())
