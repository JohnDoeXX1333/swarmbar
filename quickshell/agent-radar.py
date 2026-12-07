#!/usr/bin/env python3
"""
Agent Radar — unified multi-agent tracker, click-to-jump router & ADHD nudge engine
for Hyprland + Waybar + Quickshell.
Tracks: T3 Code, Claude Code, OMP, Agy/Agy2, Codex, Pi, OpenCode, Herdr across all workspaces.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "agent-radar"
HOOKS_DIR = RUNTIME_DIR / "hooks"
STATE_FILE = RUNTIME_DIR / "state.json"
T3_DB = Path.home() / ".t3/userdata/statev2.sqlite"
T3_ENV_ID_FILE = Path.home() / ".t3/userdata/environment-id"

RENUDGE_INTERVAL_SEC = 300   # 5 minutes
MAX_RENUDGES = 3
DONE_RECENT_WINDOW_SEC = 4 * 3600
HOOK_STALE_SEC = 6 * 3600

TERMINAL_CLASSES = (
    "ghostty",
    "kitty",
    "alacritty",
    "foot",
    "wezterm",
    "konsole",
    "herdr",
)


def has_spinner(title: str) -> bool:
    if not title:
        return False
    first = title.lstrip()[:2]
    for ch in first:
        cp = ord(ch)
        if 0x2800 <= cp <= 0x28FF or ch in ("◐", "◓", "◑", "◒", "⏳"):
            return True
    return False


def clean_title(title: str, fallback: str = "") -> str:
    t = (title or "").strip()
    while t and (
        t[0] in ("✳", "π", ">", "·", "•", " ", "⏳")
        or (0x2800 <= ord(t[0]) <= 0x28FF)
    ):
        t = t[1:].lstrip()
    return t or fallback or "Untitled"


def parse_iso(ts: str | None) -> float:
    if not ts:
        return 0.0
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def fmt_age(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    m = s // 60
    if m < 60:
        return f"{m}m"
    h = m // 60
    rem_m = m % 60
    if h < 24:
        return f"{h}h {rem_m}m" if rem_m else f"{h}h"
    return f"{h // 24}d"


def get_t3_env_id() -> str:
    try:
        if T3_ENV_ID_FILE.exists():
            return T3_ENV_ID_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def signal_waybar() -> None:
    try:
        subprocess.run(
            ["pkill", "-RTMIN+12", "waybar"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1,
        )
    except Exception:
        pass


def load_state() -> dict[str, Any]:
    try:
        if STATE_FILE.exists():
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"agents": {}, "last_counts": {}}


def save_state(state: dict[str, Any]) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_FILE)


# ── Single-pass /proc tree ───────────────────────────────────────────────────

def scan_proc_tree() -> tuple[dict[int, list[int]], dict[int, tuple[str, str, str]]]:
    children: dict[int, list[int]] = {}
    info: dict[int, tuple[str, str, str]] = {}
    proc = Path("/proc")
    try:
        entries = os.listdir(proc)
    except Exception:
        return children, info

    for name in entries:
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            stat_txt = (proc / name / "stat").read_text(errors="ignore")
            rparen = stat_txt.rfind(")")
            if rparen == -1:
                continue
            comm = stat_txt[stat_txt.find("(") + 1 : rparen]
            rest = stat_txt[rparen + 2 :].split()
            ppid = int(rest[1])
            children.setdefault(ppid, []).append(pid)
            cmd_raw = (proc / name / "cmdline").read_bytes()
            cmd = cmd_raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
            try:
                cwd = os.readlink(f"/proc/{pid}/cwd")
            except Exception:
                cwd = ""
            info[pid] = (comm, cmd, cwd)
        except Exception:
            continue
    return children, info


def get_descendants(
    root_pid: int,
    children: dict[int, list[int]],
    info: dict[int, tuple[str, str, str]],
    max_depth: int = 5,
) -> list[tuple[int, str, str, str]]:
    out: list[tuple[int, str, str, str]] = []
    stack = [(root_pid, 0)]
    seen = {root_pid}
    while stack:
        p, d = stack.pop()
        if d >= max_depth:
            continue
        for c in children.get(p, ()):
            if c in seen:
                continue
            seen.add(c)
            if c in info:
                comm, cmd, cwd = info[c]
                out.append((c, comm, cmd, cwd))
            stack.append((c, d + 1))
    return out


# ── Hook store ───────────────────────────────────────────────────────────────

def load_hooks(now: float) -> list[dict[str, Any]]:
    if not HOOKS_DIR.exists():
        return []
    out: list[dict[str, Any]] = []
    for p in HOOKS_DIR.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            ts = float(d.get("ts", 0))
            if now - ts > HOOK_STALE_SEC:
                p.unlink(missing_ok=True)
                continue
            out.append(d)
        except Exception:
            continue
    out.sort(key=lambda x: float(x.get("ts", 0)), reverse=True)
    return out


def match_hook(
    hooks: list[dict[str, Any]],
    kind: str,
    pids: set[int],
    cwd: str,
) -> dict[str, Any] | None:
    # Match strictly by PID ancestry first; avoid broad $HOME cwd collisions!
    for h in hooks:
        if h.get("kind") and h["kind"] != kind:
            continue
        h_pids = set(h.get("ancestors", []))
        if h.get("pid"):
            h_pids.add(int(h["pid"]))
        if h_pids and (h_pids & pids):
            return h
    home = str(Path.home())
    if cwd and cwd != home:
        for h in hooks:
            if h.get("kind") and h["kind"] != kind:
                continue
            if h.get("cwd") == cwd:
                return h
    return None


# ── Hyprland helpers ─────────────────────────────────────────────────────────

def get_hypr_clients() -> tuple[list[dict[str, Any]], str, str]:
    try:
        clients = json.loads(
            subprocess.check_output(["hyprctl", "clients", "-j"], text=True, timeout=1.5)
        )
    except Exception:
        clients = []
    active_addr = ""
    active_title = ""
    try:
        aw = json.loads(
            subprocess.check_output(["hyprctl", "activewindow", "-j"], text=True, timeout=1.0)
        )
        active_addr = aw.get("address", "") or ""
        active_title = aw.get("title", "") or ""
    except Exception:
        pass
    return clients, active_addr, active_title


def detect_agent_in_window(
    title: str,
    descendants: list[tuple[int, str, str, str]],
) -> tuple[str, int, str] | None:
    for pid, comm, cmd, cwd in descendants:
        c_low = comm.lower()
        cmd_low = cmd.lower()
        if c_low == "claude" or "/bin/claude" in cmd_low:
            return ("claude", pid, cwd)
        if c_low == "omp" or cmd_low == "omp" or cmd_low.startswith("omp ") or "/bin/omp" in cmd_low:
            return ("omp", pid, cwd)
        if c_low == "codex" or "/bin/codex" in cmd_low:
            return ("codex", pid, cwd)
        if c_low == "opencode" or "/bin/opencode" in cmd_low:
            return ("opencode", pid, cwd)
        if c_low in ("agy", "agy2") or "--hostname agy" in cmd_low or "/bin/agy" in cmd_low:
            return ("agy", pid, cwd)
        if c_low == "pi" or cmd_low.startswith("pi "):
            return ("pi", pid, cwd)
        if c_low == "gemini" or "/bin/gemini" in cmd_low:
            return ("gemini", pid, cwd)

    t = (title or "").strip()
    if t.startswith("✳") or "Claude Code" in t:
        return ("claude", 0, "")
    if t.startswith("π ") or t.startswith("π>"):
        return ("omp", 0, "")
    if t.lower() in ("agy", "agy2"):
        return ("agy", 0, "")
    return None


# ── Collectors ───────────────────────────────────────────────────────────────

def collect_terminal_agents(
    clients: list[dict[str, Any]],
    children: dict[int, list[int]],
    info: dict[int, tuple[str, str, str]],
    hooks: list[dict[str, Any]],
    now: float,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    agents: list[dict[str, Any]] = []
    t3_window: dict[str, Any] = {}
    herdr_window: dict[str, Any] = {}
    home = str(Path.home())

    for c in clients:
        cls = (c.get("class") or "").lower()
        addr = c.get("address") or ""
        ws = c.get("workspace", {}).get("id", 0)
        title = c.get("title") or ""
        win_pid = int(c.get("pid") or 0)

        if "t3code" in cls or "t3-code" in cls:
            t3_window = {"address": addr, "workspace": ws, "title": title}
            continue
        if "herdr" in cls:
            herdr_window = {"address": addr, "workspace": ws, "title": title}

        if not any(tc in cls for tc in TERMINAL_CLASSES):
            continue

        desc = get_descendants(win_pid, children, info)
        det = detect_agent_in_window(title, desc)
        if not det:
            continue

        kind, agent_pid, cwd = det
        pid_set = {win_pid} | {d[0] for d in desc}
        if agent_pid:
            pid_set.add(agent_pid)

        hook = match_hook(hooks, kind, pid_set, cwd)
        spinning = has_spinner(title)

        status = "idle"
        detail = ""
        updated_at = now

        if hook:
            h_status = hook.get("status", "")
            h_ts = float(hook.get("ts", 0))
            h_msg = hook.get("message", "")
            age = now - h_ts
            if h_status == "waiting" and age < 1800:
                status = "waiting"
                detail = h_msg or "Needs approval"
                updated_at = h_ts
            elif h_status == "working" and age < 1800:
                if kind == "claude" and title.lstrip().startswith("✳") and age > 8:
                    status = "done"
                    updated_at = h_ts
                else:
                    status = "working"
                    detail = h_msg
                    updated_at = h_ts
            elif h_status == "done" and age < DONE_RECENT_WINDOW_SEC:
                status = "done"
                detail = ""
                updated_at = h_ts

        if spinning:
            status = "working"
            if not detail:
                detail = "Working"

        proj = Path(cwd).name if cwd and cwd != home else ""
        subtitle = detail if (status in ("waiting", "error") and detail) else proj
        agents.append(
            {
                "id": f"win:{addr}",
                "source": "terminal",
                "kind": kind,
                "title": clean_title(title, proj or kind.upper()),
                "project": proj,
                "status": status,
                "detail": subtitle,
                "workspace": ws,
                "address": addr,
                "threadId": "",
                "updatedAt": updated_at,
            }
        )

    return agents, {"t3": t3_window, "herdr": herdr_window}


def collect_t3_agents(t3_win: dict[str, Any], now: float) -> list[dict[str, Any]]:
    if not T3_DB.exists():
        return []
    agents: list[dict[str, Any]] = []
    try:
        conn = sqlite3.connect(f"file:{T3_DB}?mode=ro", uri=True, timeout=0.8)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT
              t.thread_id,
              COALESCE(p.title, '') AS project,
              t.title,
              t.default_provider,
              t.updated_at,
              (SELECT r.status FROM orchestration_v2_projection_runs r
               WHERE r.thread_id = t.thread_id
               ORDER BY (r.completed_at IS NULL) DESC, r.ordinal DESC, r.run_id DESC LIMIT 1) AS run_status,
              (SELECT r.requested_at FROM orchestration_v2_projection_runs r
               WHERE r.thread_id = t.thread_id
               ORDER BY (r.completed_at IS NULL) DESC, r.ordinal DESC, r.run_id DESC LIMIT 1) AS run_created,
              (SELECT r.completed_at FROM orchestration_v2_projection_runs r
               WHERE r.thread_id = t.thread_id
               ORDER BY (r.completed_at IS NULL) DESC, r.ordinal DESC, r.run_id DESC LIMIT 1) AS run_completed,
              (SELECT COUNT(*) FROM orchestration_v2_projection_runtime_requests req
               WHERE req.thread_id = t.thread_id AND req.status = 'pending') AS pending_reqs,
              (SELECT COUNT(*) FROM orchestration_v2_projection_threads c
               WHERE json_extract(c.payload_json, '$.lineage.parentThreadId') = t.thread_id
                 AND c.deleted_at IS NULL AND c.archived_at IS NULL
                 AND EXISTS (
                   SELECT 1 FROM orchestration_v2_projection_runs cr
                   WHERE cr.thread_id = c.thread_id
                     AND cr.status IN ('queued', 'preparing', 'starting', 'running', 'waiting')
                 )) AS active_children,
              json_extract(t.payload_json, '$.settledAt') AS settled_at
            FROM orchestration_v2_projection_threads t
            LEFT JOIN projection_projects p ON p.project_id = t.project_id
            WHERE t.deleted_at IS NULL
              AND t.archived_at IS NULL
              AND (json_extract(t.payload_json, '$.lineage.relationshipToParent') IS NULL
                   OR json_extract(t.payload_json, '$.lineage.relationshipToParent') != 'subagent')
            ORDER BY t.updated_at DESC
            LIMIT 25
            """
        ).fetchall()
        conn.close()
    except Exception:
        return []

    done_count = 0
    for r in rows:
        run_status = (r["run_status"] or "").lower()
        pending_reqs = int(r["pending_reqs"] or 0)
        active_children = int(r["active_children"] or 0)
        updated_ts = parse_iso(r["updated_at"])
        completed_ts = parse_iso(r["run_completed"]) or updated_ts
        created_ts = parse_iso(r["run_created"]) or updated_ts
        settled = bool(r["settled_at"])

        proj = r["project"] if r["project"] and r["project"] != "No project" else ""
        status = ""
        detail = proj
        ref_ts = updated_ts

        if pending_reqs > 0 or run_status == "waiting":
            status = "waiting"
            detail = f"{pending_reqs} pending approval" if pending_reqs else "Needs input"
            ref_ts = updated_ts
        elif run_status in ("running", "starting", "preparing", "queued"):
            status = "working"
            if active_children > 0:
                sub_lbl = f"waiting on {active_children} subagent{'s' if active_children != 1 else ''}"
                detail = f"{proj} · {sub_lbl}" if proj else sub_lbl
            else:
                detail = proj or r["default_provider"] or ""
            ref_ts = created_ts
        elif active_children > 0:
            # Parent turn ended while waiting on live delegated children — still active, NOT ready for review!
            status = "working"
            sub_lbl = f"waiting on {active_children} subagent{'s' if active_children != 1 else ''}"
            detail = f"{proj} · {sub_lbl}" if proj else sub_lbl
            ref_ts = completed_ts or updated_ts
        elif run_status in ("error", "failed") and (now - updated_ts) < 6 * 3600:
            status = "error"
            detail = proj or "Run failed"
            ref_ts = updated_ts
        elif run_status == "completed" and not settled and (now - completed_ts) < DONE_RECENT_WINDOW_SEC:
            if done_count >= 5:
                continue
            done_count += 1
            status = "done"
            detail = proj
            ref_ts = completed_ts
        else:
            continue

        agents.append(
            {
                "id": f"t3:{r['thread_id']}",
                "source": "t3",
                "kind": "t3",
                "title": (r["title"] or "Untitled thread").strip(),
                "project": proj,
                "status": status,
                "detail": detail,
                "workspace": t3_win.get("workspace", 0),
                "address": t3_win.get("address", ""),
                "threadId": r["thread_id"],
                "updatedAt": ref_ts,
            }
        )
    return agents


