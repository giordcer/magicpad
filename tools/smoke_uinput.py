"""Hardware-free smoke test on a real desktop: create magicpad's two uinput devices, check udev
classifies them (mouse / touchpad), apply the KWin settings, then destroy them. Emits no motion."""
import os, subprocess, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from magicpad.daemon import UInputOutput, kwin_configure, VPOINTER_NAME, VTOUCHPAD_NAME

class D:
    def on_pause(self, p): pass

def props(ev):
    out = subprocess.run(["udevadm", "info", "-q", "property", "-n", "/dev/input/" + ev], capture_output=True, text=True).stdout
    return [l for l in out.splitlines() if l.startswith("ID_INPUT")]

o = UInputOutput(D())
try:
    time.sleep(1.0)
    nodes = {VPOINTER_NAME: o.mouse.event_node(), VTOUCHPAD_NAME: o.tp.event_node()}
    print("virtual nodes:", nodes)
    for n, ev in nodes.items():
        print(" udev", n, props(ev))
    kwin_configure(nodes)
    for n, ev in nodes.items():
        for prop in ("name", "touchpad", "pointer", "pointerAccelerationProfileFlat", "pointerAcceleration", "naturalScroll", "tapToClick", "scrollFactor"):
            r = subprocess.run(["busctl", "--user", "get-property", "org.kde.KWin", "/org/kde/KWin/InputDevice/" + ev,
                                "org.kde.KWin.InputDevice", prop], capture_output=True, text=True)
            print("  kwin", n, prop, (r.stdout.strip() or r.stderr.strip())[:90])
finally:
    o.close()
time.sleep(0.5)
left = open("/proc/bus/input/devices").read().count("magicpad")
print("destroyed; magicpad devices left:", left)
