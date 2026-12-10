import QtQuick
import QtQuick.Layouts
import QtQuick.Effects
import Quickshell
import Quickshell.Wayland
import Quickshell.Io

Scope {
    id: agentsScope

    property bool open: false
    property bool pendingRefresh: false
    property bool searchOpen: false
    property bool themePickerOpen: false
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
    // Agents currently blocked (waiting or error), used to retire their sticky toasts
    property var attentionIds: ({})

    // Panel geometry. The window is larger than the card so the drop shadow has room;
    // the input mask keeps the shadow margin click-through.
    readonly property int panelWidth: 472
    readonly property int padX: 28
    readonly property int padTop: 6
    readonly property int padBottom: 40

    // Header filter segments, also the at-a-glance status summary
    readonly property var segments: {
        const s = []
        const u = waitingCount + errorCount
        if (u > 0) s.push({ key: "waiting", n: u, label: "needs input", st: "waiting" })
        if (workingCount > 0) s.push({ key: "working", n: workingCount, label: "running", st: "working" })
        if (doneCount > 0) s.push({ key: "done", n: doneCount, label: "ready", st: "done" })
        if (idleCount > 0) s.push({ key: "idle", n: idleCount, label: "idle", st: "idle" })
        return s
    }

    function resolveToast(agentId) {
        if (agentId) agentsScope.agentNudge("", "", "", "resolve", 0, agentId)
    }

    function toggle() {
        if (open) {
            close()
        } else {
            activeFilter = "all"
            searchOpen = false
            themePickerOpen = false
            searchQuery = ""
            if (searchInput) searchInput.text = ""
            selectedIndex = 0
            listFlick.contentY = 0
            refreshNow()
            open = true
            navFocusTimer.restart()
        }
    }

    function close() {
        open = false
        searchOpen = false
        themePickerOpen = false
        searchQuery = ""
        if (searchInput) searchInput.text = ""
    }

    function openSearch() {
        themePickerOpen = false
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
        resolveToast(agentId)
        refreshSoon.restart()
    }

    function ackAll() {
        actionProc.command = ["python3", helperPath, "ack-all"]
        actionProc.running = false
        actionProc.running = true
        for (const id in attentionIds) resolveToast(id)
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
        const it = rowRepeater.itemAt(selectedIndex)
        if (!it) return
        const yTop = it.y
        const yBot = it.y + it.height
        const maxY = Math.max(0, listFlick.contentHeight - listFlick.height)
        if (selectedIndex === 0 || yTop < listFlick.contentY) {
            listFlick.contentY = selectedIndex === 0 ? 0 : Math.max(0, yTop - 6)
        } else if (yBot > listFlick.contentY + listFlick.height) {
            listFlick.contentY = Math.min(maxY, yBot - listFlick.height + 6)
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
        return Swarm.toolLabel(k)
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

        const kept = []
        const secCounts = {}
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
            kept.push(a)
            const k = sectionKey(a.status)
            secCounts[k] = (secCounts[k] || 0) + 1
        }

        const out = []
        let prevSec = ""
        let slot = 0
        for (let i = 0; i < kept.length; i++) {
            const a = kept[i]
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
                headerCount: secCounts[sec] || 0,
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

            const nowAttention = {}
            const arr = d.agents || []
            for (let i = 0; i < arr.length; i++) {
                const a = arr[i]
                if (a.status === "waiting" || a.status === "error") nowAttention[a.id || ""] = true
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

            // An agent that stopped being blocked retires its sticky toast
            for (const oldId in attentionIds) {
                if (!nowAttention[oldId]) resolveToast(oldId)
            }
            attentionIds = nowAttention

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

    // Keycap: one flat cap, vector glyph and/or mono label
    component Keycap: Rectangle {
        property string label: ""
        property string glyph: ""
        property color ink: Swarm.textSub
        property color cap: Swarm.raised
        property color edge: Swarm.line
        implicitHeight: 18
        implicitWidth: Math.max(18, capRow.implicitWidth + 10)
        radius: 4
        color: cap
        border.width: 1
        border.color: edge
        Row {
            id: capRow
            anchors.centerIn: parent
            spacing: 3
            SwarmGlyph {
                visible: glyph.length > 0
                anchors.verticalCenter: parent.verticalCenter
                name: glyph.length > 0 ? glyph : "agent"
                size: 10
                stroke: 1.3
                color: ink
            }
            Text {
                visible: label.length > 0
                anchors.verticalCenter: parent.verticalCenter
                text: label
                font.family: Theme.fontMono
                font.pixelSize: 10
                font.weight: Font.Medium
                color: ink
            }
        }
    }

    // Footer hint: keycap(s) followed by a quiet verb
    component Hint: Row {
        property string label: ""
        property string glyph: ""
        property string verb: ""
        spacing: 5
        Keycap {
            anchors.verticalCenter: parent.verticalCenter
            label: parent.label
            glyph: parent.glyph
            implicitHeight: 16
            cap: Swarm.base
            ink: Swarm.textDim
            edge: Swarm.lineSoft
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: verb
            font.family: Theme.fontSans
            font.pixelSize: 11
            color: Swarm.textFaint
        }
    }

    PanelWindow {
        id: agentsWindow

        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "qs-agents"
        WlrLayershell.exclusionMode: ExclusionMode.Ignore
        WlrLayershell.keyboardFocus: agentsScope.open ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None

        anchors { top: true }
        margins { top: 44 - agentsScope.padTop }

        implicitWidth: agentsScope.panelWidth + agentsScope.padX * 2
        implicitHeight: Math.min(620, Math.max(150, panelCard.height)) + agentsScope.padTop + agentsScope.padBottom
        color: "transparent"
        visible: agentsScope.open || panelCard.opacity > 0.01

        // Only the card takes input; the shadow margin stays click-through
        mask: Region { item: panelCard }

        Item {
            id: rootNav
            anchors.fill: parent
            focus: agentsScope.open

            Keys.onPressed: function(ev) {
                if (ev.key === Qt.Key_Slash || ((ev.modifiers & Qt.ControlModifier) && ev.key === Qt.Key_F)) {
                    agentsScope.openSearch()
                    ev.accepted = true
                } else if (ev.key === Qt.Key_T) {
                    if (ev.modifiers & Qt.ShiftModifier) Swarm.cycleTheme()
                    else agentsScope.themePickerOpen = !agentsScope.themePickerOpen
                    ev.accepted = true
                } else if (agentsScope.themePickerOpen && ev.key >= Qt.Key_1 && ev.key < Qt.Key_1 + Swarm.themes.length) {
                    Swarm.setTheme(Swarm.themes[ev.key - Qt.Key_1].id)
                    ev.accepted = true
                } else if (ev.key === Qt.Key_Escape) {
                    if (agentsScope.themePickerOpen) {
                        agentsScope.themePickerOpen = false
                    } else if (agentsScope.searchOpen || agentsScope.searchQuery.length > 0) {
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

            // Soft ambient shadow: real elevation instead of a glow or a blur halo
            RectangularShadow {
                anchors.fill: panelCard
                radius: panelCard.radius
                blur: 30
                spread: -3
                offset.y: 10
                color: Swarm.shadow
                opacity: panelCard.opacity
            }

            Rectangle {
                id: panelCard
                x: agentsScope.padX
                width: agentsScope.panelWidth
                height: Math.min(620, mainCol.implicitHeight)
                radius: 12
                color: Swarm.base

                y: agentsScope.padTop + (agentsScope.open ? 0 : -6)
                opacity: agentsScope.open ? 1.0 : 0.0

                Behavior on y { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
                Behavior on opacity { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }

                ColumnLayout {
                    id: mainCol
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.top: parent.top
                    spacing: 0

                    // ── Header: status summary that doubles as the filter bar, or inline search ──
                    Item {
                        Layout.fillWidth: true
                        implicitHeight: 44

                        RowLayout {
                            visible: !agentsScope.searchOpen
                            anchors.fill: parent
                            anchors.leftMargin: 16
                            anchors.rightMargin: 10
                            spacing: 6

                            Text {
                                visible: agentsScope.segments.length === 0
                                text: "All quiet"
                                font.family: Theme.fontSans
                                font.pixelSize: 13
                                font.weight: Font.DemiBold
                                color: Swarm.text
                            }

                            Row {
                                Layout.fillHeight: true
                                spacing: 16

                                Repeater {
                                    model: agentsScope.segments

                                    delegate: Item {
                                        required property var modelData
                                        readonly property bool active: agentsScope.activeFilter === modelData.key
                                        readonly property bool dimmed: agentsScope.activeFilter !== "all" && !active
                                        readonly property color hue: Swarm.statusColor(modelData.st)
                                        readonly property bool loud: modelData.key === "waiting"
                                        width: segRow.implicitWidth
                                        height: parent.height
                                        opacity: dimmed && !segM.containsMouse ? 0.5 : 1.0
                                        Behavior on opacity { NumberAnimation { duration: 110 } }

                                        Row {
                                            id: segRow
                                            anchors.verticalCenter: parent.verticalCenter
                                            spacing: 6
                                            Rectangle {
                                                anchors.verticalCenter: parent.verticalCenter
                                                width: 7; height: 7; radius: 4
                                                color: hue
                                            }
                                            Text {
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: modelData.n
                                                font.family: Theme.fontSans
                                                font.pixelSize: 13
                                                font.weight: Font.DemiBold
                                                color: loud ? hue : (modelData.key === "idle" ? Swarm.textSub : Swarm.text)
                                            }
                                            Text {
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: modelData.label
                                                font.family: Theme.fontSans
                                                font.pixelSize: 13
                                                font.weight: loud ? Font.DemiBold : Font.Normal
                                                color: loud ? hue : ((active || segM.containsMouse) ? Swarm.text : Swarm.textSub)
                                            }
                                        }

                                        // Active filter marker sits on the header divider
                                        Rectangle {
                                            visible: active
                                            anchors.bottom: parent.bottom
                                            anchors.left: parent.left
                                            anchors.right: parent.right
                                            height: 2
                                            radius: 1
                                            color: hue
                                        }

                                        MouseArea {
                                            id: segM
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: agentsScope.setFilter(active ? "all" : modelData.key)
                                        }
                                    }
                                }
                            }

                            Item { Layout.fillWidth: true }

                            Rectangle {
                                visible: (agentsScope.waitingCount + agentsScope.errorCount + agentsScope.doneCount) > 0
                                radius: 6
                                color: clearHover.containsMouse ? Swarm.raised : "transparent"
                                implicitHeight: 24
                                implicitWidth: clearTxt.implicitWidth + 14
                                Text {
                                    id: clearTxt
                                    anchors.centerIn: parent
                                    text: "Clear"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 12
                                    color: clearHover.containsMouse ? Swarm.text : Swarm.textDim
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
                                radius: 6
                                color: searchTrigM.containsMouse ? Swarm.raisedHi : Swarm.raised
                                border.width: 1
                                border.color: Swarm.line
                                implicitHeight: 24
                                implicitWidth: searchTrigRow.implicitWidth + 16
                                Row {
                                    id: searchTrigRow
                                    anchors.centerIn: parent
                                    spacing: 6
                                    SwarmGlyph {
                                        anchors.verticalCenter: parent.verticalCenter
                                        name: "search"
                                        size: 12
                                        stroke: 1.4
                                        color: Swarm.textSub
                                    }
                                    Text {
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: "/"
                                        font.family: Theme.fontMono
                                        font.pixelSize: 11
                                        font.weight: Font.Medium
                                        color: Swarm.textDim
                                    }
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

                        // Inline search input
                        RowLayout {
                            visible: agentsScope.searchOpen
                            anchors.fill: parent
                            anchors.leftMargin: 16
                            anchors.rightMargin: 10
                            spacing: 10

                            SwarmGlyph {
                                name: "search"
                                size: 14
                                stroke: 1.5
                                color: Swarm.textSub
                            }

                            Item {
                                Layout.fillWidth: true
                                implicitHeight: 24

                                Text {
                                    anchors.verticalCenter: parent.verticalCenter
                                    visible: searchInput.text.length === 0
                                    text: "Search " + agentsScope.totalCount + " sessions, active and idle"
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    color: Swarm.textFaint
                                }

                                TextInput {
                                    id: searchInput
                                    anchors.fill: parent
                                    verticalAlignment: TextInput.AlignVCenter
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    color: Swarm.text
                                    selectionColor: Swarm.raisedHi
                                    selectedTextColor: Swarm.text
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

                            Text {
                                visible: searchInput.text.length > 0
                                text: visibleModel.count + (visibleModel.count === 1 ? " match" : " matches")
                                font.family: Theme.fontMono
                                font.pixelSize: 10
                                color: Swarm.textDim
                            }

                            Keycap {
                                label: "esc"
                                implicitHeight: 20
                                ink: closeSearchM.containsMouse ? Swarm.text : Swarm.textDim
                                cap: closeSearchM.containsMouse ? Swarm.raisedHi : Swarm.raised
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
                        implicitHeight: 1
                        color: Swarm.lineSoft
                    }

                    // ── Session list ──
                    Item {
                        Layout.fillWidth: true
                        Layout.preferredHeight: Math.min(agentsScope.themePickerOpen ? 471 : 516, listCol.implicitHeight + 14)
                        clip: true

                        Flickable {
                            id: listFlick
                            anchors.fill: parent
                            anchors.leftMargin: 8
                            anchors.rightMargin: 8
                            anchors.topMargin: 6
                            anchors.bottomMargin: 6
                            contentHeight: listCol.implicitHeight + 2
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds

                            Behavior on contentY { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }

                            ColumnLayout {
                                id: listCol
                                width: parent.width
                                spacing: 2

                                Item {
                                    visible: visibleModel.count === 0
                                    Layout.fillWidth: true
                                    implicitHeight: 72
                                    ColumnLayout {
                                        anchors.centerIn: parent
                                        spacing: 4
                                        Text {
                                            Layout.alignment: Qt.AlignHCenter
                                            text: agentsScope.searchQuery.trim().length > 0
                                                ? ("No matches for \"" + agentsScope.searchQuery.trim() + "\"")
                                                : "No active agents"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 13
                                            font.weight: Font.Medium
                                            color: Swarm.text
                                        }
                                        Text {
                                            Layout.alignment: Qt.AlignHCenter
                                            text: agentsScope.idleCount > 0
                                                ? ("Press / to search " + agentsScope.idleCount + " idle sessions, or Tab for Idle")
                                                : "Claude, OMP, and T3 sessions appear here"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 11
                                            color: Swarm.textDim
                                        }
                                    }
                                }

                                Repeater {
                                    id: rowRepeater
                                    model: visibleModel
                                    delegate: ColumnLayout {
                                        id: rowWrap
                                        Layout.fillWidth: true
                                        spacing: 2

                                        property bool isUrgent: model.status === "waiting" || model.status === "error"
                                        property bool isSelected: index === agentsScope.selectedIndex
                                        property color hue: Swarm.statusColor(model.status)

                                        // Section header: semantic hue + count
                                        RowLayout {
                                            visible: model.showHeader
                                            Layout.fillWidth: true
                                            Layout.leftMargin: 9
                                            Layout.rightMargin: 9
                                            Layout.topMargin: index === 0 ? 4 : 10
                                            Layout.bottomMargin: 3
                                            spacing: 6
                                            Text {
                                                text: model.headerText
                                                font.family: Theme.fontSans
                                                font.pixelSize: 11
                                                font.weight: Font.DemiBold
                                                color: model.status === "idle" ? Swarm.textDim : Swarm.mix(rowWrap.hue, Swarm.textSub, rowWrap.isUrgent ? 0.0 : 0.25)
                                            }
                                            Text {
                                                text: model.headerCount
                                                font.family: Theme.fontMono
                                                font.pixelSize: 10
                                                color: Swarm.textFaint
                                            }
                                            Item { Layout.fillWidth: true }
                                        }

                                        Rectangle {
                                            id: rowCard
                                            Layout.fillWidth: true
                                            implicitHeight: rowWrap.isUrgent ? 68 : 46
                                            radius: 8

                                            property bool hovered: rowMouse.containsMouse || ackBtnMouse.containsMouse
                                            property bool active: hovered || rowWrap.isSelected
                                            property bool isLive: model.status === "working"
                                            property bool isIdleRow: model.status === "idle"
                                            property bool canAck: model.status === "done"
                                            // Solid fill so the status badge ring can match it exactly
                                            property color fill: rowWrap.isUrgent
                                                ? Swarm.mix(Swarm.base, rowWrap.hue, active ? 0.17 : 0.10)
                                                : (active ? Swarm.raised : Swarm.base)

                                            color: fill
                                            border.width: 1
                                            border.color: rowWrap.isUrgent
                                                ? Swarm.alpha(rowWrap.hue, rowWrap.isSelected ? 0.95 : 0.40)
                                                : (rowWrap.isSelected ? Swarm.line : rowCard.fill)

                                            Behavior on color { ColorAnimation { duration: 80 } }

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
                                                anchors.leftMargin: 9
                                                anchors.rightMargin: 9
                                                spacing: 10

                                                // Harness mark tile with a status badge on its corner
                                                Item {
                                                    implicitWidth: 28
                                                    implicitHeight: 28

                                                    Rectangle {
                                                        anchors.fill: parent
                                                        radius: 7
                                                        color: rowWrap.isUrgent
                                                            ? Swarm.mix(rowCard.fill, rowWrap.hue, 0.16)
                                                            : (rowCard.active ? Swarm.raisedHi : Swarm.raised)
                                                        border.width: 1
                                                        border.color: rowWrap.isUrgent ? Swarm.alpha(rowWrap.hue, 0.30) : Swarm.alpha(Swarm.text, 0.07)
                                                        SwarmGlyph {
                                                            anchors.centerIn: parent
                                                            name: Swarm.toolGlyph(model.kind)
                                                            size: 15
                                                            stroke: 1.5
                                                            color: rowWrap.isUrgent
                                                                ? Swarm.mix(rowWrap.hue, Swarm.text, 0.35)
                                                                : ((rowCard.isIdleRow && !rowCard.active) ? Swarm.textDim : Swarm.text)
                                                        }
                                                    }

                                                    Rectangle {
                                                        visible: !rowCard.isIdleRow
                                                        x: parent.width - 7
                                                        y: parent.height - 7
                                                        width: 11; height: 11; radius: 6
                                                        color: rowCard.fill
                                                        Rectangle {
                                                            anchors.centerIn: parent
                                                            width: 7; height: 7; radius: 4
                                                            color: rowWrap.hue
                                                            SequentialAnimation on opacity {
                                                                running: agentsScope.open && rowCard.isLive
                                                                loops: Animation.Infinite
                                                                alwaysRunToEnd: true
                                                                NumberAnimation { from: 1.0; to: 0.45; duration: 850; easing.type: Easing.InOutSine }
                                                                NumberAnimation { from: 0.45; to: 1.0; duration: 850; easing.type: Easing.InOutSine }
                                                            }
                                                        }
                                                    }
                                                }

                                                ColumnLayout {
                                                    Layout.fillWidth: true
                                                    spacing: rowWrap.isUrgent ? 2 : 1
                                                    Text {
                                                        Layout.fillWidth: true
                                                        text: model.title
                                                        elide: Text.ElideRight
                                                        font.family: Theme.fontSans
                                                        font.pixelSize: 13
                                                        font.weight: rowWrap.isUrgent ? Font.DemiBold : (rowCard.isIdleRow ? Font.Normal : Font.Medium)
                                                        color: (rowCard.isIdleRow && !rowCard.active) ? Swarm.textSub : Swarm.text
                                                    }
                                                    Text {
                                                        Layout.fillWidth: true
                                                        text: {
                                                            const k = Swarm.toolLabel(model.kind)
                                                            if (rowWrap.isUrgent) return model.project ? (k + " · " + model.project) : k
                                                            const sub = (model.detail && model.detail.length > 0) ? model.detail : model.project
                                                            return sub ? (k + " · " + sub) : k
                                                        }
                                                        elide: Text.ElideRight
                                                        font.family: Theme.fontSans
                                                        font.pixelSize: 11
                                                        color: rowWrap.isUrgent ? Swarm.textSub : Swarm.textDim
                                                    }
                                                    Text {
                                                        visible: rowWrap.isUrgent
                                                        Layout.fillWidth: true
                                                        text: (model.detail && model.detail.length > 0)
                                                            ? model.detail
                                                            : (model.status === "error" ? "Run failed" : "Waiting for your reply")
                                                        elide: Text.ElideRight
                                                        font.family: Theme.fontMono
                                                        font.pixelSize: 11
                                                        font.weight: Font.Medium
                                                        color: rowWrap.hue
                                                    }
                                                }

                                                Text {
                                                    visible: model.workspace > 0
                                                    text: "WS " + model.workspace
                                                    font.family: Theme.fontMono
                                                    font.pixelSize: 10
                                                    color: rowCard.active ? Swarm.textSub : Swarm.textDim
                                                }

                                                Text {
                                                    Layout.minimumWidth: 30
                                                    Layout.preferredWidth: Math.max(30, implicitWidth)
                                                    horizontalAlignment: Text.AlignRight
                                                    text: model.age
                                                    font.family: Theme.fontMono
                                                    font.pixelSize: 10
                                                    color: rowWrap.isUrgent ? Swarm.mix(rowWrap.hue, Swarm.textSub, 0.4) : Swarm.textDim
                                                }

                                                // Quick-jump keycap; on hover a ready row swaps it for an ack check
                                                Item {
                                                    implicitWidth: 20
                                                    implicitHeight: 20

                                                    Rectangle {
                                                        visible: rowCard.canAck && rowCard.hovered
                                                        anchors.fill: parent
                                                        radius: 5
                                                        color: ackBtnMouse.containsMouse ? Swarm.mix(Swarm.raised, Swarm.ready, 0.22) : Swarm.raisedHi
                                                        border.width: 1
                                                        border.color: ackBtnMouse.containsMouse ? Swarm.alpha(Swarm.ready, 0.6) : Swarm.line
                                                        SwarmGlyph {
                                                            anchors.centerIn: parent
                                                            name: "check"
                                                            size: 12
                                                            stroke: 1.7
                                                            color: ackBtnMouse.containsMouse ? Swarm.ready : Swarm.textSub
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

                                                    Keycap {
                                                        visible: model.slotNum <= 9 && !(rowCard.canAck && rowCard.hovered)
                                                        anchors.centerIn: parent
                                                        implicitWidth: 20
                                                        implicitHeight: 20
                                                        radius: 5
                                                        label: String(model.slotNum)
                                                        cap: rowWrap.isUrgent ? rowWrap.hue : (rowCard.active ? Swarm.raisedHi : Swarm.raised)
                                                        edge: rowWrap.isUrgent ? rowWrap.hue : Swarm.line
                                                        ink: rowWrap.isUrgent ? Swarm.attentionInk : (rowCard.active ? Swarm.text : Swarm.textDim)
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
                                    Layout.topMargin: 6
                                    implicitHeight: 30
                                    radius: 8
                                    color: idleTabM.containsMouse ? Swarm.raised : "transparent"
                                    RowLayout {
                                        anchors.fill: parent
                                        anchors.leftMargin: 9; anchors.rightMargin: 9
                                        spacing: 8
                                        Rectangle {
                                            Layout.leftMargin: 10
                                            Layout.rightMargin: 11
                                            implicitWidth: 7; implicitHeight: 7; radius: 4
                                            color: "transparent"
                                            border.width: 1
                                            border.color: Swarm.idle
                                        }
                                        Text {
                                            text: agentsScope.idleCount + " idle sessions"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 12
                                            color: idleTabM.containsMouse ? Swarm.text : Swarm.textDim
                                        }
                                        Item { Layout.fillWidth: true }
                                        Text {
                                            text: "Browse"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 11
                                            color: idleTabM.containsMouse ? Swarm.textSub : Swarm.textFaint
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

                        // Thin scroll position marker, only when the list overflows
                        Rectangle {
                            visible: listFlick.contentHeight > listFlick.height + 1
                            anchors.right: parent.right
                            anchors.rightMargin: 3
                            width: 2
                            radius: 1
                            color: Swarm.raisedHi
                            height: Math.max(24, listFlick.height * (listFlick.height / Math.max(1, listFlick.contentHeight)))
                            y: 6 + (listFlick.height - height) * (listFlick.contentY / Math.max(1, listFlick.contentHeight - listFlick.height))
                        }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 1
                        color: Swarm.lineSoft
                    }

                    // ── Theme picker: inline strip above the footer, live preview on click ──
                    Rectangle {
                        visible: agentsScope.themePickerOpen
                        Layout.fillWidth: true
                        Layout.preferredHeight: 44
                        color: Swarm.sunken

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            spacing: 6

                            Text {
                                Layout.leftMargin: 4
                                Layout.rightMargin: 4
                                text: "Theme"
                                font.family: Theme.fontSans
                                font.pixelSize: 11
                                font.weight: Font.DemiBold
                                color: Swarm.textDim
                            }

                            Repeater {
                                model: Swarm.themes

                                delegate: Rectangle {
                                    required property var modelData
                                    required property int index
                                    readonly property bool current: Swarm.themeId === modelData.id
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 28
                                    radius: 6
                                    color: current ? Swarm.raised : (chipM.containsMouse ? Swarm.base : "transparent")
                                    border.width: 1
                                    border.color: current ? Swarm.line : (chipM.containsMouse ? Swarm.lineSoft : "transparent")

                                    Row {
                                        anchors.centerIn: parent
                                        spacing: 7

                                        // Swatch: surface tone with the theme's accent as a center pip
                                        Rectangle {
                                            anchors.verticalCenter: parent.verticalCenter
                                            width: 12; height: 12; radius: 6
                                            color: modelData.swatch
                                            border.width: 1
                                            border.color: Swarm.alpha(Swarm.text, 0.22)
                                            Rectangle {
                                                anchors.centerIn: parent
                                                width: 6; height: 6; radius: 3
                                                color: modelData.accent
                                            }
                                        }
                                        Text {
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: modelData.label
                                            font.family: Theme.fontSans
                                            font.pixelSize: 12
                                            font.weight: current ? Font.DemiBold : Font.Normal
                                            color: current ? Swarm.text : (chipM.containsMouse ? Swarm.textSub : Swarm.textDim)
                                        }
                                        SwarmGlyph {
                                            visible: current
                                            anchors.verticalCenter: parent.verticalCenter
                                            name: "check"
                                            size: 11
                                            stroke: 1.7
                                            color: Swarm.textSub
                                        }
                                    }

                                    MouseArea {
                                        id: chipM
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: Swarm.setTheme(modelData.id)
                                    }
                                }
                            }
                        }
                    }

                    Rectangle {
                        visible: agentsScope.themePickerOpen
                        Layout.fillWidth: true
                        implicitHeight: 1
                        color: Swarm.lineSoft
                    }

                    // ── Footer: keycap legend on a sunken strip ──
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: 32
                        color: Swarm.sunken
                        bottomLeftRadius: panelCard.radius
                        bottomRightRadius: panelCard.radius

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 14
                            anchors.rightMargin: 12
                            spacing: 12

                            Hint { glyph: "return"; verb: "jump" }
                            Hint { label: "1-9"; verb: "quick jump" }
                            Hint { label: "tab"; verb: agentsScope.activeFilter === "all" ? "filter" : agentsScope.activeFilter === "waiting" ? "needs input" : agentsScope.activeFilter === "working" ? "running" : agentsScope.activeFilter === "done" ? "ready" : "idle" }
                            Hint { label: "C"; verb: "clear" }

                            Item { Layout.fillWidth: true }

                            // Theme trigger: swatch dot + active theme label, toggles the picker
                            Rectangle {
                                Layout.preferredHeight: 20
                                implicitWidth: themeTrigRow.implicitWidth + 12
                                radius: 5
                                color: (themeTrigM.containsMouse || agentsScope.themePickerOpen) ? Swarm.raised : "transparent"
                                Row {
                                    id: themeTrigRow
                                    anchors.centerIn: parent
                                    spacing: 5
                                    Rectangle {
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: 7; height: 7; radius: 4
                                        color: Swarm.themeId === "classic" ? Swarm.textSub
                                            : Swarm.themeId === "wallpaper" ? Theme.primary
                                            : Swarm.attention
                                    }
                                    Text {
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: Swarm.currentThemeLabel()
                                        font.family: Theme.fontSans
                                        font.pixelSize: 11
                                        color: (themeTrigM.containsMouse || agentsScope.themePickerOpen) ? Swarm.textSub : Swarm.textFaint
                                    }
                                }
                                MouseArea {
                                    id: themeTrigM
                                    anchors.fill: parent
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: agentsScope.themePickerOpen = !agentsScope.themePickerOpen
                                }
                            }

                            Row {
                                spacing: 3
                                Keycap {
                                    glyph: "command"
                                    implicitHeight: 16
                                    cap: Swarm.base
                                    ink: Swarm.textSub
                                    edge: Swarm.lineSoft
                                }
                                Keycap {
                                    label: "B"
                                    implicitHeight: 16
                                    cap: Swarm.base
                                    ink: Swarm.textSub
                                    edge: Swarm.lineSoft
                                }
                            }
                        }
                    }
                }

                // Border drawn last so no child ever paints over the hairline
                Rectangle {
                    anchors.fill: parent
                    radius: panelCard.radius
                    color: "transparent"
                    border.width: 1
                    border.color: Swarm.line
                }
            }
        }
    }
}
