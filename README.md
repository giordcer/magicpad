# magicpad — make the Apple Magic Trackpad 2 feel like a Mac on Linux

A userspace driver for the Magic Trackpad 2 (Bluetooth or USB‑C). It runs on Wayland and X11
and was built for KDE Plasma 6 on Wayland. It gives you:

* **macOS's pointer acceleration curve.** This implements Apple's parametric curve
  (`IOHIPointing.cpp` in IOHIDFamily, with the `HIDAccelCurves` trackpad table). Slow moves stay
  precise and quick flicks cross the screen.
* **Smooth two-finger scrolling with momentum** in every app (Qt, GTK, Firefox, Chrome,
  Electron). The glide uses UIScrollView‑style exponential friction (0.998 per ms).
* Click with 1, 2 or 3 fingers for left, right or middle. Optional secondary‑click corner,
  optional pressure‑threshold click, optional force‑click action.
* Tap to click (1, 2 or 3 fingers), tap‑drag and drag‑lock.
* **Three‑finger drag**, like macOS Accessibility. It's off by default (preset `macos-3fd`).
* **Native KWin gestures still work**: 3/4‑finger swipes (desktop switch, Overview) and pinch
  to zoom go to KWin and apps through a virtual touchpad, so the 1:1 animated gestures still work.
* Palm, thumb and edge rejection, using touch size and pressure.
* **72 settings** in one commented TOML file. They apply **live** with no restart.
  There's a **GUI tuner with sliders** (`magicpad-tuner`), a CLI (`magicpadctl`) and presets.
* **Click feel like macOS System Settings:** `click.haptic` = light / medium / firm / off, and
  silent clicking.
* **Safe failure.** If magicpad stops or crashes, the kernel drops its exclusive grab and the
  stock driver takes over at once. Hold **5 fingers still for 2 s** to switch between magicpad
  and the stock driver.

## Screenshots

The tuner (`magicpad-tuner`): pointer tab with the live acceleration-curve plot, and the momentum tab.

| Pointer | Momentum |
|---|---|
| ![Tuner, pointer tab](docs/magicpad-tuner-pointer.png) | ![Tuner, momentum tab](docs/magicpad-tuner-momentum.png) |

## Why the stock setup feels "off"

| Symptom | Cause |
|---|---|
| Pointer feels sluggish or "floaty", flicks don't go far | libinput's touchpad profile ramps gently and is capped low. KWin 6.6 only offers *flat* or *adaptive* plus a single speed slider. libinput has had custom accel profiles since 1.23, but KWin doesn't expose them yet (MR !6937, unmerged). |
| Scrolling stops dead when you lift your fingers | libinput never makes momentum. Only toolkits that add their own (GTK4, Firefox) glide. Most Plasma/Qt apps don't. |
| No three‑finger drag | libinput ≥ 1.27 has it, but Plasma has no setting for it (KDE bug 433923). |
| Thumb or palm sets off scrolls and clicks | Generic heuristics. The MT2 quirk mostly turns libinput's size filter off (`AttrTouchSizeRange=20:10`). |

## Architecture (and why)

```
 Magic Trackpad 2 --hid-magicmouse--> /dev/input/eventN  (EVIOCGRAB: only magicpad sees it)
                                         |
                              magicpad daemon (Python, no deps)
          +------------------------------+-------------------------------+
   1 finger, clicks,               2-finger scroll                pinch, 3/4-finger swipes
   taps, 3-finger drag          (+ synthetic momentum)              (passed through)
          |                              |                               |
  uinput "magicpad pointer"      uinput "magicpad touchpad" <------------+
  (REL mouse, flat accel)         (virtual multitouch pad)
          +------------------ libinput -> KWin -> apps ------------------+
```

* A full userspace pointer driver would give total control, but it loses KWin's animated touchpad
  gestures. Plain libinput tweaks can't add momentum or Apple's curve on KWin 6.6. The **hybrid**
  gets both: magicpad does the parts that need to feel like a Mac. Gestures and scrolling still
  reach libinput/KWin as *real touchpad gestures*, so apps get pixel‑precise "finger" scrolling,
  pinch and swipe.
