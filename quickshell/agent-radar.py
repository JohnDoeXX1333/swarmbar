#!/usr/bin/env python3
"""
Swarmbar (agent-radar): unified multi-agent tracker, click-to-jump router, and ADHD nudge engine
for Hyprland + Waybar + Quickshell.
Tracks: T3 Code, Claude Code, OMP, Agy/Agy2, Codex, Pi, OpenCode, Herdr across all workspaces.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Iterator

RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "agent-radar"
HOOKS_DIR = RUNTIME_DIR / "hooks"
STATE_FILE = RUNTIME_DIR / "state.json"
LOCK_FILE = RUNTIME_DIR / "state.lock"
PERSIST_DIR = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "swarmbar"
ACKED_FILE = PERSIST_DIR / "acked.json"
SPAWN_STATE_FILE = PERSIST_DIR / "spawn.json"

T3_HOME = Path(os.environ.get("T3CODE_HOME", str(Path.home() / ".t3")))
T3_DB = T3_HOME / "userdata/statev2.sqlite"
T3_ENV_ID_FILE = T3_HOME / "userdata/environment-id"
T3_SETTINGS_FILE = T3_HOME / "userdata/settings.json"
T3_MANIFEST_FILE = T3_HOME / "userdata/model-manifest.json"
T3_RUNTIME_FILE = T3_HOME / "userdata/server-runtime.json"

RENUDGE_INTERVAL_SEC = 300       # 5 minutes
MAX_RENUDGES = 3                 # for blocked/waiting agents (done caps at 1)
SHOWN_FINISH_LOOKBACK_SEC = 10.0  # a window row listed a finish from a hook this much before the poll that showed it
SIBLING_FINISH_SLACK_SEC = 8.0  # a finish this much before a sibling's prompt, Esc or failure shares its poll
DONE_RECENT_WINDOW_SEC = 45 * 60 # 45 minutes; stale completions older than this stay idle
COLD_START_DONE_WINDOW_SEC = 15 * 60  # on cold start, do not resurrect >15m-old completed threads
HOOK_STALE_SEC = 6 * 3600
ACK_RETENTION_SEC = 24 * 3600

TERMINAL_CLASSES = (
    "ghostty",
    "kitty",
    "alacritty",
    "foot",
    "wezterm",
    "konsole",
    "herdr",
)


CODEX_ACTION_REQUIRED_RE = re.compile(r"^\[\s*[!.]\s*\]\s*Action Required\b", re.IGNORECASE)
CODEX_ACTION_STRIP_RE = re.compile(r"^\[\s*[!.]\s*\]\s*Action Required\s*(?:[|·:\-]\s*)?", re.IGNORECASE)


def has_spinner(title: str) -> bool:
    if not title:
        return False
    # Strip known leading CLI badges (e.g. OMP "π <braille> title", Claude "✳ title")
    t = title.lstrip()
    while t and t[0] in ("π", "✳", "✦", ">", "·", "•", " "):
        t = t[1:].lstrip()
    for ch in t[:4]:
        cp = ord(ch)
        if 0x2800 <= cp <= 0x28FF or ch in ("◐", "◓", "◑", "◒", "⏳"):
            return True
    return False


def has_waiting_title(title: str) -> bool:
    return bool(CODEX_ACTION_REQUIRED_RE.match((title or "").strip()))


def clean_title(title: str, fallback: str = "") -> str:
    t = (title or "").strip()
    t = CODEX_ACTION_STRIP_RE.sub("", t).strip()
    while t and (
        t[0] in ("✳", "✦", "π", ">", "·", "•", " ", "⏳", "◐", "◓", "◑", "◒")
        or (0x2800 <= ord(t[0]) <= 0x28FF)
    ):
        t = t[1:].lstrip()
    return t or fallback or "Untitled"


def normalize_text(s: str) -> str:
    return (
        (s or "")
        .lower()
        .replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .strip()
    )


def title_matches_window(agent_title: str, active_title: str, agent_project: str = "") -> bool:
    """Match a T3 thread title against a possibly truncated Hyprland window title."""
    a = normalize_text(agent_title)
    w = normalize_text(active_title)
    if not a or not w:
        return False

    # T3 window titles look like "<project> / <thread title>" and may truncate with "..." or "…"
    win_proj = ""
    if " / " in w:
        win_proj, thread_part = w.split(" / ", 1)
        win_proj = win_proj.strip()
        thread_part = thread_part.strip()
    else:
        thread_part = w

    proj = normalize_text(agent_project)
    if proj and win_proj and win_proj != "no project":
        wp = (
            win_proj[:-3].strip()
            if win_proj.endswith("...")
            else (win_proj[:-1].strip() if win_proj.endswith("…") else win_proj)
        )
        if wp and proj != wp and not proj.startswith(wp):
            return False

    if a == thread_part:
        return True

    truncated = False
    if thread_part.endswith("..."):
        thread_part = thread_part[:-3].strip()
        truncated = True
    elif thread_part.endswith("…"):
        thread_part = thread_part[:-1].strip()
        truncated = True

    if truncated and len(thread_part) >= 10 and a.startswith(thread_part):
        return True
    return False


def parse_iso(ts: str | None) -> float:
    if not ts:
        return 0.0
    from datetime import datetime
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
        subprocess.Popen(
            ["pkill", "-RTMIN+12", "waybar"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


# Concurrency-safe state and persistent ack store

class _StateLock:
    def __enter__(self) -> None:
        import fcntl
        RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        self._lf = open(LOCK_FILE, "a+", encoding="utf-8")
        fcntl.flock(self._lf.fileno(), fcntl.LOCK_EX)

    def __exit__(self, *args: Any) -> None:
        import fcntl
        try:
            fcntl.flock(self._lf.fileno(), fcntl.LOCK_UN)
        finally:
            self._lf.close()


def state_lock() -> _StateLock:
    return _StateLock()


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_state() -> dict[str, Any]:
    try:
        if STATE_FILE.exists():
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"agents": {}, "last_counts": {}, "boot_ts": time.time()}


def save_state(state: dict[str, Any]) -> None:
    _atomic_write_json(STATE_FILE, state)


def load_acked(now: float) -> dict[str, float]:
    """Persistent map of agent_id -> acked_at timestamp (survives reboots and list eviction)."""
    try:
        if ACKED_FILE.exists():
            raw = json.loads(ACKED_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {
                    str(k): float(v)
                    for k, v in raw.items()
                    if (now - float(v)) < ACK_RETENTION_SEC
                }
    except Exception:
        pass
    return {}


def save_acked(acked: dict[str, float], now: float) -> None:
    pruned = {k: v for k, v in acked.items() if (now - float(v)) < ACK_RETENTION_SEC}
    _atomic_write_json(ACKED_FILE, pruned)


# Single-pass /proc tree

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
            cmd_parts = [p.decode("utf-8", errors="ignore") for p in cmd_raw.split(b"\x00") if p]
            cmd = "\x00".join(cmd_parts)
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
    stop_pids: set[int] | None = None,
) -> list[tuple[int, str, str, str]]:
    out: list[tuple[int, str, str, str]] = []
    # BFS so shallowest (outermost) agent process always precedes nested child invocations (e.g. claude -p)
    queue = [(root_pid, 0)]
    seen = {root_pid}
    barriers = stop_pids or set()
    while queue:
        p, d = queue.pop(0)
        if d >= max_depth:
            continue
        for c in children.get(p, ()):
            if c in seen:
                continue
            seen.add(c)
            # Do not descend into child processes that own their own terminal window
            if c != root_pid and c in barriers:
                continue
            if c in info:
                comm, cmd, cwd = info[c]
                out.append((c, comm, cmd, cwd))
            queue.append((c, d + 1))
    return out


# Hook store

REJECTION_PREFIXES = ("[Request interrupted by user", "The user doesn't want to proceed")


def _interrupt_answer(transcript: str, since: float, not_before: float = 0.0) -> tuple[str, float]:
    """Esc and "No" fire no hook, so read an interrupted turn or a rejected prompt from the transcript.

    Returns "idle" (turn interrupted), "working" (rejected with instructions, or Claude went on) or "",
    and when the rejection was recorded. Lines up to a second before `since` still count (an event can land just
    after the Esc), but none from before `not_before`, the latest prompt: that Esc ended an earlier turn.
    """
    try:
        with open(transcript, "rb") as fh:
            fh.seek(max(0, os.fstat(fh.fileno()).st_size - 65536))
            lines = fh.read().splitlines()
    except OSError:
        return "", 0.0
    answer, at = "", 0.0
    for line in lines:
        try:
            d = json.loads(line)
            if d.get("type") not in ("user", "assistant") or parse_iso(d.get("timestamp")) < max(since - 1, not_before):
                continue
            content = (d.get("message") or {}).get("content")
            parts = content if isinstance(content, list) else [{"text": content}]
            texts = [str(c.get("text") or c.get("content") or "") for c in parts if isinstance(c, dict)]
        except Exception:
            continue
        if d["type"] == "user" and any(t.startswith(REJECTION_PREFIXES) for t in texts):
            answer = "working" if any("the user said:" in t for t in texts) else "idle"
            at = parse_iso(d.get("timestamp"))
        # Local commands write user lines and synthetic replies: only a model reply means Claude went on
        elif answer and d["type"] == "assistant" and (d.get("message") or {}).get("model") != "<synthetic>":
            answer = "working"
    return answer, at


def _squash_cmd(text: str) -> str:
    return re.sub(r"[\s'\"\\\x00]+", "", text)


def _shell_digest(command: str) -> str:
    """Fingerprint of a Bash command that survives shell quoting, without writing the command to disk."""
    head = _squash_cmd(command.split("|")[0])[:80]  # Claude may add "< /dev/null" before the first pipe
    return f"{len(head)}:{hashlib.sha256(head.encode()).hexdigest()[:16]}" if head else ""


def _input_digest(tool_input: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(tool_input, sort_keys=True).encode()).hexdigest()[:16]


def _proc_start(pid: int) -> float:
    try:
        stat_txt = Path(f"/proc/{pid}/stat").read_text(errors="ignore")
        ticks = int(stat_txt[stat_txt.rfind(")") + 2 :].split()[19])
        btime = next(line for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime "))
        return int(btime.split()[1]) + ticks / os.sysconf("SC_CLK_TCK")
    except Exception:
        return 0.0


def _approved_shell_running(
    h: dict[str, Any], children: dict[int, list[int]], info: dict[int, tuple[str, str, str]]
) -> bool:
    """No hook fires on approval: the asked command running under the agent is the only sign of it."""
    length, _, want = str(h.get("shell_digest") or "").partition(":")
    apid = int(h.get("agent_pid") or 0)
    if h.get("status") != "waiting" or not want or apid not in info:
        return False
    asked = float(h.get("ts", 0))
    for pid, _comm, cmd, _cwd in get_descendants(apid, children, info, max_depth=2):
        if "shell-snapshots/" not in cmd:
            continue
        flat = _squash_cmd(cmd)
        if any(
            hashlib.sha256(flat[m.end() : m.end() + int(length)].encode()).hexdigest()[:16] == want
            for m in re.finditer("eval", flat)
        ) and _proc_start(pid) >= asked - 1.5:
            return True
    return False


def _blocked_session_alive(h: dict[str, Any], now: float) -> bool:
    """A prompt stays open for as long as its session lives, however long it has been left (load_hooks drops the
    records of processes that are gone); one without a process to check expires like any other record."""
    return (now - float(h.get("ts", 0))) < HOOK_STALE_SEC or int(h.get("agent_pid") or 0) > 1


def load_hooks(now: float, live_pids: set[int] | None = None) -> list[dict[str, Any]]:
    if not HOOKS_DIR.exists():
        return []
    out: list[dict[str, Any]] = []
    for p in HOOKS_DIR.glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            ts = float(d.get("ts", 0))
            agent_pid = int(d.get("agent_pid") or 0)
            blocked_and_alive = (
                d.get("status") == "waiting" and agent_pid > 1 and live_pids is not None and agent_pid in live_pids
            )
            if now - ts > HOOK_STALE_SEC and not blocked_and_alive:
                p.unlink(missing_ok=True)
                continue
            # Prune hooks belonging to dead agent processes immediately
            if agent_pid > 1 and live_pids is not None and agent_pid not in live_pids:
                p.unlink(missing_ok=True)
                continue
            # Subagent prompts report their answer through PostToolUse / PostToolBatch instead: Claude Code sends the
            # batch event with the subagent's agent_id on Esc and "No" too (seen on 2.1.346, background and
            # foreground). An interrupted turn must not stay "working", or it looks like a live busy session.
            status = d.get("status")
            if status in ("waiting", "working") and not d.get("waiting_agent_id") and d.get("transcript_path"):
                answer, at = _interrupt_answer(
                    str(d["transcript_path"]), float(d.get("turn_ts") or ts), float(d.get("prompt_ts") or 0)
                )
                if answer and answer != status:
                    d.update(status=answer, message="", interrupted=answer == "idle", interrupted_at=at)
            out.append(d)
        except Exception:
            continue
    out.sort(key=lambda x: float(x.get("ts", 0)), reverse=True)
    return out


def _hook_belongs_to_terminal(h: dict[str, Any], win_pid: int, terminal_pids: set[int] | None) -> bool:
    if not win_pid or not terminal_pids:
        return True
    for anc in h.get("ancestors", []):
        try:
            apid = int(anc)
        except Exception:
            continue
        if apid in terminal_pids:
            return apid == win_pid
    return True


def match_hook(
    hooks: list[dict[str, Any]],
    kind: str,
    pids: set[int],
    cwd: str,
    win_pid: int = 0,
    terminal_pids: set[int] | None = None,
    outer_agent_pid: int = 0,
) -> dict[str, Any] | None:
    # 1. Exact agent_pid match first, preferring the outermost agent process in this window
    #    (prevents nested child invocations like `claude -p` from overriding the outer session).
    pid_matches: list[dict[str, Any]] = []
    for h in hooks:
        if h.get("kind") and h["kind"] != kind:
            continue
        if not _hook_belongs_to_terminal(h, win_pid, terminal_pids):
            continue
        apid = int(h.get("agent_pid") or 0)
        if apid and apid in pids:
            # Skip hooks from a child agent spawned inside the detected outermost agent process
            if outer_agent_pid and apid != outer_agent_pid:
                anc_set = {int(x) for x in h.get("ancestors", []) if x}
                if outer_agent_pid in anc_set:
                    continue
            pid_matches.append(h)
    if pid_matches:
        if outer_agent_pid:
            for h in pid_matches:
                if int(h.get("agent_pid") or 0) == outer_agent_pid:
                    return h
        matched_apids = {int(h.get("agent_pid") or 0) for h in pid_matches if h.get("agent_pid")}
        shallow = []
        for h in pid_matches:
            apid = int(h.get("agent_pid") or 0)
            anc_set = {int(x) for x in h.get("ancestors", []) if x} - {apid}
            if not (anc_set & matched_apids):
                shallow.append(h)
        return shallow[0] if shallow else pid_matches[0]
    # 2. Ancestor / ppid fallback only for hooks without an agent_pid (respecting nearest terminal-PID owner)
    for h in hooks:
        if h.get("kind") and h["kind"] != kind:
            continue
        if h.get("agent_pid"):
            continue
        if not _hook_belongs_to_terminal(h, win_pid, terminal_pids):
            continue
        h_pids = {int(x) for x in h.get("ancestors", []) if x}
        if h.get("pid"):
            h_pids.add(int(h["pid"]))
        if h_pids and (h_pids & pids):
            return h
    # 3. CWD fallback only for hooks without an agent_pid
    home = str(Path.home())
    if cwd and cwd != home:
        for h in hooks:
            if h.get("kind") and h["kind"] != kind:
                continue
            if h.get("agent_pid"):
                continue
            if not _hook_belongs_to_terminal(h, win_pid, terminal_pids):
                continue
            if h.get("cwd") == cwd:
                return h
    return None


# Hyprland helpers

def get_hypr_clients() -> tuple[list[dict[str, Any]], str, str, bool]:
    clients_ok = False
    try:
        clients = json.loads(
            subprocess.check_output(["hyprctl", "clients", "-j"], text=True, timeout=1.0)
        )
        clients_ok = True
    except Exception:
        clients = []
    active_addr = ""
    active_title = ""
    try:
        aw = json.loads(
            subprocess.check_output(["hyprctl", "activewindow", "-j"], text=True, timeout=0.8)
        )
        active_addr = aw.get("address", "") or ""
        active_title = aw.get("title", "") or ""
    except Exception:
        pass
    return clients, active_addr, active_title, clients_ok


RUNTIME_BINS = {"node", "nodejs", "bun", "deno", "python", "python3", "env", "npx", "bunx"}


def _split_cmd_argv(cmd: str) -> list[str]:
    if not cmd:
        return []
    if "\x00" in cmd:
        return [p for p in cmd.split("\x00") if p]
    try:
        return shlex.split(cmd)
    except ValueError:
        return cmd.strip().split()


def _argv_bin_names(cmd: str) -> tuple[str, str]:
    parts = _split_cmd_argv(cmd)
    if not parts:
        return "", ""
    b0 = Path(parts[0]).name.lower()
    b1 = ""
    if b0 in RUNTIME_BINS:
        for tok in parts[1:5]:
            if tok.startswith("-"):
                continue
            b1 = Path(tok).name.lower()
            break
    return b0, b1


def _detect_proc_kind(comm: str, cmd: str) -> str:
    c_low = (comm or "").lower()
    cmd_low = (cmd or "").replace("\x00", " ").lower()
    b0, b1 = _argv_bin_names(cmd)
    if c_low == "claude" or b0 == "claude" or b1 in ("claude", "claude.js", "claude-code"):
        return "claude"
    if c_low == "omp" or b0 == "omp" or b1 in ("omp", "omp.js"):
        return "omp"
    if c_low == "codex" or b0 == "codex" or b1 in ("codex", "codex.js"):
        return "codex"
    if c_low == "opencode" or b0 == "opencode" or b1 in ("opencode", "opencode.js"):
        return "opencode"
    if c_low in ("agy", "agy2") or b0 in ("agy", "agy2") or b1 in ("agy", "agy2") or "--hostname agy" in cmd_low:
        return "agy"
    if c_low == "pi" or b0 == "pi" or b1 in ("pi", "pi.js"):
        return "pi"
    if c_low == "gemini" or b0 == "gemini" or b1 in ("gemini", "gemini.js"):
        return "gemini"
    return ""


CLAUDE_VAL_FLAGS = {
    "-m", "--model", "--output-format", "--input-format", "--permission-mode",
    "--allowedtools", "--disallowedtools", "--system-prompt", "--append-system-prompt",
    "--add-dir", "--resume", "-r", "--mcp-config", "--settings", "--effort",
    "--max-turns", "--max-budget-usd", "--session-id", "--fallback-model", "--agent",
}
OPENCODE_VAL_FLAGS = {"-m", "--model", "--log-level", "-s", "--session", "--agent", "--prompt", "--port", "--hostname"}
CODEX_VAL_FLAGS = {
    "-m", "--model", "-c", "--config", "-p", "--profile", "-C", "--cd",
    "-s", "--sandbox", "-a", "--ask-for-approval", "-i", "--image",
    "--local-provider", "--add-dir",
}


def _is_oneshot_agent_cmd(kind: str, cmd: str) -> bool:
    if not cmd:
        return False
    exact_argv = "\x00" in cmd
    parts = _split_cmd_argv(cmd)
    if len(parts) < 2:
        return False
    idx = 1
    b0 = Path(parts[0]).name.lower()
    if b0 in RUNTIME_BINS:
        while idx < len(parts) and parts[idx].startswith("-"):
            idx += 1
        idx += 1  # skip script path
    args = parts[idx:]
    if not args:
        return False

    if kind == "claude":
        # SDK hosts (T3 Code and others) run it headless over stream-json with no -p
        def streams_json(tok: str, nxt: str) -> bool:
            low = tok.lower()
            if low in ("--output-format", "--input-format"):
                return nxt.lower() == "stream-json"
            return low in ("--output-format=stream-json", "--input-format=stream-json")

        if exact_argv:
            for i, tok in enumerate(args):
                if tok == "--":
                    break
                if tok in ("-p", "--print") or streams_json(tok, args[i + 1] if i + 1 < len(args) else ""):
                    return True
            return False
        i = 0
        while i < len(args):
            tok = args[i]
            if tok == "--":
                break
            if tok in ("-p", "--print") or streams_json(tok, args[i + 1] if i + 1 < len(args) else ""):
                return True
            if tok.startswith("-"):
                i += 2 if tok.lower() in CLAUDE_VAL_FLAGS else 1
                continue
            break  # first positional prompt argument starts here
        return False

    if kind == "codex":
        i = 0
        while i < len(args):
            tok = args[i]
            if tok == "--":
                break
            if tok.startswith("-"):
                i += 2 if tok in CODEX_VAL_FLAGS else 1
                continue
            # exec is one-shot, and the servers are what hosts such as T3 Code start: no one types into them
            return tok in ("exec", "app-server", "mcp-server")
        return False

    if kind == "opencode":
        i = 0
        while i < len(args):
            tok = args[i]
            if tok == "--":
                break
            if tok.startswith("-"):
                i += 2 if tok in OPENCODE_VAL_FLAGS else 1
                continue
            return tok == "serve"
        return False

    return False


def _title_matches_cwd_base(title: str, base: str) -> bool:
    if not base:
        return False
    norm_t = (title or "").strip().lower()
    b = base.strip().lower()
    if not norm_t or not b:
        return False
    if norm_t == b:
        return True
    if len(b) >= 4:
        return bool(re.search(rf"(?<![a-z0-9_-]){re.escape(b)}(?![a-z0-9_-])", norm_t))
    # Short directory names (<4 chars like "go", "api", "web") only match explicit path segments
    return bool(re.search(rf"(?:^|[/~]){re.escape(b)}(?:$|[/\s])", norm_t))


def _title_is_folder(title: str, base: str, topic_ok: bool = True) -> bool:
    """The title IS the folder (a shell's cwd, "~/work/swarmbar", "pi - swarmbar"), not a topic that mentions it.

    A topic such as "Update docs for v2" names the folder `docs` as a plain word and says nothing about
    which session owns the window, so it must not bind a hook to it. A topic that starts or ends with the
    folder ("docs cleanup", "docs - cleanup") may still be that session's own: topic_ok=False leaves those out."""
    if not base:
        return False
    t = re.sub(r"^[^\w/~]+", "", (title or "").strip().lower())
    b = re.escape(base.strip().lower())
    if not t or not b:
        return False
    if re.fullmatch(rf"{b}", t) or re.search(rf"[/~]{b}(?:$|[/\s])", t):
        return True
    return topic_ok and bool(
        re.match(rf"{b}(?:\s|\s*[-:|·])", t)
        or re.search(rf"[-:|·]\s*{b}$", t)
    )


def detect_agent_in_window(
    title: str,
    descendants: list[tuple[int, str, str, str]],
) -> tuple[str, int, str] | None:
    for pid, comm, cmd, cwd in descendants:
        kind = _detect_proc_kind(comm, cmd)
        if kind and not _is_oneshot_agent_cmd(kind, cmd):
            return (kind, pid, cwd)

    t = (title or "").strip()
    if t.startswith("✳") or "Claude Code" in t:
        return ("claude", 0, "")
    if t.startswith("π ") or t.startswith("π>"):
        return ("omp", 0, "")
    if CODEX_ACTION_REQUIRED_RE.match(t):
        return ("codex", 0, "")
    if t.lower() in ("agy", "agy2"):
        return ("agy", 0, "")
    return None


SPINNER_START_RE = re.compile(r"^[\u2800-\u28ff◐◓◑◒]\s+")


def _title_shows_agent(title: str, kind: str, cwd: str) -> bool:
    """Whether a window title is this agent's own, not another tab's or split's."""
    if has_spinner(title):
        return True
    det = detect_agent_in_window(title, [])
    if det and det[0] == kind:
        return True
    t = (title or "").strip().lower()
    return t.startswith(kind) or (bool(cwd) and t == Path(cwd).name.lower())


def _thread_owners(conn: Any) -> dict[str, str]:
    """Thread that shows each thread's state: like T3, climb parents while it is a subagent or side chat."""
    lineage = {
        r[0]: tuple(r[1:])
        for r in conn.execute(
            "SELECT thread_id, json_extract(payload_json, '$.lineage.relationshipToParent'), "
            "json_extract(payload_json, '$.lineage.sideChat'), json_extract(payload_json, '$.lineage.parentThreadId'), "
            "json_extract(payload_json, '$.lineage.rootThreadId') FROM orchestration_v2_projection_threads"
        )
    }
    owners: dict[str, str] = {}
    for tid in lineage:
        cur, seen = tid, set()
        while cur in lineage and cur not in seen:
            rel, side_chat, parent, root = lineage[cur]
            if rel != "subagent" and not side_chat:
                break
            seen.add(cur)
            # With the parent missing from the table, the root is the best guess
            cur = parent if parent in lineage else (root or parent or cur)
        owners[tid] = cur
    return owners


def _is_busy_hook(h: dict[str, Any], now: float) -> bool:
    """Surely working: a prompt submitted a moment ago can still sit under an idle title."""
    age = now - float(h.get("ts", 0))
    return h.get("status") == "working" and age < 1800 and (age > 1.5 or str(h.get("message") or "").startswith("Running "))


def _wait_owner_sql(alias: str, own_id: str) -> str:
    return f"COALESCE(swarm_owner({alias}.thread_id), {own_id})"


def _all_agent_desc_pids(descendants: list[tuple[int, str, str, str]]) -> set[int]:
    return {pid for pid, comm, cmd, _cwd in descendants if _detect_proc_kind(comm, cmd)}


def _outer_interactive_desc_agents(
    descendants: list[tuple[int, str, str, str]],
    children: dict[int, list[int]],
    root_pid: int,
) -> list[tuple[int, str, str]]:
    parent_of: dict[int, int] = {}
    for p, kids in children.items():
        for k in kids:
            parent_of[k] = p
    all_agent_pids = _all_agent_desc_pids(descendants)
    out: list[tuple[int, str, str]] = []
    for pid, comm, cmd, cwd in descendants:
        kind = _detect_proc_kind(comm, cmd)
        if not kind or _is_oneshot_agent_cmd(kind, cmd):
            continue
        cur = parent_of.get(pid, 0)
        nested = False
        hops = 0
        while cur and cur != root_pid and hops < 16:
            if cur in all_agent_pids:
                nested = True
                break
            cur = parent_of.get(cur, 0)
            hops += 1
        if not nested:
            out.append((pid, kind, cwd))
    return out


def _desc_pids_of_kind(descendants: list[tuple[int, str, str, str]], kind: str) -> set[int]:
    if not kind:
        return set()
    return {pid for pid, comm, cmd, _cwd in descendants if _detect_proc_kind(comm, cmd) == kind}


def _count_desc_kind(descendants: list[tuple[int, str, str, str]], kind: str) -> int:
    return len(_desc_pids_of_kind(descendants, kind))


def _desc_has_kind(descendants: list[tuple[int, str, str, str]], kind: str) -> bool:
    return _count_desc_kind(descendants, kind) > 0


def _hook_pids(h: dict[str, Any]) -> set[int]:
    pids = {int(x) for x in h.get("ancestors", []) if x}
    if h.get("agent_pid"):
        pids.add(int(h["agent_pid"]))
    if h.get("pid"):
        pids.add(int(h["pid"]))
    return pids


# Collectors

def _session_key(kind: str, h: dict[str, Any]) -> str:
    pid = int(h.get("agent_pid") or h.get("pid") or 0)
    return f"{kind}:{pid}" if pid else ""


def _keep_session_ids(agents: list[dict[str, Any]], prev_lookup: dict[str, Any]) -> None:
    """A session keeps the id it was first listed under, however the guess at its window changes,
    so its sticky card and ack stay with it. A row whose id is held that way gets a suffix."""
    held = {rec["session"]: aid for aid, rec in prev_lookup.items() if rec.get("session")}
    pinned: dict[str, dict[str, Any]] = {}
    for a in agents:
        aid = held.get(a.get("sessionKey") or "")
        if aid:
            pinned.setdefault(aid, a)
    keepers = {id(a) for a in pinned.values()}
    taken = set(pinned)
    for a in agents:
        if id(a) not in keepers:
            aid, n = a["id"], 1
            while aid in taken:
                n += 1
                aid = f"{a['id']}~{n}"
            a["id"] = aid
            taken.add(aid)
    for aid, a in pinned.items():
        a["id"] = aid


def _recent_stop(hooks: list[dict[str, Any]], pids: set[int], now: float) -> float:
    """When the latest Esc or API error in the last 15 s happened in one of these processes, else 0."""
    times = [
        float(h.get("interrupted_at", 0)) if h.get("interrupted") else float(h.get("ts", 0))
        for h in hooks
        if int(h.get("agent_pid") or 0) in pids
        and (
            (h.get("interrupted") and now - float(h.get("interrupted_at", 0)) < 15)
            or (h.get("status") == "error" and now - float(h.get("ts", 0)) < 15)
        )
    ]
    return max(times, default=0.0)


def _unbound_hook_row(kind: str, h: dict[str, Any], anchor: dict[str, Any], home: str, idx: int = 0) -> dict[str, Any]:
    """Row for a waiting or finished session that no window can be named for."""
    h_ts = float(h.get("ts", 0))
    h_cwd = h.get("cwd") or ""
    proj = Path(h_cwd).name if h_cwd and h_cwd != home else ""
    status = h.get("status") if h.get("status") in ("waiting", "error") else "done"
    detail = {"waiting": h.get("message") or "Needs approval", "error": h.get("message") or "Run failed"}.get(status, proj)
    return {
        "id": f"hook:{kind}:{int(h.get('agent_pid') or h.get('pid') or idx)}",
        "source": "terminal",
        "kind": kind,
        "title": proj or f"{kind.capitalize()} session",
        "project": proj,
        "status": status,
        "detail": detail,
        "workspace": anchor["ws"],
        "address": anchor.get("address") or anchor.get("addr"),
        "ambiguousAddress": True,
        "threadId": "",
        "updatedAt": h_ts,
        "eventTs": h_ts,
        "sessionKey": _session_key(kind, h),
        "unbound": True,
    }


def collect_terminal_agents(
    clients: list[dict[str, Any]],
    children: dict[int, list[int]],
    info: dict[int, tuple[str, str, str]],
    hooks: list[dict[str, Any]],
    now: float,
    prev_map: dict[str, Any] | None = None,
    prev_poll_ts: float = 0.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    # A `claude -p` in another tab or split must not report as the interactive session beside it
    hooks = [
        h for h in hooks
        if not (
            int(h.get("agent_pid") or 0) in info
            and _is_oneshot_agent_cmd(str(h.get("kind") or "claude"), info[int(h["agent_pid"])][1])
        )
    ]
    hooks = [
        {**h, "status": "working", "ts": now, "message": "Running Bash"} if _approved_shell_running(h, children, info) else h
        for h in hooks
    ]
    agents: list[dict[str, Any]] = []
    t3_window: dict[str, Any] = {}
    herdr_window: dict[str, Any] = {}
    herdr_prio = 0
    home = str(Path.home())
    prev_lookup = prev_map or {}
    unbound_before = {rec["session"] for rec in prev_lookup.values() if rec.get("unbound") and rec.get("session")}

    # Count Hyprland terminal windows per PID to detect single-instance terminals (e.g. Ghostty/Kitty)
    pid_window_counts: dict[int, int] = {}
    for c in clients:
        cls = (c.get("class") or "").lower()
        wpid = int(c.get("pid") or 0)
        if wpid > 0 and any(tc in cls for tc in TERMINAL_CLASSES):
            pid_window_counts[wpid] = pid_window_counts.get(wpid, 0) + 1
    terminal_pids = set(pid_window_counts.keys())

    # Pass 1: discover windows, detect agents, and defer shared-PID spinner/prev_kind resolution
    # until explicit title and cwd-basename matches have claimed their live interactive CLIs.
    pending_rows: list[dict[str, Any]] = []
    shared_claimed: dict[tuple[int, str], int] = {}
    shared_fallbacks: list[dict[str, Any]] = []
    shared_spinner_windows: list[dict[str, Any]] = []
    shared_desc_by_pid: dict[int, list[tuple[int, str, str, str]]] = {}
    shared_outer_by_pid: dict[int, list[tuple[int, str, str]]] = {}
    shared_windows_by_pid: dict[int, list[dict[str, Any]]] = {}
    claimed_addrs: set[str] = set()
    for c in clients:
        cls = (c.get("class") or "").lower()
        addr = c.get("address") or ""
        ws = c.get("workspace", {}).get("id", 0)
        title = c.get("title") or ""
        win_pid = int(c.get("pid") or 0)

        if "t3code" in cls or "t3-code" in cls:
            t3_window = {"address": addr, "workspace": ws, "title": title}
            continue
        if "herdr" in cls and herdr_prio < 3:
            herdr_window = {"address": addr, "workspace": ws, "title": title}
            herdr_prio = 3

        if not any(tc in cls for tc in TERMINAL_CLASSES):
            continue

        desc = get_descendants(win_pid, children, info, stop_pids=terminal_pids)
        if herdr_prio < 2 and any(
            d[1].lower() == "herdr" or _argv_bin_names(d[2])[0] == "herdr"
            for d in desc
        ):
            herdr_window = {"address": addr, "workspace": ws, "title": title}
            herdr_prio = 2
        elif herdr_prio < 1 and "herdr" in title.lower():
            herdr_window = {"address": addr, "workspace": ws, "title": title}
            herdr_prio = 1

        shared_pid = pid_window_counts.get(win_pid, 0) > 1
        if shared_pid:
            if win_pid not in shared_desc_by_pid:
                shared_desc_by_pid[win_pid] = desc
                shared_outer_by_pid[win_pid] = _outer_interactive_desc_agents(desc, children, win_pid)
            shared_windows_by_pid.setdefault(win_pid, []).append({"addr": addr, "ws": ws, "title": title})
            det = detect_agent_in_window(title, [])
            if not det:
                if has_spinner(title) and SPINNER_START_RE.match((title or "").lstrip()):
                    shared_spinner_windows.append(
                        {
                            "addr": addr,
                            "ws": ws,
                            "title": title,
                            "win_pid": win_pid,
                            "pid_set": {win_pid} | {d[0] for d in desc},
                        }
                    )
                prev_kind = str(prev_lookup.get(f"win:{addr}", {}).get("kind") or "")
                live_cnt = sum(1 for _p, k, _c in shared_outer_by_pid.get(win_pid, []) if k == prev_kind) if prev_kind else 0
                if prev_kind and live_cnt > 0:
                    shared_fallbacks.append(
                        {
                            "addr": addr,
                            "ws": ws,
                            "title": title,
                            "win_pid": win_pid,
                            "shared_pid": True,
                            "kind": prev_kind,
                            "agent_pid": 0,
                            "cwd": "",
                            "pid_set": {win_pid} | {d[0] for d in desc},
                            "hook": None,
                            "suppress_idle_done": False,
                            "live_cnt": live_cnt,
                        }
                    )
                continue

            kind, agent_pid, cwd = det
            shared_claimed[(win_pid, kind)] = shared_claimed.get((win_pid, kind), 0) + 1
            claimed_addrs.add(addr)
            pid_set = {win_pid} | {d[0] for d in desc}
            if agent_pid:
                pid_set.add(agent_pid)
            pending_rows.append(
                {
                    "addr": addr,
                    "ws": ws,
                    "title": title,
                    "win_pid": win_pid,
                    "shared_pid": True,
                    "kind": kind,
                    "agent_pid": agent_pid,
                    "cwd": cwd,
                    "pid_set": pid_set,
                    "hook": None,
                    "suppress_idle_done": False,
                }
            )
            continue

        # Dedicated (non-shared-PID) terminal window: check for multiple sibling interactive agents
        # (split panes or tabs inside one window) so a blocked pane/tab is never masked by another.
        outer_agents = _outer_interactive_desc_agents(desc, children, win_pid)
        prev_win_pid = int(prev_lookup.get(f"win:{addr}", {}).get("agentPid") or 0)
        if len(outer_agents) > 1:
            claimed_addrs.add(addr)
            # Only bind the window title to a pane when EXACTLY ONE pane's cwd basename matches it;
            # keep row_id strictly bound to agent_pid (never swapped by tab title) so state,
            # acks, and sticky toasts stay attached to the same agent across tab switches.
            matching_idxs = [
                idx_a
                for idx_a, (_apid, _akind, acwd) in enumerate(outer_agents)
                if acwd and acwd != home and _title_is_folder(title, Path(acwd).name, topic_ok=False)
                and _title_shows_agent(title, _akind, acwd)
            ]
            primary_idx = matching_idxs[0] if len(matching_idxs) == 1 else -1
            for idx_a, (apid, akind, acwd) in enumerate(outer_agents):
                sub_pids = {apid} | {d[0] for d in get_descendants(apid, children, info, stop_pids=terminal_pids)}
                base = Path(acwd).name if acwd and acwd != home else ""
                is_primary = idx_a == primary_idx
                row_id = f"win:{addr}" if (prev_win_pid and apid == prev_win_pid) else f"pane:{addr}:{apid}"
                pending_rows.append(
                    {
                        "row_id": row_id,
                        "addr": addr,
                        "ws": ws,
                        "title": title if is_primary else (base or akind.capitalize()),
                        "win_pid": win_pid,
                        "shared_pid": False,
                        "ambiguous_address": not is_primary,
                        "kind": akind,
                        "agent_pid": apid,
                        "cwd": acwd,
                        "pid_set": sub_pids,
                        "hook": None,
                        "suppress_idle_done": False,
                    }
                )
            continue

        det = detect_agent_in_window(title, desc)
        if not det:
            continue

        kind, agent_pid, cwd = det
        claimed_addrs.add(addr)
        single_row_id = (
            f"pane:{addr}:{agent_pid}"
            if (agent_pid and f"pane:{addr}:{agent_pid}" in prev_lookup)
            else f"win:{addr}"
        )
        pid_set = {win_pid} | {d[0] for d in desc}
        if agent_pid:
            pid_set.add(agent_pid)
        # With a second tab or split (one child shell each), another pane's title says nothing about this agent
        hidden = len(children.get(win_pid, [])) > 1 and not _title_shows_agent(title, kind, cwd)
        own_title = (Path(cwd).name if cwd and cwd != home else kind.capitalize()) if hidden else title
        pending_rows.append(
            {
                "row_id": single_row_id,
                "addr": addr,
                "ws": ws,
                "title": own_title,
                "ambiguous_address": hidden,
                "hidden": hidden,
                "win_pid": win_pid,
                "shared_pid": False,
                "kind": kind,
                "agent_pid": agent_pid,
                "cwd": cwd,
                "pid_set": pid_set,
                "hook": None,
                "suppress_idle_done": False,
            }
        )

    # Pass 1b: match unclaimed windows on shared-PID terminals by exact cwd basename. Spinner windows go
    # first, then unnamed spinners (1b2), so a shell titled with the folder cannot take a busy agent.
    used_shared_apids: set[int] = set()
    spinner_addrs = {sw["addr"] for sw in shared_spinner_windows}
    # A session that has finished or failed cannot own a window that is spinning
    hook_state: dict[int, str] = {}
    for h in hooks:  # newest first
        hook_state.setdefault(int(h.get("agent_pid") or 0), str(h.get("status") or ""))

    def bare_shell_folders(win_pid: int) -> Counter:
        """Folders of the terminal's tabs and splits that run no agent: a plain shell titles its window with them."""
        out: Counter = Counter()
        for child in children.get(win_pid, []):
            comm, cmd, cwd = info.get(child, ("", "", ""))
            below = get_descendants(child, children, info, stop_pids=terminal_pids)
            if cwd and cwd != home and not _detect_proc_kind(comm, cmd) and not _all_agent_desc_pids(below):
                out[Path(cwd).name] += 1
        return out

    def bind_by_folder(spinners: bool) -> None:
        for win_pid, outer_agents in shared_outer_by_pid.items():
            by_kind: dict[str, list[tuple[int, str]]] = {}
            for apid, akind, acwd in outer_agents:
                by_kind.setdefault(akind, []).append((apid, acwd))
            wins = shared_windows_by_pid.get(win_pid, [])
            if not wins:
                continue
            plain_shells = bare_shell_folders(win_pid) if not spinners else Counter()
            for akind, proc_list in by_kind.items():
                claimed = shared_claimed.get((win_pid, akind), 0)
                needed = len(proc_list) - claimed
                if needed <= 0:
                    continue
                bases = Counter(Path(c).name for _a, c in proc_list if c and c != home)
                for apid, acwd in proc_list:
                    if needed <= 0:
                        break
                    if apid in used_shared_apids:
                        continue
                    base = Path(acwd).name if acwd and acwd != home else ""
                    if not base or bases[base] > 1:
                        continue
                    if spinners and hook_state.get(apid) in ("done", "error"):
                        continue
                    # Skip if a claimed window of this kind already matches this cwd basename
                    if claimed > 0 and any(
                        r["win_pid"] == win_pid and r["kind"] == akind and _title_matches_cwd_base(r["title"], base)
                        for r in pending_rows
                    ):
                        continue
                    matching = [
                        w for w in wins
                        if w["addr"] not in claimed_addrs
                        and (w["addr"] in spinner_addrs) == spinners
                        and _title_is_folder(w["title"], base, topic_ok=not spinners or hook_state.get(apid) == "working")
                    ]
                    # Plain shells in this folder already explain windows titled with it, and the session's own window
                    # (titled with its topic) is another one
                    if len(matching) <= plain_shells[base]:
                        continue
                    matched_win = matching[0] if len(matching) == 1 else None
                    if matched_win is not None:
                        sub_pids = {apid} | {d[0] for d in get_descendants(apid, children, info, stop_pids=terminal_pids)}
                        claimed_addrs.add(matched_win["addr"])
                        used_shared_apids.add(apid)
                        shared_claimed[(win_pid, akind)] = shared_claimed.get((win_pid, akind), 0) + 1
                        needed -= 1
                        pending_rows.append(
                            {
                                "addr": matched_win["addr"],
                                "ws": matched_win["ws"],
                                "title": matched_win["title"],
                                "win_pid": win_pid,
                                "shared_pid": False,
                                "kind": akind,
                                "agent_pid": apid,
                                "cwd": acwd,
                                "pid_set": sub_pids,
                                "hook": None,
                                "suppress_idle_done": False,
                            }
                        )

    bind_by_folder(True)

    # Pass 1b2: resolve remaining unclaimed braille-spinner windows on shared-PID terminals against
    # whichever braille-spinning CLI kind (claude or codex) still has unclaimed live interactive processes.
    for sw in shared_spinner_windows:
        if sw["addr"] in claimed_addrs:
            continue
        win_pid = sw["win_pid"]
        outer_agents = shared_outer_by_pid.get(win_pid, [])
        unclaimed_spin_kinds: list[str] = []
        for cand_kind in ("claude", "codex"):
            live_k = sum(1 for _p, k, _c in outer_agents if k == cand_kind)
            if shared_claimed.get((win_pid, cand_kind), 0) < live_k:
                unclaimed_spin_kinds.append(cand_kind)
        if not unclaimed_spin_kinds:
            continue
        prev_kind = str(prev_lookup.get(f"win:{sw['addr']}", {}).get("kind") or "")
        chosen_kind = prev_kind if prev_kind in unclaimed_spin_kinds else unclaimed_spin_kinds[0]
        shared_claimed[(win_pid, chosen_kind)] = shared_claimed.get((win_pid, chosen_kind), 0) + 1
        claimed_addrs.add(sw["addr"])
        pending_rows.append(
            {
                "addr": sw["addr"],
                "ws": sw["ws"],
                "title": sw["title"],
                "win_pid": win_pid,
                "shared_pid": True,
                "kind": chosen_kind,
                "agent_pid": 0,
                "cwd": "",
                "pid_set": sw["pid_set"],
                "hook": None,
                "suppress_idle_done": False,
            }
        )

    bind_by_folder(False)

    # Pass 1c: keep prev_kind fallbacks for remaining unclaimed windows when live CLIs remain
    for fb in shared_fallbacks:
        if fb["addr"] in claimed_addrs:
            continue
        key = (fb["win_pid"], fb["kind"])
        claimed = shared_claimed.get(key, 0)
        if claimed < fb["live_cnt"]:
            shared_claimed[key] = claimed + 1
            claimed_addrs.add(fb["addr"])
            fb.pop("live_cnt", None)
            pending_rows.append(fb)

    # Pass 1d: surface remaining unclaimed live interactive CLIs on shared-PID terminals (e.g. Codex,
    # OpenCode, Gemini, Pi) as process-backed rows when no unidentified titled windows of that kind exist.
    for win_pid, outer_agents in shared_outer_by_pid.items():
        by_kind = {}
        for apid, akind, acwd in outer_agents:
            if apid in used_shared_apids:
                continue
            by_kind.setdefault(akind, []).append((apid, acwd))
        wins = shared_windows_by_pid.get(win_pid, [])
        if not wins:
            continue
        anchor = wins[0]
        for akind, proc_list in by_kind.items():
            unidentified_claimed = sum(
                1
                for r in pending_rows
                if r["win_pid"] == win_pid and r["kind"] == akind and not r.get("agent_pid")
            )
            if unidentified_claimed > 0:
                continue
            for apid, acwd in proc_list:
                base = Path(acwd).name if acwd and acwd != home else ""
                sub_pids = {apid} | {d[0] for d in get_descendants(apid, children, info, stop_pids=terminal_pids)}
                used_shared_apids.add(apid)
                shared_claimed[(win_pid, akind)] = shared_claimed.get((win_pid, akind), 0) + 1
                pending_rows.append(
                    {
                        "row_id": f"proc:{akind}:{apid}",
                        "addr": anchor["addr"],
                        "ws": anchor["ws"],
                        "title": base or akind.capitalize(),
                        "win_pid": win_pid,
                        "shared_pid": False,
                        "ambiguous_address": True,
                        "kind": akind,
                        "agent_pid": apid,
                        "cwd": acwd,
                        "pid_set": sub_pids,
                        "hook": None,
                        "suppress_idle_done": False,
                    }
                )

    # Pass 2: assign hooks cleanly (shared-PID windows require same-terminal PID ancestry)
    used_hooks: set[int] = set()
    claimed_agent_pids: set[int] = set()
    unbound_waiting_agents: list[dict[str, Any]] = []
    shared_groups: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in pending_rows:
        if not row["shared_pid"]:
            h_match = match_hook(
                hooks,
                row["kind"],
                row["pid_set"],
                row["cwd"],
                win_pid=row["win_pid"],
                terminal_pids=terminal_pids,
                outer_agent_pid=int(row.get("agent_pid") or 0),
            )
            row["hook"] = h_match
            if row.get("agent_pid"):
                claimed_agent_pids.add(int(row["agent_pid"]))
            if h_match is not None:
                for idx, cand in enumerate(hooks):
                    if cand is h_match:
                        used_hooks.add(idx)
                        break
        else:
            shared_groups.setdefault((row["win_pid"], row["kind"]), []).append(row)

    ordered_hooks = sorted(enumerate(hooks), key=lambda pair: float(pair[1].get("ts", 0)), reverse=True)
    for (win_pid, kind), group_rows in shared_groups.items():
        pid_set = group_rows[0]["pid_set"]
        desc_for_win = shared_desc_by_pid.get(win_pid, [])
        all_agent_pids = _all_agent_desc_pids(desc_for_win)
        outer_kind_pids = {p for p, k, _c in shared_outer_by_pid.get(win_pid, []) if k == kind} - claimed_agent_pids
        eligible: list[tuple[int, dict[str, Any]]] = []
        # Seeded with already bound processes so their older session files (e.g. after /clear) stay dropped
        seen_agent_pids = {int(hooks[i].get("agent_pid") or 0) for i in used_hooks} - {0}
        for idx, h in ordered_hooks:
            if idx in used_hooks:
                continue
            if h.get("kind") and h["kind"] != kind:
                continue
            if not _hook_belongs_to_terminal(h, win_pid, terminal_pids):
                continue
            hpids = _hook_pids(h)
            if not (hpids and (hpids & pid_set)):
                continue
            # Filter out nested child agent invocations (e.g. `claude -p` spawned under interactive `claude`,
            # `omp`, or `codex`) and non-interactive one-shot invocations (`claude -p`, `codex exec`).
            h_apid = int(h.get("agent_pid") or 0)
            h_anc = {int(x) for x in h.get("ancestors", []) if x}
            if h_apid:
                if (h_anc - {h_apid}) & all_agent_pids:
                    continue
                # Keep only the newest hook record per live agent_pid (drop superseded sessions)
                if h_apid in seen_agent_pids:
                    continue
                seen_agent_pids.add(h_apid)
            elif len(h_anc & all_agent_pids) > 1:
                continue
            eligible.append((idx, h))

        # 2a. Bind by cwd basename in the window title only when it pairs one window with one hook;
        #     two windows or two sessions in the same folder stay unbound.
        named: list[list[int]] = []
        folder_sessions = Counter(
            Path(c).name for _p, k, c in shared_outer_by_pid.get(win_pid, []) if k == kind and c and c != home
        )
        for row in group_rows:
            hits: list[int] = []
            for idx, h in eligible:
                h_cwd = h.get("cwd") or ""
                base = Path(h_cwd).name if h_cwd and h_cwd != home else ""
                if idx in used_hooks or not base:
                    continue
                # A session that is surely busy has a spinning window, so an idle one that only starts or ends
                # with its folder's name is a topic of another session
                if not _title_is_folder(row["title"], base, topic_ok=has_spinner(row["title"]) or not _is_busy_hook(h, now)):
                    continue
                # Two live sessions in one folder cannot be told apart by it, and a spinner never belongs to a
                # session that has finished, failed or sits idle
                if folder_sessions[base] > 1 or (h.get("status") in ("done", "error", "idle") and has_spinner(row["title"])):
                    continue
                hits.append(idx)
            named.append(hits)
        hook_hits = Counter(idx for hits in named for idx in hits)
        unmatched_rows: list[dict[str, Any]] = []
        for row, hits in zip(group_rows, named):
            if len(hits) == 1 and hook_hits[hits[0]] == 1:
                matched = hooks[hits[0]]
                used_hooks.add(hits[0])
                row["hook"] = matched
                if matched.get("cwd"):
                    row["cwd"] = matched["cwd"]
            else:
                unmatched_rows.append(row)

        unambiguous_count = len(outer_kind_pids) <= len(group_rows)
        # 2a2. A spinning window belongs to a busy session. When busy hooks account for every spinning window and
        #      exactly one session and one idle window are left, they belong together, whatever the topic says.
        if unambiguous_count:
            free = [(idx, h) for idx, h in eligible if idx not in used_hooks]
            idle_rows = [r for r in unmatched_rows if not has_spinner(r["title"])]
            spinning_rows = [r for r in unmatched_rows if has_spinner(r["title"])]
            busy_free = [(idx, h) for idx, h in free if _is_busy_hook(h, now)]
            rest = [(idx, h) for idx, h in free if not _is_busy_hook(h, now)]
            # An idle title that names a busy session may be that session's own, so it is left alone
            names_busy = bool(idle_rows) and any(
                _title_matches_cwd_base(idle_rows[0]["title"], Path(h.get("cwd") or "").name) for _i, h in busy_free
            )
            # Only when a spinning title points at the waiting session's own folder (so it contradicts the busy
            # sessions); with no such hint the window stays unnamed rather than guessed
            hinted = len(rest) == 1 and any(
                _title_matches_cwd_base(r["title"], Path(rest[0][1].get("cwd") or "").name) for r in spinning_rows
            )
            if (
                len(idle_rows) == 1 and spinning_rows and len(busy_free) == len(spinning_rows) and len(rest) == 1
                and not names_busy and hinted
            ):
                idx, h = rest[0]
                used_hooks.add(idx)
                idle_rows[0]["hook"] = h
                if h.get("cwd"):
                    idle_rows[0]["cwd"] = h["cwd"]
                unmatched_rows = [r for r in unmatched_rows if r is not idle_rows[0]]

        # 2b. Only bind the newest unmatched hook to a single remaining window when no extra untitled
        #     interactive processes of this kind exist on the same terminal PID.
        if len(unmatched_rows) == 1 and unambiguous_count:
            for idx, h in eligible:
                if idx in used_hooks:
                    continue
                used_hooks.add(idx)
                unmatched_rows[0]["hook"] = h
                if h.get("cwd"):
                    unmatched_rows[0]["cwd"] = h["cwd"]
                break

        # 2c. Surface any remaining unbound waiting hooks (and sibling done hooks when waiting or extra
        #     untitled CLIs exist), even when all titled windows in group_rows already bound in 2a.
        #     Skip only when spinners leave no window for them and no extra untitled CLI exists: a blocked
        #     session's own window never spins.
        every_window_spins = unambiguous_count and all(
            has_spinner(r["title"]) for r in pending_rows if r["win_pid"] == win_pid and r["kind"] == kind
        )
        all_spinning = (
            unambiguous_count
            and bool(unmatched_rows)
            and all(has_spinner(urow["title"]) for urow in unmatched_rows)
        )
        unbound_wait = (
            []
            if every_window_spins
            else [
                (idx, h)
                for idx, h in eligible
                if idx not in used_hooks
                and h.get("status") == "waiting"
                and _blocked_session_alive(h, now)
            ]
        )
        min_wait_ts = min((float(h.get("ts", 0)) for _idx, h in unbound_wait), default=0.0)
        unbound_failed = [
            (idx, h)
            for idx, h in eligible
            if idx not in used_hooks and h.get("status") == "error" and (now - float(h.get("ts", 0))) < 2 * 3600
        ]
        group_pids = {p for p, k, _c in shared_outer_by_pid.get(win_pid, []) if k == kind}
        stop_at = _recent_stop(hooks, group_pids, now) if kind == "claude" else 0.0
        # A finish a window already announced (its title went idle, and the row was listed done) must not get
        # a second row from its hook. Each such window row accounts for one hook.
        shown_since = []
        for rid in (r.get("row_id") or f"win:{r['addr']}" for r in unmatched_rows):
            rec = prev_lookup.get(rid) or {}
            # (when the finish was shown, whether that is the poll that listed it: only then it is also how long
            # after the finish it was, while an ack can come any time later)
            if rec.get("status") == "done":
                shown_since.append((float(rec.get("status_since", 0) or 0), True))
            elif rec.get("acked_status") == "done" and float(rec.get("acked_at", 0) or 0) > 0:
                shown_since.append((float(rec["acked_at"]), False))
            elif 0 < float(rec.get("done_shown_at", 0) or 0) and now - float(rec["done_shown_at"]) < DONE_RECENT_WINDOW_SEC:
                # Clicked away or cleared, which turns the row idle: its finish was still shown
                shown_since.append((float(rec["done_shown_at"]), True))
        shown_since.sort()
        shown_idx: set[int] = set()
        # A session that finished and went on to a new turn still counts at the time of that finish: the window
        # showed it, and no other session's finish may be taken for it
        done_hooks = [
            (
                idx,
                float(h.get("ts", 0)) if h.get("status") == "done" else float(h.get("last_done_ts", 0) or 0),
                0.0 if h.get("status") == "done" else float(h.get("resumed_ts", 0) or 0),
            )
            for idx, h in eligible
            if idx not in used_hooks and (h.get("status") == "done" or float(h.get("last_done_ts", 0) or 0) > 0)
            # A finish that already has a row of its own was not the one a window showed
            and (prev_lookup.get(f"hook:{kind}:{int(h.get('agent_pid') or h.get('pid') or idx)}") or {}).get("status") != "done"
        ]
        for since, polled in shown_since:
            # The row was listed when it was polled, so the finish it showed is the newest one before that; one
            # up to 1 s after it only counts when nothing older is left (a title can change before its hook).
            # A session that was already on its next turn then was busy, so its window did not show a finish.
            # A hook record keeps only its session's latest finish, so one far older than the poll is a later
            # finish of a session whose earlier one is gone, and a sibling's unread finish is not it.
            before = [
                (ts, idx) for idx, ts, resumed in done_hooks
                if idx not in shown_idx and ts <= since and (not resumed or resumed >= since)
                and (not polled or since - ts <= SHOWN_FINISH_LOOKBACK_SEC)
            ]
            after = [(ts, idx) for idx, ts, _r in done_hooks if idx not in shown_idx and since < ts <= since + 1.0]
            pick = max(before) if before else (min(after) if after else None)
            if pick:
                shown_idx.add(pick[1])
        # A turn that began and ended between two polls leaves every window idle, so no poll saw one go idle. Each
        # window that went idle this poll accounts for one finish since the last poll, and any more are new rows.
        went_idle = sum(
            1
            for r in unmatched_rows
            if not has_spinner(r["title"]) and (prev_lookup.get(r.get("row_id") or f"win:{r['addr']}") or {}).get("status") == "working"
        )
        fresh_done = sorted(
            (
                (float(h.get("ts", 0)), idx, float(h.get("prompt_ts", 0) or 0))
                for idx, h in eligible
                if prev_poll_ts
                and idx not in used_hooks
                and idx not in shown_idx
                and h.get("status") == "done"
                and float(h.get("ts", 0)) > prev_poll_ts
            ),
            reverse=True,
        )
        # A turn that began after the last poll was never seen working, so no window going idle showed it. Of the
        # others, the windows that went idle account for the newest.
        began_after_poll = {idx for _ts, idx, prompt in fresh_done if prompt > prev_poll_ts}
        maybe_seen = [idx for _ts, idx, _p in fresh_done if idx not in began_after_poll]
        unseen_done = began_after_poll | set(maybe_seen[went_idle:])
        unbound_done = (
            []
            if all_spinning
            else [
                (idx, h)
                for idx, h in eligible
                if idx not in used_hooks
                and h.get("status") == "done"
                and (now - float(h.get("ts", 0))) < DONE_RECENT_WINDOW_SEC
                and (
                    idx in unseen_done
                    or (
                        idx not in shown_idx
                        and bool(unbound_wait)
                        and float(h.get("ts", 0)) >= min_wait_ts - SIBLING_FINISH_SLACK_SEC
                        and (now - float(h.get("ts", 0))) <= 30.0
                    )
                    or not unambiguous_count
                    or (
                        idx not in shown_idx
                        and stop_at
                        and float(h.get("ts", 0)) >= stop_at - SIBLING_FINISH_SLACK_SEC
                        and (now - float(h.get("ts", 0))) <= 30.0
                    )
                    or (
                        (
                            f"hook:{kind}:{int(h.get('agent_pid') or h.get('pid') or idx)}" in prev_lookup
                            or _session_key(kind, h) in unbound_before
                        )
                        # A finish that was already on screen before a background prompt hid it was announced
                        # then, from its window, so the prompt's row must not announce it again
                        and idx not in shown_idx
                    )
                )
            ]
        )
        # With more Claude sessions than windows (tabs/splits), each finished turn arrives as its own
        # hook row, so an unmatched window must not report it a second time from its title.
        if kind == "claude" and not unambiguous_count and eligible:
            for urow in unmatched_rows:
                urow["suppress_idle_done"] = True
        if unbound_wait or unbound_done or unbound_failed:
            # Only suppress working->idle promotion on sibling windows while an unbound waiting hook
            # is actually present (never let a lingering done hook silence future sibling completions).
            if unbound_wait:
                for urow in unmatched_rows:
                    urow["suppress_idle_done"] = True
            unclaimed_wins = [w for w in shared_windows_by_pid.get(win_pid, []) if w["addr"] not in claimed_addrs]
            anchor = unmatched_rows[0] if unmatched_rows else (unclaimed_wins[0] if unclaimed_wins else group_rows[0])
            for idx, h in unbound_wait + unbound_failed + unbound_done:
                used_hooks.add(idx)
                unbound_waiting_agents.append(_unbound_hook_row(kind, h, anchor, home, idx))

    # A spinner means a busy session, and titles alone say little about whose: a blocked session may keep a
    # spinning window (approved and running) only when every busy session in that terminal has its own.
    for win_pid in shared_windows_by_pid:
        rows = [r for r in pending_rows if r["win_pid"] == win_pid and r["kind"] == "claude"]
        term_pids = {p for p, k, _c in shared_outer_by_pid.get(win_pid, []) if k == "claude"}
        # An interrupted or failed session may be in a window no hook could be named for, which must not
        # report it done
        if _recent_stop(hooks, term_pids, now):
            for row in rows:
                row["suppress_idle_done"] = True
        for row in rows:
            blocked = row["hook"]
            if not (blocked and blocked.get("status") == "waiting" and has_spinner(row["title"])):
                continue
            spinning_hooks = [r["hook"] for r in rows if r["hook"] and has_spinner(r["title"])]
            owner = next(
                (
                    h for _i, h in ordered_hooks
                    if int(h.get("agent_pid") or 0) in term_pids and _is_busy_hook(h, now)
                    and all(h is not x for x in spinning_hooks)
                ),
                None,
            )
            if owner is None:
                break
            host = next((r for r in rows if r["hook"] is owner), None) or next(
                (r for r in rows if not r["hook"] and not has_spinner(r["title"])), None
            )
            if host is not None:
                for key in ("hook", "cwd", "agent_pid", "pid_set"):
                    row[key], host[key] = host.get(key), row.get(key)
            else:
                unbound_waiting_agents.append(_unbound_hook_row("claude", blocked, row, home))
            if row["hook"] is not owner:
                row["hook"] = owner
                row["cwd"] = owner.get("cwd") or row["cwd"]
                row["agent_pid"] = int(owner.get("agent_pid") or 0)

    # With several panes in one window, a spinning title may belong to a busy pane rather than the blocked
    # one whose folder it happens to name
    for row in pending_rows:
        if row["shared_pid"] or row.get("ambiguous_address") or row["kind"] != "claude" or not row["hook"]:
            continue
        if row["hook"].get("status") == "waiting" and has_spinner(row["title"]) and any(
            r is not row and r["addr"] == row["addr"] and r["hook"] and _is_busy_hook(r["hook"], now)
            for r in pending_rows
        ):
            base = Path(row["cwd"]).name if row["cwd"] and row["cwd"] != home else ""
            row["title"], row["ambiguous_address"] = base or "Claude", True

    for row in pending_rows:
        addr = row["addr"]
        ws = row["ws"]
        title = row["title"]
        kind = row["kind"]
        cwd = row["cwd"]
        hook = row["hook"]
        is_ambig = bool(row.get("ambiguous_address"))
        spinning = False if is_ambig else has_spinner(title)

        status = "idle"
        detail = ""
        updated_at = now
        event_ts = 0.0

        if hook:
            h_status = hook.get("status", "")
            h_ts = float(hook.get("ts", 0))
            h_msg = hook.get("message", "")
            age = now - h_ts
            # Live waiting hooks are already PID-validated by load_hooks; do not expire them at 30m
            if h_status == "waiting" and _blocked_session_alive(hook, now):
                if spinning:
                    status = "working"
                    updated_at = now
                else:
                    status = "waiting"
                    detail = h_msg or "Needs approval"
                    updated_at = h_ts
                    event_ts = h_ts
            elif h_status == "working" and age < 1800:
                # Claude sets '✳' in window title strictly when back at the idle prompt
                if not is_ambig and kind == "claude" and title.lstrip().startswith("✳") and age > 6:
                    status = "idle"
                    updated_at = h_ts
                else:
                    status = "working"
                    detail = h_msg
                    updated_at = h_ts
            elif h_status == "error" and age < 2 * 3600:
                status = "error"
                detail = h_msg or "Run failed"
                updated_at = h_ts
                event_ts = h_ts
            elif h_status == "done" and age < DONE_RECENT_WINDOW_SEC:
                status = "done"
                detail = ""
                updated_at = h_ts
                event_ts = h_ts

        if spinning:
            status = "working"
            event_ts = 0.0
            if not detail:
                detail = "Working"
        elif not is_ambig and has_waiting_title(title):
            status = "waiting"
            event_ts = 0.0
            if not detail:
                detail = "Action required"

        if row.get("hidden") and not hook:
            prev_row = prev_lookup.get(row.get("row_id") or f"win:{addr}", {})
            if prev_row.get("status") == "working":
                status, detail = "working", "Working"

        proj = Path(cwd).name if cwd and cwd != home else ""
        subtitle = detail if (status in ("waiting", "error") and detail) else proj
        agents.append(
            {
                "id": row.get("row_id") or f"win:{addr}",
                "source": "terminal",
                "kind": kind,
                "title": clean_title(title, proj or kind.upper()),
                "project": proj,
                "status": status,
                "detail": subtitle,
                "workspace": ws,
                "address": addr,
                "ambiguousAddress": is_ambig,
                "agentPid": int(row.get("agent_pid") or 0),
                "threadId": "",
                "updatedAt": updated_at,
                "eventTs": event_ts,
                "sessionKey": _session_key(kind, hook) if hook else "",
                # Work the user cancelled with Esc or "No" is not something to announce as done
                "suppressIdleDone": bool(row.get("suppress_idle_done") or is_ambig or (hook or {}).get("interrupted")),
            }
        )

    agents.extend(unbound_waiting_agents)
    _keep_session_ids(agents, prev_lookup)
    return agents, {"t3": t3_window, "herdr": herdr_window}


def _collect_t3_agents(
    t3_win: dict[str, Any],
    now: float,
    acked_map: dict[str, float],
    is_cold_start: bool = False,
    boot_ts: float = 0.0,
    prev_map: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    if not T3_DB.exists():
        return [], True
    import sqlite3
    agents: list[dict[str, Any]] = []
    try:
        conn = sqlite3.connect(f"file:{T3_DB}?mode=ro", uri=True, timeout=0.6)
        conn.row_factory = sqlite3.Row
        conn.create_function("swarm_owner", 1, _thread_owners(conn).get)
        has_subagents_tbl = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='orchestration_v2_projection_subagents'"
            ).fetchone()
        )
        has_outbox_tbl = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='orchestration_v2_effect_outbox'"
            ).fetchone()
        )
        has_provider_threads_tbl = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='orchestration_v2_projection_provider_threads'"
            ).fetchone()
        )
        has_turn_items_tbl = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='orchestration_v2_projection_turn_items'"
            ).fetchone()
        )
        has_messages_tbl = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='orchestration_v2_projection_messages'"
            ).fetchone()
        )
        msg_cols = (
            {r[1] for r in conn.execute("PRAGMA table_info(orchestration_v2_projection_messages)").fetchall()}
            if has_messages_tbl
            else set()
        )
        has_msg_id = "message_id" in msg_cols
        has_msg_role = "role" in msg_cols
        run_cols = {
            r[1]
            for r in conn.execute("PRAGMA table_info(orchestration_v2_projection_runs)").fetchall()
        }
        has_run_payload = "payload_json" in run_cols
        thread_cols = {
            r[1]
            for r in conn.execute("PRAGMA table_info(orchestration_v2_projection_threads)").fetchall()
        }
        has_active_pt_col = has_provider_threads_tbl and ("active_provider_thread_id" in thread_cols)
        sub_cols = (
            {r[1] for r in conn.execute("PRAGMA table_info(orchestration_v2_projection_subagents)").fetchall()}
            if has_subagents_tbl
            else set()
        )
        has_sub_delivery = "completion_delivery_state" in sub_cols
        has_sub_updated = "updated_at" in sub_cols
        req_cols = {
            r[1]
            for r in conn.execute("PRAGMA table_info(orchestration_v2_projection_runtime_requests)").fetchall()
        }
        has_req_kind = "kind" in req_cols
        has_req_created = "created_at" in req_cols
        has_req_payload = "payload_json" in req_cols
        req_kind_cmd_sql = "SUM(CASE WHEN req.kind = 'command' THEN 1 ELSE 0 END)" if has_req_kind else "COUNT(*)"
        req_kind_inp_sql = "SUM(CASE WHEN req.kind = 'user_input' THEN 1 ELSE 0 END)" if has_req_kind else "0"
        req_exclude_auth_sql = "AND COALESCE(req.kind, '') != 'auth_refresh'" if has_req_kind else ""
        # Mirror T3's subagentAwaitsUser(): subagent user_input only blocks the user when userOnly=true,
        # and only for non-provider-created subagents with an active run.
        if has_req_kind:
            child_user_input_ok = (
                "COALESCE(json_extract(req.payload_json, '$.userOnly'), 0) = 1"
                if has_req_payload
                else "0"
            )
            req_child_gate_sql = (
                "AND (COALESCE(json_extract(rt.payload_json, '$.lineage.relationshipToParent'), '') != 'subagent' "
                "     OR (COALESCE(json_extract(rt.payload_json, '$.creationSource'), '') != 'provider' "
                "         AND rt.thread_id IN (SELECT thread_id FROM active_run_threads) "
                f"         AND (COALESCE(req.kind, '') != 'user_input' OR {child_user_input_ok})))"
            )
        else:
            req_child_gate_sql = (
                "AND (COALESCE(json_extract(rt.payload_json, '$.lineage.relationshipToParent'), '') != 'subagent' "
                "     OR (COALESCE(json_extract(rt.payload_json, '$.creationSource'), '') != 'provider' "
                "         AND rt.thread_id IN (SELECT thread_id FROM active_run_threads)))"
            )
        top_level_thread_sql = (
            "AND COALESCE(json_extract(t.payload_json, '$.lineage.relationshipToParent'), '') != 'subagent' "
            "AND COALESCE(json_extract(t.payload_json, '$.lineage.sideChat'), 0) != 1 "
            "AND COALESCE(json_extract(t.payload_json, '$.lineage.workflowStep'), 0) != 1"
        )
        req_since_sql = "MIN(req.created_at)" if has_req_created else "NULL"

        recent_120_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 120))
        sub_updated_expr = "COALESCE(s.updated_at, s.completed_at, '')" if has_sub_updated else "COALESCE(s.completed_at, '')"
        sub_delivery_expr = "COALESCE(s.completion_delivery_state, '')" if has_sub_delivery else "''"

        subagents_union_sql = (
            """
              UNION
              SELECT COALESCE(swarm_owner(s.thread_id), s.thread_id) AS parent_id,
                     COALESCE(s.child_thread_id, s.subagent_id) AS child_id
              FROM orchestration_v2_projection_subagents s
              LEFT JOIN orchestration_v2_projection_threads c ON c.thread_id = s.child_thread_id
              WHERE s.status IN ('queued', 'preparing', 'starting', 'running', 'waiting')
                AND s.completed_at IS NULL
                AND (c.thread_id IS NULL OR (c.deleted_at IS NULL AND c.archived_at IS NULL))
            """
            if has_subagents_tbl
            else ""
        )

        waking_sub_cte = (
            f"""
            waking_subagents AS (
              SELECT s.thread_id AS parent_id,
                     SUM(CASE WHEN {sub_delivery_expr} IN ('pending', 'queued', 'claimed')
                               AND ({sub_updated_expr} = '' OR {sub_updated_expr} >= '{recent_120_iso}')
                              THEN 1 ELSE 0 END) AS waking_cnt,
                     MAX(CASE WHEN s.status IN ('completed', 'failed')
                               AND s.completed_at IS NOT NULL
                               AND {sub_delivery_expr} NOT IN ('disposed', 'acknowledged')
                              THEN s.completed_at ELSE NULL END) AS latest_sub_completed
              FROM orchestration_v2_projection_subagents s
              GROUP BY s.thread_id
            ),
            """
            if has_subagents_tbl
            else """
            waking_subagents AS (
              SELECT NULL AS parent_id, 0 AS waking_cnt, NULL AS latest_sub_completed WHERE 0
            ),
            """
        )

        pending_outbox_cte = (
            """
            pending_outbox_turns AS (
              SELECT thread_id, COUNT(*) AS cnt
              FROM orchestration_v2_effect_outbox
              WHERE effect_type IN ('provider-turn.start', 'provider-turn.steer', 'provider-turn.restart')
                AND status IN ('pending', 'queued', 'claimed', 'running')
              GROUP BY thread_id
            ),
            """
            if has_outbox_tbl
            else """
            pending_outbox_turns AS (
              SELECT NULL AS thread_id, 0 AS cnt WHERE 0
            ),
            """
        )

        pending_bg_cte = (
            f"""
            pending_bg_tasks AS (
              SELECT {_wait_owner_sql('t2', 't2.thread_id')} AS thread_id,
                     SUM(CASE WHEN COALESCE(json_extract(t2.payload_json, '$.lineage.sideChat'), 0) != 1
                               AND (COALESCE(json_extract(bt.value, '$.awaited'), 0) = 1
                                    OR COALESCE(json_extract(bt.value, '$.kind'), '') IN ('subagent', 'background_task'))
                              THEN 1 ELSE 0 END) AS holding_bg_cnt,
                     SUM(CASE WHEN COALESCE(json_extract(t2.payload_json, '$.lineage.sideChat'), 0) != 1
                               AND COALESCE(json_extract(bt.value, '$.kind'), '') = 'monitor'
                               AND COALESCE(json_extract(bt.value, '$.taskId'), '') NOT LIKE 'pull-request-watch:%'
                              THEN 1 ELSE 0 END) AS monitor_bg_cnt,
                     SUM(CASE WHEN COALESCE(json_extract(bt.value, '$.needsUserAction'), 0) = 1
                              THEN 1 ELSE 0 END) AS user_action_bg_cnt,
                     SUM(CASE WHEN COALESCE(json_extract(bt.value, '$.needsUserAction'), 0) = 1
                               AND (json_extract(t2.payload_json, '$.lineage.relationshipToParent') = 'subagent'
                                    OR COALESCE(json_extract(t2.payload_json, '$.lineage.sideChat'), 0) = 1)
                              THEN 1 ELSE 0 END) AS child_user_action_cnt,
                     MIN(CASE WHEN COALESCE(json_extract(bt.value, '$.needsUserAction'), 0) = 1
                              THEN COALESCE(json_extract(bt.value, '$.needsUserActionAt'),
                                            json_extract(bt.value, '$.startedAt'),
                                            json_extract(bt.value, '$.createdAt'))
                              ELSE NULL END) AS user_action_since,
                     GROUP_CONCAT(CASE WHEN COALESCE(json_extract(bt.value, '$.needsUserAction'), 0) = 1
                                       THEN COALESCE(json_extract(bt.value, '$.taskId'), '')
                                       ELSE NULL END) AS user_action_ids
              FROM orchestration_v2_projection_threads t2
              JOIN orchestration_v2_projection_provider_threads pt
                ON pt.provider_thread_id = t2.active_provider_thread_id
               AND pt.thread_id = t2.thread_id
              JOIN json_each(pt.payload_json, '$.pendingBackgroundTasks') AS bt
              WHERE t2.deleted_at IS NULL AND t2.archived_at IS NULL
                AND json_type(pt.payload_json, '$.pendingBackgroundTasks') = 'array'
              GROUP BY {_wait_owner_sql('t2', 't2.thread_id')}
              HAVING holding_bg_cnt > 0 OR monitor_bg_cnt > 0 OR user_action_bg_cnt > 0
            ),
            """
            if has_active_pt_col
            else """
            pending_bg_tasks AS (
              SELECT NULL AS thread_id, 0 AS holding_bg_cnt, 0 AS monitor_bg_cnt, 0 AS user_action_bg_cnt, 0 AS child_user_action_cnt, NULL AS user_action_since, NULL AS user_action_ids WHERE 0
            ),
            """
        )

        # Exclude rolled_back runs, held queued runs (queueHeld=true), never-started cancelled runs,
        # and silent automatic idle compaction runs (mirrors T3's isSilentShellRun).
        # Cancelled runs stay visible so they map to idle rather than resurrecting an older completed/failed run.
        msg_role_sql = (
            "prompt.role = 'user'"
            if has_msg_role
            else "COALESCE(json_extract(prompt.payload_json, '$.role'), 'user') = 'user'"
        )

        def _build_run_filter(alias: str) -> str:
            if not has_run_payload:
                return f"{alias}.status != 'rolled_back'"
            base_sql = (
                f"{alias}.status != 'rolled_back'"
                f" AND NOT ({alias}.status = 'queued' AND COALESCE(json_extract({alias}.payload_json, '$.queueHeld'), 0) = 1)"
                f" AND NOT ({alias}.status = 'cancelled' AND json_extract({alias}.payload_json, '$.startedAt') IS NULL"
                f"   AND {alias}.completed_at IS NOT NULL AND EXISTS ("
                "     SELECT 1 FROM orchestration_v2_projection_runs earlier"
                f"     WHERE earlier.thread_id = {alias}.thread_id AND earlier.ordinal < {alias}.ordinal"
                "       AND earlier.status != 'queued' AND (earlier.completed_at IS NULL"
                f"         OR julianday(earlier.completed_at) >= julianday({alias}.completed_at))))"
            )
            if has_messages_tbl and has_msg_id:
                compaction_fail_sql = (
                    " AND NOT EXISTS ("
                    "   SELECT 1 FROM orchestration_v2_projection_turn_items compaction"
                    f"   WHERE compaction.thread_id = {alias}.thread_id AND compaction.run_id = {alias}.run_id"
                    "     AND compaction.type = 'compaction'"
                    "     AND compaction.status = 'failed'"
                    " )"
                    if has_turn_items_tbl
                    else ""
                )
                base_sql += (
                    " AND NOT ("
                    f"   {alias}.status != 'failed'"
                    "   AND EXISTS ("
                    "     SELECT 1 FROM orchestration_v2_projection_messages prompt"
                    f"     WHERE prompt.message_id = json_extract({alias}.payload_json, '$.userMessageId')"
                    f"       AND {msg_role_sql}"
                    "       AND lower(trim(json_extract(prompt.payload_json, '$.text'),"
                    "         char(9, 10, 11, 12, 13, 32, 160, 5760, 8192, 8193, 8194, 8195,"
                    "              8196, 8197, 8198, 8199, 8200, 8201, 8202, 8232, 8233, 8239, 8287, 12288, 65279)"
                    "       )) = '/compact'"
                    "       AND COALESCE(json_array_length(prompt.payload_json, '$.attachments'), 0) = 0"
                    "       AND ("
                    "         json_extract(prompt.payload_json, '$.idleCompaction') IS NOT NULL"
                    "         OR ("
                    "           json_extract(prompt.payload_json, '$.createdBy') = 'agent'"
                    "           AND json_extract(prompt.payload_json, '$.creationSource') = 'server'"
                    "         )"
                    "       )"
                    "   )"
                    f"   {compaction_fail_sql}"
                    " )"
                )
            return base_sql

        run_filter_sql = _build_run_filter("r")
        r2_filter_sql = _build_run_filter("r2")
        r3_filter_sql = _build_run_filter("r3")

        link_msg_expiry_sql = (
            " AND NOT EXISTS ("
            "   SELECT 1 FROM orchestration_v2_projection_messages m3"
            "   WHERE m3.thread_id = ti.thread_id"
            "     AND json_extract(m3.payload_json, '$.createdBy') = 'user'"
            "     AND json_extract(m3.payload_json, '$.idleCompaction') IS NULL"
            "     AND COALESCE(json_extract(m3.payload_json, '$.createdAt'), '') > COALESCE(ti.updated_at, '')"
            " )"
            if has_messages_tbl
            else ""
        )

        pending_turn_items_cte = (
            f"""
            pending_turn_items AS (
              SELECT {_wait_owner_sql('tt', 'ti.thread_id')} AS thread_id,
                     SUM(CASE WHEN ti.type = 'secret_request' THEN 1 ELSE 0 END) AS secret_cnt,
                     SUM(CASE WHEN ti.type = 'link_request' THEN 1 ELSE 0 END) AS link_cnt,
                     SUM(CASE WHEN json_extract(tt.payload_json, '$.lineage.relationshipToParent') = 'subagent'
                               AND {_wait_owner_sql('tt', 'ti.thread_id')} != ti.thread_id
                              THEN 1 ELSE 0 END) AS child_item_cnt,
                     MIN(ti.updated_at) AS item_since,
                     GROUP_CONCAT(ti.turn_item_id) AS item_ids
              FROM orchestration_v2_projection_turn_items ti
              LEFT JOIN orchestration_v2_projection_threads tt ON tt.thread_id = ti.thread_id
              WHERE ti.status = 'waiting'
                AND (
                  (
                    ti.type = 'link_request'
                    AND NOT EXISTS (
                      SELECT 1 FROM orchestration_v2_projection_runs r3
                      WHERE r3.thread_id = ti.thread_id
                        AND r3.status = 'completed'
                        AND {r3_filter_sql}
                        AND (ti.run_id IS NULL OR r3.run_id != ti.run_id)
                        AND (
                          (ti.run_id IS NOT NULL AND r3.ordinal > COALESCE((SELECT r0.ordinal FROM orchestration_v2_projection_runs r0 WHERE r0.run_id = ti.run_id), 0))
                          OR (ti.updated_at IS NOT NULL AND r3.requested_at > ti.updated_at)
                        )
                    )
                    {link_msg_expiry_sql}
                  )
                  OR (ti.type = 'secret_request' AND ti.thread_id IN (SELECT thread_id FROM active_run_threads))
                )
                AND (tt.thread_id IS NULL OR (tt.deleted_at IS NULL AND tt.archived_at IS NULL))
              GROUP BY {_wait_owner_sql('tt', 'ti.thread_id')}
            ),
            """
            if has_turn_items_tbl
            else """
            pending_turn_items AS (
              SELECT NULL AS thread_id, 0 AS secret_cnt, 0 AS link_cnt, 0 AS child_item_cnt, NULL AS item_since, NULL AS item_ids WHERE 0
            ),
            """
        )

        run_bg_wake_sql = (
            f"""
              (SELECT CASE
                 WHEN r.payload_json IS NOT NULL
                  AND EXISTS (
                    SELECT 1 FROM orchestration_v2_projection_messages m
                    WHERE m.message_id = json_extract(r.payload_json, '$.userMessageId')
                      AND json_extract(m.payload_json, '$.delegatedCompletion') IS NULL
                      AND json_extract(m.payload_json, '$.notification.outcome') = 'updated'
                      AND json_extract(m.payload_json, '$.notification.source.kind')
                          IN ('background_task', 'background_command', 'command', 'monitor')
                      AND json_extract(m.payload_json, '$.notification.source.work') IS NULL
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM orchestration_v2_projection_messages m2
                    WHERE m2.thread_id = t.thread_id
                      AND json_extract(m2.payload_json, '$.runId') = r.run_id
                      AND json_extract(m2.payload_json, '$.createdBy') = 'user'
                  )
                 THEN 1 ELSE 0 END
               FROM orchestration_v2_projection_runs r
               WHERE r.thread_id = t.thread_id AND {run_filter_sql}
               ORDER BY r.ordinal DESC, r.run_id DESC LIMIT 1) AS latest_run_bg_wake,
            """
            if (has_messages_tbl and has_run_payload)
            else "0 AS latest_run_bg_wake,"
        )

        run_stop_sql = (
            f"""
              (SELECT EXISTS (
                 SELECT 1 FROM orchestration_v2_projection_turn_items stop
                 WHERE stop.thread_id = r.thread_id AND stop.run_id = r.run_id
                   AND stop.type = 'run_interrupt_request' AND stop.status != 'cancelled')
               FROM orchestration_v2_projection_runs r
               WHERE r.thread_id = t.thread_id AND {run_filter_sql}
               ORDER BY r.ordinal DESC, r.run_id DESC LIMIT 1) AS latest_run_stopped,
            """
            if has_turn_items_tbl
            else "0 AS latest_run_stopped,"
        )

        # A thread last seen held open, or released a moment ago, must stay listed however old it looks
        prior_map = prev_map or {}
        held_ids = [
            aid[3:]
            for aid, rec in prior_map.items()
            if aid.startswith("t3:")
            and (rec.get("held") or (now - float(rec.get("released_at") or 0)) < DONE_RECENT_WINDOW_SEC)
        ]
        held_sql = (
            "UNION SELECT thread_id FROM orchestration_v2_projection_threads WHERE thread_id IN ("
            + ",".join("?" * len(held_ids))
            + ")"
            if held_ids
            else ""
        )

        rows = conn.execute(
            f"""
            WITH active_run_threads AS (
              SELECT DISTINCT r.thread_id
              FROM orchestration_v2_projection_runs r
              WHERE r.status IN ('queued', 'preparing', 'starting', 'running', 'waiting')
                AND {run_filter_sql}
                AND (SELECT r2.status FROM orchestration_v2_projection_runs r2
                     WHERE r2.thread_id = r.thread_id AND {r2_filter_sql}
                     ORDER BY r2.ordinal DESC, r2.run_id DESC LIMIT 1)
                    IN ('queued', 'preparing', 'starting', 'running', 'waiting')
            ),
            active_child_pairs AS (
              SELECT {_wait_owner_sql('c', 'c.thread_id')} AS parent_id,
                     c.thread_id AS child_id
              FROM active_run_threads art
              JOIN orchestration_v2_projection_threads c ON c.thread_id = art.thread_id
              WHERE c.deleted_at IS NULL AND c.archived_at IS NULL
                AND json_extract(c.payload_json, '$.lineage.relationshipToParent') = 'subagent'
                AND {_wait_owner_sql('c', 'c.thread_id')} != c.thread_id
              {subagents_union_sql}
            ),
            active_child_counts AS (
              SELECT parent_id, COUNT(*) AS cnt
              FROM active_child_pairs
              GROUP BY parent_id
            ),
            {waking_sub_cte}
            {pending_outbox_cte}
            {pending_bg_cte}
            {pending_turn_items_cte}
            pending_req_counts AS (
              SELECT {_wait_owner_sql('rt', 'req.thread_id')} AS thread_id,
                     COUNT(*) AS cnt,
                     SUM(CASE WHEN json_extract(rt.payload_json, '$.lineage.relationshipToParent') = 'subagent'
                               AND {_wait_owner_sql('rt', 'req.thread_id')} != req.thread_id
                              THEN 1 ELSE 0 END) AS child_cnt,
                     {req_kind_cmd_sql} AS cmd_cnt,
                     {req_kind_inp_sql} AS input_cnt,
                     {req_since_sql} AS pending_since,
                     GROUP_CONCAT(req.runtime_request_id) AS req_ids
              FROM orchestration_v2_projection_runtime_requests req
              LEFT JOIN orchestration_v2_projection_threads rt ON rt.thread_id = req.thread_id
              WHERE req.status = 'pending'
                {req_exclude_auth_sql}
                {req_child_gate_sql}
                AND (rt.thread_id IS NULL OR (rt.deleted_at IS NULL AND rt.archived_at IS NULL))
              GROUP BY {_wait_owner_sql('rt', 'req.thread_id')}
            ),
            candidate_ids AS (
              SELECT thread_id FROM active_run_threads
              UNION
              SELECT thread_id FROM pending_req_counts
              UNION
              SELECT thread_id FROM pending_turn_items
              UNION
              SELECT parent_id AS thread_id FROM active_child_counts
              UNION
              SELECT parent_id AS thread_id FROM waking_subagents WHERE waking_cnt > 0
              UNION
              SELECT thread_id FROM pending_outbox_turns
              UNION
              SELECT thread_id FROM pending_bg_tasks
              UNION
              SELECT t.thread_id
              FROM orchestration_v2_projection_threads t
              WHERE t.deleted_at IS NULL AND t.archived_at IS NULL
                AND json_type(t.payload_json, '$.pullRequests') = 'array'
                AND EXISTS (
                  SELECT 1 FROM json_each(t.payload_json, '$.pullRequests') pr
                  WHERE json_extract(pr.value, '$.watch') IS NOT NULL
                    AND COALESCE(json_extract(pr.value, '$.source'), '') != 'stack-dismissed'
                )
              {held_sql}
              UNION
              -- Plus the 40 most recently updated top-level threads (for recent done + idle search)
              SELECT thread_id FROM (
                SELECT t.thread_id
                FROM orchestration_v2_projection_threads t
                WHERE t.deleted_at IS NULL AND t.archived_at IS NULL
                  {top_level_thread_sql}
                ORDER BY t.updated_at DESC
                LIMIT 40
              )
            )
            SELECT
              t.thread_id,
              COALESCE(p.title, '') AS project,
              t.title,
              t.default_provider,
              t.updated_at,
              (SELECT r.status FROM orchestration_v2_projection_runs r
               WHERE r.thread_id = t.thread_id AND {run_filter_sql}
               ORDER BY r.ordinal DESC, r.run_id DESC LIMIT 1) AS run_status,
              (SELECT r.requested_at FROM orchestration_v2_projection_runs r
               WHERE r.thread_id = t.thread_id AND {run_filter_sql}
               ORDER BY r.ordinal DESC, r.run_id DESC LIMIT 1) AS run_created,
              (SELECT r.completed_at FROM orchestration_v2_projection_runs r
               WHERE r.thread_id = t.thread_id AND {run_filter_sql}
               ORDER BY r.ordinal DESC, r.run_id DESC LIMIT 1) AS run_completed,
              {run_bg_wake_sql}
              {run_stop_sql}
              COALESCE(prc.cnt, 0) AS pending_reqs,
              COALESCE(prc.child_cnt, 0) AS pending_child_reqs,
              COALESCE(prc.cmd_cnt, 0) AS pending_cmd_reqs,
              COALESCE(prc.input_cnt, 0) AS pending_input_reqs,
              prc.pending_since AS pending_since,
              prc.req_ids AS pending_req_ids,
              COALESCE(pti.secret_cnt, 0) AS pending_secret_items,
              COALESCE(pti.link_cnt, 0) AS pending_link_items,
              COALESCE(pti.child_item_cnt, 0) AS pending_child_items,
              pti.item_since AS pending_item_since,
              pti.item_ids AS pending_item_ids,
              COALESCE(acc.cnt, 0) AS active_children,
              COALESCE(ws.waking_cnt, 0) AS waking_children,
              ws.latest_sub_completed AS latest_sub_completed,
              COALESCE(pot.cnt, 0) AS pending_outbox,
              COALESCE(pbg.holding_bg_cnt, 0) AS pending_bg,
              COALESCE(pbg.monitor_bg_cnt, 0) AS monitor_bg,
              COALESCE(pbg.user_action_bg_cnt, 0) AS user_action_bg,
              COALESCE(pbg.child_user_action_cnt, 0) AS child_user_action_bg,
              pbg.user_action_since AS user_action_since,
              pbg.user_action_ids AS user_action_ids,
              json_extract(t.payload_json, '$.pullRequests') AS pull_requests_json,
              json_extract(t.payload_json, '$.settledAt') AS settled_at
            FROM candidate_ids cid
            JOIN orchestration_v2_projection_threads t ON t.thread_id = cid.thread_id
            LEFT JOIN projection_projects p ON p.project_id = t.project_id
            LEFT JOIN pending_req_counts prc ON prc.thread_id = t.thread_id
            LEFT JOIN pending_turn_items pti ON pti.thread_id = t.thread_id
            LEFT JOIN active_child_counts acc ON acc.parent_id = t.thread_id
            LEFT JOIN waking_subagents ws ON ws.parent_id = t.thread_id
            LEFT JOIN pending_outbox_turns pot ON pot.thread_id = t.thread_id
            LEFT JOIN pending_bg_tasks pbg ON pbg.thread_id = t.thread_id
            WHERE t.deleted_at IS NULL AND t.archived_at IS NULL
              {top_level_thread_sql}
            ORDER BY t.updated_at DESC
            """,
            held_ids,
        ).fetchall()
        conn.close()
    except Exception:
        return [], False

    done_window = COLD_START_DONE_WINDOW_SEC if is_cold_start else DONE_RECENT_WINDOW_SEC
    min_done_ts = now - done_window
    if boot_ts > 0:
        min_done_ts = max(min_done_ts, boot_ts - COLD_START_DONE_WINDOW_SEC)
    unacked_done_count = 0
    idle_t3_count = 0

    for r in rows:
        aid = f"t3:{r['thread_id']}"
        run_status = (r["run_status"] or "").lower()
        pending_reqs = int(r["pending_reqs"] or 0)
        pending_child_reqs = int(r["pending_child_reqs"] or 0)
        pending_cmd_reqs = int(r["pending_cmd_reqs"] or 0)
        pending_input_reqs = int(r["pending_input_reqs"] or 0)
        pending_secret_items = int(r["pending_secret_items"] or 0)
        pending_link_items = int(r["pending_link_items"] or 0)
        pending_child_items = int(r["pending_child_items"] or 0)
        pending_item_since_ts = parse_iso(r["pending_item_since"])
        active_children = int(r["active_children"] or 0)
        waking_children = int(r["waking_children"] or 0)
        pending_outbox = int(r["pending_outbox"] or 0)
        pending_bg = int(r["pending_bg"] or 0)
        prior = prior_map.get(aid, {})
        released_at = now if prior.get("held") else float(prior.get("released_at") or 0)
        released = run_status == "completed" and (now - released_at) < DONE_RECENT_WINDOW_SEC
        held = False
        monitor_bg = int(r["monitor_bg"] or 0)
        latest_run_bg_wake = bool(r["latest_run_bg_wake"])
        if latest_run_bg_wake and monitor_bg > 0:
            pending_bg += monitor_bg
        # Count pull request watches holding completion (mirrors T3's pullRequestWatchTasks)
        pr_watch_cnt = 0
        if r["pull_requests_json"]:
            try:
                prs = json.loads(r["pull_requests_json"])
                if isinstance(prs, list):
                    for pr in prs:
                        if not isinstance(pr, dict) or pr.get("watch") is None:
                            continue
                        if pr.get("source") == "stack-dismissed":
                            continue
                        w = pr.get("watch") if isinstance(pr.get("watch"), dict) else {}
                        snap_state = (pr.get("snapshot") or {}).get("state") if isinstance(pr.get("snapshot"), dict) else None
                        if not (w.get("checksPending") is False and w.get("until") != "merged" and snap_state != "merged"):
                            pr_watch_cnt += 1
            except Exception:
                pass
        pending_bg += pr_watch_cnt

        user_action_bg = int(r["user_action_bg"] or 0)
        child_user_action_bg = int(r["child_user_action_bg"] or 0)
        user_action_since_ts = parse_iso(r["user_action_since"])
        user_action_ids = str(r["user_action_ids"] or "")
        latest_sub_completed_ts = parse_iso(r["latest_sub_completed"])
        updated_ts = parse_iso(r["updated_at"])
        run_completed_ts = parse_iso(r["run_completed"])
        completed_ts = run_completed_ts or updated_ts
        created_ts = parse_iso(r["run_created"]) or updated_ts
        pending_since_ts = parse_iso(r["pending_since"])
        settled = bool(r["settled_at"])

        proj = r["project"] if r["project"] and r["project"] != "No project" else ""
        status = ""
        detail = proj
        ref_ts = updated_ts
        event_ts = 0.0
        episode_key = ""

        # A subagent finished after the parent's last completed run, or its completion is still being delivered
        # to wake the parent; keep the parent in 'working' so it never flashes 'done' mid-handoff.
        recent_sub_handoff = (
            latest_sub_completed_ts > 0
            and run_status == "completed"
            and (not run_completed_ts or latest_sub_completed_ts > run_completed_ts + 0.01)
            and -2.0 <= (now - latest_sub_completed_ts) < 30.0
        )
        sub_waking = (waking_children > 0) or (pending_outbox > 0) or recent_sub_handoff

        pending_turn_items_total = pending_secret_items + pending_link_items
        if pending_reqs > 0 or pending_turn_items_total > 0 or user_action_bg > 0:
            status = "waiting"
            # Asking after its run completed is a hold too: what follows is news, even if this was looked at
            held = run_status == "completed"
            wait_ids: list[str] = []
            for rid in str(r["pending_req_ids"] or "").split(","):
                if rid.strip():
                    wait_ids.append(f"req:{rid.strip()}")
            for tid_item in str(r["pending_item_ids"] or "").split(","):
                if tid_item.strip():
                    wait_ids.append(f"ti:{tid_item.strip()}")
            for uid in user_action_ids.split(","):
                if uid.strip():
                    wait_ids.append(f"bg:{uid.strip()}")
            wait_ids = sorted(set(wait_ids))
            episode_key = f"wait:{','.join(wait_ids)}" if wait_ids else ""
            if pending_reqs > 0:
                from_child = pending_child_reqs >= pending_reqs
                if pending_input_reqs > 0 and pending_cmd_reqs == 0:
                    detail = "Subagent needs your answer" if from_child else "Needs your answer"
                elif from_child:
                    detail = "Subagent needs approval"
                else:
                    detail = f"{pending_reqs} pending approval"
                ref_ts = pending_since_ts or updated_ts
                # Set-based episode_key drives exact add/shrink transitions when IDs exist
                event_ts = 0.0 if episode_key else ref_ts
            elif pending_turn_items_total > 0:
                from_child_it = pending_child_items >= pending_turn_items_total
                if pending_secret_items > 0:
                    detail = "Subagent needs secret" if from_child_it else "Needs secret"
                else:
                    detail = "Subagent needs link confirmation" if from_child_it else "Needs link confirmation"
                ref_ts = pending_item_since_ts or updated_ts
                event_ts = 0.0 if episode_key else ref_ts
            else:
                from_child_bg = child_user_action_bg >= user_action_bg
                detail = "Subagent needs your action" if from_child_bg else "Needs your action"
                ref_ts = user_action_since_ts or updated_ts
                event_ts = 0.0 if episode_key else user_action_since_ts
        elif run_status in ("running", "starting", "preparing", "queued", "waiting"):
            status = "working"
            if active_children > 0:
                sub_lbl = f"waiting on {active_children} subagent{'s' if active_children != 1 else ''}"
                detail = f"{proj} · {sub_lbl}" if proj else sub_lbl
            else:
                detail = proj or r["default_provider"] or ""
            ref_ts = created_ts
        elif run_status in ("error", "failed"):
            # Never park a failed run as waiting on background work / PR watches
            if not settled and (now - (run_completed_ts or created_ts)) < 2 * 3600:
                status = "error"
                detail = f"{proj} · Run failed" if proj else "Run failed"
                ref_ts = run_completed_ts or created_ts
                event_ts = ref_ts
            else:
                if idle_t3_count >= 30:
                    continue
                idle_t3_count += 1
                status = "idle"
                detail = proj
                ref_ts = run_completed_ts or created_ts or updated_ts
        elif active_children > 0:
            # Parent turn ended while waiting on live delegated children, so it is still active.
            status = "working"
            held = True
            sub_lbl = f"waiting on {active_children} subagent{'s' if active_children != 1 else ''}"
            detail = f"{proj} · {sub_lbl}" if proj else sub_lbl
            ref_ts = completed_ts or updated_ts
        elif pending_bg > 0 and run_status == "completed":
            # Turn ended while reactively awaiting background commands, timers, or native tasks.
            status = "working"
            held = True
            bg_lbl = f"waiting on {pending_bg} background task{'s' if pending_bg != 1 else ''}"
            detail = f"{proj} · {bg_lbl}" if proj else bg_lbl
            ref_ts = completed_ts or updated_ts
        elif sub_waking:
            status = "working"
            held = True
            sub_lbl = "waking after subagent"
            detail = f"{proj} · {sub_lbl}" if proj else sub_lbl
            ref_ts = latest_sub_completed_ts or completed_ts or updated_ts
        elif (
            run_status == "completed"
            and not settled
            and (completed_ts > min_done_ts or released)
            and not r["latest_run_stopped"]
        ):
            status = "done"
            detail = proj
            # The wait can outlast the run by hours, so a released hold finishes now, not when the run did
            ref_ts = released_at if released else completed_ts
            event_ts = ref_ts
        else:
            # Keep recent completed/idle T3 threads in idle so Swarmbar search can jump to them
            if idle_t3_count >= 30:
                continue
            idle_t3_count += 1
            status = "idle"
            detail = proj
            ref_ts = completed_ts or updated_ts

        agents.append(
            {
                "id": aid,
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
                "eventTs": event_ts,
                "episodeKey": episode_key,
                "held": held,
                "releasedAt": released_at if status == "done" and released else 0.0,
            }
        )
    return agents, True


