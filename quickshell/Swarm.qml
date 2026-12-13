pragma Singleton
import QtQuick
import Quickshell
import Quickshell.Io

// Swarmbar design tokens, shared by AgentsOverlay and NotificationsOverlay.
// Three switchable themes:
//   warm       Warm graphite surfaces (default)
//   classic    Neutral monochrome graphite (the original Swarmbar look)
//   wallpaper  Surfaces follow the live matugen palette from Theme.qml
// Semantic hues stay fixed (or are guarded against collisions in the wallpaper
// theme) so "needs input" always reads the same no matter what is on screen.
// The choice persists in $HOME/.local/state/swarmbar/theme.
Singleton {
    id: root

    property string themeId: "warm"
    property var trackedKinds: ({})
    property var trackedT3Titles: ([])
    property var trackedTerminalSessions: ([])

    readonly property string stateDir: Quickshell.env("HOME") + "/.local/state/swarmbar"
    readonly property string statePath: stateDir + "/theme"

    readonly property var warmPalette: ({
        sunken: "#161513", base: "#1d1c19", raised: "#282623", raisedHi: "#33302c",
        line: "#3b3833", lineSoft: "#2b2926",
        text: "#f4f1ea", textSub: "#c2bcb0", textDim: "#958f83", textFaint: "#6f6a61",
        attention: "#ffb02e", attentionInk: "#231803", error: "#ff7a68",
        running: "#82b1ff", ready: "#6dd492", idle: "#77726a",
        shadow: "#a6000000", shadowSoft: "#99000000"
    })

    readonly property var classicPalette: ({
        sunken: "#0d0d0f", base: "#111113", raised: "#18181b", raisedHi: "#232327",
        line: "#27272a", lineSoft: "#1d1d20",
        text: "#f4f4f5", textSub: "#d4d4d8", textDim: "#a1a1aa", textFaint: "#71717a",
        attention: "#eab308", attentionInk: "#111113", error: "#ef4444",
        running: "#d4d4d8", ready: "#4ade80", idle: "#52525b",
        shadow: "#b3000000", shadowSoft: "#a6000000"
    })

    // Wallpaper accent for "running", unless it would be confused with the
    // amber attention hue or the green ready hue; then fall back to calm blue.
    readonly property color wallpaperRunning: {
        const p = Theme.primary
        const h = p.hslHue * 360
        const sat = p.hslSaturation
        const nearAmber = h >= 15 && h <= 65
        const nearGreen = h >= 95 && h <= 165
        const nearRed = h <= 15 || h >= 335
        if (sat < 0.25 || nearAmber || nearGreen || nearRed) return "#82b1ff"
        return p
    }

    readonly property var wallpaperPalette: ({
        sunken: Theme.surfaceLowest,
        base: Theme.surfaceLow,
        raised: Theme.surface,
        raisedHi: Theme.surfaceHigh,
        line: mix(Theme.surfaceHigh, Theme.outline, 0.55),
        lineSoft: mix(Theme.surfaceLow, Theme.outline, 0.32),
        text: Theme.textPrimary,
        textSub: mix(Theme.textPrimary, Theme.textMuted, 0.5),
        textDim: Theme.textMuted,
        textFaint: mix(Theme.textMuted, Theme.surfaceLow, 0.35),
        attention: "#ffb02e",
        attentionInk: "#231803",
        error: "#ff7a68",
        running: wallpaperRunning,
        ready: "#6dd492",
        idle: mix(Theme.textMuted, Theme.surfaceLow, 0.45),
        shadow: "#a6000000",
        shadowSoft: "#99000000"
    })

    readonly property var pal: themeId === "classic" ? classicPalette
        : themeId === "wallpaper" ? wallpaperPalette
        : warmPalette

    readonly property var themes: [
        { id: "warm", label: "Warm", swatch: warmPalette.raisedHi, accent: warmPalette.attention },
        { id: "classic", label: "Classic", swatch: classicPalette.raisedHi, accent: classicPalette.textSub },
        { id: "wallpaper", label: "Wallpaper", swatch: Theme.surfaceHigh, accent: Theme.primary }
    ]

    // Surfaces, darkest to lightest
    property color sunken: pal.sunken
    property color base: pal.base
    property color raised: pal.raised
    property color raisedHi: pal.raisedHi
    property color line: pal.line
    property color lineSoft: pal.lineSoft

    // Ink
    property color text: pal.text
    property color textSub: pal.textSub
    property color textDim: pal.textDim
    property color textFaint: pal.textFaint

    // Semantic status hues
    property color attention: pal.attention
    property color attentionInk: pal.attentionInk
    property color error: pal.error
    property color running: pal.running
    property color ready: pal.ready
    property color idle: pal.idle

    // Elevation
    property color shadow: pal.shadow
    property color shadowSoft: pal.shadowSoft

    readonly property int fadeMs: 160
    Behavior on sunken { ColorAnimation { duration: root.fadeMs } }
    Behavior on base { ColorAnimation { duration: root.fadeMs } }
    Behavior on raised { ColorAnimation { duration: root.fadeMs } }
    Behavior on raisedHi { ColorAnimation { duration: root.fadeMs } }
    Behavior on line { ColorAnimation { duration: root.fadeMs } }
    Behavior on lineSoft { ColorAnimation { duration: root.fadeMs } }
    Behavior on text { ColorAnimation { duration: root.fadeMs } }
    Behavior on textSub { ColorAnimation { duration: root.fadeMs } }
    Behavior on textDim { ColorAnimation { duration: root.fadeMs } }
    Behavior on textFaint { ColorAnimation { duration: root.fadeMs } }
    Behavior on attention { ColorAnimation { duration: root.fadeMs } }
    Behavior on attentionInk { ColorAnimation { duration: root.fadeMs } }
    Behavior on error { ColorAnimation { duration: root.fadeMs } }
    Behavior on running { ColorAnimation { duration: root.fadeMs } }
    Behavior on ready { ColorAnimation { duration: root.fadeMs } }
    Behavior on idle { ColorAnimation { duration: root.fadeMs } }

    function isTheme(id) {
        for (let i = 0; i < themes.length; i++) {
            if (themes[i].id === id) return true
        }
        return false
    }

    function setTheme(id) {
        const next = String(id || "").trim().toLowerCase()
        if (!isTheme(next)) {
            console.warn("Swarm: unknown theme", id)
            return
        }
        themeId = next
        saveProc.command = ["sh", "-c",
            "mkdir -p \"$1\" && printf '%s\\n' \"$2\" > \"$1/theme.tmp\" && mv -f \"$1/theme.tmp\" \"$1/theme\"",
            "swarm-theme", stateDir, next]
        saveProc.running = false
        saveProc.running = true
    }

    function cycleTheme() {
        let idx = 0
        for (let i = 0; i < themes.length; i++) {
            if (themes[i].id === themeId) idx = i
        }
        setTheme(themes[(idx + 1) % themes.length].id)
    }

    function currentThemeLabel() {
        for (let i = 0; i < themes.length; i++) {
            if (themes[i].id === themeId) return themes[i].label
        }
        return "Warm"
    }

    Process { id: saveProc }

    // Missing file on first run is normal: stay on the default silently.
    FileView {
        id: themeFile
        path: root.statePath
        preload: true
        printErrors: false
        watchChanges: true
        onLoaded: {
            const id = text().trim().toLowerCase()
            if (root.isTheme(id) && id !== root.themeId) root.themeId = id
        }
        onFileChanged: reload()
    }

    function alpha(c, a) {
        return Qt.rgba(c.r, c.g, c.b, a)
    }

    function mix(a, b, t) {
        return Qt.rgba(a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t, a.b + (b.b - a.b) * t, 1)
    }

    function statusColor(st) {
        if (st === "waiting" || st === "attention") return attention
        if (st === "error") return error
        if (st === "working") return running
        if (st === "done" || st === "ready") return ready
        return idle
    }

    function statusLabel(st) {
        if (st === "waiting" || st === "attention") return "Needs input"
        if (st === "error") return "Failed"
        if (st === "working") return "Running"
        if (st === "done" || st === "ready") return "Ready"
        return "Idle"
    }

    // Harness kind -> glyph name understood by SwarmGlyph
    function toolGlyph(kind) {
        const k = (kind || "").toLowerCase()
        if (k === "t3") return "command"
        if (k === "claude") return "spark"
        if (k === "codex") return "prompt"
        if (k === "omp" || k === "pi") return "pi"
        if (k === "agy") return "arch"
        if (k === "herdr") return "panes"
        return "agent"
    }

    function toolLabel(kind) {
        const k = (kind || "").toLowerCase()
        if (k === "t3") return "T3"
        if (k === "claude") return "Claude"
        if (k === "omp") return "OMP"
        if (k === "pi") return "Pi"
        if (k === "agy") return "Agy"
        if (k === "herdr") return "Herdr"
        if (k === "codex") return "Codex"
        return kind || "Agent"
    }
}
