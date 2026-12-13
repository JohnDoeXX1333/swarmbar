#!/usr/bin/env bash
set -euo pipefail

QS_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/quickshell"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p "$QS_DIR"

echo "Installing Swarmbar into $QS_DIR ..."
install -m 755 "$SCRIPT_DIR/quickshell/agent-radar.py" "$QS_DIR/agent-radar.py"
install -m 644 "$SCRIPT_DIR/quickshell/Swarm.qml" "$QS_DIR/Swarm.qml"
install -m 644 "$SCRIPT_DIR/quickshell/SwarmGlyph.qml" "$QS_DIR/SwarmGlyph.qml"
install -m 644 "$SCRIPT_DIR/quickshell/SpawnComposer.qml" "$QS_DIR/SpawnComposer.qml"
install -m 644 "$SCRIPT_DIR/quickshell/AgentsOverlay.qml" "$QS_DIR/AgentsOverlay.qml"
if [[ -f "$QS_DIR/NotificationsOverlay.qml" ]] && ! grep -q "Swarm\." "$QS_DIR/NotificationsOverlay.qml"; then
  cp "$QS_DIR/NotificationsOverlay.qml" "$QS_DIR/NotificationsOverlay.qml.bak-swarmbar"
  echo "Backed up existing NotificationsOverlay.qml to $QS_DIR/NotificationsOverlay.qml.bak-swarmbar"
fi
install -m 644 "$SCRIPT_DIR/quickshell/NotificationsOverlay.qml" "$QS_DIR/NotificationsOverlay.qml"

if [[ ! -f "$QS_DIR/Theme.qml" ]]; then
  install -m 644 "$SCRIPT_DIR/quickshell/Theme.qml" "$QS_DIR/Theme.qml"
fi
SHELL_MERGED=1
if [[ ! -f "$QS_DIR/shell.qml" ]]; then
  install -m 644 "$SCRIPT_DIR/quickshell/shell.example.qml" "$QS_DIR/shell.qml"
else
  SHELL_MERGED=0
fi
if [[ ! -f "$QS_DIR/qmldir" ]]; then
  install -m 644 "$SCRIPT_DIR/quickshell/qmldir.example" "$QS_DIR/qmldir"
  # Preserve existing sibling QML components in $QS_DIR (creating a qmldir hides undeclared .qml types)
  for qml in "$QS_DIR"/*.qml; do
    [[ -f "$qml" ]] || continue
    base="$(basename "$qml")"
    stem="${base%.qml}"
    [[ "$stem" == "shell" || "$stem" == "shell.example" ]] && continue
    [[ "$stem" =~ ^[A-Z][A-Za-z0-9_]*$ ]] || continue
    grep -Eq "^[[:space:]]*(singleton[[:space:]]+)?${stem}[[:space:]]+" "$QS_DIR/qmldir" && continue
    if grep -Eiq '^[[:space:]]*pragma[[:space:]]+Singleton\b' "$qml"; then
      echo "singleton $stem 1.0 $base" >> "$QS_DIR/qmldir"
    else
      echo "$stem 1.0 $base" >> "$QS_DIR/qmldir"
    fi
  done
else
  if [[ -s "$QS_DIR/qmldir" && -n "$(tail -c1 "$QS_DIR/qmldir")" ]]; then
    printf '\n' >> "$QS_DIR/qmldir"
  fi
  grep -Eq '^[[:space:]]*singleton[[:space:]]+Theme[[:space:]]+' "$QS_DIR/qmldir" || echo "singleton Theme 1.0 Theme.qml" >> "$QS_DIR/qmldir"
  grep -Eq '^[[:space:]]*singleton[[:space:]]+Swarm[[:space:]]+' "$QS_DIR/qmldir" || echo "singleton Swarm 1.0 Swarm.qml" >> "$QS_DIR/qmldir"
  grep -Eq '^[[:space:]]*(singleton[[:space:]]+)?SwarmGlyph[[:space:]]+' "$QS_DIR/qmldir" || echo "SwarmGlyph 1.0 SwarmGlyph.qml" >> "$QS_DIR/qmldir"
  grep -Eq '^[[:space:]]*(singleton[[:space:]]+)?SpawnComposer[[:space:]]+' "$QS_DIR/qmldir" || echo "SpawnComposer 1.0 SpawnComposer.qml" >> "$QS_DIR/qmldir"
  grep -Eq '^[[:space:]]*(singleton[[:space:]]+)?AgentsOverlay[[:space:]]+' "$QS_DIR/qmldir" || echo "AgentsOverlay 1.0 AgentsOverlay.qml" >> "$QS_DIR/qmldir"
  grep -Eq '^[[:space:]]*(singleton[[:space:]]+)?NotificationsOverlay[[:space:]]+' "$QS_DIR/qmldir" || echo "NotificationsOverlay 1.0 NotificationsOverlay.qml" >> "$QS_DIR/qmldir"
fi

echo ""
echo "Done! Next steps:"
if [[ "$SHELL_MERGED" -eq 0 ]]; then
  echo "  0. Existing $QS_DIR/shell.qml was preserved: merge AgentsOverlay, NotificationsOverlay,"
  echo "     and the 'agents' IpcHandler from quickshell/shell.example.qml into your shell.qml"
fi
echo "  1. Add waybar/module.jsonc + waybar/style.css to ~/.config/waybar/"
echo "  2. Add hypr/bind.conf (or hypr/bind.lua) to ~/.config/hypr/"
echo "  3. (Optional) Merge claude/hooks.json into ~/.claude/settings.json"
echo "  4. Reload Quickshell, Waybar, and Hyprland, then press Super+B"