def collect_herdr_agents(herdr_win: dict[str, Any], now: float) -> list[dict[str, Any]]:
    try:
        out = subprocess.check_output(
            ["hd-talk", "list"], text=True, stderr=subprocess.DEVNULL, timeout=1.2
        )
    except Exception:
        return []

    agents: list[dict[str, Any]] = []
    for line in out.splitlines()[1:]:
        parts = line.split(None, 3)
        if len(parts) < 3:
            continue
        if parts[0] in ("*", "self"):
            parts = line.split(None, 4)[1:]
            if len(parts) < 3:
                continue
        pane, kind, raw_status = parts[0], parts[1].lower(), parts[2].lower()
        title = parts[3].strip() if len(parts) > 3 else pane

        if raw_status == "blocked":
            status = "waiting"
            detail = f"Herdr · {pane} blocked"
        elif raw_status == "working":
            status = "working"
            detail = f"Herdr · {pane}"
        elif raw_status == "error":
            status = "error"
            detail = f"Herdr · {pane} error"
        else:
            status = "idle"
            detail = f"Herdr · {pane}"

        agents.append(
            {
                "id": f"herdr:{pane}",
                "source": "herdr",
                "kind": kind if kind in ("claude", "omp", "codex", "pi", "agy") else "herdr",
                "title": clean_title(title, pane),
                "project": pane,
                "status": status,
                "detail": detail,
                "workspace": herdr_win.get("workspace", 0),
                "address": herdr_win.get("address", ""),
                "threadId": "",
                "updatedAt": now,
            }
        )
    return agents


