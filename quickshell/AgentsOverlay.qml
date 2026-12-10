import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import Quickshell
import Quickshell.Wayland
import Quickshell.Io

Scope {
    id: agentsScope

    property bool open: false
    property bool pendingRefresh: false
    property bool searchOpen: false
    property string activeFilter: "all" // "all" | "waiting" | "working" | "done" | "idle"
    property string searchQuery: ""
    property int selectedIndex: 0

    property int waitingCount: 0
    property int errorCount: 0
    property int doneCount: 0
    property int workingCount: 0
    property int idleCount: 0
    property int totalCount: 0

    signal agentNudge(string appName, string summary, string body, string kind, int timeoutMs, string agentId)

    readonly property string helperPath: Quickshell.env("HOME") + "/.config/quickshell/agent-radar.py"

    ListModel { id: visibleModel }
    property var allActiveItems: ([])
    property var allIdleItems: ([])

    function toggle() {
        if (open) {
            close()
        } else {
            activeFilter = "all"
            searchOpen = false
            searchQuery = ""
            if (searchInput) searchInput.text = ""
            selectedIndex = 0
            refreshNow()
            open = true
            navFocusTimer.restart()
        }
    }

    function close() {
        open = false
        searchOpen = false
        searchQuery = ""
        if (searchInput) searchInput.text = ""
    }

    function openSearch() {
        searchOpen = true
        searchFocusTimer.restart()
    }

    function closeSearch() {
        searchQuery = ""
        if (searchInput) searchInput.text = ""
        searchOpen = false
        rebuildVisible()
        rootNav.forceActiveFocus()
    }

    function refreshNow() {
        if (pollProc.running) {
            pendingRefresh = true
            return
        }
        pendingRefresh = false
        pollWatchdog.restart()
        pollProc.running = true
    }

    function focusAgent(agentId) {
        if (!agentId) return
        actionProc.command = ["python3", helperPath, "focus", agentId]
        actionProc.running = false
        actionProc.running = true
        close()
        refreshSoon.restart()
    }

    function ackAgent(agentId) {
        if (!agentId) return
        actionProc.command = ["python3", helperPath, "ack", agentId]
        actionProc.running = false
        actionProc.running = true
        refreshSoon.restart()
    }

    function ackAll() {
        actionProc.command = ["python3", helperPath, "ack-all"]
        actionProc.running = false
        actionProc.running = true
        refreshSoon.restart()
    }

    function setFilter(f) {
        activeFilter = f
        selectedIndex = 0
        rebuildVisible()
    }

    function cycleFilter() {
        const order = ["all"]
        if (waitingCount + errorCount > 0) order.push("waiting")
        if (workingCount > 0) order.push("working")
        if (doneCount > 0) order.push("done")
        if (idleCount > 0) order.push("idle")
        const idx = order.indexOf(activeFilter)
        setFilter(order[(idx + 1) % order.length])
    }

    function moveSelection(delta) {
        const n = visibleModel.count
        if (n <= 0) return
        selectedIndex = (selectedIndex + delta + n) % n
        ensureSelectedVisible()
    }

    function ensureSelectedVisible() {
        const rowH = 50
        const yTop = selectedIndex * rowH
        const yBot = yTop + rowH + 20
        if (yTop < listFlick.contentY) {
            listFlick.contentY = Math.max(0, yTop - 8)
        } else if (yBot > listFlick.contentY + listFlick.height) {
            const maxY = Math.max(0, listFlick.contentHeight - listFlick.height)
            listFlick.contentY = Math.min(maxY, yBot - listFlick.height + 16)
        }
    }

    function jumpToSlot(slotOneBased) {
        const idx = slotOneBased - 1
        if (idx >= 0 && idx < visibleModel.count) {
            const row = visibleModel.get(idx)
            if (row && row.agentId) focusAgent(row.agentId)
        }
    }

    function jumpSelected() {
        if (selectedIndex >= 0 && selectedIndex < visibleModel.count) {
            const row = visibleModel.get(selectedIndex)
            if (row && row.agentId) focusAgent(row.agentId)
        }
    }

    function ackSelected() {
        if (selectedIndex >= 0 && selectedIndex < visibleModel.count) {
            const row = visibleModel.get(selectedIndex)
            if (row && row.agentId && row.status !== "working" && row.status !== "idle") {
                ackAgent(row.agentId)
            }
        }
    }

    // Crisp Obsidian Spectrum semantic palette
    function dotColor(st) {
        if (st === "waiting") return "#f5b951"
        if (st === "error") return "#fb7185"
        if (st === "working") return "#60a5fa"
        if (st === "done") return "#34d399"
        return "#64748b"
    }

    function sectionTitle(st) {
        if (st === "waiting" || st === "error") return "NEEDS INPUT"
        if (st === "working") return "RUNNING"
        if (st === "done") return "READY"
        return "IDLE"
    }

    function sectionKey(st) {
        if (st === "waiting" || st === "error") return "urgent"
        return st
    }

    function kindGlyph(k) {
        if (k === "claude") return "✦"
        if (k === "omp") return "π"
        if (k === "t3") return "⌘"
        if (k === "agy") return "◈"
        if (k === "herdr") return "⬡"
        return "●"
    }

    function kindLabel(k) {
        if (k === "t3") return "T3"
        if (k === "claude") return "Claude"
        if (k === "omp") return "OMP"
        if (k === "agy") return "Agy"
        if (k === "herdr") return "Herdr"
        if (k === "codex") return "Codex"
        return (k || "Agent")
    }

    function kindTint(k) {
        if (k === "claude") return "#fb923c"
        if (k === "t3") return "#38bdf8"
        if (k === "omp") return "#a78bfa"
        if (k === "agy") return "#34d399"
        if (k === "herdr") return "#fbbf24"
        return "#94a3b8"
    }

    function matchesSearch(item, tokens) {
        if (!tokens || tokens.length === 0) return true
        const hay = (
            (item.title || "") + " " +
            (item.project || "") + " " +
            (item.detail || "") + " " +
            (item.kind || "") + " " +
            kindLabel(item.kind) + " " +
            (item.status || "") + " " +
            (item.workspace > 0 ? ("ws" + item.workspace + " ws " + item.workspace) : "")
        ).toLowerCase()
        for (let i = 0; i < tokens.length; i++) {
            if (hay.indexOf(tokens[i]) === -1) return false
        }
        return true
    }

    // In-place ListModel diff so delegates and animations never reset on poll
    function syncListModel(model, rows) {
        let sameOrder = (model.count === rows.length)
        if (sameOrder) {
            for (let i = 0; i < rows.length; i++) {
                if (model.get(i).agentId !== rows[i].agentId) {
                    sameOrder = false
                    break
                }
            }
        }
        if (sameOrder) {
            for (let i = 0; i < rows.length; i++) {
                const cur = model.get(i)
                const nxt = rows[i]
                for (const key in nxt) {
                    if (cur[key] !== nxt[key]) {
                        model.setProperty(i, key, nxt[key])
                    }
                }
            }
            return
        }
        model.clear()
        for (let i = 0; i < rows.length; i++) {
            model.append(rows[i])
        }
    }

    function rebuildVisible() {
        const q = (searchQuery || "").trim().toLowerCase()
        const isSearching = q.length > 0
        const tokens = isSearching ? q.split(/\s+/).filter(function(t) { return t.length > 0 }) : []

        let sourceList = []
        if (isSearching) {
            sourceList = allActiveItems.concat(allIdleItems)
        } else if (activeFilter === "idle") {
            sourceList = allIdleItems
        } else {
            sourceList = allActiveItems
        }

        const out = []
        let prevSec = ""
        let slot = 0
        for (let i = 0; i < sourceList.length; i++) {
            const a = sourceList[i]
            if (!isSearching) {
                if (activeFilter === "waiting" && a.status !== "waiting" && a.status !== "error") continue
                if (activeFilter === "working" && a.status !== "working") continue
                if (activeFilter === "done" && a.status !== "done") continue
                if (activeFilter === "idle" && a.status !== "idle") continue
            } else {
                if (!matchesSearch(a, tokens)) continue
            }

            const sec = sectionKey(a.status)
            const showHeader = ((activeFilter === "all" || isSearching) && sec !== prevSec)
            prevSec = sec
            slot += 1
            out.push({
                agentId: a.agentId,
                source: a.source,
                kind: a.kind,
                title: a.title,
                project: a.project,
                status: a.status,
                detail: a.detail,
                workspace: a.workspace,
                age: a.age,
                showHeader: showHeader,
                headerText: sectionTitle(a.status),
                slotNum: slot
            })
        }

        syncListModel(visibleModel, out)
        if (selectedIndex >= visibleModel.count) {
            selectedIndex = Math.max(0, visibleModel.count - 1)
        }
    }

    function applySnapshot(raw) {
        if (!raw || raw.trim().length === 0) return
        try {
            const d = JSON.parse(raw)
            const c = d.counts || {}
            waitingCount = c.waiting || 0
            errorCount = c.error || 0
            doneCount = c.done || 0
            workingCount = c.working || 0
            idleCount = c.idle || 0
            totalCount = c.total || 0

            const activeArr = []
            const idleArr = []

            const arr = d.agents || []
            for (let i = 0; i < arr.length; i++) {
                const a = arr[i]
                const item = {
                    agentId: a.id || "",
                    source: a.source || "",
                    kind: a.kind || "agent",
                    title: a.title || "Untitled",
                    project: a.project || "",
                    status: a.status || "idle",
                    detail: a.detail || "",
                    workspace: a.workspace || 0,
                    age: a.age || ""
                }
                if (item.status === "idle") {
                    idleArr.push(item)
                } else {
                    activeArr.push(item)
                }
            }

            allActiveItems = activeArr
            allIdleItems = idleArr
            rebuildVisible()

            const nudges = d.nudges || []
            for (let j = 0; j < nudges.length; j++) {
                const n = nudges[j]
                agentsScope.agentNudge(
                    n.appName || "Swarmbar",
                    n.summary || "Agent update",
                    n.body || "",
                    n.kind || "ai",
                    n.timeoutMs || 7500,
                    n.agentId || ""
                )
            }
        } catch (e) {
            console.warn("AgentsOverlay JSON error:", e)
        }
    }

    Process {
        id: pollProc
        command: ["python3", helperPath, "snapshot"]
        stdout: StdioCollector {
            onStreamFinished: {
                pollWatchdog.stop()
                agentsScope.applySnapshot(this.text)
                if (agentsScope.pendingRefresh) {
                    agentsScope.pendingRefresh = false
                    refreshSoon.restart()
                }
            }
        }
    }

    Timer {
        id: pollWatchdog
        interval: 6000
        onTriggered: {
            if (pollProc.running) {
                pollProc.running = false
                agentsScope.pendingRefresh = false
            }
        }
    }

    Process { id: actionProc }

    Timer {
        id: pollTimer
        interval: agentsScope.open ? 2000 : 3500
        repeat: true
        running: true
        triggeredOnStart: true
        onTriggered: agentsScope.refreshNow()
    }

    Timer {
        id: refreshSoon
        interval: 220
        onTriggered: agentsScope.refreshNow()
    }

    Timer {
        id: navFocusTimer
        interval: 30
        onTriggered: rootNav.forceActiveFocus()
    }

    Timer {
        id: searchFocusTimer
        interval: 20
        onTriggered: searchInput.forceActiveFocus()
    }

    PanelWindow {
        id: agentsWindow

        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "qs-agents"
        WlrLayershell.exclusionMode: ExclusionMode.Ignore
        WlrLayershell.keyboardFocus: agentsScope.open ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None

        anchors { top: true }
        margins { top: 42 }

        implicitWidth: 460
        implicitHeight: Math.min(580, Math.max(168, panelCard.height))
        color: "transparent"
        visible: agentsScope.open || panelCard.opacity > 0.01

        Item {
            id: rootNav
            anchors.fill: parent
            focus: agentsScope.open

            Keys.onPressed: function(ev) {
                if (ev.key === Qt.Key_Slash || ((ev.modifiers & Qt.ControlModifier) && ev.key === Qt.Key_F)) {
                    agentsScope.openSearch()
                    ev.accepted = true
                } else if (ev.key === Qt.Key_Escape) {
                    if (agentsScope.searchOpen || agentsScope.searchQuery.length > 0) {
                        agentsScope.closeSearch()
                    } else if (agentsScope.activeFilter !== "all") {
                        agentsScope.setFilter("all")
                    } else {
                        agentsScope.close()
                    }
                    ev.accepted = true
                } else if (ev.key === Qt.Key_Down || ev.key === Qt.Key_J) {
                    agentsScope.moveSelection(1)
                    ev.accepted = true
                } else if (ev.key === Qt.Key_Up || ev.key === Qt.Key_K) {
                    agentsScope.moveSelection(-1)
                    ev.accepted = true
                } else if (ev.key === Qt.Key_Return || ev.key === Qt.Key_Enter) {
                    agentsScope.jumpSelected()
                    ev.accepted = true
                } else if (ev.key === Qt.Key_Tab) {
                    agentsScope.cycleFilter()
                    ev.accepted = true
                } else if (ev.key === Qt.Key_C) {
                    agentsScope.ackSelected()
                    ev.accepted = true
                } else if (ev.key >= Qt.Key_1 && ev.key <= Qt.Key_9) {
                    agentsScope.jumpToSlot(ev.key - Qt.Key_0)
                    ev.accepted = true
                }
            }

            Rectangle {
                id: panelCard
                width: 460
                height: Math.min(580, mainCol.implicitHeight + 2)
                radius: 15
                clip: true

                // Cool-neutral deep obsidian frosted glass (alpha 0.86 triggers Hyprland Kawase blur)
                color: "#dc11141c"
                border.width: 1
                border.color: Theme.withAlpha("#ffffff", 0.12)

                y: agentsScope.open ? 0 : -7
                opacity: agentsScope.open ? 1.0 : 0.0

                Behavior on y { NumberAnimation { duration: 170; easing.type: Easing.OutCubic } }
                Behavior on opacity { NumberAnimation { duration: 130; easing.type: Easing.OutCubic } }

                // Subtle cool-indigo atmospheric top wash (crisp obsidian depth, zero muddy brown)
                Rectangle {
                    anchors.top: parent.top
                    anchors.left: parent.left
                    anchors.right: parent.right
                    height: 76
                    gradient: Gradient {
                        GradientStop { position: 0.0; color: "#1c38bdf8" }
                        GradientStop { position: 0.55; color: "#0c818cf8" }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                }

                // Prismatic spectral 1.5px top highlight (sky -> iris -> mint)
                Rectangle {
                    anchors.top: parent.top
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.leftMargin: 16
                    anchors.rightMargin: 16
                    height: 1
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.0; color: "transparent" }
                        GradientStop { position: 0.25; color: "#7838bdf8" }
                        GradientStop { position: 0.52; color: "#88a78bfa" }
                        GradientStop { position: 0.78; color: "#7834d399" }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                }

                ColumnLayout {
                    id: mainCol
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    spacing: 0

                    // ── Compact Status Header + Spectral Activity Bar (or Inline Search) ──
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: 14
                        Layout.rightMargin: 14
                        Layout.topMargin: 12
                        Layout.bottomMargin: 10
                        spacing: 9

                        // Compact status row (when search is closed)
                        RowLayout {
                            visible: !agentsScope.searchOpen
                            Layout.fillWidth: true
                            spacing: 7

                            // Crisp colored status counts
                            RowLayout {
                                visible: (agentsScope.waitingCount + agentsScope.errorCount) > 0
                                spacing: 5
                                Rectangle { width: 6; height: 6; radius: 3; color: "#f5b951" }
                                Text {
                                    text: (agentsScope.waitingCount + agentsScope.errorCount) + " blocked"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    font.weight: Font.DemiBold
                                    color: "#fcd385"
                                }
                            }

                            RowLayout {
                                visible: agentsScope.workingCount > 0
                                spacing: 5
                                Rectangle { width: 6; height: 6; radius: 3; color: "#60a5fa" }
                                Text {
                                    text: agentsScope.workingCount + " running"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    font.weight: (agentsScope.waitingCount + agentsScope.errorCount) > 0 ? Font.Medium : Font.DemiBold
                                    color: (agentsScope.waitingCount + agentsScope.errorCount) > 0 ? "#cbd5e6" : "#ffffff"
                                }
                            }

                            RowLayout {
                                visible: agentsScope.doneCount > 0
                                spacing: 5
                                Rectangle { width: 6; height: 6; radius: 3; color: "#34d399" }
                                Text {
                                    text: agentsScope.doneCount + " ready"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    font.weight: Font.Medium
                                    color: "#a7f3d0"
                                }
                            }

                            Text {
                                visible: (agentsScope.waitingCount + agentsScope.errorCount + agentsScope.workingCount + agentsScope.doneCount) === 0
                                text: "All quiet"
                                font.family: Theme.fontSans
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                                color: "#eef2fa"
                            }

                            Text {
                                visible: agentsScope.idleCount > 0
                                text: "· " + agentsScope.idleCount + " idle"
                                font.family: Theme.fontSans
                                font.pixelSize: 12
                                color: "#7c88a1"
                            }

                            Item { Layout.fillWidth: true }

                            // Quiet Clear action
                            Rectangle {
                                visible: (agentsScope.waitingCount + agentsScope.errorCount + agentsScope.doneCount) > 0
                                radius: 6
                                color: clearHover.containsMouse ? Theme.withAlpha("#ffffff", 0.09) : "transparent"
                                implicitHeight: 22
                                implicitWidth: clearTxt.implicitWidth + 10
                                Text {
                                    id: clearTxt
                                    anchors.centerIn: parent
                                    text: "Clear"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 11
                                    font.weight: Font.Medium
                                    color: clearHover.containsMouse ? "#ffffff" : "#94a3b8"
                                }
                                MouseArea {
                                    id: clearHover
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: agentsScope.ackAll()
                                }
                            }

                            // Compact Search trigger pill
                            Rectangle {
                                radius: 6
                                color: searchTrigM.containsMouse ? Theme.withAlpha("#ffffff", 0.12) : Theme.withAlpha("#ffffff", 0.06)
                                border.width: 1
                                border.color: searchTrigM.containsMouse ? Theme.withAlpha("#38bdf8", 0.45) : Theme.withAlpha("#ffffff", 0.10)
                                implicitHeight: 22
                                implicitWidth: searchTrigRow.implicitWidth + 12
                                RowLayout {
                                    id: searchTrigRow
                                    anchors.centerIn: parent
                                    spacing: 4
                                    Text { text: "󰍉"; font.family: Theme.fontMono; font.pixelSize: 10; color: "#94a3b8" }
                                    Text { text: "/"; font.family: Theme.fontMono; font.pixelSize: 10; color: "#cbd5e1" }
                                }
                                MouseArea {
                                    id: searchTrigM
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: agentsScope.openSearch()
                                }
                            }
                        }

                        // Inline compact search input (replaces header row cleanly when / pressed)
                        RowLayout {
                            visible: agentsScope.searchOpen
                            Layout.fillWidth: true
                            spacing: 8

                            Text {
                                text: "󰍉"
                                font.family: Theme.fontMono
                                font.pixelSize: 13
                                color: "#38bdf8"
                            }

                            Item {
                                Layout.fillWidth: true
                                implicitHeight: 24

                                Text {
                                    anchors.verticalCenter: parent.verticalCenter
                                    visible: searchInput.text.length === 0
                                    text: "Search " + agentsScope.totalCount + " active & idle sessions..."
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    color: "#7c88a1"
                                }

                                TextInput {
                                    id: searchInput
                                    anchors.fill: parent
                                    verticalAlignment: TextInput.AlignVCenter
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    color: "#ffffff"
                                    selectionColor: Theme.withAlpha("#38bdf8", 0.35)
                                    clip: true

                                    onTextChanged: {
                                        agentsScope.searchQuery = text
                                        agentsScope.selectedIndex = 0
                                        agentsScope.rebuildVisible()
                                    }

                                    Keys.onPressed: function(ev) {
                                        if (ev.key === Qt.Key_Escape) {
                                            agentsScope.closeSearch()
                                            ev.accepted = true
                                        } else if (ev.key === Qt.Key_Down) {
                                            agentsScope.moveSelection(1)
                                            ev.accepted = true
                                        } else if (ev.key === Qt.Key_Up) {
                                            agentsScope.moveSelection(-1)
                                            ev.accepted = true
                                        } else if (ev.key === Qt.Key_Return || ev.key === Qt.Key_Enter) {
                                            agentsScope.jumpSelected()
                                            ev.accepted = true
                                        }
                                    }
                                }
                            }

                            Rectangle {
                                radius: 5
                                color: closeSearchM.containsMouse ? Theme.withAlpha("#ffffff", 0.12) : Theme.withAlpha("#ffffff", 0.06)
                                implicitWidth: 22
                                implicitHeight: 22
                                Text {
                                    anchors.centerIn: parent
                                    text: "×"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 14
                                    color: "#cbd5e1"
                                }
                                MouseArea {
                                    id: closeSearchM
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: agentsScope.closeSearch()
                                }
                            }
                        }

                        // Sleek 3px proportional spectral activity meter (amber / sky-iris / mint)
                        RowLayout {
                            Layout.fillWidth: true
                            Layout.preferredHeight: 3
                            Layout.minimumHeight: 3
                            spacing: 3

                            Rectangle {
                                visible: (agentsScope.waitingCount + agentsScope.errorCount) > 0
                                Layout.fillWidth: true
                                Layout.preferredHeight: 3
                                Layout.preferredWidth: Math.max(1, agentsScope.waitingCount + agentsScope.errorCount)
                                radius: 2
                                color: "#f5b951"
                            }
                            Rectangle {
                                visible: agentsScope.workingCount > 0
                                Layout.fillWidth: true
                                Layout.preferredHeight: 3
                                Layout.preferredWidth: Math.max(1, agentsScope.workingCount)
                                radius: 2
                                gradient: Gradient {
                                    orientation: Gradient.Horizontal
                                    GradientStop { position: 0.0; color: "#38bdf8" }
                                    GradientStop { position: 1.0; color: "#818cf8" }
                                }
                            }
                            Rectangle {
                                visible: agentsScope.doneCount > 0
                                Layout.fillWidth: true
                                Layout.preferredHeight: 3
                                Layout.preferredWidth: Math.max(1, agentsScope.doneCount)
                                radius: 2
                                color: "#34d399"
                            }
                            Rectangle {
                                visible: (agentsScope.waitingCount + agentsScope.errorCount + agentsScope.workingCount + agentsScope.doneCount) === 0
                                Layout.fillWidth: true
                                Layout.preferredHeight: 3
                                radius: 2
                                color: Theme.withAlpha("#ffffff", 0.10)
                            }
                        }
                    }

                    // Hairline divider
                    Rectangle {
                        Layout.fillWidth: true
                        height: 1
                        color: Theme.withAlpha("#ffffff", 0.07)
                    }

                    // ── Compact Scrollable List ──
                    Item {
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(418, listCol.implicitHeight + 16)
                        clip: true

                        Flickable {
                            id: listFlick
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            anchors.topMargin: 6
                            anchors.bottomMargin: 6
                            contentHeight: listCol.implicitHeight + 10
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds

                            ColumnLayout {
                                id: listCol
                                width: parent.width
                                spacing: 3

                                // Empty state
                                Item {
                                    visible: visibleModel.count === 0
                                    Layout.fillWidth: true
                                    implicitHeight: 74
                                    ColumnLayout {
                                        anchors.centerIn: parent
                                        spacing: 3
                                        Text {
                                            Layout.alignment: Qt.AlignHCenter
                                            text: agentsScope.searchQuery.trim().length > 0
                                                ? ("No sessions matching \"" + agentsScope.searchQuery.trim() + "\"")
                                                : "All agents quiet"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 13
                                            font.weight: Font.Medium
                                            color: "#eef2fa"
                                        }
                                        Text {
                                            Layout.alignment: Qt.AlignHCenter
                                            text: agentsScope.idleCount > 0
                                                ? ("Press / to search " + agentsScope.idleCount + " idle sessions or Tab for Idle")
                                                : "Claude, OMP, and T3 threads appear here automatically"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 11
                                            color: "#7c88a1"
                                        }
                                    }
                                }

                                Repeater {
                                    model: visibleModel
                                    delegate: ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 2

                                        property bool isUrgent: model.status === "waiting" || model.status === "error"
                                        property bool isSelected: index === agentsScope.selectedIndex

                                        Text {
                                            visible: model.showHeader && !isUrgent
                                            Layout.leftMargin: 8
                                            Layout.topMargin: index === 0 ? 2 : 7
                                            Layout.bottomMargin: 1
                                            text: model.headerText
                                            font.family: Theme.fontMono
                                            font.pixelSize: 9
                                            font.weight: Font.Bold
                                            font.letterSpacing: 0.9
                                            color: "#6e7b94"
                                        }

                                        // ── Compact Warm-Amber Glass Callout for Blocked Agent ──
                                        Rectangle {
                                            visible: isUrgent
                                            Layout.fillWidth: true
                                            Layout.topMargin: index === 0 ? 2 : 4
                                            implicitHeight: urgCol.implicitHeight + 18
                                            radius: 11
                                            color: urgM.containsMouse ? Theme.withAlpha("#f5b951", 0.17) : Theme.withAlpha("#f5b951", 0.11)
                                            border.width: 1
                                            border.color: (urgM.containsMouse || isSelected)
                                                ? Theme.withAlpha("#f5b951", 0.55)
                                                : Theme.withAlpha("#f5b951", 0.30)

                                            Behavior on color { ColorAnimation { duration: 110 } }

                                            MouseArea {
                                                id: urgM
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onEntered: agentsScope.selectedIndex = index
                                                onClicked: agentsScope.focusAgent(model.agentId)
                                            }

                                            ColumnLayout {
                                                id: urgCol
                                                anchors.left: parent.left
                                                anchors.right: parent.right
                                                anchors.top: parent.top
                                                anchors.margins: 9
                                                spacing: 7

                                                RowLayout {
                                                    Layout.fillWidth: true
                                                    spacing: 9

                                                    Rectangle {
                                                        width: 26; height: 26; radius: 7
                                                        color: Theme.withAlpha(agentsScope.kindTint(model.kind), 0.18)
                                                        border.width: 1
                                                        border.color: Theme.withAlpha(agentsScope.kindTint(model.kind), 0.34)
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: agentsScope.kindGlyph(model.kind)
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 12
                                                            font.weight: Font.Bold
                                                            color: agentsScope.kindTint(model.kind)
                                                        }
                                                    }

                                                    ColumnLayout {
                                                        Layout.fillWidth: true
                                                        spacing: 1
                                                        RowLayout {
                                                            spacing: 5
                                                            Rectangle { width: 6; height: 6; radius: 3; color: "#f5b951" }
                                                            Text {
                                                                text: (model.status === "error" ? "Error" : "Needs input") + " · " + agentsScope.kindLabel(model.kind) + (model.workspace > 0 ? (" · WS " + model.workspace) : "") + " · " + model.age
                                                                font.family: Theme.fontSans
                                                                font.pixelSize: 10
                                                                font.weight: Font.DemiBold
                                                                color: "#fcd385"
                                                            }
                                                        }
                                                        Text {
                                                            Layout.fillWidth: true
                                                            text: model.title
                                                            elide: Text.ElideRight
                                                            font.family: Theme.fontSans
                                                            font.pixelSize: 13
                                                            font.weight: Font.DemiBold
                                                            color: "#ffffff"
                                                        }
                                                    }

                                                    Rectangle {
                                                        visible: model.slotNum <= 9
                                                        width: 19; height: 19; radius: 5
                                                        color: Theme.withAlpha("#f5b951", 0.15)
                                                        border.width: 1
                                                        border.color: Theme.withAlpha("#f5b951", 0.45)
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: String(model.slotNum)
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            font.weight: Font.Bold
                                                            color: "#fcd385"
                                                        }
                                                    }
                                                }

                                                RowLayout {
                                                    Layout.fillWidth: true
                                                    spacing: 7
                                                    Rectangle {
                                                        Layout.fillWidth: true
                                                        implicitHeight: 26
                                                        radius: 6
                                                        color: "#a8080a10"
                                                        border.width: 1
                                                        border.color: Theme.withAlpha("#f5b951", 0.22)
                                                        Text {
                                                            anchors.verticalCenter: parent.verticalCenter
                                                            anchors.left: parent.left; anchors.right: parent.right
                                                            anchors.leftMargin: 8; anchors.rightMargin: 8
                                                            text: (model.detail && model.detail.length > 0) ? model.detail : "Waiting for approval"
                                                            elide: Text.ElideRight
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            color: "#fde6b4"
                                                        }
                                                    }
                                                    Rectangle {
                                                        implicitHeight: 26
                                                        implicitWidth: 62
                                                        radius: 6
                                                        color: "#f5b951"
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: "Jump ↵"
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            font.weight: Font.Bold
                                                            color: "#181105"
                                                        }
                                                    }
                                                }
                                            }
                                        }

                                        // ── Compact High-Craft Row ──
                                        Rectangle {
                                            id: rowCard
                                            visible: !isUrgent
                                            Layout.fillWidth: true
                                            implicitHeight: 46
                                            radius: 9
                                            property bool hovered: rowMouse.containsMouse || ackBtnMouse.containsMouse
                                            property color dCol: agentsScope.dotColor(model.status)
                                            property color kCol: agentsScope.kindTint(model.kind)
                                            property bool isLive: model.status === "working"
                                            property bool isIdleRow: model.status === "idle"

                                            color: (hovered || isSelected) ? Theme.withAlpha("#ffffff", 0.08) : "transparent"
                                            border.width: 1
                                            border.color: isSelected
                                                ? Theme.withAlpha("#38bdf8", 0.36)
                                                : (hovered ? Theme.withAlpha("#ffffff", 0.11) : "transparent")

                                            Behavior on color { ColorAnimation { duration: 100 } }

                                            MouseArea {
                                                id: rowMouse
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onEntered: agentsScope.selectedIndex = index
                                                onClicked: agentsScope.focusAgent(model.agentId)
                                            }

                                            RowLayout {
                                                anchors.fill: parent
                                                anchors.leftMargin: 8
                                                anchors.rightMargin: 8
                                                spacing: 9

                                                // 24x24 jewel-tinted tool badge
                                                Rectangle {
                                                    width: 24; height: 24; radius: 7
                                                    color: Theme.withAlpha(rowCard.kCol, rowCard.isIdleRow ? 0.08 : 0.16)
                                                    border.width: 1
                                                    border.color: Theme.withAlpha(rowCard.kCol, rowCard.isIdleRow ? 0.14 : 0.30)
                                                    Text {
                                                        anchors.centerIn: parent
                                                        text: agentsScope.kindGlyph(model.kind)
                                                        font.family: Theme.fontMono
                                                        font.pixelSize: 11
                                                        font.weight: Font.Bold
                                                        color: rowCard.isIdleRow ? "#7c88a1" : rowCard.kCol
                                                    }
                                                }

                                                // Title + crisp subtitle
                                                ColumnLayout {
                                                    Layout.fillWidth: true
                                                    spacing: 1
                                                    Text {
                                                        Layout.fillWidth: true
                                                        text: model.title
                                                        elide: Text.ElideRight
                                                        font.family: Theme.fontSans
                                                        font.pixelSize: 13
                                                        font.weight: rowCard.isIdleRow ? Font.Normal : Font.Medium
                                                        color: (rowCard.isIdleRow && !rowCard.hovered && !isSelected) ? "#b7c3d8" : "#ffffff"
                                                    }
                                                    Text {
                                                        Layout.fillWidth: true
                                                        text: {
                                                            const k = agentsScope.kindLabel(model.kind)
                                                            const sub = (model.detail && model.detail.length > 0) ? model.detail : model.project
                                                            return sub ? (k + " · " + sub) : k
                                                        }
                                                        elide: Text.ElideRight
                                                        font.family: Theme.fontSans
                                                        font.pixelSize: 11
                                                        color: "#8e9bb4"
                                                    }
                                                }

                                                // Calm breathing status dot
                                                Rectangle {
                                                    width: 7; height: 7; radius: 4
                                                    color: rowCard.dCol
                                                    SequentialAnimation on opacity {
                                                        running: agentsScope.open && rowCard.isLive
                                                        loops: Animation.Infinite
                                                        NumberAnimation { from: 1.0; to: 0.42; duration: 950; easing.type: Easing.InOutSine }
                                                        NumberAnimation { from: 0.42; to: 1.0; duration: 950; easing.type: Easing.InOutSine }
                                                    }
                                                }

                                                // Workspace
                                                Text {
                                                    visible: model.workspace > 0
                                                    text: "WS " + model.workspace
                                                    font.family: Theme.fontMono
                                                    font.pixelSize: 10
                                                    color: (rowCard.hovered || isSelected) ? "#ffffff" : "#b8c4d9"
                                                }

                                                // Age (tabular)
                                                Text {
                                                    Layout.preferredWidth: 34
                                                    horizontalAlignment: Text.AlignRight
                                                    text: model.age
                                                    font.family: Theme.fontMono
                                                    font.pixelSize: 10
                                                    color: "#7c88a1"
                                                }

                                                // Hover ack button OR 1-9 keycap
                                                Item {
                                                    width: 21; height: 21

                                                    Rectangle {
                                                        visible: (model.status === "done") && rowCard.hovered
                                                        anchors.fill: parent
                                                        radius: 5
                                                        color: ackBtnMouse.containsMouse ? "#1b4332" : Theme.withAlpha("#ffffff", 0.10)
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: "✓"
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 11
                                                            font.weight: Font.Bold
                                                            color: ackBtnMouse.containsMouse ? "#34d399" : "#eef2fa"
                                                        }
                                                        MouseArea {
                                                            id: ackBtnMouse
                                                            anchors.fill: parent
                                                            hoverEnabled: true
                                                            cursorShape: Qt.PointingHandCursor
                                                            onClicked: function(mouse) {
                                                                mouse.accepted = true
                                                                agentsScope.ackAgent(model.agentId)
                                                            }
                                                        }
                                                    }

                                                    Rectangle {
                                                        visible: model.slotNum <= 9 && !((model.status === "done") && rowCard.hovered)
                                                        anchors.centerIn: parent
                                                        width: 19; height: 19; radius: 5
                                                        color: isSelected ? Theme.withAlpha("#38bdf8", 0.20) : Theme.withAlpha("#ffffff", 0.05)
                                                        border.width: 1
                                                        border.color: isSelected ? Theme.withAlpha("#38bdf8", 0.48) : Theme.withAlpha("#ffffff", 0.10)
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: String(model.slotNum)
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            font.weight: isSelected ? Font.Bold : Font.Normal
                                                            color: isSelected ? "#e0f2fe" : "#94a3b8"
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }

                                // Quiet Idle footer row when browsing active view
                                Rectangle {
                                    visible: !agentsScope.searchOpen && agentsScope.activeFilter !== "idle" && agentsScope.idleCount > 0
                                    Layout.fillWidth: true
                                    Layout.topMargin: 4
                                    implicitHeight: 26
                                    radius: 7
                                    color: idleTabM.containsMouse ? Theme.withAlpha("#ffffff", 0.06) : "transparent"
                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 8; anchors.rightMargin: 8
                                        Text {
                                            text: "▸ " + agentsScope.idleCount + " idle sessions"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 11
                                            color: "#7c88a1"
                                        }
                                        Item { Layout.fillWidth: true }
                                        Text {
                                            text: "Tab or / to search"
                                            font.family: Theme.fontMono
                                            font.pixelSize: 10
                                            color: "#64748b"
                                        }
                                    }
                                    MouseArea {
                                        id: idleTabM
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: agentsScope.setFilter("idle")
                                    }
                                }
                            }
                        }

                        // Soft bottom scroll fade
                        Rectangle {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            height: 24
                            visible: listFlick.contentHeight > listFlick.height + 4 && (listFlick.contentY + listFlick.height) < (listFlick.contentHeight - 4)
                            gradient: Gradient {
                                GradientStop { position: 0.0; color: "#0011141c" }
                                GradientStop { position: 1.0; color: "#dc11141c" }
                            }
                        }
                    }

                    // ── Clean Minimal Footer ──
                    Rectangle {
                        Layout.fillWidth: true
                        height: 1
                        color: Theme.withAlpha("#ffffff", 0.07)
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 30
                        color: "#3807090e"

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 14
                            anchors.rightMargin: 14
                            spacing: 8

                            Text {
                                text: agentsScope.activeFilter === "idle"
                                    ? "Idle · Tab for Active · / search · Esc"
                                    : "1-9 jump · Enter · / search · Tab · C clear"
                                font.family: Theme.fontMono
                                font.pixelSize: 10
                                color: "#7c88a1"
                            }

                            Item { Layout.fillWidth: true }

                            Text {
                                text: agentsScope.totalCount + " tracked"
                                font.family: Theme.fontMono
                                font.pixelSize: 10
                                color: "#64748b"
                            }
                        }
                    }
                }
            }
        }
    }
}
