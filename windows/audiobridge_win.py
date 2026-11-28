"""AudioBridge for Windows: sends what this PC plays to an AudioBridge relay.

The window is a local web page (ui folder) shown with pywebview, which uses the
Edge WebView2 runtime that comes with Windows 11. api.py is what the page calls.
"""
import ctypes
import os
import sys
import winreg

import webview

import client
from api import Api

TITLE = "AudioBridge"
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
    api = Api(title_bar=set_title_bar)
    theme = client.load_settings()["theme"]
    dark = windows_is_dark() if theme == "system" else theme == "dark"
    window = webview.create_window(
        TITLE, url=os.path.join(ui_folder(), "index.html"), js_api=api,
        width=480, height=860, min_size=(460, 720),
        background_color=DARK_BACKGROUND if dark else LIGHT_BACKGROUND)
    window.events.closing += api.shutdown
    try:
        webview.start(icon=os.path.join(ui_folder(), "icon.ico"))  # the built exe has it too
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(
            None, f"AudioBridge could not open its window.\n\nIt needs the Microsoft Edge WebView2 "
                  f"runtime, which Windows 11 includes.\n\n({type(exc).__name__})", TITLE, 0x10)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
