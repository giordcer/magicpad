"""magicpad-tuner: a small Qt (PyQt6) GUI with sliders. Every change is written to the
config file immediately and the daemon applies it live."""
from __future__ import annotations

import sys

from . import config as C
from .motion import PointerCurve

try:
    from PyQt6 import QtCore, QtGui, QtWidgets
except ImportError:  # pragma: no cover
    sys.exit("PyQt6 is needed for the GUI tuner (sudo apt install python3-pyqt6). "
             "Use 'magicpadctl list/set' instead.")

LABELS = {"pointer": "Pointer", "scroll": "Scrolling", "momentum": "Momentum", "click": "Click",
          "tap": "Tap", "three_finger_drag": "3-finger drag", "gestures": "Gestures", "palm": "Palm / thumb",
          "device": "Device"}


# strength sliders that get a 'Try' button -> waveform shape used to preview them
TRY_KEYS = {"click.force_strength": "force", "click.host_click_strength": "click"}

class CurvePlot(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(170)
        self.pc = None
        self.ref = None

    def set_cfg(self, pcfg):
        self.pc = PointerCurve(pcfg)
        self.ref = PointerCurve({**pcfg, "curve": "libinput", "speed": 1.0})
        self.update()

    def paintEvent(self, e):
        if not self.pc:
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, self.palette().base())
        vmax = 300.0
        pts = [(v, self.pc.px_per_mm(v)) for v in [i * vmax / 120 for i in range(121)]]
        rpts = [(v, self.ref.px_per_mm(v)) for v, _ in pts]
        kmax = max(max(k for _, k in pts), max(k for _, k in rpts), 1.0) * 1.1
        def xy(v, k):
            return QtCore.QPointF(30 + (w - 40) * v / vmax, h - 20 - (h - 30) * k / kmax)
        p.setPen(QtGui.QPen(QtGui.QColor(150, 150, 150), 1, QtCore.Qt.PenStyle.DashLine))
        p.drawPolyline(QtGui.QPolygonF([xy(v, k) for v, k in rpts]))
        p.setPen(QtGui.QPen(QtGui.QColor(30, 120, 255), 2))
        p.drawPolyline(QtGui.QPolygonF([xy(v, k) for v, k in pts]))
        p.setPen(self.palette().text().color())
        p.drawText(32, 14, f"gain (px per mm) vs finger speed 0-{vmax:.0f} mm/s   blue: current   dashed: libinput-like")
        p.drawText(2, h - 4, "0")
        p.drawText(w - 60, h - 4, f"{vmax:.0f} mm/s")
        p.drawText(2, 28, f"{kmax:.0f}")


