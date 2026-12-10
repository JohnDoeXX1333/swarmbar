pragma Singleton
import QtQuick
import Quickshell

// Swarmbar design tokens, shared by AgentsOverlay and NotificationsOverlay.
// Warm graphite surfaces (no blue or navy cast) with four fixed semantic hues.
// The semantic hues are deliberately NOT wallpaper-driven, so "needs input"
// always reads the same no matter what matugen generates.
Singleton {
    id: root

    // Surfaces, darkest to lightest
    readonly property color sunken: "#161513"
    readonly property color base: "#1d1c19"
    readonly property color raised: "#282623"
    readonly property color raisedHi: "#33302c"
    readonly property color line: "#3b3833"
    readonly property color lineSoft: "#2b2926"

    // Ink
    readonly property color text: "#f4f1ea"
    readonly property color textSub: "#c2bcb0"
    readonly property color textDim: "#958f83"
    readonly property color textFaint: "#6f6a61"

    // Semantic status hues
    readonly property color attention: "#ffb02e"
    readonly property color attentionInk: "#231803"
    readonly property color error: "#ff7a68"
    readonly property color running: "#82b1ff"
    readonly property color ready: "#6dd492"
    readonly property color idle: "#77726a"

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
