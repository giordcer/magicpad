"""Config schema, defaults, presets, TOML load + comment-preserving edits."""
from __future__ import annotations

import fnmatch
import os
import re
import tomllib
from dataclasses import dataclass, field
from typing import Any

CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "magicpad")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.toml")


@dataclass
class Opt:
    section: str
    key: str
    default: Any
    help: str
    lo: float | None = None
    hi: float | None = None
    step: float | None = None
    choices: tuple | None = None
    advanced: bool = False
    free_prefix: str | None = None   # also accept any string starting with this (e.g. "key:")


S: list[Opt] = [
    # ---------------- pointer ----------------
    Opt("pointer", "curve", "macos", "Acceleration curve: macos | linear | libinput | custom",
        choices=("macos", "linear", "libinput", "custom")),
    Opt("pointer", "speed", 1.0, "Overall pointer speed multiplier (applies to every curve)", 0.1, 5.0, 0.05),
    Opt("pointer", "macos_tracking_speed", 1.5,
        "macOS 'Tracking speed' index 0..3 (Apple's parametric curve table; higher = more acceleration)", 0.0, 3.0, 0.05),
    Opt("pointer", "macos_input_scale", 0.35,
        "Converts real finger speed into Apple's curve input units (Apple measures per ~67 Hz report). "
        "Lower = acceleration kicks in later", 0.1, 1.5, 0.01),
    Opt("pointer", "px_per_inch", 96.0,
        "macOS curve output scale: pixels per output inch (Apple uses 96; raise on high-res screens)", 40.0, 300.0, 1.0),
    Opt("pointer", "linear_px_per_mm", 8.0, "Linear curve: pixels per mm of finger travel", 1.0, 40.0, 0.5),
    Opt("pointer", "libinput_accel", 0.0, "libinput-like curve: speed setting -1..1 (approximation)", -1.0, 1.0, 0.05),
    Opt("pointer", "custom_points", [[0, 0], [20, 80], [60, 500], [150, 2200], [400, 7000]],
        "Custom curve: [[finger mm/s, cursor px/s], ...] linearly interpolated, extrapolated with last slope"),
    Opt("pointer", "smoothing", 0.0, "Motion smoothing (EMA weight of previous delta, 0 = off, adds latency)", 0.0, 0.9, 0.05),
    Opt("pointer", "deadzone_mm", 0.0, "Ignore finger jitter smaller than this when a finger starts moving", 0.0, 2.0, 0.05),
    Opt("pointer", "speed_window_ms", 24, "Window used to estimate finger speed for acceleration", 8, 80, 2, advanced=True),
    Opt("pointer", "after_gesture_lock", True,
        "After a multi-finger gesture, ignore the last remaining finger until it lifts (prevents cursor jumps)"),
    # ---------------- scroll ----------------
    Opt("scroll", "mode", "touchpad",
        "touchpad = smooth finger scrolling via a virtual touchpad (best in Qt/GTK/Firefox) + magicpad momentum; "
        "wheel = hi-res wheel events from the virtual mouse; passthrough = stock libinput scrolling (no magicpad momentum)",
        choices=("touchpad", "wheel", "passthrough")),
    Opt("scroll", "speed", 1.0, "Scroll speed multiplier", 0.1, 5.0, 0.05),
    Opt("scroll", "output_hz", 240,
        "Scroll output rate. The trackpad reports about 90 times a second; magicpad spreads each report over time "
        "and emits at this rate so every frame of a high-refresh monitor gets fresh scroll (set it at or above your "
        "monitor's refresh rate). 0 = off: one event per trackpad report (adds no latency, looks choppier)",
        0, 480, 10),
    Opt("scroll", "natural", True, "Natural (content follows fingers, like macOS default) scrolling"),
    Opt("scroll", "horizontal", True, "Allow horizontal scrolling"),
    Opt("scroll", "acceleration", 0.6, "Scroll acceleration amount (0 = linear)", 0.0, 3.0, 0.05),
    Opt("scroll", "accel_ref_mm_s", 120.0, "Finger speed (mm/s) at which scroll gain reaches 1+acceleration", 20.0, 500.0, 5.0),
    Opt("scroll", "max_gain", 4.0, "Upper limit of scroll acceleration gain", 1.0, 10.0, 0.1),
    Opt("scroll", "start_mm", 0.8, "Two-finger travel before scrolling/pinch is decided", 0.2, 5.0, 0.1),
    Opt("scroll", "axis_lock", 2.0, "Snap to one axis when movement along it is this many times larger (0 = off; wheel mode)", 0.0, 10.0, 0.1),
    Opt("scroll", "wheel_units_per_mm", 14.0, "Wheel mode: hi-res wheel units (120 = one notch) per mm", 1.0, 120.0, 1.0),
    # ---------------- momentum ----------------
    Opt("momentum", "enabled", True, "Inertial (momentum) scrolling after lifting your fingers"),
    Opt("momentum", "friction", 0.998,
        "Velocity kept per millisecond (UIScrollView 'normal' = 0.998, 'fast' = 0.99)", 0.98, 0.9995, 0.0005),
    Opt("momentum", "gain", 1.0, "Initial momentum velocity multiplier", 0.2, 3.0, 0.05),
    Opt("momentum", "min_speed_mm_s", 50.0, "Minimum lift-off speed that starts momentum", 5.0, 400.0, 5.0),
    Opt("momentum", "stop_speed_mm_s", 5.0, "Momentum ends below this speed", 0.5, 50.0, 0.5),
    Opt("momentum", "max_ms", 4000, "Momentum hard time limit", 200, 10000, 100),
    Opt("momentum", "release_window_ms", 50, "If fingers paused this long before lifting, no momentum", 10, 300, 5),
    Opt("momentum", "stop_hold_ms", 160,
        "Touchpad mode: when you touch to stop momentum, hold the virtual fingers still this long so apps see zero velocity",
        0, 400, 10, advanced=True),
    Opt("momentum", "rate_hz", 0, "Momentum event rate (0 = same as scroll.output_hz, or 120 if that is 0)", 0, 480, 10,
        advanced=True),
    # ---------------- click ----------------
    Opt("click", "source", "button", "button = the pad's own physical click; pressure = click from pressure threshold; both",
        choices=("button", "pressure", "both")),
    Opt("click", "clickfinger", True, "Click with 2 fingers = right, 3 fingers = middle (macOS secondary click)"),
    Opt("click", "secondary_corner", "none", "Right click by clicking in a corner instead/as well",
        choices=("none", "bottom-right", "bottom-left")),
    Opt("click", "corner_pct", 20.0, "Corner size, % of pad width/height", 5.0, 50.0, 1.0),
    Opt("click", "press_pressure", 110, "pressure/both: pressure (0-253) that triggers a click", 10, 253, 1),
    Opt("click", "release_pressure", 70, "pressure/both: pressure below which the click releases", 0, 253, 1),
    Opt("click", "force_click", "middle",
        "Action when you press harder after clicking (macOS 'force click'): a button, 'double', or a key combo "
        "like key:meta+w / key:ctrl+c / key:f12",
        choices=("none", "middle", "right", "double", "back", "forward"), free_prefix="key:"),
    Opt("click", "force_mode", "relative",
        "relative = force click when pressure rises force_delta above the pressure at the moment you clicked; "
        "absolute = when pressure reaches force_pressure", choices=("relative", "absolute")),
    Opt("click", "force_delta", 45, "relative mode: extra pressure (0-253 scale) needed after the click", 10, 200, 1),
    Opt("click", "force_pressure", 200, "absolute mode: pressure (0-253) that counts as a force click", 50, 253, 1),
    Opt("click", "force_release_left", True,
        "Release the left button before the force action (avoids drag/selection side effects)"),
    Opt("click", "haptic", "medium",
        "Click feel written to the trackpad firmware (like macOS Click: light/medium/firm); off = no haptic; "
        "custom = haptic_*_custom; unchanged = never write", choices=("unchanged", "light", "medium", "firm", "off", "custom")),
    Opt("click", "silent", False, "Silent clicking (macOS 'Silent clicking': keep the tap feel, drop most of the sound)"),
    Opt("click", "haptic_click_custom", [0x17, 0x06, 0x06],
        "custom: press feedback bytes [A, B, C] (A <= 48, B/C <= 12; macOS firm = [30, 8, 8])", advanced=True),
    Opt("click", "haptic_release_custom", [0x14, 0x00, 0x00],
        "custom: release feedback bytes [A, B, C]", advanced=True),
    Opt("click", "force_haptic", "pulse",
        "Force-click haptic (the macOS second 'thunk'): off; pulse = keep the trackpad's own click and fire one "
        "pulse at the force threshold; hostclick = magicpad makes both clicks from pressure (trackpad's own clicking "
        "switched off while magicpad runs, restored on exit/pause)", choices=("off", "pulse", "hostclick")),
    Opt("click", "force_strength", 60,
        "Force-click haptic strength, % (0 = no pulse, 1 = tick-level, 100 = strongest allowed). "
        "Applies unless force_pulse = custom", 0, 100, 1),
    Opt("click", "force_pulse", "strength",
        "Advanced: waveform shape of the force pulse, played at force_strength. strength (default) = force shape; "
        "tick | click | release | force = that preset's shape; custom = raw force_pulse_custom bytes (ignores force_strength)",
        choices=("strength", "tick", "click", "release", "force", "custom"), advanced=True),
    Opt("click", "force_pulse_custom", [0x30, 0x1E, 0x1E],
        "custom force pulse strength [A, B, C] (capped at the force preset 63, 38, 38)", advanced=True),
    Opt("click", "force_pulse_shape", "force", "custom force pulse: waveform shape borrowed from this preset",
        choices=("tick", "click", "release", "force"), advanced=True),
    Opt("click", "force_release_pulse", False, "Also play a light pulse when you ease off a force click"),
    Opt("click", "force_hysteresis", 30, "Force click re-arms when pressure drops this far below the threshold", 5, 100, 1),
    Opt("click", "host_press_pressure", 80, "hostclick: pressure (0-253) that makes a click", 20, 200, 1),
    Opt("click", "host_release_pressure", 45, "hostclick: pressure below which the click releases", 5, 180, 1),
    Opt("click", "host_click_strength", 15,
        "hostclick: normal-click haptic strength, % (0 = none; about 15 feels like the stock medium click). "
        "Used when host_click_pulse = strength (the default)", 0, 100, 1),
    Opt("click", "host_click_pulse", "strength",
        "hostclick: pulse played on click (strength = click-shaped pulse at host_click_strength)",
        choices=("strength", "off", "tick", "click", "release", "force"), advanced=True),
    Opt("click", "host_release_pulse", "release", "hostclick: pulse played on release",
        choices=("off", "tick", "click", "release", "force")),
    Opt("click", "watchdog_s", 2.0, "hostclick: restore the trackpad's own clicking if magicpad stalls this long",
        0.5, 10.0, 0.5, advanced=True),
    # ---------------- tap ----------------
    Opt("tap", "enabled", True, "Tap to click"),
    Opt("tap", "max_time_ms", 180, "Longest touch that still counts as a tap", 60, 400, 5),
    Opt("tap", "max_move_mm", 1.5, "Max finger travel during a tap", 0.2, 6.0, 0.1),
    Opt("tap", "two_finger", "right", "Two-finger tap", choices=("right", "middle", "none")),
    Opt("tap", "three_finger", "middle", "Three-finger tap", choices=("middle", "right", "none")),
    Opt("tap", "drag", False, "Tap then touch again quickly and move = drag (adds release delay to taps)"),
    Opt("tap", "drag_window_ms", 200, "Time after a tap to start a tap-drag", 80, 500, 10),
    Opt("tap", "drag_lock", False, "Keep the drag held briefly after lifting so you can reposition"),
    Opt("tap", "drag_lock_ms", 600, "Drag lock timeout", 100, 2000, 50),
    # ---------------- three finger drag ----------------
    Opt("three_finger_drag", "enabled", False,
        "macOS 'three finger drag'. When on, 3-finger swipes stop reaching KWin (use 4-finger gestures)"),
    Opt("three_finger_drag", "release_delay_ms", 300, "Grace time after lifting before the drag releases", 0, 1500, 25),
    Opt("three_finger_drag", "speed", 1.0, "Pointer speed multiplier while 3-finger dragging", 0.2, 3.0, 0.05),
    # ---------------- gestures ----------------
    Opt("gestures", "pinch", True, "Pass two-finger pinch/rotate to apps (zoom) via the virtual touchpad"),
    Opt("gestures", "pinch_start_mm", 2.5, "Finger-spread change that classifies two fingers as a pinch", 0.5, 10.0, 0.1),
    Opt("gestures", "swipe_passthrough", True, "Pass 3/4-finger swipes to KWin (workspace switch, overview)"),
    Opt("gestures", "five_finger_pause", True, "Hold 5 fingers still for 2 s to toggle magicpad off/on (stock driver)"),
    # ---------------- palm ----------------
    Opt("palm", "size_threshold", 900, "Touch size (ABS_MT_TOUCH_MAJOR, 0-1020) above which a touch is a palm", 100, 1020, 10),
    Opt("palm", "pressure_threshold", 190, "Pressure above which a *resting, non-clicking* touch is a palm", 50, 253, 1),
    Opt("palm", "thumb_size_threshold", 800, "Touch size that marks a resting thumb (ignored while other fingers act)", 100, 1020, 10),
    Opt("palm", "thumb_zone_mm", 15.0, "Bottom band where a resting finger is treated as a thumb", 0.0, 40.0, 0.5),
    Opt("palm", "edge_mm", 0.0, "Ignore touches that start this close to the left/right edges until they move inward", 0.0, 20.0, 0.5),
    Opt("palm", "min_pressure", 0, "Ignore touches lighter than this pressure (0 = off)", 0, 100, 1),
    # ---------------- device ----------------
    Opt("device", "match_names", ["Apple Inc. Magic Trackpad*", "Magic Trackpad*"], "evdev device name globs to take over"),
    Opt("device", "grab", True, "Exclusively grab the trackpad (false = observe only, for debugging)"),
    Opt("device", "kwin_integration", True, "Configure the virtual devices in KWin over D-Bus (flat accel, no double natural scroll)"),
    Opt("device", "log_level", "info", "Logging verbosity", choices=("debug", "info", "warning")),
]

