"""Two clients sharing speakers: runs the real relay handler with a fake AirPlay layer."""
import asyncio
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


def receiver(name):
    return types.SimpleNamespace(name=name, identifier=name.lower(), all_identifiers=[name.lower()], address="1.1.1.1",
                                 get_service=lambda protocol: 1)


async def test_scan_miss():
    """One scan that misses a speaker must not make it unknown."""
    answers = [[receiver("A"), receiver("B")], [receiver("B")], [receiver("B")]]

    async def fake_scan(loop, timeout):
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
    await test_dead_speaker()
    await test_scan_miss()
    print("ok")


asyncio.run(main())
