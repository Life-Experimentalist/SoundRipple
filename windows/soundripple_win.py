"""SoundRipple for Windows: sends what this PC plays to a SoundRipple relay.

The window is a local web page (ui folder) shown with pywebview, which uses the
Edge WebView2 runtime that comes with Windows 11. api.py is what the page calls.
"""
import ctypes
import os
import sys
import winreg

import single

# A second copy hands over to the first before the slow imports below, which take seconds.
INSTANCE = single.SingleInstance() if __name__ == "__main__" else None
if INSTANCE and not INSTANCE.first:
    INSTANCE.show_first()
    sys.exit(0)

import webview  # noqa: E402

import client  # noqa: E402
import tray  # noqa: E402
import updates  # noqa: E402
import discover
from api import Api  # noqa: E402

TITLE = "SoundRipple"
DARK_BACKGROUND, LIGHT_BACKGROUND = "#171717", "#fcfcfc"


def ui_folder():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "ui")


def windows_is_dark():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def set_title_bar(dark):
    """Dark or light title bar to match the page."""
    try:
        hwnd = ctypes.windll.user32.FindWindowW(None, TITLE)
        value = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), 4)
    except Exception:
        pass


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    # Without its own id the taskbar button takes the icon of pythonw.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SoundRipple.App")
    api = Api(title_bar=set_title_bar, joiner=discover.join_home)
    settings = client.load_settings()
    theme = settings["theme"]
    dark = windows_is_dark() if theme == "system" else theme == "dark"
    window = webview.create_window(
        TITLE, url=os.path.join(ui_folder(), "index.html"), js_api=api,
        width=480, height=860, min_size=(460, 720),
        hidden=settings["keep_in_tray"] and settings["start_in_tray"],
        background_color=DARK_BACKGROUND if dark else LIGHT_BACKGROUND)
    icon = tray.Tray(api, window, os.path.join(ui_folder(), "icon.ico"))
    icon.attach()  # it also handles closing: hide to the tray, or shut down
    if INSTANCE:  # by the time the page has loaded the window can be shown
        window.events.loaded += lambda: INSTANCE.watch(icon.open)
    updates.start(os.path.dirname(os.path.abspath(__file__)))  # installed copies only
    try:
        webview.start(icon=os.path.join(ui_folder(), "icon.ico"))  # the built exe has it too
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(
            None, f"SoundRipple could not open its window.\n\nIt needs the Microsoft Edge WebView2 "
                  f"runtime, which Windows 11 includes.\n\n({type(exc).__name__})", TITLE, 0x10)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
