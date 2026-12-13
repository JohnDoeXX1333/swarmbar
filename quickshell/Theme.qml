pragma Singleton
import QtQuick
import Quickshell
import Quickshell.Io

Singleton {
    id: root

    // Vivid wallpaper-synced palette (updated live via matugen -> theme.json)
    property color primary: "#00d9f8"
    property color secondary: "#89b4fa"
    property color tertiary: "#a3caf4"
    property color surfaceLowest: "#0c0f16"
    property color surfaceLow: "#131822"
    property color surface: "#181e2a"
    property color surfaceHigh: "#222938"
    property color textPrimary: "#edf2ff"
    property color textMuted: "#a6b0c7"
    property color outline: "#454f66"
    property color errorColor: "#f38ba8"

    // Curated semantic accents (preserved across wallpapers for visual clarity)
    readonly property color claudeAccent: "#f5a97f"
    readonly property color claudeAccent2: "#eb8352"
    readonly property color success: "#a6e3a1"
    readonly property color success2: "#74e0b8"
    readonly property color warning: "#f9e2af"
    readonly property color criticalBg: "#28131d"
    readonly property color criticalAccent: "#f38ba8"
    readonly property color criticalAccent2: "#eba0ac"

    readonly property string fontSans: "Adwaita Sans"
    readonly property string fontMono: "BlexMono Nerd Font"

    function withAlpha(col, a) {
        return Qt.rgba(col.r, col.g, col.b, a)
    }

    function applyJson(raw) {
        if (!raw || raw.trim().length === 0) return
        try {
            const obj = JSON.parse(raw)
            if (obj.primary) primary = obj.primary
            if (obj.secondary) secondary = obj.secondary
            if (obj.tertiary) tertiary = obj.tertiary
            if (obj.surface_lowest) surfaceLowest = obj.surface_lowest
            if (obj.surface_low) surfaceLow = obj.surface_low
            if (obj.surface) surface = obj.surface
            if (obj.surface_high) surfaceHigh = obj.surface_high
            if (obj.on_surface) textPrimary = obj.on_surface
            if (obj.on_surface_variant) textMuted = obj.on_surface_variant
            if (obj.outline) outline = obj.outline
            if (obj.error) errorColor = obj.error
        } catch (e) {
            console.warn("Theme.qml JSON parse error:", e)
        }
    }

    FileView {
        id: themeFile
        path: (Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")) + "/quickshell/theme.json"
        watchChanges: true
        preload: true
        onLoaded: root.applyJson(text())
        onFileChanged: reload()
    }
}