SCHEMA = {(o.section, o.key): o for o in S}
SECTIONS = list(dict.fromkeys(o.section for o in S))

PRESETS: dict[str, dict[str, dict[str, Any]]] = {
    "macos": {},
    "macos-3fd": {"three_finger_drag": {"enabled": True}},
    "precise": {"pointer": {"macos_tracking_speed": 0.7, "speed": 0.9},
                "scroll": {"acceleration": 0.3}, "momentum": {"friction": 0.996}},
    "fast": {"pointer": {"macos_tracking_speed": 2.5, "speed": 1.3},
             "scroll": {"speed": 1.4, "acceleration": 1.0}, "momentum": {"gain": 1.2}},
    "linear": {"pointer": {"curve": "linear"}, "scroll": {"acceleration": 0.0}},
    "libinput": {"pointer": {"curve": "libinput"}, "scroll": {"mode": "passthrough", "acceleration": 0.0},
                 "momentum": {"enabled": False}},
}


def defaults() -> dict[str, dict[str, Any]]:
    d: dict[str, dict[str, Any]] = {s: {} for s in SECTIONS}
    for o in S:
        d[o.section][o.key] = o.default
    return d


def fmt_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(v, float):
        r = repr(round(v, 6))
        return r
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(fmt_value(x) for x in v) + "]"
    raise TypeError(f"cannot format {v!r}")


