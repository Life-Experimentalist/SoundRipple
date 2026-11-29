"""One copy of the app at a time: a second launch brings the first window forward.

It uses a named mutex and a named event that only this Windows sign-in session
sees ("Local\\"). Nothing listens on the network.
"""
import ctypes
import threading
from ctypes import wintypes

NAME = "Local\\AudioBridge.SingleInstance"
ERROR_ALREADY_EXISTS = 183
INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0 = 0
ASFW_ANY = wintypes.DWORD(-1)

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
for _function, _result, _arguments in (
        ("CreateMutexW", wintypes.HANDLE, (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)),
        ("CreateEventW", wintypes.HANDLE, (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)),
        ("SetEvent", wintypes.BOOL, (wintypes.HANDLE,)),
        ("WaitForSingleObject", wintypes.DWORD, (wintypes.HANDLE, wintypes.DWORD)),
        ("CloseHandle", wintypes.BOOL, (wintypes.HANDLE,))):
    getattr(_kernel32, _function).restype = _result
    getattr(_kernel32, _function).argtypes = _arguments


class SingleInstance:
    """Make one at startup and keep it for as long as the app runs."""

    def __init__(self, name=NAME):
        # The event comes first, so whoever finds the mutex taken finds the event too.
        # It resets itself, and a request made before watch() waits for it.
        self._event = _kernel32.CreateEventW(None, False, False, name + ".show")
        self._mutex = _kernel32.CreateMutexW(None, False, name)
        self.first = ctypes.get_last_error() != ERROR_ALREADY_EXISTS
        self._watching = False

    def show_first(self):
        """For a second copy: ask the first one to open its window."""
        # Windows lets only the app in front hand that place on, and that is us.
        ctypes.windll.user32.AllowSetForegroundWindow(ASFW_ANY)
        _kernel32.SetEvent(self._event)

    def watch(self, show):
        """For the first copy: call show() each time another copy asks."""
        if self._watching:
            return
        self._watching = True

        def wait():
            while _kernel32.WaitForSingleObject(self._event, INFINITE) == WAIT_OBJECT_0:
                show()

        threading.Thread(target=wait, daemon=True).start()

    def close(self):
        """Give the name up. Only for a copy that never called watch(), which the
        tests need; the app itself leaves this to Windows when it exits."""
        _kernel32.CloseHandle(self._mutex)
        _kernel32.CloseHandle(self._event)
