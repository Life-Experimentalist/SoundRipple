"""The tray icon (the notification area next to the clock), built on the
WinForms that pywebview's window already uses.

The icon and its menu live on the window's GUI thread. Nothing here may block
that thread: starting and stopping a cast go to a worker thread.
"""
import ctypes
import logging
import threading

import clr

clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")

import System.Windows.Forms as WinForms  # noqa: E402
from System import Action  # noqa: E402
from System.Drawing import Icon  # noqa: E402
from System.Reflection import BindingFlags  # noqa: E402

TITLE = "SoundRipple"
TOOLTIP_LIMIT = 63  # Windows Forms raises an error for a longer tooltip
SW_RESTORE = 9


def tooltip(status):
    text = f"{TITLE}: {status}"
    return text if len(text) <= TOOLTIP_LIMIT else text[:TOOLTIP_LIMIT - 3] + "..."


def menu_text(text):
    return text.replace("&", "&&")  # a single & only underlines the next letter


class Tray:
    def __init__(self, api, window, icon_file):
        self._api = api
        self._window = window
        self._icon_file = icon_file
        self._form = None
        self._icon = None   # stays None if Windows would not give us one
        self._menu = None
        self._timer = None
        self._quitting = False

    def attach(self):
        # before_show runs on the GUI thread, after the window's form exists
        self._window.events.before_show += self._create

    def _create(self):
        self._form = self._window.native
        self._form.FormClosing += self._form_closing
        self._form.FormClosed += self._form_closed
        try:
            self._menu = WinForms.ContextMenuStrip()
            self._menu.Opening += self._menu_opening
            self._fill_menu()
            self._icon = WinForms.NotifyIcon()
            self._icon.Icon = Icon(self._icon_file, WinForms.SystemInformation.SmallIconSize)
            self._icon.ContextMenuStrip = self._menu
            self._icon.MouseClick += self._clicked
            self._timer = WinForms.Timer()
            self._timer.Interval = 1000
            self._timer.Tick += self._tick
            self._tick()
            self._icon.Visible = True
            self._timer.Start()
        except Exception:
            logging.getLogger(__name__).exception("no tray icon")
            self._remove()
            self._window.hidden = False  # without an icon a hidden window could not be opened

    def open(self):
        """Show the window and bring it forward. Safe to call from any thread."""
        form = self._form
        if form is None or form.IsDisposed:
            return
        if form.InvokeRequired:
            form.BeginInvoke(Action(self.open))
            return
        form.Show()
        if form.WindowState == WinForms.FormWindowState.Minimized:
            # unlike WindowState = Normal, this keeps a maximised window maximised
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(form.Handle.ToInt64()), SW_RESTORE)
        form.Activate()

    def _quit(self, *_):
        self._quitting = True
        self._form.Close()  # the same way out as closing the window, which stops the cast

    def _form_closing(self, _sender, args):
        # Only the user closing the window sends it to the tray. Windows shutting
        # down or Task Manager ending the app must really close it.
        if (self._icon is not None and not self._quitting and self._api._settings["keep_in_tray"]
                and args.CloseReason == WinForms.CloseReason.UserClosing):
            args.Cancel = True
            self._form.Hide()
            self._forget_close_reason()
        else:
            self._api.shutdown()

    def _forget_close_reason(self):
        # .NET Framework keeps "UserClosing" after a cancelled close, so a later
        # close from outside (Task Manager) would pass for the user's.
        field = clr.GetClrType(WinForms.Form).GetField(
            "closeReason", BindingFlags.NonPublic | BindingFlags.Instance)
        if field is not None:
            field.SetValue(self._form, getattr(WinForms.CloseReason, "None"))

    def _form_closed(self, *_):
        self._remove()  # or a dead icon stays in the tray until the pointer passes over it

    def _remove(self):
        if self._timer is not None:
            self._timer.Stop()
        if self._icon is not None:
            self._icon.Visible = False
            self._icon.Dispose()
        self._icon = self._timer = None

    def _tick(self, *_):
        text = tooltip(self._api._tray_view()["status"])
        if self._icon.Text != text:
            self._icon.Text = text

    def _clicked(self, _sender, args):
        if args.Button == WinForms.MouseButtons.Left:
            self.open()

    def _menu_opening(self, _sender, args):
        self._fill_menu()
        args.Cancel = False

    def _fill_menu(self):
        view = self._api._tray_view()
        busy = view["running"] or view["starting"]
        items = self._menu.Items
        items.Clear()
        status = view["status"] if len(view["status"]) <= 80 else view["status"][:77] + "..."
        self._item(status, None, enabled=False)
        if view["starting"]:
            self._item("Starting...", None, enabled=False)
        elif view["running"]:
            self._item("Stop casting", lambda *_: self._work(self._stop))
        else:
            self._item("Start casting", lambda *_: self._work(self._start))
        items.Add(WinForms.ToolStripSeparator())
        for name, chosen in view["speakers"]:
            self._item(name, lambda *_, name=name: self._api._toggle_speaker(name),
                       enabled=not busy, checked=chosen)
        if not view["speakers"]:
            self._item("No speakers listed yet. Open SoundRipple to find them.", None, enabled=False)
        elif busy:
            self._item("Stop casting to change speakers", None, enabled=False)
        items.Add(WinForms.ToolStripSeparator())
        self._item("Open SoundRipple", lambda *_: self.open())
        self._item("Quit", self._quit)

    def _item(self, text, clicked, enabled=True, checked=False):
        item = WinForms.ToolStripMenuItem(menu_text(text))
        item.Enabled = enabled
        item.Checked = checked
        if clicked:
            item.Click += clicked
        self._menu.Items.Add(item)

    def _work(self, job):
        threading.Thread(target=job, daemon=True).start()

    def _start(self):
        if self._api.start({}):  # {} keeps the saved settings
            self.open()          # show what went wrong

    def _stop(self):
        self._api.stop()
