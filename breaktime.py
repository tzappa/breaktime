#!/usr/bin/env python3
"""BreakTime - a small tray app that reminds you to take regular breaks."""

import ctypes
import importlib
import json
import math
import os
import subprocess
import sys
import time

# The reminder popup has to stay on top and sit in a screen corner, which
# native Wayland windows are not allowed to do. Run through XWayland if we can.
if os.environ.get("DISPLAY"):
    os.environ.setdefault("GDK_BACKEND", "x11")

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

APP_ID = "local.breaktime"
APP_NAME = "BreakTime"
WARNING_SECONDS = 60
BREAK_PRESETS = [1, 2, 3, 5, 10, 15]
INTERVAL_PRESETS = [15, 20, 25, 30, 45, 60, 90, 120]

SCRIPT = os.path.realpath(__file__)  # follow symlinks such as ~/bin/breaktime
ICON_PATH = os.path.join(os.path.dirname(SCRIPT), "breaktime.svg")
CONFIG_PATH = os.environ.get("BREAKTIME_CONFIG") or os.path.join(
    GLib.get_user_config_dir(), "breaktime", "config.json"
)
AUTOSTART_PATH = os.path.join(GLib.get_user_config_dir(), "autostart", "breaktime.desktop")
LAUNCHER_PATH = os.path.join(GLib.get_user_data_dir(), "applications", "breaktime.desktop")

DEFAULTS = {
    "break_minutes": 3,
    "interval_minutes": 30,
    "postpone_minutes": 3,
    "sound": True,
    "show_time_in_panel": True,
    "overlay": True,
    "overlay_transparency": 30,  # percent; 0 = solid black
    "show_reminder": True,  # the 60-second window before a break
}

CSS = b"""
window.breaktime { border: 1px solid alpha(@theme_fg_color, 0.25); }
.breaktime-title { font-size: 15pt; font-weight: bold; }
.breaktime-clock { font-size: 44pt; font-weight: 300; }
.breaktime-card { background-color: @theme_bg_color; border-radius: 14px; padding: 40px; }
"""


def fmt_clock(seconds):
    seconds = max(0, int(math.ceil(seconds)))
    return f"{seconds // 60}:{seconds % 60:02d}"


def fmt_minutes(value):
    return f"{value:g} min"


def desktop_entry():
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "Comment=Reminds you to take regular breaks\n"
        f'Exec=python3 "{SCRIPT}"\n'
        f"Icon={ICON_PATH if os.path.exists(ICON_PATH) else 'alarm-symbolic'}\n"
        "Terminal=false\n"
        "Categories=Utility;\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def write_desktop_entry(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(desktop_entry())


class Config(dict):
    def __init__(self):
        super().__init__(DEFAULTS)
        try:
            with open(CONFIG_PATH) as f:
                self.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass

    def save(self):
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        with open(CONFIG_PATH, "w") as f:
            json.dump(self, f, indent=2)


class Tray:
    """Tray icon. Uses the AppIndicator GI bindings when installed, otherwise
    talks to the AppIndicator C library directly."""

    def __init__(self, icon):
        self._ind = None
        self._lib = None
        self._menu = None
        for ns in ("AyatanaAppIndicator3", "AppIndicator3"):
            try:
                gi.require_version(ns, "0.1")
                mod = importlib.import_module("gi.repository." + ns)
            except (ValueError, ImportError):
                continue
            self._ind = mod.Indicator.new(
                APP_ID, icon, mod.IndicatorCategory.APPLICATION_STATUS
            )
            self._ind.set_status(mod.IndicatorStatus.ACTIVE)
            self._ind.set_title(APP_NAME)
            return
        for name in ("libayatana-appindicator3.so.1", "libappindicator3.so.1"):
            try:
                lib = ctypes.CDLL(name)
            except OSError:
                continue
            p, s, i = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
            lib.app_indicator_new.restype = p
            lib.app_indicator_new.argtypes = [s, s, i]
            lib.app_indicator_set_status.argtypes = [p, i]
            lib.app_indicator_set_title.argtypes = [p, s]
            lib.app_indicator_set_menu.argtypes = [p, p]
            lib.app_indicator_set_label.argtypes = [p, s, s]
            lib.app_indicator_set_icon_full.argtypes = [p, s, s]
            self._lib = lib
            # The library prints a deprecation notice on every start; its
            # replacement is not installed by default, so drop just that line.
            GLib.log_set_handler(
                "libayatana-appindicator", GLib.LogLevelFlags.LEVEL_WARNING,
                lambda domain, level, message, _data: "deprecated" in message
                or GLib.log_default_handler(domain, level, message, None),
                None,
            )
            self._ptr = lib.app_indicator_new(APP_ID.encode(), icon.encode(), 0)
            lib.app_indicator_set_status(self._ptr, 1)
            lib.app_indicator_set_title(self._ptr, APP_NAME.encode())
            return
        raise RuntimeError(
            "No AppIndicator library found. Install it with:\n"
            "  sudo apt install gir1.2-ayatanaappindicator3-0.1"
        )

    def set_menu(self, menu):
        self._menu = menu  # keep it alive
        if self._ind:
            self._ind.set_menu(menu)
        else:
            # hash() of a PyGObject wrapper is the address of the C object
            self._lib.app_indicator_set_menu(self._ptr, hash(menu))

    def set_label(self, text):
        if self._ind:
            self._ind.set_label(text, "00:00")
        else:
            self._lib.app_indicator_set_label(self._ptr, text.encode(), b"00:00")

    def set_icon(self, icon):
        if self._ind:
            self._ind.set_icon_full(icon, APP_NAME)
        else:
            self._lib.app_indicator_set_icon_full(self._ptr, icon.encode(), APP_NAME.encode())


