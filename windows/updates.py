"""Automatic updates for a copy that install.ps1 installed.

The app asks the installer to update, once shortly after it starts and then daily. The new
version goes beside this one, so a cast that is playing is not touched, and the Start menu
shortcut opens the new one next time. A copy run any other way (the .exe, a checkout) does
nothing here.
"""
import json
import logging
import os
import subprocess
import threading
from pathlib import Path

log = logging.getLogger("updates")

FIRST_AFTER_S = 60
EVERY_S = 24 * 60 * 60


def installer(app_folder):
    """The install.ps1 to update with, or None when this copy was not installed by it."""
    version = Path(app_folder).resolve().parent  # <root>/versions/<name>
    root = version.parent.parent
    try:
        if version.parent.name != "versions":
            return None
        json.loads((root / "install.json").read_text(encoding="utf-8-sig"))["source"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    script = version / "install.ps1"
    return (script, root) if script.is_file() else None


def command(script):
    # RemoteSigned lets this local file run without turning script checks off.
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned",
            "-File", str(script), "-Update"]


def run_once(script, root, run=subprocess.run):
    try:
        done = run(command(script), capture_output=True, timeout=900,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                   env=_env(root))
        if done.returncode:
            log.warning("update check failed with code %s", done.returncode)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("update check failed: %s", type(exc).__name__)


def _env(root):
    env = dict(os.environ, AUDIOBRIDGE_HOME=str(root))
    env.pop("AUDIOBRIDGE_SOURCE", None)  # the saved source is the one to use
    return env


def start(app_folder):
    """Check in the background for as long as the app runs. Returns False if not installed."""
    found = installer(app_folder)
    if not found:
        return False

    def loop():
        wait = threading.Event()
        wait.wait(FIRST_AFTER_S)
        while True:
            run_once(*found)
            wait.wait(EVERY_S)

    threading.Thread(target=loop, name="updates", daemon=True).start()
    return True
