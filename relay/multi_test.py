"""Open two AirPlay sessions at once through the relay using silence, to check multi-target works.

uv run --with websockets python multi_test.py PORT TOKEN "Name one" "Name two"
"""
import asyncio
import sys
from urllib.parse import urlencode

from websockets.asyncio.client import connect


async def main():
    port, token, *names = sys.argv[1:]
    query = urlencode([("token", token)] + [("target", n) for n in names])
    async with connect(f"ws://127.0.0.1:{port}/?{query}") as ws:
        chunk = bytes(4096)
        for _ in range(int(8 * 44100 * 4 / 4096)):
            await ws.send(chunk)
            await asyncio.sleep(4096 / (44100 * 4))
    print("done")


asyncio.run(main())