* **Scroll momentum is made by moving two synthetic fingers on the virtual touchpad**, with
  exponentially decaying speed after you lift. Every app therefore sees one continuous finger
  scroll, and apps with their own kinetic scrolling don't double the glide. If you touch the pad
  to stop the glide, the virtual fingers are held still briefly before lifting, so GTK and Firefox
  don't start a fling of their own.
* magicpad sets KWin up for its virtual devices over D‑Bus: flat acceleration on the virtual
  pointer (so the curve isn't applied twice), and no tap or natural‑scroll flip on the virtual
  touchpad (magicpad applies natural scrolling itself). KWin saves these as `[Libinput][4617][...][magicpad ...]`
  groups in `~/.config/kcminputrc`, and the uninstaller removes exactly those groups.
* Pure Python 3.11+ standard library with its own evdev/uinput ioctl bindings, so there's no
  python‑evdev and nothing to compile. The tuner uses PyQt6, which Ubuntu/KDE already ships.

## Requirements

* Linux with Python 3.11+ (standard library only; the daemon has no pip dependencies)
* The kernel `hid_magicmouse` driver (in every mainstream kernel) and `/dev/uinput`
* systemd user session (the service is a `systemd --user` unit)
* KDE Plasma 6 on Wayland is the tested target. Other desktops should work for pointer,
  scrolling and clicks, but the KWin-specific D-Bus setup is skipped there.
* PyQt6 for the GUI tuner only (shipped by Ubuntu/KDE; e.g. `python3-pyqt6`)

## Install

```bash
mkdir -p ~/Applications && cd ~/Applications
git clone https://github.com/giordcer/magicpad.git
cd magicpad                     # ~/Applications/magicpad
./install.sh                    # user part: ~/.local, systemd --user service, config (no root)
sudo ./install.sh --system      # one time: udev rule (seat 'uaccess' ACL for the trackpad + /dev/uinput)
                                #           and load hid_magicmouse at boot
```

Then use the trackpad. magicpad hot‑plugs: it scans every second and attaches when the trackpad
connects or reconnects (Bluetooth or USB‑C), with no restart needed.

Files installed:

* `~/.local/share/magicpad/magicpad/`: the program. Backups of `kcminputrc` go in `~/.local/share/magicpad/backup/`.
* `~/.local/bin/magicpadctl`, `magicpad-tuner`, `magicpad-daemon`
* `~/.config/systemd/user/magicpad.service` (enabled, `WantedBy=graphical-session.target`)
* `~/.local/share/applications/magicpad-tuner.desktop` ("Magic Trackpad Tuner" in the app menu)
* `~/.config/magicpad/config.toml`: your settings
* Root part only: `/etc/udev/rules.d/70-magicpad.rules`, `/etc/modules-load.d/magicpad.conf`

## Click feel (haptics) and force click

* **Click feel:** `click.haptic` = light / medium / firm / off / custom / unchanged, plus `click.silent`.
  magicpad writes the same two feature reports macOS's Click slider writes: 0x22 for press and 0x23 for release
  (over Bluetooth they're wrapped in report 0xF2). It writes them to the trackpad's hidraw node each time the
  trackpad connects and whenever you change the setting. It never writes any other report. Sources:
  mwyborski/Linux-Magic-Trackpad-2-Driver issue #28 (dos1's capture of the macOS values), dos1's hid-magicmouse
  fork, and Christian Fressl's 2026 LKML patch "HID: magicmouse: add haptic click configuration for Magic Trackpad 2".
  This needs the hidraw lines of the udev rule (`sudo ~/Applications/magicpad/install.sh --system`).
* **Force-click haptics (the second "thunk"):** `click.force_haptic`
  * `pulse` (default): the trackpad keeps clicking by itself, exactly as before. When you press through the force
    threshold, magicpad fires one haptic pulse (output report 0x53, the trackpad's one-shot actuator report;
    over Bluetooth wrapped in 0xF2). `click.force_release_pulse = true` adds a light tick when you ease off.
  * **Strength:** `click.force_strength` (0-100 %, default 60) is the one control you need: the slider with a
    **Try** button in the tuner's Click tab, or `magicpadctl set click.force_strength 45`. Preview without
    saving: `magicpadctl pulse force --strength 45`. Mapping: 0 = no pulse; 1-100 % scales the pulse's strength
    bytes A/B/C linearly from a tick-level floor (12/04/04 hex) to the hard cap (3F/26/26, the published force
    pulse), always in the force waveform shape. 60 % = 2D/18/18.
  * **Precedence:** `force_strength` always sets the strength. `click.force_pulse` (advanced) only picks the waveform
    shape: `strength` (default) = force shape, or the tick / click / release / force preset's shape. The one exception
    is `force_pulse = "custom"`, which sends the raw `force_pulse_custom` bytes [A, B, C] (in `force_pulse_shape`)
    and ignores `force_strength`.
  * `hostclick`: like macOS, magicpad decides **both** clicks from pressure and plays a pulse for each
    (`host_press_pressure`, `host_release_pressure`, `host_click_strength` (0-100 %, default 15, about the stock
    medium click; same mapping in the click waveform shape), `host_release_pulse`; the deep click uses
    the force settings below). magicpad sends feature report 0x21 = 1 to switch the trackpad's own clicking off,
    and 0x21 = 0 to switch it back on when it stops, pauses (`magicpadctl pause` or the 5-finger hold), crashes
    (Python `atexit` and `finally`), is killed (systemd `ExecStopPost` runs `magicpadctl restore-click`), hangs
    (an in-process watchdog after `click.watchdog_s`, and systemd `WatchdogSec`), or when you switch the setting
    back. **Fallback:** if clicks ever go dead, run `magicpadctl restore-click --force`, or switch the trackpad off
    and on (or re-connect it). The trackpad comes back in normal clicking mode after a power cycle.
  * `off`: no pulse.
  * Try pulses by hand: `magicpadctl pulse tick|click|release|force` or `magicpadctl pulse custom 0x30 0x1e 0x1e
    --shape force` (add `--dry-run` to print the bytes only), or the pulse buttons in the tuner.
  * Safety: every pulse is clamped byte by byte to the strongest published pulse
    (`F2 53 01 3F 96 02 26 24 30 06 01 26 18 64 18`), the fixed bytes can't be changed, and pulses are rate
    limited (at most one every 35 ms). The byte values come from the nexustar and Suyurov hid-magicmouse forks
    (MT2 over Bluetooth) and Fressl's LKML patch (0x53 on the 2024 model). magicpad's code is independent.
* **Force click:** after the click, press harder. With `force_mode = "relative"` (the default), it fires once
  pressure rises `force_delta` (45) above the pressure at the moment of the click. `force_click` can be middle
  (default), right, double, back, forward, or `key:<combo>` (e.g. `key:meta+w` for Overview).
  To watch it live, run `magicpadctl monitor`: it shows the pressure bar, the "force at" threshold, and click and
  FORCE CLICK events.

## Smooth scrolling on high-refresh monitors

The Magic Trackpad 2 sends a touch report about 90 times a second over Bluetooth. A 144 Hz monitor draws 144 frames
a second, so if every report became one scroll event, about a third of the frames would show no new scroll
position and the scroll would look like it runs at a low frame rate (Bluetooth batching makes it worse). macOS
avoids this by resampling. magicpad now does the same:

* `scroll.output_hz` (default 240; 0 = off) spreads each report's distance over the time until the next report
  and emits fresh scroll at this rate, for finger scrolling and for momentum (`momentum.rate_hz` = 0 follows it).
  Set it at or above your monitor's refresh rate. Cost: about one report interval (~11 ms) of extra latency; no
  distance is lost or added. `magicpadctl set scroll.output_hz 0` gives the old behaviour.
* The virtual touchpad now has 400 units/mm instead of 40: libinput turns whole device units into scroll pixels,
  and with `scroll.speed` below 1 the old 1/40 mm steps made small scrolls uneven.
* `magicpadctl rate` measures the trackpad's own report rate and Bluetooth jitter while you scroll.
* USB: plugging in the cable removes Bluetooth jitter and batching, but the sensor itself still reports at about the
  same rate on the Magic Trackpad 2 (the 2024 USB-C model can report faster), so the resampler stays useful on USB.
* Apps matter too: use a Wayland build. Firefox: `about:support` should say Window Protocol "wayland" (otherwise
  start it with `MOZ_ENABLE_WAYLAND=1`), and keep `general.smoothScroll` on. Chrome/Chromium/Electron: `chrome://flags`
  "Preferred Ozone platform" = Wayland (or `--ozone-platform=wayland`) and "Smooth Scrolling" enabled. XWayland apps
  never get pixel-smooth touchpad scrolling or the monitor's full refresh rate.
* Check the monitor really runs at its top rate: `kscreen-doctor -o` (the mode marked with * is active).

## Tuning

* **GUI:** run `magicpad-tuner` (or open *Magic Trackpad Tuner* from the menu). It has tabs of
  sliders, a live plot of the acceleration curve against libinput's, a preset picker, and a
  scroll test area. Every change applies within about 0.5 s.
* **CLI:**
  ```bash
  magicpadctl list                         # every setting, current value, what it does
  magicpadctl set pointer.macos_tracking_speed 2.0
  magicpadctl set momentum.friction 0.996  # shorter glide
  magicpadctl preset macos-3fd             # macos | macos-3fd | precise | fast | linear | libinput
  magicpadctl curve                        # table of pointer gain / scroll gain / glide distance
  magicpadctl status | doctor | pause | edit | reset
  magicpadctl haptic firm                  # light | medium | firm | off | custom | unchanged
  magicpadctl haptic light --silent true   # silent clicking
  magicpadctl monitor                      # live pressure bar, clicks and FORCE CLICK events
  ```
* **Suggested order:** (1) `pointer.macos_tracking_speed` and `pointer.speed` until slow, careful
  moves feel right. (2) `pointer.macos_input_scale` sets how soon acceleration kicks in.
  (3) `scroll.speed` and `momentum.friction` / `momentum.gain`. (4) Tap and click timings.
* **A/B test:** `magicpadctl pause` (or the 5‑finger hold) switches to the stock driver
  instantly, and the same command switches back.

## All settings (defaults)
<!-- settings:begin -->

**[pointer]**

| setting | default | range / choices | what it does |
|---|---|---|---|
| `curve` | `"macos"` | macos / linear / libinput / custom | Acceleration curve: macos / linear / libinput / custom |
| `speed` | `1.0` | 0.1 - 5 | Overall pointer speed multiplier (applies to every curve) |
| `macos_tracking_speed` | `1.5` | 0 - 3 | macOS 'Tracking speed' index 0..3 (Apple's parametric curve table; higher = more acceleration) |
| `macos_input_scale` | `0.35` | 0.1 - 1.5 | Converts real finger speed into Apple's curve input units (Apple measures per ~67 Hz report). Lower = acceleration kicks in later |
| `px_per_inch` | `96.0` | 40 - 300 | macOS curve output scale: pixels per output inch (Apple uses 96; raise on high-res screens) |
| `linear_px_per_mm` | `8.0` | 1 - 40 | Linear curve: pixels per mm of finger travel |
| `libinput_accel` | `0.0` | -1 - 1 | libinput-like curve: speed setting -1..1 (approximation) |
| `custom_points` | `[[0, 0], [20, 80], [60, 500], [150, 2200], [400, 7000]]` |  | Custom curve: [[finger mm/s, cursor px/s], ...] linearly interpolated, extrapolated with last slope |
| `smoothing` | `0.0` | 0 - 0.9 | Motion smoothing (EMA weight of previous delta, 0 = off, adds latency) |
| `deadzone_mm` | `0.0` | 0 - 2 | Ignore finger jitter smaller than this when a finger starts moving |
| `speed_window_ms` | `24` | 8 - 80 | Window used to estimate finger speed for acceleration |
| `after_gesture_lock` | `true` |  | After a multi-finger gesture, ignore the last remaining finger until it lifts (prevents cursor jumps) |

**[scroll]**

| setting | default | range / choices | what it does |
|---|---|---|---|
| `mode` | `"touchpad"` | touchpad / wheel / passthrough | touchpad = smooth finger scrolling via a virtual touchpad (best in Qt/GTK/Firefox) + magicpad momentum; wheel = hi-res wheel events from the virtual mouse; passthrough = stock libinput scrolling (no magicpad momentum) |
| `speed` | `1.0` | 0.1 - 5 | Scroll speed multiplier |
| `output_hz` | `240` | 0 - 480 | Scroll output rate. The trackpad reports about 90 times a second; magicpad spreads each report over time and emits at this rate so every frame of a high-refresh monitor gets fresh scroll (set it at or above your monitor's refresh rate). 0 = off: one event per trackpad report (adds no latency, looks choppier) |
| `natural` | `true` |  | Natural (content follows fingers, like macOS default) scrolling |
| `horizontal` | `true` |  | Allow horizontal scrolling |
| `acceleration` | `0.6` | 0 - 3 | Scroll acceleration amount (0 = linear) |
| `accel_ref_mm_s` | `120.0` | 20 - 500 | Finger speed (mm/s) at which scroll gain reaches 1+acceleration |
| `max_gain` | `4.0` | 1 - 10 | Upper limit of scroll acceleration gain |
| `start_mm` | `0.8` | 0.2 - 5 | Two-finger travel before scrolling/pinch is decided |
| `axis_lock` | `2.0` | 0 - 10 | Snap to one axis when movement along it is this many times larger (0 = off; wheel mode) |
| `wheel_units_per_mm` | `14.0` | 1 - 120 | Wheel mode: hi-res wheel units (120 = one notch) per mm |

**[momentum]**

| setting | default | range / choices | what it does |
|---|---|---|---|
| `enabled` | `true` |  | Inertial (momentum) scrolling after lifting your fingers |
| `friction` | `0.998` | 0.98 - 0.9995 | Velocity kept per millisecond (UIScrollView 'normal' = 0.998, 'fast' = 0.99) |
| `gain` | `1.0` | 0.2 - 3 | Initial momentum velocity multiplier |
| `min_speed_mm_s` | `50.0` | 5 - 400 | Minimum lift-off speed that starts momentum |
| `stop_speed_mm_s` | `5.0` | 0.5 - 50 | Momentum ends below this speed |
| `max_ms` | `4000` | 200 - 10000 | Momentum hard time limit |
| `release_window_ms` | `50` | 10 - 300 | If fingers paused this long before lifting, no momentum |
| `stop_hold_ms` | `160` | 0 - 400 | Touchpad mode: when you touch to stop momentum, hold the virtual fingers still this long so apps see zero velocity |
| `rate_hz` | `0` | 0 - 480 | Momentum event rate (0 = same as scroll.output_hz, or 120 if that is 0) |

**[click]**

| setting | default | range / choices | what it does |
|---|---|---|---|
| `source` | `"button"` | button / pressure / both | button = the pad's own physical click; pressure = click from pressure threshold; both |
| `clickfinger` | `true` |  | Click with 2 fingers = right, 3 fingers = middle (macOS secondary click) |
| `secondary_corner` | `"none"` | none / bottom-right / bottom-left | Right click by clicking in a corner instead/as well |
| `corner_pct` | `20.0` | 5 - 50 | Corner size, % of pad width/height |
| `press_pressure` | `110` | 10 - 253 | pressure/both: pressure (0-253) that triggers a click |
| `release_pressure` | `70` | 0 - 253 | pressure/both: pressure below which the click releases |
| `force_click` | `"middle"` | none / middle / right / double / back / forward | Action when you press harder after clicking (macOS 'force click'): a button, 'double', or a key combo like key:meta+w / key:ctrl+c / key:f12 |
| `force_mode` | `"relative"` | relative / absolute | relative = force click when pressure rises force_delta above the pressure at the moment you clicked; absolute = when pressure reaches force_pressure |
| `force_delta` | `45` | 10 - 200 | relative mode: extra pressure (0-253 scale) needed after the click |
| `force_pressure` | `200` | 50 - 253 | absolute mode: pressure (0-253) that counts as a force click |
| `force_release_left` | `true` |  | Release the left button before the force action (avoids drag/selection side effects) |
| `haptic` | `"medium"` | unchanged / light / medium / firm / off / custom | Click feel written to the trackpad firmware (like macOS Click: light/medium/firm); off = no haptic; custom = haptic_*_custom; unchanged = never write |
| `silent` | `false` |  | Silent clicking (macOS 'Silent clicking': keep the tap feel, drop most of the sound) |
| `haptic_click_custom` | `[23, 6, 6]` |  | custom: press feedback bytes [A, B, C] (A <= 48, B/C <= 12; macOS firm = [30, 8, 8]) |
| `haptic_release_custom` | `[20, 0, 0]` |  | custom: release feedback bytes [A, B, C] |
| `force_haptic` | `"pulse"` | off / pulse / hostclick | Force-click haptic (the macOS second 'thunk'): off; pulse = keep the trackpad's own click and fire one pulse at the force threshold; hostclick = magicpad makes both clicks from pressure (trackpad's own clicking switched off while magicpad runs, restored on exit/pause) |
| `force_strength` | `60` | 0 - 100 | Force-click haptic strength, % (0 = no pulse, 1 = tick-level, 100 = strongest allowed). Applies unless force_pulse = custom |
| `force_pulse` | `"strength"` | strength / tick / click / release / force / custom | Advanced: waveform shape of the force pulse, played at force_strength. strength (default) = force shape; tick / click / release / force = that preset's shape; custom = raw force_pulse_custom bytes (ignores force_strength) |
| `force_pulse_custom` | `[48, 30, 30]` |  | custom force pulse strength [A, B, C] (capped at the force preset 63, 38, 38) |
| `force_pulse_shape` | `"force"` | tick / click / release / force | custom force pulse: waveform shape borrowed from this preset |
| `force_release_pulse` | `false` |  | Also play a light pulse when you ease off a force click |
| `force_hysteresis` | `30` | 5 - 100 | Force click re-arms when pressure drops this far below the threshold |
| `host_press_pressure` | `80` | 20 - 200 | hostclick: pressure (0-253) that makes a click |
| `host_release_pressure` | `45` | 5 - 180 | hostclick: pressure below which the click releases |
| `host_click_strength` | `15` | 0 - 100 | hostclick: normal-click haptic strength, % (0 = none; about 15 feels like the stock medium click). Used when host_click_pulse = strength (the default) |
| `host_click_pulse` | `"strength"` | strength / off / tick / click / release / force | hostclick: pulse played on click (strength = click-shaped pulse at host_click_strength) |
| `host_release_pulse` | `"release"` | off / tick / click / release / force | hostclick: pulse played on release |
| `watchdog_s` | `2.0` | 0.5 - 10 | hostclick: restore the trackpad's own clicking if magicpad stalls this long |

**[tap]**

| setting | default | range / choices | what it does |
|---|---|---|---|
| `enabled` | `true` |  | Tap to click |
| `max_time_ms` | `180` | 60 - 400 | Longest touch that still counts as a tap |
| `max_move_mm` | `1.5` | 0.2 - 6 | Max finger travel during a tap |
| `two_finger` | `"right"` | right / middle / none | Two-finger tap |
| `three_finger` | `"middle"` | middle / right / none | Three-finger tap |
| `drag` | `false` |  | Tap then touch again quickly and move = drag (adds release delay to taps) |
| `drag_window_ms` | `200` | 80 - 500 | Time after a tap to start a tap-drag |
| `drag_lock` | `false` |  | Keep the drag held briefly after lifting so you can reposition |
| `drag_lock_ms` | `600` | 100 - 2000 | Drag lock timeout |

**[three_finger_drag]**

| setting | default | range / choices | what it does |
|---|---|---|---|
| `enabled` | `false` |  | macOS 'three finger drag'. When on, 3-finger swipes stop reaching KWin (use 4-finger gestures) |
| `release_delay_ms` | `300` | 0 - 1500 | Grace time after lifting before the drag releases |
| `speed` | `1.0` | 0.2 - 3 | Pointer speed multiplier while 3-finger dragging |

**[gestures]**

| setting | default | range / choices | what it does |
|---|---|---|---|
| `pinch` | `true` |  | Pass two-finger pinch/rotate to apps (zoom) via the virtual touchpad |
| `pinch_start_mm` | `2.5` | 0.5 - 10 | Finger-spread change that classifies two fingers as a pinch |
| `swipe_passthrough` | `true` |  | Pass 3/4-finger swipes to KWin (workspace switch, overview) |
| `five_finger_pause` | `true` |  | Hold 5 fingers still for 2 s to toggle magicpad off/on (stock driver) |

**[palm]**

| setting | default | range / choices | what it does |
|---|---|---|---|
| `size_threshold` | `900` | 100 - 1020 | Touch size (ABS_MT_TOUCH_MAJOR, 0-1020) above which a touch is a palm |
| `pressure_threshold` | `190` | 50 - 253 | Pressure above which a *resting, non-clicking* touch is a palm |
| `thumb_size_threshold` | `800` | 100 - 1020 | Touch size that marks a resting thumb (ignored while other fingers act) |
| `thumb_zone_mm` | `15.0` | 0 - 40 | Bottom band where a resting finger is treated as a thumb |
| `edge_mm` | `0.0` | 0 - 20 | Ignore touches that start this close to the left/right edges until they move inward |
| `min_pressure` | `0` | 0 - 100 | Ignore touches lighter than this pressure (0 = off) |

**[device]**

| setting | default | range / choices | what it does |
|---|---|---|---|
| `match_names` | `["Apple Inc. Magic Trackpad*", "Magic Trackpad*"]` |  | evdev device name globs to take over |
| `grab` | `true` |  | Exclusively grab the trackpad (false = observe only, for debugging) |
| `kwin_integration` | `true` |  | Configure the virtual devices in KWin over D-Bus (flat accel, no double natural scroll) |
| `log_level` | `"info"` | debug / info / warning | Logging verbosity |
<!-- settings:end -->

## Presets

| preset | changes |
|---|---|
| `macos` | defaults |
| `macos-3fd` | three‑finger drag on (3‑finger swipes then go to the drag; use 4 fingers for KWin) |
| `precise` | lower tracking speed, less scroll acceleration, shorter glide |
| `fast` | higher tracking speed and scroll speed |
| `linear` | no pointer acceleration (constant px/mm), linear scrolling |
| `libinput` | libinput‑like curve, stock scrolling, no momentum (for comparison) |

## Tests

```bash
python3 -m unittest discover -s tests -v
```
58 tests. The math covers the Apple curve's continuity, monotonicity and table interpolation;
momentum closed form and tick‑rate independence; and config round trips. The end‑to‑end tests
**replay synthetic raw MT2 evdev streams**, using the kernel's exact ABS ranges, through the
daemon's parser and the engine: pointer, acceleration, palm/thumb/edge, taps, clickfinger,
pressure/force click, tap‑drag, scroll direction, momentum, stopping momentum, wheel mode, pinch,
swipes, three‑finger drag, the 5‑finger pause, and a randomized fuzz run that checks no button or
virtual finger is ever left stuck. `magicpadctl record` captures real event streams for replay.

## Known limitations

* The macOS curve follows Apple's published algorithm and table, but macOS's real input units (report rate,
  device resolution, points versus pixels) differ from Linux's. `macos_input_scale` and
  `px_per_inch` bridge that gap and are meant to be tuned by feel. It is *not* a bit‑exact clone
  of a current Mac.
* Force-click pulses use community-published byte values, not a capture of what macOS plays for
  its deep click, so the feel is close to a Mac but not identical. The `hostclick` mode adds a
  little Bluetooth latency to every click.
* Pulses and host-click mode are tested on the MT2 over Bluetooth only; USB is implemented
  (same report on the interface that declares 0x53) but untested.
* Force click is approximate: the kernel reports per‑touch pressure from 0 to 253, not Apple's
  force stages. Tune `click.force_delta` to taste.
* Haptic settings and pulses are skipped for the 2024 USB‑C model over Bluetooth, which has no
  documented haptic report framing.
* In `touchpad` scroll mode, a very long continuous scroll (over about 390 mm of virtual finger
  travel) makes one tiny re‑anchor of the virtual fingers.
* With three‑finger drag on, 3‑finger KWin swipes are used for dragging (as on a Mac). Set KWin
  gestures to 4 fingers.
* Python adds roughly 1 ms of processing per report. The MT2 reports at about 90 Hz over Bluetooth,
  so this isn't noticeable.
* Gestures are passed to KWin after magicpad classifies them, so they start about 1–2 mm later
  than stock.
* While magicpad is running, KDE's *Touchpad* settings page shows "magicpad touchpad". The real
  trackpad's settings there have no effect while it's grabbed; use the tuner instead.

## Uninstall

```bash
./uninstall.sh            # stops and removes the service, binaries and KWin groups; keeps config + backups
./uninstall.sh --purge    # also deletes ~/.config/magicpad
sudo ./uninstall.sh --system   # removes the udev rule and modules-load entry
```
The stock driver works again as soon as the service stops.

## Credits and prior art

magicpad builds on work by others:

* [mwyborski/Linux-Magic-Trackpad-2-Driver](https://github.com/mwyborski/Linux-Magic-Trackpad-2-Driver):
  the earlier Magic Trackpad 2 kernel driver, now merged into Linux's `hid-magicmouse`. Its
  [issue #28](https://github.com/mwyborski/Linux-Magic-Trackpad-2-Driver/issues/28) documents the
  haptic click values captured from macOS.
* [dos1's fork of Linux-Magic-Trackpad-2-Driver](https://github.com/dos1/Linux-Magic-Trackpad-2-Driver):
  haptic click-strength and silent-clicking support.
* [nexustar/linux-hid-magicmouse](https://github.com/nexustar/linux-hid-magicmouse) and
  [Suyurov/linux-magic-trackpad2-suite](https://github.com/Suyurov/linux-magic-trackpad2-suite) (GPL kernel
  forks): the published 0x53 pulse bytes and the 0x21 host-click switch for the MT2. Only the byte values
  (facts) are used; no code.
* [AsahiLinux PR #573](https://github.com/AsahiLinux/linux/pull/573): the same host-click/play scheme on
  Apple Silicon MacBook trackpads.
* [Christian Fressl, "[PATCH v2] HID: magicmouse: add haptic click configuration for Magic Trackpad 2"](https://lkml.iu.edu/hypermail/linux/kernel/2605.1/13417.html) (LKML, May 2026).
* [Apple IOHIDFamily](https://github.com/apple-oss-distributions/IOHIDFamily) (APSL-2.0): the
  parametric pointer acceleration curve. magicpad's implementation was written independently from
  the published curve definition.
* [imbushuo/mac-precision-touchpad](https://github.com/imbushuo/mac-precision-touchpad): the
  Windows driver for Apple trackpads.
* `mtrack`, the older X11 multitouch driver, for the idea of a tunable userspace touchpad driver.

No code from these projects is included in magicpad.

## Sources

* Apple IOHIDFamily `IOHIPointing.cpp` (PACurvesSetupAccelParams / PACurvesGetAccelerationMultiplier): https://github.com/apple-oss-distributions/IOHIDFamily/blob/c56e1c1b2469d9956a585cc2518c8f0c51b5809d/IOHIDSystem/IOHIPointing.cpp
* Trackpad `HIDAccelCurves` table (as mirrored in VoodooI2CHID): https://github.com/VoodooI2C/VoodooI2CHID/blob/master/VoodooI2CHID/Info.plist
* Linux `hid-magicmouse.c` (MT2 ranges and resolution, pressure 0–253): https://github.com/torvalds/linux/blob/master/drivers/hid/hid-magicmouse.c
* libinput Apple quirks: https://gitlab.freedesktop.org/libinput/libinput/-/blob/main/quirks/50-system-apple.quirks
* libinput custom acceleration: http://who-t.blogspot.com/2023/01/libinput-and-custom-pointer.html
* KWin custom‑accel MR (not in 6.6): https://invent.kde.org/plasma/kwin/-/merge_requests/6937
* libinput three‑finger drag: https://wayland.freedesktop.org/libinput/doc/latest/drag-3fg.html and KDE bug 433923
* UIScrollView.DecelerationRate.normal (0.998/ms): https://developer.apple.com/documentation/uikit/uiscrollview/decelerationrate-swift.struct

## License

[MIT](LICENSE) © 2026 Gio Cerutti.
