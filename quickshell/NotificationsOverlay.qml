import QtQuick
import QtQuick.Layouts
import QtQuick.Effects
import Quickshell
import Quickshell.Wayland
import Quickshell.Io
import Quickshell.Services.Notifications

Scope {
    id: notifScope

    property bool paused: false
    property bool soundEnabled: true
    property bool hudEnabled: false

    signal hudTriggered(string summary, int value, string iconPath)
    signal terminalAgentHint()

    ListModel {
        id: activeModel
    }

    property var liveObjects: ({})
    property var queuedEntries: ([])
    property var recentAgentToasts: ([])
    property int localSeq: 0
    property var jumpQueue: ([])
    property var currentJump: null
    readonly property string helperPath: (Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")) + "/quickshell/agent-radar.py"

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
        if (/^zen($|[^a-z]|browser)/.test(a)) return { body: "New notification" }
        return null
    }

    function isScreenshotNotif(appName, summary, urgency) {
        if (urgency === NotificationUrgency.Critical) return false
        if (privacyRuleFor(appName) !== null) return false
        const a = (appName || "").trim().toLowerCase()
        const s = (summary || "").trim().toLowerCase()
        const shotApps = [
            "grim", "grimblast", "hyprshot", "satty", "slurp",
            "flameshot", "spectacle", "gnome-screenshot", "xfce4-screenshooter",
            "swappy", "ksnip", "scrot", "maim", "wayshot", "watershot"
        ]
        for (let i = 0; i < shotApps.length; i++) {
            if (a === shotApps[i] || a.indexOf(shotApps[i] + " ") === 0) return true
        }
        if (a === "screenshot" || a.indexOf("screenshot ") === 0) return true
        if (a === "" || a === "notify-send") {
            return /^screenshot(?:\s+(?:saved|copied|captured|taken|ready))?$/.test(s)
        }
        return false
    }

    function detectKind(appName, summary, body, urgency) {
        if (urgency === NotificationUrgency.Critical) return "critical"
        if (isScreenshotNotif(appName, summary, urgency)) return "low"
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
    Process {
        id: jumpProc
        onExited: function(exitCode) {
            const done = notifScope.currentJump
            notifScope.currentJump = null
            if (done && done.sticky && exitCode === 0 && done.nid !== 0) {
                notifScope.requestDismiss(done.nid)
            }
            notifScope.drainJumpQueue()
        }
    }

    function drainJumpQueue() {
        if (jumpProc.running || jumpQueue.length === 0) return
        const next = jumpQueue[0]
        jumpQueue = jumpQueue.slice(1)
        currentJump = next
        jumpProc.command = ["python3", helperPath, "focus", next.agentId]
        jumpProc.running = true
    }

    function jumpToAgent(agentId, nid, sticky) {
        if (!agentId || agentId.length === 0) return
        const q = jumpQueue.slice()
        q.push({ agentId: agentId, nid: nid || 0, sticky: !!sticky })
        jumpQueue = q
        drainJumpQueue()
    }

    // Derive the visual tone and the readable parts of a card.
    // tone: attention | error | ready (Swarmbar agents), critical | ai | recall | low | normal (everything else)
    // Blocked agents (attention, error) are sticky: no countdown, they stay until
    // the user jumps, dismisses, or the agent stops being blocked.
    function decorate(entry) {
        const kind = entry.kind || "normal"
        const body = entry.body || ""
        const app = entry.appName || ""
        let tone = kind
        let tool = ""
        let context = app.length > 0 ? app : "Notification"
        let detail = body
        let sticky = false

        if (entry.agentId && entry.agentId.length > 0) {
            const appParts = app.split(" · ")
            const toolName = appParts[0] || "Agent"
            const tl = toolName.toLowerCase()
            tool = tl.indexOf("t3") === 0 ? "t3" : tl
            const bodyParts = body.split(" · ")
            let ws = ""
            if (bodyParts.length > 1) {
                const last = bodyParts[bodyParts.length - 1]
                if (/^WS -?\d+$/.test(last) || /^[A-Z0-9]+$/.test(last)) ws = bodyParts.pop()
            }
            detail = bodyParts.join(" · ")
            const waitingBody = detail.indexOf("Waiting") === 0 || detail === "Needs input"
            if (kind === "spawned") {
                tone = "spawned"
            } else if (kind === "error") {
                tone = "error"
            } else if (kind === "critical") {
                tone = "attention"
            } else if (kind === "recall") {
                tone = waitingBody ? "attention" : "ready"
            } else {
                tone = "ready"
            }
            if (tone === "attention" && waitingBody) detail = "Waiting for your reply"
            if (tone === "ready") detail = ""
            if (tone === "spawned") {
                const proj = appParts.length > 1 ? appParts.slice(1).join(" · ") : ""
                detail = ""
                context = toolName + (proj.length > 0 ? (" · " + proj) : "")
            } else {
                const since = (kind === "recall" && appParts.length > 1) ? appParts[1] : ""
                context = toolName + (ws.length > 0 ? (" · " + ws) : "") + (since.length > 0 ? (" · " + since) : "")
            }
            sticky = (tone === "attention" || tone === "error")
        } else if (kind === "ai") {
            const al = (app + " " + (entry.summary || "")).toLowerCase()
            tool = al.indexOf("claude") !== -1 ? "claude"
                : (al.indexOf("codex") !== -1 ? "codex"
                : (al.indexOf("t3 code") !== -1 ? "t3" : "agent"))
        }

        entry.tone = tone
        entry.tool = tool
        entry.context = context
        entry.detail = detail
        entry.sticky = sticky
        entry.rev = 0
        return entry
    }

    function toneColor(tone) {
        if (tone === "attention") return Swarm.attention
        if (tone === "error" || tone === "critical") return Swarm.error
        if (tone === "ready") return Swarm.ready
        if (tone === "spawned") return Swarm.running
        if (tone === "low") return Swarm.idle
        return Swarm.textSub
    }

    function toneLabel(tone) {
        if (tone === "attention") return "Needs input"
        if (tone === "error") return "Failed"
        if (tone === "ready") return "Ready"
        if (tone === "spawned") return "Spawned"
        if (tone === "critical") return "Urgent"
        return ""
    }

    // Retire every card that belongs to an agent (it was answered, acked, or went away)
    function resolveAgent(agentId) {
        if (!agentId || agentId.length === 0) return
        for (let i = 0; i < activeModel.count; i++) {
            const row = activeModel.get(i)
            if (row.agentId === agentId && row.sticky) activeModel.setProperty(i, "dismissing", true)
        }
        if (queuedEntries.length > 0) {
            const kept = []
            for (let j = 0; j < queuedEntries.length; j++) {
                if (queuedEntries[j].agentId !== agentId) kept.push(queuedEntries[j])
            }
            if (kept.length !== queuedEntries.length) queuedEntries = kept
        }
    }

    function queueEntry(entry) {
        const q = queuedEntries.slice()
        if (entry.agentId && entry.agentId.length > 0) {
            for (let i = 0; i < q.length; i++) {
                if (q[i].agentId === entry.agentId) {
                    q[i] = entry
                    queuedEntries = q
                    return
                }
            }
        }
        q.push(entry)
        while (q.length > 10) {
            // Drop an ordinary entry first: blocked-agent and critical ones go only when nothing else is left
            let dropIdx = q.findIndex(queued => !queued.sticky && queued.kind !== "critical")
            if (dropIdx < 0) dropIdx = q.findIndex(queued => !queued.sticky)
            if (dropIdx < 0) dropIdx = 0
            const dropped = q.splice(dropIdx, 1)[0]
            if (dropped && dropped.nid > 0) {
                const obj = liveObjects[dropped.nid]
                if (obj) {
                    delete liveObjects[dropped.nid]
                    try { obj.dismiss() } catch (e) {}
                }
            }
        }
        queuedEntries = q
    }

    function normalizeMatchText(s) {
        return (s || "")
            .toLowerCase()
            .replace(/[\u2018\u2019]/g, "'")
            .replace(/[\u201c\u201d]/g, "\"")
            .replace(/\s+/g, " ")
            .trim()
    }

    function isTerminalOsApp(appName, summary) {
        const a = normalizeMatchText(appName)
        const s = normalizeMatchText(summary)
        const terms = ["ghostty", "kitty", "alacritty", "wezterm", "foot", "konsole", "herdr"]
        for (let i = 0; i < terms.length; i++) {
            const t = terms[i]
            if (a === t || s === t || a.indexOf(t + " ") === 0) return true
        }
        return false
    }

    function directAgentKind(appName) {
        const a = normalizeMatchText(appName)
        if (!a) return ""
        if (a === "t3 code" || a === "t3code" || /^t3\s*code\s+\(?(alpha|beta|nightly|dev|canary)\)?$/.test(a)) return "t3"
        if (a === "claude" || a === "claude code") return "claude"
        if (a === "codex") return "codex"
        if (a === "opencode") return "opencode"
        if (a === "omp") return "omp"
        return ""
    }

    function isDirectAgentOsApp(appName) {
        return directAgentKind(appName).length > 0
    }

    function isTerminalOrAgentOsApp(appName, summary, body) {
        if (isDirectAgentOsApp(appName)) return true
        if (isTerminalOsApp(appName, summary)) return true
        return false
    }

    function isGenericAgentTitle(norm) {
        if (!norm) return true
        const generic = [
            "claude", "claude code", "t3 code", "t3code", "codex",
            "opencode", "omp", "herdr", "ghostty", "kitty",
            "alacritty", "wezterm", "foot", "konsole", "terminal", "agent"
        ]
        for (let i = 0; i < generic.length; i++) {
            if (norm === generic[i]) return true
        }
        return false
    }

    function detectTerminalAgentKind(normBody, rawBody) {
        // Explicit agent prefix or standalone token (never match hyphenated crate/repo names like "codex-rs")
        const prefixM = normBody.match(/^(?:[\u03c0\u2733\u2726\u2800-\u28ff]|📦|🤖)?\s*(omp|claude(?:\s+code)?|codex|opencode|agy|herdr|pi)(?=\s*[:·](?:\s|$))/)
        if (prefixM) {
            const tok = prefixM[1]
            return tok.indexOf("claude") === 0 ? "claude" : tok
        }
        const tokM = normBody.match(/(?:^|[\s:·([|])(omp|claude\s+code|codex|opencode|herdr)(?=$|[\s:·)\]|,])/)
        if (tokM) {
            const tok = tokM[1]
            return tok.indexOf("claude") === 0 ? "claude" : tok
        }
        if (/^[\u03c0]/.test(rawBody)) return "omp"
        if (/^[\u2733\u2726\u2800-\u28ff]/.test(rawBody)) return "claude"
        return ""
    }

    function t3BodyMatchesTitle(osBody, title) {
        const b = normalizeMatchText(osBody)
        const t = normalizeMatchText(title)
        if (b.length < 2 || t.length < 2) return false
        if (b === t) return true
        // Handle 60-char nudge summary truncation (agent-radar.py slices title[:60])
        if (t.length >= 58 && b.indexOf(t) === 0) return true
        return false
    }

    function matchesTrackedT3Title(osSummary, osBody) {
        const titles = (typeof Swarm !== "undefined" && Swarm && Swarm.trackedT3Titles) ? Swarm.trackedT3Titles : []
        const b = normalizeMatchText(osBody)
        if (b.length < 2) return false
        for (let i = 0; i < titles.length; i++) {
            const normT = normalizeMatchText(titles[i])
            if (normT.length >= 2 && b === normT) return true
        }
        return false
    }

    function matchesTrackedTerminalSession(kind, osSummary, osBody) {
        const sessions = (typeof Swarm !== "undefined" && Swarm && Swarm.trackedTerminalSessions) ? Swarm.trackedTerminalSessions : []
        for (let i = 0; i < sessions.length; i++) {
            const sess = sessions[i]
            if (!sess || !sess.title) continue
            if (kind && sess.kind && sess.kind !== kind) continue
            if (osMatchesAgentSummary(osSummary, osBody, sess.title)) return true
        }
        return false
    }

    function matchesActiveOrRecentT3Toast(osBody) {
        for (let i = 0; i < activeModel.count; i++) {
            const row = activeModel.get(i)
            if (row.agentId && row.agentId.indexOf("t3:") === 0 && !row.dismissing) {
                if (t3BodyMatchesTitle(osBody, row.summary)) return true
            }
        }
        const nowMs = Date.now()
        pruneRecentAgentToasts(nowMs)
        for (let j = 0; j < recentAgentToasts.length; j++) {
            const rec = recentAgentToasts[j]
            if (rec.agentId && rec.agentId.indexOf("t3:") === 0) {
                if (t3BodyMatchesTitle(osBody, rec.summary)) return true
            }
        }
        return false
    }

    function isT3MirroredSummary(summary) {
        const s = normalizeMatchText(summary)
        return (
            s === "thread completed"
            || s === "turn complete"
            || s === "turn completed"
            || s === "approval needed"
            || s === "input needed"
            || s === "thread failed"
        )
    }

    // True when an OS notification comes from a CLI/desktop agent that Swarmbar already tracks.
    // Rules:
    // - Non-agent, non-terminal apps (Firefox, Slack, pacman, Thunderbird, Spotify) ALWAYS pass through.
    // - Direct agent apps only suppress lifecycle alerts when Swarmbar actually tracks that agent kind
    //   or has a matching active/recent toast (never "Update available" / "Login expired").
    // - Terminal OSC notifications suppress completion duplicates only when matching an active/recent
    //   agent toast OR an explicitly identified, currently tracked agent kind; waiting/approval prompts
    //   only suppress when an active sticky waiting card for that specific session already exists.
    function isSwarmbarOwnedOsNotif(appName, summary, body) {
        const directKind = directAgentKind(appName)
        const directAgent = directKind.length > 0
        const termApp = isTerminalOsApp(appName, summary)
        if (!directAgent && !termApp) return false

        const rawBody = (body || "").trim()
        const b = normalizeMatchText(rawBody)
        const s = normalizeMatchText(summary)
        const combined = (s + " " + b).trim()
        const isSysNotice = /\b(update available|new version|login required|login expired|please log in|sign in required|please sign in|signed out|session expired|authentication required|authentication failed|quota exceeded|rate limit|usage limit|guest request|billing issue|subscription expired)\b/.test(combined)
        if (isSysNotice) return false

        const tracked = (typeof Swarm !== "undefined" && Swarm && Swarm.trackedKinds) ? Swarm.trackedKinds : ({})
        const isNeedsInput = /\b(waiting|input|approval|permission|question|confirm|prompt)\b/.test(combined)
        const isError = /\b(failed|error|crash|crashed|disconnected)\b/.test(combined)
        const isCompletion = /\b(complete|completed|done|finished|ready|turn)\b/.test(combined)

        if (directAgent) {
            if (directKind === "t3") {
                // Only ever suppress exact lifecycle titles mirrored by Swarmbar (never usage limits,
                // guest requests, or remote linked-environment threads whose title contains a local one).
                if (!isT3MirroredSummary(summary)) return false
                if (tracked["t3"] && matchesTrackedT3Title(summary, body)) return true
                return matchesActiveOrRecentT3Toast(body)
            }
            // Non-T3 desktop/CLI apps (Claude, Codex, OpenCode, OMP): terminal collector does not detect
            // errors and only Claude has optional hooks, so never drop alerts solely on kind presence,
            // and never match against unrelated T3 Code thread toasts.
            if (isNeedsInput) return matchesActiveWaitingAgentToast(summary, body, true)
            if (isError) return matchesActiveErrorAgentToast(summary, body, true)
            if (isCompletion) return matchesActiveOrRecentAgentToast(summary, body, true)
            return false
        }

        // Terminal OS notifications (Ghostty, Kitty, etc.): require an explicit agent signature in the body
        // so normal shell command notifications (pytest/rsync) never match unrelated Swarmbar or T3 toasts.
        const matchedKind = detectTerminalAgentKind(b, rawBody)
        const bNeedsInput = /\b(waiting|input|approval|permission|question|confirm|prompt)\b/.test(b)
        const bCompletion = /\b(complete|completed|done|finished|ready|turn)\b/.test(b)
        if (bNeedsInput) {
            return matchedKind.length > 0 && matchesActiveWaitingAgentToast(summary, body, true)
        }

        if (bCompletion && matchedKind.length > 0) {
            if (matchesActiveOrRecentAgentToast(summary, body, true)) return true
            if (tracked[matchedKind] && matchesTrackedTerminalSession(matchedKind, summary, body)) return true
        }
        return false
    }

    function sanitizeOsBody(raw) {
        let s = String(raw || "").replace(/[\uE000\uE001]/g, "")
        // Protect only exact parameterless b/i/u/br tags before escaping
        s = s.replace(/<(\/?)(b|i|u)>/gi, "\uE000$1$2\uE001")
        s = s.replace(/<br\s*\/?>/gi, "\uE000br/\uE001")
        // Escape bare '&' (preserving already-valid HTML entities like &amp; and &#39;) and all '<' / '>'
        s = s
            .replace(/&(?!#(?:\d+|x[0-9a-fA-F]+);|[a-zA-Z]{2,8};)/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
        return s.replace(/\uE000/g, "<").replace(/\uE001/g, ">")
    }

    function osMatchesAgentSummary(osSummary, osBody, agentSummary) {
        const needle = normalizeMatchText(agentSummary)
        if (needle.length < 6 || isGenericAgentTitle(needle)) return false
        const hay = normalizeMatchText((osSummary || "") + " " + (osBody || ""))
        if (hay.indexOf(needle) !== -1) return true
        // Handle 60-char truncation on Swarmbar summaries vs full OS bodies
        if (needle.length >= 24 && hay.indexOf(needle.slice(0, 24)) !== -1) return true
        return false
    }

    function matchesActiveWaitingAgentToast(osSummary, osBody, excludeT3) {
        for (let i = 0; i < activeModel.count; i++) {
            const row = activeModel.get(i)
            if (row.agentId && row.agentId.length > 0 && row.sticky && row.tone === "attention" && !row.dismissing) {
                if (excludeT3 && String(row.agentId).indexOf("t3:") === 0) continue
                if (osMatchesAgentSummary(osSummary, osBody, row.summary)) return true
            }
        }
        return false
    }

    function matchesActiveErrorAgentToast(osSummary, osBody, excludeT3) {
        for (let i = 0; i < activeModel.count; i++) {
            const row = activeModel.get(i)
            if (row.agentId && row.agentId.length > 0 && row.sticky && row.tone === "error" && !row.dismissing) {
                if (excludeT3 && String(row.agentId).indexOf("t3:") === 0) continue
                if (osMatchesAgentSummary(osSummary, osBody, row.summary)) return true
            }
        }
        return false
    }

    function pruneRecentAgentToasts(nowMs) {
        const kept = []
        for (let i = 0; i < recentAgentToasts.length; i++) {
            if (nowMs - recentAgentToasts[i].ts < 25000) kept.push(recentAgentToasts[i])
        }
        recentAgentToasts = kept
    }

    function recordAgentToast(summary, agentId) {
        const norm = normalizeMatchText(summary)
        if (norm.length < 6) return
        const nowMs = Date.now()
        pruneRecentAgentToasts(nowMs)
        const next = recentAgentToasts.slice()
        next.push({ summary: summary || "", norm: norm, agentId: agentId || "", ts: nowMs })
        if (next.length > 24) next.shift()
        recentAgentToasts = next
    }

    function matchesActiveOrRecentAgentToast(osSummary, osBody, excludeT3) {
        for (let i = 0; i < activeModel.count; i++) {
            const row = activeModel.get(i)
            if (row.agentId && row.agentId.length > 0 && !row.dismissing) {
                if (excludeT3 && String(row.agentId).indexOf("t3:") === 0) continue
                if (osMatchesAgentSummary(osSummary, osBody, row.summary)) return true
            }
        }
        const nowMs = Date.now()
        pruneRecentAgentToasts(nowMs)
        for (let j = 0; j < recentAgentToasts.length; j++) {
            const rec = recentAgentToasts[j]
            if (excludeT3 && rec.agentId && String(rec.agentId).indexOf("t3:") === 0) continue
            if (osMatchesAgentSummary(osSummary, osBody, rec.summary)) return true
        }
        return false
    }

    function osRowMatchesRetireTarget(appName, summary, body, agentSummary, isT3Toast) {
        const directKind = directAgentKind(appName)
        if (isT3Toast) {
            return directKind === "t3" && isT3MirroredSummary(summary) && t3BodyMatchesTitle(body, agentSummary)
        }
        if (directKind === "t3") return false
        if (directKind.length > 0) {
            return osMatchesAgentSummary(summary, body, agentSummary)
        }
        if (isTerminalOsApp(appName, summary)) {
            const rawBody = (body || "").trim()
            if (detectTerminalAgentKind(normalizeMatchText(rawBody), rawBody).length === 0) return false
            return osMatchesAgentSummary(summary, body, agentSummary)
        }
        return false
    }

    function retireMatchingOsDuplicates(agentSummary, agentId) {
        const isT3Toast = !!agentId && String(agentId).indexOf("t3:") === 0
        let replaced = false
        for (let i = activeModel.count - 1; i >= 0; i--) {
            const row = activeModel.get(i)
            if (row.agentId && row.agentId.length > 0) continue
            if (!osRowMatchesRetireTarget(row.appName, row.summary, row.body, agentSummary, isT3Toast)) continue
            removeById(row.nid, true)
            replaced = true
        }
        if (queuedEntries.length > 0) {
            const snapshot = queuedEntries.slice()
            const kept = []
            const toDismiss = []
            for (let j = 0; j < snapshot.length; j++) {
                const q = snapshot[j]
                const isDup = (!q.agentId || q.agentId.length === 0)
                    && osRowMatchesRetireTarget(q.appName, q.summary, q.body, agentSummary, isT3Toast)
                if (isDup) {
                    if (q.nid > 0 && liveObjects[q.nid]) {
                        toDismiss.push(liveObjects[q.nid])
                        delete liveObjects[q.nid]
                    }
                    replaced = true
                } else {
                    kept.push(q)
                }
            }
            if (kept.length !== snapshot.length) queuedEntries = kept
            // Dismiss after updating queuedEntries so synchronous n.closed -> requestDismiss cannot mutate mid-loop
            for (let d = 0; d < toDismiss.length; d++) {
                try { toDismiss[d].dismiss() } catch (e) {}
            }
        }
        return replaced
    }

    function pushLocal(appName, summary, body, kind, timeoutMs, agentId) {
        if (kind === "resolve") {
            resolveAgent(agentId)
            return
        }
        localSeq += 1
        const entry = decorate({
            nid: -localSeq,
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
        let replacedOs = false
        if (entry.agentId && entry.agentId.length > 0) {
            recordAgentToast(entry.summary, entry.agentId)
            replacedOs = retireMatchingOsDuplicates(entry.summary, entry.agentId)
        }
        if (paused) {
            if ((entry.sticky && entry.agentId) || entry.kind === "critical" || entry.kind === "error" || entry.kind === "ai") {
                queueEntry(entry)
            }
            return
        }
        const changed = insertOrUpdateCard(entry)
        if (changed && !replacedOs) playChime(kind || "normal")
    }

    // Returns false when the entry only refreshed an identical card (no new chime)
    function insertOrUpdateCard(entry) {
        // This card supersedes the agent's older queued one, which a later dismissal would otherwise bring back
        if (entry.agentId && entry.agentId.length > 0 && queuedEntries.length > 0) {
            const kept = queuedEntries.filter(queued => queued.agentId !== entry.agentId)
            if (kept.length !== queuedEntries.length) queuedEntries = kept
        }
        if (entry.nid > 0) {
            for (let i = 0; i < activeModel.count; i++) {
                const cur = activeModel.get(i)
                if (cur.nid === entry.nid) {
                    entry.rev = (cur.rev || 0) + 1
                    activeModel.set(i, entry)
                    return true
                }
            }
        }
        // One card per agent: a re-nudge refreshes the existing card in place
        if (entry.agentId && entry.agentId.length > 0) {
            for (let i = 0; i < activeModel.count; i++) {
                const cur = activeModel.get(i)
                if (cur.agentId !== entry.agentId || cur.dismissing) continue
                const same = cur.tone === entry.tone && cur.summary === entry.summary && cur.detail === entry.detail
                const keys = ["appName", "summary", "body", "kind", "timeoutMs", "timestamp", "tone", "tool", "context", "detail", "sticky"]
                for (let k = 0; k < keys.length; k++) {
                    if (cur[keys[k]] !== entry[keys[k]]) activeModel.setProperty(i, keys[k], entry[keys[k]])
                }
                activeModel.setProperty(i, "rev", cur.rev + 1)
                return !same
            }
        }
        // Stack cap: evict dismissing or transient cards first; never permanently drop active sticky blocked-agent cards
        while (activeModel.count >= 5) {
            let victim = -1
            // 1. Prefer removing any card already animating out (never re-queue a resolved/dismissing card)
            for (let i = activeModel.count - 1; i >= 0; i--) {
                if (activeModel.get(i).dismissing) { victim = i; break }
            }
            if (victim >= 0) {
                removeById(activeModel.get(victim).nid, true, true)
                continue
            }
            // 2. Next prefer evicting the oldest non-sticky transient card, never a critical alert
            for (let i = activeModel.count - 1; i >= 0; i--) {
                const row = activeModel.get(i)
                if (!row.sticky && row.kind !== "critical") { victim = i; break }
            }
            if (victim < 0) {
                // Only blocked-agent and critical cards are left: queue an ordinary newcomer. A blocked or
                // critical one takes the oldest blocked card's slot, which returns when a slot frees up.
                if (!entry.sticky && entry.kind !== "critical") {
                    queueEntry(entry)
                    return false
                }
                for (let i = activeModel.count - 1; i >= 0; i--) {
                    if (activeModel.get(i).sticky) { victim = i; break }
                }
                if (victim < 0) {
                    removeById(activeModel.get(activeModel.count - 1).nid, true, true)
                    continue
                }
                const vrow = activeModel.get(victim)
                queueEntry({
                    nid: vrow.nid,
                    appName: vrow.appName,
                    summary: vrow.summary,
                    body: vrow.body,
                    kind: vrow.kind,
                    iconSource: vrow.iconSource,
                    timeoutMs: vrow.timeoutMs,
                    dismissing: false,
                    hasActions: vrow.hasActions,
                    agentId: vrow.agentId,
                    timestamp: vrow.timestamp,
                    tone: vrow.tone,
                    tool: vrow.tool,
                    context: vrow.context,
                    detail: vrow.detail,
                    sticky: true,
                    rev: 0
                })
                activeModel.remove(victim)
                break
            }
            removeById(activeModel.get(victim).nid, true, true)
        }
        activeModel.insert(0, entry)
        return true
    }

    function drainQueue(allowChime) {
        if (paused || queuedEntries.length === 0) return
        const slots = 5 - activeModel.count
        if (slots <= 0) return
        // Critical alerts go to the end, which is revealed first
        const q = queuedEntries.filter(queued => queued.kind !== "critical")
            .concat(queuedEntries.filter(queued => queued.kind === "critical"))
        const take = Math.min(slots, q.length)
        // Reveal the newest queued items first while keeping older overflow queued until cards close
        const batch = q.splice(q.length - take, take)
        queuedEntries = q
        let chimed = false
        for (let i = 0; i < batch.length; i++) {
            const entry = batch[i]
            insertOrUpdateCard(entry)
            if (allowChime && !chimed && entry.kind !== "low") {
                playChime(entry.kind)
                chimed = true
            }
        }
    }

    function requestDismiss(nid) {
        if (queuedEntries.length > 0) {
            const kept = []
            for (let q = 0; q < queuedEntries.length; q++) {
                if (queuedEntries[q].nid !== nid) kept.push(queuedEntries[q])
            }
            if (kept.length !== queuedEntries.length) {
                queuedEntries = kept
                if (liveObjects[nid]) delete liveObjects[nid]
            }
        }
        for (let i = 0; i < activeModel.count; i++) {
            if (activeModel.get(i).nid === nid) {
                activeModel.setProperty(i, "dismissing", true)
                return
            }
        }
    }

    function removeById(nid, notifyDaemon, skipDrain) {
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
        if (!skipDrain && !paused && queuedEntries.length > 0 && activeModel.count < 5) {
            drainQueue(false)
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
            // Preserve blocked-agent and critical cards across DND so they return when unpaused
            for (let i = activeModel.count - 1; i >= 0; i--) {
                const cur = activeModel.get(i)
                if (((cur.sticky && cur.agentId) || cur.kind === "critical") && !cur.dismissing) {
                    queueEntry({
                        nid: cur.nid,
                        appName: cur.appName,
                        summary: cur.summary,
                        body: cur.body,
                        kind: cur.kind,
                        iconSource: cur.iconSource,
                        timeoutMs: cur.timeoutMs,
                        dismissing: false,
                        hasActions: cur.hasActions,
                        agentId: cur.agentId,
                        timestamp: cur.timestamp,
                        tone: cur.tone,
                        tool: cur.tool,
                        context: cur.context,
                        detail: cur.detail,
                        sticky: cur.sticky,
                        rev: 0
                    })
                    // Take the card down without closing its notification, which would drop the queued copy too
                    activeModel.remove(i)
                }
            }
            while (activeModel.count > 0) {
                removeById(activeModel.get(0).nid, true, true)
            }
        } else if (queuedEntries.length > 0) {
            drainQueue(true)
        }
    }

    function buildOsEntry(n) {
        const priv = privacyRuleFor(n.appName)
        const isShot = isScreenshotNotif(n.appName, n.summary, n.urgency)
        const kind = detectKind(n.appName, n.summary, n.body, n.urgency)
        const summaryText = priv ? (n.appName || "Notification") : (n.summary || n.appName || "Notification")
        const bodyText = priv ? priv.body : (n.body || "")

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
            // expireTimeout arrives in ms on this Quickshell build (a -t 1000
            // card stayed 30s when multiplied); accept seconds too just in case.
            const raw = n.expireTimeout > 100 ? n.expireTimeout : n.expireTimeout * 1000
            ms = Math.max(700, Math.min(30000, Math.round(raw)))
        } else if (kind === "low") {
            ms = 2800
        } else if (kind === "critical") {
            ms = 22000
        } else if (kind === "ai") {
            ms = 7500
        }

        const hasActs = n.actions && n.actions.length > 0 && !priv
        const entry = decorate({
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
        })
        return { priv: priv, isShot: isShot, kind: kind, summaryText: summaryText, bodyText: bodyText, entry: entry }
    }

    function handleOsUpdate(n) {
        if (!n || !liveObjects[n.id]) return
        const built = buildOsEntry(n)
        if (!built.priv && isSwarmbarOwnedOsNotif(n.appName, built.summaryText, built.bodyText)) {
            requestDismiss(n.id)
            removeById(n.id, false)
            try { n.dismiss() } catch (e) {}
            terminalAgentHint()
            return
        }
        // Update visible card in place (and bump rev to reset countdown timer)
        for (let i = 0; i < activeModel.count; i++) {
            const cur = activeModel.get(i)
            if (cur.nid !== n.id) continue
            const keys = ["appName", "summary", "body", "kind", "iconSource", "timeoutMs", "hasActions", "timestamp", "tone", "tool", "context", "detail", "sticky"]
            let changed = false
            for (let k = 0; k < keys.length; k++) {
                if (cur[keys[k]] !== built.entry[keys[k]]) {
                    activeModel.setProperty(i, keys[k], built.entry[keys[k]])
                    changed = true
                }
            }
            if (changed) {
                activeModel.setProperty(i, "dismissing", false)
                activeModel.setProperty(i, "rev", (cur.rev || 0) + 1)
            }
            return
        }
        // Or update queued entry in place while paused/overflowed
        if (queuedEntries.length > 0) {
            const q = queuedEntries.slice()
            for (let j = 0; j < q.length; j++) {
                if (q[j].nid === n.id) {
                    q[j] = built.entry
                    queuedEntries = q
                    return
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
            if (notifScope.hudEnabled && hints["value"] !== undefined && hints["value"] !== null) {
                const v = Number(hints["value"])
                if (!isNaN(v)) {
                    notifScope.hudTriggered(n.summary || n.appName || "", v, n.appIcon || n.image || "")
                    try { n.dismiss() } catch (e) {}
                    return
                }
            }

            n.tracked = true
            notifScope.liveObjects[n.id] = n

            const built = notifScope.buildOsEntry(n)

            // Suppress raw OS notifications from agents Swarmbar tracks (e.g. Ghostty OMP/Claude/Codex OSC
            // pings or T3 Code desktop alerts) so only Swarmbar's click-to-jump notification appears.
            if (!built.priv && notifScope.isSwarmbarOwnedOsNotif(n.appName, built.summaryText, built.bodyText)) {
                delete notifScope.liveObjects[n.id]
                try { n.dismiss() } catch (e) {}
                notifScope.terminalAgentHint()
                return
            }
            if (!built.priv && notifScope.isTerminalOrAgentOsApp(n.appName, built.summaryText, built.bodyText)) {
                notifScope.terminalAgentHint()
            }

            n.closed.connect(function() {
                notifScope.requestDismiss(n.id)
            })
            if (n.summaryChanged) n.summaryChanged.connect(function() { notifScope.handleOsUpdate(n) })
            if (n.bodyChanged) n.bodyChanged.connect(function() { notifScope.handleOsUpdate(n) })
            if (n.urgencyChanged) n.urgencyChanged.connect(function() { notifScope.handleOsUpdate(n) })

            // Queue while paused (e.g., privacy safe mode) instead of dropping
            if (notifScope.paused) {
                if (!built.isShot) {
                    notifScope.queueEntry(built.entry)
                }
                return
            }

            notifScope.insertOrUpdateCard(built.entry)
            notifScope.playChime(built.kind)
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
        // The window is padded so card shadows have room; the cards themselves
        // still sit 48px below the top edge and 16px from the right edge.
        margins {
            top: 40
            right: 0
        }

        implicitWidth: 360 + 16 + 30
        implicitHeight: Math.min(720, Math.max(1, stackCol.implicitHeight + 8 + 34))
        color: "transparent"
        visible: activeModel.count > 0

        mask: Region {
            item: stackCol
        }

        Column {
            id: stackCol
            anchors.right: parent.right
            anchors.rightMargin: 16
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 34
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
                    property string tone: model.tone
                    property string cardAgentId: model.agentId || ""
                    property int cardTimeout: model.timeoutMs
                    property int cardRev: model.rev
                    property bool sticky: model.sticky
                    property bool isDismissing: model.dismissing
                    property bool hovered: hoverArea.containsMouse || closeM.containsMouse
                    property real progress: 1.0
                    property bool entered: false

                    readonly property bool isAgent: cardAgentId.length > 0
                    readonly property bool loud: tone === "attention" || tone === "error" || tone === "critical"
                    readonly property bool compact: tone === "low"
                    readonly property color hue: notifScope.toneColor(tone)
                    readonly property string toneText: notifScope.toneLabel(tone)
                    readonly property color fill: loud
                        ? Swarm.mix(Swarm.base, hue, hovered ? 0.15 : 0.10)
                        : (hovered ? Swarm.raised : Swarm.base)

                    Component.onCompleted: enterTimer.start()

                    Timer {
                        id: enterTimer
                        interval: 16
                        onTriggered: cardWrap.entered = true
                    }

                    NumberAnimation {
                        id: countdown
                        target: cardWrap
                        property: "progress"
                        from: 1.0
                        to: 0.0
                        duration: cardWrap.cardTimeout
                        running: cardWrap.entered && !cardWrap.isDismissing && !cardWrap.sticky
                        paused: running && cardWrap.hovered
                        onFinished: {
                            if (!cardWrap.isDismissing && !cardWrap.sticky) notifScope.requestDismiss(cardWrap.cardNid)
                        }
                    }

                    // A re-nudge for the same agent refreshes this card and its countdown
                    onCardRevChanged: {
                        if (!sticky && entered && !isDismissing) countdown.restart()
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

                    RectangularShadow {
                        anchors.fill: cardBox
                        radius: cardBox.radius
                        blur: 24
                        spread: -3
                        offset.y: 8
                        color: Swarm.shadowSoft
                    }

                    Rectangle {
                        id: cardBox
                        width: parent.width
                        implicitHeight: Math.max(cardWrap.compact ? 48 : 62, contentRow.implicitHeight + 24)
                        radius: 12
                        color: cardWrap.fill

                        Behavior on color { ColorAnimation { duration: 120 } }

                        // Countdown hairline for transient cards; sticky cards have none
                        Item {
                            visible: !cardWrap.sticky
                            anchors.bottom: parent.bottom
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.leftMargin: 12
                            anchors.rightMargin: 12
                            anchors.bottomMargin: 1
                            height: 2
                            Rectangle {
                                height: parent.height
                                width: parent.width * cardWrap.progress
                                radius: 1
                                opacity: cardWrap.hovered ? 0.75 : 0.45
                                color: cardWrap.hue
                            }
                        }

                        RowLayout {
                            id: contentRow
                            anchors.left: parent.left
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            anchors.leftMargin: 12
                            anchors.rightMargin: 12
                            spacing: 11

                            // Leading mark: harness tile for agents, app icon, or a tone glyph
                            Item {
                                visible: !cardWrap.compact
                                Layout.alignment: Qt.AlignTop
                                Layout.topMargin: 1
                                implicitWidth: 30
                                implicitHeight: 30

                                Image {
                                    id: appImg
                                    anchors.fill: parent
                                    anchors.margins: 1
                                    source: model.iconSource
                                    fillMode: Image.PreserveAspectFit
                                    smooth: true
                                    visible: model.tool.length === 0 && model.iconSource.length > 0 && status === Image.Ready
                                }

                                Rectangle {
                                    visible: !appImg.visible
                                    anchors.fill: parent
                                    radius: 8
                                    color: cardWrap.loud ? Swarm.mix(cardWrap.fill, cardWrap.hue, 0.16) : Swarm.raised
                                    border.width: 1
                                    border.color: cardWrap.loud ? Swarm.alpha(cardWrap.hue, 0.32) : Swarm.alpha(Swarm.text, 0.07)
                                    SwarmGlyph {
                                        anchors.centerIn: parent
                                        name: model.tool.length > 0
                                            ? Swarm.toolGlyph(model.tool)
                                            : (cardWrap.tone === "critical" ? "alert" : (cardWrap.tone === "recall" ? "note" : "bell"))
                                        size: 16
                                        stroke: 1.5
                                        color: cardWrap.loud ? Swarm.mix(cardWrap.hue, Swarm.text, 0.35) : Swarm.text
                                    }
                                }

                                // Status badge, same language as the drawer rows
                                Rectangle {
                                    visible: cardWrap.isAgent
                                    x: parent.width - 7
                                    y: parent.height - 7
                                    width: 11; height: 11; radius: 6
                                    color: cardWrap.fill
                                    Rectangle {
                                        anchors.centerIn: parent
                                        width: 7; height: 7; radius: 4
                                        color: cardWrap.hue
                                        SequentialAnimation on opacity {
                                            // Skip 165Hz infinite dot pulse on the 2-CU hybrid iGPU (forces continuous layer blur repaints).
                                            running: cardWrap.sticky && cardWrap.entered && Quickshell.env("LIBVA_DRIVER_NAME") !== "radeonsi"
                                            loops: Animation.Infinite
                                            NumberAnimation { from: 1.0; to: 0.35; duration: 700; easing.type: Easing.InOutSine }
                                            NumberAnimation { from: 0.35; to: 1.0; duration: 700; easing.type: Easing.InOutSine }
                                        }
                                    }
                                }
                            }

                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 2

                                // Meta row: tone word, source, time, dismiss
                                RowLayout {
                                    Layout.fillWidth: true
                                    Layout.preferredHeight: 18
                                    spacing: 6

                                    Rectangle {
                                        visible: cardWrap.compact
                                        implicitWidth: 6; implicitHeight: 6; radius: 3
                                        color: cardWrap.hue
                                    }

                                    Text {
                                        visible: cardWrap.toneText.length > 0
                                        text: cardWrap.toneText
                                        font.family: Theme.fontSans
                                        font.pixelSize: 11
                                        font.weight: Font.DemiBold
                                        color: cardWrap.hue
                                    }

                                    Text {
                                        Layout.fillWidth: true
                                        text: model.context
                                        textFormat: Text.PlainText
                                        font.family: Theme.fontSans
                                        font.pixelSize: 11
                                        font.weight: cardWrap.toneText.length > 0 ? Font.Normal : Font.Medium
                                        color: Swarm.textDim
                                        elide: Text.ElideRight
                                    }

                                    Row {
                                        visible: cardWrap.isAgent && !cardWrap.sticky && cardWrap.hovered
                                        spacing: 3
                                        Text {
                                            anchors.verticalCenter: parent.verticalCenter
                                            text: "Jump"
                                            font.family: Theme.fontSans
                                            font.pixelSize: 11
                                            font.weight: Font.DemiBold
                                            color: cardWrap.hue
                                        }
                                        SwarmGlyph {
                                            anchors.verticalCenter: parent.verticalCenter
                                            name: "jump"
                                            size: 11
                                            stroke: 1.5
                                            color: cardWrap.hue
                                        }
                                    }

                                    Text {
                                        visible: !(cardWrap.isAgent && !cardWrap.sticky && cardWrap.hovered)
                                        text: model.timestamp
                                        font.family: Theme.fontMono
                                        font.pixelSize: 10
                                        color: Swarm.textDim
                                    }

                                    // Dismiss without jumping (agent cards only; other cards dismiss on click)
                                    Rectangle {
                                        visible: cardWrap.isAgent && (cardWrap.sticky || cardWrap.hovered)
                                        implicitWidth: 18
                                        implicitHeight: 18
                                        radius: 5
                                        color: closeM.containsMouse ? Swarm.alpha(Swarm.text, 0.12) : "transparent"
                                        SwarmGlyph {
                                            anchors.centerIn: parent
                                            name: "close"
                                            size: 11
                                            stroke: 1.4
                                            color: closeM.containsMouse ? Swarm.text : Swarm.textDim
                                        }
                                        MouseArea {
                                            id: closeM
                                            anchors.fill: parent
                                            anchors.margins: -3
                                            hoverEnabled: true
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: notifScope.requestDismiss(cardWrap.cardNid)
                                        }
                                    }
                                }

                                Text {
                                    Layout.fillWidth: true
                                    text: model.summary
                                    textFormat: Text.PlainText
                                    font.family: Theme.fontSans
                                    font.pixelSize: 13
                                    font.weight: Font.DemiBold
                                    color: Swarm.text
                                    elide: Text.ElideRight
                                    maximumLineCount: 2
                                    wrapMode: Text.WordWrap
                                }

                                // Blocked agents: what they are asking, plus the jump affordance
                                RowLayout {
                                    visible: cardWrap.sticky
                                    Layout.fillWidth: true
                                    Layout.topMargin: 5
                                    spacing: 8

                                    Text {
                                        Layout.fillWidth: true
                                        text: model.detail
                                        textFormat: Text.PlainText
                                        font.family: Theme.fontMono
                                        font.pixelSize: 11
                                        font.weight: Font.Medium
                                        color: Swarm.mix(cardWrap.hue, Swarm.text, 0.15)
                                        wrapMode: Text.WrapAnywhere
                                        maximumLineCount: 2
                                        elide: Text.ElideRight
                                    }

                                    Rectangle {
                                        Layout.alignment: Qt.AlignBottom
                                        implicitHeight: 22
                                        implicitWidth: jumpRow.implicitWidth + 16
                                        radius: 6
                                        color: cardWrap.hovered ? Qt.lighter(cardWrap.hue, 1.14) : cardWrap.hue
                                        Row {
                                            id: jumpRow
                                            anchors.centerIn: parent
                                            spacing: 4
                                            Text {
                                                anchors.verticalCenter: parent.verticalCenter
                                                text: "Jump"
                                                font.family: Theme.fontSans
                                                font.pixelSize: 11
                                                font.weight: Font.DemiBold
                                                color: Swarm.attentionInk
                                            }
                                            SwarmGlyph {
                                                anchors.verticalCenter: parent.verticalCenter
                                                name: "jump"
                                                size: 11
                                                stroke: 1.6
                                                color: Swarm.attentionInk
                                            }
                                        }
                                    }
                                }

                                Text {
                                    Layout.fillWidth: true
                                    visible: !cardWrap.sticky && model.detail.length > 0
                                    text: cardWrap.isAgent ? model.detail : notifScope.sanitizeOsBody(model.detail)
                                    textFormat: cardWrap.isAgent ? Text.PlainText : Text.StyledText
                                    font.family: Theme.fontSans
                                    font.pixelSize: 12
                                    color: Swarm.textSub
                                    wrapMode: Text.WordWrap
                                    maximumLineCount: 2
                                    elide: Text.ElideRight
                                    lineHeight: 1.2
                                }

                                Flow {
                                    Layout.fillWidth: true
                                    Layout.topMargin: 5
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
                                            width: actLbl.implicitWidth + 18
                                            radius: 6
                                            color: actM.containsMouse ? Swarm.raisedHi : Swarm.raised
                                            border.width: 1
                                            border.color: Swarm.line

                                            Text {
                                                id: actLbl
                                                anchors.centerIn: parent
                                                text: modelData.text || "Open"
                                                textFormat: Text.PlainText
                                                font.family: Theme.fontSans
                                                font.pixelSize: 11
                                                font.weight: Font.Medium
                                                color: Swarm.text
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
                            cursorShape: cardWrap.isAgent ? Qt.PointingHandCursor : Qt.ArrowCursor
                            acceptedButtons: Qt.LeftButton | Qt.RightButton
                            onClicked: function(ev) {
                                if (ev.button === Qt.RightButton) {
                                    notifScope.dismissAll()
                                } else {
                                    if (cardWrap.isAgent) {
                                        notifScope.jumpToAgent(cardWrap.cardAgentId, cardWrap.cardNid, cardWrap.sticky)
                                        if (!cardWrap.sticky) notifScope.requestDismiss(cardWrap.cardNid)
                                    } else {
                                        notifScope.requestDismiss(cardWrap.cardNid)
                                    }
                                }
                            }
                        }

                        // Border drawn last so the hairline stays crisp over the fill
                        Rectangle {
                            anchors.fill: parent
                            radius: cardBox.radius
                            color: "transparent"
                            border.width: 1
                            border.color: cardWrap.loud
                                ? Swarm.alpha(cardWrap.hue, cardWrap.hovered ? 0.85 : 0.55)
                                : (cardWrap.hovered ? Swarm.raisedHi : Swarm.line)
                            Behavior on border.color { ColorAnimation { duration: 140 } }
                        }
                    }
                }
            }
        }
    }
}