# ── State machine + ADHD nudge engine ────────────────────────────────────────

STATUS_ORDER = {"waiting": 0, "error": 1, "working": 2, "done": 3, "idle": 4}


def build_snapshot(emit_nudges: bool = True) -> dict[str, Any]:
    fixture_path = os.environ.get("SWARMBAR_FIXTURE", "").strip()
    if fixture_path:
        try:
            d = json.loads(Path(fixture_path).read_text(encoding="utf-8"))
            d.setdefault("nudges", [])
            d.setdefault("ts", time.time())
            return d
        except Exception:
            pass
    now = time.time()
    clients, active_addr, active_title = get_hypr_clients()
    children, info = scan_proc_tree()
    hooks = load_hooks(now)

    term_agents, special_wins = collect_terminal_agents(clients, children, info, hooks, now)
    t3_agents = collect_t3_agents(special_wins["t3"], now)
    herdr_agents = collect_herdr_agents(special_wins["herdr"], now)

    raw_agents = term_agents + t3_agents + herdr_agents

    state = load_state()
    prev_map: dict[str, Any] = state.get("agents", {})
    new_map: dict[str, Any] = {}
    nudges: list[dict[str, Any]] = []

    for a in raw_agents:
        aid = a["id"]
        st = a["status"]
        prev = prev_map.get(aid, {})
        prev_st = prev.get("status", "")
        status_since = float(prev.get("status_since", 0) or 0)
        last_nudged = float(prev.get("last_nudged", 0) or 0)
        renudge_count = int(prev.get("renudge_count", 0) or 0)
        acked_status = prev.get("acked_status", "")
        acked_at = float(prev.get("acked_at", 0) or 0)
        live_alert = bool(prev.get("live_alert", False))

        if a["source"] in ("terminal", "herdr") and prev_st == "working" and st == "idle":
            st = "done"
            a["status"] = "done"

        if (
            a["source"] in ("terminal", "herdr")
            and prev_st == "done"
            and st == "idle"
            and acked_status != "done"
            and (now - status_since) < 7200
        ):
            st = "done"
            a["status"] = "done"

        if st != prev_st or not status_since:
            if not prev_st and a.get("updatedAt"):
                status_since = float(a["updatedAt"])
            else:
                status_since = now
            last_nudged = 0.0
            renudge_count = 0
            # Only arm ADHD re-nudges for fresh transitions we actually witnessed
            # (or waiting agents), NEVER for hours-old pre-existing completed threads!
            live_alert = bool(prev_st and st in ("waiting", "done")) or (st == "waiting")
            if st != acked_status:
                acked_status = ""
                acked_at = 0.0

        # Auto-acknowledge if user is already focused on that terminal window OR viewing that exact T3 thread
        t3_viewing = (
            a["source"] == "t3"
            and active_addr
            and a.get("address") == active_addr
            and a.get("title")
            and a["title"].lower() in active_title.lower()
        )
        term_viewing = (
            a["source"] == "terminal"
            and active_addr
            and a.get("address") == active_addr
        )
        if (
            (term_viewing or t3_viewing)
            and st in ("done", "waiting")
            and (now - status_since) > 3.0
        ):
            acked_status = st
            acked_at = now

        is_acked = acked_status == st and acked_at >= status_since
        display_status = "idle" if (st == "done" and is_acked) else st
        a["status"] = display_status
        a["rawStatus"] = st
        a["acked"] = is_acked
        a["since"] = status_since
        a["age"] = fmt_age(now - status_since)

        if emit_nudges and prev_st:
            ws_tag = f"WS {a['workspace']}" if a.get("workspace") else a["source"].upper()
            kind_label = "T3 Code" if a["kind"] == "t3" else a["kind"].capitalize()
            if st == "waiting" and prev_st != "waiting":
                nudges.append(
                    {
                        "appName": kind_label,
                        "summary": a["title"][:60],
                        "body": f"{a['detail'] or 'Needs input'} · {ws_tag}",
                        "kind": "critical",
                        "timeoutMs": 9500,
                        "agentId": aid,
                    }
                )
                last_nudged = now
            elif st == "error" and prev_st != "error":
                nudges.append(
                    {
                        "appName": kind_label,
                        "summary": a["title"][:60],
                        "body": f"{a['detail'] or 'Run failed'} · {ws_tag}",
                        "kind": "critical",
                        "timeoutMs": 9500,
                        "agentId": aid,
                    }
                )
                last_nudged = now
            elif st == "done" and prev_st == "working":
                nudges.append(
                    {
                        "appName": f"{kind_label} · Done",
                        "summary": a["title"][:60],
                        "body": f"Click to jump · {ws_tag}",
                        "kind": "ai",
                        "timeoutMs": 7500,
                        "agentId": aid,
                    }
                )
                last_nudged = now
            elif (
                live_alert
                and st in ("waiting", "done")
                and not is_acked
                and renudge_count < (MAX_RENUDGES if st == "waiting" else 1)
                and (now - status_since) >= RENUDGE_INTERVAL_SEC
                and (now - last_nudged) >= RENUDGE_INTERVAL_SEC
            ):
                verb = "Waiting for input" if st == "waiting" else "Ready to review"
                nudges.append(
                    {
                        "appName": f"{kind_label} · {fmt_age(now - status_since)}",
                        "summary": a["title"][:60],
                        "body": f"{verb} · {ws_tag}",
                        "kind": "recall",
                        "timeoutMs": 8500,
                        "agentId": aid,
                    }
                )
                last_nudged = now
                renudge_count += 1

        new_map[aid] = {
            "status": st,
            "status_since": status_since,
            "last_nudged": last_nudged,
            "renudge_count": renudge_count,
            "acked_status": acked_status,
            "acked_at": acked_at,
            "live_alert": live_alert,
        }

    raw_agents.sort(
        key=lambda x: (STATUS_ORDER.get(x["status"], 9), -float(x.get("since", 0)))
    )

    counts = {"waiting": 0, "error": 0, "done": 0, "working": 0, "idle": 0, "total": len(raw_agents)}
    for a in raw_agents:
        s = a["status"]
        if s in counts:
            counts[s] += 1

    if emit_nudges:
        prev_counts = state.get("last_counts", {})
        state["agents"] = new_map
        state["last_counts"] = counts
        save_state(state)
        if prev_counts != counts:
            signal_waybar()

    return {
        "counts": counts,
        "agents": raw_agents,
        "nudges": nudges,
        "ts": now,
    }


