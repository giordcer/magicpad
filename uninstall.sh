#!/usr/bin/env bash
# magicpad uninstaller.
#   ./uninstall.sh [--purge]       remove the user install (--purge also deletes ~/.config/magicpad)
#   sudo ./uninstall.sh --system   remove the udev rule and boot module config
set -euo pipefail
PY=/usr/bin/python3

if [[ "${1:-}" == "--system" ]]; then
  [[ $EUID -eq 0 ]] || { echo "run as root: sudo $0 --system"; exit 1; }
  rm -f /etc/udev/rules.d/70-magicpad.rules /etc/modules-load.d/magicpad.conf
  udevadm control --reload
  udevadm trigger --action=change --subsystem-match=input
  udevadm trigger --action=change --subsystem-match=hidraw
  echo "removed magicpad udev rule and modules-load entry (hid_magicmouse is the stock kernel driver; it stays loaded)"
  exit 0
fi
[[ $EUID -ne 0 ]] || { echo "run the user uninstall WITHOUT sudo"; exit 1; }
share="$HOME/.local/share/magicpad"
systemctl --user disable --now magicpad.service 2>/dev/null || true
rm -f "$HOME/.config/systemd/user/magicpad.service"
systemctl --user daemon-reload || true
rm -f "$HOME/.local/bin/magicpadctl" "$HOME/.local/bin/magicpad-tuner" "$HOME/.local/bin/magicpad-daemon"
rm -f "$HOME/.local/share/applications/magicpad-tuner.desktop"
# remove only the [Libinput][...][magicpad ...] groups KWin created for the virtual devices
rc="$HOME/.config/kcminputrc"
if [[ -f "$rc" ]] && grep -q 'magicpad' "$rc"; then
  mkdir -p "$share/backup"
  cp -p "$rc" "$share/backup/kcminputrc.before-uninstall.$(date +%Y%m%d-%H%M%S)"
  "$PY" - "$rc" <<'PYEOF'
import sys
p = sys.argv[1]
out, skip = [], False
for line in open(p).read().splitlines(keepends=True):
    s = line.strip()
    if s.startswith("[") and s.endswith("]"):
        skip = "magicpad" in s
    if not skip:
        out.append(line)
open(p, "w").write("".join(out))
PYEOF
  echo "removed magicpad device groups from ~/.config/kcminputrc (backup in $share/backup)"
fi
rm -rf "$share/magicpad" "$share/installed" "${XDG_RUNTIME_DIR:-/tmp}/magicpad"
if [[ "${1:-}" == "--purge" ]]; then
  rm -rf "$HOME/.config/magicpad"
  echo "config deleted"
else
  echo "kept your config in ~/.config/magicpad (use --purge to delete); backups kept in $share/backup"
fi
echo "magicpad user part removed; the stock driver is active."
if [[ -f /etc/udev/rules.d/70-magicpad.rules ]]; then
  echo "To also remove the root part:  sudo $0 --system"
fi
