"""Tests for single.py. Each uses a name of its own, so a running app is left alone."""
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import pytest

import single

SECOND_COPY = """
import sys, single
second = single.SingleInstance(sys.argv[1])
if not second.first:
    second.show_first()
print(second.first)
"""


@pytest.fixture
def name():
    return "Local\\AudioBridge.Test." + uuid.uuid4().hex


def launch_second_copy(name):
    done = subprocess.run([sys.executable, "-c", SECOND_COPY, name], capture_output=True, text=True,
                          timeout=30, cwd=Path(single.__file__).parent, check=True)
    return done.stdout.strip()


def test_a_second_process_sees_the_first_and_asks_it_to_show(name):
    first = single.SingleInstance(name)
    assert first.first
    shown = threading.Semaphore(0)
    first.watch(shown.release)
    for _ in range(2):  # it keeps listening
        assert launch_second_copy(name) == "False"
        assert shown.acquire(timeout=5)
    assert not shown.acquire(timeout=0.3)  # once per request


def test_a_request_made_before_the_window_exists_is_not_lost(name):
    first = single.SingleInstance(name)
    assert launch_second_copy(name) == "False"
    shown = threading.Event()
    first.watch(shown.set)
    assert shown.wait(5)


def test_the_name_is_free_again_once_the_first_copy_is_gone(name):
    single.SingleInstance(name).close()
    again = single.SingleInstance(name)
    assert again.first
    again.close()
    assert launch_second_copy(name) == "True"