# ── CLI commands ─────────────────────────────────────────────────────────────

def cmd_waybar() -> None:
    snap = build_snapshot(emit_nudges=False)
    c = snap["counts"]
    agents = snap["agents"]

    urgent = c["waiting"] + c["error"]
    working = c["working"]
    done = c["done"]

    parts: list[str] = []
    if urgent > 0:
        parts.append(f"{urgent}!")
    if working > 0:
        parts.append(f"{working}")
    if done > 0:
        parts.append(f"󰄬{done}")

    if urgent > 0:
        text = f"󰚩 {' · '.join(parts)}"
        cls = "waiting"
    elif done > 0 and working > 0:
        text = f"󰚩 {' · '.join(parts)}"
        cls = "working-done"
    elif done > 0:
        text = f"󰚩 {' · '.join(parts)}"
        cls = "done"
    elif working > 0:
        text = f"󰚩 {' · '.join(parts)}"
        cls = "working"
    else:
        text = "󰚩"
        cls = "idle"

    lines = [f"{working} running · {urgent} needs you · {done} ready"]
    shown = [a for a in agents if a["status"] != "idle"][:6]
    if shown:
        lines.append("")
        badge = {"waiting": "!", "error": "×", "done": "✓", "working": "●"}
        for a in shown:
            ws = f"WS{a['workspace']}" if a.get("workspace") else a["source"]
            lines.append(f"{badge.get(a['status'], '·')} {a['title'][:38]}  ({ws} · {a['age']})")

    print(json.dumps({"text": text, "tooltip": "\n".join(lines), "class": cls}, ensure_ascii=False))