def default_text(overrides: dict | None = None) -> str:
    vals = defaults()
    for sec, kv in (overrides or {}).items():
        vals[sec].update(kv)
    out = ["# magicpad configuration - edits are applied live (no restart needed).",
           "# Open the tuner with:  magicpad-tuner     or use:  magicpadctl set section.key value",
           "# Presets:  magicpadctl preset <" + "|".join(PRESETS) + ">", ""]
    for sec in SECTIONS:
        out.append(f"[{sec}]")
        for o in S:
            if o.section != sec:
                continue
            rng = ""
            if o.choices:
                rng = " (" + " | ".join(o.choices) + (" | " + o.free_prefix + "..." if o.free_prefix else "") + ")"
            elif o.lo is not None:
                rng = f" (range {o.lo}..{o.hi})"
            out.append(f"# {o.help}{rng}; default {fmt_value(o.default)}")
            out.append(f"{o.key} = {fmt_value(vals[sec][o.key])}")
        out.append("")
    return "\n".join(out)


def coerce(o: Opt, v: Any) -> Any:
    d = o.default
    if isinstance(d, bool):
        if isinstance(v, str):
            v = v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)
    if isinstance(d, (int, float)) and not isinstance(d, bool):
        v = float(v)
        if o.lo is not None:
            v = max(o.lo, min(o.hi, v))
        return int(round(v)) if isinstance(d, int) else v
    if isinstance(d, str):
        v = str(v).strip()
        if o.free_prefix and v.startswith(o.free_prefix) and len(v) > len(o.free_prefix):
            return v
        if o.choices and v not in o.choices:
            raise ValueError(f"{o.section}.{o.key} must be one of {o.choices}, got {v!r}")
        return v
    if isinstance(d, list):
        if isinstance(v, str):
            v = tomllib.loads("x = " + v)["x"]
        if not isinstance(v, list):
            raise ValueError(f"{o.section}.{o.key} must be a list")
        return v
    return v


