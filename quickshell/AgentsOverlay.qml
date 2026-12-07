import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import Quickshell
import Quickshell.Wayland
import Quickshell.Io

Scope {
    id: agentsScope

    property bool open: false
    property bool showIdle: false
    property bool pendingRefresh: false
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

    // Flat ordered model of currently visible rows (for 1-9 jump & arrow nav)
    ListModel { id: visibleModel }
    ListModel { id: idleModel }
    property var allActiveItems: ([])
    property var allIdleItems: ([])

    function toggle() {
        if (open) {
            close()
        } else {
            activeFilter = "all"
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
        searchQuery = ""
        if (searchInput) searchInput.text = ""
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
        const yBot = yTop + rowH + 24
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

    function dotColor(st) {
        if (st === "waiting") return "#fbbf24"
        if (st === "error") return "#f87171"
        if (st === "working") return "#60a5fa"
        if (st === "done") return "#6ee7b7"
        return "#6b7488"
    }

    function sectionTitle(st) {
        if (st === "waiting" || st === "error") return "NEEDS INPUT"
        if (st === "working") return "RUNNING"
        if (st === "done") return "READY TO REVIEW"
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

    function rebuildVisible() {
        visibleModel.clear()
        const q = (searchQuery || "").trim().toLowerCase()
        const isSearching = q.length > 0
        const tokens = isSearching ? q.split(/\s+/).filter(function(t) { return t.length > 0 }) : []

        // When searching, search across ALL sessions (active + idle) so idle sessions surface immediately!
        // When on the "idle" tab, list idle sessions directly in the main list with 1-9 jump support.
        let sourceList = []
        if (isSearching) {
            sourceList = allActiveItems.concat(allIdleItems)
        } else if (activeFilter === "idle") {
            sourceList = allIdleItems
        } else {
            sourceList = allActiveItems
        }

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
            visibleModel.append({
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
            idleModel.clear()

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
                    idleModel.append(item)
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

    PanelWindow {
        id: agentsWindow

        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "qs-agents"
        WlrLayershell.exclusionMode: ExclusionMode.Ignore
        WlrLayershell.keyboardFocus: agentsScope.open ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None

        anchors {
            top: true
        }
        margins {
            top: 46
        }

        implicitWidth: 472
        implicitHeight: Math.min(620, Math.max(180, panelCard.height))
        color: "transparent"
        visible: agentsScope.open || panelCard.opacity > 0.01

        Item {
            id: rootNav
            anchors.fill: parent
            focus: agentsScope.open

            Keys.onPressed: function(ev) {
                if (ev.key === Qt.Key_Slash || ((ev.modifiers & Qt.ControlModifier) && ev.key === Qt.Key_F)) {
                    searchInput.forceActiveFocus()
                    ev.accepted = true
                } else if (ev.key === Qt.Key_Escape) {
                    if (agentsScope.searchQuery.length > 0) {
                        agentsScope.searchQuery = ""
                        searchInput.text = ""
                        agentsScope.rebuildVisible()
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
                width: 472
                height: Math.min(620, mainCol.implicitHeight + 28)
                radius: 15
                color: "#f71d212c"
                border.width: 1
                border.color: "#3c445c"

                y: agentsScope.open ? 0 : -8
                opacity: agentsScope.open ? 1.0 : 0.0

                Behavior on y { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
                Behavior on opacity { NumberAnimation { duration: 140; easing.type: Easing.OutCubic } }

                // Wallpaper-synced prismatic 1px top hairline
                Rectangle {
                    anchors.top: parent.top
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.leftMargin: 20
                    anchors.rightMargin: 20
                    height: 1
                    gradient: Gradient {
                        orientation: Gradient.Horizontal
                        GradientStop { position: 0.0; color: "transparent" }
                        GradientStop { position: 0.5; color: Theme.withAlpha(Theme.primary, 0.55) }
                        GradientStop { position: 1.0; color: "transparent" }
                    }
                }

                ColumnLayout {
                    id: mainCol
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    anchors.margins: 14
                    spacing: 9

                    // ── Header ───────────────────────────────────────────────
                    RowLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: 2
                        Layout.rightMargin: 2
                        spacing: 8

                        Text {
                            text: "Swarmbar"
                            font.family: Theme.fontSans
                            font.pixelSize: 14
                            font.weight: Font.DemiBold
                            color: "#ffffff"
                        }

                        // Subtle live pill count
                        Rectangle {
                            visible: (agentsScope.waitingCount + agentsScope.errorCount) > 0
                            radius: 5
                            color: "#3a2e1a"
                            border.width: 1
                            border.color: "#6b5022"
                            implicitHeight: 20
                            implicitWidth: urgBadgeTxt.implicitWidth + 12
                            Text {
                                id: urgBadgeTxt
                                anchors.centerIn: parent
                                text: (agentsScope.waitingCount + agentsScope.errorCount) + " needs you"
                                font.family: Theme.fontMono
                                font.pixelSize: 10
                                font.weight: Font.Bold
                                color: "#fbbf24"
                            }
                        }

                        Item { Layout.fillWidth: true }

                        // Quiet "Clear" button
                        Rectangle {
                            visible: (agentsScope.waitingCount + agentsScope.errorCount + agentsScope.doneCount) > 0
                            radius: 6
                            color: ackAllHover.containsMouse ? "#2c3345" : "transparent"
                            implicitHeight: 24
                            implicitWidth: ackAllTxt.implicitWidth + 14
                            Text {
                                id: ackAllTxt
                                anchors.centerIn: parent
                                text: "Clear"
                                font.family: Theme.fontSans
                                font.pixelSize: 11
                                font.weight: Font.Medium
                                color: ackAllHover.containsMouse ? "#ffffff" : "#b4bfd4"
                            }
                            MouseArea {
                                id: ackAllHover
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: agentsScope.ackAll()
                            }
                        }

                        Rectangle {
                            radius: 6
                            color: closeHover.containsMouse ? "#2c3345" : "transparent"
                            implicitWidth: 24
                            implicitHeight: 24
                            Text {
                                anchors.centerIn: parent
                                text: "×"
                                font.family: Theme.fontSans
                                font.pixelSize: 15
                                color: closeHover.containsMouse ? "#ffffff" : "#aeb8cc"
                            }
                            MouseArea {
                                id: closeHover
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: agentsScope.close()
                            }
                        }
                    }

                    // ── Compact search bar (press / or click to search active + idle) ──
                    Rectangle {
                        id: searchBox
                        Layout.fillWidth: true
                        implicitHeight: 32
                        radius: 8
                        color: searchInput.activeFocus ? "#262c3d" : "#222736"
                        border.width: 1
                        border.color: searchInput.activeFocus
                            ? Theme.withAlpha(Theme.primary, 0.55)
                            : "#32394e"

                        Behavior on border.color { ColorAnimation { duration: 120 } }

                        MouseArea {
                            anchors.fill: parent
                            z: -1
                            cursorShape: Qt.IBeamCursor
                            onClicked: searchInput.forceActiveFocus()
                        }

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 8
                            spacing: 8

                            Text {
                                text: "󰍉"
                                font.family: Theme.fontMono
                                font.pixelSize: 12
                                color: searchInput.activeFocus ? "#ffffff" : "#7e8aa3"
                            }

                            Item {
                                Layout.fillWidth: true
                                Layout.fillHeight: true

                                Text {
                                    anchors.verticalCenter: parent.verticalCenter
                                    visible: searchInput.text.length === 0
                                    text: "Search active & idle sessions..."
                                    font.family: Theme.fontSans
                                    font.pixelSize: 12
                                    color: "#76829b"
                                }

                                TextInput {
                                    id: searchInput
                                    anchors.fill: parent
                                    verticalAlignment: TextInput.AlignVCenter
                                    font.family: Theme.fontSans
                                    font.pixelSize: 12
                                    color: "#ffffff"
                                    selectionColor: Theme.withAlpha(Theme.primary, 0.35)
                                    clip: true

                                    onTextChanged: {
                                        agentsScope.searchQuery = text
                                        agentsScope.selectedIndex = 0
                                        agentsScope.rebuildVisible()
                                    }

                                    Keys.onPressed: function(ev) {
                                        if (ev.key === Qt.Key_Escape) {
                                            if (text.length > 0) {
                                                text = ""
                                                rootNav.forceActiveFocus()
                                            } else {
                                                agentsScope.close()
                                            }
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

                            // Clear query button when typing
                            Rectangle {
                                visible: searchInput.text.length > 0
                                radius: 4
                                color: clearSearchMouse.containsMouse ? "#384159" : "transparent"
                                implicitWidth: 18
                                implicitHeight: 18
                                Text {
                                    anchors.centerIn: parent
                                    text: "×"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    color: clearSearchMouse.containsMouse ? "#ffffff" : "#9aa7c0"
                                }
                                MouseArea {
                                    id: clearSearchMouse
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: {
                                        searchInput.text = ""
                                        rootNav.forceActiveFocus()
                                    }
                                }
                            }

                            // Subtle "/" shortcut keycap when idle
                            Rectangle {
                                visible: searchInput.text.length === 0 && !searchInput.activeFocus
                                radius: 4
                                color: "#2b3142"
                                border.width: 1
                                border.color: "#3b435a"
                                implicitWidth: 18
                                implicitHeight: 18
                                Text {
                                    anchors.centerIn: parent
                                    text: "/"
                                    font.family: Theme.fontMono
                                    font.pixelSize: 10
                                    color: "#9aa7c0"
                                }
                            }
                        }
                    }

                    // ── Segmented filter tabs (hidden while typing search query) ──
                    RowLayout {
                        visible: agentsScope.searchQuery.trim().length === 0
                        Layout.fillWidth: true
                        spacing: 4

                        Repeater {
                            model: [
                                { key: "all", label: "All", count: agentsScope.waitingCount + agentsScope.errorCount + agentsScope.workingCount + agentsScope.doneCount, accent: "#ffffff" },
                                { key: "waiting", label: "Needs you", count: agentsScope.waitingCount + agentsScope.errorCount, accent: "#fbbf24" },
                                { key: "working", label: "Running", count: agentsScope.workingCount, accent: "#60a5fa" },
                                { key: "done", label: "Ready", count: agentsScope.doneCount, accent: "#6ee7b7" },
                                { key: "idle", label: "Idle", count: agentsScope.idleCount, accent: "#b4bfd4" }
                            ]

                            delegate: Rectangle {
                                required property var modelData
                                property bool isActive: agentsScope.activeFilter === modelData.key
                                visible: modelData.key === "all" || modelData.count > 0
                                radius: 7
                                implicitHeight: 26
                                implicitWidth: tabRow.implicitWidth + 14
                                color: isActive
                                    ? "#2d3448"
                                    : (tabMouse.containsMouse ? "#252b3b" : "transparent")
                                border.width: 1
                                border.color: isActive ? "#4a5572" : "transparent"

                                Behavior on color { ColorAnimation { duration: 110 } }

                                RowLayout {
                                    id: tabRow
                                    anchors.centerIn: parent
                                    spacing: 5
                                    Text {
                                        text: modelData.label
                                        font.family: Theme.fontSans
                                        font.pixelSize: 11
                                        font.weight: isActive ? Font.DemiBold : Font.Medium
                                        color: isActive ? "#ffffff" : "#9aa7c0"
                                    }
                                    Text {
                                        visible: modelData.count > 0
                                        text: String(modelData.count)
                                        font.family: Theme.fontMono
                                        font.pixelSize: 10
                                        font.weight: Font.Bold
                                        color: isActive ? modelData.accent : "#7e8aa3"
                                    }
                                }

                                MouseArea {
                                    id: tabMouse
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: agentsScope.setFilter(modelData.key)
                                }
                            }
                        }

                        Item { Layout.fillWidth: true }
                    }

                    // Hairline divider
                    Rectangle {
                        Layout.fillWidth: true
                        height: 1
                        color: "#2c3345"
                    }

                    // ── Scrollable list with bottom fade ─────────────────────
                    Item {
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(390, listCol.implicitHeight + 12)
                        clip: true

                        Flickable {
                            id: listFlick
                            anchors.fill: parent
                            contentHeight: listCol.implicitHeight + 16
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds

                            ColumnLayout {
                                id: listCol
                                width: parent.width
                                spacing: 2

                                // Empty state
                                Item {
                                    visible: visibleModel.count === 0
                                    Layout.fillWidth: true
                                    implicitHeight: 68
                                    ColumnLayout {
                                        anchors.centerIn: parent
                                        spacing: 3
                                        Text {
                                            Layout.alignment: Qt.AlignHCenter
                                            text: agentsScope.searchQuery.trim().length > 0
                                                ? ("No sessions matching \"" + agentsScope.searchQuery.trim() + "\"")
                                                : (agentsScope.activeFilter === "all" ? "All agents quiet" : "Nothing in this view")
                                            font.family: Theme.fontSans
                                            font.pixelSize: 13
                                            font.weight: Font.Medium
                                            color: "#e6ecf7"
                                        }
                                        Text {
                                            Layout.alignment: Qt.AlignHCenter
                                            text: agentsScope.searchQuery.trim().length > 0
                                                ? "Try searching by project name, tool (claude, omp, t3), or ws number"
                                                : (agentsScope.idleCount > 0
                                                    ? ("Press / to search " + agentsScope.idleCount + " idle sessions")
                                                    : "Claude, OMP, and T3 threads appear here automatically")
                                            font.family: Theme.fontSans
                                            font.pixelSize: 11
                                            color: "#9aa7c0"
                                        }
                                    }
                                }

                                Repeater {
                                    model: visibleModel
                                    delegate: ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 2

                                        Text {
                                            visible: model.showHeader
                                            Layout.leftMargin: 8
                                            Layout.topMargin: index === 0 ? 2 : 9
                                            Layout.bottomMargin: 2
                                            text: model.headerText
                                            font.family: Theme.fontMono
                                            font.pixelSize: 9
                                            font.weight: Font.Bold
                                            font.letterSpacing: 0.9
                                            color: (model.status === "waiting" || model.status === "error")
                                                ? "#fbbf24"
                                                : "#8f9cb6"
                                        }

                                        Rectangle {
                                            id: rowCard
                                            Layout.fillWidth: true
                                            implicitHeight: 46
                                            radius: 9
                                            property bool isSelected: index === agentsScope.selectedIndex
                                            property bool hovered: rowMouse.containsMouse || ackBtnMouse.containsMouse
                                            property color dCol: agentsScope.dotColor(model.status)
                                            property bool isLive: model.status === "waiting" || model.status === "working"
                                            property bool isIdleRow: model.status === "idle"

                                            color: (hovered || isSelected) ? "#2b3244" : "transparent"
                                            border.width: 1
                                            border.color: isSelected
                                                ? Theme.withAlpha(Theme.primary, 0.35)
                                                : (hovered ? "#3c455e" : "transparent")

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
                                                anchors.leftMargin: 10
                                                anchors.rightMargin: 8
                                                spacing: 10

                                                // Calm breathing status dot
                                                Item {
                                                    width: 10
                                                    height: 10
                                                    Rectangle {
                                                        anchors.centerIn: parent
                                                        width: 7
                                                        height: 7
                                                        radius: 4
                                                        color: rowCard.dCol
                                                        SequentialAnimation on opacity {
                                                            running: agentsScope.open && rowCard.isLive
                                                            loops: Animation.Infinite
                                                            NumberAnimation {
                                                                from: 1.0
                                                                to: model.status === "waiting" ? 0.38 : 0.50
                                                                duration: model.status === "waiting" ? 850 : 1150
                                                                easing.type: Easing.InOutSine
                                                            }
                                                            NumberAnimation {
                                                                from: model.status === "waiting" ? 0.38 : 0.50
                                                                to: 1.0
                                                                duration: model.status === "waiting" ? 850 : 1150
                                                                easing.type: Easing.InOutSine
                                                            }
                                                        }
                                                    }
                                                }

                                                // Title + kind glyph metadata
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
                                                        color: (rowCard.isIdleRow && !rowCard.hovered && !rowCard.isSelected) ? "#d8e0ef" : "#ffffff"
                                                    }

                                                    Text {
                                                        Layout.fillWidth: true
                                                        property string meta: {
                                                            const g = agentsScope.kindGlyph(model.kind)
                                                            const k = agentsScope.kindLabel(model.kind)
                                                            const sub = (model.detail && model.detail.length > 0) ? model.detail : model.project
                                                            return sub ? (g + " " + k + " · " + sub) : (g + " " + k)
                                                        }
                                                        text: meta
                                                        elide: Text.ElideRight
                                                        font.family: Theme.fontSans
                                                        font.pixelSize: 11
                                                        color: model.status === "waiting" ? "#f3d18a" : "#aeb9ce"
                                                    }
                                                }

                                                // Workspace pill (tabular)
                                                Rectangle {
                                                    visible: model.workspace > 0
                                                    radius: 5
                                                    color: (rowCard.hovered || rowCard.isSelected) ? "#374058" : "#252b3b"
                                                    implicitHeight: 20
                                                    implicitWidth: 42
                                                    Text {
                                                        anchors.centerIn: parent
                                                        text: "WS " + model.workspace
                                                        font.family: Theme.fontMono
                                                        font.pixelSize: 10
                                                        color: (rowCard.hovered || rowCard.isSelected) ? "#ffffff" : "#cfd7e8"
                                                    }
                                                }

                                                // Age (tabular)
                                                Text {
                                                    Layout.preferredWidth: 40
                                                    horizontalAlignment: Text.AlignRight
                                                    text: model.age
                                                    font.family: Theme.fontMono
                                                    font.pixelSize: 10
                                                    color: "#9aa7c0"
                                                }

                                                // Hover-only ack button OR 1-9 quick-jump keycap
                                                Item {
                                                    width: 22
                                                    height: 22

                                                    Rectangle {
                                                        visible: (model.status === "waiting" || model.status === "done" || model.status === "error") && rowCard.hovered
                                                        anchors.fill: parent
                                                        radius: 5
                                                        color: ackBtnMouse.containsMouse ? "#25483a" : "#343d52"
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: "✓"
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 11
                                                            font.weight: Font.Bold
                                                            color: ackBtnMouse.containsMouse ? "#6ee7b7" : "#dce4f2"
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
                                                        visible: model.slotNum <= 9 && !((model.status === "waiting" || model.status === "done" || model.status === "error") && rowCard.hovered)
                                                        anchors.centerIn: parent
                                                        width: 19
                                                        height: 19
                                                        radius: 4
                                                        color: rowCard.isSelected ? "#3b455e" : "#242938"
                                                        border.width: 1
                                                        border.color: rowCard.isSelected ? "#586588" : "#333b4f"
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: String(model.slotNum)
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            font.weight: Font.Medium
                                                            color: rowCard.isSelected ? "#ffffff" : "#9aa7c0"
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }

                                // Collapsible Idle section (only in "all" view when not searching)
                                Rectangle {
                                    visible: agentsScope.searchQuery.trim().length === 0 && agentsScope.activeFilter === "all" && idleModel.count > 0
                                    Layout.fillWidth: true
                                    Layout.topMargin: 8
                                    implicitHeight: 28
                                    radius: 7
                                    color: idleToggleMouse.containsMouse ? "#262c3d" : "transparent"

                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 8
                                        anchors.rightMargin: 8
                                        Text {
                                            text: (agentsScope.showIdle ? "▾ " : "▸ ") + "IDLE (" + idleModel.count + ")"
                                            font.family: Theme.fontMono
                                            font.pixelSize: 9
                                            font.weight: Font.Bold
                                            font.letterSpacing: 0.9
                                            color: "#8f9cb6"
                                        }
                                        Item { Layout.fillWidth: true }
                                        Text {
                                            text: "/ to search"
                                            font.family: Theme.fontMono
                                            font.pixelSize: 9
                                            color: "#6d7890"
                                        }
                                    }
                                    MouseArea {
                                        id: idleToggleMouse
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: agentsScope.showIdle = !agentsScope.showIdle
                                    }
                                }

                                Repeater {
                                    model: (agentsScope.searchQuery.trim().length === 0 && agentsScope.activeFilter === "all" && agentsScope.showIdle) ? idleModel : null
                                    delegate: Rectangle {
                                        id: idleRow
                                        Layout.fillWidth: true
                                        implicitHeight: 40
                                        radius: 8
                                        color: idleRowMouse.containsMouse ? "#282e3f" : "transparent"

                                        MouseArea {
                                            id: idleRowMouse
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: agentsScope.focusAgent(model.agentId)
                                        }

                                        RowLayout {
                                            anchors.fill: parent
                                            anchors.leftMargin: 12
                                            anchors.rightMargin: 10
                                            spacing: 10

                                            Rectangle {
                                                width: 6
                                                height: 6
                                                radius: 3
                                                color: "#6b7488"
                                            }

                                            Text {
                                                Layout.fillWidth: true
                                                text: model.title
                                                elide: Text.ElideRight
                                                font.family: Theme.fontSans
                                                font.pixelSize: 12
                                                color: idleRowMouse.containsMouse ? "#ffffff" : "#bcc6da"
                                            }

                                            Text {
                                                text: agentsScope.kindLabel(model.kind)
                                                font.family: Theme.fontSans
                                                font.pixelSize: 11
                                                color: "#8f9cb6"
                                            }

                                            Text {
                                                visible: model.workspace > 0
                                                Layout.preferredWidth: 34
                                                horizontalAlignment: Text.AlignRight
                                                text: "WS " + model.workspace
                                                font.family: Theme.fontMono
                                                font.pixelSize: 10
                                                color: "#9aa7c0"
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // Soft bottom gradient fade when scrollable
                        Rectangle {
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.bottom: parent.bottom
                            height: 28
                            visible: listFlick.contentHeight > listFlick.height + 4 && (listFlick.contentY + listFlick.height) < (listFlick.contentHeight - 4)
                            gradient: Gradient {
                                GradientStop { position: 0.0; color: "#001d212c" }
                                GradientStop { position: 1.0; color: "#f71d212c" }
                            }
                        }
                    }

                    // ── Footer ───────────────────────────────────────────────
                    Rectangle {
                        Layout.fillWidth: true
                        height: 1
                        color: "#2c3345"
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Layout.leftMargin: 4
                        Layout.rightMargin: 4
                        Text {
                            text: "/ search · 1-9 jump · ↑↓/Enter · Tab filter · Esc"
                            font.family: Theme.fontMono
                            font.pixelSize: 10
                            color: "#8f9cb6"
                        }
                        Item { Layout.fillWidth: true }
                        Text {
                            text: agentsScope.totalCount + " tracked"
                            font.family: Theme.fontMono
                            font.pixelSize: 10
                            color: "#8f9cb6"
                        }
                    }
                }
            }
        }
    }
}
