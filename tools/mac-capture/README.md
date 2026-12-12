# Mac capture kit: Magic Trackpad 2 force-click haptics

Goal: record the exact Bluetooth bytes macOS sends the Magic Trackpad 2 when (a) Force Click is
switched on or off, (b) you click and then deep-press, and (c) an app fires a haptic on demand.
About 30 minutes. Nothing here changes the Mac's settings permanently or installs anything.

## What you need
- The Mac (macOS 13 or newer is best) and an Apple ID (free) for the Apple developer download.
- PacketLogger: download "Additional Tools for Xcode" (match your macOS/Xcode version) from
  https://developer.apple.com/download/all/?q=Additional%20Tools . Open the .dmg; PacketLogger is in
  the Hardware folder. Drag it to Applications.
- Swift: in Terminal run "xcode-select --install" (skip if Xcode is installed).
- Copy this folder (mtactuate.swift, collect.sh, parse_pklg.py) to the Mac, for example ~/mac-capture.

## Steps
1. Pair the trackpad to the Mac over Bluetooth. Easiest: plug it into the Mac with its Lightning/USB-C
   cable for 10 s, then unplug; it stays connected over Bluetooth. (Afterwards you will need to pair it
   with fractal again; Bluetooth Settings there, "Magic Trackpad", Connect.)
2. In Terminal: cd ~/mac-capture ; swift mtactuate.swift list
   You should see the Magic Trackpad with builtIn=false ActuationSupported=true. Note its id.
3. swift mtactuate.swift plist   (saves Apple's haptic table, if this macOS still has it)
4. Open PacketLogger, enter your password if asked, and start a new trace (File > New, or it starts
   on launch). Leave it running for the whole session.
5. Turn the trackpad OFF (switch on its edge), wait 5 s, turn it ON. Wait until it reconnects.
   (This records the setup bytes macOS sends when the trackpad connects.)
6. System Settings > Trackpad > Point & Click. With about 5 s pause between each:
   - Turn "Force Click and haptic feedback" OFF, then ON.
   - Set Click to Light, then Medium, then Firm, then back to Medium.
   - Turn "Silent clicking" ON, then OFF (if your macOS shows it).
7. Open TextEdit, type a word. Then, with about 3 s between each:
   - 5 normal clicks.
   - 5 deep presses on the word (press until you feel the second "thunk" and Look Up opens; Esc to close).
   - 5 slow presses: press to the click, hold 2 s, push to the deep click, hold 2 s, release.
   Write down the clock time (hh:mm:ss) when you start each group.
8. Hands off the trackpad. In Terminal run:
   swift mtactuate.swift sweep 2>&1 | tee sweep.log
   It waits 5 s, then fires haptic IDs 1-6, 15 and 16, three times each, 2 s apart, printing the time of
   each. You will feel a range of buzzes. Then run:
   swift mtactuate.swift fire 6 6 6 --u3 0 2>&1 | tee fire-u3zero.log
9. Repeat steps 7's deep-press group once with Force Click turned OFF (for comparison), then turn it back ON.
10. In PacketLogger: File > Save As, name it mt2-capture.pklg, save in ~/mac-capture.
11. Run: bash collect.sh   It prints the path of a .zip. Send that zip, plus your written-down times,
    back to the bot (upload it to a shared drive, or attach it to an email to yourself).

## Safety notes
- PacketLogger only records. The Swift script only asks the trackpad to buzz, using the same private
  Apple API that apps like HapticKey use. Nothing is written to the trackpad's firmware.
- The capture includes this Mac's Bluetooth traffic for the session (for example AirPods, keyboard).
  If you prefer, turn other Bluetooth devices off during the capture.
- Optional USB capture is not needed; macOS needs System Integrity Protection changes for that. Skip it.

## On the Linux side (for the bot)
python3 parse_pklg.py mt2-capture.pklg            # host->trackpad commands only
python3 parse_pklg.py mt2-capture.pklg --all      # include touch reports
Look for: SET_REPORT feature "f2 21 xx" (host-click mode), "f2 22"/"f2 23" (click config),
DATA output "f2 53 ..." (one-shot actuations), and anything new at the deep-press times.
