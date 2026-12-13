# Swarmbar

**See which of your AI agents needs you. Jump there in one key.**

![Swarmbar hero showcase](assets/swarmbar-hero.gif)

> Full 1080p showcase video: [`assets/swarmbar-showcase.mp4`](assets/swarmbar-showcase.mp4)

---

## Why

When you run 5 to 15 coding agents across Hyprland workspaces (Claude Code, OMP, T3 Code, Agy, Codex, OpenCode, Herdr), one of them is always sitting quietly on a permission prompt, a failed migration, or a finished run from 18 minutes ago while you're three workspaces away.

Swarmbar puts a tiny status pill in Waybar, gives you a `Super + B` command-palette drawer sorted by urgency, and taps you gently if you forget a blocked agent. Zero pip installs, zero background daemons beyond Quickshell.

---

## What you get

### 1. Waybar status pill
Always visible at a glance: **`2! · 3 · ✓2`** (needs you, input or failed · running · ready to review). It turns amber while anything is blocked. Left-click opens the drawer; right-click clears finished and waiting badges.

![Waybar pill](assets/waybar-pill.png)

### 2. Command-palette drawer (`Super + B`)
A Warm Graphite panel sorted by who actually needs you. **Needs input** and **Failed** agents get bordered amber and coral cards with the exact prompt or error line (`Allow: rm -rf node_modules && npm ci?`, `Migration 0042 failed: column exists`). **Running** and **Ready** agents are flat rows; idle sessions fold into one line you can browse. Every row carries a vector harness mark (Claude, Codex, OMP, Agy, T3, Herdr), its workspace and age. The header doubles as a clickable filter bar (`2 needs input · 3 running · 2 ready · 30 idle`). Press **`1`** to **`9`** (or click any row) to teleport Hyprland straight to that workspace and window, or deep-link into an exact T3 Code thread.

![Swarmbar drawer](assets/drawer.png)

### 3. Click-to-jump OS notifications
Blocked agents get **sticky** amber (needs input) or coral (failed) toasts with a **Jump** button and `×`. They have no countdown and stay until you jump, dismiss, or the agent stops being blocked, at which point they retire on their own. Finished runs get **transient** green Ready toasts that drain a countdown bar and leave. If a waiting agent sits untouched for 5 minutes, Swarmbar sends a gentle re-nudge (respects DND). Claude Code's `idle_prompt` noise is ignored.

![Swarmbar notification toast](assets/toast.png)

### 4. Search every session
Press **`/`** (or `Ctrl + F`) in the drawer and type. The list filters live across running and idle sessions (title, project, tool, detail, `ws N`) with a match count, and `Enter` jumps to the top hit.

![Swarmbar live search](assets/search.png)

### 5. Themes
Three themes that recolour the drawer and toasts together, live:

- **Warm** (default): warm graphite surfaces
- **Classic**: neutral monochrome graphite
- **Wallpaper**: surfaces follow your matugen palette (`~/.config/quickshell/theme.json`), so the drawer matches the wallpaper you are looking at

Semantic hues stay fixed in every theme: amber always means needs input, coral failed, green ready.

![Warm, Classic and Wallpaper themes](assets/themes.png)

In the drawer press **`T`** to open the picker and **`1`** to **`3`** to choose, or **`Shift + T`** to cycle. From scripts or keybinds:

```bash
qs ipc call agents setTheme warm      # warm | classic | wallpaper
qs ipc call agents cycleTheme
```

The choice persists in `~/.local/state/swarmbar/theme`.

---

## Install

### Requirements
- **Hyprland** (classic `hyprland.conf` or Hyprland Lua `bind.lua`)
- **Waybar**
- **Quickshell**
- **Python 3.10+** (standard library only, no `pip install`)

### Quick setup

```bash
git clone https://github.com/JohnDoeXX1333/swarmbar.git
cd swarmbar
chmod +x install.sh
./install.sh
```

Then wire up the three config snippets:

1. **Waybar**: add [`waybar/module.jsonc`](waybar/module.jsonc) to `~/.config/waybar/config` (`modules-center` or `group/center`) and [`waybar/style.css`](waybar/style.css) to `~/.config/waybar/style.css`.
2. **Hyprland**: add the binds from [`hypr/bind.conf`](hypr/bind.conf) (or [`hypr/bind.lua`](hypr/bind.lua)):
   ```ini
   bind = SUPER, B, exec, qs ipc call agents toggle
   bind = SUPER SHIFT, B, exec, qs ipc call agents spawn
   ```
3. **Claude Code hooks (optional, recommended)**: merge [`claude/hooks.json`](claude/hooks.json) into `~/.claude/settings.json` for instant `working` / `waiting` / `done` updates.

Reload Quickshell, Waybar (`pkill -SIGUSR2 waybar`), and Hyprland (`hyprctl reload`), then hit **`Super + B`**.

---

## Supported agents

