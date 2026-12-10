import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Wayland
import Quickshell.Io
import Quickshell.Services.Notifications

Scope {
    id: notifScope

    property bool paused: false
    property bool soundEnabled: true

    signal hudTriggered(string summary, int value, string iconPath)

    ListModel {
        id: activeModel
    }

    property var liveObjects: ({})
    property var queuedEntries: ([])

    Process { id: pauseSyncProc }

    function syncPauseFile(isPaused) {
        const flag = isPaused ? "1" : "0"
        pauseSyncProc.command = [
            "bash", "-c",
            "printf '%s\\n' \"$1\" > \"${XDG_RUNTIME_DIR:-/tmp}/qs-notif-paused\"; pkill -RTMIN+11 waybar >/dev/null 2>&1 || true",
            "_", flag
        ]
        pauseSyncProc.running = false
        pauseSyncProc.running = true
    }

    Component.onCompleted: syncPauseFile(false)

    function privacyRuleFor(appName) {
        const a = (appName || "").toLowerCase()
        if (a.startsWith("telegram")) return { body: "New message" }
        if (a.indexOf("iscord") !== -1) return { body: "New message" }
        if (a === "vesktop") return { body: "New message" }
        if (a.startsWith("signal")) return { body: "New message" }
        if (a === "slack") return { body: "New message" }
        if (a === "thunderbird") return { body: "New mail" }
        if (a.startsWith("zen")) return { body: "New notification" }
        return null
    }

    function isScreenshotNotif(appName, summary, body) {
        const hay = ((appName || "") + " " + (summary || "") + " " + (body || "")).toLowerCase()
        return hay.indexOf("screenshot") !== -1
    }

    function detectKind(appName, summary, body, urgency) {
        if (urgency === NotificationUrgency.Critical) return "critical"
        if (isScreenshotNotif(appName, summary, body)) return "low"
        const hay = ((appName || "") + " " + (summary || "")).toLowerCase()
        if (hay.indexOf("claude") !== -1 || hay.indexOf("codex") !== -1 || hay.indexOf("gemini") !== -1 || hay.indexOf("t3 code") !== -1) {
            return "ai"
        }
        if (hay.indexOf("daily recall") !== -1 || hay.indexOf("task") !== -1) {
            return "recall"
        }
        if (urgency === NotificationUrgency.Low) return "low"
        return "normal"
    }

    function playChime(kind) {
        if (!soundEnabled || paused || kind === "low") return
        const sound = kind === "critical"
            ? "/usr/share/sounds/freedesktop/stereo/dialog-warning.oga"
            : (kind === "recall"
                ? "/usr/share/sounds/freedesktop/stereo/complete.oga"
                : "/usr/share/sounds/freedesktop/stereo/message-new-instant.oga")
        const vol = kind === "critical" ? "28000" : "20000"
        chimeProc.command = ["paplay", "--volume=" + vol, sound]
        chimeProc.running = false
        chimeProc.running = true
    }

    Process { id: chimeProc }
    Process { id: jumpProc }

    function jumpToAgent(agentId) {
        if (!agentId || agentId.length === 0) return
        jumpProc.command = ["python3", Quickshell.env("HOME") + "/.config/quickshell/agent-radar.py", "focus", agentId]
        jumpProc.running = false
        jumpProc.running = true
    }

    function pushLocal(appName, summary, body, kind, timeoutMs, agentId) {
        if (paused) return
        const id = -Math.floor(Date.now() % 10000000)
        insertOrUpdateCard({
            nid: id,
            appName: appName || "",
            summary: summary || "",
            body: body || "",
            kind: kind || "normal",
            iconSource: "",
            timeoutMs: timeoutMs || 6000,
            dismissing: false,
            hasActions: false,
            agentId: agentId || "",
            timestamp: Qt.formatTime(new Date(), "HH:mm")
        })
        playChime(kind || "normal")
    }

    function insertOrUpdateCard(entry) {
        if (entry.nid > 0) {
            for (let i = 0; i < activeModel.count; i++) {
                if (activeModel.get(i).nid === entry.nid) {
                    activeModel.set(i, entry)
                    return
                }
            }
        }
        while (activeModel.count >= 5) {
            const oldest = activeModel.get(activeModel.count - 1)
            removeById(oldest.nid, false)
        }
        activeModel.insert(0, entry)
    }

    function requestDismiss(nid) {
        for (let i = 0; i < activeModel.count; i++) {
            if (activeModel.get(i).nid === nid) {
                activeModel.setProperty(i, "dismissing", true)
                return
            }
        }
    }

    function removeById(nid, notifyDaemon) {
        for (let i = 0; i < activeModel.count; i++) {
            if (activeModel.get(i).nid === nid) {
                activeModel.remove(i)
                break
            }
        }
        const obj = liveObjects[nid]
        if (obj) {
            delete liveObjects[nid]
            if (notifyDaemon) {
                try { obj.dismiss() } catch (e) {}
            }
        }
    }

    function dismissAll() {
        for (let i = activeModel.count - 1; i >= 0; i--) {
            activeModel.setProperty(i, "dismissing", true)
        }
    }

    function setPaused(state) {
        const next = !!state
        paused = next
        syncPauseFile(paused)
        if (paused) {
            while (activeModel.count > 0) {
                removeById(activeModel.get(0).nid, false)
            }
        } else if (queuedEntries.length > 0) {
            const pending = queuedEntries.slice()
            queuedEntries = []
            let chimed = false
            for (let i = 0; i < pending.length; i++) {
                const entry = pending[i]
                insertOrUpdateCard(entry)
                if (!chimed && entry.kind !== "low") {
                    playChime(entry.kind)
                    chimed = true
                }
            }
        }
    }

    NotificationServer {
        id: server
        keepOnReload: true
        bodySupported: true
        bodyMarkupSupported: true
        actionsSupported: true
        imageSupported: true
        persistenceSupported: false
        extraHints: ["value", "x-dunst-stack-tag", "synchronous"]

        onNotification: function(n) {
            if (!n) return

            const hints = n.hints || {}
            if (hints["value"] !== undefined && hints["value"] !== null) {
                const v = Number(hints["value"])
                if (!isNaN(v)) {
                    notifScope.hudTriggered(n.summary || n.appName || "", v, n.appIcon || n.image || "")
                    try { n.dismiss() } catch (e) {}
                    return
                }
            }

            n.tracked = true
            notifScope.liveObjects[n.id] = n

            const priv = notifScope.privacyRuleFor(n.appName)
            const isShot = notifScope.isScreenshotNotif(n.appName, n.summary, n.body)
            const kind = notifScope.detectKind(n.appName, n.summary, n.body, n.urgency)

            let summaryText = priv ? (n.appName || "Notification") : (n.summary || n.appName || "Notification")
            let bodyText = priv ? priv.body : (n.body || "")
            let iconSrc = ""
            if (!priv) {
                if (n.image && n.image.length > 0) {
                    iconSrc = n.image.startsWith("/") ? ("file://" + n.image) : n.image
                } else if (n.appIcon && n.appIcon.length > 0) {
                    iconSrc = n.appIcon.startsWith("/") ? ("file://" + n.appIcon) : ("image://icon/" + n.appIcon)
                }
            }

            // Honor exact caller timeout; force screenshots to 1000ms max
            let ms = 5500
            if (isShot) {
                ms = 1000
            } else if (n.expireTimeout > 0) {
                ms = Math.max(700, Math.min(30000, Math.round(n.expireTimeout * 1000)))
            } else if (kind === "low") {
                ms = 2800
            } else if (kind === "critical") {
                ms = 22000
            } else if (kind === "ai") {
                ms = 7500
            }

            const hasActs = n.actions && n.actions.length > 0 && !priv

            n.closed.connect(function() {
                notifScope.requestDismiss(n.id)
            })

            const entry = {
                nid: n.id,
                appName: n.appName || "",
                summary: summaryText,
                body: bodyText,
                kind: kind,
                iconSource: iconSrc,
                timeoutMs: ms,
                dismissing: false,
                hasActions: hasActs,
                agentId: "",
                timestamp: Qt.formatTime(new Date(), "HH:mm")
            }

            // Queue while paused (e.g., privacy safe mode) instead of dropping
            if (notifScope.paused) {
                if (!isShot) {
                    const q = notifScope.queuedEntries.slice()
                    q.push(entry)
                    while (q.length > 10) q.shift()
                    notifScope.queuedEntries = q
                }
                return
            }

            notifScope.insertOrUpdateCard(entry)
            notifScope.playChime(kind)
        }
    }

    PanelWindow {
        id: notifWindow

        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "qs-notif"
        WlrLayershell.exclusionMode: ExclusionMode.Ignore
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

        anchors {
            top: true
            right: true
        }
        margins {
            top: 48
            right: 16
        }

        implicitWidth: 368
        implicitHeight: Math.min(680, Math.max(1, stackCol.implicitHeight + 8))
        color: "transparent"
        visible: activeModel.count > 0

        mask: Region {
            item: stackCol
        }

        Column {
            id: stackCol
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            width: 360
            spacing: 8

            Repeater {
                model: activeModel

                delegate: Item {
                    id: cardWrap
                    width: 360
                    height: cardBox.implicitHeight

                    property int cardNid: model.nid
                    property string cardKind: model.kind
                    property string cardAgentId: model.agentId || ""
                    property int cardTimeout: model.timeoutMs
                    property bool isDismissing: model.dismissing
                    property bool hovered: hoverArea.containsMouse
                    property real progress: 1.0
                    property bool entered: false

                    readonly property color accent: cardKind === "critical" ? "#f5b951"
                        : (cardKind === "ai" ? "#34d399"
                        : (cardKind === "recall" ? "#f5b951"
                        : (cardKind === "low" ? "#64748b" : "#38bdf8")))

                    Component.onCompleted: enterTimer.start()

                    Timer {
                        id: enterTimer
                        interval: 16
                        onTriggered: cardWrap.entered = true
                    }

                    NumberAnimation {
                        target: cardWrap
                        property: "progress"
                        from: 1.0
                        to: 0.0
                        duration: cardWrap.cardTimeout
                        running: cardWrap.entered && !cardWrap.isDismissing
                        paused: cardWrap.hovered
                        onFinished: {
                            if (!cardWrap.isDismissing) notifScope.requestDismiss(cardWrap.cardNid)
                        }
                    }

                    onIsDismissingChanged: {
                        if (isDismissing) exitCleanup.start()
                    }

                    Timer {
                        id: exitCleanup
                        interval: 170
                        onTriggered: notifScope.removeById(cardWrap.cardNid, true)
                    }

                    x: (!entered || isDismissing) ? 28 : 0
                    opacity: (!entered || isDismissing) ? 0.0 : 1.0

                    Behavior on x {
                        NumberAnimation {
                            duration: cardWrap.isDismissing ? 150 : 240
                            easing.type: cardWrap.isDismissing ? Easing.InCubic : Easing.OutCubic
                        }
                    }
                    Behavior on opacity { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }

                    Rectangle {
                        id: cardBox
                        width: parent.width
                        implicitHeight: Math.max(cardWrap.cardKind === "low" ? 50 : 66, contentRow.implicitHeight + 24)
                        radius: 12
                        clip: true

                        color: cardWrap.hovered ? "#e4181d29" : "#dc11141c"
                        border.width: 1
                        border.color: cardWrap.hovered
                            ? Theme.withAlpha(cardWrap.accent, 0.50)
                            : (cardWrap.cardKind === "critical" || cardWrap.cardKind === "recall"
                                ? Theme.withAlpha("#f5b951", 0.34)
                                : Theme.withAlpha("#ffffff", 0.12))

                        Behavior on color { ColorAnimation { duration: 120 } }
                        Behavior on border.color { ColorAnimation { duration: 140 } }

                        // Subtle prismatic 1px top highlight tinted by semantic accent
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
                                GradientStop { position: 0.5; color: Theme.withAlpha(cardWrap.accent, 0.50) }
                                GradientStop { position: 1.0; color: "transparent" }
                            }
                        }

                        // Quiet 1px bottom countdown hairline
                        Rectangle {
                            anchors.bottom: parent.bottom
                            anchors.left: parent.left
                            height: 1
                            width: parent.width * cardWrap.progress
                            opacity: cardWrap.hovered ? 0.55 : 0.30
                            color: cardWrap.accent
                        }

                        RowLayout {
                            id: contentRow
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            anchors.leftMargin: 14
                            anchors.rightMargin: 14
                            spacing: 11

                            Image {
                                id: appImg
                                Layout.alignment: Qt.AlignTop
                                Layout.topMargin: 2
                                width: 26
                                height: 26
                                source: model.iconSource
                                fillMode: Image.PreserveAspectFit
                                smooth: true
                                visible: model.iconSource.length > 0 && status === Image.Ready
                            }

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 3

                                // Meta row: refined status dot + app label + timestamp / jump cue
                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 6

                                    Rectangle {
                                        width: 6
                                        height: 6
                                        radius: 3
                                        color: cardWrap.accent
                                    }

                                    Text {
                                        Layout.fillWidth: true
                                        text: (model.appName && model.appName.length > 0) ? model.appName : "Notification"
                                        font.family: Theme.fontSans
                                        font.pixelSize: 11
                                        font.weight: Font.Medium
                                        color: "#aeb8cc"
                                        elide: Text.ElideRight
                                    }

                                    Rectangle {
                                        visible: cardWrap.cardAgentId.length > 0 && cardWrap.hovered
                                        radius: 4
                                        color: Theme.withAlpha(cardWrap.accent, 0.18)
                                        implicitHeight: 17
                                        implicitWidth: jumpLbl.implicitWidth + 10
                                        Text {
                                            id: jumpLbl
                                            anchors.centerIn: parent
                                            text: "Jump ↗"
                                            font.family: Theme.fontMono
                                            font.pixelSize: 10
                                            font.weight: Font.DemiBold
                                            color: cardWrap.accent
                                        }
                                    }

                                    Text {
                                        visible: !(cardWrap.cardAgentId.length > 0 && cardWrap.hovered)
                                        text: model.timestamp
                                        font.family: Theme.fontMono
                                        font.pixelSize: 10
                                        color: "#9aa6be"
                                    }
                                }

                                Text {
                                    Layout.fillWidth: true
                                    text: model.summary
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    font.weight: Font.DemiBold
                                    color: "#ffffff"
                                    elide: Text.ElideRight
                                    maximumLineCount: 2
                                    wrapMode: Text.WordWrap
                                }

                                Text {
                                    Layout.fillWidth: true
                                    visible: model.body.length > 0
                                    text: model.body
                                    font.family: Theme.fontSans
                                    font.pixelSize: 11
                                    color: "#c4cde0"
                                    wrapMode: Text.WordWrap
                                    maximumLineCount: 2
                                    elide: Text.ElideRight
                                    lineHeight: 1.25
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    Layout.topMargin: 4
                                    spacing: 6
                                    visible: model.hasActions

                                    Repeater {
                                        model: {
                                            const obj = notifScope.liveObjects[cardWrap.cardNid]
                                            return (obj && obj.actions) ? obj.actions : []
                                        }

                                        delegate: Rectangle {
                                            required property var modelData
                                            height: 24
                                            width: actLbl.implicitWidth + 16
                                            radius: 6
                                            color: actM.containsMouse ? "#252934" : "#181b22"
                                            border.width: 1
                                            border.color: Theme.withAlpha(Theme.textPrimary, 0.10)

                                            Text {
                                                id: actLbl
                                                anchors.centerIn: parent
                                                text: modelData.text || "Open"
                                                font.family: Theme.fontSans
                                                font.pixelSize: 11
                                                font.weight: Font.Medium
                                                color: "#e5e7eb"
                                            }
                                            MouseArea {
                                                id: actM
                                                anchors.fill: parent
                                                hoverEnabled: true
                                                cursorShape: Qt.PointingHandCursor
                                                onClicked: {
                                                    try { modelData.invoke() } catch (e) {}
                                                    notifScope.requestDismiss(cardWrap.cardNid)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        MouseArea {
                            id: hoverArea
                            anchors.fill: parent
                            z: -1
                            hoverEnabled: true
                            cursorShape: cardWrap.cardAgentId.length > 0 ? Qt.PointingHandCursor : Qt.ArrowCursor
                            acceptedButtons: Qt.LeftButton | Qt.RightButton
                            onClicked: function(ev) {
                                if (ev.button === Qt.RightButton) {
                                    notifScope.dismissAll()
                                } else {
                                    if (cardWrap.cardAgentId.length > 0) {
                                        notifScope.jumpToAgent(cardWrap.cardAgentId)
                                    }
                                    notifScope.requestDismiss(cardWrap.cardNid)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
