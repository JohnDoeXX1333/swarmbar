import Quickshell
import Quickshell.Io

ShellRoot {
    id: root

    NotificationsOverlay {
        id: notifs
        onTerminalAgentHint: agents.refreshNow()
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
        function spawn(): void { agents.openSpawn(true) }
    }

    IpcHandler {
        target: "notif"
        function setPaused(state: string): void {
            notifs.setPaused(state === "true" || state === "1" || state === "on")
        }
        function dismissAll(): void { notifs.dismissAll() }
    }
}