def collect_t3_agents(
    t3_win: dict[str, Any],
    now: float,
    acked_map: dict[str, float],
    is_cold_start: bool = False,
) -> list[dict[str, Any]]:
    agents, _ = _collect_t3_agents(t3_win, now, acked_map, is_cold_start=is_cold_start)
    return agents


def _collect_herdr_agents(herdr_win: dict[str, Any], now: float) -> tuple[list[dict[str, Any]], bool]:
    try:
        out = subprocess.check_output(
            ["hd-talk", "list"], text=True, stderr=subprocess.DEVNULL, timeout=0.9
        )
    except FileNotFoundError:
        return [], True
    except Exception:
        return [], False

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
        elif raw_status == "done":
            status = "done"
            detail = f"Herdr · {pane}"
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
                "updatedAt": 0.0,
                "eventTs": 0.0,
            }
        )
    return agents, True


def collect_herdr_agents(herdr_win: dict[str, Any], now: float) -> list[dict[str, Any]]:
    agents, _ = _collect_herdr_agents(herdr_win, now)
    return agents


# State machine and ADHD nudge engine

STATUS_ORDER = {"waiting": 0, "error": 1, "working": 2, "done": 3, "idle": 4}


def _collect_all_raw(
    now: float,
    acked_map: dict[str, float],
    is_cold_start: bool,
    prev_map: dict[str, Any] | None = None,
    boot_ts: float = 0.0,
    prev_poll_ts: float = 0.0,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, bool], str, str]:
    clients, active_addr, active_title, hypr_ok = get_hypr_clients()
    children, info = scan_proc_tree()
    live_pids = set(info.keys())
    hooks = load_hooks(now, live_pids=live_pids)

    term_agents, special_wins = collect_terminal_agents(
        clients, children, info, hooks, now, prev_map=prev_map, prev_poll_ts=prev_poll_ts
    )
    t3_agents, t3_ok = _collect_t3_agents(
        special_wins["t3"], now, acked_map, is_cold_start=is_cold_start, boot_ts=boot_ts, prev_map=prev_map
    )
    herdr_agents, herdr_ok = _collect_herdr_agents(special_wins["herdr"], now)

    by_source = {
        "terminal": term_agents,
        "t3": t3_agents,
        "herdr": herdr_agents,
    }
    source_ok = {
        "terminal": hypr_ok,
        "t3": t3_ok,
        "herdr": herdr_ok,
    }
    return by_source, source_ok, active_addr, active_title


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

    collected_at = time.time()
    pre_acked = load_acked(collected_at)
    is_cold_start = not STATE_FILE.exists()
    pre_state = load_state() if not is_cold_start else {}
    pre_prev_map: dict[str, Any] = pre_state.get("agents", {}) if isinstance(pre_state, dict) else {}
    pre_boot_ts = float(pre_state.get("boot_ts", 0) or 0) if isinstance(pre_state, dict) else 0.0
    pre_poll_ts = float(pre_state.get("last_commit_at", 0) or 0) if isinstance(pre_state, dict) else 0.0

    # Collect external sources outside the state lock so I/O never blocks ack/focus
    try:
        collected = _collect_all_raw(collected_at, pre_acked, is_cold_start, pre_prev_map, pre_boot_ts, pre_poll_ts)
    except TypeError:
        collected = _collect_all_raw(collected_at, pre_acked, is_cold_start)  # type: ignore[call-arg]
    if len(collected) == 4:
        by_source, source_ok, active_addr, active_title = collected
    else:
        flat_agents, active_addr, active_title = collected  # type: ignore[misc]
        by_source = {"terminal": [], "t3": [], "herdr": []}
        for item in flat_agents:
            by_source.setdefault(item.get("source", "terminal"), []).append(item)
        source_ok = {k: True for k in by_source}

    with state_lock():
        now = time.time()
        state = load_state()
        stale_commit = emit_nudges and collected_at < float(state.get("last_commit_at", 0) or 0)
        acked_map = load_acked(now)
        acked_dirty = False
        prev_map: dict[str, Any] = state.get("agents", {})
        cached_by_source: dict[str, list[dict[str, Any]]] = state.get("last_source_agents", {})
        cached_source_ts: dict[str, float] = state.get("last_source_ts", {})

        # Retain last healthy collection briefly (up to 30s) on a transient failure; expire after 30s
        raw_agents: list[dict[str, Any]] = []
        next_source_cache: dict[str, list[dict[str, Any]]] = {}
        next_source_ts: dict[str, float] = {}
        for src in ("terminal", "t3", "herdr"):
            if source_ok.get(src, True):
                src_rows = [dict(a) for a in by_source.get(src, [])]
                next_source_cache[src] = [dict(a) for a in src_rows]
                next_source_ts[src] = now
                raw_agents.extend(src_rows)
            else:
                last_ok_ts = float(cached_source_ts.get(src, 0) or 0)
                if last_ok_ts > 0 and (now - last_ok_ts) < 30.0:
                    preserved = [dict(a) for a in cached_by_source.get(src, [])]
                    next_source_cache[src] = [dict(a) for a in preserved]
                    next_source_ts[src] = last_ok_ts
                    raw_agents.extend(preserved)
                else:
                    next_source_cache[src] = []
                    next_source_ts[src] = 0.0

        # Precompute unique T3 title matches so ambiguous titles never auto-ack the wrong thread
        t3_match_ids: list[str] = []
        if active_addr and active_title:
            for a in raw_agents:
                if (
                    a["source"] == "t3"
                    and a.get("address") == active_addr
                    and title_matches_window(a.get("title", ""), active_title, a.get("project", ""))
                ):
                    t3_match_ids.append(a["id"])
        unique_t3_viewing_id = t3_match_ids[0] if len(t3_match_ids) == 1 else ""

        new_map: dict[str, Any] = {}
        nudges: list[dict[str, Any]] = []
        warm_state = ("last_commit_at" in state) and not stale_commit

        for a in raw_agents:
            aid = a["id"]
            st = a["status"]
            prev = prev_map.get(aid, {})
            prev_st = prev.get("status", "")
            status_since = float(prev.get("status_since", 0) or 0)
            prev_event_ts = float(prev.get("event_ts", 0) or 0)
            prev_episode_key = str(prev.get("episode_key", "") or "")
            last_nudged = float(prev.get("last_nudged", 0) or 0)
            renudge_count = int(prev.get("renudge_count", 0) or 0)
            acked_status = prev.get("acked_status", "")
            acked_at = max(float(prev.get("acked_at", 0) or 0), float(acked_map.get(aid, 0) or 0))
            live_alert = bool(prev.get("live_alert", False))

            if a["source"] == "terminal" and prev_st == "working" and st == "idle" and not a.get("suppressIdleDone"):
                st = "done"
                a["status"] = "done"

            if (
                a["source"] == "terminal"
                and prev_st == "done"
                and st == "idle"
                and acked_status != "done"
                and acked_at < status_since
                and (now - status_since) < DONE_RECENT_WINDOW_SEC
            ):
                st = "done"
                a["status"] = "done"

            # Real episode timestamp (T3 pending_since / completed_at / error_at, or hook ts); 0 for synthetic/un-timestamped
            has_explicit_event_ts = "eventTs" in a
            event_ts = float(a.get("eventTs", 0) or 0)
            if not has_explicit_event_ts and a["source"] == "t3" and st in ("waiting", "done", "error") and a.get("updatedAt"):
                event_ts = float(a["updatedAt"])
            episode_key = str(a.get("episodeKey", "") or "")
            episode_key_changed = False
            if episode_key and prev_episode_key and episode_key != prev_episode_key:
                set_prefixes = ("wait:", "bg_ua:")
                ep_pfx = next((p for p in set_prefixes if episode_key.startswith(p)), "")
                prev_pfx = next((p for p in set_prefixes if prev_episode_key.startswith(p)), "")
                if ep_pfx and ep_pfx == prev_pfx:
                    new_ids = {x for x in episode_key[len(ep_pfx):].split(",") if x}
                    old_ids = {x for x in prev_episode_key[len(prev_pfx):].split(",") if x}
                    # Resolving one of several waiting requests/tasks shrinks the set; only a newly added ID is a new episode
                    episode_key_changed = bool(new_ids - old_ids)
                else:
                    episode_key_changed = True

            same_status_new_episode = (
                bool(prev_st)
                and st == prev_st
                and st in ("waiting", "done", "error")
                and (
                    (
                        event_ts > 0
                        and (
                            (prev_event_ts > 0 and event_ts > prev_event_ts + 1.0)
                            or (prev_event_ts == 0 and event_ts > max(status_since, acked_at) + 1.0)
                        )
                    )
                    or episode_key_changed
                )
            )

            prev_status_since = status_since
            updated_at_val = float(a.get("updatedAt", 0) or 0)
            stale_repromote = (
                prev_st == "idle"
                and st == "done"
                and not same_status_new_episode
                and updated_at_val > 0
                and updated_at_val <= prev_status_since + 1.0
            )
            resurfaced_acked = (
                bool(prev_st)
                and st != prev_st
                and st in ("done", "error")
                and event_ts > 0
                and acked_at >= event_ts
            )
            untimed_acked_return = (
                (not prev_st)
                and event_ts == 0
                and updated_at_val == 0
                and acked_at > 0
                and st in ("done", "waiting", "error")
            )
            if st != prev_st or not status_since or same_status_new_episode:
                if same_status_new_episode:
                    status_since = max(event_ts, now)
                    acked_status = ""
                    acked_at = 0.0
                    if acked_map.get(aid, 0.0) < status_since and aid in acked_map:
                        del acked_map[aid]
                        acked_dirty = True
                elif untimed_acked_return:
                    status_since = acked_at
                    acked_status = st
                elif stale_repromote or resurfaced_acked:
                    status_since = event_ts if event_ts > 0 else (prev_status_since or now)
                elif not prev_st and updated_at_val:
                    status_since = updated_at_val
                else:
                    status_since = now
                last_nudged = 0.0
                renudge_count = 0
                if stale_repromote or resurfaced_acked or untimed_acked_return:
                    live_alert = False
                else:
                    live_alert = bool(prev_st and st in ("waiting", "done", "error")) or (st == "waiting")
                if st != acked_status and acked_at < status_since:
                    acked_status = ""
                    acked_at = 0.0
                    if aid in acked_map and acked_map[aid] < status_since:
                        del acked_map[aid]
                        acked_dirty = True

            # A persisted ack of the request that is still open: the saved ack only says when it was given, and
            # which status it was for went with the lost state
            if not prev_st and st == "waiting" and acked_at > 0 and acked_at >= status_since:
                acked_status = st

            # Auto-acknowledge when user is actively viewing that terminal or T3 thread
            t3_viewing = a["source"] == "t3" and aid == unique_t3_viewing_id
            term_viewing = (
                a["source"] == "terminal"
                and active_addr
                and a.get("address") == active_addr
                and not a.get("ambiguousAddress")
            )
            viewing = bool(term_viewing or t3_viewing)
            if (
                viewing
                and st in ("done", "waiting", "error")
                and (now - status_since) > 3.0
                and not stale_commit
            ):
                acked_status = st
                acked_at = now
                if acked_map.get(aid, 0.0) < now:
                    acked_map[aid] = now
                    acked_dirty = True

            # Persistent ack check: an ack recorded at or after status_since clears done/error
            is_acked = (acked_at >= status_since) and (acked_status == st or st in ("done", "error"))
            display_status = "idle" if (st in ("done", "error") and is_acked) else st
            a["status"] = display_status
            a["rawStatus"] = st
            a["acked"] = is_acked
            a["since"] = status_since
            a["age"] = fmt_age(now - status_since)

            fresh_unseen = (
                (not prev_st)
                and warm_state
                and st in ("waiting", "error", "done")
                and -2.0 <= (now - status_since) <= 30.0
                and not is_acked
            )
            if fresh_unseen and st in ("waiting", "done", "error"):
                live_alert = True

            if emit_nudges and not stale_commit and (prev_st or fresh_unseen):
                ws_tag = f"WS {a['workspace']}" if a.get("workspace") else a["source"].upper()
                kind_names = {"t3": "T3 Code", "omp": "OMP", "pi": "Pi", "agy": "Agy", "claude": "Claude", "codex": "Codex", "herdr": "Herdr"}
                kind_label = kind_names.get(a["kind"], a["kind"].capitalize())
                # A prompt answered after the turn ended brings the same finish back, which was announced before
                already_told = (
                    prev_st == "waiting"
                    and not same_status_new_episode
                    and event_ts > 0
                    and event_ts <= float(prev.get("done_event_ts", 0) or 0) + 1.0
                )
                fresh_idle_done = (
                    st == "done"
                    and prev_st == "idle"
                    and (
                        updated_at_val > prev_status_since + 1.0
                        or (a["source"] == "herdr" and updated_at_val == 0)
                    )
                )
                if st == "waiting" and (prev_st != "waiting" or same_status_new_episode or fresh_unseen) and not viewing:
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
                elif st == "error" and (prev_st != "error" or same_status_new_episode or fresh_unseen) and not viewing:
                    nudges.append(
                        {
                            "appName": kind_label,
                            "summary": a["title"][:60],
                            "body": f"{a['detail'] or 'Run failed'} · {ws_tag}",
                            "kind": "error",
                            "timeoutMs": 9500,
                            "agentId": aid,
                        }
                    )
                    last_nudged = now
                elif (
                    st == "done"
                    and (prev_st in ("working", "waiting", "error") or fresh_idle_done or same_status_new_episode or fresh_unseen)
                    and not is_acked
                    and not viewing
                    and not already_told
                ):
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
                    and not viewing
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
                "kind": a.get("kind", ""),
                "agentPid": int(a.get("agentPid") or 0),
                "session": a.get("sessionKey", ""),
                "unbound": bool(a.get("unbound")),
                "held": bool(a.get("held")),
                "released_at": float(a.get("releasedAt") or 0),
                "status": st,
                "status_since": status_since,
                "event_ts": event_ts,
                "episode_key": episode_key,
                "last_nudged": last_nudged,
                "renudge_count": renudge_count,
                "acked_status": acked_status,
                "acked_at": acked_at,
                "live_alert": live_alert,
                "done_event_ts": event_ts if st == "done" else float(prev.get("done_event_ts", 0) or 0),
                "done_shown_at": status_since if st == "done" else float(prev.get("done_shown_at", 0) or 0),
            }

        raw_agents.sort(
            key=lambda x: (STATUS_ORDER.get(x["status"], 9), -float(x.get("since", 0)))
        )

        counts = {"waiting": 0, "error": 0, "done": 0, "working": 0, "idle": 0, "total": len(raw_agents)}
        for a in raw_agents:
            s = a["status"]
            if s in counts:
                counts[s] += 1

        if emit_nudges and not stale_commit:
            prev_counts = state.get("last_counts", {})
            if not float(state.get("boot_ts", 0) or 0):
                state["boot_ts"] = collected_at
            state["agents"] = new_map
            state["last_counts"] = counts
            state["last_source_agents"] = next_source_cache
            state["last_source_ts"] = next_source_ts
            state["last_commit_at"] = collected_at
            save_state(state)
            if acked_dirty:
                save_acked(acked_map, now)
            if prev_counts != counts:
                signal_waybar()
        elif acked_dirty and not stale_commit:
            save_acked(acked_map, now)

    return {
        "counts": counts,
        "agents": raw_agents,
        "nudges": nudges,
        "ts": now,
    }


