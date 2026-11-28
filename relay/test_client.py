"""Stands in for the phone: sends a soft synthesized piano piece to the relay as raw PCM.

The tune is an approximate arpeggio sketch in the style of Einaudi's
"Experience" (A minor, rolling arpeggios), written from memory, not the recording.

Usage: uv run --with numpy python test_client.py ws://127.0.0.1:8765/?token=SECRET [volume]
volume is 0 to 1 (default 0.05, very quiet).
"""
import asyncio
import sys
import time

import numpy as np
import websockets

RATE = 44100
CHUNK_BYTES = 4096
STEP = 0.2  # seconds per arpeggio note

A2, C3, D3, E3, F3, G3 = 110.00, 130.81, 146.83, 164.81, 174.61, 196.00
A3, B3, C4, D4, E4, F4, G4, A4 = 220.00, 246.94, 261.63, 293.66, 329.63, 349.23, 392.00, 440.00
C5, D5, E5 = 523.25, 587.33, 659.25

# chord: (bass, mid, top, high, melody notes for its two bars)
CHORDS = {
    "Am": (A2 / 1.0, E3, A3, C4, E4, [E5, D5, C5, D5]),
    "G":  (G3 / 2, D3, G3, B3, D4, [D5, C5, B3 * 2, C5]),
    "F":  (F3 / 2, C3, F3, A3, C4, [C5, B3 * 2, A4, B3 * 2]),
}
PROGRESSION = ["Am", "Am", "G", "G", "F", "F", "G", "G", "Am", "Am", "G", "F", "G", "Am", "Am"]


def note(freq: float, dur: float, amp: float) -> np.ndarray:
    n = int(dur * RATE)
    t = np.arange(n) / RATE
    env = np.minimum(1.0, t / 0.006) * np.exp(-2.4 * t)
    wave = (np.sin(2 * np.pi * freq * t) + 0.35 * np.sin(4 * np.pi * freq * t)
            + 0.12 * np.sin(6 * np.pi * freq * t))
    return amp * env * wave


def render(volume: float) -> bytes:
    bar = 8 * STEP
    total = len(PROGRESSION) * bar + 3.0
    buf = np.zeros(int(total * RATE))
    for bar_i, name in enumerate(PROGRESSION):
        bass, mid, top, high, hi2, melody = CHORDS[name]
        pattern = [bass, mid, top, high, hi2, high, top, mid]
        for k, f in enumerate(pattern):
            start = int((bar_i * bar + k * STEP) * RATE)
            n = note(f, 1.6, 0.6 if k == 0 else 0.4)
            buf[start:start + len(n)] += n
        for k, f in enumerate(melody):
            start = int((bar_i * bar + k * 2 * STEP) * RATE)
            n = note(f, 1.8, 0.3)
            buf[start:start + len(n)] += n
    fade = int(2.0 * RATE)
    buf[-fade:] *= np.linspace(1, 0, fade)
    buf *= volume / np.max(np.abs(buf))
    pcm = (buf * 32767).astype("<i2")
    return np.column_stack([pcm, pcm]).tobytes()


async def main(url: str, volume: float) -> None:
    pcm = render(volume)
    async with websockets.connect(url) as ws:
        start = time.monotonic()
        sent = 0
        while sent < len(pcm):
            await ws.send(pcm[sent:sent + CHUNK_BYTES])
            sent += CHUNK_BYTES
            delay = start + (sent // 4) / RATE - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
        print(f"sent {len(pcm) / 4 / RATE:.1f}s of audio")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 0.05))
