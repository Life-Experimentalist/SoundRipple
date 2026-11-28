import threading
import time

import capture

DEVICE = {"name": "Speakers [Loopback]", "index": 0, "defaultSampleRate": 44100, "maxInputChannels": 2}


class FakeAudio:
    """Stands in for PyAudio and notes when two threads are inside PortAudio at once."""

    def __init__(self, log):
        self.log = log
        self.log.call()

    def get_loopback_device_info_generator(self):
        self.log.call()
        yield DEVICE

    def open(self, **kwargs):
        self.log.call()
        self.log.opened.set()
        return FakeStream(self.log)

    def terminate(self):
        self.log.call()


class FakeStream:
    def __init__(self, log):
        self.log = log

    def is_active(self):
        return True

    def stop_stream(self):
        self.log.call()

    def close(self):
        self.log.call()


class Log:
    def __init__(self):
        self.inside = threading.Lock()
        self.overlapped = False
        self.opened = threading.Event()

    def call(self):
        if not self.inside.acquire(blocking=False):
            self.overlapped = True
            return
        time.sleep(0.01)
        self.inside.release()


def fake_portaudio(monkeypatch):
    log = Log()
    monkeypatch.setattr(capture.pyaudio, "PyAudio", lambda: FakeAudio(log))
    return log


def test_portaudio_is_only_used_by_one_thread_at_a_time(monkeypatch):
    # PortAudio crashed the app when two threads were inside it at once.
    log = fake_portaudio(monkeypatch)
    captures = [capture.Capture(DEVICE["name"]) for _ in range(2)]
    listers = [threading.Thread(target=capture.list_devices) for _ in range(4)]
    for c in captures:
        c.start(lambda data: None)
    for t in listers:
        t.start()
    assert log.opened.wait(5)
    for c in captures:
        c.stop()
    for t in listers:
        t.join(5)
    assert not log.overlapped


def test_devices_can_be_listed_while_capturing(monkeypatch):
    log = fake_portaudio(monkeypatch)
    running = capture.Capture(DEVICE["name"])
    running.start(lambda data: None)
    try:
        assert log.opened.wait(5)
        names = []
        lister = threading.Thread(target=lambda: names.extend(capture.list_devices()), daemon=True)
        lister.start()
        lister.join(2)
        assert names == [DEVICE["name"]]
    finally:
        running.stop()
