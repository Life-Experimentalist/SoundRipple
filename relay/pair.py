"""Pair with an AirPlay receiver that asks for an on-screen code (for example an Apple TV).

uv run python pair.py "Home Cinema" [raop|airplay]

The receiver shows a code on its screen. Type it here, or write it to pair_pin.txt
next to this file. The credentials are saved in credentials.json for the relay.
"""
import asyncio
import json
import os
import sys

import pyatv
from pyatv.const import Protocol

HERE = os.path.dirname(os.path.abspath(__file__))
PIN_FILE = os.path.join(HERE, "pair_pin.txt")
CRED_FILE = os.path.join(HERE, "credentials.json")


async def main():
    name = sys.argv[1]
    proto = Protocol.AirPlay if len(sys.argv) > 2 and sys.argv[2].lower() == "airplay" else Protocol.RAOP
    loop = asyncio.get_running_loop()
    found = await pyatv.scan(loop, timeout=5)
    conf = next((d for d in found if d.name.lower() == name.lower()), None)
    if conf is None:
        raise SystemExit(f"{name} not found")
    pairing = await pyatv.pair(conf, proto, loop)
    await pairing.begin()
    print("Pairing started with", conf.name, "using", proto.name, flush=True)
    if pairing.device_provides_pin:
        if os.path.exists(PIN_FILE):
            os.remove(PIN_FILE)
        print("Waiting for the code in", PIN_FILE, flush=True)
        for _ in range(240):
            if os.path.exists(PIN_FILE):
                pairing.pin(open(PIN_FILE).read().strip())
                break
            await asyncio.sleep(0.5)
        else:
            raise SystemExit("No code entered")
    await pairing.finish()
    print("has_paired:", pairing.has_paired, flush=True)
    if pairing.has_paired:
        creds = {}
        if os.path.exists(CRED_FILE):
            creds = json.load(open(CRED_FILE))
        creds[conf.identifier] = {"protocol": proto.name, "credentials": pairing.service.credentials}
        json.dump(creds, open(CRED_FILE, "w"), indent=2)
        print("Saved to", CRED_FILE, flush=True)
    await pairing.close()


asyncio.run(main())
