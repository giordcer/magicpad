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
SUDO_HINT = "sudo ~/Applications/magicpad/install.sh --system"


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
              f"{'readable' if p['readable'] else 'NOT readable -> run: ' + SUDO_HINT}")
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
    chk(os.access("/dev/uinput", os.W_OK), "/dev/uinput writable", "/dev/uinput not writable: " + SUDO_HINT)
    chk(os.path.exists("/etc/udev/rules.d/70-magicpad.rules"), "udev rule installed",
        "udev rule missing: " + SUDO_HINT)
    from .daemon import find_trackpads
    pads = find_trackpads(C.load()["device"]["match_names"])
    chk(pads, "trackpad present: " + ", ".join(p["node"] for p in pads), "trackpad not connected")
    for p in pads:
        chk(p["readable"], f"{p['node']} readable", f"{p['node']} not readable: {SUDO_HINT}")
    for p in pads:
        from . import haptics
        node, kind = haptics.find_target(p["node"], p["bus"])
        if node and os.access(node, os.W_OK):
            print(f"  OK   haptics interface {node} ({kind}) writable")
        else:
            print(f"  WARN haptics (click feel) not available: {node or kind}"
                  + ("" if not node else " not writable -> " + SUDO_HINT))
    try:
        from .daemon import STATUS
        st = json.load(open(STATUS))
        print("       haptics status:", st.get("haptics"))
        print("       force-click haptics:", st.get("force_haptic"))
    except (OSError, ValueError):
        pass
    act = _sysctl("is-active", SERVICE).stdout.strip()
    chk(act == "active", "service active", f"service {act}: systemctl --user start magicpad")
    cfg = C.load()
    chk(not cfg.warnings, "config valid", "config warnings: " + "; ".join(cfg.warnings))
    from . import haptics as Hp
    if os.path.exists(Hp.HOSTCLICK_MARKER):
        st_ok = False
        try:
            from .daemon import STATUS
            st_ok = "host-click ON" in (json.load(open(STATUS)).get("force_haptic") or "")
        except (OSError, ValueError):
            pass
        chk(st_ok and act == "active", "host-click mode active and owned by the running daemon",
            "host-click marker left behind: run 'magicpadctl restore-click'")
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
        print(f"click.haptic = {cfg['click']['haptic']}, click.silent = {cfg['click']['silent']}, "
              f"click.force_haptic = {cfg['click']['force_haptic']} ({cfg['click']['force_pulse']}, "
              f"force_strength {cfg['click']['force_strength']}%)")
        try:
            from .daemon import STATUS
            st = json.load(open(STATUS))
            print("trackpad:", st.get("haptics"))
            print("force click:", st.get("force_haptic"))
        except (OSError, ValueError):
            pass
        return
    C.set_value("click.haptic", a.level)
    if a.silent is not None:
        C.set_value("click.silent", a.silent)
    print("set; the daemon writes it to the trackpad within a second (see: magicpadctl haptic)")


def _haptic_target():
    from . import haptics as Hp
    from .daemon import find_trackpads
    for p in find_trackpads(C.load()["device"]["match_names"]):
        if p["product"] == 0x0324 and p["bus"] == 0x05:
            continue
        node, kind = Hp.find_target(p["node"], p["bus"])
        if node:
            return node, kind
    hr = Hp.trackpad_hidraws()
    return hr[0] if hr else (None, "no Magic Trackpad 2 haptic interface found")


def cmd_pulse(a):
    """Fire ONE haptic pulse (output report 0x53). Capped at the published force pulse."""
    from . import haptics as Hp
    try:
        if a.strength is not None:
            if a.name == "custom":
                sys.exit("--strength works with tick|click|release|force (it picks the waveform shape)")
            body = Hp.strength_body(a.strength, a.name)
            if body is None:
                print("strength 0 = no pulse")
                return
        else:
            abc = [int(v, 0) for v in a.abc] if a.name == "custom" else None
            body = Hp.pulse_body(a.name, abc, a.shape)
    except ValueError as e:
        sys.exit(str(e))
    node, kind = _haptic_target()
    if node is None:
        sys.exit(kind)
    rep = Hp.pulse_report(body, kind)
    label = a.name + (f" @ {a.strength:g}%" if a.strength is not None else "")
    print(f"{label}: {rep.hex(' ')}  -> {node} ({kind})")
    if a.dry_run:
        return
    if not os.access(node, os.W_OK):
        sys.exit(f"{node} not writable: {SUDO_HINT}")
    fd = os.open(node, os.O_RDWR | os.O_CLOEXEC)
    try:
        os.write(fd, rep)
    finally:
        os.close(fd)
    print("sent (one pulse)")


