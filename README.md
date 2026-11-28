# BreakTime

<img src="breaktime.svg" width="96" align="right" alt="BreakTime icon">

A small Linux tray app that reminds you to take regular breaks. It lives in the
top bar, counts down to the next break, and gets out of the way when you are
not at the computer.

## What it does

- **Tray icon** with the minutes left until the next break and a menu to set
  how often breaks happen and how long they last.
- **60-second reminder** before each break. From the popup you can take the
  break now, postpone it for any number of minutes, or skip it. If you do
  nothing, the break starts when the countdown ends. The popup can be dragged
  out of the way or hidden with ×; hiding it does not stop the countdown.
  The window can be turned off in Settings; the tray icon still counts down
  the last 60 seconds and the tray menu gains a "Postpone" item.
- **Break screen** that covers the whole display with a see-through dark
  overlay and blocks mouse clicks and typing until the break is over (or you
  click "End break").
- **Away detection**: if there is no keyboard or mouse activity for more than
  twice the break length, or the computer was suspended that long, the timer
  resets and starts counting again when you are back.
- **Longer breaks are fine**: when a break ends, the next interval does not
  start until your first key press or mouse movement, so staying away longer
  does not eat into your working time.

## Requirements

- Python 3 with PyGObject and GTK 3 (`python3-gi`, `gir1.2-gtk-3.0`)
- An AppIndicator library (`libayatana-appindicator3-1`) and a desktop that
  shows tray icons. On GNOME this needs the AppIndicator extension, which
  Ubuntu enables by default.
- Optional: `canberra-gtk-play` (from `libcanberra-gtk3-module` or
  `gnome-session-canberra`) for sounds.

Developed and tested on Ubuntu 26.04 with GNOME on Wayland.

## Running

```bash
python3 breaktime.py
```

To add BreakTime to the application menu:

```bash
python3 breaktime.py --install
```

The menu entry points at the current location of `breaktime.py`, so run
`--install` again if you move the folder. To start BreakTime on login, tick
"Start automatically on login" in Settings.

Launching BreakTime while it is already running opens the Settings window.

## Tray menu

| Item | Effect |
| --- | --- |
| Take a break now | Starts a break immediately |
| Postpone for N min | Pushes the next break back by the default postpone time. Only shown when the reminder window is turned off |
| Restart timer | Starts counting a full interval from now |
| Pause reminders | Freezes the timer until unticked |
| Break every / Break length | Quick presets in minutes |
| Settings… | Custom values and the options below |

## Settings

| Setting | Default |
| --- | --- |
| Take a break every | 30 minutes |
| Break length | 3 minutes |
| Default postpone | 3 minutes |
| Show a reminder window 60 seconds before a break | on |
| Cover the whole screen during a break | on |
| Overlay transparency | 30 % (0 = solid black) |
| Play a sound | on |
| Show time left next to the tray icon | on |
| Start automatically on login | off |

Settings are stored in `~/.config/breaktime/config.json`.

## Limitations

- **System shortcuts are not blocked during a break.** Ordinary typing is
  swallowed, but GNOME handles Super and Alt+Tab before any app sees them.
- **The app runs through XWayland** on Wayland sessions, because native
  Wayland windows cannot place themselves in a screen corner or stay on top.
- **Away detection needs GNOME or KDE.** On other desktops the idle time is
  unknown and the timer only resets after a suspend.
