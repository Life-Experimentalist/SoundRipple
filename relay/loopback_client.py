"""Send this PC's playback audio (WASAPI loopback) to the AudioBridge relay.

Stand-in for the phone app: same format on the wire (16 bit stereo 44100 Hz raw PCM
over a WebSocket), so anything that plays on the PC can be heard on the HomePods.

    uv run --with pyaudiowpatch --with soxr --with numpy python loopback_client.py \
        "ws://127.0.0.1:8765/?token=SECRET"
"""
import queue
import sys
import threading
import time

import numpy as np
import pyaudiowpatch as pyaudio
import soxr
from websockets.sync.client import connect

TARGET_RATE = 44100


def find_loopback(p):
    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    speakers = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
    if speakers.get("isLoopbackDevice"):
        return speakers
    for dev in p.get_loopback_device_info_generator():
        if speakers["name"] in dev["name"]:
            return dev
    raise SystemExit("No loopback device found for the default output")


def main():
    url = sys.argv[1]
    p = pyaudio.PyAudio()
    dev = find_loopback(p)
    rate = int(dev["defaultSampleRate"])
    channels = int(dev["maxInputChannels"])
    print(f"Capturing {dev['name']} at {rate} Hz, {channels} channels", flush=True)

    out = queue.Queue(maxsize=200)
    resampler = soxr.ResampleStream(rate, TARGET_RATE, 2, dtype="int16") if rate != TARGET_RATE else None

    def on_audio(data, frames, info, status):
        a = np.frombuffer(data, dtype=np.int16).reshape(-1, channels)
        if channels == 1:
            a = np.repeat(a, 2, axis=1)
        elif channels > 2:
            a = a[:, :2]
        if resampler is not None:
            a = resampler.resample_chunk(np.ascontiguousarray(a))
        try:
            out.put_nowait(np.ascontiguousarray(a).tobytes())
        except queue.Full:
            pass
        return (None, pyaudio.paContinue)

    stream = p.open(format=pyaudio.paInt16, channels=channels, rate=rate, input=True,
                    input_device_index=dev["index"], frames_per_buffer=rate // 50,
                    stream_callback=on_audio)

    with connect(url, max_size=None) as ws:
        print("Connected to relay", flush=True)
        sent = 0
        last = time.monotonic()
        while stream.is_active():
            try:
                chunk = out.get(timeout=1)
            except queue.Empty:
                continue
            ws.send(chunk)
            sent += len(chunk)
            if time.monotonic() - last > 5:
                print(f"sent {sent} bytes", flush=True)
                last = time.monotonic()


if __name__ == "__main__":
    main()