# CLI commands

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

    lines = [html.escape(f"{working} running · {urgent} needs you · {done} ready")]
    shown = [a for a in agents if a["status"] != "idle"][:6]
    if shown:
        lines.append("")
        badge = {"waiting": "!", "error": "×", "done": "✓", "working": "●"}
        for a in shown:
            ws = f"WS{a['workspace']}" if a.get("workspace") else a["source"]
            lines.append(html.escape(f"{badge.get(a['status'], '·')} {a['title'][:38]}  ({ws} · {a['age']})"))

    print(json.dumps({"text": text, "tooltip": "\n".join(lines), "class": cls}, ensure_ascii=False))


def _dispatch_hypr_ok(cmd: list[str]) -> bool:
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=1.5)
        return r.returncode == 0 and r.stdout.strip().lower().startswith("ok")
    except Exception:
        return False


def _find_t3_bin() -> str:
    candidates = [
        os.environ.get("SWARMBAR_T3_BIN", "").strip(),
        "/opt/t3code-bin/t3code",
        shutil.which("t3code") or "",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""


def cmd_focus(agent_id: str) -> None:
    if os.environ.get("SWARMBAR_FIXTURE", "").strip():
        return

    snap = build_snapshot(emit_nudges=False)
    target = next((a for a in snap["agents"] if a["id"] == agent_id), None)
    if not target:
        sys.exit(1)

    dispatched = False
    # 1. Switch workspace and focus exact Hyprland window (supports Hyprland Lua and classic syntax)
    addr = target.get("address") or ""
    ws = int(target.get("workspace") or 0)
    if addr:
        dispatched = _dispatch_hypr_ok(
            ["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "address:{addr}" }})']
        ) or _dispatch_hypr_ok(["hyprctl", "dispatch", "focuswindow", f"address:{addr}"])
    elif ws > 0:
        dispatched = _dispatch_hypr_ok(
            ["hyprctl", "dispatch", f"hl.dsp.focus({{ workspace = {ws} }})"]
        ) or _dispatch_hypr_ok(["hyprctl", "dispatch", "workspace", str(ws)])

    # 2. For T3 Code threads, deep-link directly into that exact thread (required to consider jump successful)
    if target.get("source") == "t3" and target.get("threadId"):
        t3_dispatched = False
        env_id = get_t3_env_id()
        t3_bin = _find_t3_bin()
        if env_id and t3_bin:
            url = f"t3code://threads/{env_id}/{target['threadId']}"
            clean_env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"}
            try:
                subprocess.Popen(
                    [t3_bin, url],
                    env=clean_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                t3_dispatched = True
            except Exception:
                pass
        dispatched = t3_dispatched

    if not dispatched:
        sys.exit(1)

    # Looking at a row with nothing to report yet must not count as having seen its result
    if (target.get("rawStatus") or target.get("status")) not in ("waiting", "done", "error"):
        return
    now = time.time()
    with state_lock():
        state = load_state()
        acked_map = load_acked(now)
        entry = state.get("agents", {}).get(agent_id)
        if entry:
            entry["acked_status"] = entry.get("status", "")
            entry["acked_at"] = now
            save_state(state)
        acked_map[agent_id] = now
        save_acked(acked_map, now)
    signal_waybar()


def cmd_ack(agent_id: str) -> None:
    if os.environ.get("SWARMBAR_FIXTURE", "").strip():
        return
    now = time.time()
    with state_lock():
        state = load_state()
        entry = state.get("agents", {}).get(agent_id)
        if not entry:
            return
        acked_map = load_acked(now)
        entry["acked_status"] = entry.get("status", "")
        entry["acked_at"] = now
        save_state(state)
        acked_map[agent_id] = now
        save_acked(acked_map, now)
    signal_waybar()


def cmd_ack_all() -> None:
    if os.environ.get("SWARMBAR_FIXTURE", "").strip():
        return
    snap = build_snapshot(emit_nudges=False)
    now = time.time()
    with state_lock():
        state = load_state()
        acked_map = load_acked(now)
        agents_map = state.setdefault("agents", {})
        for a in snap["agents"]:
            aid = a["id"]
            st = a.get("rawStatus") or a.get("status")
            if st in ("waiting", "done", "error"):
                acked_map[aid] = now
                entry = agents_map.setdefault(aid, {"status": st, "status_since": a.get("since", now)})
                entry["acked_status"] = st
                entry["acked_at"] = now
        for aid, entry in agents_map.items():
            if entry.get("status") in ("waiting", "done", "error"):
                entry["acked_status"] = entry["status"]
                entry["acked_at"] = now
                acked_map[aid] = now
        save_state(state)
        save_acked(acked_map, now)
    signal_waybar()


def cmd_hook(event: str) -> None:
    """Fast, non-blocking hook handler for Claude Code, OMP, and custom agents."""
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
    waiting_tool = ""
    hook_tool = str(payload.get("tool_name") or "").strip()
    hook_agent_id = str(payload.get("agent_id") or payload.get("agentId") or "").strip()
    is_subagent_hook = bool(hook_agent_id)
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    from_request = ev == "permissionrequest"
    if ev in ("userpromptsubmit", "pretooluse", "posttooluse", "posttoolbatch", "working", "start"):
        status = "working"
        message = f"Running {hook_tool}" if hook_tool else "Working"
    elif from_request:
        status = "waiting"
        waiting_tool = hook_tool
        message = {
            "AskUserQuestion": "Claude has a question for you",
            "ExitPlanMode": "Claude's plan is ready for review",
        }.get(hook_tool, f"Claude needs your permission to use {hook_tool or 'a tool'}")
    elif ev in ("notification", "waiting", "permission"):
        ntype = (payload.get("notification_type") or "").lower()
        msg = (payload.get("message") or "").strip()
        # Claude fires idle_prompt after 60s of sitting idle at the prompt, which is not urgent.
        if ntype == "idle_prompt" or "waiting for your input" in msg.lower():
            status = "idle"
            message = ""
        elif ntype in ("", "permission_prompt", "elicitation_dialog", "elicitation_url_dialog", "agent_needs_input"):
            status = "waiting"
            message = msg or ("Permission needed" if "perm" in ntype else "Needs your input")
            waiting_tool = hook_tool
            if not waiting_tool and msg:
                tm = re.search(r"\bto use ([A-Za-z0-9_.-]+)", msg)
                if tm:
                    waiting_tool = tm.group(1)
        else:
            # Informational notifications (auth_success, agent_completed, elicitation_complete, quota_auto_resume_*, etc.)
            # must not turn the session into a sticky Needs-input state.
            return
    elif ev in ("stop", "done", "finished"):
        status = "done"
        message = ""
    elif ev == "stopfailure":  # sent instead of Stop when the turn dies on an API error
        if is_subagent_hook:
            return
        status = "error"
        message = str(payload.get("last_assistant_message") or payload.get("error") or "Run failed")

    ancestors: list[int] = []
    agent_pid = 0
    cur = os.getpid()
    for _ in range(8):
        try:
            st = Path(f"/proc/{cur}/stat").read_text(errors="ignore")
            rp = st.rfind(")")
            comm = st[st.find("(") + 1 : rp].lower()
            ppid = int(st[rp + 2 :].split()[1])
            if cur != os.getpid() and not agent_pid and comm in ("claude", "omp", "codex", "opencode", "agy", "agy2", "pi", "gemini"):
                agent_pid = cur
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
        "waiting_tool": waiting_tool[:64],
        "waiting_agent_id": hook_agent_id[:64] if status == "waiting" else "",
        "from_request": from_request,
        "shell_digest": _shell_digest(str(tool_input.get("command") or "")) if from_request and hook_tool == "Bash" else "",
        "transcript_path": str(payload.get("transcript_path") or ""),
        # Their answers come back inside the input, so it cannot be compared for these two
        "asked_input": _input_digest(tool_input) if from_request and hook_tool not in ("AskUserQuestion", "ExitPlanMode") else "",
        "cwd": cwd,
        "pid": os.getppid(),
        "agent_pid": agent_pid,
        "ancestors": ancestors,
        "ts": 0.0,
    }
    target = HOOKS_DIR / f"{safe_id}.json"
    lock_path = HOOKS_DIR / f".{safe_id}.lock"
    import fcntl
    wrote = False
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            now_ts = time.time()
            rec["ts"] = now_ts
            prev: dict[str, Any] = {}
            try:
                if target.exists():
                    prev = json.loads(target.read_text(encoding="utf-8"))
                    if float(prev.get("ts", 0)) > now_ts:
                        return
                    if prev.get("status") == "waiting":
                        subagent_asked = bool(prev.get("waiting_agent_id"))
                        # The delayed Notification lacks agent_id, so it must not replace the request
                        if ev == "notification" and status == "waiting" and prev.get("from_request"):
                            return
                        # The main turn ending or idling leaves a background subagent's prompt open
                        if subagent_asked and not is_subagent_hook and (ev in ("stop", "stopfailure") or status == "idle"):
                            if ev in ("stop", "stopfailure"):
                                prev["main_over"] = {"status": status, "message": message[:120], "ts": now_ts}
                                _atomic_write_json(target, prev)
                            return
                    # Preserve an unread 'done' or 'error' record when Claude fires its 60s idle_prompt reminder
                    if (
                        ev in ("notification", "waiting", "permission")
                        and status == "idle"
                        and prev.get("status") in ("done", "error")
                        and (now_ts - float(prev.get("ts", 0))) < DONE_RECENT_WINDOW_SEC
                    ):
                        return
                    # Guard against PostToolUse overwriting finished/idle sessions (subagents) or unrelated pending prompts
                    if ev == "posttooluse":
                        prev_st = prev.get("status")
                        if is_subagent_hook and prev_st in ("done", "idle", "error"):
                            return
                        if prev_st == "waiting":
                            prev_wtool = str(prev.get("waiting_tool") or "").strip().lower()
                            prev_wagent = str(prev.get("waiting_agent_id") or "").strip()
                            if hook_agent_id != prev_wagent:
                                return
                            # Two calls of one tool can be asking at once: only the last one asked about clears it
                            if prev.get("asked_input") and _input_digest(tool_input) != prev["asked_input"]:
                                return
                            if is_subagent_hook:
                                # Subagent PostToolUse clears waiting only when it matches the exact awaited tool
                                if not prev_wtool or hook_tool.lower() != prev_wtool:
                                    return
                            elif prev_wtool and hook_tool.lower() != prev_wtool:
                                return
            except Exception:
                pass
            if ev == "posttoolbatch" and (
                prev.get("status") != "waiting" or str(prev.get("waiting_agent_id") or "") != hook_agent_id
            ):
                return
            # Background subagents keep reporting after the main turn is interrupted or has ended: their events
            # must not move the point the transcript is read from, nor bring a finished turn back to "working"
            # (The 60 s idle reminder is no new turn either, or it would hide an Esc from the transcript check.)
            keep_turn = is_subagent_hook or status == "idle"
            rec["turn_ts"] = float(prev.get("turn_ts") or prev.get("ts") or now_ts) if keep_turn else now_ts
            # When the prompt of this turn was submitted: turn_ts moves on to the stop, so only this says whether
            # a turn that is over began before or after a poll
            rec["prompt_ts"] = now_ts if ev == "userpromptsubmit" else float(prev.get("prompt_ts") or 0)
            # When this session last finished, kept through its next turn: a window that announced that finish
            # is matched to it by time, which the record's own timestamp stops answering once a new turn starts
            last_done = float(prev.get("last_done_ts") or (prev.get("ts") if prev.get("status") == "done" else 0) or 0)
            if status == "done":
                last_done = now_ts
            if is_subagent_hook:
                over = prev.get("main_over")
                if not over and prev.get("status") in ("done", "error"):
                    over = {"status": prev["status"], "message": prev.get("message", ""), "ts": prev.get("ts", now_ts)}
                if over:
                    rec["main_over"] = over
                    if ev in ("posttooluse", "posttoolbatch") and status == "working":
                        rec.update(status=over["status"], message=over.get("message", ""), ts=float(over["ts"]))
                        if over["status"] == "done":
                            last_done = float(over["ts"])
            rec["last_done_ts"] = last_done
            # When the session went on after a finish: a window that showed that finish was shown it before this
            resumed_ts = float(prev.get("resumed_ts") or 0)
            if prev.get("status") == "done" and rec["status"] != "done":
                resumed_ts = now_ts
            if resumed_ts:
                rec["resumed_ts"] = resumed_ts
            _atomic_write_json(target, rec)
            wrote = True
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
    if wrote:
        signal_waybar()


# T3 Code spawn discovery and background launch

SPAWN_SAFE_RE = re.compile(r"^[\w.:/@+=-]{1,200}$")
SPAWN_PROJECT_ID_RE = re.compile(r"^[\w.:@+=-]{1,200}$")
EFFORT_OPTION_IDS = ("effort", "reasoningEffort", "thought_level", "thinking")
BUILTIN_PROVIDER_DRIVERS = ("claudeAgent", "codex", "antigravity", "opencode")
DRIVER_LABELS = {
    "claudeAgent": "Claude",
    "codex": "Codex",
    "antigravity": "Antigravity",
    "opencode": "OpenCode",
    "acpRegistry": "ACP",
    "cursor": "Cursor",
    "grok": "Grok",
    "pi": "Pi",
    "kiro": "Kiro",
}
DRIVER_DEFAULT_EFFORT_ID = {
    "claudeAgent": "effort",
    "codex": "reasoningEffort",
    "antigravity": "thought_level",
}
DEFAULT_EFFORT_LEVELS = ["low", "medium", "high", "xhigh"]
UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")


def _find_t3_cli() -> tuple[list[str], dict[str, str]]:
    """Return (argv_prefix, extra_env) for the official t3 CLI, or ([], {})."""
    env_cli = os.environ.get("SWARMBAR_T3_CLI", "").strip()
    candidates = [
        env_cli,
        str(T3_HOME / "bin/t3"),
        shutil.which("t3") or "",
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return [c], {}

    t3_bin = _find_t3_bin()
    if t3_bin:
        asar_file = Path(t3_bin).resolve().parent / "resources/app.asar"
        if asar_file.is_file():
            return [t3_bin, str(asar_file / "apps/server/dist/bin.mjs")], {"ELECTRON_RUN_AS_NODE": "1"}
    return [], {}


def _t3_server_up() -> bool:
    try:
        data = json.loads(T3_RUNTIME_FILE.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
        return pid > 0 and Path(f"/proc/{pid}").exists()
    except Exception:
        return False


def _load_spawn_state() -> dict[str, Any]:
    try:
        d = json.loads(SPAWN_STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def _save_spawn_state(state: dict[str, Any]) -> None:
    try:
        PERSIST_DIR.mkdir(parents=True, exist_ok=True)
        _atomic_write_json(SPAWN_STATE_FILE, state)
    except Exception:
        pass


def _shorten_home(path_str: str) -> str:
    home = str(Path.home())
    if path_str == home:
        return "~"
    if path_str.startswith(home + "/"):
        return "~" + path_str[len(home):]
    return path_str


def _parse_manifest_models() -> tuple[dict[tuple[str, str], dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    """Return (models_by_driver_slug, effort_meta_by_driver_slug) from model-manifest.json."""
    models_map: dict[tuple[str, str], dict[str, Any]] = {}
    effort_map: dict[tuple[str, str], dict[str, Any]] = {}
    try:
        raw = json.loads(T3_MANIFEST_FILE.read_text(encoding="utf-8"))
        providers = raw.get("manifest", {}).get("providers", {})
        if not isinstance(providers, dict):
            return models_map, effort_map
        for driver, pinfo in providers.items():
            if not isinstance(pinfo, dict):
                continue
            profiles = pinfo.get("profiles") or {}
            for m in pinfo.get("models") or []:
                slug = str(m.get("slug") or m.get("id") or "").strip()
                if not slug:
                    continue
                models_map[(driver, slug)] = m
                prof_name = str(m.get("profile") or "")
                prof = profiles.get(prof_name) if isinstance(profiles, dict) else None
                descs = (prof or {}).get("capabilities", {}).get("optionDescriptors") or []
                for desc in descs:
                    oid = str(desc.get("id") or "")
                    if oid not in EFFORT_OPTION_IDS:
                        continue
                    injected = set(desc.get("promptInjectedValues") or [])
                    levels: list[str] = []
                    default_val = ""
                    for opt in desc.get("options") or []:
                        val = str(opt.get("id") or "").strip()
                        if not val or val in injected:
                            continue
                        levels.append(val)
                        if opt.get("isDefault") and not default_val:
                            default_val = val
                    if levels:
                        effort_map[(driver, slug)] = {
                            "id": oid,
                            "default": default_val or levels[0],
                            "levels": levels,
                        }
                        break
    except Exception:
        pass
    return models_map, effort_map


def _format_model_label(driver: str, slug: str, manifest_entry: dict[str, Any] | None) -> tuple[str, str]:
    """Return (label, sub) for display in the Swarmbar model chip and picker."""
    if manifest_entry and manifest_entry.get("name"):
        name = str(manifest_entry["name"]).strip()
        drv_word = DRIVER_LABELS.get(driver, "")
        if drv_word and name.lower().startswith(drv_word.lower() + " "):
            stripped = name[len(drv_word) + 1:].strip()
            if stripped:
                return stripped, ""
        return name, ""
    if "/" in slug:
        prefix, tail = slug.rsplit("/", 1)
        return tail.strip() or slug, prefix.strip()
    return slug, ""


def _extract_effort_from_options(opts_raw: Any) -> tuple[str, str]:
    """Extract (option_id, option_value) from a T3 modelSelection.options array or dict."""
    if isinstance(opts_raw, dict):
        for oid in EFFORT_OPTION_IDS:
            val = opts_raw.get(oid)
            if isinstance(val, str) and val.strip():
                return oid, val.strip()
    elif isinstance(opts_raw, list):
        for entry in opts_raw:
            if not isinstance(entry, dict):
                continue
            oid = str(entry.get("id") or "")
            val = entry.get("value")
            if oid in EFFORT_OPTION_IDS and isinstance(val, str) and val.strip():
                return oid, val.strip()
    return "", ""


def build_spawn_meta() -> dict[str, Any]:
    cli_cmd, _ = _find_t3_cli()
    if not cli_cmd:
        return {
            "version": 1,
            "available": False,
            "serverUp": False,
            "reason": "T3 Code CLI not found",
            "defaults": {"projectId": "", "modelKey": ""},
            "projects": [],
            "models": [],
        }
    if not T3_DB.exists():
        return {
            "version": 1,
            "available": False,
            "serverUp": False,
            "reason": "T3 Code database not found",
            "defaults": {"projectId": "", "modelKey": ""},
            "projects": [],
            "models": [],
        }

    server_up = _t3_server_up()
    spawn_state = _load_spawn_state()
    last_proj_id = str(spawn_state.get("projectId") or "")
    last_model_key = str(spawn_state.get("modelKey") or "")
    per_model_opts = spawn_state.get("perModel") if isinstance(spawn_state.get("perModel"), dict) else {}

    # Read settings.json (providerInstances, favorites, providerModelPreferences)
    settings: dict[str, Any] = {}
    try:
        loaded_settings = json.loads(T3_SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(loaded_settings, dict):
            settings = loaded_settings
    except Exception:
        settings = {}

    raw_instances = settings.get("providerInstances") if isinstance(settings.get("providerInstances"), dict) else {}
    enabled_instances: dict[str, dict[str, Any]] = {}
    driver_counts: dict[str, int] = {}
    for inst_id, cfg in raw_instances.items():
        if not isinstance(cfg, dict):
            continue
        # Missing 'enabled' key means enabled (how built-in codex is stored)
        if cfg.get("enabled") is False:
            continue
        driver = str(cfg.get("driver") or inst_id)
        disp = str(cfg.get("displayName") or "").strip() or DRIVER_LABELS.get(driver, inst_id)
        enabled_instances[inst_id] = {"driver": driver, "label": disp}
        driver_counts[driver] = driver_counts.get(driver, 0) + 1
    # Built-in drivers exist by default in T3 Code unless explicitly disabled in providerInstances
    for drv in BUILTIN_PROVIDER_DRIVERS:
        if drv not in raw_instances:
            enabled_instances[drv] = {"driver": drv, "label": DRIVER_LABELS.get(drv, drv)}
            driver_counts[drv] = driver_counts.get(drv, 0) + 1

    hidden_by_provider: dict[str, set[str]] = {}
    prefs = settings.get("providerModelPreferences") if isinstance(settings.get("providerModelPreferences"), dict) else {}
    for prov_key, pval in prefs.items():
        if isinstance(pval, dict) and isinstance(pval.get("hiddenModels"), list):
            hidden_by_provider[prov_key] = {str(x) for x in pval["hiddenModels"]}

    favorites_order: list[tuple[str, str]] = []
    favorites_set: set[tuple[str, str]] = set()
    raw_favorites = settings.get("favorites") if isinstance(settings.get("favorites"), list) else []
    for fav in raw_favorites:
        if not isinstance(fav, dict):
            continue
        p = str(fav.get("provider") or "").strip()
        m = str(fav.get("model") or "").strip()
        if p and m and m != "default" and p in enabled_instances and _valid_spawn_token(p) and _valid_spawn_token(m):
            driver = enabled_instances[p]["driver"]
            if m in hidden_by_provider.get(p, set()) or m in hidden_by_provider.get(driver, set()):
                continue
            pair = (p, m)
            if pair not in favorites_set:
                favorites_set.add(pair)
                favorites_order.append(pair)

    manifest_models, manifest_effort = _parse_manifest_models()

    import sqlite3
    projects: list[dict[str, Any]] = []
    recent_models: dict[tuple[str, str], dict[str, Any]] = {}
    now = time.time()
    cutoff_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 30 * 86400))

    try:
        conn = sqlite3.connect(f"file:{T3_DB}?mode=ro", uri=True, timeout=0.6)
        conn.row_factory = sqlite3.Row

        proj_rows = conn.execute(
            """
            SELECT
              p.project_id,
              p.title,
              p.workspace_root,
              MAX(CASE WHEN t.thread_id IS NOT NULL THEN t.created_at ELSE NULL END) AS last_created
            FROM projection_projects p
            LEFT JOIN orchestration_v2_projection_threads t
              ON t.project_id = p.project_id
             AND t.deleted_at IS NULL
             AND t.archived_at IS NULL
             AND json_extract(t.payload_json, '$.lineage.parentThreadId') IS NULL
            WHERE p.deleted_at IS NULL
            GROUP BY p.project_id
            ORDER BY last_created DESC NULLS LAST, p.title ASC
            """
        ).fetchall()

        scratch_id = ""
        for r in proj_rows:
            pid = str(r["project_id"])
            title = str(r["title"] or "").strip() or Path(str(r["workspace_root"] or "")).name or pid
            wroot = str(r["workspace_root"] or "")
            is_scratch = (title.lower() == "no project") or wroot.rstrip("/").endswith("/.t3/scratch")
            if is_scratch and not scratch_id:
                scratch_id = pid
            projects.append(
                {
                    "id": pid,
                    "title": "Scratch" if is_scratch else title,
                    "path": _shorten_home(wroot),
                    "scratch": is_scratch,
                    "lastUsedAt": int(parse_iso(r["last_created"])),
                }
            )

        # Rank projects: last-used in spawn.json first, then MAX(created_at) descending; cap at 40 (always keep scratch)
        projects.sort(key=lambda x: (0 if x["id"] == last_proj_id else 1, -x["lastUsedAt"], x["title"].lower()))
        if len(projects) > 40:
            kept = projects[:40]
            if scratch_id and not any(p["id"] == scratch_id for p in kept):
                sc = next((p for p in projects if p["id"] == scratch_id), None)
                if sc:
                    kept[-1] = sc
            projects = kept

        # Discover models from root threads created in the last 30 days, ranked by created_at DESC
        thread_rows = conn.execute(
            """
            SELECT
              COALESCE(t.provider_instance_id, t.default_provider) AS inst_id,
              json_extract(t.payload_json, '$.modelSelection.model') AS model_slug,
              json_extract(t.payload_json, '$.modelSelection.options') AS options_json,
              t.created_at
            FROM orchestration_v2_projection_threads t
            WHERE t.deleted_at IS NULL
              AND t.archived_at IS NULL
              AND json_extract(t.payload_json, '$.lineage.parentThreadId') IS NULL
              AND t.created_at >= ?
            ORDER BY t.created_at DESC
            """,
            (cutoff_iso,),
        ).fetchall()
        conn.close()

        for r in thread_rows:
            inst_id = str(r["inst_id"] or "").strip()
            slug = str(r["model_slug"] or "").strip()
            if (
                not inst_id
                or not slug
                or slug == "default"
                or inst_id not in enabled_instances
                or not _valid_spawn_token(inst_id)
                or not _valid_spawn_token(slug)
            ):
                continue
            driver = enabled_instances[inst_id]["driver"]
            if slug in hidden_by_provider.get(inst_id, set()) or slug in hidden_by_provider.get(driver, set()):
                continue
            pair = (inst_id, slug)
            created_ts = int(parse_iso(r["created_at"]))
            opt_id, opt_val = "", ""
            if r["options_json"]:
                try:
                    opt_id, opt_val = _extract_effort_from_options(json.loads(r["options_json"]))
                except Exception:
                    pass
            if pair not in recent_models:
                recent_models[pair] = {
                    "lastUsedAt": created_ts,
                    "effortId": opt_id,
                    "effortVal": opt_val,
                    "seenLevels": [opt_val] if opt_val else [],
                }
            else:
                if created_ts > recent_models[pair]["lastUsedAt"]:
                    recent_models[pair]["lastUsedAt"] = created_ts
                if opt_val and not recent_models[pair]["effortVal"]:
                    recent_models[pair]["effortId"] = opt_id
                    recent_models[pair]["effortVal"] = opt_val
                if opt_val and opt_val not in recent_models[pair]["seenLevels"]:
                    recent_models[pair]["seenLevels"].append(opt_val)
    except Exception:
        return {
            "version": 1,
            "available": False,
            "serverUp": server_up,
            "reason": "Could not read T3 Code database",
            "defaults": {"projectId": "", "modelKey": ""},
            "projects": [],
            "models": [],
        }

    # Build ordered model list: spawn.json last-used -> recent root threads by created_at -> unused favorites
    ordered_pairs: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()

    if "/" in last_model_key:
        lp, lm = last_model_key.split("/", 1)
        if (lp, lm) in recent_models or (lp, lm) in favorites_set:
            ordered_pairs.append((lp, lm))
            seen_pairs.add((lp, lm))

    for pair, _meta in sorted(recent_models.items(), key=lambda kv: -kv[1]["lastUsedAt"]):
        if pair not in seen_pairs:
            ordered_pairs.append(pair)
            seen_pairs.add(pair)

    for pair in favorites_order:
        if pair not in seen_pairs:
            ordered_pairs.append(pair)
            seen_pairs.add(pair)

    models_out: list[dict[str, Any]] = []
    for inst_id, slug in ordered_pairs[:24]:
        inst_info = enabled_instances[inst_id]
        driver = inst_info["driver"]
        key = f"{inst_id}/{slug}"
        m_entry = manifest_models.get((driver, slug))
        label, sub = _format_model_label(driver, slug, m_entry)
        hist = recent_models.get((inst_id, slug), {})
        m_eff = manifest_effort.get((driver, slug))

        saved_opts = per_model_opts.get(key) if isinstance(per_model_opts.get(key), dict) else {}
        saved_oid, saved_oval = _extract_effort_from_options(saved_opts)
        hist_oid = str(hist.get("effortId") or "")
        hist_oval = str(hist.get("effortVal") or "")

        effort_obj: dict[str, Any] | None = None
        if m_eff:
            levels = list(m_eff["levels"])
            for sv in hist.get("seenLevels") or []:
                if sv and sv not in levels:
                    levels.append(sv)
            val = saved_oval or hist_oval or m_eff["default"]
            if val and val not in levels:
                levels.append(val)
            effort_obj = {"id": m_eff["id"], "value": val, "levels": levels}
        elif saved_oid or hist_oid:
            oid = saved_oid or hist_oid or DRIVER_DEFAULT_EFFORT_ID.get(driver, "effort")
            val = saved_oval or hist_oval
            levels = list(DEFAULT_EFFORT_LEVELS)
            for sv in (hist.get("seenLevels") or []) + ([val] if val else []):
                if sv and sv not in levels:
                    levels.append(sv)
            effort_obj = {"id": oid, "value": val, "levels": levels}

        models_out.append(
            {
                "key": key,
                "provider": inst_id,
                "model": slug,
                "label": label,
                "sub": sub,
                "instance": inst_info["label"],
                "ambiguous": driver_counts.get(driver, 0) >= 2,
                "favorite": (inst_id, slug) in favorites_set,
                "effort": effort_obj,
            }
        )

    default_proj = ""
    if last_proj_id and any(p["id"] == last_proj_id for p in projects):
        default_proj = last_proj_id
    else:
        sc = next((p["id"] for p in projects if p["scratch"]), "")
        default_proj = sc or (projects[0]["id"] if projects else "")

    default_model = ""
    if last_model_key and any(m["key"] == last_model_key for m in models_out):
        default_model = last_model_key
    elif models_out:
        default_model = models_out[0]["key"]

    return {
        "version": 1,
        "available": True,
        "serverUp": server_up,
        "reason": "" if server_up else "T3 Code is not running",
        "defaults": {
            "projectId": default_proj,
            "modelKey": default_model,
        },
        "projects": projects,
        "models": models_out,
    }


def _valid_spawn_token(val: str) -> bool:
    return bool(val and not val.startswith("-") and SPAWN_SAFE_RE.match(val))


def _valid_project_id(val: str) -> bool:
    return bool(
        val
        and val not in (".", "..")
        and not val.startswith("-")
        and SPAWN_PROJECT_ID_RE.match(val)
    )


def _extract_thread_id(stdout_text: str) -> str:
    txt = (stdout_text or "").strip()
    if not txt:
        return ""
    for line in reversed(txt.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                for key in ("threadId", "id"):
                    if isinstance(obj.get(key), str) and obj[key].strip():
                        return obj[key].strip()
                th = obj.get("thread")
                if isinstance(th, dict):
                    for key in ("threadId", "id"):
                        if isinstance(th.get(key), str) and th[key].strip():
                            return th[key].strip()
        except Exception:
            pass
    m = UUID_RE.search(txt)
    return m.group(0) if m else ""


def _emit_spawn_result(obj: dict[str, Any], code: int) -> None:
    print(json.dumps(obj, ensure_ascii=False))
    sys.exit(code)


def cmd_spawn(payload_arg: str = "") -> None:
    raw = payload_arg
    if not raw:
        try:
            if not sys.stdin.isatty():
                line = sys.stdin.readline()
                if line and line.strip().startswith("{") and line.strip().endswith("}"):
                    raw = line
                else:
                    raw = line + sys.stdin.read()
        except Exception:
            raw = ""
    if not raw or not raw.strip():
        _emit_spawn_result({"ok": False, "code": "bad_request", "message": "Empty spawn payload"}, 1)

    try:
        req = json.loads(raw)
        if not isinstance(req, dict):
            raise ValueError("payload must be an object")
    except Exception as e:
        _emit_spawn_result({"ok": False, "code": "bad_request", "message": f"Invalid JSON: {e}"[:200]}, 1)

    project_id = str(req.get("projectId") or "").strip()
    provider = str(req.get("provider") or "").strip()
    model = str(req.get("model") or "").strip()
    prompt = str(req.get("prompt") or "").strip()
    project_title = str(req.get("projectTitle") or "").strip()
    options_in = req.get("options") if isinstance(req.get("options"), dict) else {}

    if not prompt:
        _emit_spawn_result({"ok": False, "code": "bad_request", "message": "Prompt is empty"}, 1)
    if not _valid_project_id(project_id):
        _emit_spawn_result({"ok": False, "code": "bad_request", "message": "Invalid project id"}, 1)
    if not _valid_spawn_token(provider) or not _valid_spawn_token(model):
        _emit_spawn_result({"ok": False, "code": "bad_request", "message": "Invalid provider or model"}, 1)

    option_args: list[str] = []
    clean_options: dict[str, str] = {}
    for k, v in options_in.items():
        ks = str(k or "").strip()
        vs = str(v or "").strip()
        if not ks or not vs:
            continue
        pair_str = f"{ks}={vs}"
        if not _valid_spawn_token(ks) or not _valid_spawn_token(vs) or not SPAWN_SAFE_RE.match(pair_str):
            _emit_spawn_result({"ok": False, "code": "bad_request", "message": f"Invalid option: {ks}"[:200]}, 1)
        option_args.extend(["--option", pair_str])
        clean_options[ks] = vs

    t0 = time.time()
    if os.environ.get("SWARMBAR_FIXTURE", "").strip():
        _emit_spawn_result(
            {
                "ok": True,
                "threadId": "demo-spawn-01",
                "agentId": "t3:demo-spawn-01",
                "projectTitle": project_title or "demo",
                "ms": int((time.time() - t0) * 1000),
            },
            0,
        )

    cli_cmd, extra_env = _find_t3_cli()
    if not cli_cmd:
        _emit_spawn_result({"ok": False, "code": "no_t3", "message": "T3 Code CLI not found"}, 1)
    if not _t3_server_up():
        _emit_spawn_result({"ok": False, "code": "server_down", "message": "T3 Code is not running"}, 1)

    cmd = [
        *cli_cmd,
        "thread",
        "start",
        "--json",
        "--generate-title",
        "--provider",
        provider,
        "--model",
        model,
        *option_args,
        project_id,
        "-",
    ]
    run_env = os.environ.copy()
    run_env.update(extra_env)

    try:
        proc = subprocess.run(
            cmd,
            input=prompt,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
            env=run_env,
        )
    except subprocess.TimeoutExpired:
        _emit_spawn_result({"ok": False, "code": "timeout", "message": "Timed out waiting for T3 Code"}, 1)
    except Exception as e:
        _emit_spawn_result({"ok": False, "code": "t3_error", "message": str(e)[:200]}, 1)

    if proc.returncode != 0:
        err_text = (proc.stderr or proc.stdout or "Failed to start thread").strip()
        first_line = err_text.splitlines()[0].strip()[:200] if err_text else "Failed to start thread"
        low = err_text.lower()
        err_code = "server_down" if ("no running t3 code server" in low or "econnrefused" in low) else "t3_error"
        _emit_spawn_result({"ok": False, "code": err_code, "message": first_line}, 1)

    tid = _extract_thread_id(proc.stdout)
    model_key = f"{provider}/{model}"
    st = _load_spawn_state()
    per_model = st.get("perModel") if isinstance(st.get("perModel"), dict) else {}
    if clean_options:
        per_model[model_key] = clean_options
    _save_spawn_state(
        {
            "version": 1,
            "projectId": project_id,
            "modelKey": model_key,
            "perModel": per_model,
            "at": int(time.time()),
        }
    )
    signal_waybar()

    _emit_spawn_result(
        {
            "ok": True,
            "threadId": tid,
            "agentId": f"t3:{tid}" if tid else "",
            "projectTitle": project_title,
            "ms": int((time.time() - t0) * 1000),
        },
        0,
    )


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
    elif cmd == "spawn-meta":
        print(json.dumps(build_spawn_meta(), ensure_ascii=False))
    elif cmd == "spawn":
        payload_arg = ""
        if len(sys.argv) >= 4 and sys.argv[2] == "--payload":
            payload_arg = sys.argv[3]
        elif len(sys.argv) >= 3 and sys.argv[2] != "--payload":
            payload_arg = sys.argv[2]
        cmd_spawn(payload_arg)
    else:
        print(json.dumps({"error": f"unknown command: {cmd}"}))
        sys.exit(1)


if __name__ == "__main__":
    main()
