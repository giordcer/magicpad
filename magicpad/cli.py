"""magicpadctl - command line control and tuning for magicpad."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys

from . import config as C
from .motion import PointerCurve, scroll_gain, Momentum

SERVICE = "magicpad.service"


def _sysctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def cmd_status(a):
    from .daemon import STATUS, find_trackpads
    act = _sysctl("is-active", SERVICE).stdout.strip() or "unknown"
    print(f"service: {SERVICE} {act}")
    try:
        st = json.load(open(STATUS))
        print(f"daemon:  {st.get('state')}  paused={st.get('paused')}  device={st.get('device')} {st.get('device_name') or ''}")
        if st.get("virtual"):
            print(f"virtual: {st['virtual']}")
    except (OSError, ValueError):
        print("daemon:  no status file (not running?)")
    cfg = C.load()
    pads = find_trackpads(cfg["device"]["match_names"])
    if not pads:
        print("trackpad: not found (connect it over Bluetooth or USB-C)")
    for p in pads:
        print(f"trackpad: {p['node']} {p['name']} bus={p['bus']:#x} {p['vendor']:04x}:{p['product']:04x} "
              f"{'readable' if p['readable'] else 'NOT readable -> run: sudo ./install.sh --system'}")
    print(f"config:  {C.CONFIG_PATH}")


def cmd_doctor(a):
    ok = True
    def chk(cond, good, bad):
        nonlocal ok
        print(("  OK   " if cond else "  FAIL ") + (good if cond else bad))
        ok &= bool(cond)
    print("magicpad doctor")
    chk(sys.version_info >= (3, 11), f"python {sys.version.split()[0]}", "python >= 3.11 required (tomllib)")
    chk(os.path.isdir("/sys/module/hid_magicmouse"), "hid_magicmouse kernel module loaded",
        "hid_magicmouse not loaded: sudo modprobe hid_magicmouse")
    chk(os.access("/dev/uinput", os.W_OK), "/dev/uinput writable", "/dev/uinput not writable: sudo ./install.sh --system")
    chk(os.path.exists("/etc/udev/rules.d/70-magicpad.rules"), "udev rule installed",
        "udev rule missing: sudo ./install.sh --system")
    from .daemon import find_trackpads
    pads = find_trackpads(C.load()["device"]["match_names"])
    chk(pads, "trackpad present: " + ", ".join(p["node"] for p in pads), "trackpad not connected")
    for p in pads:
        chk(p["readable"], f"{p['node']} readable", f"{p['node']} not readable: sudo ~/magicpad/install.sh --system")
    for p in pads:
        from . import haptics
        node, kind = haptics.find_target(p["node"], p["bus"])
        if node and os.access(node, os.W_OK):
            print(f"  OK   haptics interface {node} ({kind}) writable")
        else:
            print(f"  WARN haptics (click feel) not available: {node or kind}"
                  + ("" if not node else " not writable -> sudo ~/magicpad/install.sh --system"))
    try:
        from .daemon import STATUS
        print("       haptics status:", json.load(open(STATUS)).get("haptics"))
    except (OSError, ValueError):
        pass
    act = _sysctl("is-active", SERVICE).stdout.strip()
    chk(act == "active", "service active", f"service {act}: systemctl --user start magicpad")
    cfg = C.load()
    chk(not cfg.warnings, "config valid", "config warnings: " + "; ".join(cfg.warnings))
    print("all good" if ok else "some checks failed (see above)")
    return 0 if ok else 1


def cmd_list(a):
    cfg = C.load()
    cur = None
    for o in C.S:
        if o.advanced and not a.all:
            continue
        if o.section != cur:
            cur = o.section
            print(f"[{cur}]")
        v = cfg[o.section][o.key]
        mark = "" if v == o.default else "   *changed*"
        print(f"  {o.section}.{o.key} = {C.fmt_value(v)}{mark}\n      {o.help}")


def cmd_get(a):
    cfg = C.load()
    print(C.fmt_value(cfg.get(a.key)))


def cmd_set(a):
    sec, key = a.key.split(".", 1)
    if (sec, key) not in C.SCHEMA:
        sys.exit(f"unknown setting {a.key}; see: magicpadctl list")
    C.set_value(a.key, " ".join(a.value) if len(a.value) > 1 else a.value[0])
    print(f"{a.key} = {C.fmt_value(C.load().get(a.key))}  (applied live)")


def cmd_preset(a):
    if not a.name:
        for n, p in C.PRESETS.items():
            print(f"{n:10s} {json.dumps(p) if p else '(defaults: macOS-like)'}")
        return
    C.apply_preset(a.name)
    print(f"applied preset {a.name} (device settings kept)")


def cmd_reset(a):
    C.apply_preset("macos")
    print("config reset to defaults")


def cmd_edit(a):
    C.ensure()
    ed = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "nano"
    os.execvp(ed, [ed, C.CONFIG_PATH])


def _signal(sig):
    r = _sysctl("kill", f"--signal={sig}", SERVICE)
    if r.returncode:
        sys.exit(r.stderr.strip() or "service not running")


def cmd_pause(a):
    _signal("USR1")
    print("toggled pause (stock driver <-> magicpad)")


def cmd_reload(a):
    _signal("HUP")
    print("reload requested")


def cmd_curve(a):
    cfg = C.load()
    pc = PointerCurve(cfg["pointer"])
    print(f"pointer curve '{pc.kind}' (speed {pc.speed}):")
    print(f"{'finger mm/s':>12} {'px per mm':>10} {'cursor px/s':>12}")
    for v in (2, 5, 10, 20, 40, 60, 80, 120, 160, 240, 320, 480):
        k = pc.px_per_mm(v)
        bar = "#" * int(min(60, k * 2))
        print(f"{v:12.0f} {k:10.2f} {v * k:12.0f}  {bar}")
    s = cfg["scroll"]
    m = cfg["momentum"]
    print("\nscroll gain:", ", ".join(f"{v}mm/s x{scroll_gain(v, s['acceleration'], s['accel_ref_mm_s'], s['max_gain']):.2f}"
                                    for v in (20, 60, 120, 240)))
    mo = Momentum(m["friction"], m["stop_speed_mm_s"], m["max_ms"])
    for v in (100, 300, 600):
        mo.start(0, v, 0.0)
        t, dist = 0.0, 0.0
        while mo.active:
            t += 1 / 120
            dist += abs(mo.step(t)[1])
        print(f"momentum from {v} mm/s: glides {dist:.0f} mm-equivalent over {t * 1000:.0f} ms")


def cmd_record(a):
    from .linux_input import EvdevDevice
    from .daemon import find_trackpads
    pads = [p for p in find_trackpads(C.load()["device"]["match_names"]) if p["readable"]]
    if not pads:
        sys.exit("no readable trackpad")
    dev = EvdevDevice(pads[0]["node"])
    dev.set_monotonic_clock()
    import select, time
    print(f"recording {a.seconds}s from {dev.path} to {a.out} (pause magicpad first so events aren't grabbed)")
    end = time.monotonic() + a.seconds
    rows = []
    while time.monotonic() < end:
        r, _, _ = select.select([dev.fd], [], [], 0.2)
        if r:
            rows += list(dev.read_events())
    meta = {"name": dev.name, "abs": {str(c): vars(i) for c, i in dev.absinfo.items()}}
    with open(a.out, "w") as f:
        json.dump({"meta": meta, "events": rows}, f)
    print(f"{len(rows)} events saved")


def cmd_monitor(a):
    """Live view of pressure, clicks and force clicks (reads the running daemon; no extra access needed)."""
    import time
    from .daemon import LIVE, MONITOR_FLAG, RUNTIME
    os.makedirs(RUNTIME, exist_ok=True)
    print("magicpad monitor - press on the trackpad (Ctrl+C to quit)")
    print("Force click = click, then press harder. Watch 'pressure' climb past 'force at'.")
    seen = None
    peak = 0
    last_line = ""
    try:
        while True:
            open(MONITOR_FLAG, "a").close()
            os.utime(MONITOR_FLAG)
            try:
                live = json.load(open(LIVE))
            except (OSError, ValueError):
                live = None
            if live:
                if seen is None:
                    seen = live["log_count"]
                    print("haptics:", live.get("haptics"))
                new = live["log_count"] - seen
                if new > 0:
                    for _, text in live["events"][-min(new, len(live["events"])):]:
                        print(("\n" if last_line else "") + "  >> " + text)
                        last_line = ""
                    seen = live["log_count"]
                ps = [t["p"] for t in live["touches"]]
                peak = max(peak, live["max_pressure"])
                bar = "#" * int(live["max_pressure"] / 253 * 40)
                thr = live["force_threshold"]
                line = (f"fingers {len(ps)}  pressure {live['max_pressure']:3d} {bar:<40s} peak {peak:3d}  "
                        f"button {'DOWN' if live['button'] else 'up  '}  force at {thr if thr is not None else '-':>3}")
                if line != last_line:
                    print("\r" + line, end="", flush=True)
                    last_line = line
            time.sleep(0.05)
    except KeyboardInterrupt:
        print(f"\npeak pressure seen: {peak}")
    finally:
        try:
            os.unlink(MONITOR_FLAG)
        except OSError:
            pass


def cmd_haptic(a):
    if a.level is None:
        cfg = C.load()
        print(f"click.haptic = {cfg['click']['haptic']}, click.silent = {cfg['click']['silent']}")
        try:
            from .daemon import STATUS
            print("trackpad:", json.load(open(STATUS)).get("haptics"))
        except (OSError, ValueError):
            pass
        return
    C.set_value("click.haptic", a.level)
    if a.silent is not None:
        C.set_value("click.silent", a.silent)
    print("set; the daemon writes it to the trackpad within a second (see: magicpadctl haptic)")


def cmd_tuner(a):
    from .tuner import main
    main()


def main(argv=None):
    p = argparse.ArgumentParser(prog="magicpadctl", description="Control and tune the magicpad trackpad driver")
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("status").set_defaults(f=cmd_status)
    sp.add_parser("doctor").set_defaults(f=cmd_doctor)
    q = sp.add_parser("list", help="show every setting with its current value")
    q.add_argument("--all", action="store_true")
    q.set_defaults(f=cmd_list)
    q = sp.add_parser("get"); q.add_argument("key"); q.set_defaults(f=cmd_get)
    q = sp.add_parser("set", help="set section.key value (applied live)")
    q.add_argument("key"); q.add_argument("value", nargs="+"); q.set_defaults(f=cmd_set)
    q = sp.add_parser("preset", help="list presets or apply one"); q.add_argument("name", nargs="?"); q.set_defaults(f=cmd_preset)
    sp.add_parser("reset").set_defaults(f=cmd_reset)
    sp.add_parser("edit").set_defaults(f=cmd_edit)
    sp.add_parser("pause", help="toggle between magicpad and the stock driver").set_defaults(f=cmd_pause)
    sp.add_parser("reload").set_defaults(f=cmd_reload)
    sp.add_parser("curve", help="print the current acceleration / scroll / momentum response").set_defaults(f=cmd_curve)
    q = sp.add_parser("record", help="record raw trackpad events for bug reports/replay")
    q.add_argument("--seconds", type=float, default=10); q.add_argument("--out", default="magicpad-recording.json")
    q.set_defaults(f=cmd_record)
    sp.add_parser("tuner", help="open the GUI tuner").set_defaults(f=cmd_tuner)
    sp.add_parser("monitor", help="live pressure / click / force-click view").set_defaults(f=cmd_monitor)
    q = sp.add_parser("haptic", help="show or set click feel: light | medium | firm | off | unchanged")
    q.add_argument("level", nargs="?", choices=["light", "medium", "firm", "off", "unchanged", "custom"])
    q.add_argument("--silent", choices=["true", "false"])
    q.set_defaults(f=cmd_haptic)
    a = p.parse_args(argv)
    return a.f(a) or 0


if __name__ == "__main__":
    sys.exit(main())
