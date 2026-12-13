import QtQuick
import QtQuick.Layouts

// Inline T3 Code agent spawn composer inside the 472px Swarmbar panel.
// Mode-swaps with the agent list so prompt typing, project/model picking,
// and effort cycling stay keyboard-first with zero modal bloat.
ColumnLayout {
    id: composer

    property var meta: ({ available: false, serverUp: true, reason: "", defaults: {}, projects: [], models: [] })
    property string errorText: ""
    property bool busy: false
    property int cardRadius: 12

    property string selectedProjectId: ""
    property string selectedModelKey: ""
    property string selectedEffort: ""
    property bool userPickedProject: false
    property bool userPickedModel: false
    property bool userPickedEffort: false

    // "" | "project" | "model"
    property string pickerKind: ""
    property string pickerFilter: ""
    property int pickerIndex: 0

    signal submitRequested(var payload)
    signal cancelRequested()

    spacing: 0

    readonly property bool serverUp: meta && meta.serverUp !== false
    readonly property var projectsList: (meta && meta.projects) ? meta.projects : []
    readonly property var modelsList: (meta && meta.models) ? meta.models : []

    readonly property var currentProject: {
        for (let i = 0; i < projectsList.length; i++) {
            if (projectsList[i].id === selectedProjectId) return projectsList[i]
        }
        return projectsList.length > 0 ? projectsList[0] : null
    }

    readonly property var currentModel: {
        for (let i = 0; i < modelsList.length; i++) {
            if (modelsList[i].key === selectedModelKey) return modelsList[i]
        }
        return modelsList.length > 0 ? modelsList[0] : null
    }

    readonly property var currentEffortMeta: (currentModel && currentModel.effort) ? currentModel.effort : null

    readonly property var filteredRows: {
        const q = (pickerFilter || "").trim().toLowerCase()
        const tokens = q.length > 0 ? q.split(/\s+/).filter(function(t) { return t.length > 0 }) : []
        const src = pickerKind === "project" ? projectsList : (pickerKind === "model" ? modelsList : [])
        const out = []
        for (let i = 0; i < src.length; i++) {
            const it = src[i]
            if (tokens.length > 0) {
                const hay = (pickerKind === "project"
                    ? ((it.title || "") + " " + (it.path || "") + (it.scratch ? " scratch no project" : ""))
                    : ((it.label || "") + " " + (it.sub || "") + " " + (it.instance || "") + " " + (it.model || "") + " " + (it.provider || ""))
                ).toLowerCase()
                let ok = true
                for (let t = 0; t < tokens.length; t++) {
                    if (hay.indexOf(tokens[t]) === -1) { ok = false; break }
                }
                if (!ok) continue
            }
            out.push(it)
            if (out.length >= 6) break
        }
        return out
    }

    onFilteredRowsChanged: {
        if (pickerIndex >= filteredRows.length) {
            pickerIndex = Math.max(0, filteredRows.length - 1)
        }
    }

    function applyMeta(newMeta) {
        if (!newMeta) return
        // Do not wipe valid cached lists on a transient DB read failure
        if (!newMeta.available && projectsList.length > 0 && (!newMeta.projects || newMeta.projects.length === 0)) {
            return
        }
        meta = newMeta
        const defs = (meta && meta.defaults) ? meta.defaults : {}
        if (projectsList.length > 0 && (!userPickedProject || !projectExists(selectedProjectId))) {
            selectedProjectId = defs.projectId || projectsList[0].id
        }
        const prevModelKey = selectedModelKey
        if (modelsList.length > 0 && (!userPickedModel || !modelExists(selectedModelKey))) {
            selectedModelKey = defs.modelKey || modelsList[0].key
            if (!userPickedEffort || selectedModelKey !== prevModelKey) {
                syncEffortDefault(false)
            }
        } else if (modelsList.length > 0 && !userPickedEffort) {
            syncEffortDefault(false)
        }
    }

    function projectExists(pid) {
        if (!pid) return false
        for (let i = 0; i < projectsList.length; i++) {
            if (projectsList[i].id === pid) return true
        }
        return false
    }

    function modelExists(mkey) {
        if (!mkey) return false
        for (let i = 0; i < modelsList.length; i++) {
            if (modelsList[i].key === mkey) return true
        }
        return false
    }

    function syncEffortDefault(resetUserFlag) {
        if (resetUserFlag) userPickedEffort = false
        const m = currentModel
        if (m && m.effort && m.effort.value) {
            selectedEffort = m.effort.value
        } else if (m && m.effort && m.effort.levels && m.effort.levels.length > 0) {
            selectedEffort = m.effort.levels[0]
        } else {
            selectedEffort = ""
        }
    }

    function clearDraftIfMatches(submittedText) {
        if (!submittedText) return
        if ((promptInput.text || "").trim() === submittedText) {
            promptInput.text = ""
        }
    }

    function resetSessionFlags() {
        const hasDraft = (promptInput.text || "").trim().length > 0
        if (!hasDraft) {
            userPickedProject = false
            userPickedModel = false
            userPickedEffort = false
        }
        pickerKind = ""
        pickerFilter = ""
        pickerIndex = 0
    }

    function focusPrompt() {
        pickerKind = ""
        pickerFilter = ""
        promptInput.forceActiveFocus()
        promptInput.cursorPosition = promptInput.text.length
    }

    function openPicker(kind) {
        if (pickerKind === kind) {
            focusPrompt()
            return
        }
        pickerKind = kind
        pickerFilter = ""
        pickerIndex = 0
        // Pre-highlight the currently selected project or model if visible in top 6
        const targetId = kind === "project" ? selectedProjectId : selectedModelKey
        for (let i = 0; i < filteredRows.length; i++) {
            const k = kind === "project" ? filteredRows[i].id : filteredRows[i].key
            if (k === targetId) { pickerIndex = i; break }
        }
        if (kind === "project") projFilterInput.forceActiveFocus()
        else modelFilterInput.forceActiveFocus()
    }

    function commitPickerIndex(idx) {
        if (idx < 0 || idx >= filteredRows.length) return
        const row = filteredRows[idx]
        if (pickerKind === "project") {
            selectedProjectId = row.id
            userPickedProject = true
        } else if (pickerKind === "model") {
            selectedModelKey = row.key
            userPickedModel = true
            syncEffortDefault(true)
        }
        focusPrompt()
    }

    function cycleEffort(delta) {
        const em = currentEffortMeta
        if (!em || !em.levels || em.levels.length === 0) return
        const cur = selectedEffort || em.value || em.levels[0]
        const idx = em.levels.indexOf(cur)
        const base = idx >= 0 ? idx : 0
        const step = delta === -1 ? -1 : 1
        selectedEffort = em.levels[(base + step + em.levels.length) % em.levels.length]
        userPickedEffort = true
    }

    function trySubmit() {
        if (busy || !serverUp) return
        const text = (promptInput.text || "").trim()
        if (text.length === 0) return
        const proj = currentProject
        const mod = currentModel
        if (!proj || !mod) return

        const opts = {}
        if (mod.effort && mod.effort.id && selectedEffort) {
            opts[mod.effort.id] = selectedEffort
        }
        submitRequested({
            projectId: proj.id,
            projectTitle: proj.title,
            provider: mod.provider,
            model: mod.model,
            modelLabel: mod.label,
            options: opts,
            prompt: text
        })
    }

    function handleGlobalKey(ev) {
        const ctrl = !!(ev.modifiers & Qt.ControlModifier)
        const shift = !!(ev.modifiers & Qt.ShiftModifier)
        if (ctrl && ev.key === Qt.Key_P) {
            openPicker("project")
            ev.accepted = true
            return true
        }
        if (ctrl && ev.key === Qt.Key_M) {
            openPicker("model")
            ev.accepted = true
            return true
        }
        if (ctrl && ev.key === Qt.Key_E) {
            cycleEffort(shift ? -1 : 1)
            ev.accepted = true
            return true
        }
        if (ev.key === Qt.Key_Escape) {
            if (pickerKind !== "") focusPrompt()
            else cancelRequested()
            ev.accepted = true
            return true
        }
        return false
    }

    // Small keycap matching AgentsOverlay's footer legend
    component MiniCap: Rectangle {
        property string label: ""
        property string glyph: ""
        implicitHeight: 18
        implicitWidth: glyph.length > 0 ? 18 : Math.max(18, capTxt.implicitWidth + 10)
        radius: 4
        color: Swarm.raised
        border.width: 1
        border.color: Swarm.line
        SwarmGlyph {
            visible: parent.glyph.length > 0
            anchors.centerIn: parent
            name: parent.glyph
            size: 11
            stroke: 1.5
            color: Swarm.textSub
        }
        Text {
            id: capTxt
            visible: parent.label.length > 0
            anchors.centerIn: parent
            text: parent.label
            font.family: Theme.fontMono
            font.pixelSize: 10
            font.weight: Font.Medium
            color: Swarm.textSub
        }
    }

    component MiniHint: Row {
        property string label: ""
        property string glyph: ""
        property string verb: ""
        spacing: 5
        MiniCap {
            anchors.verticalCenter: parent.verticalCenter
            label: parent.label
            glyph: parent.glyph
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: parent.verb
            font.family: Theme.fontSans
            font.pixelSize: 11
            color: Swarm.textDim
        }
    }

    // ── Prompt area: 1 to 4 lines, auto-growing then scrolling ──
    Item {
        Layout.fillWidth: true
        Layout.preferredHeight: Math.max(54, Math.min(104, promptInput.contentHeight + 28))

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 14
            anchors.topMargin: 13
            anchors.bottomMargin: 11
            spacing: 10

            SwarmGlyph {
                Layout.alignment: Qt.AlignTop
                Layout.topMargin: 2
                name: "spark"
                size: 14
                stroke: 1.6
                color: composer.serverUp ? Swarm.running : Swarm.error
            }

            Flickable {
                id: promptFlick
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                contentWidth: width
                contentHeight: promptInput.contentHeight
                boundsBehavior: Flickable.StopAtBounds

                TextEdit {
                    id: promptInput
                    width: promptFlick.width
                    wrapMode: TextEdit.Wrap
                    font.family: Theme.fontSans
                    font.pixelSize: 13
                    color: Swarm.text
                    selectionColor: Swarm.raisedHi
                    selectedTextColor: Swarm.text
                    onActiveFocusChanged: {
                        if (activeFocus && composer.pickerKind !== "") {
                            composer.pickerKind = ""
                            composer.pickerFilter = ""
                        }
                    }
                    onCursorRectangleChanged: {
                        if (cursorRectangle.y < promptFlick.contentY) {
                            promptFlick.contentY = cursorRectangle.y
                        } else if (cursorRectangle.y + cursorRectangle.height > promptFlick.contentY + promptFlick.height) {
                            promptFlick.contentY = cursorRectangle.y + cursorRectangle.height - promptFlick.height
                        }
                    }

                    Text {
                        visible: promptInput.text.length === 0
                        text: composer.serverUp ? "What should the agent do?" : "T3 Code is not running"
                        font.family: Theme.fontSans
                        font.pixelSize: 13
                        color: composer.serverUp ? Swarm.textFaint : Swarm.error
                    }

                    Keys.onPressed: function(ev) {
                        if (composer.handleGlobalKey(ev)) return
                        if (ev.key === Qt.Key_Tab) {
                            composer.openPicker("project")
                            ev.accepted = true
                        } else if (ev.key === Qt.Key_Return || ev.key === Qt.Key_Enter) {
                            if (ev.modifiers & Qt.ShiftModifier) {
                                ev.accepted = false
                            } else {
                                composer.trySubmit()
                                ev.accepted = true
                            }
                        }
                    }
                }
            }
        }
    }

    Rectangle {
        Layout.fillWidth: true
        implicitHeight: 1
        color: Swarm.lineSoft
    }

    // ── Chip row: project, model/provider, optional effort ──
    Item {
        Layout.fillWidth: true
        Layout.preferredHeight: 38

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 12
            anchors.rightMargin: 12
            spacing: 6

            // Project chip (becomes filter input when project picker is open)
            Rectangle {
                id: projChip
                Layout.preferredHeight: 24
                Layout.preferredWidth: composer.pickerKind === "project"
                    ? 150
                    : Math.min(148, projChipRow.implicitWidth + 14)
                radius: 6
                color: composer.pickerKind === "project" ? Swarm.raisedHi : (projChipM.containsMouse ? Swarm.raisedHi : Swarm.raised)
                border.width: 1
                border.color: composer.pickerKind === "project" ? Swarm.running : Swarm.line

                RowLayout {
                    id: projChipRow
                    anchors.fill: parent
                    anchors.leftMargin: 7
                    anchors.rightMargin: 7
                    spacing: 5

                    SwarmGlyph {
                        name: "chevron"
                        size: 10
                        stroke: 1.7
                        color: composer.pickerKind === "project" ? Swarm.running : Swarm.textDim
                    }

                    Text {
                        visible: composer.pickerKind !== "project"
                        Layout.fillWidth: true
                        text: composer.currentProject ? composer.currentProject.title : "Project"
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        font.family: Theme.fontSans
                        font.pixelSize: 11
                        font.weight: Font.Medium
                        color: Swarm.text
                    }

                    TextInput {
                        id: projFilterInput
                        visible: composer.pickerKind === "project"
                        Layout.fillWidth: true
                        font.family: Theme.fontSans
                        font.pixelSize: 11
                        color: Swarm.text
                        selectionColor: Swarm.line
                        clip: true
                        text: composer.pickerKind === "project" ? composer.pickerFilter : ""
                        onTextChanged: {
                            if (composer.pickerKind === "project") {
                                composer.pickerFilter = text
                                composer.pickerIndex = 0
                            }
                        }
                        Text {
                            visible: projFilterInput.text.length === 0
                            anchors.verticalCenter: parent.verticalCenter
                            text: "Filter project..."
                            font.family: Theme.fontSans
                            font.pixelSize: 11
                            color: Swarm.textFaint
                        }
                        Keys.onPressed: function(ev) {
                            if (composer.handleGlobalKey(ev)) return
                            if (ev.key === Qt.Key_Tab) {
                                composer.openPicker("model")
                                ev.accepted = true
                            } else if (ev.key === Qt.Key_Down) {
                                if (composer.filteredRows.length > 0)
                                    composer.pickerIndex = (composer.pickerIndex + 1) % composer.filteredRows.length
                                ev.accepted = true
                            } else if (ev.key === Qt.Key_Up) {
                                if (composer.filteredRows.length > 0)
                                    composer.pickerIndex = (composer.pickerIndex - 1 + composer.filteredRows.length) % composer.filteredRows.length
                                ev.accepted = true
                            } else if (ev.key === Qt.Key_Return || ev.key === Qt.Key_Enter) {
                                composer.commitPickerIndex(composer.pickerIndex)
                                ev.accepted = true
                            }
                        }
                    }
                }

                MouseArea {
                    id: projChipM
                    visible: composer.pickerKind !== "project"
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: composer.openPicker("project")
                }
            }

            // Model chip (becomes filter input when model picker is open)
            Rectangle {
                id: modelChip
                Layout.preferredHeight: 24
                Layout.fillWidth: true
                radius: 6
                color: composer.pickerKind === "model" ? Swarm.raisedHi : (modelChipM.containsMouse ? Swarm.raisedHi : Swarm.raised)
                border.width: 1
                border.color: composer.pickerKind === "model" ? Swarm.running : Swarm.line

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 8
                    anchors.rightMargin: 8
                    spacing: 5

                    Text {
                        visible: composer.pickerKind !== "model"
                        Layout.fillWidth: true
                        elide: Text.ElideRight
                        text: composer.currentModel ? composer.currentModel.label : "Model"
                        textFormat: Text.PlainText
                        font.family: Theme.fontSans
                        font.pixelSize: 11
                        font.weight: Font.Medium
                        color: Swarm.text
                    }

                    Text {
                        visible: composer.pickerKind !== "model" && composer.currentModel !== null && (composer.currentModel.instance || "").length > 0
                        Layout.maximumWidth: 96
                        elide: Text.ElideRight
                        text: composer.currentModel ? composer.currentModel.instance : ""
                        textFormat: Text.PlainText
                        font.family: Theme.fontMono
                        font.pixelSize: 10
                        color: (composer.currentModel && composer.currentModel.ambiguous) ? Swarm.textSub : Swarm.textFaint
                    }

                    TextInput {
                        id: modelFilterInput
                        visible: composer.pickerKind === "model"
                        Layout.fillWidth: true
                        font.family: Theme.fontSans
                        font.pixelSize: 11
                        color: Swarm.text
                        selectionColor: Swarm.line
                        clip: true
                        text: composer.pickerKind === "model" ? composer.pickerFilter : ""
                        onTextChanged: {
                            if (composer.pickerKind === "model") {
                                composer.pickerFilter = text
                                composer.pickerIndex = 0
                            }
                        }
                        Text {
                            visible: modelFilterInput.text.length === 0
                            anchors.verticalCenter: parent.verticalCenter
                            text: "Filter model..."
                            font.family: Theme.fontSans
                            font.pixelSize: 11
                            color: Swarm.textFaint
                        }
                        Keys.onPressed: function(ev) {
                            if (composer.handleGlobalKey(ev)) return
                            if (ev.key === Qt.Key_Tab) {
                                composer.focusPrompt()
                                ev.accepted = true
                            } else if (ev.key === Qt.Key_Down) {
                                if (composer.filteredRows.length > 0)
                                    composer.pickerIndex = (composer.pickerIndex + 1) % composer.filteredRows.length
                                ev.accepted = true
                            } else if (ev.key === Qt.Key_Up) {
                                if (composer.filteredRows.length > 0)
                                    composer.pickerIndex = (composer.pickerIndex - 1 + composer.filteredRows.length) % composer.filteredRows.length
                                ev.accepted = true
                            } else if (ev.key === Qt.Key_Return || ev.key === Qt.Key_Enter) {
                                composer.commitPickerIndex(composer.pickerIndex)
                                ev.accepted = true
                            }
                        }
                    }
                }

                MouseArea {
                    id: modelChipM
                    visible: composer.pickerKind !== "model"
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: composer.openPicker("model")
                }
            }

            // Effort chip (shown only when model has an effort-like option)
            Rectangle {
                visible: composer.currentEffortMeta !== null
                Layout.preferredHeight: 24
                Layout.preferredWidth: effortTxt.implicitWidth + 14
                radius: 6
                color: effortM.containsMouse ? Swarm.raisedHi : Swarm.raised
                border.width: 1
                border.color: effortM.containsMouse ? Swarm.textDim : Swarm.line

                Text {
                    id: effortTxt
                    anchors.centerIn: parent
                    text: composer.selectedEffort || (composer.currentEffortMeta ? composer.currentEffortMeta.value : "")
                    font.family: Theme.fontMono
                    font.pixelSize: 10
                    font.weight: Font.Medium
                    color: Swarm.textSub
                }

                MouseArea {
                    id: effortM
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    acceptedButtons: Qt.LeftButton | Qt.RightButton
                    onClicked: function(ev) {
                        composer.cycleEffort(ev.button === Qt.RightButton ? -1 : 1)
                    }
                }
            }
        }
    }

    // ── Inline picker list (max 6 rows of 30px) ──
    Rectangle {
        visible: composer.pickerKind !== ""
        Layout.fillWidth: true
        implicitHeight: 1
        color: Swarm.lineSoft
    }

    Item {
        visible: composer.pickerKind !== ""
        Layout.fillWidth: true
        Layout.preferredHeight: composer.filteredRows.length > 0 ? (composer.filteredRows.length * 30 + 10) : 40

        Column {
            anchors.fill: parent
            anchors.leftMargin: 8
            anchors.rightMargin: 8
            anchors.topMargin: 5
            anchors.bottomMargin: 5

            Text {
                visible: composer.filteredRows.length === 0
                width: parent.width
                height: 30
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                text: "No matching " + (composer.pickerKind === "project" ? "projects" : "models")
                font.family: Theme.fontSans
                font.pixelSize: 12
                color: Swarm.textFaint
            }

            Repeater {
                model: composer.filteredRows

                delegate: Rectangle {
                    required property var modelData
                    required property int index
                    readonly property bool isSelected: index === composer.pickerIndex
                    readonly property bool isCurrent: composer.pickerKind === "project"
                        ? (modelData.id === composer.selectedProjectId)
                        : (modelData.key === composer.selectedModelKey)

                    width: parent.width
                    height: 30
                    radius: 6
                    color: isSelected ? Swarm.raised : (rowM.containsMouse ? Swarm.raised : "transparent")
                    border.width: isSelected ? 1 : 0
                    border.color: Swarm.line

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 9
                        anchors.rightMargin: 9
                        spacing: 7

                        Text {
                            Layout.fillWidth: true
                            elide: Text.ElideRight
                            text: composer.pickerKind === "project"
                                ? modelData.title
                                : (modelData.sub && modelData.sub.length > 0 ? (modelData.label + "  " + modelData.sub) : modelData.label)
                            textFormat: Text.PlainText
                            font.family: Theme.fontSans
                            font.pixelSize: 12
                            font.weight: isCurrent ? Font.DemiBold : Font.Normal
                            color: isSelected || isCurrent ? Swarm.text : Swarm.textSub
                        }

                        SwarmGlyph {
                            visible: composer.pickerKind === "model" && !!modelData.favorite
                            name: "star"
                            size: 10
                            stroke: 1.5
                            color: Swarm.attention
                        }

                        Text {
                            elide: Text.ElideLeft
                            Layout.maximumWidth: 150
                            text: composer.pickerKind === "project" ? (modelData.path || "") : (modelData.instance || "")
                            textFormat: Text.PlainText
                            font.family: Theme.fontMono
                            font.pixelSize: 10
                            color: composer.pickerKind === "model" && modelData.ambiguous ? Swarm.textSub : Swarm.textFaint
                        }

                        SwarmGlyph {
                            visible: isCurrent
                            name: "check"
                            size: 11
                            stroke: 1.7
                            color: Swarm.running
                        }
                    }

                    MouseArea {
                        id: rowM
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onEntered: composer.pickerIndex = index
                        onClicked: composer.commitPickerIndex(index)
                    }
                }
            }
        }
    }

    // ── Inline status/error banner (server down, no models, spawning, or previous failure) ──
    Rectangle {
        readonly property bool noModels: composer.serverUp && composer.modelsList.length === 0 && !!(composer.meta && composer.meta.available)
        visible: !composer.serverUp || noModels || composer.busy || composer.errorText.length > 0
        Layout.fillWidth: true
        Layout.preferredHeight: 28
        color: composer.busy ? Swarm.mix(Swarm.base, Swarm.running, 0.12) : Swarm.mix(Swarm.base, Swarm.error, 0.12)

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 14
            spacing: 7

            SwarmGlyph {
                name: composer.busy ? "spark" : "alert"
                size: 12
                stroke: 1.7
                color: composer.busy ? Swarm.running : Swarm.error
            }
            Text {
                Layout.fillWidth: true
                elide: Text.ElideRight
                text: composer.busy
                    ? "Spawning agent..."
                    : (!composer.serverUp
                        ? "T3 Code is not running"
                        : (parent.parent.noModels ? "No enabled models found in T3 Code" : composer.errorText))
                textFormat: Text.PlainText
                font.family: Theme.fontSans
                font.pixelSize: 11
                font.weight: Font.Medium
                color: composer.busy ? Swarm.running : Swarm.error
            }
        }
    }

    Rectangle {
        Layout.fillWidth: true
        implicitHeight: 1
        color: Swarm.lineSoft
    }

    // ── Sunken footer matching AgentsOverlay ──
    Rectangle {
        Layout.fillWidth: true
        Layout.preferredHeight: 32
        color: Swarm.sunken
        bottomLeftRadius: composer.cardRadius
        bottomRightRadius: composer.cardRadius

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 12
            spacing: 11

            MiniHint { glyph: "return"; verb: composer.pickerKind !== "" ? "select" : "spawn" }
            MiniHint { label: "^P"; verb: "project" }
            MiniHint { label: "^M"; verb: "model" }
            MiniHint { visible: composer.currentEffortMeta !== null; label: "^E"; verb: "effort" }

            Item { Layout.fillWidth: true }

            MiniCap { label: "esc" }
        }
    }
}