@dataclass
class Config:
    values: dict = field(default_factory=defaults)
    warnings: list = field(default_factory=list)

    def __getitem__(self, sec):
        return self.values[sec]

    def get(self, dotted: str):
        s, k = dotted.split(".", 1)
        return self.values[s][k]


def parse(text: str) -> Config:
    raw = tomllib.loads(text)
    cfg = Config()
    for sec, kv in raw.items():
        if not isinstance(kv, dict):
            cfg.warnings.append(f"ignored top-level key {sec}")
            continue
        for k, v in kv.items():
            o = SCHEMA.get((sec, k))
            if o is None:
                cfg.warnings.append(f"unknown setting {sec}.{k} (ignored)")
                continue
            try:
                cfg.values[sec][k] = coerce(o, v)
            except (ValueError, TypeError) as e:
                cfg.warnings.append(f"bad value for {sec}.{k}: {e}; using default")
    return cfg


def load(path: str = CONFIG_PATH) -> Config:
    if not os.path.exists(path):
        return Config()
    with open(path, "rb") as f:
        return parse(f.read().decode())


def ensure(path: str = CONFIG_PATH) -> str:
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        atomic_write(path, default_text())
    return path


def atomic_write(path: str, text: str):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


_SEC_RE = re.compile(r"^\s*\[([A-Za-z0-9_\-]+)\]\s*$")