def cmd_restore_click(a):
    """Switch the trackpad back to its own (firmware) clicking. Run by systemd after the service stops."""
    from . import haptics as Hp
    try:
        from .daemon import STATUS
        if not a.force and _sysctl("is-active", SERVICE).stdout.strip() == "active" and \
                "host-click ON" in (json.load(open(STATUS)).get("force_haptic") or ""):
            print("the running daemon owns host-click mode; use 'magicpadctl set click.force_haptic pulse' "
                  "or 'magicpadctl pause' (or --force)")
            return 1
    except (OSError, ValueError):
        pass
    res = Hp.restore_all(force=a.force)
    if not a.quiet:
        print("\n".join(res) if res else "nothing to do (host-click mode was not left on; use --force to send anyway)")
    return 0


def cmd_rate(a):
    """Measure how often the trackpad itself reports (reads the hidraw node, needs no daemon changes)."""
    import select, statistics, time
    from . import haptics as Hp
    node, kind = _haptic_target()
    if node is None:
        sys.exit(kind)
    if not os.access(node, os.R_OK):
        sys.exit(f"{node} not readable: {SUDO_HINT}")
    fd = os.open(node, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    print(f"listening on {node} ({kind}) for {a.seconds:g} s: two-finger scroll on the trackpad now ...")
    stamps = []
    end = time.monotonic() + a.seconds
    try:
        while time.monotonic() < end:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    d = os.read(fd, 512)
                except BlockingIOError:
                    continue
                if d and d[0] in (0x31, 0x02, 0x28):      # multitouch input report (BT 0x31, USB 0x28)
                    stamps.append(time.monotonic())
    finally:
        os.close(fd)
    runs, cur = [], []
    for t in stamps:
        if cur and t - cur[-1] > 0.15:
            runs.append(cur)
            cur = []
        cur.append(t)
    if cur:
        runs.append(cur)
    runs = [r for r in runs if len(r) >= 20]
    if not runs:
        print("no continuous touch data seen (keep fingers moving on the pad)")
        return 1
    gaps = [(r[i + 1] - r[i]) * 1000 for r in runs for i in range(len(r) - 1)]
    gaps.sort()
    n = len(gaps)
    print(f"{sum(len(r) for r in runs)} reports in {len(runs)} touch run(s)")
    print(f"rate {1000 / statistics.mean(gaps):.1f} Hz; interval ms: min {gaps[0]:.1f}  p10 {gaps[n // 10]:.1f}  "
          f"median {statistics.median(gaps):.1f}  p90 {gaps[n * 9 // 10]:.1f}  max {gaps[-1]:.1f}")
    late = sum(1 for g in gaps if g > 1.5 * statistics.median(gaps))
    print(f"{100 * late / n:.0f}% of intervals are more than 1.5x the median (Bluetooth batching / jitter)")
    return 0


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
    q = sp.add_parser("rate", help="measure the trackpad's own report rate and jitter (scroll while it runs)")
    q.add_argument("--seconds", type=float, default=15)
    q.set_defaults(f=cmd_rate)
    sp.add_parser("monitor", help="live pressure / click / force-click view").set_defaults(f=cmd_monitor)
    q = sp.add_parser("haptic", help="show or set click feel: light | medium | firm | off | unchanged")
    q.add_argument("level", nargs="?", choices=["light", "medium", "firm", "off", "unchanged", "custom"])
    q.add_argument("--silent", choices=["true", "false"])
    q.set_defaults(f=cmd_haptic)
    q = sp.add_parser("pulse", help="fire one haptic pulse: tick | click | release | force | custom A B C")
    q.add_argument("name", choices=["tick", "click", "release", "force", "custom"])
    q.add_argument("abc", nargs="*", help="custom: strength bytes A B C (e.g. 0x30 0x1e 0x1e)")
    q.add_argument("--shape", default="click", choices=["tick", "click", "release", "force"],
                   help="custom: waveform shape to borrow (default click)")
    q.add_argument("--strength", type=float, metavar="PCT",
                   help="0-100: preview a strength-slider pulse in this preset's waveform shape (force = force click)")
    q.add_argument("--dry-run", action="store_true", help="print the bytes, send nothing")
    q.set_defaults(f=cmd_pulse)
    q = sp.add_parser("restore-click", help="switch the trackpad back to its own clicking (undo host-click mode)")
    q.add_argument("--force", action="store_true", help="send even if magicpad did not leave host-click on")
    q.add_argument("--quiet", action="store_true")
    q.set_defaults(f=cmd_restore_click)
    a = p.parse_args(argv)
    return a.f(a) or 0


if __name__ == "__main__":
    sys.exit(main())