class Tuner(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        C.ensure()
        self.setWindowTitle("magicpad tuner - Magic Trackpad 2")
        self.resize(760, 680)
        self.widgets = {}
        self.pending = {}
        self.timer = QtCore.QTimer(self, singleShot=True, interval=200, timeout=self.flush)
        lay = QtWidgets.QVBoxLayout(self)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Preset:"))
        self.preset = QtWidgets.QComboBox()
        self.preset.addItems(list(C.PRESETS))
        top.addWidget(self.preset)
        b = QtWidgets.QPushButton("Apply preset")
        b.clicked.connect(self.apply_preset)
        top.addWidget(b)
        self.adv = QtWidgets.QCheckBox("Show advanced")
        self.adv.toggled.connect(self.rebuild)
        top.addWidget(self.adv)
        top.addStretch()
        self.status = QtWidgets.QLabel("")
        top.addWidget(self.status)
        lay.addLayout(top)
        self.tabs = QtWidgets.QTabWidget()
        lay.addWidget(self.tabs, 1)
        test = QtWidgets.QPlainTextEdit()
        test.setPlainText("\n".join(f"Scroll test line {i:04d} - flick with two fingers to feel momentum; "
                                    f"pinch, tap, and click here too." for i in range(1, 2001)))
        test.setMaximumHeight(150)
        hp = QtWidgets.QHBoxLayout()
        hp.addWidget(QtWidgets.QLabel("Feel a haptic pulse:"))
        for name in ("tick", "click", "release", "force"):
            pb = QtWidgets.QPushButton(name)
            pb.setToolTip(f"magicpadctl pulse {name}")
            pb.clicked.connect(lambda _=False, n=name: self.pulse(n))
            hp.addWidget(pb)
        hp.addStretch()
        lay.addLayout(hp)
        lay.addWidget(QtWidgets.QLabel("Test area:"))
        lay.addWidget(test)
        self.rebuild()

    def rebuild(self):
        cfg = C.load()
        self.cfg = cfg
        cur = self.tabs.currentIndex()
        self.tabs.clear()
        self.widgets.clear()
        for sec in C.SECTIONS:
            page = QtWidgets.QWidget()
            form = QtWidgets.QFormLayout(page)
            if sec == "pointer":
                self.plot = CurvePlot()
                self.plot.set_cfg(cfg["pointer"])
                form.addRow(self.plot)
            for o in C.S:
                if o.section != sec or (o.advanced and not self.adv.isChecked()):
                    continue
                w = self.make(o, cfg[sec][o.key])
                lab = QtWidgets.QLabel(o.key.replace("_", " "))
                lab.setToolTip(o.help)
                w.setToolTip(o.help)
                form.addRow(lab, w)
            scroll = QtWidgets.QScrollArea()
            scroll.setWidget(page)
            scroll.setWidgetResizable(True)
            self.tabs.addTab(scroll, LABELS.get(sec, sec))
        self.tabs.setCurrentIndex(max(0, cur))

    def make(self, o, v):
        key = f"{o.section}.{o.key}"
        if isinstance(o.default, bool):
            w = QtWidgets.QCheckBox()
            w.setChecked(bool(v))
            w.toggled.connect(lambda val, k=key: self.changed(k, val))
            return w
        if o.choices:
            w = QtWidgets.QComboBox()
            w.addItems(list(o.choices))
            if o.free_prefix:
                w.setEditable(True)
                w.addItems([o.free_prefix + "meta+w", o.free_prefix + "ctrl+c", o.free_prefix + "f12"])
                w.lineEdit().editingFinished.connect(lambda k=key, w=w: self.changed(k, w.currentText()))
                w.activated.connect(lambda _i, k=key, w=w: self.changed(k, w.currentText()))
            else:
                w.currentTextChanged.connect(lambda val, k=key: self.changed(k, val))
            w.setCurrentText(str(v))
            return w
        if isinstance(o.default, list):
            w = QtWidgets.QLineEdit(C.fmt_value(v))
            w.editingFinished.connect(lambda k=key, w=w: self.changed(k, w.text()))
            return w
        # numeric: slider + spin box
        box = QtWidgets.QWidget()
        h = QtWidgets.QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        step = o.step or 1
        n = int(round((o.hi - o.lo) / step))
        s = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        s.setRange(0, n)
        s.setValue(int(round((v - o.lo) / step)))
        isint = isinstance(o.default, int)
        sp = QtWidgets.QSpinBox() if isint else QtWidgets.QDoubleSpinBox()
        if not isint:
            dec = max(0, len(f"{step:g}".split(".")[1]) if "." in f"{step:g}" else 0)
            sp.setDecimals(max(dec, 1))
            sp.setSingleStep(step)
        else:
            sp.setSingleStep(int(step))
        sp.setRange(o.lo, o.hi) if not isint else sp.setRange(int(o.lo), int(o.hi))
        sp.setValue(v)
        sp.setMinimumWidth(90)
        def from_slider(i, sp=sp):
            val = o.lo + i * step
            sp.blockSignals(True)
            sp.setValue(int(round(val)) if isint else val)
            sp.blockSignals(False)
            self.changed(key, val)
        def from_spin(val, s=s):
            s.blockSignals(True)
            s.setValue(int(round((val - o.lo) / step)))
            s.blockSignals(False)
            self.changed(key, val)
        if key in TRY_KEYS:
            s.setTracking(False)            # apply when the slider is released, not while dragging
        s.valueChanged.connect(from_slider)
        sp.valueChanged.connect(from_spin)
        reset = QtWidgets.QToolButton(text="↺")
        reset.setToolTip(f"reset to default {o.default}")
        reset.clicked.connect(lambda _=False, sp=sp: sp.setValue(o.default))
        h.addWidget(s, 1)
        h.addWidget(sp)
        h.addWidget(reset)
        if key in TRY_KEYS:
            tb = QtWidgets.QPushButton("Try")
            tb.setToolTip("play one pulse at this strength")
            tb.clicked.connect(lambda _=False, sp=sp, k=key: self.try_strength(k, sp.value()))
            h.addWidget(tb)
        return box

    def changed(self, key, val):
        self.pending[key] = val
        self.timer.start()

    def flush(self):
        try:
            for k, v in self.pending.items():
                C.set_value(k, v)
            self.status.setText("saved - applied live")
        except Exception as e:  # show, don't crash
            self.status.setText(f"error: {e}")
        self.pending.clear()
        cfg = C.load()
        if hasattr(self, "plot"):
            self.plot.set_cfg(cfg["pointer"])

    def try_strength(self, key, val):
        import time
        now = time.monotonic()
        if now - getattr(self, "_last_try", 0.0) < 0.3:      # rate limit the Try button
            return
        self._last_try = now
        shape = TRY_KEYS[key]
        if key == "click.force_strength":           # preview in the shape the daemon will actually play
            fp = C.load()["click"]["force_pulse"]
            shape = "force" if fp in ("strength", "custom") else fp
        self.pulse(shape, ["--strength", f"{val:g}"])

    def pulse(self, name, extra=()):
        import subprocess, sys
        r = subprocess.run([sys.executable, "-m", "magicpad.cli", "pulse", name, *extra], capture_output=True, text=True)
        self.status.setText((r.stdout or r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr) else "")

    def apply_preset(self):
        C.apply_preset(self.preset.currentText())
        self.status.setText(f"preset {self.preset.currentText()} applied")
        self.rebuild()


def main():
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("magicpad-tuner")
    w = Tuner()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