def set_in_text(text: str, section: str, key: str, value: Any) -> str:
    """Replace (or add) key = value inside [section], preserving everything else."""
    o = SCHEMA.get((section, key))
    if o is None:
        raise KeyError(f"unknown setting {section}.{key}")
    value = coerce(o, value)
    lines = text.splitlines()
    cur = None
    sec_end = None
    key_re = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
    for i, line in enumerate(lines):
        m = _SEC_RE.match(line)
        if m:
            if cur == section:
                sec_end = i
                break
            cur = m.group(1)
            continue
        if cur == section and key_re.match(line):
            lines[i] = f"{key} = {fmt_value(value)}"
            return "\n".join(lines) + "\n"
    if cur == section and sec_end is None:
        sec_end = len(lines)
    if sec_end is None:
        lines += ["", f"[{section}]", f"{key} = {fmt_value(value)}"]
    else:
        while sec_end > 0 and lines[sec_end - 1].strip() == "":
            sec_end -= 1
        lines.insert(sec_end, f"{key} = {fmt_value(value)}")
    return "\n".join(lines) + "\n"


def set_value(dotted: str, value: Any, path: str = CONFIG_PATH):
    ensure(path)
    sec, key = dotted.split(".", 1)
    with open(path) as f:
        text = f.read()
    atomic_write(path, set_in_text(text, sec, key, value))


def apply_preset(name: str, path: str = CONFIG_PATH, keep_device=True):
    """Reset to defaults + preset (device section kept)."""
    if name not in PRESETS:
        raise KeyError(f"unknown preset {name}; choose from {list(PRESETS)}")
    ov = {s: dict(kv) for s, kv in PRESETS[name].items()}
    if keep_device and os.path.exists(path):
        ov["device"] = load(path)["device"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, default_text(ov))


def name_matches(name: str, globs) -> bool:
    return any(fnmatch.fnmatchcase(name, g) for g in globs)
