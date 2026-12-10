// Swarmbar demo stage. Runs the real Swarmbar overlays (AgentsOverlay,
// NotificationsOverlay, Swarm, SwarmGlyph, Theme) inside a headless sway
// session, over a background plate that the director swaps through IPC.
// director.mjs copies this file next to symlinks of ../../quickshell/*.qml
// in a throwaway HOME, so the host Quickshell and its state are untouched.
import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

ShellRoot {
    id: root

    property string platePath: Quickshell.env("SWARMBAR_STAGE_PLATE") || ""
    property real plateDim: 0.0

    // Background plate: a real Hyprland workspace capture or the bare wallpaper
    PanelWindow {
        id: plateWindow
        WlrLayershell.layer: WlrLayer.Background
        WlrLayershell.namespace: "swarmbar-stage-plate"
        WlrLayershell.exclusionMode: ExclusionMode.Ignore
        anchors { top: true; bottom: true; left: true; right: true }
        color: "#161513"

        Image {
            anchors.fill: parent
            source: root.platePath.length > 0 ? ("file://" + root.platePath) : ""
            fillMode: Image.Stretch
            asynchronous: false
            cache: true
            smooth: true
            mipmap: true
        }

        Rectangle {
            anchors.fill: parent
            color: "#000000"
            opacity: root.plateDim
            Behavior on opacity { NumberAnimation { duration: 600; easing.type: Easing.InOutQuad } }
        }
    }

    NotificationsOverlay {
        id: notifs
        soundEnabled: false
    }

    AgentsOverlay {
        id: agents
        onAgentNudge: function(appName, summary, body, kind, timeoutMs, agentId) {
            notifs.pushLocal(appName, summary, body, kind, timeoutMs, agentId)
        }
    }

    IpcHandler {
        target: "agents"
        function toggle(): void { agents.toggle() }
        function open(): void { if (!agents.open) agents.toggle() }
        function close(): void { agents.close() }
        function refresh(): void { agents.refreshNow() }
        function ackAll(): void { agents.ackAll() }
        function setTheme(name: string): void { Swarm.setTheme(name) }
        function cycleTheme(): void { Swarm.cycleTheme() }
    }

    IpcHandler {
        target: "demo"
        function plate(path: string): void { root.platePath = path }
        function dim(level: real): void { root.plateDim = level }
        function toast(appName: string, summary: string, body: string, kind: string, timeoutMs: int, agentId: string): void {
            notifs.pushLocal(appName, summary, body, kind, timeoutMs, agentId)
        }
        function toastJump(agentId: string): void {
            notifs.jumpToAgent(agentId)
            notifs.pushLocal("", "", "", "resolve", 0, agentId)
        }
        function dismissAll(): void { notifs.dismissAll() }
    }
}
