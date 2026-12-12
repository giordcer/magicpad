#!/usr/bin/env bash
# magicpad installer.
#   ./install.sh                 user install (no root): files in ~/.local, systemd --user service, config
#   sudo ./install.sh --system   one-time root step: udev access rule + load hid_magicmouse at boot
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY=/usr/bin/python3

system_install() {
  [[ $EUID -eq 0 ]] || { echo "run as root: sudo $0 --system"; exit 1; }
  install -Dm644 "$HERE/packaging/70-magicpad.rules" /etc/udev/rules.d/70-magicpad.rules
  install -Dm644 "$HERE/packaging/magicpad-modules.conf" /etc/modules-load.d/magicpad.conf
  modprobe hid_magicmouse || true
  modprobe uinput || true
  udevadm control --reload
  udevadm trigger --action=change --subsystem-match=input
  udevadm trigger --action=change --subsystem-match=hidraw
  udevadm trigger --action=change --subsystem-match=misc --sysname-match=uinput
  echo "magicpad system part installed: /etc/udev/rules.d/70-magicpad.rules, /etc/modules-load.d/magicpad.conf"
  echo "(remove with: sudo $HERE/uninstall.sh --system)"
}

user_install() {
  [[ $EUID -ne 0 ]] || { echo "run the user install WITHOUT sudo: ./install.sh"; exit 1; }
  "$PY" -c 'import sys, tomllib; assert sys.version_info >= (3, 11)' || { echo "need /usr/bin/python3 >= 3.11"; exit 1; }
  local share="$HOME/.local/share/magicpad" bin="$HOME/.local/bin" ts mod
  ts="$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$share/backup" "$bin" "$HOME/.config/systemd/user" "$HOME/.local/share/applications"
  # back up the KDE input config we may touch (KWin stores the virtual devices' settings there)
  if [[ -f "$HOME/.config/kcminputrc" ]]; then
    cp -p "$HOME/.config/kcminputrc" "$share/backup/kcminputrc.$ts"
    echo "backed up ~/.config/kcminputrc -> $share/backup/kcminputrc.$ts"
  fi
  rm -rf "$share/magicpad"
  cp -r "$HERE/magicpad" "$share/magicpad"
  find "$share/magicpad" -name '__pycache__' -prune -exec rm -rf {} +
  for tool in magicpadctl magicpad-tuner magicpad-daemon; do
    case $tool in
      magicpadctl) mod=magicpad.cli ;; magicpad-tuner) mod=magicpad.tuner ;; magicpad-daemon) mod=magicpad.daemon ;;
    esac
    printf '#!/bin/sh\n# installed by magicpad\nPYTHONPATH="%s" exec %s -m %s "$@"\n' "$share" "$PY" "$mod" > "$bin/$tool"
    chmod +x "$bin/$tool"
  done
  sed "s|@SHARE@|$share|g; s|@PY@|$PY|g" "$HERE/packaging/magicpad.service" > "$HOME/.config/systemd/user/magicpad.service"
  sed "s|@BIN@|$bin|g" "$HERE/packaging/magicpad-tuner.desktop" > "$HOME/.local/share/applications/magicpad-tuner.desktop"
  PYTHONPATH="$share" "$PY" -c 'from magicpad import config; print("config:", config.ensure())'
  echo "$ts" > "$share/installed"
  systemctl --user daemon-reload
  systemctl --user enable magicpad.service >/dev/null 2>&1
  systemctl --user restart magicpad.service
  echo "magicpad installed. Service: systemctl --user status magicpad"
  if [[ ! -f /etc/udev/rules.d/70-magicpad.rules ]] || ! cmp -s "$HERE/packaging/70-magicpad.rules" /etc/udev/rules.d/70-magicpad.rules; then
    echo
    echo ">>> The root step is needed (new install or the udev rule changed):"
    echo ">>>   sudo $HERE/install.sh --system"
  fi
  echo "Tune it with: magicpad-tuner   (or magicpadctl list / set / preset)"
}

case "${1:-}" in
  --system) system_install ;;
  ""|--user) user_install ;;
  *) echo "usage: $0 [--system]"; exit 2 ;;
esac