| Harness | Detection | Click / `1`-`9` Jump |
|---|---|---|
| **Claude Code** | Hyprland window + `/proc` + Claude hooks (`UserPromptSubmit`, `Notification`, `Stop`) | Exact workspace & terminal window |
| **T3 Code** | Read-only SQLite query on `~/.t3/userdata/statev2.sqlite` | Exact workspace, window & **deep-link to exact thread** (`t3code://threads/...`) |
| **OMP** | Hyprland window + `/proc` + Braille spinner detection | Exact workspace & terminal window |
| **Agy / Agy2** | Hyprland window + `/proc` / Docker host detection | Exact workspace & terminal window |
| **Codex / OpenCode / Pi / Gemini CLI** | Hyprland window + `/proc` + title spinner detection | Exact workspace & terminal window |
| **Herdr** | `hd-talk list` pane status (`working`, `blocked`, `error`, `idle`) | Herdr window |

---

## Keybindings

| Key | Action |
|---|---|
| `Super + B` | Toggle Swarmbar drawer |
| `Super + Shift + B` | Open inline T3 Code spawn composer directly (`qs ipc call agents spawn`) |
| `N` | Open inline T3 Code spawn composer from the drawer (`Ctrl+P` project, `Ctrl+M` model, `Ctrl+E` effort, `Enter` spawn) |
| `/` or `Ctrl + F` | Search across all active & idle sessions (title, project, tool, `ws N`) |
| `1`-`9` | Instant jump to slot 1 to 9 |
| `↑` / `↓` or `j` / `k` | Move selection |
| `Enter` | Jump to selected agent |
| `Tab` / `Shift + Tab` | Cycle filter (`All` → `Needs you` → `Running` → `Ready` → `Idle`) |
| `T` | Open the theme picker, then `1` to `3` to pick |
| `Shift + T` | Cycle themes |
| `c` | Acknowledge / clear selected waiting or finished row |
| `Esc` | Clear search query, or close drawer |

---

## How it works

```
Hyprland IPC (clients + activewindow) ─┐
/proc process tree (single pass)       ├─► agent-radar.py ──► Waybar pill (RTMIN+12)
T3 Code SQLite (read-only URI)         │         │
Herdr (hd-talk list)                   │         ▼
Claude Code hooks (runtime JSON)       ─┘   AgentsOverlay.qml ──► NotificationsOverlay.qml
```

`agent-radar.py` runs in ~120ms using only Python's standard library. It diffs each agent's status against `$XDG_RUNTIME_DIR/agent-radar/state.json`, auto-acknowledges terminal agents when you focus them manually, and emits structured nudge events directly into Quickshell's notification overlay.

### Demo / fixture mode

Test the UI or record clean screenshots without exposing real sessions. `demo/fixture.json` is a synthetic swarm (7 active agents, 30 idle sessions, `dev@box`, `~/code/...`), and `demo/states/01.json` to `05.json` are the later states used by the showcase:

```bash
SWARMBAR_FIXTURE=./demo/fixture.json python3 quickshell/agent-radar.py snapshot
SWARMBAR_FIXTURE=./demo/fixture.json python3 quickshell/agent-radar.py waybar
```

The showcase video, GIF and stills are real recordings: `demo/director.mjs` runs the actual Quickshell overlays and Waybar module inside a private headless sway session (own `HOME`, runtime dir, D-Bus and Wayland socket, stubbed `hyprctl`) over workspace plates captured from a real Hyprland session (`demo/plates`), and `demo/render_showcase.mjs` only adds camera moves, cursor, keycaps and captions.

```bash
node demo/director.mjs record        # one continuous 60 fps take of the real UI
node demo/director.mjs stills        # README stills at scale 2
node demo/render_showcase.mjs        # assets/swarmbar-showcase.mp4 + assets/swarmbar-hero.gif
```

---

## Configuration

All knobs live at the top of [`quickshell/agent-radar.py`](quickshell/agent-radar.py):
- `RENUDGE_INTERVAL_SEC = 300`: seconds before a gentle ADHD re-nudge fires (default: 5 minutes)
- `MAX_RENUDGES = 3`: cap on re-nudges per waiting agent
- `DONE_RECENT_WINDOW_SEC = 45 * 60`: how long recently finished sessions stay in `Ready`

DND / pause state is controlled via `qs ipc call notif setPaused true|false`.

---

## Limits & roadmap

- **Hyprland-only** for now (uses `hyprctl` for window discovery and focus).
- **Non-hooked CLIs** (OMP, Codex, Agy) rely on terminal title spinners for `working` state; native hook support is planned as those CLIs expose lifecycle hooks.
- **T3 Code deep-linking** requires T3 Code desktop v2 (`statev2.sqlite` + `t3code://threads/<env>/<id>`).

---

## Support

If Swarmbar saves you from losing track of agents, you can support the project here:

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-support-ffdd00?style=flat&logo=buy-me-a-coffee&logoColor=000000)](https://buymeacoffee.com/codern1333)

---

## License

[MIT](LICENSE)
