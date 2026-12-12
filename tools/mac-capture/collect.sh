#!/bin/bash
# collect.sh: gather read-only facts about the trackpad and its settings, then zip the
# capture folder. Run from the mac-capture folder after the PacketLogger capture is saved.
set -u
OUT="mt2-capture-$(date +%Y%m%d-%H%M)"
mkdir -p "$OUT"
sw_vers > "$OUT/sw_vers.txt"
defaults read com.apple.AppleMultitouchTrackpad > "$OUT/trackpad-defaults.txt" 2>&1
defaults read com.apple.driver.AppleBluetoothMultitouch.trackpad > "$OUT/bt-trackpad-defaults.txt" 2>&1
ioreg -lw0 -r -c AppleMultitouchDevice > "$OUT/ioreg-multitouch.txt" 2>&1
ioreg -lw0 -r -c IOHIDDevice | grep -A80 -i "Magic Trackpad" > "$OUT/ioreg-hid.txt" 2>&1
system_profiler SPBluetoothDataType > "$OUT/bluetooth.txt" 2>&1
swift mtactuate.swift list > "$OUT/mt-devices.txt" 2>&1
cp -f *.pklg *.log actuations.plist "$OUT"/ 2>/dev/null
zip -qr "$OUT.zip" "$OUT" && echo "Send this file: $(pwd)/$OUT.zip"
