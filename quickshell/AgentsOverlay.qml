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
        const rowH = 48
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

    // Restrained semantic colors only; everything else stays neutral zinc/graphite
    function dotColor(st) {
        if (st === "waiting") return "#eab308"
        if (st === "error") return "#ef4444"
        if (st === "working") return "#d4d4d8"
        if (st === "done") return "#4ade80"
        return "#52525b"
    }

    function sectionTitle(st) {
        if (st === "waiting" || st === "error") return "Needs input"
        if (st === "working") return "Running"
        if (st === "done") return "Ready"
        return "Idle"
    }

    function sectionKey(st) {
        if (st === "waiting" || st === "error") return "urgent"
        return st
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
        margins { top: 44 }

        implicitWidth: 456
        implicitHeight: Math.min(560, Math.max(150, panelCard.height))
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

            // Pure neutral graphite surface (zero navy tint, zero gradients, zero corner blur halo)
            Rectangle {
                id: panelCard
                width: 456
                height: Math.min(560, mainCol.implicitHeight + 2)
                radius: 12
                clip: true
                color: "#111113"
                border.width: 1
                border.color: "#27272a"

                y: agentsScope.open ? 0 : -6
                opacity: agentsScope.open ? 1.0 : 0.0

                Behavior on y { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
                Behavior on opacity { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }

                ColumnLayout {
                    id: mainCol
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    spacing: 0

                    // ── Single-line Header (or Inline Search) ──
                    Item {
                        Layout.fillWidth: true
                        implicitHeight: 42

                        RowLayout {
                            visible: !agentsScope.searchOpen
                            anchors.fill: parent
                            anchors.leftMargin: 14
                            anchors.rightMargin: 12
                            spacing: 8

                            Text {
                                text: {
                                    const parts = []
                                    const u = agentsScope.waitingCount + agentsScope.errorCount
                                    if (u > 0) parts.push(u + " waiting")
                                    if (agentsScope.workingCount > 0) parts.push(agentsScope.workingCount + " running")
                                    if (agentsScope.doneCount > 0) parts.push(agentsScope.doneCount + " ready")
                                    return parts.length > 0 ? parts.join(" · ") : "All quiet"
                                }
                                font.family: Theme.fontSans
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                                color: (agentsScope.waitingCount + agentsScope.errorCount) > 0 ? "#facc15" : "#f4f4f5"
                            }

                            Text {
                                visible: agentsScope.idleCount > 0
                                text: "· " + agentsScope.idleCount + " idle"
                                font.family: Theme.fontSans
                                font.pixelSize: 12
                                color: "#71717a"
                            }

                            Item { Layout.fillWidth: true }

                            Rectangle {
                                visible: (agentsScope.waitingCount + agentsScope.errorCount + agentsScope.doneCount) > 0
                                radius: 5
                                color: clearHover.containsMouse ? "#27272a" : "transparent"
                                implicitHeight: 22
                                implicitWidth: clearTxt.implicitWidth + 10
                                Text {
                                    id: clearTxt
                                    anchors.centerIn: parent
                                    text: "Clear"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 11
                                    color: clearHover.containsMouse ? "#f4f4f5" : "#a1a1aa"
                                }
                                MouseArea {
                                    id: clearHover
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: agentsScope.ackAll()
                                }
                            }

                            Rectangle {
                                radius: 5
                                color: searchTrigM.containsMouse ? "#27272a" : "#18181b"
                                border.width: 1
                                border.color: "#2e2e33"
                                implicitHeight: 22
                                implicitWidth: searchTrigRow.implicitWidth + 12
                                RowLayout {
                                    id: searchTrigRow
                                    anchors.centerIn: parent
                                    spacing: 4
                                    Text { text: "󰍉"; font.family: Theme.fontMono; font.pixelSize: 10; color: "#71717a" }
                                    Text { text: "/"; font.family: Theme.fontMono; font.pixelSize: 10; color: "#a1a1aa" }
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

                        // Inline Search Input
                        RowLayout {
                            visible: agentsScope.searchOpen
                            anchors.fill: parent
                            anchors.leftMargin: 14
                            anchors.rightMargin: 12
                            spacing: 8

                            Text {
                                text: "󰍉"
                                font.family: Theme.fontMono
                                font.pixelSize: 12
                                color: "#a1a1aa"
                            }

                            Item {
                                Layout.fillWidth: true
                                implicitHeight: 24

                                Text {
                                    anchors.verticalCenter: parent.verticalCenter
                                    visible: searchInput.text.length === 0
                                    text: "Search " + agentsScope.totalCount + " sessions..."
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    color: "#71717a"
                                }

                                TextInput {
                                    id: searchInput
                                    anchors.fill: parent
                                    verticalAlignment: TextInput.AlignVCenter
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    color: "#f4f4f5"
                                    selectionColor: "#3f3f46"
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
                                color: closeSearchM.containsMouse ? "#27272a" : "transparent"
                                implicitWidth: 22
                                implicitHeight: 22
                                Text {
                                    anchors.centerIn: parent
                                    text: "×"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 14
                                    color: "#a1a1aa"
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
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        height: 1
                        color: "#222226"
                    }

                    // ── Session List ──
                    Item {
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(430, listCol.implicitHeight + 12)
                        clip: true

                        Flickable {
                            id: listFlick
                            anchors.fill: parent
                            anchors.leftMargin: 8
                            anchors.rightMargin: 8
                            anchors.topMargin: 6
                            anchors.bottomMargin: 6
                            contentHeight: listCol.implicitHeight + 8
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds

                            ColumnLayout {
                                id: listCol
                                width: parent.width
                                spacing: 2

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
                                                ? ("No matches for \"" + agentsScope.searchQuery.trim() + "\"")
                                                : "No active agents"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 13
                                            font.weight: Font.Medium
                                            color: "#e4e4e7"
                                        }
                                        Text {
                                            Layout.alignment: Qt.AlignHCenter
                                            text: agentsScope.idleCount > 0
                                                ? ("Press / to search " + agentsScope.idleCount + " idle sessions or Tab for Idle")
                                                : "Claude, OMP, and T3 sessions appear here"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 11
                                            color: "#71717a"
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
                                            Layout.topMargin: index === 0 ? 3 : 9
                                            Layout.bottomMargin: 2
                                            text: model.headerText
                                            font.family: Theme.fontSans
                                            font.pixelSize: 11
                                            font.weight: Font.Medium
                                            color: "#71717a"
                                        }

                                        // ── Blocked / Needs Input Callout (warm neutral amber, crisp, zero gradient) ──
                                        Rectangle {
                                            visible: isUrgent
                                            Layout.fillWidth: true
                                            Layout.topMargin: index === 0 ? 2 : 4
                                            implicitHeight: urgCol.implicitHeight + 16
                                            radius: 8
                                            color: urgM.containsMouse ? "#211c11" : "#1a160e"
                                            border.width: 1
                                            border.color: (urgM.containsMouse || isSelected) ? "#a16207" : "#423315"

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
                                                anchors.margins: 8
                                                spacing: 7

                                                RowLayout {
                                                    Layout.fillWidth: true
                                                    spacing: 8

                                                    Rectangle { width: 7; height: 7; radius: 4; color: model.status === "error" ? "#ef4444" : "#eab308" }

                                                    ColumnLayout {
                                                        Layout.fillWidth: true
                                                        spacing: 1
                                                        Text {
                                                            Layout.fillWidth: true
                                                            text: model.title
                                                            elide: Text.ElideRight
                                                            font.family: Theme.fontSans
                                                            font.pixelSize: 13
                                                            font.weight: Font.DemiBold
                                                            color: "#fafafa"
                                                        }
                                                        Text {
                                                            text: agentsScope.kindLabel(model.kind) + (model.workspace > 0 ? (" · WS " + model.workspace) : "") + " · " + model.age
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            color: "#ca8a04"
                                                        }
                                                    }

                                                    Rectangle {
                                                        visible: model.slotNum <= 9
                                                        width: 20; height: 20; radius: 4
                                                        color: "#292212"
                                                        border.width: 1
                                                        border.color: "#715318"
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: String(model.slotNum)
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            font.weight: Font.Bold
                                                            color: "#facc15"
                                                        }
                                                    }
                                                }

                                                RowLayout {
                                                    Layout.fillWidth: true
                                                    spacing: 6
                                                    Rectangle {
                                                        Layout.fillWidth: true
                                                        implicitHeight: 26
                                                        radius: 5
                                                        color: "#111113"
                                                        border.width: 1
                                                        border.color: "#2e2615"
                                                        Text {
                                                            anchors.verticalCenter: parent.verticalCenter
                                                            anchors.left: parent.left; anchors.right: parent.right
                                                            anchors.leftMargin: 8; anchors.rightMargin: 8
                                                            text: (model.detail && model.detail.length > 0) ? model.detail : "Waiting for approval"
                                                            elide: Text.ElideRight
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 11
                                                            color: "#fef08a"
                                                        }
                                                    }
                                                    Rectangle {
                                                        implicitHeight: 26
                                                        implicitWidth: 60
                                                        radius: 5
                                                        color: "#eab308"
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: "Jump ↵"
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            font.weight: Font.Bold
                                                            color: "#111113"
                                                        }
                                                    }
                                                }
                                            }
                                        }

                                        // ── Pure Minimal Row (zero icon boxes, zero glow, pure typography) ──
                                        Rectangle {
                                            id: rowCard
                                            visible: !isUrgent
                                            Layout.fillWidth: true
                                            implicitHeight: 44
                                            radius: 7
                                            property bool hovered: rowMouse.containsMouse || ackBtnMouse.containsMouse
                                            property color dCol: agentsScope.dotColor(model.status)
                                            property bool isLive: model.status === "working"
                                            property bool isIdleRow: model.status === "idle"

                                            color: (hovered || isSelected) ? "#1c1c20" : "transparent"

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

                                                // Clean 6px status dot
                                                Rectangle {
                                                    width: 6; height: 6; radius: 3
                                                    color: rowCard.dCol
                                                    SequentialAnimation on opacity {
                                                        running: agentsScope.open && rowCard.isLive
                                                        loops: Animation.Infinite
                                                        NumberAnimation { from: 1.0; to: 0.35; duration: 900; easing.type: Easing.InOutSine }
                                                        NumberAnimation { from: 0.35; to: 1.0; duration: 900; easing.type: Easing.InOutSine }
                                                    }
                                                }

                                                // Title + quiet metadata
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
                                                        color: (rowCard.isIdleRow && !rowCard.hovered && !isSelected) ? "#a1a1aa" : "#f4f4f5"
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
                                                        color: "#71717a"
                                                    }
                                                }

                                                // Quiet workspace + age
                                                Text {
                                                    visible: model.workspace > 0
                                                    text: "WS " + model.workspace
                                                    font.family: Theme.fontMono
                                                    font.pixelSize: 10
                                                    color: (rowCard.hovered || isSelected) ? "#e4e4e7" : "#71717a"
                                                }

                                                Text {
                                                    Layout.preferredWidth: 34
                                                    horizontalAlignment: Text.AlignRight
                                                    text: model.age
                                                    font.family: Theme.fontMono
                                                    font.pixelSize: 10
                                                    color: "#52525b"
                                                }

                                                // Hover ack OR monochrome keycap
                                                Item {
                                                    width: 20; height: 20

                                                    Rectangle {
                                                        visible: (model.status === "done") && rowCard.hovered
                                                        anchors.fill: parent
                                                        radius: 4
                                                        color: ackBtnMouse.containsMouse ? "#143322" : "#27272a"
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: "✓"
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            font.weight: Font.Bold
                                                            color: ackBtnMouse.containsMouse ? "#4ade80" : "#e4e4e7"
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
                                                        width: 19; height: 19; radius: 4
                                                        color: isSelected ? "#27272a" : "#18181b"
                                                        border.width: 1
                                                        border.color: isSelected ? "#3f3f46" : "#27272a"
                                                        Text {
                                                            anchors.centerIn: parent
                                                            text: String(model.slotNum)
                                                            font.family: Theme.fontMono
                                                            font.pixelSize: 10
                                                            color: isSelected ? "#f4f4f5" : "#71717a"
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }

                                // Idle browser row
                                Rectangle {
                                    visible: !agentsScope.searchOpen && agentsScope.activeFilter !== "idle" && agentsScope.idleCount > 0
                                    Layout.fillWidth: true
                                    Layout.topMargin: 4
                                    implicitHeight: 26
                                    radius: 6
                                    color: idleTabM.containsMouse ? "#1c1c20" : "transparent"
                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 10; anchors.rightMargin: 8
                                        Text {
                                            text: agentsScope.idleCount + " idle sessions"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 11
                                            color: "#71717a"
                                        }
                                        Item { Layout.fillWidth: true }
                                        Text {
                                            text: "Tab · /"
                                            font.family: Theme.fontMono
                                            font.pixelSize: 10
                                            color: "#52525b"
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
                    }

                    // ── Quiet Footer ──
                    Rectangle {
                        Layout.fillWidth: true
                        height: 1
                        color: "#222226"
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 28
                        color: "#0d0d0f"

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 14
                            anchors.rightMargin: 14
                            spacing: 8

                            Text {
                                text: agentsScope.activeFilter === "idle"
                                    ? "Idle · Tab active · / search · Esc"
                                    : "1-9 jump · Enter · / search · Tab · C clear"
                                font.family: Theme.fontMono
                                font.pixelSize: 10
                                color: "#52525b"
                            }

                            Item { Layout.fillWidth: true }

                            Text {
                                text: agentsScope.totalCount + ""
                                font.family: Theme.fontMono
                                font.pixelSize: 10
                                color: "#52525b"
                            }
                        }
                    }
                }
            }
        }
    }
}