class IdleMonitor:
    """Seconds since the last keyboard/mouse activity, or 0 if unknown."""

    SOURCES = [
        ("org.gnome.Mutter.IdleMonitor", "/org/gnome/Mutter/IdleMonitor/Core",
         "org.gnome.Mutter.IdleMonitor", "GetIdletime"),
        ("org.freedesktop.ScreenSaver", "/org/freedesktop/ScreenSaver",
         "org.freedesktop.ScreenSaver", "GetSessionIdleTime"),
    ]

    def __init__(self):
        self.sources = list(self.SOURCES)
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            self.bus = None
            self.sources = []

    def seconds(self):
        while self.sources:
            name, path, iface, method = self.sources[0]
            try:
                reply = self.bus.call_sync(
                    name, path, iface, method, None, None,
                    Gio.DBusCallFlags.NONE, 300, None,
                )
                return reply.unpack()[0] / 1000
            except GLib.Error:
                self.sources.pop(0)  # not available on this desktop
        return 0


class PopupWindow(Gtk.Window):
    """Borderless always-on-top window that does not steal keyboard focus."""

    def __init__(self, corner, draggable=True):
        super().__init__(title=APP_NAME)
        self.corner = corner
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_keep_above(True)
        self.stick()
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_focus_on_map(False)
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        self.get_style_context().add_class("breaktime")
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.box.set_border_width(20)
        self.add(self.box)
        if draggable:
            # Drag anywhere on the background to move the window.
            self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
            self.connect("button-press-event", self._on_press)

    def _on_press(self, _widget, event):
        if event.button == 1:
            self.begin_move_drag(
                event.button, int(event.x_root), int(event.y_root), event.time
            )
        return True

    def popup(self, position=None):
        self.show_all()
        display = Gdk.Display.get_default()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        area = monitor.get_workarea()
        w, h = self.get_size()
        if position:
            self.move(*position)
        elif self.corner:
            self.move(area.x + area.width - w - 24, area.y + 24)
        else:
            self.move(area.x + (area.width - w) // 2, area.y + (area.height - h) // 2)


class WarningWindow(PopupWindow):
    def __init__(self, app):
        super().__init__(corner=True)
        title = Gtk.Label(label="Time for a break", xalign=0)
        title.get_style_context().add_class("breaktime-title")
        header = Gtk.Box(spacing=12)
        header.pack_start(title, True, True, 0)
        close = Gtk.Button.new_from_icon_name("window-close-symbolic", Gtk.IconSize.BUTTON)
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_tooltip_text("Hide (the countdown keeps running)")
        close.connect("clicked", lambda *_: self.hide())
        header.pack_end(close, False, False, 0)
        self.box.add(header)
        self.label = Gtk.Label(xalign=0)
        self.box.add(self.label)
        self.bar = Gtk.ProgressBar()
        self.box.add(self.bar)

        start = Gtk.Button(label="Take the break now")
        start.get_style_context().add_class("suggested-action")
        start.connect("clicked", lambda *_: app.start_break())
        self.box.add(start)

        row = Gtk.Box(spacing=6)
        self.spin = Gtk.SpinButton.new_with_range(1, 240, 1)
        self.spin.set_value(app.cfg["postpone_minutes"])
        postpone = Gtk.Button(label="Postpone for")
        postpone.connect("clicked", lambda *_: app.postpone(self.spin.get_value_as_int()))
        self.spin.connect("activate", lambda *_: app.postpone(self.spin.get_value_as_int()))
        row.pack_start(postpone, True, True, 0)
        row.pack_start(self.spin, False, False, 0)
        row.pack_start(Gtk.Label(label="min"), False, False, 0)
        self.box.add(row)

        skip = Gtk.Button(label="Skip this break")
        skip.connect("clicked", lambda *_: app.restart_timer())
        self.box.add(skip)

    def update(self, remaining):
        self.label.set_text(f"Break starts in {int(math.ceil(max(0, remaining)))} seconds")
        self.bar.set_fraction(min(1, max(0, remaining / WARNING_SECONDS)))


def make_overlay(window, alpha):
    """Turn a window into a see-through black sheet that swallows clicks."""
    screen = window.get_screen()
    visual = screen.get_rgba_visual()
    if not (visual and screen.is_composited()):
        alpha = 1  # no transparency available: fall back to solid black
    else:
        window.set_visual(visual)
    provider = Gtk.CssProvider()
    provider.load_from_data(
        f"window {{ background-color: rgba(0, 0, 0, {alpha:.2f}); }}".encode()
    )
    window.get_style_context().add_provider(
        provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1
    )
    window.set_decorated(False)
    window.set_keep_above(True)
    window.stick()
    window.set_skip_taskbar_hint(True)
    window.set_skip_pager_hint(True)
    window.set_type_hint(Gdk.WindowTypeHint.NORMAL)


class BreakWindow(PopupWindow):
    def __init__(self, app):
        super().__init__(corner=False, draggable=False)
        self.total = app.cfg["break_minutes"] * 60
        self.overlay = bool(app.cfg["overlay"])
        self.alpha = 1 - min(100, max(0, app.cfg["overlay_transparency"])) / 100
        self.sheets = []  # plain overlays on the other monitors
        self.seat = None  # set while we hold the keyboard
        self.connect("destroy", self._on_destroy)
        if self.overlay:
            self.get_style_context().remove_class("breaktime")
            self.box.get_style_context().add_class("breaktime-card")
            self.box.set_border_width(0)
            self.box.set_halign(Gtk.Align.CENTER)
            self.box.set_valign(Gtk.Align.CENTER)
            self.set_resizable(True)
            self.set_focus_on_map(True)
            make_overlay(self, self.alpha)
            # Swallow every key so nothing reaches the app underneath and
            # typing cannot press "End break" by accident.
            self.connect("key-press-event", lambda *_: True)
            self.connect("key-release-event", lambda *_: True)
            self.connect("notify::is-active", self._on_active_changed)
        else:
            self.box.set_border_width(40)
        title = Gtk.Label(label="Take a break")
        title.get_style_context().add_class("breaktime-title")
        self.box.add(title)
        self.box.add(Gtk.Label(label="Stand up, stretch, look at something far away."))
        self.clock = Gtk.Label()
        self.clock.get_style_context().add_class("breaktime-clock")
        self.box.add(self.clock)
        self.bar = Gtk.ProgressBar()
        self.bar.set_size_request(320, -1)
        self.box.add(self.bar)
        end = Gtk.Button(label="End break")
        end.set_halign(Gtk.Align.CENTER)
        end.connect("clicked", lambda *_: app.end_break(early=True))
        self.box.add(end)

    def popup(self, position=None):
        if not self.overlay:
            return super().popup(position)
        display = Gdk.Display.get_default()
        screen = self.get_screen()
        monitors = range(display.get_n_monitors())
        main = next((i for i in monitors if display.get_monitor(i).is_primary()), 0)
        for i in monitors:
            if i != main:
                sheet = Gtk.Window(title=APP_NAME)
                make_overlay(sheet, self.alpha)
                sheet.fullscreen_on_monitor(screen, i)
                sheet.show_all()
                self.sheets.append(sheet)
        self.fullscreen_on_monitor(screen, main)
        self.show_all()
        self.present()
        GLib.idle_add(self._grab_keyboard)

    def _grab_keyboard(self):
        if self.get_window():
            self.seat = Gdk.Display.get_default().get_default_seat()
            self.seat.grab(
                self.get_window(), Gdk.SeatCapabilities.KEYBOARD, True, None, None, None
            )
        return False

    def _on_active_changed(self, *_):
        # Something else took the focus (e.g. Alt+Tab): take it back.
        if not self.is_active() and self.get_visible():
            GLib.timeout_add(150, self._refocus)

    def _refocus(self):
        if self.get_window() and not self.is_active():
            self.present()
            self._grab_keyboard()
        return False

    def _on_destroy(self, *_):
        if self.seat:
            self.seat.ungrab()
        for sheet in self.sheets:
            sheet.destroy()
        self.sheets = []

    def update(self, remaining):
        self.clock.set_text(fmt_clock(remaining))
        self.bar.set_fraction(min(1, max(0, 1 - remaining / self.total)))


class SettingsWindow(Gtk.Window):
    def __init__(self, app):
        super().__init__(title=f"{APP_NAME} settings")
        self.app = app
        self.set_resizable(False)
        self.set_border_width(18)
        grid = Gtk.Grid(row_spacing=10, column_spacing=12)
        self.add(grid)
        cfg = app.cfg

        def spin_row(row, text, key, low, high):
            grid.attach(Gtk.Label(label=text, xalign=0), 0, row, 1, 1)
            spin = Gtk.SpinButton.new_with_range(low, high, 1)
            spin.set_value(cfg[key])
            spin.connect("value-changed", lambda s: app.set_option(key, s.get_value_as_int()))
            grid.attach(spin, 1, row, 1, 1)
            grid.attach(Gtk.Label(label="minutes", xalign=0), 2, row, 1, 1)

        def check_row(row, text, active, callback):
            check = Gtk.CheckButton(label=text)
            check.set_active(active)
            check.connect("toggled", lambda c: callback(c.get_active()))
            grid.attach(check, 0, row, 3, 1)

        spin_row(0, "Take a break every", "interval_minutes", 1, 600)
        spin_row(1, "Break length", "break_minutes", 1, 120)
        spin_row(2, "Default postpone", "postpone_minutes", 1, 240)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
        scale.set_value(cfg["overlay_transparency"])
        scale.set_value_pos(Gtk.PositionType.RIGHT)
        scale.set_size_request(160, -1)
        scale.set_sensitive(bool(cfg["overlay"]))
        scale.connect("value-changed",
                      lambda s: app.set_option("overlay_transparency", int(s.get_value())))
        scale_label = Gtk.Label(label="Overlay transparency (%)", xalign=0)
        scale_label.set_sensitive(bool(cfg["overlay"]))

        def set_overlay(enabled):
            app.set_option("overlay", enabled)
            scale.set_sensitive(enabled)
            scale_label.set_sensitive(enabled)

        check_row(3, f"Show a reminder window {WARNING_SECONDS} seconds before a break",
                  cfg["show_reminder"], lambda v: app.set_option("show_reminder", v))
        check_row(4, "Cover the whole screen during a break", cfg["overlay"], set_overlay)
        grid.attach(scale_label, 0, 5, 1, 1)
        grid.attach(scale, 1, 5, 2, 1)
        check_row(6, "Play a sound", cfg["sound"], lambda v: app.set_option("sound", v))
        check_row(7, "Show time left next to the tray icon", cfg["show_time_in_panel"],
                  lambda v: app.set_option("show_time_in_panel", v))
        check_row(8, "Start automatically on login", os.path.exists(AUTOSTART_PATH),
                  self.set_autostart)
        note = Gtk.Label(xalign=0, wrap=True, max_width_chars=44)
        note.set_markup(
            "<small>The timer resets when you have been away from the computer "
            "for more than twice the break length.</small>"
        )
        grid.attach(note, 0, 9, 3, 1)

    @staticmethod
    def set_autostart(enabled):
        if enabled:
            write_desktop_entry(AUTOSTART_PATH)
        elif os.path.exists(AUTOSTART_PATH):
            os.remove(AUTOSTART_PATH)


class BreakTime(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self.cfg = Config()
        self.tray = None
        self.state = "work"  # work | warn | break
        self.paused_left = None  # seconds left on the clock while paused
        self.away = False
        self.break_ended = None  # set after a break until the user is back
        self.deadline = 0
        self.window = None  # warning or break window
        self.warn_pos = None  # where the user last dragged the reminder
        self.settings = None
        self.status_item = None
        self.last_wall = time.time()

    # ---- lifecycle -------------------------------------------------------

    def do_startup(self):
        Gtk.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        if os.path.exists(ICON_PATH):
            Gtk.Window.set_default_icon_from_file(ICON_PATH)
        self.idle = IdleMonitor()
        self.tray = Tray("alarm-symbolic")
        self.build_menu()
        self.restart_timer()
        GLib.timeout_add_seconds(1, self.tick)
        self.hold()

    def do_activate(self):
        # Launched a second time: there is no main window, so show settings.
        if self.status_item and getattr(self, "_activated", False):
            self.show_settings()
        self._activated = True

    # ---- menu ------------------------------------------------------------

    def build_menu(self):
        menu = Gtk.Menu()

        def item(label, callback=None):
            it = Gtk.MenuItem(label=label)
            if callback:
                it.connect("activate", lambda *_: callback())
            menu.append(it)
            return it

        def choices(label, key, presets):
            sub = Gtk.Menu()
            group = None
            for value in sorted(set(presets) | {self.cfg[key]}):
                radio = Gtk.RadioMenuItem.new_with_label_from_widget(group, fmt_minutes(value))
                group = group or radio
                radio.set_active(value == self.cfg[key])
                radio.connect("toggled", self.on_choice, key, value)
                sub.append(radio)
            item(label).set_submenu(sub)

        self.status_item = item("")
        self.status_item.set_sensitive(False)
        menu.append(Gtk.SeparatorMenuItem())
        item("Take a break now", self.start_break)
        if not self.cfg["show_reminder"]:
            item(f"Postpone for {fmt_minutes(self.cfg['postpone_minutes'])}",
                 self.postpone_from_menu)
        item("Restart timer", self.restart_timer)
        self.pause_item = Gtk.CheckMenuItem(label="Pause reminders")
        self.pause_item.set_active(self.paused_left is not None)
        self.pause_item.connect("toggled", lambda it: self.set_paused(it.get_active()))
        menu.append(self.pause_item)
        menu.append(Gtk.SeparatorMenuItem())
        choices("Break every", "interval_minutes", INTERVAL_PRESETS)
        choices("Break length", "break_minutes", BREAK_PRESETS)
        item("Settings…", self.show_settings)
        menu.append(Gtk.SeparatorMenuItem())
        item("Quit", self.quit)
        menu.show_all()
        self._status_text = None
        self.tray.set_menu(menu)

    def on_choice(self, radio, key, value):
        if radio.get_active() and self.cfg[key] != value:
            self.set_option(key, value, rebuild=False)

    def show_settings(self):
        if not self.settings:
            self.settings = SettingsWindow(self)
            self.settings.connect("destroy", self._settings_closed)
        self.settings.show_all()
        self.settings.present()

    def _settings_closed(self, *_):
        self.settings = None
        self.build_menu()  # pick up custom values in the radio lists

    def set_option(self, key, value, rebuild=True):
        if self.cfg[key] == value:
            return
        self.cfg[key] = value
        self.cfg.save()
        if key == "interval_minutes" and self.state == "work":
            self.restart_timer()
        if key == "show_reminder":
            if not value and self.state == "warn":
                self._close_window()
            self.build_menu()  # adds or removes the Postpone item right away
        elif rebuild and not self.settings:
            self.build_menu()
        self.update_ui()

    # ---- timer -----------------------------------------------------------

    def _close_window(self):
        if self.window:
            if isinstance(self.window, WarningWindow) and self.window.get_visible():
                # Reopen the next reminder where the user left this one.
                self.warn_pos = tuple(self.window.get_position())
            self.window.destroy()
            self.window = None

    def _schedule(self, seconds):
        self._close_window()
        self.state = "work"
        self.break_ended = None
        if self.paused_left is not None:
            self.paused_left = seconds
        self.deadline = time.monotonic() + seconds
        self.update_ui()

    def restart_timer(self):
        self._schedule(self.cfg["interval_minutes"] * 60)

    def postpone(self, minutes):
        # The reminder comes back after the chosen minutes, then counts down.
        self._schedule(minutes * 60 + self.warning_lead())

    def postpone_from_menu(self):
        """Push the upcoming break back by the default postpone time."""
        extra = self.cfg["postpone_minutes"] * 60
        if self.state == "break":
            self._schedule(extra)
        elif self.paused_left is not None:
            self._schedule(self.paused_left + extra)
        else:
            self._schedule(max(0, self.deadline - time.monotonic()) + extra)

    def set_paused(self, paused):
        if paused == (self.paused_left is not None):
            return
        if paused:
            if self.state != "work":
                self.restart_timer()
            self.paused_left = max(0, self.deadline - time.monotonic())
        else:
            self.deadline = time.monotonic() + self.paused_left
            self.paused_left = None
        self.update_ui()

    def warning_lead(self):
        """How long before the break the reminder appears. The reminder runs
        during the last seconds of the interval, so with a 30 minute interval
        the break itself starts at exactly 30:00."""
        return min(WARNING_SECONDS, self.cfg["interval_minutes"] * 30)

    def start_warning(self):
        self.state = "warn"
        if self.cfg["show_reminder"]:
            self.window = WarningWindow(self)
            self.window.update(self.deadline - time.monotonic())
            self.window.popup(self.warn_pos)
        self.play("message")

    def start_break(self):
        if self.paused_left is not None:
            self.paused_left = None
            self.pause_item.set_active(False)
        self._close_window()
        self.state = "break"
        seconds = self.cfg["break_minutes"] * 60
        self.deadline = time.monotonic() + seconds
        self.window = BreakWindow(self)
        self.window.update(seconds)
        self.window.popup()
        self.update_ui()

    def end_break(self, early=False):
        if not early:
            self.play("complete")
        self.restart_timer()
        if not early:
            # Nobody may be at the desk yet: hold the clock until the first
            # key press or mouse movement. (Ending early is itself a click.)
            self.break_ended = time.monotonic()

    def tick(self):
        wall = time.time()
        gap, self.last_wall = wall - self.last_wall, wall
        if self.paused_left is not None:
            return True
        now = time.monotonic()
        if self.break_ended is not None:
            idle = self.idle.seconds()
            if idle < now - self.break_ended - 0.5:
                # There was input after the break ended: count from that moment.
                self._schedule(self.cfg["interval_minutes"] * 60 - idle)
            else:
                self.deadline = now + self.cfg["interval_minutes"] * 60
                self.update_ui()
                return True
        away_after = 2 * self.cfg["break_minutes"] * 60
        # A big jump in wall-clock time means the computer was suspended.
        suspended = gap > away_after
        idle = self.state != "break" and self.idle.seconds() >= away_after
        self.away = suspended or idle
        if self.away:
            # Keep the clock at zero until the user is back.
            self.restart_timer()
            return True

        left = self.deadline - now
        if self.state == "work" and left <= self.warning_lead():
            self.start_warning()
        elif self.state == "warn":
            if left <= 0:
                self.start_break()
            elif self.window:
                self.window.update(left)
        elif self.state == "break":
            if left <= 0:
                self.end_break()
            else:
                self.window.update(left)
        self.update_ui()
        return True

    # ---- presentation ----------------------------------------------------

    def update_ui(self):
        if not self.status_item:
            return
        left = max(0, self.deadline - time.monotonic())
        icon = "alarm-symbolic"
        if self.paused_left is not None:
            text, label, icon = "Paused", "", "media-playback-pause-symbolic"
        elif self.away:
            text, label = "You are away — timer reset", ""
        elif self.break_ended is not None:
            text, label = "Break over — timer starts when you are back", ""
        elif self.state == "warn":
            text, label = f"Break starts in {int(math.ceil(left))} s", fmt_clock(left)
        elif self.state == "break":
            text, label = f"On a break — {fmt_clock(left)} left", fmt_clock(left)
        else:
            minutes = int(math.ceil(left / 60))
            text, label = f"Next break in {minutes} min", f"{minutes}m"
        if not self.cfg["show_time_in_panel"]:
            label = ""
        state = (text, label, icon)
        if state != self._status_text:
            self._status_text = state
            self.status_item.set_label(text)
            self.tray.set_label(label)
            self.tray.set_icon(icon)

    def play(self, sound):
        if self.cfg["sound"]:
            try:
                subprocess.Popen(
                    ["canberra-gtk-play", "-i", sound],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except OSError:
                pass


def main():
    if "--install" in sys.argv:
        write_desktop_entry(LAUNCHER_PATH)
        print(f"Launcher written to {LAUNCHER_PATH}")
        if os.path.exists(AUTOSTART_PATH):  # keep start-on-login pointing here
            write_desktop_entry(AUTOSTART_PATH)
            print(f"Autostart entry updated at {AUTOSTART_PATH}")
        return 0
    try:
        return BreakTime().run([sys.argv[0]])
    except RuntimeError as err:
        print(err, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