def cmd_focus(agent_id: str) -> None:
    snap = build_snapshot(emit_nudges=False)
    target = next((a for a in snap["agents"] if a["id"] == agent_id), None)

    state = load_state()
    entry = state.get("agents", {}).get(agent_id)
    if entry:
        entry["acked_status"] = entry.get("status", "")
        entry["acked_at"] = time.time()
        save_state(state)
        signal_waybar()

    if not target:
        return

    # 1. Switch workspace & focus exact Hyprland window (supports both Hyprland Lua & classic syntax)
    addr = target.get("address") or ""
    ws = int(target.get("workspace") or 0)
    if addr:
        r = subprocess.run(
            ["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "address:{addr}" }})'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if r.returncode != 0 or "error" in (r.stdout + r.stderr).lower():
            subprocess.run(
                ["hyprctl", "dispatch", "focuswindow", f"address:{addr}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    elif ws > 0:
        r = subprocess.run(
            ["hyprctl", "dispatch", f"hl.dsp.focus({{ workspace = {ws} }})"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if r.returncode != 0 or "error" in (r.stdout + r.stderr).lower():
            subprocess.run(
                ["hyprctl", "dispatch", "workspace", str(ws)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    # 2. For T3 Code threads, deep-link directly into that exact thread!
    if target.get("source") == "t3" and target.get("threadId"):
        env_id = get_t3_env_id()
        if env_id:
            url = f"t3code://threads/{env_id}/{target['threadId']}"
            clean_env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"}
            try:
                subprocess.Popen(
                    ["/opt/t3code-bin/t3code", url],
                    env=clean_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except Exception:
                pass


def cmd_ack(agent_id: str) -> None:
    state = load_state()
    entry = state.get("agents", {}).get(agent_id)
    if entry:
        entry["acked_status"] = entry.get("status", "")
        entry["acked_at"] = time.time()
        save_state(state)
        signal_waybar()


def cmd_ack_all() -> None:
    state = load_state()
    now = time.time()
    for entry in state.get("agents", {}).values():
        if entry.get("status") in ("waiting", "done", "error"):
            entry["acked_status"] = entry["status"]
            entry["acked_at"] = now
    save_state(state)
    signal_waybar()


def cmd_hook(event: str) -> None:
    """Fast, non-blocking hook handler for Claude Code / OMP / custom agents."""
    raw = ""
    try:
        if not sys.stdin.isatty():
            raw = sys.stdin.read()
    except Exception:
        pass
    payload: dict[str, Any] = {}
    if raw.strip():
        try:
            payload = json.loads(raw)
        except Exception:
            pass

    session_id = str(payload.get("session_id") or payload.get("sessionId") or os.getppid())
    cwd = str(payload.get("cwd") or os.getcwd())
    ev = event.lower()

    status = "working"
    message = ""
    if ev in ("userpromptsubmit", "pretooluse", "working", "start"):
        status = "working"
        tool = payload.get("tool_name") or ""
        message = f"Running {tool}" if tool else "Working"
    elif ev in ("notification", "waiting", "permission"):
        ntype = (payload.get("notification_type") or "").lower()
        msg = (payload.get("message") or "").strip()
        # Claude fires idle_prompt after 60s of sitting idle at the prompt — NOT urgent!
        if ntype == "idle_prompt" or "waiting for your input" in msg.lower():
            status = "idle"
            message = ""
        else:
            status = "waiting"
            message = msg or ("Permission needed" if "perm" in ntype else "Needs your input")
    elif ev in ("stop", "done", "finished"):
        status = "done"
        message = ""

    ancestors: list[int] = []
    cur = os.getpid()
    for _ in range(8):
        try:
            st = Path(f"/proc/{cur}/stat").read_text(errors="ignore")
            rp = st.rfind(")")
            ppid = int(st[rp + 2 :].split()[1])
            if ppid <= 1:
                break
            ancestors.append(ppid)
            cur = ppid
        except Exception:
            break

    HOOKS_DIR.mkdir(parents=True, exist_ok=True)
    safe_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in session_id)[:64]
    rec = {
        "session_id": session_id,
        "kind": payload.get("kind", "claude"),
        "status": status,
        "message": message[:120],
        "cwd": cwd,
        "pid": os.getppid(),
        "ancestors": ancestors,
        "ts": time.time(),
    }
    f = HOOKS_DIR / f"{safe_id}.json"
    f.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    signal_waybar()


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "snapshot"
    if cmd == "snapshot":
        print(json.dumps(build_snapshot(emit_nudges=True), ensure_ascii=False))
    elif cmd == "waybar":
        cmd_waybar()
    elif cmd == "focus" and len(sys.argv) > 2:
        cmd_focus(sys.argv[2])
    elif cmd == "ack" and len(sys.argv) > 2:
        cmd_ack(sys.argv[2])
    elif cmd == "ack-all":
        cmd_ack_all()
    elif cmd == "hook" and len(sys.argv) > 2:
        cmd_hook(sys.argv[2])
    else:
        print(json.dumps({"error": f"unknown command: {cmd}"}))
        sys.exit(1)


if __name__ == "__main__":
    main()
