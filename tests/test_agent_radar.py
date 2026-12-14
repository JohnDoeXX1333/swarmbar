#!/usr/bin/env python3
"""Unit and regression tests for Swarmbar (agent-radar.py)."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import subprocess
import shutil
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

MOD_PATH = Path(__file__).resolve().parent.parent / "quickshell" / "agent-radar.py"
spec = importlib.util.spec_from_file_location("agent_radar", MOD_PATH)
assert spec and spec.loader
ar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ar)


def iso_ago(seconds: float) -> str:
    return datetime.fromtimestamp(time.time() - seconds, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def make_t3_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE projection_projects (
          project_id TEXT PRIMARY KEY,
          title TEXT NOT NULL
        );
        CREATE TABLE orchestration_v2_projection_threads (
          thread_id TEXT PRIMARY KEY,
          project_id TEXT NOT NULL,
          title TEXT NOT NULL,
          default_provider TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          archived_at TEXT,
          deleted_at TEXT,
          payload_json TEXT NOT NULL
        );
        CREATE TABLE orchestration_v2_projection_runs (
          run_id TEXT PRIMARY KEY,
          thread_id TEXT NOT NULL,
          ordinal INTEGER NOT NULL,
          status TEXT NOT NULL,
          requested_at TEXT NOT NULL,
          completed_at TEXT
        );
        CREATE TABLE orchestration_v2_projection_runtime_requests (
          runtime_request_id TEXT PRIMARY KEY,
          thread_id TEXT NOT NULL,
          kind TEXT DEFAULT 'command',
          status TEXT NOT NULL,
          created_at TEXT
        );
        CREATE TABLE orchestration_v2_projection_subagents (
          subagent_id TEXT PRIMARY KEY,
          thread_id TEXT NOT NULL,
          child_thread_id TEXT,
          status TEXT NOT NULL,
          completed_at TEXT
        );
        """
    )
    conn.execute("INSERT INTO projection_projects VALUES ('p1', 'demo-proj')")
    return conn


class FakeTerminal:
    """One terminal process owning a window per session, each running Claude, driven through the real hooks."""

    def __init__(self, root: Path, folders: list[str], topics: dict[str, str] | None = None,
                 cwds: dict[str, str] | None = None) -> None:
        self.root, self.clock, self.glyph, self.topics = root, [time.time()], {}, topics or {}
        self.active = "0xZ"  # address of the window the user is looking at
        cwds = cwds or {}
        self.children: dict[int, list[int]] = {100: []}
        self.info: dict[int, tuple[str, str, str]] = {}
        self.sessions: dict[str, tuple[int, int, str]] = {}
        for n, folder in enumerate(folders):
            shell, agent = 101 + 2 * n, 102 + 2 * n
            self.children[100].append(shell)
            self.children[shell] = [agent]
            cwd = f"/home/u/{cwds.get(folder, folder)}"
            self.info[shell] = ("zsh", "zsh", cwd)
            self.info[agent] = ("claude", "claude", cwd)
            self.sessions[folder] = (agent, shell, cwd)
            self.glyph[folder] = "\u2802"

    def __enter__(self) -> "FakeTerminal":
        root = self.root
        paths = {"RUNTIME_DIR": root, "HOOKS_DIR": root / "hooks", "STATE_FILE": root / "state.json",
                 "LOCK_FILE": root / "state.lock", "PERSIST_DIR": root / "p",
                 "ACKED_FILE": root / "p" / "acked.json", "T3_DB": root / "none.sqlite"}
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(mock.patch.multiple(ar, **paths))
        for target, value in (("signal_waybar", mock.Mock()), ("time", None)):
            if target == "time":
                self.stack.enter_context(mock.patch.object(ar.time, "time", lambda: self.clock[0]))
            else:
                self.stack.enter_context(mock.patch.object(ar, target, value))
        self.stack.enter_context(mock.patch.object(ar, "get_hypr_clients", lambda: (self.clients(), self.active, "other", True)))
        self.stack.enter_context(mock.patch.object(ar, "scan_proc_tree", lambda: (self.children, self.info)))
        self.stack.enter_context(mock.patch.object(ar, "_collect_herdr_agents", lambda *a: ([], True)))
        return self

    def __exit__(self, *exc) -> None:
        self.stack.close()

    def clients(self) -> list[dict]:
        # Titles are the session's topic, never its folder, so no window can be matched to a session by name
        return [{"class": "com.mitchellh.ghostty", "address": f"0x{n}", "workspace": {"id": 1}, "pid": 100,
                 "title": f"{self.glyph[folder]} {self.topics.get(folder) or 'Topic ' + folder}"}
                for n, folder in enumerate(self.sessions)]

    def tick(self, seconds: float) -> None:
        self.clock[0] += seconds

    def hook(self, folder: str, ev: str, **payload) -> None:
        agent, shell, cwd = self.sessions[folder]
        transcript = self.root / f"{folder}.jsonl"
        transcript.touch()
        fake_in = mock.Mock()
        fake_in.isatty.return_value = False
        fake_in.read.return_value = json.dumps({"session_id": folder, "cwd": cwd, "transcript_path": str(transcript), **payload})
        record = self.root / "hooks" / f"{folder}.json"
        before = record.read_text() if record.exists() else ""
        with mock.patch.object(ar.sys, "stdin", fake_in):
            ar.cmd_hook(ev)
        if record.exists() and record.read_text() != before:
            data = json.loads(record.read_text())
            data.update(agent_pid=agent, pid=agent, ancestors=[agent, shell, 100])
            record.write_text(json.dumps(data))

    def interrupt(self, folder: str) -> None:
        stamp = datetime.fromtimestamp(self.clock[0], tz=timezone.utc).isoformat().replace("+00:00", "Z")
        with open(self.root / f"{folder}.jsonl", "a") as fh:
            fh.write(json.dumps({"type": "user", "timestamp": stamp, "message": {
                "content": [{"type": "text", "text": "[Request interrupted by user]"}]}}) + "\n")

    def poll(self) -> dict:
        return ar.build_snapshot(emit_nudges=True)


class SwarmbarRegressionTests(unittest.TestCase):
    def test_title_matches_truncated_and_curly_quotes(self) -> None:
        self.assertTrue(ar.title_matches_window("Karpathy’s Current Employer", "No project / Karpathy's Current Employer"))
        self.assertTrue(ar.title_matches_window("AICharli Project Architecture and Verification", "aicharli-sandbox / AICharli Project Architecture..."))
        self.assertTrue(ar.title_matches_window("Find Best Qwen Model for Device", "No project / Find Best Qwen Model…"))
        self.assertFalse(ar.title_matches_window("Swarmbar", "No project / Prompting"))
        # Must NOT false-match against project portion or arbitrary substrings
        self.assertFalse(ar.title_matches_window("Aicharli", "aicharli-sandbox / Fable 5.2: JC Dual-GPU Report & Sharing", "aicharli-sandbox"))
        self.assertFalse(ar.title_matches_window("Build", "Project / Rebuild docs", "Project"))
        self.assertFalse(ar.title_matches_window("Health", "other-proj / Health", "my-proj"))

    def test_has_spinner_omp_and_claude_prefixes(self) -> None:
        self.assertTrue(ar.has_spinner("π ⣄ 🧅 TOR: Restore"))
        self.assertTrue(ar.has_spinner("⠐ Claude title"))
        self.assertTrue(ar.has_spinner("✳ ◐ Running build"))
        self.assertFalse(ar.has_spinner("✳ idle title"))
        self.assertFalse(ar.has_spinner("π idle omp"))

    def test_dead_hook_pruned_and_no_cross_window_hijack(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            hdir = Path(td) / "hooks"
            hdir.mkdir()
            now = time.time()
            # Dead process hook
            (hdir / "dead.json").write_text(json.dumps({
                "kind": "claude", "status": "working", "cwd": "/tmp/repo",
                "pid": 999991, "agent_pid": 999990, "ancestors": [999990], "ts": now - 5,
            }))
            # Live process hook for PID 1001
            (hdir / "live.json").write_text(json.dumps({
                "kind": "claude", "status": "waiting", "cwd": "/tmp/repo",
                "pid": 1002, "agent_pid": 1001, "ancestors": [1001, 1000], "ts": now - 5,
            }))
            with mock.patch.object(ar, "HOOKS_DIR", hdir):
                hooks = ar.load_hooks(now, live_pids={1000, 1001, 2000, 2001})
                self.assertEqual(len(hooks), 1)
                self.assertFalse((hdir / "dead.json").exists())
                # Window owning PID 1001 matches
                self.assertIsNotNone(ar.match_hook(hooks, "claude", {1000, 1001}, "/tmp/repo"))
                # Sibling window in SAME cwd owning PID 2001 must NOT be hijacked!
                self.assertIsNone(ar.match_hook(hooks, "claude", {2000, 2001}, "/tmp/repo"))

    def test_t3_orphaned_runs_active_children_and_acked_slot_shadowing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "statev2.sqlite"
            conn = make_t3_db(db)
            now = time.time()

            # 1. Thread with orphaned old 'running' run #1 behind completed run #2 -> MUST be done, not working
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-orphan','p1','Orphan Fixed','antigravity',?,NULL,NULL,'{}')", (iso_ago(60),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r1','t-orphan',1,'running',?,NULL)", (iso_ago(600),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r2','t-orphan',2,'completed',?,?)", (iso_ago(120), iso_ago(60)))

            # 2. Completed parent with active child -> MUST be working (waiting on 1 subagent)
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-parent','p1','Parent Waiting','antigravity',?,NULL,NULL,'{}')", (iso_ago(120),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rp1','t-parent',1,'completed',?,?)", (iso_ago(200), iso_ago(120)))
            child_payload = json.dumps({"lineage": {"parentThreadId": "t-parent", "relationshipToParent": "subagent"}})
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-child','p1','Child Work','antigravity',?,NULL,NULL,?)", (iso_ago(30), child_payload))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rc1','t-child',1,'running',?,NULL)", (iso_ago(30),))

            # 3. 5 already-acked completed threads + 1 fresh unacked completed thread (older than those 5)
            acked = {}
            for i in range(5):
                tid = f"t-acked-{i}"
                conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?,'p1',?,'antigravity',?,NULL,NULL,'{}')", (tid, f"Acked {i}", iso_ago(10 + i)))
                conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,1,'completed',?,?)", (f"ra-{i}", tid, iso_ago(50), iso_ago(10 + i)))
                acked[f"t3:{tid}"] = now

            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-fresh','p1','Fresh Unacked','antigravity',?,NULL,NULL,'{}')", (iso_ago(300),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rf1','t-fresh',1,'completed',?,?)", (iso_ago(360), iso_ago(300)))

            # 4. Old thread completed 2 hours ago -> MUST be excluded (> 45m window)
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-old','p1','Too Old','antigravity',?,NULL,NULL,'{}')", (iso_ago(7200),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('ro1','t-old',1,'completed',?,?)", (iso_ago(7500), iso_ago(7200)))

            # 5. Parent waiting on delegated subagent whose latest run finished while waiting on a background task
            #    (child run status is 'completed', but projection_subagents still has status='running' and completed_at IS NULL)
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-bg-parent','p1','BG Parent','antigravity',?,NULL,NULL,'{}')", (iso_ago(4800),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rbgp1','t-bg-parent',1,'completed',?,?)", (iso_ago(5000), iso_ago(4800)))
            bg_child_payload = json.dumps({"lineage": {"parentThreadId": "t-bg-parent", "relationshipToParent": "subagent"}})
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-bg-child','p1','BG Child','claudeAgent_2',?,NULL,NULL,?)", (iso_ago(900), bg_child_payload))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rbgc1','t-bg-child',1,'completed',?,?)", (iso_ago(1200), iso_ago(900)))
            conn.execute("INSERT INTO orchestration_v2_projection_subagents VALUES ('sub-bg','t-bg-parent','t-bg-child','running',NULL)")
            # Also add a duplicate running subagent entry for t-parent/t-child to confirm deduplication (count stays 1, not 2)
            conn.execute("INSERT INTO orchestration_v2_projection_subagents VALUES ('sub-dup','t-parent','t-child','running',NULL)")

            conn.commit()
            conn.close()

            with mock.patch.object(ar, "T3_DB", db):
                res = ar.collect_t3_agents({"workspace": 2, "address": "0x1"}, now, acked, is_cold_start=False)
                by_id = {a["id"]: a for a in res}

                self.assertEqual(by_id["t3:t-orphan"]["status"], "done")
                self.assertEqual(by_id["t3:t-parent"]["status"], "working")
                self.assertIn("waiting on 1 subagent", by_id["t3:t-parent"]["detail"])
                # Background-waiting delegated child must keep parent active in working
                self.assertEqual(by_id["t3:t-bg-parent"]["status"], "working")
                self.assertIn("waiting on 1 subagent", by_id["t3:t-bg-parent"]["detail"])
                # Fresh unacked thread must NOT be shadowed by 5 acked threads
                self.assertIn("t3:t-fresh", by_id)
                self.assertEqual(by_id["t3:t-fresh"]["status"], "done")
                # 2-hour-old thread must be classified as idle (searchable, never 'done')
                self.assertIn("t3:t-old", by_id)
                self.assertEqual(by_id["t3:t-old"]["status"], "idle")

    def test_persistent_ack_survives_state_reset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = Path(td) / "rt"
            ps = Path(td) / "ps"
            now = time.time()
            fake_agent = [{
                "id": "t3:abc", "source": "t3", "kind": "t3", "title": "Finished Task",
                "project": "demo", "status": "done", "detail": "demo",
                "workspace": 2, "address": "0x1", "threadId": "abc", "updatedAt": now - 60,
            }]
            with (
                mock.patch.object(ar, "RUNTIME_DIR", rt),
                mock.patch.object(ar, "STATE_FILE", rt / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", rt / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", ps),
                mock.patch.object(ar, "ACKED_FILE", ps / "acked.json"),
                mock.patch.object(ar, "_collect_all_raw", return_value=(fake_agent, "", "")),
                mock.patch.object(ar, "signal_waybar"),
            ):
                s1 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s1["counts"]["done"], 1)

                ar.cmd_ack_all()
                s2 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s2["counts"]["done"], 0)

                # Simulate reboot / tmpfs wipe of state.json
                (rt / "state.json").unlink()
                s3 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s3["counts"]["done"], 0)

    def test_t3_subagent_pending_request_rollup_and_settled_failed_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "statev2.sqlite"
            conn = make_t3_db(db)
            now = time.time()

            # 1. Parent whose delegated child has a pending command approval -> parent MUST be waiting
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-root','p1','Root Thread','antigravity',?,NULL,NULL,'{}')", (iso_ago(600),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rr1','t-root',1,'completed',?,?)", (iso_ago(700), iso_ago(600)))
            child_payload = json.dumps({"lineage": {"parentThreadId": "t-root", "rootThreadId": "t-root", "relationshipToParent": "subagent"}})
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-sub','p1','Sub Thread','claudeAgent_2',?,NULL,NULL,?)", (iso_ago(120), child_payload))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rs1','t-sub',1,'running',?,NULL)", (iso_ago(180),))
            conn.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES ('req1','t-sub','command','pending',?)", (iso_ago(90),))

            # 2. Top-level thread with user_input request -> 'Needs your answer' (not approval)
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-ask','p1','Ask Thread','antigravity',?,NULL,NULL,'{}')", (iso_ago(30),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rask1','t-ask',1,'running',?,NULL)", (iso_ago(60),))
            conn.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES ('req2','t-ask','user_input','pending',?)", (iso_ago(20),))

            # 3. Failed run from 16h ago whose updated_at was bumped 5m ago by visiting -> MUST stay idle, not error
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-old-fail','p1','Old Fail','antigravity',?,NULL,NULL,'{}')", (iso_ago(300),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rof1','t-old-fail',1,'failed',?,?)", (iso_ago(58000), iso_ago(57600)))

            # 4. Recent failed run that was already settled -> MUST stay idle
            settled_payload = json.dumps({"settledAt": iso_ago(60)})
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('t-settled-fail','p1','Settled Fail','antigravity',?,NULL,NULL,?)", (iso_ago(60), settled_payload))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rsf1','t-settled-fail',1,'failed',?,?)", (iso_ago(600), iso_ago(500)))

            conn.commit()
            conn.close()

            with mock.patch.object(ar, "T3_DB", db):
                res = ar.collect_t3_agents({"workspace": 2, "address": "0x1"}, now, {}, is_cold_start=False)
                by_id = {a["id"]: a for a in res}

                self.assertEqual(by_id["t3:t-root"]["status"], "waiting")
                self.assertEqual(by_id["t3:t-root"]["detail"], "Subagent needs approval")
                self.assertEqual(by_id["t3:t-ask"]["status"], "waiting")
                self.assertEqual(by_id["t3:t-ask"]["detail"], "Needs your answer")
                self.assertEqual(by_id["t3:t-old-fail"]["status"], "idle")
                self.assertEqual(by_id["t3:t-settled-fail"]["status"], "idle")

    def test_transient_collector_failure_preserves_state_and_error_nudge_kind(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = Path(td) / "rt"
            ps = Path(td) / "ps"
            now = time.time()
            working_item = {
                "id": "t3:err1", "source": "t3", "kind": "t3", "title": "Storefront Sync",
                "project": "Storefront", "status": "working", "detail": "Storefront",
                "workspace": 2, "address": "0x1", "threadId": "err1", "updatedAt": now - 30,
            }
            error_item = dict(working_item, status="error", detail="Storefront", updatedAt=now)

            with (
                mock.patch.object(ar, "RUNTIME_DIR", rt),
                mock.patch.object(ar, "STATE_FILE", rt / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", rt / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", ps),
                mock.patch.object(ar, "ACKED_FILE", ps / "acked.json"),
                mock.patch.object(ar, "signal_waybar"),
            ):
                # 1. Working baseline
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"terminal": [], "t3": [working_item], "herdr": []}, {"terminal": True, "t3": True, "herdr": True}, "", "")):
                    ar.build_snapshot(emit_nudges=True)

                # 2. Transition to error -> must emit explicit kind="error"
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"terminal": [], "t3": [error_item], "herdr": []}, {"terminal": True, "t3": True, "herdr": True}, "", "")):
                    s_err = ar.build_snapshot(emit_nudges=True)
                    self.assertEqual(s_err["counts"]["error"], 1)
                    self.assertEqual(len(s_err["nudges"]), 1)
                    self.assertEqual(s_err["nudges"][0]["kind"], "error")

                # 3. Transient T3 DB failure (t3 ok=False) -> must retain error row, NOT wipe to 0
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"terminal": [], "t3": [], "herdr": []}, {"terminal": True, "t3": False, "herdr": True}, "", "")):
                    s_fail = ar.build_snapshot(emit_nudges=True)
                    self.assertEqual(s_fail["counts"]["error"], 1)

    def test_cmd_focus_failure_does_not_ack_and_fixture_ack_is_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt = Path(td) / "rt"
            ps = Path(td) / "ps"
            with (
                mock.patch.object(ar, "RUNTIME_DIR", rt),
                mock.patch.object(ar, "STATE_FILE", rt / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", rt / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", ps),
                mock.patch.object(ar, "ACKED_FILE", ps / "acked.json"),
                mock.patch.object(ar, "signal_waybar"),
                mock.patch.object(ar, "_collect_all_raw", return_value=({"terminal": [], "t3": [], "herdr": []}, {"terminal": True, "t3": True, "herdr": True}, "", "")),
            ):
                # Focus missing agent -> SystemExit(1) and acked.json NOT written
                with self.assertRaises(SystemExit) as cm:
                    ar.cmd_focus("t3:missing")
                self.assertEqual(cm.exception.code, 1)
                self.assertFalse((ps / "acked.json").exists())

                # Fixture mode ack-all -> must NOT touch real acked.json
                with mock.patch.dict(ar.os.environ, {"SWARMBAR_FIXTURE": "/nonexistent/fixture.json"}):
                    ar.cmd_ack_all()
                self.assertFalse((ps / "acked.json").exists())

                # T3 focus with working Hyprland focus but missing T3 binary -> must fail and NOT ack
                t3_row = {
                    "id": "t3:th1", "source": "t3", "kind": "t3", "title": "My Thread",
                    "project": "demo", "status": "done", "detail": "demo",
                    "workspace": 2, "address": "0x1", "threadId": "th1", "updatedAt": time.time(),
                }
                with (
                    mock.patch.object(ar, "_collect_all_raw", return_value=({"terminal": [], "t3": [t3_row], "herdr": []}, {"terminal": True, "t3": True, "herdr": True}, "", "")),
                    mock.patch.object(ar, "_dispatch_hypr_ok", return_value=True),
                    mock.patch.object(ar, "_find_t3_bin", return_value=""),
                    self.assertRaises(SystemExit) as cm_t3,
                ):
                    ar.cmd_focus("t3:th1")
                self.assertEqual(cm_t3.exception.code, 1)
                self.assertFalse((ps / "acked.json").exists())

    def test_single_instance_terminal_does_not_create_phantom_agent_on_shell_window(self) -> None:
        now = time.time()
        clients = [
            {"class": "com.mitchellh.ghostty", "address": "0x1", "workspace": {"id": 1}, "title": "✳ Fix tests", "pid": 5000},
            {"class": "com.mitchellh.ghostty", "address": "0x2", "workspace": {"id": 2}, "title": "dev@box:~/notes", "pid": 5000},
        ]
        children = {5000: [5001, 5002]}
        info = {
            5000: ("ghostty", "ghostty", "/home/dev"),
            5001: ("claude", "/usr/bin/claude", "/home/dev/repo-a"),
            5002: ("zsh", "zsh", "/home/dev/notes"),
        }
        agents, _ = ar.collect_terminal_agents(clients, children, info, [], now)
        self.assertEqual([a["address"] for a in agents], ["0x1"])

    def test_spawn_meta_ranking_filtering_and_spawn_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = root / "statev2.sqlite"
            settings_p = root / "settings.json"
            manifest_p = root / "model-manifest.json"
            runtime_p = root / "server-runtime.json"
            spawn_st = root / "spawn.json"
            fake_cli = root / "t3"
            fake_cli.write_text("#!/bin/sh\nexit 0\n")
            fake_cli.chmod(0o755)

            conn = sqlite3.connect(db)
            conn.executescript(
                """
                CREATE TABLE projection_projects (
                  project_id TEXT PRIMARY KEY,
                  title TEXT NOT NULL,
                  workspace_root TEXT NOT NULL,
                  deleted_at TEXT
                );
                CREATE TABLE orchestration_v2_projection_threads (
                  thread_id TEXT PRIMARY KEY,
                  project_id TEXT NOT NULL,
                  title TEXT NOT NULL,
                  default_provider TEXT NOT NULL,
                  provider_instance_id TEXT,
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL,
                  archived_at TEXT,
                  deleted_at TEXT,
                  payload_json TEXT NOT NULL
                );
                """
            )
            conn.execute("INSERT INTO projection_projects VALUES ('p-scratch','No project','/tmp/.t3/scratch',NULL)")
            conn.execute("INSERT INTO projection_projects VALUES ('p-old','alpha','/tmp/alpha',NULL)")
            conn.execute("INSERT INTO projection_projects VALUES ('p-new','beta','/tmp/beta',NULL)")
            # Root thread in beta created recently, older root thread in alpha (even though alpha has newer updated_at!)
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('t1','p-old','Old','claudeAgent','claudeAgent',?,?,NULL,NULL,?)",
                (iso_ago(3600), iso_ago(5), json.dumps({"modelSelection": {"model": "claude-opus-5-5", "options": [{"id": "effort", "value": "high"}]}})),
            )
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('t2','p-new','New','claudeAgent_2','claudeAgent_2',?,?,NULL,NULL,?)",
                (iso_ago(60), iso_ago(60), json.dumps({"modelSelection": {"model": "claude-fable-5-2", "options": [{"id": "effort", "value": "xhigh"}]}})),
            )
            # Disabled instance thread must be dropped
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('t3','p-new','Dis','grok','grok',?,?,NULL,NULL,?)",
                (iso_ago(30), iso_ago(30), json.dumps({"modelSelection": {"model": "grok-4.5"}})),
            )
            conn.commit()
            conn.close()

            settings_p.write_text(json.dumps({
                "providerInstances": {
                    "claudeAgent": {"driver": "claudeAgent", "enabled": True},
                    "claudeAgent_2": {"driver": "claudeAgent", "enabled": True, "displayName": "Claude 2"},
                    "codex": {"driver": "codex"},
                    "grok": {"driver": "grok", "enabled": False},
                },
                "favorites": [
                    {"provider": "codex", "model": "gpt-6.2-sol"},
                    {"provider": "claudeAgent", "model": "claude-opus-4-5"},
                ],
                "providerModelPreferences": {
                    "claudeAgent": {"hiddenModels": ["claude-opus-4-5"]}
                },
            }))
            manifest_p.write_text(json.dumps({
                "manifest": {
                    "providers": {
                        "claudeAgent": {
                            "profiles": {
                                "fable-5-2": {
                                    "capabilities": {
                                        "optionDescriptors": [{
                                            "id": "effort",
                                            "options": [{"id": "low"}, {"id": "medium", "isDefault": True}, {"id": "high"}, {"id": "xhigh"}],
                                            "promptInjectedValues": [],
                                        }]
                                    }
                                }
                            },
                            "models": [
                                {"slug": "claude-fable-5-2", "name": "Claude Fable 5.2", "profile": "fable-5-2"},
                                {"slug": "claude-opus-5-5", "name": "Claude Opus 5.5", "profile": "fable-5-2"},
                            ],
                        }
                    }
                }
            }))
            runtime_p.write_text(json.dumps({"pid": ar.os.getpid()}))

            with (
                mock.patch.object(ar, "T3_DB", db),
                mock.patch.object(ar, "T3_SETTINGS_FILE", settings_p),
                mock.patch.object(ar, "T3_MANIFEST_FILE", manifest_p),
                mock.patch.object(ar, "T3_RUNTIME_FILE", runtime_p),
                mock.patch.object(ar, "SPAWN_STATE_FILE", spawn_st),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.dict(ar.os.environ, {"SWARMBAR_T3_CLI": str(fake_cli)}),
            ):
                meta = ar.build_spawn_meta()
                self.assertTrue(meta["available"])
                self.assertTrue(meta["serverUp"])
                # Ranked by created_at (beta before alpha), first-run default is Scratch
                self.assertEqual(meta["projects"][0]["id"], "p-new")
                self.assertEqual(meta["defaults"]["projectId"], "p-scratch")
                mkeys = [m["key"] for m in meta["models"]]
                # Most recent created_at first, codex (missing enabled key) included, disabled grok & hidden opus-4-5 excluded
                self.assertEqual(mkeys, ["claudeAgent_2/claude-fable-5-2", "claudeAgent/claude-opus-5-5", "codex/gpt-6.2-sol"])
                self.assertTrue(meta["models"][0]["ambiguous"])
                self.assertEqual(meta["models"][0]["label"], "Fable 5.2")
                self.assertEqual(meta["models"][0]["instance"], "Claude 2")
                self.assertEqual(meta["models"][0]["effort"]["value"], "xhigh")

                # Flag injection and path-like project ids must be rejected with bad_request (exit 1)
                for bad_pid in ("--wait", "../..", "/etc", "."):
                    with self.assertRaises(SystemExit) as cm:
                        ar.cmd_spawn(json.dumps({
                            "projectId": bad_pid, "provider": "claudeAgent", "model": "claude-fable-5-2", "prompt": "hi"
                        }))
                    self.assertEqual(cm.exception.code, 1)

                # Malformed settings.json (list/int types) must not crash build_spawn_meta,
                # and built-in drivers remain enabled when absent from providerInstances
                settings_p.write_text(json.dumps({"providerInstances": {}, "favorites": 123, "providerModelPreferences": {"claudeAgent": {"hiddenModels": 99}}}))
                meta_bad = ar.build_spawn_meta()
                self.assertTrue(meta_bad["available"])
                self.assertEqual([m["key"] for m in meta_bad["models"]], ["claudeAgent/claude-opus-5-5"])
                # Explicit enabled: false on a built-in driver must keep it disabled
                settings_p.write_text(json.dumps({"providerInstances": {"claudeAgent": {"enabled": False}, "codex": {"enabled": False}}}))
                meta_disabled = ar.build_spawn_meta()
                self.assertEqual(meta_disabled["models"], [])
                settings_p.write_text(json.dumps([1, 2, 3]))
                meta_list = ar.build_spawn_meta()
                self.assertTrue(meta_list["available"])

                # Mock successful CLI launch via stdin (including 200 KB prompt) -> persists spawn.json & returns threadId
                big_prompt = "Fix the bug\n" + ("x" * 200_000)
                fake_proc = mock.Mock(returncode=0, stdout=json.dumps({"threadId": "11111111-2222-3333-4444-555555555555"}), stderr="")
                fake_stdin = mock.Mock()
                fake_stdin.isatty.return_value = False
                fake_stdin.readline.return_value = json.dumps({
                    "projectId": "p-new",
                    "projectTitle": "beta",
                    "provider": "claudeAgent_2",
                    "model": "claude-fable-5-2",
                    "options": {"effort": "high"},
                    "prompt": big_prompt,
                }) + "\n"
                with (
                    mock.patch.object(ar.sys, "stdin", fake_stdin),
                    mock.patch.object(ar.subprocess, "run", return_value=fake_proc) as mrun,
                    mock.patch.object(ar, "signal_waybar"),
                    self.assertRaises(SystemExit) as cm_ok,
                ):
                    ar.cmd_spawn("")
                self.assertEqual(cm_ok.exception.code, 0)
                self.assertTrue(spawn_st.exists())
                saved = json.loads(spawn_st.read_text())
                self.assertEqual(saved["projectId"], "p-new")
                self.assertEqual(saved["modelKey"], "claudeAgent_2/claude-fable-5-2")
                self.assertEqual(saved["perModel"]["claudeAgent_2/claude-fable-5-2"]["effort"], "high")
                called_argv = mrun.call_args[0][0]
                self.assertIn("--generate-title", called_argv)
                self.assertIn("--option", called_argv)
                self.assertIn("effort=high", called_argv)
                self.assertEqual(called_argv[-2:], ["p-new", "-"])
                self.assertEqual(mrun.call_args[1]["input"], big_prompt)

    def test_shared_pid_spinner_hooks_and_herdr_window_priority(self) -> None:
        now = time.time()
        clients = [
            {"class": "com.mitchellh.ghostty", "address": "0x1", "workspace": {"id": 2}, "title": "⠂ Fix login bug", "pid": 5000},
            {"class": "com.mitchellh.ghostty", "address": "0x2", "workspace": {"id": 3}, "title": "zsh", "pid": 5000},
            {"class": "com.mitchellh.ghostty", "address": "0x3", "workspace": {"id": 4}, "title": "herdr session", "pid": 6000},
            {"class": "zen", "address": "0x4", "workspace": {"id": 5}, "title": "herdr docs - Zen Browser", "pid": 7000},
        ]
        children = {5000: [5001, 5002], 6000: [6001], 7000: []}
        info = {
            5000: ("ghostty", "ghostty", "/tmp"),
            5001: ("claude", "/usr/bin/claude", "/home/dev/repo-a"),
            5002: ("zsh", "zsh", "/tmp"),
            6000: ("ghostty", "ghostty", "/tmp"),
            6001: ("herdr", "/usr/bin/herdr", "/tmp"),
            7000: ("zen", "zen", "/tmp"),
        }
        # Unrelated hook from a T3 Claude session (different PID tree) must NEVER bind to 0x1
        unrelated_hook = {
            "kind": "claude",
            "status": "waiting",
            "ts": now - 5,
            "message": "Unrelated T3 prompt",
            "cwd": "/home/dev/login",
            "agent_pid": 9999,
            "ancestors": [9998],
        }
        agents, wins = ar.collect_terminal_agents(clients, children, info, [unrelated_hook], now)
        # Braille spinner + live claude descendant keeps 0x1 working; plain shell 0x2 is excluded
        self.assertEqual([a["id"] for a in agents], ["win:0x1"])
        self.assertEqual(agents[0]["status"], "working")
        # Browser titled "herdr docs" must NOT hijack herdr_window from the real terminal running herdr
        self.assertEqual(wins["herdr"]["address"], "0x3")

        # Now 0x1 settles to ✳ idle title with a same-terminal waiting hook (even when cwd basename is not in title)
        clients[0]["title"] = "✳ Fix login bug"
        own_hook = {
            "kind": "claude",
            "status": "waiting",
            "ts": now - 2,
            "message": "Approve Bash",
            "cwd": "/home/dev/repo-a",
            "agent_pid": 5001,
            "ancestors": [5000, 5001],
        }
        agents2, _ = ar.collect_terminal_agents(clients, children, info, [unrelated_hook, own_hook], now)
        self.assertEqual(len(agents2), 1)
        self.assertEqual(agents2[0]["status"], "waiting")
        self.assertEqual(agents2[0]["detail"], "Approve Bash")

    def test_same_status_new_episode_and_warm_unseen_nudge(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            t0 = time.time() - 20
            row_wait_1 = {
                "id": "t3:th-ep",
                "source": "t3",
                "kind": "t3",
                "title": "Rapid approval thread",
                "project": "demo",
                "status": "waiting",
                "detail": "1 pending approval",
                "workspace": 2,
                "address": "0x2",
                "threadId": "th-ep",
                "updatedAt": t0,
                "eventTs": t0,
            }
            with (
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "signal_waybar"),
            ):
                # Cold start seeds state without flooding nudges
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"t3": [dict(row_wait_1)]}, {"t3": True}, "", "")):
                    snap1 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(snap1["nudges"], [])

                # User acks the first waiting request
                ar.cmd_ack("t3:th-ep")

                # A second approval lands with a newer pending_since while still 'waiting',
                # AND a brand-new unseen thread fails immediately on a warm daemon
                t1 = time.time() - 1
                row_wait_2 = dict(row_wait_1, updatedAt=t1, eventTs=t1)
                row_new_err = {
                    "id": "t3:th-new-err",
                    "source": "t3",
                    "kind": "t3",
                    "title": "Instant failure",
                    "project": "demo",
                    "status": "error",
                    "detail": "Run failed",
                    "workspace": 2,
                    "address": "0x2",
                    "threadId": "th-new-err",
                    "updatedAt": t1,
                    "eventTs": t1,
                }
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"t3": [row_wait_2, row_new_err]}, {"t3": True}, "", "")):
                    snap2 = ar.build_snapshot(emit_nudges=True)
                nudge_ids = {n["agentId"] for n in snap2["nudges"]}
                self.assertIn("t3:th-ep", nudge_ids)
                self.assertIn("t3:th-new-err", nudge_ids)
                by_id = {a["id"]: a for a in snap2["agents"]}
                self.assertFalse(by_id["t3:th-ep"]["acked"])
                self.assertEqual(by_id["t3:th-ep"]["status"], "waiting")

    def test_classic_hyprland_invalid_dispatcher_falls_back(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if "hl.dsp.focus" in " ".join(cmd):
                return mock.Mock(returncode=0, stdout="Invalid dispatcher\n", stderr="")
            return mock.Mock(returncode=0, stdout="ok\n", stderr="")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            snap = {
                "agents": [{
                    "id": "win:0xabc",
                    "source": "terminal",
                    "kind": "claude",
                    "title": "Fix tests",
                    "status": "waiting",
                    "workspace": 3,
                    "address": "0xabc",
                    "threadId": "",
                }]
            }
            with (
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "build_snapshot", return_value=snap),
                mock.patch.object(ar.subprocess, "run", side_effect=fake_run),
                mock.patch.object(ar, "signal_waybar"),
            ):
                ar.cmd_focus("win:0xabc")
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], ["hyprctl", "dispatch", "focuswindow", "address:0xabc"])

    def test_t3_subagent_handoff_and_pending_background_tasks_stay_working(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "statev2.sqlite"
            conn = make_t3_db(db)
            conn.execute("ALTER TABLE orchestration_v2_projection_threads ADD COLUMN active_provider_thread_id TEXT")
            conn.execute("ALTER TABLE orchestration_v2_projection_subagents ADD COLUMN completion_delivery_state TEXT")
            conn.execute("ALTER TABLE orchestration_v2_projection_subagents ADD COLUMN updated_at TEXT")
            conn.executescript(
                """
                CREATE TABLE orchestration_v2_projection_provider_threads (
                  provider_thread_id TEXT PRIMARY KEY,
                  thread_id TEXT NOT NULL,
                  status TEXT,
                  updated_at TEXT,
                  payload_json TEXT NOT NULL
                );
                CREATE TABLE orchestration_v2_effect_outbox (
                  effect_id TEXT PRIMARY KEY,
                  thread_id TEXT NOT NULL,
                  effect_type TEXT NOT NULL,
                  status TEXT NOT NULL
                );
                """
            )
            # 1. Parent whose subagent JUST completed (completion_delivery_state='claimed') before parent wake run starts
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('th-handoff', 'p1', 'Swarmbar', 'antigravity', ?, NULL, NULL, '{}', 'pt-h')",
                (iso_ago(60),),
            )
            conn.execute(
                "INSERT INTO orchestration_v2_projection_runs VALUES ('r-h1', 'th-handoff', 1, 'completed', ?, ?)",
                (iso_ago(90), iso_ago(60)),
            )
            conn.execute(
                "INSERT INTO orchestration_v2_projection_subagents VALUES ('sub-h1', 'th-handoff', 'ch-h1', 'completed', ?, 'claimed', ?)",
                (iso_ago(2), iso_ago(2)),
            )
            # 2. Parent whose turn completed while awaiting a background command in pendingBackgroundTasks
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('th-bg', 'p1', 'Aicharli', 'antigravity', ?, NULL, NULL, '{}', 'pt-bg')",
                (iso_ago(600),),
            )
            conn.execute(
                "INSERT INTO orchestration_v2_projection_runs VALUES ('r-bg1', 'th-bg', 1, 'completed', ?, ?)",
                (iso_ago(700), iso_ago(600)),
            )
            conn.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-bg', 'th-bg', 'idle', ?, ?)",
                (iso_ago(600), json.dumps({"pendingBackgroundTasks": [{"taskId": "call_1", "awaited": True, "kind": "command"}]})),
            )
            conn.commit()
            conn.close()

            with mock.patch.object(ar, "T3_DB", db):
                agents = ar.collect_t3_agents({"workspace": 2, "address": "0x2"}, time.time(), {})
            by_id = {a["id"]: a for a in agents}
            self.assertEqual(by_id["t3:th-handoff"]["status"], "working")
            self.assertIn("waking after subagent", by_id["t3:th-handoff"]["detail"])
            self.assertEqual(by_id["t3:th-bg"]["status"], "working")
            self.assertIn("background task", by_id["t3:th-bg"]["detail"])

    def test_t3_bg_needs_user_action_unawaited_cmd_fork_auth_refresh_and_cold_boot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = root / "statev2.sqlite"
            conn = make_t3_db(db)
            conn.execute("ALTER TABLE orchestration_v2_projection_threads ADD COLUMN active_provider_thread_id TEXT")
            conn.executescript(
                """
                CREATE TABLE orchestration_v2_projection_provider_threads (
                  provider_thread_id TEXT PRIMARY KEY,
                  thread_id TEXT NOT NULL,
                  status TEXT,
                  updated_at TEXT,
                  payload_json TEXT NOT NULL
                );
                """
            )
            # 1. Background task with needsUserAction=true -> MUST be waiting
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('th-ua', 'p1', 'Sign In Wait', 'antigravity', ?, NULL, NULL, '{}', 'pt-ua')",
                (iso_ago(30),),
            )
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-ua', 'th-ua', 1, 'completed', ?, ?)", (iso_ago(60), iso_ago(30)))
            conn.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-ua', 'th-ua', 'idle', ?, ?)",
                (iso_ago(30), json.dumps({"pendingBackgroundTasks": [{"taskId": "b1", "kind": "command", "awaited": True, "needsUserAction": True}]})),
            )
            # 2. Unawaited dev-server command -> MUST NOT hold completion (done for completed, error for failed)
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('th-dev', 'p1', 'Dev Server', 'antigravity', ?, NULL, NULL, '{}', 'pt-dev')",
                (iso_ago(20),),
            )
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-dev', 'th-dev', 1, 'completed', ?, ?)", (iso_ago(50), iso_ago(20)))
            conn.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-dev', 'th-dev', 'idle', ?, ?)",
                (iso_ago(20), json.dumps({"pendingBackgroundTasks": [{"taskId": "b2", "kind": "command", "description": "npm run dev"}]})),
            )
            # 3. Run status 'waiting' without pending request -> MUST be working, not waiting
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('th-rw', 'p1', 'Checkpoint Wait', 'antigravity', ?, NULL, NULL, '{}', NULL)",
                (iso_ago(15),),
            )
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-rw', 'th-rw', 1, 'waiting', ?, NULL)", (iso_ago(15),))
            # 4. Forked thread approval stays on fork, NOT rolled up onto source thread
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('th-src', 'p1', 'Source Thread', 'antigravity', ?, NULL, NULL, '{}', NULL)",
                (iso_ago(100),),
            )
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-src', 'th-src', 1, 'completed', ?, ?)", (iso_ago(120), iso_ago(100)))
            fork_payload = json.dumps({"lineage": {"parentThreadId": "th-src", "rootThreadId": "th-src", "relationshipToParent": "fork"}})
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('th-fork', 'p1', 'Forked Thread', 'antigravity', ?, NULL, NULL, ?, NULL)",
                (iso_ago(10), fork_payload),
            )
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-fork', 'th-fork', 1, 'running', ?, NULL)", (iso_ago(10),))
            conn.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES ('req-fork', 'th-fork', 'command', 'pending', ?)", (iso_ago(5),))
            # 5. Pending auth_refresh request MUST NOT mark thread waiting
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('th-auth', 'p1', 'Auth Refresh', 'antigravity', ?, NULL, NULL, '{}', NULL)",
                (iso_ago(12),),
            )
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-auth', 'th-auth', 1, 'running', ?, NULL)", (iso_ago(12),))
            conn.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES ('req-auth', 'th-auth', 'auth_refresh', 'pending', ?)", (iso_ago(5),))
            # 6. 20-minute-old completion: idle on cold start Poll 1 AND MUST stay idle on Poll 2
            conn.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES ('th-old20', 'p1', 'Old 20m Done', 'antigravity', ?, NULL, NULL, '{}', NULL)",
                (iso_ago(1200),),
            )
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-old20', 'th-old20', 1, 'completed', ?, ?)", (iso_ago(1300), iso_ago(1200)))
            conn.commit()
            conn.close()

            with (
                mock.patch.object(ar, "T3_DB", db),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "get_hypr_clients", return_value=([], "", "", True)),
                mock.patch.object(ar, "scan_proc_tree", return_value=({}, {})),
                mock.patch.object(ar, "load_hooks", return_value=[]),
                mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                mock.patch.object(ar, "signal_waybar"),
            ):
                snap1 = ar.build_snapshot(emit_nudges=True)
                by1 = {a["id"]: a for a in snap1["agents"]}
                self.assertEqual(by1["t3:th-ua"]["status"], "waiting")
                self.assertEqual(by1["t3:th-dev"]["status"], "done")
                self.assertEqual(by1["t3:th-rw"]["status"], "working")
                self.assertEqual(by1["t3:th-fork"]["status"], "waiting")
                self.assertEqual(by1["t3:th-src"]["status"], "done")
                self.assertEqual(by1["t3:th-auth"]["status"], "working")
                self.assertEqual(by1["t3:th-old20"]["status"], "idle")

                # Poll 2 after cold start: 20m-old completion MUST stay idle (no Ready resurgence or recall)
                snap2 = ar.build_snapshot(emit_nudges=True)
                by2 = {a["id"]: a for a in snap2["agents"]}
                self.assertEqual(by2["t3:th-old20"]["status"], "idle")
                self.assertEqual(snap2["nudges"], [])

    def test_round3_turn_items_pr_watch_nested_term_shared_pid_and_empty_warm(self) -> None:
        now = time.time()
        # 1. Nested terminal barrier: kitty A -> zsh -> kitty B -> zsh -> claude MUST NOT duplicate onto kitty A
        clients_nested = [
            {"class": "kitty", "address": "0xA", "workspace": {"id": 1}, "title": "zsh", "pid": 100},
            {"class": "kitty", "address": "0xB", "workspace": {"id": 2}, "title": "Fix bug", "pid": 200},
        ]
        children_nested = {100: [101], 101: [200], 200: [201], 201: [202]}
        info_nested = {
            100: ("kitty", "kitty", "/tmp"),
            101: ("zsh", "zsh", "/tmp"),
            200: ("kitty", "kitty", "/tmp"),
            201: ("zsh", "zsh", "/tmp"),
            202: ("claude", "/usr/bin/claude", "/home/dev/app"),
        }
        hook_nested = {"kind": "claude", "status": "waiting", "ts": now - 3, "message": "Approve", "cwd": "/home/dev/app", "agent_pid": 202, "ancestors": [202, 201, 200, 101, 100]}
        agents_nested, _ = ar.collect_terminal_agents(clients_nested, children_nested, info_nested, [hook_nested], now)
        self.assertEqual([a["id"] for a in agents_nested], ["win:0xB"])
        self.assertEqual(agents_nested[0]["status"], "waiting")

        # 2. Shared-PID: two Claude windows with unbound waiting hook MUST NOT infer Done, and surfaces waiting row
        #    PLUS Codex CLI in shared-PID terminal stays detected after spinner stops via prev_map
        clients_sh = [
            {"class": "com.mitchellh.ghostty", "address": "0x1", "workspace": {"id": 2}, "title": "✳ Fix login bug", "pid": 500},
            {"class": "com.mitchellh.ghostty", "address": "0x2", "workspace": {"id": 2}, "title": "✳ Refactor auth", "pid": 500},
            {"class": "com.mitchellh.ghostty", "address": "0x3", "workspace": {"id": 3}, "title": "myrepo", "pid": 500},
        ]
        children_sh = {500: [501, 502, 503]}
        info_sh = {
            500: ("ghostty", "ghostty", "/tmp"),
            501: ("claude", "/usr/bin/claude", "/home/dev/repo-x"),
            502: ("claude", "/usr/bin/claude", "/home/dev/repo-y"),
            503: ("codex", "/usr/bin/codex", "/home/dev/myrepo"),
        }
        prev_sh = {
            "win:0x1": {"kind": "claude", "status": "working", "status_since": now - 20},
            "win:0x3": {"kind": "codex", "status": "working", "status_since": now - 20},
        }
        unbound_wait_hook = {"kind": "claude", "status": "waiting", "ts": now - 2, "message": "Approve Bash", "cwd": "/home/dev/repo-x", "agent_pid": 501, "ancestors": [500, 501]}
        agents_sh, _ = ar.collect_terminal_agents(clients_sh, children_sh, info_sh, [unbound_wait_hook], now, prev_map=prev_sh)
        by_sh = {a["id"]: a for a in agents_sh}
        self.assertIn("win:0x3", by_sh)
        self.assertEqual(by_sh["win:0x3"]["kind"], "codex")
        self.assertTrue(by_sh["win:0x1"]["suppressIdleDone"])
        self.assertIn("hook:claude:501", by_sh)
        self.assertEqual(by_sh["hook:claude:501"]["status"], "waiting")

        # 3. T3 secret_request / link_request, PR watch, stable user_action_bg without timestamp, and empty-snapshot warm start
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = root / "statev2.sqlite"
            conn = make_t3_db(db)
            conn.execute("ALTER TABLE orchestration_v2_projection_threads ADD COLUMN active_provider_thread_id TEXT")
            conn.executescript(
                """
                CREATE TABLE orchestration_v2_projection_provider_threads (
                  provider_thread_id TEXT PRIMARY KEY,
                  thread_id TEXT NOT NULL,
                  status TEXT,
                  updated_at TEXT,
                  payload_json TEXT NOT NULL
                );
                CREATE TABLE orchestration_v2_projection_turn_items (
                  turn_item_id TEXT PRIMARY KEY,
                  thread_id TEXT NOT NULL,
                  run_id TEXT,
                  type TEXT NOT NULL,
                  status TEXT NOT NULL,
                  updated_at TEXT
                );
                """
            )
            # Active run with waiting secret_request -> waiting
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-sec', 'p1', 'Secret Thread', 'antigravity', ?, NULL, NULL, '{}', NULL)", (iso_ago(10),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-sec', 'th-sec', 1, 'running', ?, NULL)", (iso_ago(20),))
            conn.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES ('ti-sec', 'th-sec', 'r-sec', 'secret_request', 'waiting', ?)", (iso_ago(5),))
            # Completed run with waiting link_request -> waiting
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-lnk', 'p1', 'Link Thread', 'antigravity', ?, NULL, NULL, '{}', NULL)", (iso_ago(15),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-lnk', 'th-lnk', 1, 'completed', ?, ?)", (iso_ago(30), iso_ago(15)))
            conn.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES ('ti-lnk', 'th-lnk', 'r-lnk', 'link_request', 'waiting', ?)", (iso_ago(12),))
            # Completed run with active PR watch -> working
            pr_payload = json.dumps({"pullRequests": [{"host": "github.com", "repository": "a/b", "number": 7, "watch": {"until": "merged", "checksPending": True}}]})
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-pr', 'p1', 'PR Watch', 'antigravity', ?, NULL, NULL, ?, NULL)", (iso_ago(25), pr_payload))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-pr', 'th-pr', 1, 'completed', ?, ?)", (iso_ago(40), iso_ago(25)))
            # Un-timestamped needsUserAction bg task whose thread updated_at bumps -> MUST NOT re-fire after ack
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-ua2', 'p1', 'Stable UA', 'antigravity', ?, NULL, NULL, '{}', 'pt-ua2')", (iso_ago(30),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-ua2', 'th-ua2', 1, 'completed', ?, ?)", (iso_ago(50), iso_ago(30)))
            conn.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-ua2', 'th-ua2', 'idle', ?, ?)", (iso_ago(30), json.dumps({"pendingBackgroundTasks": [{"taskId": "same-task", "kind": "command", "awaited": True, "needsUserAction": True}]})))
            conn.commit()
            conn.close()

            with (
                mock.patch.object(ar, "T3_DB", db),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "signal_waybar"),
            ):
                # Empty cold start commits last_commit_at
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"t3": [], "terminal": [], "herdr": []}, {"t3": True, "terminal": True, "herdr": True}, "", "")):
                    snap0 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(snap0["agents"], [])

                # Next poll sees the first blocked agent -> MUST immediately nudge (warm_state uses last_commit_at)
                with (
                    mock.patch.object(ar, "get_hypr_clients", return_value=([], "", "", True)),
                    mock.patch.object(ar, "scan_proc_tree", return_value=({}, {})),
                    mock.patch.object(ar, "load_hooks", return_value=[]),
                    mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                ):
                    snap1 = ar.build_snapshot(emit_nudges=True)
                    by1 = {a["id"]: a for a in snap1["agents"]}
                    self.assertEqual(by1["t3:th-sec"]["status"], "waiting")
                    self.assertEqual(by1["t3:th-lnk"]["status"], "waiting")
                    self.assertEqual(by1["t3:th-pr"]["status"], "working")
                    self.assertEqual(by1["t3:th-ua2"]["status"], "waiting")
                    self.assertIn("t3:th-sec", {n["agentId"] for n in snap1["nudges"]})

                    # Ack th-ua2, then bump thread updated_at by 10s -> MUST NOT re-fire or un-ack
                    ar.cmd_ack("t3:th-ua2")
                    c2 = sqlite3.connect(db)
                    c2.execute("UPDATE orchestration_v2_projection_threads SET updated_at=? WHERE thread_id='th-ua2'", (iso_ago(1),))
                    c2.commit()
                    c2.close()
                    snap2 = ar.build_snapshot(emit_nudges=True)
                    self.assertNotIn("t3:th-ua2", {n["agentId"] for n in snap2["nudges"]})
                    by2 = {a["id"]: a for a in snap2["agents"]}
                    self.assertTrue(by2["t3:th-ua2"]["acked"])

    def test_round4_failed_run_pr_watch_nested_hook_ambiguous_view_and_bg_ua_shrink(self) -> None:
        now = time.time()
        # 1. Nested terminal: ghostty(100)->zsh(101)->claude(102) and zsh(101)->kitty(200)->zsh(201)->claude(202)
        #    Inner waiting hook (5s old) MUST NOT hijack outer ghostty's own done hook (60s old).
        clients_nest = [
            {"class": "com.mitchellh.ghostty", "address": "0xOUTER", "workspace": {"id": 1}, "title": "✳ Outer", "pid": 100},
            {"class": "kitty", "address": "0xINNER", "workspace": {"id": 2}, "title": "✳ Inner", "pid": 200},
        ]
        children_nest = {100: [101], 101: [102, 200], 200: [201], 201: [202]}
        info_nest = {
            100: ("ghostty", "ghostty", "/tmp"),
            101: ("zsh", "zsh", "/tmp"),
            102: ("claude", "/usr/bin/claude", "/home/dev/outer"),
            200: ("kitty", "kitty", "/tmp"),
            201: ("zsh", "zsh", "/tmp"),
            202: ("claude", "/usr/bin/claude", "/home/dev/inner"),
        }
        hooks_nest = [
            {"kind": "claude", "status": "waiting", "ts": now - 5, "message": "Inner perm", "cwd": "/home/dev/inner", "agent_pid": 202, "ancestors": [202, 201, 200, 101, 100]},
            {"kind": "claude", "status": "done", "ts": now - 60, "message": "", "cwd": "/home/dev/outer", "agent_pid": 102, "ancestors": [102, 101, 100]},
        ]
        agents_nest, _ = ar.collect_terminal_agents(clients_nest, children_nest, info_nest, hooks_nest, now)
        by_nest = {a["id"]: a for a in agents_nest}
        self.assertEqual(by_nest["win:0xINNER"]["status"], "waiting")
        self.assertEqual(by_nest["win:0xOUTER"]["status"], "done")

        # 2. Failed T3 run with active PR watch -> MUST be error (never parked in working),
        #    and >2h old failed run with active PR watch -> MUST be idle (never parked in working)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = root / "statev2.sqlite"
            conn = make_t3_db(db)
            pr_payload = json.dumps({"pullRequests": [{"host": "github.com", "repository": "a/b", "number": 9, "watch": {"until": "merged", "checksPending": True}}]})
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-fail-pr', 'p1', 'Failed PR', 'antigravity', ?, NULL, NULL, ?)", (iso_ago(20), pr_payload))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-fpr', 'th-fail-pr', 1, 'failed', ?, ?)", (iso_ago(40), iso_ago(20)))
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-old-fail', 'p1', 'Old Failed PR', 'antigravity', ?, NULL, NULL, ?)", (iso_ago(9000), pr_payload))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-ofpr', 'th-old-fail', 1, 'failed', ?, ?)", (iso_ago(9100), iso_ago(9000)))
            conn.commit()
            conn.close()
            with mock.patch.object(ar, "T3_DB", db):
                t3_agents = ar.collect_t3_agents({"workspace": 2, "address": "0x2"}, now, {})
            by_t3 = {a["id"]: a for a in t3_agents}
            self.assertEqual(by_t3["t3:th-fail-pr"]["status"], "error")
            self.assertEqual(by_t3["t3:th-old-fail"]["status"], "idle")

            # 3. Ambiguous shared-PID hook row is NOT auto-acked or muted when borrowed window is focused,
            #    AND shrinking bg_ua:a,b -> bg_ua:b keeps ack without re-alerting, while adding c DOES alert
            amb_row = {
                "id": "hook:claude:301",
                "source": "terminal",
                "kind": "claude",
                "title": "repo-b",
                "project": "repo-b",
                "status": "waiting",
                "detail": "Approve Bash",
                "workspace": 2,
                "address": "0xA",
                "ambiguousAddress": True,
                "threadId": "",
                "updatedAt": now - 1,
                "eventTs": now - 1,
            }
            ua_row_ab = {
                "id": "t3:th-multi-ua",
                "source": "t3",
                "kind": "t3",
                "title": "Multi UA",
                "project": "demo",
                "status": "waiting",
                "detail": "Needs your action",
                "workspace": 2,
                "address": "0x2",
                "threadId": "th-multi-ua",
                "updatedAt": now - 10,
                "eventTs": 0.0,
                "episodeKey": "bg_ua:a,b",
            }
            with (
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "signal_waybar"),
            ):
                # Warm daemon with initial empty commit
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"t3": [], "terminal": [], "herdr": []}, {"t3": True, "terminal": True, "herdr": True}, "0xA", "A")):
                    ar.build_snapshot(emit_nudges=True)
                # Poll 1: 0xA is focused, but amb_row has ambiguousAddress=True -> MUST still emit critical nudge
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"t3": [dict(ua_row_ab)], "terminal": [dict(amb_row)], "herdr": []}, {"t3": True, "terminal": True, "herdr": True}, "0xA", "A")):
                    s1 = ar.build_snapshot(emit_nudges=True)
                self.assertIn("hook:claude:301", {n["agentId"] for n in s1["nudges"]})
                self.assertIn("t3:th-multi-ua", {n["agentId"] for n in s1["nudges"]})

                # Ack Multi UA, then resolve task 'a' so only 'b' remains -> MUST stay acked with 0 nudges
                ar.cmd_ack("t3:th-multi-ua")
                ua_row_b = dict(ua_row_ab, episodeKey="bg_ua:b")
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"t3": [ua_row_b], "terminal": [dict(amb_row)], "herdr": []}, {"t3": True, "terminal": True, "herdr": True}, "0xA", "A")):
                    s2 = ar.build_snapshot(emit_nudges=True)
                self.assertNotIn("t3:th-multi-ua", {n["agentId"] for n in s2["nudges"]})
                self.assertTrue({a["id"]: a for a in s2["agents"]}["t3:th-multi-ua"]["acked"])

                # Adding brand-new task 'c' (bg_ua:b,c) -> MUST re-alert and clear ack
                ua_row_bc = dict(ua_row_ab, episodeKey="bg_ua:b,c")
                with mock.patch.object(ar, "_collect_all_raw", return_value=({"t3": [ua_row_bc], "terminal": [dict(amb_row)], "herdr": []}, {"t3": True, "terminal": True, "herdr": True}, "0xA", "A")):
                    s3 = ar.build_snapshot(emit_nudges=True)
                self.assertIn("t3:th-multi-ua", {n["agentId"] for n in s3["nudges"]})
                self.assertFalse({a["id"]: a for a in s3["agents"]}["t3:th-multi-ua"]["acked"])

    def test_round5_held_queue_cancelled_rerun_stale_link_multi_req_nested_claude_and_posttooluse(self) -> None:
        now = time.time()
        # 1. Nested claude -p child (110) inside outer claude (102) MUST NOT override outer waiting/working hook
        clients_sub = [
            {"class": "kitty", "address": "0xK1", "workspace": {"id": 2}, "title": "✳ Repo", "pid": 100},
        ]
        children_sub = {100: [101], 101: [102], 102: [110]}
        info_sub = {
            100: ("kitty", "kitty", "/tmp"),
            101: ("zsh", "zsh", "/tmp"),
            102: ("claude", "/usr/bin/claude", "/home/dev/repo"),
            110: ("claude", "/usr/bin/claude -p helper", "/home/dev/repo"),
        }
        hooks_sub = [
            {"kind": "claude", "status": "done", "ts": now - 2, "message": "", "cwd": "/home/dev/repo", "agent_pid": 110, "ancestors": [110, 102, 101, 100]},
            {"kind": "claude", "status": "waiting", "ts": now - 20, "message": "Approve Bash", "cwd": "/home/dev/repo", "agent_pid": 102, "ancestors": [102, 101, 100]},
        ]
        agents_sub, _ = ar.collect_terminal_agents(clients_sub, children_sub, info_sub, hooks_sub, now)
        self.assertEqual(agents_sub[0]["status"], "waiting")
        self.assertEqual(agents_sub[0]["detail"], "Approve Bash")

        # 2. PostToolUse for unrelated tool (Read) or subagent (agent_id) MUST NOT erase waiting(Bash);
        #    PostToolUse for matching main-agent Bash DOES clear waiting -> working
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hdir = root / "hooks"
            with (
                mock.patch.object(ar, "HOOKS_DIR", hdir),
                mock.patch.object(ar, "signal_waybar"),
            ):
                def fire_hook(ev: str, payload: dict) -> dict:
                    fake_in = mock.Mock()
                    fake_in.isatty.return_value = False
                    fake_in.read.return_value = json.dumps(payload)
                    with mock.patch.object(ar.sys, "stdin", fake_in):
                        ar.cmd_hook(ev)
                    return json.loads((hdir / f"{payload['session_id']}.json").read_text())

                r1 = fire_hook("notification", {"session_id": "s1", "notification_type": "permission_prompt", "message": "Claude needs your permission to use Bash"})
                self.assertEqual(r1["status"], "waiting")
                self.assertEqual(r1["waiting_tool"], "Bash")
                # Concurrent Read PostToolUse must keep waiting
                r2 = fire_hook("posttooluse", {"session_id": "s1", "tool_name": "Read"})
                self.assertEqual(r2["status"], "waiting")
                # Subagent unrelated-tool PostToolUse must keep waiting
                r3 = fire_hook("posttooluse", {"session_id": "s1", "tool_name": "Read", "agent_id": "sub-1"})
                self.assertEqual(r3["status"], "waiting")
                # Main-agent Bash PostToolUse clears waiting -> working
                r4 = fire_hook("posttooluse", {"session_id": "s1", "tool_name": "Bash"})
                self.assertEqual(r4["status"], "working")

            # 3. Held queued run, cancelled started rerun, expired link_request, and set-based multi-request waiting
            db = root / "statev2.sqlite"
            conn = make_t3_db(db)
            conn.execute("ALTER TABLE orchestration_v2_projection_runs ADD COLUMN payload_json TEXT")
            conn.executescript(
                """
                CREATE TABLE orchestration_v2_projection_turn_items (
                  turn_item_id TEXT PRIMARY KEY,
                  thread_id TEXT NOT NULL,
                  run_id TEXT,
                  type TEXT NOT NULL,
                  status TEXT NOT NULL,
                  updated_at TEXT
                );
                """
            )
            # 3a. Failed run followed by held queued run (queueHeld=true) -> MUST be error, not working
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-held', 'p1', 'Held Queue', 'antigravity', ?, NULL, NULL, '{}')", (iso_ago(15),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-h1', 'th-held', 1, 'failed', ?, ?, ?)", (iso_ago(40), iso_ago(20), json.dumps({"startedAt": iso_ago(39)})))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-h2', 'th-held', 2, 'queued', ?, NULL, ?)", (iso_ago(15), json.dumps({"queueHeld": True})))

            # 3b. Completed run -> acked -> started rerun cancelled -> MUST be idle, NEVER re-fire Done
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-can', 'p1', 'Cancel Rerun', 'antigravity', ?, NULL, NULL, '{}')", (iso_ago(10),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-c1', 'th-can', 1, 'completed', ?, ?, ?)", (iso_ago(600), iso_ago(500), json.dumps({"startedAt": iso_ago(599)})))

            # 3c. Old link_request from run 1 superseded by completed run 2 -> MUST NOT be waiting
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-oldlnk', 'p1', 'Old Link', 'antigravity', ?, NULL, NULL, '{}')", (iso_ago(30),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-l1', 'th-oldlnk', 1, 'completed', ?, ?, ?)", (iso_ago(200), iso_ago(150), json.dumps({"startedAt": iso_ago(199)})))
            conn.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES ('ti-oldlnk', 'th-oldlnk', 'r-l1', 'link_request', 'waiting', ?)", (iso_ago(160),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-l2', 'th-oldlnk', 2, 'completed', ?, ?, ?)", (iso_ago(60), iso_ago(30), json.dumps({"startedAt": iso_ago(59)})))

            # 3d. Multi-request waiting set: q1 pending -> ack -> q2 arrives (MUST nudge!) -> q1 resolved (MUST NOT re-nudge!)
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-mreq', 'p1', 'Multi Req', 'antigravity', ?, NULL, NULL, '{}')", (iso_ago(20),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-mr1', 'th-mreq', 1, 'running', ?, NULL, ?)", (iso_ago(40), json.dumps({"startedAt": iso_ago(39)})))
            conn.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES ('q1', 'th-mreq', 'command', 'pending', ?)", (iso_ago(20),))
            conn.commit()
            conn.close()

            with (
                mock.patch.object(ar, "T3_DB", db),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "get_hypr_clients", return_value=([], "", "", True)),
                mock.patch.object(ar, "scan_proc_tree", return_value=({}, {})),
                mock.patch.object(ar, "load_hooks", return_value=[]),
                mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                mock.patch.object(ar, "signal_waybar"),
            ):
                s1 = ar.build_snapshot(emit_nudges=True)
                by1 = {a["id"]: a for a in s1["agents"]}
                self.assertEqual(by1["t3:th-held"]["status"], "error")
                self.assertEqual(by1["t3:th-oldlnk"]["status"], "done")
                self.assertEqual(by1["t3:th-can"]["status"], "done")
                self.assertEqual(by1["t3:th-mreq"]["status"], "waiting")

                # Ack th-can and th-mreq
                ar.cmd_ack("t3:th-can")
                ar.cmd_ack("t3:th-mreq")

                # Start rerun on th-can AND add q2 on th-mreq
                c2 = sqlite3.connect(db)
                c2.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-c2', 'th-can', 2, 'running', ?, NULL, ?)", (iso_ago(5), json.dumps({"startedAt": iso_ago(4)})))
                c2.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES ('q2', 'th-mreq', 'command', 'pending', ?)", (iso_ago(2),))
                c2.commit()
                c2.close()
                s2 = ar.build_snapshot(emit_nudges=True)
                by2 = {a["id"]: a for a in s2["agents"]}
                self.assertEqual(by2["t3:th-can"]["status"], "working")
                self.assertIn("t3:th-mreq", {n["agentId"] for n in s2["nudges"]})
                self.assertFalse(by2["t3:th-mreq"]["acked"])

                # Now ack q2, cancel started rerun r-c2 on th-can, and resolve q1 leaving q2
                ar.cmd_ack("t3:th-mreq")
                c3 = sqlite3.connect(db)
                c3.execute("UPDATE orchestration_v2_projection_runs SET status='cancelled', completed_at=? WHERE run_id='r-c2'", (iso_ago(1),))
                c3.execute("UPDATE orchestration_v2_projection_runtime_requests SET status='resolved' WHERE runtime_request_id='q1'")
                c3.commit()
                c3.close()
                s3 = ar.build_snapshot(emit_nudges=True)
                by3 = {a["id"]: a for a in s3["agents"]}
                self.assertEqual(by3["t3:th-can"]["status"], "idle")
                self.assertNotIn("t3:th-can", {n["agentId"] for n in s3["nudges"]})
                self.assertNotIn("t3:th-mreq", {n["agentId"] for n in s3["nudges"]})
                self.assertTrue(by3["t3:th-mreq"]["acked"])

    def test_round6_subagent_posttool_info_notif_ghost_claude_cap_and_lineage(self) -> None:
        now = time.time()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hdir = root / "hooks"
            with (
                mock.patch.object(ar, "HOOKS_DIR", hdir),
                mock.patch.object(ar, "signal_waybar"),
            ):
                def fire_hook(ev: str, payload: dict) -> dict | None:
                    fake_in = mock.Mock()
                    fake_in.isatty.return_value = False
                    fake_in.read.return_value = json.dumps(payload)
                    with mock.patch.object(ar.sys, "stdin", fake_in):
                        ar.cmd_hook(ev)
                    fp = hdir / f"{payload['session_id']}.json"
                    return json.loads(fp.read_text()) if fp.exists() else None

                # 1. Stop -> subagent PostToolUse MUST NOT overwrite done -> working
                fire_hook("stop", {"session_id": "bg1"})
                after_sub = fire_hook("posttooluse", {"session_id": "bg1", "tool_name": "Read", "agent_id": "sub-9"})
                self.assertEqual(after_sub["status"], "done")

                # 2. Informational Claude notifications MUST NOT create sticky waiting
                for ntype in ("auth_success", "agent_completed", "elicitation_complete", "quota_auto_resume_fired"):
                    after_info = fire_hook("notification", {"session_id": "bg1", "notification_type": ntype, "message": "info"})
                    self.assertEqual(after_info["status"], "done")

                # 3. Subagent PostToolUse matching exact waiting_tool and waiting_agent_id clears waiting -> working
                fire_hook("notification", {"session_id": "bg2", "notification_type": "permission_prompt", "agent_id": "sub-2", "message": "Claude needs your permission to use Bash"})
                cleared = fire_hook("posttooluse", {"session_id": "bg2", "tool_name": "Bash", "agent_id": "sub-2"})
                self.assertEqual(cleared["status"], "working")

            # 4. Shared-PID ghost Claude: Claude exits in A (now shell path), still alive in B -> A dropped, B gets waiting hook
            clients = [
                {"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 2}, "title": "~/work/repo-a", "pid": 700},
                {"class": "com.mitchellh.ghostty", "address": "0xB", "workspace": {"id": 2}, "title": "✳ Fix login", "pid": 700},
            ]
            children = {700: [701, 702]}
            info = {
                700: ("ghostty", "ghostty", "/tmp"),
                701: ("zsh", "zsh", "/home/dev/repo-a"),
                702: ("claude", "/usr/bin/claude", "/home/dev/repo-b"),
            }
            prev_map = {"win:0xA": {"kind": "claude", "status": "idle"}, "win:0xB": {"kind": "claude", "status": "working"}}
            hook_b = {"kind": "claude", "status": "waiting", "ts": now - 2, "message": "Approve", "cwd": "/home/dev/repo-b", "agent_pid": 702, "ancestors": [702, 700]}
            agents, _ = ar.collect_terminal_agents(clients, children, info, [hook_b], now, prev_map=prev_map)
            self.assertEqual([a["id"] for a in agents], ["win:0xB"])
            self.assertEqual(agents[0]["status"], "waiting")

            # 5. T3: 7 completions ALL become done (no 5-slot cap drop), coordinator-answered child user_input ignored,
            #    and sideChat / workflowStep threads excluded from top-level rows
            db = root / "statev2.sqlite"
            conn = make_t3_db(db)
            conn.execute("ALTER TABLE orchestration_v2_projection_runtime_requests ADD COLUMN payload_json TEXT")
            for i in range(7):
                conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?,'p1',?,'antigravity',?,NULL,NULL,'{}')", (f"th-d{i}", f"Done {i}", iso_ago(10 + i)))
                conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,1,'completed',?,?)", (f"rd-{i}", f"th-d{i}", iso_ago(60), iso_ago(10 + i)))
            # Coordinator-answered child user_input (userOnly absent/false) MUST NOT flip root to waiting
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-coord','p1','Coord Root','antigravity',?,NULL,NULL,'{}')", (iso_ago(5),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rcoord','th-coord',1,'running',?,NULL)", (iso_ago(20),))
            sub_p = json.dumps({"creationSource": "mcp", "lineage": {"parentThreadId": "th-coord", "rootThreadId": "th-coord", "relationshipToParent": "subagent"}})
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-csub','p1','Coord Sub','claudeAgent',?,NULL,NULL,?)", (iso_ago(5), sub_p))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rcsub','th-csub',1,'running',?,NULL)", (iso_ago(15),))
            conn.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES ('req-coord','th-csub','user_input','pending',?,'{}')", (iso_ago(4),))
            # sideChat and workflowStep threads MUST NOT appear as top-level agents
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-side','p1','Side Chat','antigravity',?,NULL,NULL,?)", (iso_ago(3), json.dumps({"lineage": {"sideChat": True}})))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rside','th-side',1,'completed',?,?)", (iso_ago(10), iso_ago(3)))
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-wf','p1','WF Step','antigravity',?,NULL,NULL,?)", (iso_ago(3), json.dumps({"lineage": {"workflowStep": True}})))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('rwf','th-wf',1,'completed',?,?)", (iso_ago(10), iso_ago(3)))
            conn.commit()
            conn.close()

            with mock.patch.object(ar, "T3_DB", db):
                t3_rows = ar.collect_t3_agents({"workspace": 2, "address": "0x2"}, now, {})
            by_id = {a["id"]: a for a in t3_rows}
            for i in range(7):
                self.assertEqual(by_id[f"t3:th-d{i}"]["status"], "done")
            self.assertEqual(by_id["t3:th-coord"]["status"], "working")
            self.assertNotIn("t3:th-side", by_id)
            self.assertNotIn("t3:th-wf", by_id)

    def test_round7_shared_pid_nested_dedup_and_sibling_subagent_posttool(self) -> None:
        now = time.time()
        # 1. Shared-PID terminal: nested `claude -p` child hook MUST be skipped, AND an older superseded
        #    `waiting` hook for the same agent_pid MUST NOT spawn a phantom unbound waiting row.
        clients = [
            {"class": "com.mitchellh.ghostty", "address": "0x1", "workspace": {"id": 2}, "title": "✳ Alpha", "pid": 800},
            {"class": "com.mitchellh.ghostty", "address": "0x2", "workspace": {"id": 2}, "title": "✳ Beta", "pid": 800},
        ]
        children = {800: [801, 802], 801: [803]}
        info = {
            800: ("ghostty", "ghostty", "/tmp"),
            801: ("claude", "/usr/bin/claude", "/home/dev/alpha"),
            802: ("claude", "/usr/bin/claude", "/home/dev/beta"),
            803: ("claude", "/usr/bin/claude -p summarize", "/home/dev/alpha"),
        }
        hooks = [
            # Nested claude -p hook (newest!) MUST be filtered out because ancestor 801 is a live claude PID
            {"kind": "claude", "status": "done", "ts": now - 1, "message": "", "cwd": "/home/dev/alpha", "agent_pid": 803, "ancestors": [803, 801, 800]},
            # Interactive 801 newest session is done, older session for same PID 801 was waiting (superseded!)
            {"kind": "claude", "status": "done", "ts": now - 4, "message": "", "cwd": "/home/dev/alpha", "agent_pid": 801, "ancestors": [801, 800]},
            {"kind": "claude", "status": "waiting", "ts": now - 40, "message": "Old prompt", "cwd": "/home/dev/alpha", "agent_pid": 801, "ancestors": [801, 800]},
            # Interactive 802 is working
            {"kind": "claude", "status": "working", "ts": now - 6, "message": "Running Read", "cwd": "/home/dev/beta", "agent_pid": 802, "ancestors": [802, 800]},
        ]
        agents, _ = ar.collect_terminal_agents(clients, children, info, hooks, now)
        by_id = {a["id"]: a for a in agents}
        self.assertEqual(set(by_id.keys()), {"win:0x1", "win:0x2"})
        self.assertEqual(by_id["win:0x1"]["status"], "done")
        self.assertEqual(by_id["win:0x2"]["status"], "working")

        # 2. Sibling subagent PostToolUse MUST NOT clear main agent's or another subagent's pending permission prompt
        with tempfile.TemporaryDirectory() as td:
            hdir = Path(td) / "hooks"
            with (
                mock.patch.object(ar, "HOOKS_DIR", hdir),
                mock.patch.object(ar, "signal_waybar"),
            ):
                def fire(ev: str, payload: dict) -> dict | None:
                    fake_in = mock.Mock()
                    fake_in.isatty.return_value = False
                    fake_in.read.return_value = json.dumps(payload)
                    with mock.patch.object(ar.sys, "stdin", fake_in):
                        ar.cmd_hook(ev)
                    fp = hdir / f"{payload['session_id']}.json"
                    return json.loads(fp.read_text()) if fp.exists() else None

                # Main agent waits on Bash -> sub-B finishes Bash -> MUST stay waiting -> main finishes Bash -> working
                fire("notification", {"session_id": "sib1", "notification_type": "permission_prompt", "message": "Claude needs your permission to use Bash"})
                after_sub_b = fire("posttooluse", {"session_id": "sib1", "tool_name": "Bash", "agent_id": "sub-B"})
                self.assertEqual(after_sub_b["status"], "waiting")
                after_main = fire("posttooluse", {"session_id": "sib1", "tool_name": "Bash"})
                self.assertEqual(after_main["status"], "working")

                # sub-A waits on Bash -> sub-B and main finishing Bash MUST NOT clear -> sub-A clears
                fire("notification", {"session_id": "sib2", "notification_type": "permission_prompt", "agent_id": "sub-A", "message": "Claude needs your permission to use Bash"})
                self.assertEqual(fire("posttooluse", {"session_id": "sib2", "tool_name": "Bash", "agent_id": "sub-B"})["status"], "waiting")
                self.assertEqual(fire("posttooluse", {"session_id": "sib2", "tool_name": "Bash"})["status"], "waiting")
                self.assertEqual(fire("posttooluse", {"session_id": "sib2", "tool_name": "Bash", "agent_id": "sub-A"})["status"], "working")

    def test_round8_shared_pid_cwd_boundary_oneshot_spinner_codex_compact_and_sidechat(self) -> None:
        now = time.time()
        # 1. Short folder names ("api", "go") MUST NOT substring-match unrelated titles ("Rapid", "django")
        clients_swap = [
            {"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 1}, "title": "✳ Fix django model", "pid": 900},
            {"class": "com.mitchellh.ghostty", "address": "0xB", "workspace": {"id": 2}, "title": "⠂ Rapid prototyping", "pid": 900},
        ]
        children_swap = {900: [901, 902]}
        info_swap = {
            900: ("ghostty", "ghostty", "/tmp"),
            901: ("claude", "/usr/bin/claude", "/home/u/go"),
            902: ("claude", "/usr/bin/claude", "/home/u/api"),
        }
        hooks_swap = [
            {"kind": "claude", "status": "waiting", "ts": now - 3, "message": "Approve Bash", "cwd": "/home/u/api", "agent_pid": 902, "ancestors": [902, 900]},
            {"kind": "claude", "status": "working", "ts": now - 4, "message": "Running", "cwd": "/home/u/go", "agent_pid": 901, "ancestors": [901, 900]},
        ]
        agents_swap, _ = ar.collect_terminal_agents(clients_swap, children_swap, info_swap, hooks_swap, now)
        by_swap = {a["id"]: a for a in agents_swap}
        self.assertEqual(by_swap["win:0xB"]["status"], "working")
        self.assertNotEqual(by_swap["win:0xA"]["project"], "go")
        self.assertIn("hook:claude:902", by_swap)
        self.assertEqual(by_swap["hook:claude:902"]["status"], "waiting")

        # 2. Lone titled Claude window MUST NOT adopt sibling `omp -> claude -p` hook
        clients_one = [
            {"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 1}, "title": "✳ Fix login bug", "pid": 910},
            {"class": "com.mitchellh.ghostty", "address": "0xB", "workspace": {"id": 2}, "title": "π beta session", "pid": 910},
        ]
        children_one = {910: [911, 912], 912: [913]}
        info_one = {
            910: ("ghostty", "ghostty", "/tmp"),
            911: ("claude", "/usr/bin/claude", "/home/u/alpha"),
            912: ("omp", "/usr/bin/omp", "/home/u/beta"),
            913: ("claude", "/usr/bin/claude -p summarize", "/home/u/beta"),
        }
        hooks_one = [
            {"kind": "claude", "status": "done", "ts": now - 2, "message": "", "cwd": "/home/u/beta", "agent_pid": 913, "ancestors": [913, 912, 910]},
        ]
        agents_one, _ = ar.collect_terminal_agents(clients_one, children_one, info_one, hooks_one, now)
        by_one = {a["id"]: a for a in agents_one}
        self.assertEqual(by_one["win:0xA"]["status"], "idle")
        self.assertEqual(by_one["win:0xA"]["project"], "")

        # 3. All ambiguous sibling Claude windows actively spinning -> suppress stale unbound waiting hook
        clients_spin = [
            {"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 1}, "title": "⠂ Fix login bug", "pid": 920},
            {"class": "com.mitchellh.ghostty", "address": "0xB", "workspace": {"id": 2}, "title": "⠐ Write docs", "pid": 920},
        ]
        children_spin = {920: [921, 922]}
        info_spin = {
            920: ("ghostty", "ghostty", "/tmp"),
            921: ("claude", "/usr/bin/claude", "/home/u/proj"),
            922: ("claude", "/usr/bin/claude", "/home/u/other"),
        }
        hooks_spin = [
            {"kind": "claude", "status": "waiting", "ts": now - 5, "message": "Approve Bash", "cwd": "/home/u/proj", "agent_pid": 921, "ancestors": [921, 920]},
        ]
        agents_spin, _ = ar.collect_terminal_agents(clients_spin, children_spin, info_spin, hooks_spin, now)
        self.assertEqual({a["id"] for a in agents_spin}, {"win:0xA", "win:0xB"})
        self.assertTrue(all(a["status"] == "working" for a in agents_spin))

        # 4. Shared-PID Codex with plain titles and empty prev_map IS tracked (and stays tracked across polls)
        clients_cdx = [
            {"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 1}, "title": "Ghostty", "pid": 930},
            {"class": "com.mitchellh.ghostty", "address": "0xB", "workspace": {"id": 2}, "title": "Ghostty", "pid": 930},
        ]
        children_cdx = {930: [931]}
        info_cdx = {
            930: ("ghostty", "ghostty", "/tmp"),
            931: ("codex", "/usr/bin/codex", "/home/u/myrepo"),
        }
        agents_cdx, _ = ar.collect_terminal_agents(clients_cdx, children_cdx, info_cdx, [], now, prev_map={})
        self.assertEqual([(a["id"], a["kind"], a["title"]) for a in agents_cdx], [("proc:codex:931", "codex", "myrepo")])
        self.assertTrue(agents_cdx[0]["ambiguousAddress"])

        # 5. T3 automatic idle /compact stays idle (never false Done), AND sideChat needsUserAction rolls up to root
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "statev2.sqlite"
            conn = make_t3_db(db)
            conn.execute("ALTER TABLE orchestration_v2_projection_threads ADD COLUMN active_provider_thread_id TEXT")
            conn.execute("ALTER TABLE orchestration_v2_projection_runs ADD COLUMN payload_json TEXT")
            conn.executescript(
                """
                CREATE TABLE orchestration_v2_projection_messages (
                  message_id TEXT PRIMARY KEY,
                  thread_id TEXT NOT NULL,
                  role TEXT NOT NULL,
                  payload_json TEXT NOT NULL
                );
                CREATE TABLE orchestration_v2_projection_provider_threads (
                  provider_thread_id TEXT PRIMARY KEY,
                  thread_id TEXT NOT NULL,
                  status TEXT,
                  updated_at TEXT,
                  payload_json TEXT NOT NULL
                );
                """
            )
            # Old finished thread (2h ago) + recent silent idle /compact run (10s ago) -> MUST stay idle
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-cmp','p1','Old finished thread','antigravity',?,NULL,NULL,'{}',NULL)", (iso_ago(10),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-old','th-cmp',1,'completed',?,?,?)", (iso_ago(7400), iso_ago(7200), "{}"))
            conn.execute("INSERT INTO orchestration_v2_projection_messages VALUES ('m-cmp','th-cmp','user',?)", (json.dumps({"text": "/compact", "idleCompaction": "beforeCacheExpires", "createdBy": "agent", "creationSource": "server", "attachments": []}),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-cmp','th-cmp',2,'completed',?,?,?)", (iso_ago(20), iso_ago(10), json.dumps({"userMessageId": "m-cmp"})))

            # Completed root + sideChat with pendingBackgroundTasks needsUserAction=true -> root MUST be waiting
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-root','p1','Root Thread','antigravity',?,NULL,NULL,'{}',NULL)", (iso_ago(30),))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-root','th-root',1,'completed',?,?,?)", (iso_ago(50), iso_ago(30), "{}"))
            sc_payload = json.dumps({"lineage": {"rootThreadId": "th-root", "parentThreadId": "th-root", "sideChat": True}})
            conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th-sc','p1','Side Chat','antigravity',?,NULL,NULL,?,'pt-sc')", (iso_ago(10), sc_payload))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r-sc','th-sc',1,'completed',?,?,?)", (iso_ago(25), iso_ago(15), "{}"))
            conn.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt-sc','th-sc','idle',?,?)", (iso_ago(10), json.dumps({"pendingBackgroundTasks": [{"taskId": "bg-sc", "kind": "command", "awaited": True, "needsUserAction": True, "needsUserActionAt": iso_ago(8)}]})))
            conn.commit()
            conn.close()

            with mock.patch.object(ar, "T3_DB", db):
                t3_rows = ar.collect_t3_agents({"workspace": 2, "address": "0x2"}, now, {})
            by_t3 = {a["id"]: a for a in t3_rows}
            self.assertEqual(by_t3["t3:th-cmp"]["status"], "idle")
            self.assertEqual(by_t3["t3:th-root"]["status"], "waiting")
            self.assertNotIn("t3:th-sc", by_t3)

    def test_round9_split_pane_proc_kind_shared_codex_spinner_and_action_required(self) -> None:
        now = time.time()
        # 1. Single terminal window with 2 sibling Claude tabs/panes: blocked tab B MUST surface as waiting
        clients_tab = [
            {"class": "kitty", "address": "0xA", "workspace": {"id": 2}, "title": "✳ task a", "pid": 1000},
        ]
        children_tab = {1000: [1001, 1002], 1001: [1003], 1002: [1004]}
        info_tab = {
            1000: ("kitty", "kitty", "/tmp"),
            1001: ("zsh", "zsh", "/home/u/projA"),
            1002: ("zsh", "zsh", "/home/u/projB"),
            1003: ("claude", "/usr/bin/claude", "/home/u/projA"),
            1004: ("claude", "/usr/bin/claude", "/home/u/projB"),
        }
        hooks_tab = [
            {"kind": "claude", "status": "done", "ts": now - 900, "message": "", "cwd": "/home/u/projA", "agent_pid": 1003, "ancestors": [1003, 1001, 1000]},
            {"kind": "claude", "status": "waiting", "ts": now - 5, "message": "Approve Bash", "cwd": "/home/u/projB", "agent_pid": 1004, "ancestors": [1004, 1002, 1000]},
        ]
        agents_tab, _ = ar.collect_terminal_agents(clients_tab, children_tab, info_tab, hooks_tab, now)
        by_tab = {a["id"]: a for a in agents_tab}
        self.assertIn("pane:0xA:1004", by_tab)
        self.assertEqual(by_tab["pane:0xA:1004"]["status"], "waiting")
        self.assertEqual(by_tab["pane:0xA:1004"]["project"], "projB")

        # 2. _detect_proc_kind must match executable/script basename only (never substring like /bin/claude-creds-watch)
        self.assertEqual(ar._detect_proc_kind("python3", "/usr/bin/python3 /home/u/.local/bin/claude-creds-watch"), "")
        self.assertEqual(ar._detect_proc_kind("tail", "tail -f /usr/local/bin/codex.log"), "")
        self.assertEqual(ar._detect_proc_kind("ompi_info", "/usr/bin/ompi_info --all"), "")
        self.assertEqual(ar._detect_proc_kind("less", "less /usr/bin/agy-wrapper"), "")
        self.assertEqual(ar._detect_proc_kind("node", "/usr/bin/node /usr/lib/codex/bin/codex.js"), "codex")

        # 3. Shared-PID terminal: Claude window `✳ Fix bug` + Codex spinner window `⠋ repo` (or `⠋ work`)
        #    MUST classify Codex window as codex working without creating a duplicate proc:codex row.
        clients_sh = [
            {"class": "com.mitchellh.ghostty", "address": "0x1", "workspace": {"id": 1}, "title": "✳ Fix bug", "pid": 1100},
            {"class": "com.mitchellh.ghostty", "address": "0x2", "workspace": {"id": 2}, "title": "⠋ repo", "pid": 1100},
        ]
        children_sh = {1100: [1101, 1102]}
        info_sh = {
            1100: ("ghostty", "ghostty", "/tmp"),
            1101: ("claude", "/usr/bin/claude", "/home/u/fix"),
            1102: ("codex", "/usr/bin/codex", "/home/u/repo"),
        }
        agents_sh, _ = ar.collect_terminal_agents(clients_sh, children_sh, info_sh, [], now)
        self.assertEqual(
            [(a["id"], a["kind"], a["status"]) for a in agents_sh],
            [("win:0x1", "claude", "idle"), ("win:0x2", "codex", "working")],
        )

        # 4. Codex `[ ! ] Action Required | repo` (and blinking `[ . ] Action Required`) MUST be waiting, never Done
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            c1 = [{"class": "kitty", "address": "0xC", "workspace": {"id": 2}, "title": "⠋ repo", "pid": 1200}]
            c2 = [{"class": "kitty", "address": "0xC", "workspace": {"id": 2}, "title": "[ ! ] Action Required | repo", "pid": 1200}]
            c3 = [{"class": "kitty", "address": "0xC", "workspace": {"id": 2}, "title": "[ . ] Action Required | repo", "pid": 1200}]
            ch_c = {1200: [1201]}
            inf_c = {1200: ("kitty", "kitty", "/tmp"), 1201: ("codex", "/usr/bin/codex", "/home/u/repo")}
            with (
                mock.patch.object(ar, "T3_DB", root / "none.sqlite"),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "scan_proc_tree", return_value=(ch_c, inf_c)),
                mock.patch.object(ar, "load_hooks", return_value=[]),
                mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                mock.patch.object(ar, "signal_waybar"),
            ):
                with mock.patch.object(ar, "get_hypr_clients", return_value=(c1, "", "", True)):
                    s1 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s1["agents"][0]["status"], "working")

                with mock.patch.object(ar, "get_hypr_clients", return_value=(c2, "", "", True)):
                    s2 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s2["agents"][0]["status"], "waiting")
                self.assertEqual(s2["agents"][0]["title"], "repo")
                self.assertEqual(len(s2["nudges"]), 1)
                self.assertEqual(s2["nudges"][0]["kind"], "critical")
                self.assertIn("Action required", s2["nudges"][0]["body"])

                # Blinking [ . ] Action Required MUST stay waiting without re-firing a second nudge
                with mock.patch.object(ar, "get_hypr_clients", return_value=(c3, "", "", True)):
                    s3 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s3["agents"][0]["status"], "waiting")
                self.assertEqual(s3["nudges"], [])

    def test_round10_multi_tab_title_isolation_sibling_done_and_oneshot_argv(self) -> None:
        now = time.time()
        # 1. Multi-tab single window where topic title matches neither cwd: spinner or '✳' on active tab
        #    MUST NOT mask background tab A's waiting hook OR flip tab A's working hook to idle!
        c_spin = [{"class": "kitty", "address": "0xA", "workspace": {"id": 2}, "title": "⠐ Refactor tests", "pid": 2000}]
        c_idle = [{"class": "kitty", "address": "0xA", "workspace": {"id": 2}, "title": "✳ Refactor tests", "pid": 2000}]
        ch_tab = {2000: [2001, 2002]}
        inf_tab = {
            2000: ("kitty", "kitty", "/tmp"),
            2001: ("claude", "/usr/bin/claude", "/home/u/alpha"),
            2002: ("claude", "/usr/bin/claude", "/home/u/beta"),
        }
        h_wait = [
            {"kind": "claude", "status": "waiting", "ts": now - 5, "message": "Approve", "cwd": "/home/u/alpha", "agent_pid": 2001, "ancestors": [2001, 2000]},
            {"kind": "claude", "status": "working", "ts": now - 4, "message": "Running", "cwd": "/home/u/beta", "agent_pid": 2002, "ancestors": [2002, 2000]},
        ]
        ag_w, _ = ar.collect_terminal_agents(c_spin, ch_tab, inf_tab, h_wait, now)
        by_w = {a["id"]: a for a in ag_w}
        self.assertEqual(by_w["pane:0xA:2001"]["status"], "waiting")
        self.assertEqual(by_w["pane:0xA:2002"]["status"], "working")

        h_work = [
            {"kind": "claude", "status": "working", "ts": now - 60, "message": "Running", "cwd": "/home/u/alpha", "agent_pid": 2001, "ancestors": [2001, 2000]},
            {"kind": "claude", "status": "done", "ts": now - 3, "message": "", "cwd": "/home/u/beta", "agent_pid": 2002, "ancestors": [2002, 2000]},
        ]
        ag_i, _ = ar.collect_terminal_agents(c_idle, ch_tab, inf_tab, h_work, now)
        by_i = {a["id"]: a for a in ag_i}
        self.assertEqual(by_i["pane:0xA:2001"]["status"], "working")
        self.assertEqual(by_i["pane:0xA:2002"]["status"], "done")

        # 2. _is_oneshot_agent_cmd must preserve argv boundaries and NOT treat interactive prompts as one-shot
        self.assertFalse(ar._is_oneshot_agent_cmd("codex", "codex\x00fix the exec helper"))
        self.assertFalse(ar._is_oneshot_agent_cmd("codex", "codex fix the exec helper"))
        self.assertTrue(ar._is_oneshot_agent_cmd("codex", "codex\x00exec\x00fix tests"))
        self.assertTrue(ar._is_oneshot_agent_cmd("codex", "codex --model gpt-5 exec fix"))
        self.assertFalse(ar._is_oneshot_agent_cmd("claude", "claude\x00explain what grep -p does"))
        self.assertFalse(ar._is_oneshot_agent_cmd("claude", "claude explain what grep -p does"))
        self.assertTrue(ar._is_oneshot_agent_cmd("claude", "claude\x00-p\x00summarize"))
        self.assertTrue(ar._is_oneshot_agent_cmd("claude", "/usr/bin/claude --model sonnet -p summarize"))

        # 3. Shared-PID sibling waiting hook MUST NOT swallow another sibling's fresh 'done' hook (and persists after approval)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ch_sh = {2100: [2101, 2102]}
            inf_sh = {
                2100: ("ghostty", "ghostty", "/tmp"),
                2101: ("claude", "/usr/bin/claude", "/home/u/alpha"),
                2102: ("claude", "/usr/bin/claude", "/home/u/beta"),
            }
            c_both_spin = [
                {"class": "com.mitchellh.ghostty", "address": "0x1", "workspace": {"id": 1}, "title": "⠂ Fix login", "pid": 2100},
                {"class": "com.mitchellh.ghostty", "address": "0x2", "workspace": {"id": 2}, "title": "⠐ Write docs", "pid": 2100},
            ]
            c_a_wait_b_spin = [
                {"class": "com.mitchellh.ghostty", "address": "0x1", "workspace": {"id": 1}, "title": "✳ Fix login", "pid": 2100},
                {"class": "com.mitchellh.ghostty", "address": "0x2", "workspace": {"id": 2}, "title": "⠐ Write docs", "pid": 2100},
            ]
            c_both_idle = [
                {"class": "com.mitchellh.ghostty", "address": "0x1", "workspace": {"id": 1}, "title": "✳ Fix login", "pid": 2100},
                {"class": "com.mitchellh.ghostty", "address": "0x2", "workspace": {"id": 2}, "title": "✳ Write docs", "pid": 2100},
            ]
            c_a_spin_b_idle = [
                {"class": "com.mitchellh.ghostty", "address": "0x1", "workspace": {"id": 1}, "title": "⠂ Fix login", "pid": 2100},
                {"class": "com.mitchellh.ghostty", "address": "0x2", "workspace": {"id": 2}, "title": "✳ Write docs", "pid": 2100},
            ]
            with (
                mock.patch.object(ar, "T3_DB", root / "none.sqlite"),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "scan_proc_tree", return_value=(ch_sh, inf_sh)),
                mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                mock.patch.object(ar, "signal_waybar"),
            ):
                with (
                    mock.patch.object(ar, "get_hypr_clients", return_value=(c_both_spin, "", "", True)),
                    mock.patch.object(ar, "load_hooks", return_value=[]),
                ):
                    ar.build_snapshot(emit_nudges=True)

                h_step2 = [{"kind": "claude", "status": "waiting", "ts": now - 5, "message": "Approve", "cwd": "/home/u/alpha", "agent_pid": 2101, "ancestors": [2101, 2100]}]
                with (
                    mock.patch.object(ar, "get_hypr_clients", return_value=(c_a_wait_b_spin, "", "", True)),
                    mock.patch.object(ar, "load_hooks", return_value=h_step2),
                ):
                    s2 = ar.build_snapshot(emit_nudges=True)
                self.assertIn("hook:claude:2101", {a["id"] for a in s2["agents"]})

                # Step 3: B finishes with a Stop hook while A is still waiting -> B's completion MUST surface + nudge!
                h_step3 = [
                    {"kind": "claude", "status": "done", "ts": now - 2, "message": "", "cwd": "/home/u/beta", "agent_pid": 2102, "ancestors": [2102, 2100]},
                    h_step2[0],
                ]
                with (
                    mock.patch.object(ar, "get_hypr_clients", return_value=(c_both_idle, "", "", True)),
                    mock.patch.object(ar, "load_hooks", return_value=h_step3),
                ):
                    s3 = ar.build_snapshot(emit_nudges=True)
                by_s3 = {a["id"]: a for a in s3["agents"]}
                self.assertEqual(by_s3["hook:claude:2102"]["status"], "done")
                self.assertIn("hook:claude:2102", {n["agentId"] for n in s3["nudges"]})

                # Step 4: A is approved and working -> B's done row stays visible cleanly without re-nudging
                h_step4 = [
                    {"kind": "claude", "status": "working", "ts": now - 1, "message": "Running", "cwd": "/home/u/alpha", "agent_pid": 2101, "ancestors": [2101, 2100]},
                    h_step3[0],
                ]
                with (
                    mock.patch.object(ar, "get_hypr_clients", return_value=(c_a_spin_b_idle, "", "", True)),
                    mock.patch.object(ar, "load_hooks", return_value=h_step4),
                ):
                    s4 = ar.build_snapshot(emit_nudges=True)
                by_s4 = {a["id"]: a for a in s4["agents"]}
                self.assertEqual(by_s4["hook:claude:2102"]["status"], "done")
                self.assertEqual(s4["nudges"], [])

    def test_round11_idle_prompt_herdr_done_stable_pane_ids_and_shared_untitled_wait(self) -> None:
        now = time.time()
        # 1. Claude's 60s idle_prompt MUST NOT overwrite an unread 'done' hook record
        with tempfile.TemporaryDirectory() as td:
            hdir = Path(td) / "hooks"
            with (
                mock.patch.object(ar, "HOOKS_DIR", hdir),
                mock.patch.object(ar, "signal_waybar"),
            ):
                def fire(ev: str, payload: dict) -> dict | None:
                    fake_in = mock.Mock()
                    fake_in.isatty.return_value = False
                    fake_in.read.return_value = json.dumps(payload)
                    with mock.patch.object(ar.sys, "stdin", fake_in):
                        ar.cmd_hook(ev)
                    fp = hdir / f"{payload['session_id']}.json"
                    return json.loads(fp.read_text()) if fp.exists() else None

                fire("stop", {"session_id": "ip1"})
                after_idle = fire("notification", {"session_id": "ip1", "notification_type": "idle_prompt", "message": "Claude is waiting for your input"})
                self.assertEqual(after_idle["status"], "done")

        # 2. Herdr 'done' maps to done across blocked -> done, nudges once, and stays idle after ack
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            seq = [
                "PANE KIND STATUS TITLE\nw1:p2 claude working Build\n",
                "PANE KIND STATUS TITLE\nw1:p2 claude blocked Build\n",
                "PANE KIND STATUS TITLE\nw1:p2 claude done Build\n",
                "PANE KIND STATUS TITLE\nw1:p2 claude done Build\n",
            ]
            with (
                mock.patch.object(ar, "T3_DB", root / "none.sqlite"),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "get_hypr_clients", return_value=([], "", "", True)),
                mock.patch.object(ar, "scan_proc_tree", return_value=({}, {})),
                mock.patch.object(ar, "load_hooks", return_value=[]),
                mock.patch.object(ar, "signal_waybar"),
                mock.patch.object(ar.subprocess, "check_output", side_effect=seq),
            ):
                s1 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s1["agents"][0]["status"], "working")
                s2 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s2["agents"][0]["status"], "waiting")
                s3 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s3["agents"][0]["status"], "done")
                self.assertEqual(len(s3["nudges"]), 1)
                ar.cmd_ack("herdr:w1:p2")
                s4 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(s4["agents"][0]["status"], "idle")
                self.assertEqual(s4["nudges"], [])

        # 3. Multi-agent dedicated window: row IDs MUST NOT flip on tab title switch or when a 2nd agent joins
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ch_m = {3000: [3001, 3002]}
            inf_m = {
                3000: ("ghostty", "ghostty", "/tmp"),
                3001: ("claude", "/usr/bin/claude", "/home/u/frontend"),
                3002: ("claude", "/usr/bin/claude", "/home/u/backend"),
            }
            h_m = [
                {"kind": "claude", "status": "working", "ts": now - 10, "message": "Running", "cwd": "/home/u/frontend", "agent_pid": 3001, "ancestors": [3001, 3000]},
                {"kind": "claude", "status": "idle", "ts": now - 60, "message": "", "cwd": "/home/u/backend", "agent_pid": 3002, "ancestors": [3002, 3000]},
            ]
            c_fe = [{"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 1}, "title": "⠐ Fix frontend bug", "pid": 3000}]
            c_be = [{"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 1}, "title": "✳ Refactor backend", "pid": 3000}]
            with (
                mock.patch.object(ar, "T3_DB", root / "none.sqlite"),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "scan_proc_tree", return_value=(ch_m, inf_m)),
                mock.patch.object(ar, "load_hooks", return_value=h_m),
                mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                mock.patch.object(ar, "signal_waybar"),
            ):
                with mock.patch.object(ar, "get_hypr_clients", return_value=(c_fe, "", "", True)):
                    m1 = ar.build_snapshot(emit_nudges=True)
                with mock.patch.object(ar, "get_hypr_clients", return_value=(c_be, "", "", True)):
                    m2 = ar.build_snapshot(emit_nudges=True)
                by_m2 = {a["id"]: a for a in m2["agents"]}
                self.assertEqual(set(by_m2.keys()), {"pane:0xA:3001", "pane:0xA:3002"})
                self.assertEqual(by_m2["pane:0xA:3001"]["status"], "working")
                self.assertEqual(by_m2["pane:0xA:3002"]["status"], "idle")
                self.assertEqual(m2["nudges"], [])

            # Starting a 2nd agent in a single-agent acked window preserves win:0xB identity & ack
            root2 = Path(td) / "r2"
            ch_1 = {3100: [3101]}
            inf_1 = {3100: ("ghostty", "ghostty", "/tmp"), 3101: ("claude", "/usr/bin/claude", "/home/u/one")}
            ch_2 = {3100: [3101, 3102]}
            inf_2 = {
                3100: ("ghostty", "ghostty", "/tmp"),
                3101: ("claude", "/usr/bin/claude", "/home/u/one"),
                3102: ("claude", "/usr/bin/claude", "/home/u/two"),
            }
            c_b = [{"class": "com.mitchellh.ghostty", "address": "0xB", "workspace": {"id": 1}, "title": "✳ one", "pid": 3100}]
            h_b = [{"kind": "claude", "status": "done", "ts": now - 5, "message": "", "cwd": "/home/u/one", "agent_pid": 3101, "ancestors": [3101, 3100]}]
            with (
                mock.patch.object(ar, "T3_DB", root2 / "none.sqlite"),
                mock.patch.object(ar, "RUNTIME_DIR", root2),
                mock.patch.object(ar, "STATE_FILE", root2 / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root2 / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root2),
                mock.patch.object(ar, "ACKED_FILE", root2 / "acked.json"),
                mock.patch.object(ar, "get_hypr_clients", return_value=(c_b, "", "", True)),
                mock.patch.object(ar, "load_hooks", return_value=h_b),
                mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                mock.patch.object(ar, "signal_waybar"),
            ):
                with mock.patch.object(ar, "scan_proc_tree", return_value=(ch_1, inf_1)):
                    ar.build_snapshot(emit_nudges=True)
                ar.cmd_ack("win:0xB")
                with mock.patch.object(ar, "scan_proc_tree", return_value=(ch_2, inf_2)):
                    b2 = ar.build_snapshot(emit_nudges=True)
                by_b2 = {a["id"]: a for a in b2["agents"]}
                self.assertEqual(set(by_b2.keys()), {"win:0xB", "pane:0xB:3102"})
                self.assertEqual(by_b2["win:0xB"]["status"], "idle")
                self.assertEqual(b2["nudges"], [])

        # 4. Shared-PID terminal: titled window A binds in 2a, untitled window B's blocked Claude MUST still surface
        ch_u = {3200: [3201, 3202], 3201: [3211], 3202: [3212]}
        inf_u = {
            3200: ("kitty", "kitty", "/tmp"),
            3201: ("zsh", "zsh", "/home/u/proj-a"),
            3202: ("zsh", "zsh", "/home/u/proj-b"),
            3211: ("claude", "/usr/bin/claude", "/home/u/proj-a"),
            3212: ("claude", "/usr/bin/claude", "/home/u/proj-b"),
        }
        cl_u = [
            {"class": "kitty", "address": "0x1", "workspace": {"id": 2}, "pid": 3200, "title": "✳ proj-a cleanup"},
            {"class": "kitty", "address": "0x2", "workspace": {"id": 3}, "pid": 3200, "title": "u@host: ~"},
        ]
        hk_u = [
            {"kind": "claude", "status": "waiting", "message": "Approve Bash", "cwd": "/home/u/proj-b", "pid": 3212, "agent_pid": 3212, "ancestors": [3212, 3202, 3200], "ts": now - 2},
            {"kind": "claude", "status": "done", "message": "", "cwd": "/home/u/proj-a", "pid": 3211, "agent_pid": 3211, "ancestors": [3211, 3201, 3200], "ts": now - 600},
        ]
        ag_u, _ = ar.collect_terminal_agents(cl_u, ch_u, inf_u, hk_u, now, prev_map={})
        by_u = {a["id"]: a for a in ag_u}
        self.assertIn("hook:claude:3212", by_u)
        self.assertEqual(by_u["hook:claude:3212"]["status"], "waiting")
        self.assertEqual(by_u["hook:claude:3212"]["workspace"], 3)

    def test_round12_same_repo_tabs_tab_switch_herdr_idle_outage_and_shared_done_linger(self) -> None:
        now = time.time()
        # 1. Two Claude tabs in the SAME repo (/home/dev/swarmbar): title naming repo is ambiguous,
        #    so tab B's spinner MUST NOT hide tab A's waiting hook and tab B's '✳' MUST NOT flip A to idle.
        ch_sr = {4000: [4001, 4002]}
        inf_sr = {
            4000: ("ghostty", "ghostty", "/tmp"),
            4001: ("claude", "/usr/bin/claude", "/home/dev/swarmbar"),
            4002: ("claude", "/usr/bin/claude", "/home/dev/swarmbar"),
        }
        c_sr_spin = [{"class": "com.mitchellh.ghostty", "address": "0xS", "workspace": {"id": 1}, "title": "⠂ Refactor swarmbar collector", "pid": 4000}]
        h_sr_wait = [
            {"kind": "claude", "status": "waiting", "ts": now - 5, "message": "Approve", "cwd": "/home/dev/swarmbar", "agent_pid": 4001, "ancestors": [4001, 4000]},
            {"kind": "claude", "status": "working", "ts": now - 4, "message": "Run", "cwd": "/home/dev/swarmbar", "agent_pid": 4002, "ancestors": [4002, 4000]},
        ]
        ag_sr, _ = ar.collect_terminal_agents(c_sr_spin, ch_sr, inf_sr, h_sr_wait, now)
        by_sr = {a["id"]: a for a in ag_sr}
        self.assertEqual(by_sr["pane:0xS:4001"]["status"], "waiting")
        self.assertTrue(by_sr["pane:0xS:4001"]["ambiguousAddress"])

        # 2. Tab switch for hookless Codex in multi-tab window MUST NOT trigger false working->idle->done
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ch_cx = {4100: [4101, 4102]}
            inf_cx = {
                4100: ("ghostty", "ghostty", "/tmp"),
                4101: ("codex", "/usr/bin/codex", "/home/dev/swarmbar"),
                4102: ("codex", "/usr/bin/codex", "/home/dev/other"),
            }
            c_cx1 = [{"class": "com.mitchellh.ghostty", "address": "0xC", "workspace": {"id": 1}, "title": "⠂ swarmbar", "pid": 4100}]
            c_cx2 = [{"class": "com.mitchellh.ghostty", "address": "0xC", "workspace": {"id": 1}, "title": "notes", "pid": 4100}]
            with (
                mock.patch.object(ar, "T3_DB", root / "none.sqlite"),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "scan_proc_tree", return_value=(ch_cx, inf_cx)),
                mock.patch.object(ar, "load_hooks", return_value=[]),
                mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                mock.patch.object(ar, "signal_waybar"),
            ):
                with mock.patch.object(ar, "get_hypr_clients", return_value=(c_cx1, "", "", True)):
                    cx1 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual({a["id"]: a["status"] for a in cx1["agents"]}["pane:0xC:4101"], "working")
                with mock.patch.object(ar, "get_hypr_clients", return_value=(c_cx2, "", "", True)):
                    cx2 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual({a["id"]: a["status"] for a in cx2["agents"]}["pane:0xC:4101"], "idle")
                self.assertEqual(cx2["nudges"], [])

        # 3. Herdr: working->idle stays idle (no false Done), done->idle stays idle, and >30s outage keeps ack
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            t_cur = [now]
            with (
                mock.patch.object(ar, "T3_DB", root / "none.sqlite"),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "get_hypr_clients", return_value=([], "", "", True)),
                mock.patch.object(ar, "scan_proc_tree", return_value=({}, {})),
                mock.patch.object(ar, "load_hooks", return_value=[]),
                mock.patch.object(ar, "signal_waybar"),
                mock.patch.object(ar.time, "time", side_effect=lambda: t_cur[0]),
            ):
                with mock.patch.object(ar.subprocess, "check_output", return_value="PANE KIND STATUS TITLE\nw1:p1 claude working Task\n"):
                    ar.build_snapshot(emit_nudges=True)
                t_cur[0] += 5
                # working -> idle (already seen in Herdr) MUST stay idle with no Done nudge
                with mock.patch.object(ar.subprocess, "check_output", return_value="PANE KIND STATUS TITLE\nw1:p1 claude idle Task\n"):
                    h2 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(h2["agents"][0]["status"], "idle")
                self.assertEqual(h2["nudges"], [])

                # idle -> done -> ack -> 40s outage -> recovery still done MUST stay acked/idle with no re-toast
                t_cur[0] += 5
                with mock.patch.object(ar.subprocess, "check_output", return_value="PANE KIND STATUS TITLE\nw1:p1 claude done Task\n"):
                    h3 = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(h3["agents"][0]["status"], "done")
                self.assertEqual(len(h3["nudges"]), 1)
                ar.cmd_ack("herdr:w1:p1")
                t_cur[0] += 45
                with mock.patch.object(ar.subprocess, "check_output", side_effect=RuntimeError("timeout")):
                    h_out = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(h_out["agents"], [])
                t_cur[0] += 5
                with mock.patch.object(ar.subprocess, "check_output", return_value="PANE KIND STATUS TITLE\nw1:p1 claude done Task\n"):
                    h_rec = ar.build_snapshot(emit_nudges=True)
                self.assertEqual(h_rec["agents"][0]["status"], "idle")
                self.assertTrue(h_rec["agents"][0]["acked"])
                self.assertEqual(h_rec["nudges"], [])

        # 4. Shared-PID: old acked completion (600s ago) MUST NOT resurface when sibling blocks,
        #    AND lingering unbound done row MUST NOT suppress subsequent sibling completions after approval!
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            t_cur = [now]
            ch_3 = {4200: [4201, 4202, 4203]}
            inf_3 = {
                4200: ("ghostty", "ghostty", "/tmp"),
                4201: ("claude", "/usr/bin/claude", "/home/u/p1"),
                4202: ("claude", "/usr/bin/claude", "/home/u/p2"),
                4203: ("claude", "/usr/bin/claude", "/home/u/p3"),
            }
            def mk_wins(t0, t1, t2):
                return [
                    {"class": "com.mitchellh.ghostty", "address": "0xw0", "workspace": {"id": 1}, "title": t0, "pid": 4200},
                    {"class": "com.mitchellh.ghostty", "address": "0xw1", "workspace": {"id": 1}, "title": t1, "pid": 4200},
                    {"class": "com.mitchellh.ghostty", "address": "0xw2", "workspace": {"id": 1}, "title": t2, "pid": 4200},
                ]
            with (
                mock.patch.object(ar, "T3_DB", root / "none.sqlite"),
                mock.patch.object(ar, "RUNTIME_DIR", root),
                mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", root),
                mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                mock.patch.object(ar, "scan_proc_tree", return_value=(ch_3, inf_3)),
                mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                mock.patch.object(ar, "signal_waybar"),
                mock.patch.object(ar.time, "time", side_effect=lambda: t_cur[0]),
            ):
                # P2 finished 600s ago and was acked; P1 blocks now -> P2 MUST NOT resurface as phantom Ready
                h_old_p2 = {"kind": "claude", "status": "done", "ts": t_cur[0] - 600, "message": "", "cwd": "/home/u/p2", "agent_pid": 4202, "ancestors": [4202, 4200]}
                h_wait_p1 = {"kind": "claude", "status": "waiting", "ts": t_cur[0] - 2, "message": "Approve", "cwd": "/home/u/p1", "agent_pid": 4201, "ancestors": [4201, 4200]}
                with (
                    mock.patch.object(ar, "get_hypr_clients", return_value=(mk_wins("✳ Task A", "✳ Task B", "⠐ Task C"), "", "", True)),
                    mock.patch.object(ar, "load_hooks", return_value=[h_wait_p1, h_old_p2]),
                ):
                    r1 = ar.build_snapshot(emit_nudges=True)
                self.assertNotIn("hook:claude:4202", {a["id"] for a in r1["agents"]})
                self.assertEqual(r1["counts"]["done"], 0)

                # Now P2 runs and finishes WHILE P1 is blocked -> hook:claude:4202 surfaces as done
                t_cur[0] += 5
                h_new_p2 = {"kind": "claude", "status": "done", "ts": t_cur[0] - 1, "message": "", "cwd": "/home/u/p2", "agent_pid": 4202, "ancestors": [4202, 4200]}
                with (
                    mock.patch.object(ar, "get_hypr_clients", return_value=(mk_wins("✳ Task A", "✳ Task B", "⠐ Task C"), "", "", True)),
                    mock.patch.object(ar, "load_hooks", return_value=[h_new_p2, h_wait_p1]),
                ):
                    r2 = ar.build_snapshot(emit_nudges=True)
                self.assertIn("hook:claude:4202", {a["id"] for a in r2["agents"]})

                # P1 is approved (no longer waiting), then P3 finishes -> win:0xw2 MUST become done & nudge!
                t_cur[0] += 5
                h_work_p1 = {"kind": "claude", "status": "working", "ts": t_cur[0] - 2, "message": "Run", "cwd": "/home/u/p1", "agent_pid": 4201, "ancestors": [4201, 4200]}
                h_done_p3 = {"kind": "claude", "status": "done", "ts": t_cur[0] - 1, "message": "", "cwd": "/home/u/p3", "agent_pid": 4203, "ancestors": [4203, 4200]}
                with (
                    mock.patch.object(ar, "get_hypr_clients", return_value=(mk_wins("⠐ Task A", "✳ Task B", "✳ Task C"), "", "", True)),
                    mock.patch.object(ar, "load_hooks", return_value=[h_done_p3, h_work_p1, h_new_p2]),
                ):
                    r3 = ar.build_snapshot(emit_nudges=True)
                by_r3 = {a["id"]: a for a in r3["agents"]}
                self.assertEqual(by_r3["win:0xw2"]["status"], "done")
                self.assertIn("win:0xw2", {n["agentId"] for n in r3["nudges"]})

    def test_round13_shared_pid_unique_binding_crossed_guess_superseded_hook_and_single_done(self) -> None:
        now = time.time()

        def win(addr: str, title: str, pid: int) -> dict:
            return {"class": "com.mitchellh.ghostty", "address": addr, "workspace": {"id": 1}, "title": title, "pid": pid}

        def hook(status: str, apid: int, shell: int, term: int, cwd: str, age: float) -> dict:
            return {"kind": "claude", "status": status, "ts": now - age, "message": "Approve", "cwd": cwd,
                    "agent_pid": apid, "ancestors": [apid, shell, term]}

        def tree(term: int, *procs: tuple) -> tuple:
            children = {term: [shell for shell, _a, _c in procs]}
            info = {term: ("ghostty", "ghostty", "/tmp")}
            for shell, apid, cwd in procs:
                children[shell] = [apid]
                info[shell] = ("zsh", "zsh", cwd)
                info[apid] = ("claude", "/usr/bin/claude", cwd)
            return children, info

        # 1. Two windows and two sessions in ONE folder: the folder name cannot say which window is blocked
        children, info = tree(900, (901, 911, "/home/u/repo"), (902, 912, "/home/u/repo"))
        agents, _ = ar.collect_terminal_agents(
            [win("0xA", "✳ repo docs", 900), win("0xB", "✳ repo tests", 900)], children, info,
            [hook("waiting", 912, 902, 900, "/home/u/repo", 1), hook("done", 911, 901, 900, "/home/u/repo", 2)], now,
        )
        by_id = {a["id"]: a for a in agents}
        self.assertEqual([a["id"] for a in agents if a["status"] == "waiting"], ["hook:claude:912"])
        self.assertTrue(by_id["hook:claude:912"]["ambiguousAddress"])

        # 2. A topic title holding another session's folder name must not hide that session's prompt
        children, info = tree(100, (101, 102, "/home/u/api"), (103, 104, "/home/u/docs"))
        agents, _ = ar.collect_terminal_agents(
            [win("0xA", "⠂ Update docs for v2", 100), win("0xB", "✳ Review PR", 100)], children, info,
            [hook("waiting", 104, 103, 100, "/home/u/docs", 1), hook("working", 102, 101, 100, "/home/u/api", 9)], now,
        )
        self.assertEqual({a["id"]: a["status"] for a in agents}, {"win:0xA": "working", "win:0xB": "waiting"})

        # 3. An older hook file from a session the same process replaced (/clear) must not come back
        children, info = tree(100, (101, 102, "/home/u/swarmbar"), (103, 104, "/home/u/site"))
        agents, _ = ar.collect_terminal_agents(
            [win("0xA", "⠂ Fix swarmbar hook race", 100), win("0xB", "✳ Write manual", 100)], children, info,
            [hook("working", 102, 101, 100, "/home/u/swarmbar", 2), hook("idle", 104, 103, 100, "/home/u/site", 120),
             hook("waiting", 102, 101, 100, "/home/u/swarmbar", 1500)], now,
        )
        self.assertEqual({a["id"]: a["status"] for a in agents}, {"win:0xA": "working", "win:0xB": "idle"})

        # 4. More sessions than windows: one finished turn gives exactly one Done row and one nudge,
        #    also when the title flips one poll before the Stop hook is written
        children, info = tree(900, (901, 911, "/home/u/parser"), (902, 912, "/home/u/other"))
        for hook_is_late in (False, True):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                t_cur = [now]
                title = ["⠂ Fix bug"]
                hooks = [hook("working", 911, 901, 900, "/home/u/parser", 1)]
                with (
                    mock.patch.object(ar, "T3_DB", root / "none.sqlite"),
                    mock.patch.object(ar, "RUNTIME_DIR", root),
                    mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                    mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                    mock.patch.object(ar, "PERSIST_DIR", root),
                    mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                    mock.patch.object(ar, "scan_proc_tree", return_value=(children, info)),
                    mock.patch.object(ar, "load_hooks", side_effect=lambda *a, **k: list(hooks)),
                    mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                    mock.patch.object(ar, "get_hypr_clients", side_effect=lambda: (
                        [win("0xA", title[0], 900), win("0xB", "~/notes", 900)], "", "", True)),
                    mock.patch.object(ar, "signal_waybar"),
                    mock.patch.object(ar.time, "time", side_effect=lambda: t_cur[0]),
                ):
                    ar.build_snapshot(emit_nudges=True)
                    seen = []
                    title[0] = "✳ Fix bug"
                    if hook_is_late:
                        t_cur[0] += 2
                        seen += ar.build_snapshot(emit_nudges=True)["nudges"]
                    t_cur[0] += 2
                    hooks[:] = [{**hooks[0], "status": "done", "ts": t_cur[0] - 0.5}]
                    for _ in range(2):
                        snap = ar.build_snapshot(emit_nudges=True)
                        seen += snap["nudges"]
                        t_cur[0] += 2
                    self.assertEqual([a["id"] for a in snap["agents"] if a["status"] == "done"], ["hook:claude:911"])
                    self.assertEqual([n["agentId"] for n in seen], ["hook:claude:911"])

    def test_round14_oneshot_window_side_chat_waits_spinner_before_folder_and_hidden_tab(self) -> None:
        now = time.time()

        def win(addr: str, title: str, pid: int) -> dict:
            return {"class": "com.mitchellh.ghostty", "address": addr, "workspace": {"id": 1}, "title": title, "pid": pid}

        def hook(status: str, apid: int, ancestors: list, cwd: str) -> dict:
            return {"kind": "claude", "status": status, "ts": now - 2, "message": "Approve", "cwd": cwd,
                    "agent_pid": apid, "ancestors": ancestors}

        # 1. A script running `claude -p` in its own window is not an agent session
        children = {100: [101], 101: [102], 102: [103]}
        info = {101: ("zsh", "zsh", "/home/u/proj"), 102: ("bash", "bash\x00./batch.sh", "/home/u/proj"),
                103: ("claude", "claude\x00-p\x00summarize this", "/home/u/proj")}
        agents, _ = ar.collect_terminal_agents(
            [win("0xA", "~/proj", 100)], children, info,
            [hook("done", 103, [103, 102, 101, 100], "/home/u/proj")], now,
        )
        self.assertEqual(agents, [])

        # 2. Single-process terminal: the spinner window is the busy agent, not the shell in its folder
        children = {500: [501, 502], 501: [600]}
        info = {501: ("zsh", "zsh", "/home/u/shopfront"), 600: ("claude", "claude", "/home/u/shopfront"),
                502: ("zsh", "zsh", "/home/u/shopfront")}
        wins = [win("0xCLAUDE", "⠂ Fix checkout bug", 500), win("0xSHELL", "u@host:~/shopfront", 500)]
        for hooks in ([], [hook("working", 600, [600, 501, 500], "/home/u/shopfront")]):
            agents, _ = ar.collect_terminal_agents(wins, children, info, hooks, now)
            self.assertEqual([(a["address"], a["status"]) for a in agents], [("0xCLAUDE", "working")])

        # 3. One window, claude in a background tab: the window title says nothing about it
        shell_title = [win("0xW", "u@host:~/notes", 500)]
        agents, _ = ar.collect_terminal_agents(
            shell_title, children, info, [hook("waiting", 600, [600, 501, 500], "/home/u/shopfront")], now,
        )
        self.assertEqual([(a["id"], a["status"], a["ambiguousAddress"]) for a in agents], [("win:0xW", "waiting", True)])
        agents, _ = ar.collect_terminal_agents(
            shell_title, children, info, [], now, prev_map={"win:0xW": {"status": "working"}},
        )
        self.assertEqual([(a["status"], a["ambiguousAddress"]) for a in agents], [("working", True)])
        agents, _ = ar.collect_terminal_agents([win("0xW", "✳ Fix checkout bug", 500)], children, info, [], now)
        self.assertEqual([a["ambiguousAddress"] for a in agents], [False])

        # 4. A blocked side chat shows on the thread it was opened from (also when that thread is a fork)
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t3.sqlite"
            conn = make_t3_db(db)
            conn.executescript(
                """
                ALTER TABLE orchestration_v2_projection_runtime_requests ADD COLUMN payload_json TEXT DEFAULT '{}';
                CREATE TABLE orchestration_v2_projection_turn_items
                  (turn_item_id TEXT, thread_id TEXT, run_id TEXT, type TEXT, status TEXT, updated_at TEXT);
                """
            )
            fork = json.dumps({"lineage": {"parentThreadId": "orig", "relationshipToParent": "fork", "rootThreadId": "orig"}})
            side = json.dumps({"lineage": {"parentThreadId": "forked", "relationshipToParent": "fork",
                                           "rootThreadId": "orig", "sideChat": True}})
            for tid, payload in (("orig", "{}"), ("forked", fork), ("side", side)):
                conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?,'p1',?,'claude',?,NULL,NULL,?)",
                             (tid, tid, iso_ago(20), payload))
            for tid, status, done_at in (("orig", "completed", iso_ago(300)), ("forked", "completed", iso_ago(300)),
                                         ("side", "running", None)):
                conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,1,?,?,?)",
                             ("run-" + tid, tid, status, iso_ago(400), done_at))

            def statuses() -> dict:
                conn.commit()
                with mock.patch.object(ar, "T3_DB", db):
                    rows, ok = ar._collect_t3_agents({}, time.time(), {})
                self.assertTrue(ok)
                return {a["id"]: a["status"] for a in rows}

            conn.execute("INSERT INTO orchestration_v2_projection_runtime_requests "
                         "(runtime_request_id,thread_id,kind,status,created_at) VALUES ('q1','side','command','pending',?)",
                         (iso_ago(20),))
            got = statuses()
            self.assertEqual((got["t3:forked"], got["t3:orig"]), ("waiting", "done"))
            conn.execute("UPDATE orchestration_v2_projection_runtime_requests SET status = 'resolved' "
                         "WHERE runtime_request_id = 'q1'")
            conn.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES "
                         "('ti1','side','run-side','secret_request','waiting',?)", (iso_ago(20),))
            got = statuses()
            self.assertEqual((got["t3:forked"], got["t3:orig"]), ("waiting", "done"))
            conn.close()

    def test_round15_oneshot_tab_half_circle_spinner_system_wake_and_prompt_resolution(self) -> None:
        now = time.time()

        def win(addr: str, title: str, pid: int) -> dict:
            return {"class": "com.mitchellh.ghostty", "address": addr, "workspace": {"id": 1}, "title": title, "pid": pid}

        # 1. `claude -p` in another tab of the same window is not the interactive session's activity
        children = {100: [101, 103], 101: [102], 103: [104]}
        info = {101: ("zsh", "zsh", "/home/u/proj"), 102: ("claude", "claude", "/home/u/proj"),
                103: ("zsh", "zsh", "/home/u/proj"), 104: ("claude", "claude\x00-p\x00summarize", "/home/u/proj")}
        oneshot = {"kind": "claude", "status": "done", "ts": now - 2, "message": "", "cwd": "/home/u/proj",
                   "agent_pid": 104, "ancestors": [104, 103, 100]}
        agents, _ = ar.collect_terminal_agents([win("0xA", "✳ Task", 100)], children, info, [oneshot], now)
        self.assertEqual([(a["agentPid"], a["status"]) for a in agents], [(102, "idle")])

        # 2. Claude's half-circle spinner beats a shell titled with the folder
        children = {500: [501, 502], 501: [600]}
        info = {501: ("zsh", "zsh", "/home/u/webapp"), 600: ("claude", "claude", "/home/u/webapp"),
                502: ("zsh", "zsh", "/home/u/webapp")}
        agents, _ = ar.collect_terminal_agents(
            [win("0xCLAUDE", "◐ Fix checkout bug", 500), win("0xSHELL", "u@host:~/webapp", 500)],
            children, info, [], now,
        )
        self.assertEqual([(a["address"], a["status"]) for a in agents], [("0xCLAUDE", "working")])

        # 3. Only background work counts as a wake-up run, as in T3: a "system" one is a normal finish
        with tempfile.TemporaryDirectory() as td:
            for source, want in (("system", "done"), ("monitor", "working")):
                db = Path(td) / f"{source}.sqlite"
                conn = make_t3_db(db)
                conn.execute("ALTER TABLE orchestration_v2_projection_threads ADD COLUMN active_provider_thread_id TEXT")
                conn.execute("ALTER TABLE orchestration_v2_projection_runs ADD COLUMN payload_json TEXT")
                conn.executescript(
                    """
                    CREATE TABLE orchestration_v2_projection_messages
                      (message_id TEXT PRIMARY KEY, thread_id TEXT, run_id TEXT, payload_json TEXT);
                    CREATE TABLE orchestration_v2_projection_provider_threads
                      (provider_thread_id TEXT PRIMARY KEY, thread_id TEXT, status TEXT, updated_at TEXT, payload_json TEXT);
                    """
                )
                conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES "
                             "('th','p1','Task','claude',?,NULL,NULL,'{}','pt')", (iso_ago(20),))
                conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r2','th',2,'completed',?,?,?)",
                             (iso_ago(60), iso_ago(20), json.dumps({"userMessageId": "wake"})))
                conn.execute("INSERT INTO orchestration_v2_projection_messages VALUES ('wake','th','r2',?)",
                             (json.dumps({"createdBy": "agent", "notification": {"source": {"kind": source}, "outcome": "updated"}}),))
                conn.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt','th','idle',?,?)",
                             (iso_ago(20), json.dumps({"pendingBackgroundTasks": [{"taskId": "m1", "kind": "monitor"}]})))
                conn.commit()
                conn.close()
                with mock.patch.object(ar, "T3_DB", db):
                    rows, ok = ar._collect_t3_agents({}, time.time(), {})
                self.assertTrue(ok)
                self.assertEqual([a["status"] for a in rows], [want], source)

        # 4. Permission prompts clear however they are answered (payload order as sent by Claude Code 2.1.346)
        with tempfile.TemporaryDirectory() as td:
            hdir = Path(td) / "hooks"
            transcript = Path(td) / "session.jsonl"
            transcript.write_text("")
            with mock.patch.object(ar, "HOOKS_DIR", hdir), mock.patch.object(ar, "signal_waybar"):
                def fire(ev: str, sid: str, **payload) -> dict:
                    fake_in = mock.Mock()
                    fake_in.isatty.return_value = False
                    fake_in.read.return_value = json.dumps(
                        {"session_id": sid, "transcript_path": str(transcript), **payload})
                    with mock.patch.object(ar.sys, "stdin", fake_in):
                        ar.cmd_hook(ev)
                    path = hdir / f"{sid}.json"
                    return json.loads(path.read_text()) if path.exists() else {}

                note = {"notification_type": "permission_prompt", "message": "Claude needs your permission"}
                # Background subagent asks; the main turn stops and the id-less notification follows
                asked = fire("permissionrequest", "sub", tool_name="Write", agent_id="a1")
                self.assertEqual((asked["status"], asked["waiting_agent_id"]), ("waiting", "a1"))
                self.assertEqual(fire("stop", "sub")["status"], "waiting")
                late = fire("notification", "sub", **note)
                self.assertEqual((late["waiting_agent_id"], late["ts"]), ("a1", asked["ts"]))
                self.assertEqual(fire("posttoolbatch", "sub")["status"], "waiting")  # main agent's own batch
                # Answered: the prompt clears, and the main turn that ended behind it stays ended (round 23)
                self.assertEqual(fire("posttooluse", "sub", tool_name="Write", agent_id="a1")["status"], "done")

                # A denied tool only ever produces the batch event, after unrelated tools of that batch
                fire("permissionrequest", "main", tool_name="Bash")
                self.assertEqual(fire("posttooluse", "main", tool_name="Read")["status"], "waiting")
                self.assertEqual(fire("posttoolbatch", "main")["status"], "working")
                self.assertEqual(fire("stop", "main")["status"], "done")
                self.assertEqual(fire("posttoolbatch", "main")["status"], "done")

                # Esc or "No" fires no hook at all: only the transcript records it
                fire("permissionrequest", "esc", tool_name="Bash")
                loaded = {h["session_id"]: h["status"] for h in ar.load_hooks(time.time())}
                self.assertEqual(loaded["esc"], "waiting")

                def entry(offset: float, text: str) -> str:
                    at = datetime.fromtimestamp(time.time() + offset, tz=timezone.utc).isoformat().replace("+00:00", "Z")
                    return json.dumps({"type": "user", "timestamp": at, "message": {"content": [
                        {"type": "tool_result", "content": text, "is_error": True}]}}) + "\n"

                rejected = "The user doesn't want to proceed with this tool use. The tool use was rejected"
                transcript.write_text(entry(-600, rejected))
                loaded = {h["session_id"]: h["status"] for h in ar.load_hooks(time.time())}
                self.assertEqual(loaded["esc"], "waiting")  # an older rejection is not this prompt's answer
                transcript.write_text(entry(-600, rejected) + entry(1, rejected))
                loaded = {h["session_id"]: h["status"] for h in ar.load_hooks(time.time())}
                self.assertEqual(loaded["esc"], "idle")

    def test_round16_background_wait_needs_completed_run_and_interrupted_session_is_not_swapped(self) -> None:
        now = time.time()

        # 1. As in T3, pending background work holds only a completed run, not a stopped or missing one
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "bg.sqlite"
            conn = make_t3_db(db)
            watch = json.dumps({"pullRequests": [{"host": "github.com", "repository": "a/b", "number": 9,
                                                  "watch": {"until": "merged", "checksPending": True}}]})
            for tid, run_status in (("done", "completed"), ("stopped", "interrupted"),
                                    ("cancelled", "cancelled"), ("norun", "")):
                conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?,'p1',?,'claude',?,NULL,NULL,?)",
                             (tid, tid, iso_ago(20), watch))
                if run_status:
                    conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,1,?,?,?)",
                                 (f"r-{tid}", tid, run_status, iso_ago(60), iso_ago(20)))
            conn.commit()
            conn.close()
            with mock.patch.object(ar, "T3_DB", db):
                rows, ok = ar._collect_t3_agents({}, time.time(), {})
        self.assertTrue(ok)
        self.assertEqual({a["id"]: a["status"] for a in rows},
                         {"t3:done": "working", "t3:stopped": "idle", "t3:cancelled": "idle", "t3:norun": "idle"})

        # 2. An approved tool beside a session interrupted with Esc is not a crossed title guess
        def win(addr: str, title: str) -> dict:
            return {"class": "kitty", "address": addr, "workspace": {"id": 1}, "title": title, "pid": 100}

        def stamp(at: float) -> str:
            return datetime.fromtimestamp(at, tz=timezone.utc).isoformat().replace("+00:00", "Z")

        children = {100: [101, 103], 101: [102], 103: [104]}
        info = {101: ("zsh", "zsh", "/home/u/alpha"), 102: ("claude", "claude", "/home/u/alpha"),
                103: ("zsh", "zsh", "/home/u/beta"), 104: ("claude", "claude", "/home/u/beta")}
        with tempfile.TemporaryDirectory() as td:
            hdir = Path(td)
            transcript = hdir / "beta.jsonl"
            transcript.write_text(json.dumps({"type": "user", "timestamp": stamp(now - 20), "message": {"content": [
                {"type": "text", "text": "[Request interrupted by user]"}]}}) + "\n")

            def record(sid: str, status: str, apid: int, shell: int, cwd: str, age: float, path: str) -> None:
                (hdir / f"{sid}.json").write_text(json.dumps({
                    "session_id": sid, "kind": "claude", "status": status, "ts": now - age, "message": "",
                    "cwd": cwd, "agent_pid": apid, "ancestors": [shell, 100], "transcript_path": path}))

            record("alpha", "waiting", 102, 101, "/home/u/alpha", 8, str(hdir / "none.jsonl"))
            record("beta", "working", 104, 103, "/home/u/beta", 30, str(transcript))
            with mock.patch.object(ar, "HOOKS_DIR", hdir):
                hooks = ar.load_hooks(now)
        agents, _ = ar.collect_terminal_agents(
            [win("0xA", "⠂ alpha"), win("0xB", "✳ beta")], children, info, hooks, now)
        self.assertEqual({a["address"]: (a["status"], a["project"]) for a in agents},
                         {"0xA": ("working", "alpha"), "0xB": ("idle", "beta")})

    def test_round17_fork_subagent_waits_roll_up_to_the_fork_not_its_source(self) -> None:
        def run_case(pending: bool, archive_source: bool) -> dict:
            with tempfile.TemporaryDirectory() as td:
                db = Path(td) / "fork.sqlite"
                conn = make_t3_db(db)
                for tid, rel, parent, run_status in (("src", None, None, "completed"), ("fork", "fork", "src", "completed"),
                                                     ("child", "subagent", "fork", "running")):
                    lineage = {"relationshipToParent": rel, "parentThreadId": parent, "rootThreadId": "src"}
                    conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?,'p1',?,'claude',?,NULL,NULL,?)",
                                 (tid, tid, iso_ago(20), json.dumps({"lineage": lineage})))
                    conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,1,?,?,?)",
                                 (f"r-{tid}", tid, run_status, iso_ago(60), None if run_status == "running" else iso_ago(30)))
                conn.execute("INSERT INTO orchestration_v2_projection_subagents VALUES ('s1','fork','child','running',NULL)")
                if pending:
                    conn.execute("INSERT INTO orchestration_v2_projection_runtime_requests VALUES ('q1','child','command','pending',?)",
                                 (iso_ago(5),))
                if archive_source:
                    conn.execute("UPDATE orchestration_v2_projection_threads SET archived_at=? WHERE thread_id='src'", (iso_ago(10),))
                conn.commit()
                conn.close()
                with mock.patch.object(ar, "T3_DB", db):
                    rows, ok = ar._collect_t3_agents({}, time.time(), {})
            self.assertTrue(ok)
            return {a["id"]: a["status"] for a in rows}

        self.assertEqual(run_case(True, False), {"t3:fork": "waiting", "t3:src": "done"})
        self.assertEqual(run_case(True, True), {"t3:fork": "waiting"})
        self.assertEqual(run_case(False, False), {"t3:fork": "working", "t3:src": "done"})

    def test_round17_approved_shell_command_stops_asking_while_it_runs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            hdir = Path(td) / "hooks"
            with mock.patch.object(ar, "HOOKS_DIR", hdir), mock.patch.object(ar, "signal_waybar"):
                fake_in = mock.Mock()
                fake_in.isatty.return_value = False
                fake_in.read.return_value = json.dumps({"session_id": "s", "tool_name": "Bash", "cwd": "/home/u/app",
                                                        "tool_input": {"command": "npm run build -- --name 'a b' | tail -5"}})
                with mock.patch.object(ar.sys, "stdin", fake_in):
                    ar.cmd_hook("permissionrequest")
                rec = json.loads((hdir / "s.json").read_text())
        self.assertNotIn("npm", json.dumps(rec))  # the command itself is not written to disk
        rec.update(agent_pid=102, ancestors=[102, 101, 100])

        def shell(command: str) -> str:
            return "\x00".join(["/usr/bin/zsh", "-c", "source /home/u/.claude/shell-snapshots/snapshot-zsh-1.sh && "
                                f"eval '{command}' < /dev/null && pwd -P >| /tmp/claude-cwd"])

        def status(child_cmd: str | None, started_after: float) -> str:
            children = {100: [101], 101: [102], 102: [200] if child_cmd else []}
            info = {101: ("zsh", "zsh", "/home/u/app"), 102: ("claude", "claude", "/home/u/app")}
            if child_cmd:
                info[200] = ("zsh", child_cmd, "/home/u/app")
            clients = [{"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 1},
                        "title": "u@host: ~/app", "pid": 100}]
            with mock.patch.object(ar, "_proc_start", return_value=rec["ts"] + started_after):
                agents, _ = ar.collect_terminal_agents(clients, children, info, [dict(rec)], rec["ts"] + 20)
            return agents[0]["status"]

        ran = "npm run build -- --name '\\''a b'\\'' < /dev/null | tail -5"
        self.assertEqual(status(None, 0), "waiting")
        self.assertEqual(status(shell(ran), 3), "working")
        self.assertEqual(status(shell("sleep 100"), 3), "waiting")  # another session's or subagent's command
        self.assertEqual(status(shell(ran), -60), "waiting")  # already running before the prompt

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the QML functions")
    def test_round17_notification_stack_shows_critical_alerts_and_drops_stale_queued_cards(self) -> None:
        qml = Path(__file__).resolve().parent.parent / "quickshell" / "NotificationsOverlay.qml"
        script = r"""
const src=require('fs').readFileSync(process.argv[1],'utf8');
const grab=n=>{const i=src.indexOf('    function '+n+'(');return src.slice(i,src.indexOf('\n    }\n',i)+6)};
const names=['resolveAgent','queueEntry','insertOrUpdateCard','drainQueue','requestDismiss','removeById'];
function world(){
  const rows=[];
  const model={get count(){return rows.length},get:i=>rows[i],insert:(i,e)=>rows.splice(i,0,{...e}),remove:i=>rows.splice(i,1),
    set:(i,e)=>Object.assign(rows[i],e),setProperty:(i,k,v)=>{rows[i][k]=v}};
  const api=new Function('activeModel',`let queuedEntries=[],liveObjects={},paused=false;function playChime(){}
    ${names.map(grab).join('\n')}
    return {insertOrUpdateCard,requestDismiss,removeById,q:()=>queuedEntries}`)(model);
  return {...api,rows};
}
let nid=0;
const card=(agentId,sticky,kind)=>({nid:--nid,agentId,sticky,kind,summary:agentId||kind,detail:'',tone:'',rev:0});
const settle=w=>{for(const r of [...w.rows]) if(r.dismissing) w.removeById(r.nid,true)};
const out={};
let w=world();
for(let i=1;i<=5;i++) w.insertOrUpdateCard(card('win:'+i,true,'ai'));
w.insertOrUpdateCard(card('',false,'critical'));
out.criticalShown=w.rows.some(r=>r.kind==='critical');
w.insertOrUpdateCard(card('win:6',true,'ai'));
out.criticalKept=w.rows.some(r=>r.kind==='critical');
w.insertOrUpdateCard(card('',false,'normal'));
out.normalQueued=!w.rows.some(r=>r.kind==='normal');
out.blockedKept=w.rows.length+w.q().filter(r=>r.sticky).length;
w=world();
for(let i=1;i<=6;i++) w.insertOrUpdateCard(card('win:'+i,true,'ai'));
w.insertOrUpdateCard(card('win:1',true,'ai'));
w.requestDismiss(w.rows.find(r=>r.agentId==='win:1').nid); settle(w);
w.requestDismiss(w.rows.find(r=>r.agentId==='win:2').nid); settle(w);
out.dismissedBack=w.rows.concat(w.q()).some(r=>r.agentId==='win:1');
console.log(JSON.stringify(out));
"""
        res = subprocess.run(["node", "-e", script, str(qml)], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {"criticalShown": True, "criticalKept": True, "normalQueued": True,
                                                  "blockedKept": 7, "dismissedBack": False})

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the QML functions")
    def test_round17_privacy_rule_is_for_zen_only_and_special_workspace_tag_leaves_the_detail(self) -> None:
        qml = Path(__file__).resolve().parent.parent / "quickshell" / "NotificationsOverlay.qml"
        script = r"""
const src=require('fs').readFileSync(process.argv[1],'utf8');
const grab=n=>{const i=src.indexOf('    function '+n+'(');return src.slice(i,src.indexOf('\n    }\n',i)+6)};
const api=new Function(`${grab('privacyRuleFor')}${grab('decorate')} return {privacyRuleFor,decorate}`)();
const hidden=n=>api.privacyRuleFor(n)!==null;
const card=api.decorate({appName:'Claude',summary:'Fix bug',body:'Needs approval · WS -98',kind:'critical',agentId:'win:1'});
console.log(JSON.stringify({zen:['Zen','Zen Browser','zen-browser','zenbrowser'].map(hidden),zenity:hidden('zenity'),detail:card.detail}));
"""
        res = subprocess.run(["node", "-e", script, str(qml)], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {"zen": [True] * 4, "zenity": False, "detail": "Needs approval"})

    def test_round18_first_of_two_parallel_prompts_answered_keeps_the_second_open(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            hdir = Path(td) / "hooks"
            with mock.patch.object(ar, "HOOKS_DIR", hdir), mock.patch.object(ar, "signal_waybar"):
                def fire(ev: str, tool_input: dict) -> str:
                    fake_in = mock.Mock()
                    fake_in.isatty.return_value = False
                    fake_in.read.return_value = json.dumps(
                        {"session_id": "p", "tool_name": "Read", "tool_input": tool_input})
                    with mock.patch.object(ar.sys, "stdin", fake_in):
                        ar.cmd_hook(ev)
                    return json.loads((hdir / "p.json").read_text())["status"]

                first, second = {"file_path": "/etc/hosts"}, {"file_path": "/etc/passwd"}
                fire("permissionrequest", first)
                fire("permissionrequest", second)
                self.assertEqual(fire("posttooluse", first), "waiting")
                self.assertEqual(fire("posttooluse", second), "working")

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the QML functions")
    def test_round18_do_not_disturb_keeps_critical_alerts(self) -> None:
        qml = Path(__file__).resolve().parent.parent / "quickshell" / "NotificationsOverlay.qml"
        script = r"""
const src=require('fs').readFileSync(process.argv[1],'utf8');
const grab=n=>{const i=src.indexOf('    function '+n+'(');return src.slice(i,src.indexOf('\n    }\n',i)+6)};
const names=['setPaused','queueEntry','insertOrUpdateCard','drainQueue','removeById','requestDismiss'];
function world(){
  const rows=[];
  const model={get count(){return rows.length},get:i=>rows[i],insert:(i,e)=>rows.splice(i,0,{...e}),remove:i=>rows.splice(i,1),
    set:(i,e)=>Object.assign(rows[i],e),setProperty:(i,k,v)=>{rows[i][k]=v}};
  const api=new Function('activeModel',`let queuedEntries=[],liveObjects={},paused=false;function playChime(){}function syncPauseFile(){}
    ${names.map(grab).join('\n')}
    return {setPaused,queueEntry,insertOrUpdateCard,requestDismiss,live:liveObjects,q:()=>queuedEntries}`)(model);
  return {...api,rows};
}
let nid=0;
const card=(kind,summary)=>({nid:++nid,agentId:'',sticky:false,kind,summary,detail:'',tone:'',rev:0});
const has=w=>w.rows.concat(w.q()).some(r=>r.summary==='battery');
let w=world(); w.setPaused(true);
w.queueEntry(card('critical','battery'));
for(let i=0;i<10;i++) w.queueEntry(card('ai','update '+i));
w.setPaused(false);
const arrivedPaused=has(w), shownFirst=w.rows.some(r=>r.summary==='battery');
w=world(); const c=card('critical','battery'); w.live[c.nid]={dismiss:()=>w.requestDismiss(c.nid)};
w.insertOrUpdateCard(c); w.setPaused(true); w.setPaused(false);
const onScreen=has(w);
w=world(); w.setPaused(true);
for(let i=0;i<14;i++) w.queueEntry(card('critical','c'+i));
console.log(JSON.stringify({arrivedPaused,shownFirst,onScreen,capped:w.q().length,newest:w.q().some(r=>r.summary==='c13')}));
"""
        res = subprocess.run(["node", "-e", script, str(qml)], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {"arrivedPaused": True, "shownFirst": True, "onScreen": True, "capped": 10, "newest": True})

    def test_round19_spinning_window_cannot_hide_a_blocked_session(self) -> None:
        now = time.time()

        def win(addr: str, title: str, pid: int) -> dict:
            return {"class": "com.mitchellh.ghostty", "address": addr, "workspace": {"id": 1}, "title": title, "pid": pid}

        def hook(status: str, apid: int, cwd: str, age: float, message: str = "") -> dict:
            return {"kind": "claude", "status": status, "ts": now - age, "message": message, "cwd": cwd,
                    "agent_pid": apid, "ancestors": [apid - 1, 100]}

        def collect(titles: list[str], sessions: list[str], hooks: list[dict], extra_shells: tuple = ()) -> dict:
            children = {100: []}
            info: dict = {}
            for n, cwd in enumerate(sessions):
                shell, apid = 101 + 2 * n, 102 + 2 * n
                children[100].append(shell)
                children[shell] = [apid]
                info[shell], info[apid] = ("zsh", "zsh", cwd), ("claude", "claude", cwd)
            for pid, cwd in extra_shells:
                children[100].append(pid)
                info[pid] = ("zsh", "zsh", cwd)
            windows = [win(f"0x{n}", title, 100) for n, title in enumerate(titles)]
            agents, _ = ar.collect_terminal_agents(windows, children, info, hooks, now)
            return {a["id"]: a["status"] for a in agents}

        def waiting(result: dict) -> list[str]:
            return [i for i, st in result.items() if st == "waiting"]

        # Two windows, the busy session's hook only just refreshed by a tool call
        for age in (2, 5):
            res = collect(["⠂ Update docs for v2", "✳ Review PR"], ["/home/u/api", "/home/u/docs"],
                          [hook("waiting", 104, "/home/u/docs", 1), hook("working", 102, "/home/u/api", age, "Running Read")])
            self.assertEqual(res, {"win:0x0": "working", "win:0x1": "waiting"}, age)

        # Three windows: the only idle title names a busy session, so both spinners stay unmatched
        res = collect(["⠂ Fix flaky test", "⠂ Write tests", "✳ Update delta docs"],
                      ["/p/delta", "/p/gamma", "/p/alpha"],
                      [hook("working", 102, "/p/delta", 2, "Running Read"), hook("working", 104, "/p/gamma", 2, "Running Read"),
                       hook("waiting", 106, "/p/alpha", 30)])
        self.assertEqual(waiting(res), ["hook:claude:106"])

        # The idle window holds a finished session while the busy one, named by nothing, has no window left
        res = collect(["⠂ Update docs for v2", "✳ api cleanup", "✳ Notes"], ["/p/web", "/p/api", "/p/docs"],
                      [hook("working", 102, "/p/web", 3, "Running Read"), hook("done", 104, "/p/api", 40),
                       hook("waiting", 106, "/p/docs", 5)])
        self.assertEqual(len(waiting(res)), 1, res)

        # One window with two tabs: the visible busy title names the hidden blocked session's folder
        children = {500: [501, 503], 501: [502], 503: [504]}
        info = {501: ("zsh", "zsh", "/home/u/docs"), 502: ("claude", "claude", "/home/u/docs"),
                503: ("zsh", "zsh", "/home/u/api"), 504: ("claude", "claude", "/home/u/api")}
        tabs = [{"kind": "claude", "status": status, "ts": now - 3, "message": message, "cwd": cwd,
                 "agent_pid": apid, "ancestors": [apid - 1, 500]}
                for status, apid, cwd, message in (("waiting", 502, "/home/u/docs", ""),
                                                   ("working", 504, "/home/u/api", "Running Read"))]
        clients = [{"class": "kitty", "address": "0xA", "workspace": {"id": 1}, "title": "⠂ Update docs for v2", "pid": 500}]
        agents, _ = ar.collect_terminal_agents(clients, children, info, tabs, now)
        self.assertEqual({a["agentPid"]: a["status"] for a in agents}, {502: "waiting", 504: "working"})

    def test_round19_interrupted_turn_is_not_announced_as_done(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "hooks").mkdir()
            transcript = root / "session.jsonl"
            transcript.write_text("")
            client = {"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 1}, "pid": 100,
                      "title": "⠂ topic"}
            info = {101: ("zsh", "zsh", "/home/u/app"), 102: ("claude", "claude", "/home/u/app")}
            paths = {"RUNTIME_DIR": root, "HOOKS_DIR": root / "hooks", "STATE_FILE": root / "state.json",
                     "LOCK_FILE": root / "state.lock", "PERSIST_DIR": root / "p", "ACKED_FILE": root / "p" / "acked.json",
                     "T3_DB": root / "none.sqlite"}
            (root / "hooks" / "s.json").write_text(json.dumps({
                "session_id": "s", "kind": "claude", "status": "working", "ts": time.time() - 20, "message": "Running Read",
                "cwd": "/home/u/app", "agent_pid": 102, "ancestors": [101, 100], "transcript_path": str(transcript)}))
            with mock.patch.multiple(ar, **paths), mock.patch.object(ar, "signal_waybar"), \
                    mock.patch.object(ar, "get_hypr_clients", lambda: ([client], "0xZ", "other", True)), \
                    mock.patch.object(ar, "scan_proc_tree", lambda: ({100: [101], 101: [102]}, info)), \
                    mock.patch.object(ar, "_collect_herdr_agents", lambda *a: ([], True)):
                first = ar.build_snapshot(emit_nudges=True)
                self.assertEqual([a["status"] for a in first["agents"]], ["working"])
                stamp = datetime.now(tz=timezone.utc).isoformat().replace("+00:00", "Z")
                transcript.write_text(json.dumps({"type": "user", "timestamp": stamp, "message": {"content": [
                    {"type": "text", "text": "[Request interrupted by user]"}]}}) + "\n")
                client["title"] = "✳ topic"
                after = ar.build_snapshot(emit_nudges=True)
        self.assertEqual([a["status"] for a in after["agents"]], ["idle"])
        self.assertEqual(after["nudges"], [])

    def test_round20_stopped_follow_ups_are_not_announced(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "stop.sqlite"
            conn = make_t3_db(db)
            conn.execute("ALTER TABLE orchestration_v2_projection_runs ADD COLUMN payload_json TEXT")
            conn.execute("CREATE TABLE orchestration_v2_projection_turn_items (turn_item_id TEXT PRIMARY KEY, "
                         "thread_id TEXT, run_id TEXT, type TEXT, status TEXT, updated_at TEXT)")

            def thread(tid: str, *runs: tuple) -> None:
                conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES (?,'p1',?,'claude',?,NULL,NULL,'{}')",
                             (tid, tid, iso_ago(20)))
                for ordinal, (status, started, ended) in enumerate(runs, 1):
                    conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?,?)",
                                 (f"{tid}-{ordinal}", tid, ordinal, status, iso_ago(started or 90),
                                  None if ended is None else iso_ago(ended),
                                  json.dumps({"startedAt": iso_ago(started)} if started else {})))

            # Stop on a follow-up that never started: it is the latest run, not the older result
            thread("after-done", ("completed", 600, 500), ("cancelled", None, 30))
            thread("after-fail", ("failed", 600, 500), ("cancelled", None, 30))
            # A queued prompt cancelled while the earlier run was still going is not the latest run
            thread("still-busy", ("running", 600, None), ("cancelled", None, 30))
            thread("outlived", ("completed", 600, 40), ("cancelled", None, 300))
            # Stopped, yet the provider ended the run as completed
            thread("stopped", ("completed", 90, 30))
            thread("stop-withdrawn", ("completed", 90, 30))
            conn.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES "
                         "('a','stopped','stopped-1','run_interrupt_request','completed',?)", (iso_ago(31),))
            conn.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES "
                         "('b','stop-withdrawn','stop-withdrawn-1','run_interrupt_request','cancelled',?)", (iso_ago(31),))
            conn.commit()
            conn.close()
            with mock.patch.object(ar, "T3_DB", db):
                rows, ok = ar._collect_t3_agents({}, time.time(), {})
        self.assertTrue(ok)
        self.assertEqual({a["id"][3:]: a["status"] for a in rows}, {
            "after-done": "idle", "after-fail": "idle", "still-busy": "working", "outlived": "done",
            "stopped": "idle", "stop-withdrawn": "done"})

    def test_round20_esc_beside_another_window_and_local_commands_after_esc(self) -> None:
        def stamp() -> str:
            return datetime.now(tz=timezone.utc).isoformat().replace("+00:00", "Z")

        def line(kind: str, text: str, model: str = "claude-sonnet-5-5") -> str:
            message = {"content": [{"type": "text", "text": text}]}
            if kind == "assistant":
                message["model"] = model
            return json.dumps({"type": kind, "timestamp": stamp(), "message": message}) + "\n"

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "hooks").mkdir()
            transcript = root / "session.jsonl"
            transcript.write_text("")
            clients = [{"class": "com.mitchellh.ghostty", "address": addr, "workspace": {"id": 1}, "pid": 100,
                        "title": title} for addr, title in (("0xA", "⠂ Fix login bug"), ("0xB", "✳ Review PR"))]
            children = {100: [101, 103], 101: [102], 103: [104]}
            info = {101: ("zsh", "zsh", "/home/u/app"), 102: ("claude", "claude", "/home/u/app"),
                    103: ("zsh", "zsh", "/home/u/web"), 104: ("claude", "claude", "/home/u/web")}
            paths = {"RUNTIME_DIR": root, "HOOKS_DIR": root / "hooks", "STATE_FILE": root / "state.json",
                     "LOCK_FILE": root / "state.lock", "PERSIST_DIR": root / "p", "ACKED_FILE": root / "p" / "acked.json",
                     "T3_DB": root / "none.sqlite"}
            (root / "hooks" / "s.json").write_text(json.dumps({
                "session_id": "s", "kind": "claude", "status": "working", "ts": time.time() - 20, "message": "Running Read",
                "cwd": "/home/u/app", "agent_pid": 102, "ancestors": [101, 100], "transcript_path": str(transcript)}))
            with mock.patch.multiple(ar, **paths), mock.patch.object(ar, "signal_waybar"), \
                    mock.patch.object(ar, "get_hypr_clients", lambda: (clients, "0xZ", "other", True)), \
                    mock.patch.object(ar, "scan_proc_tree", lambda: (children, info)), \
                    mock.patch.object(ar, "_collect_herdr_agents", lambda *a: ([], True)):
                ar.build_snapshot(emit_nudges=True)
                transcript.write_text(line("user", "[Request interrupted by user]"))
                clients[0]["title"] = "✳ Fix login bug"
                after = ar.build_snapshot(emit_nudges=True)

                def answered() -> str:
                    return ar.load_hooks(time.time())[0]["status"]

                for extra in (line("user", "<command-name>/model</command-name>"),
                              line("user", "<local-command-stdout>ok</local-command-stdout>"),
                              line("assistant", "No response requested.", "<synthetic>")):
                    with transcript.open("a") as fh:
                        fh.write(extra)
                    self.assertEqual(answered(), "idle", extra)
                with transcript.open("a") as fh:
                    fh.write(line("assistant", "Carrying on"))
                self.assertEqual(answered(), "working")
        self.assertNotIn("done", [a["status"] for a in after["agents"]])
        self.assertEqual(after["nudges"], [])

    def test_round21_api_error_is_announced_as_failed_not_done(self) -> None:
        hooks_json = Path(__file__).resolve().parent.parent / "claude" / "hooks.json"
        self.assertIn("hook stopfailure", json.dumps(json.loads(hooks_json.read_text())["hooks"].get("StopFailure", [])).lower())
        for titles in (["Fix login bug"], ["Fix login bug", "Review PR"]):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                clients = [{"class": "com.mitchellh.ghostty", "address": f"0x{n}", "workspace": {"id": 1}, "pid": 100,
                            "title": ("⠂ " if n == 0 else "✳ ") + t} for n, t in enumerate(titles)]
                children = {100: [101 + 2 * n for n in range(len(titles))]}
                info = {}
                for n in range(len(titles)):
                    children[101 + 2 * n] = [102 + 2 * n]
                    info[101 + 2 * n] = ("zsh", "zsh", f"/home/u/app{n}")
                    info[102 + 2 * n] = ("claude", "claude", f"/home/u/app{n}")
                paths = {"RUNTIME_DIR": root, "HOOKS_DIR": root / "hooks", "STATE_FILE": root / "state.json",
                         "LOCK_FILE": root / "state.lock", "PERSIST_DIR": root / "p",
                         "ACKED_FILE": root / "p" / "acked.json", "T3_DB": root / "none.sqlite"}

                def fire(ev: str, **payload) -> None:
                    fake_in = mock.Mock()
                    fake_in.isatty.return_value = False
                    fake_in.read.return_value = json.dumps({"session_id": "s", "cwd": "/home/u/app0", **payload})
                    with mock.patch.object(ar.sys, "stdin", fake_in):
                        ar.cmd_hook(ev)

                with mock.patch.multiple(ar, **paths), mock.patch.object(ar, "signal_waybar"), \
                        mock.patch.object(ar, "get_hypr_clients", lambda: (clients, "0xZ", "other", True)), \
                        mock.patch.object(ar, "scan_proc_tree", lambda: (children, info)), \
                        mock.patch.object(ar, "_collect_herdr_agents", lambda *a: ([], True)):
                    fire("userpromptsubmit")
                    record = root / "hooks" / "s.json"
                    data = json.loads(record.read_text())
                    data.update(agent_pid=102, ancestors=[101, 100])
                    record.write_text(json.dumps(data))
                    ar.build_snapshot(emit_nudges=True)
                    fire("stopfailure", agent_id="a1", error="server_error")  # a subagent's failure is not the session's
                    self.assertEqual(json.loads(record.read_text())["status"], "working")
                    fire("stopfailure", error="rate_limit", last_assistant_message="API Error: Request rejected (429)")
                    fire("notification", notification_type="idle_prompt", message="Claude is waiting for your input")
                    self.assertEqual(json.loads(record.read_text())["status"], "error")
                    data = json.loads(record.read_text())
                    data.update(agent_pid=102, ancestors=[101, 100])
                    record.write_text(json.dumps(data))
                    clients[0]["title"] = "✳ " + titles[0]
                    after = ar.build_snapshot(emit_nudges=True)
            self.assertNotIn("done", [a["status"] for a in after["agents"]], titles)
            if len(titles) == 1:
                self.assertEqual([(a["status"], a["detail"]) for a in after["agents"]],
                                 [("error", "API Error: Request rejected (429)")])
                self.assertEqual([n["kind"] for n in after["nudges"]], ["error"])

    def test_round21_blocked_session_keeps_its_id_when_the_window_guess_changes(self) -> None:
        clients = [{"class": "com.mitchellh.ghostty", "address": a, "workspace": {"id": 1}, "pid": 100, "title": t}
                   for a, t in (("0xA", "\u2733 Fix login bug"), ("0xB", "zsh"))]
        one = ({100: [101, 103], 101: [6001]},
               {101: ("zsh", "zsh", "/w/alpha"), 103: ("zsh", "zsh", "/w/beta"), 6001: ("claude", "claude", "/w/alpha")})
        two = ({**one[0], 103: [6002]}, {**one[1], 6002: ("claude", "claude", "/w/beta")})
        tree = [one]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            paths = {"RUNTIME_DIR": root, "HOOKS_DIR": root / "hooks", "STATE_FILE": root / "state.json",
                     "LOCK_FILE": root / "state.lock", "PERSIST_DIR": root / "p",
                     "ACKED_FILE": root / "p" / "acked.json", "T3_DB": root / "none.sqlite"}

            def fire(ev: str, **payload) -> None:
                fake_in = mock.Mock()
                fake_in.isatty.return_value = False
                fake_in.read.return_value = json.dumps({"session_id": "s", "cwd": "/w/alpha", **payload})
                with mock.patch.object(ar.sys, "stdin", fake_in):
                    ar.cmd_hook(ev)
                record = root / "hooks" / "s.json"
                data = json.loads(record.read_text())
                data.update(agent_pid=6001, ancestors=[101, 100])
                record.write_text(json.dumps(data))

            def poll() -> tuple:
                snap = ar.build_snapshot(emit_nudges=True)
                blocked = [a["id"] for a in snap["agents"] if a["status"] == "waiting"]
                return blocked, [(n["kind"], n["agentId"]) for n in snap["nudges"]], snap

            with mock.patch.multiple(ar, **paths), mock.patch.object(ar, "signal_waybar"), \
                    mock.patch.object(ar, "get_hypr_clients", lambda: (clients, "0xZ", "other", True)), \
                    mock.patch.object(ar, "scan_proc_tree", lambda: tree[0]), \
                    mock.patch.object(ar, "_collect_herdr_agents", lambda *a: ([], True)):
                ar.build_snapshot(emit_nudges=True)
                fire("userpromptsubmit")
                poll()
                fire("notification", notification_type="permission_prompt", message="Claude needs your permission")
                blocked, nudges, _ = poll()
                self.assertEqual((blocked, nudges), (["win:0xA"], [("critical", "win:0xA")]))

                tree[0] = two  # a second Claude starts, so the blocked one can no longer be tied to a window
                blocked, nudges, snap = poll()
                self.assertEqual((blocked, nudges), (["win:0xA"], []))
                self.assertEqual(len({a["id"] for a in snap["agents"]}), len(snap["agents"]))

                ar.cmd_ack("win:0xA")
                tree[0] = one  # and the guess flips back
                _, nudges, snap = poll()
                self.assertEqual(nudges, [])
                self.assertEqual([a["acked"] for a in snap["agents"] if a["id"] == "win:0xA"], [True])

                # A session first listed without a window keeps that id too, and still reports its finish
                (root / "state.json").unlink()
                tree[0] = two
                blocked, _, _ = poll()
                self.assertEqual(blocked, ["hook:claude:6001"])
                tree[0] = one
                blocked, _, _ = poll()
                self.assertEqual(blocked, ["hook:claude:6001"])

    def test_round22_background_agent_events_do_not_revive_an_interrupted_turn(self) -> None:
        clock = [time.time()]
        clients = [{"class": "com.mitchellh.ghostty", "address": "0xA", "workspace": {"id": 1}, "pid": 100, "title": "\u2802 fix parser"}]
        tree = ({100: [101], 101: [102]}, {101: ("zsh", "zsh", "/w/proj"), 102: ("claude", "claude", "/w/proj")})
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            transcript = root / "t.jsonl"
            transcript.write_text("")
            paths = {"RUNTIME_DIR": root, "HOOKS_DIR": root / "hooks", "STATE_FILE": root / "state.json",
                     "LOCK_FILE": root / "state.lock", "PERSIST_DIR": root / "p",
                     "ACKED_FILE": root / "p" / "acked.json", "T3_DB": root / "none.sqlite"}

            def fire(ev: str, **payload) -> None:
                fake_in = mock.Mock()
                fake_in.isatty.return_value = False
                fake_in.read.return_value = json.dumps(
                    {"session_id": "s", "cwd": "/w/proj", "transcript_path": str(transcript), **payload})
                with mock.patch.object(ar.sys, "stdin", fake_in):
                    ar.cmd_hook(ev)
                record = root / "hooks" / "s.json"
                data = json.loads(record.read_text())
                data.update(agent_pid=102, ancestors=[101, 100])
                record.write_text(json.dumps(data))

            def poll(after: float) -> tuple:
                clock[0] += after
                snap = ar.build_snapshot(emit_nudges=True)
                return snap["agents"][0]["status"], [n["kind"] for n in snap["nudges"]]

            with mock.patch.multiple(ar, **paths), mock.patch.object(ar, "signal_waybar"), \
                    mock.patch.object(ar.time, "time", lambda: clock[0]), \
                    mock.patch.object(ar, "get_hypr_clients", lambda: (clients, "0xZ", "other", True)), \
                    mock.patch.object(ar, "scan_proc_tree", lambda: tree), \
                    mock.patch.object(ar, "_collect_herdr_agents", lambda *a: ([], True)):
                fire("userpromptsubmit")
                poll(1)
                clock[0] += 10
                stamp = datetime.fromtimestamp(clock[0], tz=timezone.utc).isoformat().replace("+00:00", "Z")
                transcript.write_text(json.dumps({"type": "user", "timestamp": stamp, "message": {
                    "content": [{"type": "text", "text": "[Request interrupted by user]"}]}}) + "\n")
                clients[0]["title"] = "\u2733 fix parser"
                self.assertEqual(poll(4), ("idle", []))
                for _ in range(2):  # the background agent keeps working
                    clock[0] += 10
                    fire("posttooluse", tool_name="Read", agent_id="sub-1")
                    self.assertEqual(poll(1), ("idle", []))
                    self.assertEqual(poll(8), ("idle", []))
                # Its own prompt still alerts, and answering it does not revive the cancelled turn
                clock[0] += 1
                fire("permissionrequest", tool_name="Write", agent_id="sub-1", tool_input={"file_path": "/w/proj/a"})
                self.assertEqual(poll(1), ("waiting", ["critical"]))
                fire("posttooluse", tool_name="Write", agent_id="sub-1", tool_input={"file_path": "/w/proj/a"})
                self.assertEqual(poll(1)[0], "idle")
                self.assertEqual(poll(8), ("idle", []))
                # The finished agent wakes the main turn, which reports its own end as usual
                clock[0] += 5
                fire("userpromptsubmit")
                clients[0]["title"] = "\u2802 fix parser"
                self.assertEqual(poll(1)[0], "working")
                clock[0] += 5
                fire("stop")
                clients[0]["title"] = "\u2733 fix parser"
                self.assertEqual(poll(1), ("done", ["ai"]))

    def test_round22_long_held_t3_thread_still_reports_done_when_released(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db = root / "statev2.sqlite"
            conn = make_t3_db(db)
            conn.execute("ALTER TABLE orchestration_v2_projection_threads ADD COLUMN active_provider_thread_id TEXT")
            conn.execute("CREATE TABLE orchestration_v2_projection_provider_threads (provider_thread_id TEXT PRIMARY KEY,"
                         " thread_id TEXT NOT NULL, status TEXT, updated_at TEXT, payload_json TEXT NOT NULL)")
            thread = "INSERT INTO orchestration_v2_projection_threads VALUES (?, 'p1', ?, 'claudeAgent', ?, NULL, NULL, '{}', ?)"
            conn.execute(thread, ("th-long", "Long build", iso_ago(3000), "pt"))
            conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r1', 'th-long', 1, 'completed', ?, ?)",
                         (iso_ago(3100), iso_ago(3000)))
            held = json.dumps({"pendingBackgroundTasks": [{"taskId": "bg1", "kind": "background_task"}]})
            conn.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt', 'th-long', 'idle', ?, ?)",
                         (iso_ago(3000), held))
            for n in range(45):  # newer threads push the held one out of the recent list
                conn.execute(thread, (f"th-{n}", f"Other {n}", iso_ago(100 + n), None))
            conn.commit()
            paths = {"RUNTIME_DIR": root, "HOOKS_DIR": root / "hooks", "STATE_FILE": root / "state.json",
                     "LOCK_FILE": root / "state.lock", "PERSIST_DIR": root / "p",
                     "ACKED_FILE": root / "p" / "acked.json", "T3_DB": db}

            def poll() -> tuple:
                snap = ar.build_snapshot(emit_nudges=True)
                row = next((a for a in snap["agents"] if a["id"] == "t3:th-long"), {})
                return row.get("status"), [(n["kind"], n["agentId"]) for n in snap["nudges"]]

            with mock.patch.multiple(ar, **paths), mock.patch.object(ar, "signal_waybar"), \
                    mock.patch.object(ar, "get_hypr_clients", lambda: ([], "", "", True)), \
                    mock.patch.object(ar, "scan_proc_tree", lambda: ({}, {})), \
                    mock.patch.object(ar, "_collect_herdr_agents", lambda *a: ([], True)):
                self.assertEqual(poll()[0], "working")
                self.assertEqual(poll(), ("working", []))
                conn.execute("UPDATE orchestration_v2_projection_provider_threads SET payload_json = '{}'")
                conn.commit()
                self.assertEqual(poll(), ("done", [("ai", "t3:th-long")]))
                self.assertEqual(poll(), ("done", []))
                ar.cmd_ack("t3:th-long")
                self.assertEqual(poll(), ("idle", []))
            conn.close()

    def test_round22_jumping_into_a_held_t3_thread_keeps_its_later_done(self) -> None:
        cases = [  # (what holds it, listed as, minutes since its run completed)
            ({"taskId": "b", "kind": "background_task"}, "working", 1),
            ({"taskId": "b", "kind": "command", "awaited": True, "needsUserAction": True}, "waiting", 1),
            ({"taskId": "b", "kind": "command", "awaited": True, "needsUserAction": True}, "waiting", 50),
        ]
        for task, listed, minutes in cases:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                db = root / "statev2.sqlite"
                conn = make_t3_db(db)
                conn.execute("ALTER TABLE orchestration_v2_projection_threads ADD COLUMN active_provider_thread_id TEXT")
                conn.execute("CREATE TABLE orchestration_v2_projection_provider_threads (provider_thread_id TEXT PRIMARY KEY,"
                             " thread_id TEXT NOT NULL, status TEXT, updated_at TEXT, payload_json TEXT NOT NULL)")
                ago = minutes * 60
                conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th', 'p1', 'Big job', 'claudeAgent', ?, NULL, NULL, '{}', 'pt')",
                             (iso_ago(ago),))
                conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r1', 'th', 1, 'completed', ?, ?)",
                             (iso_ago(ago + 60), iso_ago(ago)))
                conn.execute("INSERT INTO orchestration_v2_projection_provider_threads VALUES ('pt', 'th', 'idle', ?, ?)",
                             (iso_ago(ago), json.dumps({"pendingBackgroundTasks": [task]})))
                conn.commit()
                paths = {"RUNTIME_DIR": root, "HOOKS_DIR": root / "hooks", "STATE_FILE": root / "state.json",
                         "LOCK_FILE": root / "state.lock", "PERSIST_DIR": root / "p",
                         "ACKED_FILE": root / "p" / "acked.json", "T3_DB": db}

                def poll() -> tuple:
                    snap = ar.build_snapshot(emit_nudges=True)
                    return snap["agents"][0]["status"], [n["kind"] for n in snap["nudges"] if n["kind"] == "ai"]

                with mock.patch.multiple(ar, **paths), mock.patch.object(ar, "signal_waybar"), \
                        mock.patch.object(ar, "get_hypr_clients", lambda: ([], "0xZ", "other", True)), \
                        mock.patch.object(ar, "scan_proc_tree", lambda: ({}, {})), \
                        mock.patch.object(ar, "_collect_herdr_agents", lambda *a: ([], True)), \
                        mock.patch.object(ar, "get_t3_env_id", lambda: "env"), \
                        mock.patch.object(ar, "_find_t3_bin", lambda: "/bin/true"), \
                        mock.patch.object(ar.subprocess, "Popen"):
                    self.assertEqual(poll()[0], listed)
                    ar.cmd_focus("t3:th")  # the user goes to look, or to do what it asked for
                    conn.execute("UPDATE orchestration_v2_projection_provider_threads SET payload_json = '{}'")
                    conn.commit()
                    self.assertEqual(poll(), ("done", ["ai"]), (listed, minutes))
                conn.close()

    def test_round23_api_error_is_announced_when_windows_cannot_be_told_apart(self) -> None:
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["api", "web"]) as t:
            t.hook("api", "userpromptsubmit")
            t.tick(1)
            t.hook("web", "userpromptsubmit")
            t.tick(3)
            t.poll()
            t.tick(4)
            t.poll()
            t.hook("api", "stopfailure", error="server_error", last_assistant_message="API Error: 529 overloaded")
            t.glyph["api"] = "\u2733"
            t.tick(1)
            kinds: list[str] = []
            for after in (0, 3, 20, 300):
                t.tick(after)
                snap = t.poll()
                kinds += [n["kind"] for n in snap["nudges"]]
                failed = [(a["status"], a["detail"]) for a in snap["agents"] if a["status"] == "error"]
                self.assertEqual(failed, [("error", "API Error: 529 overloaded")], after)
            self.assertEqual(kinds, ["error"])

    def test_round23_esc_in_one_window_does_not_hide_another_sessions_finish(self) -> None:
        for gap in (5, 30):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["api", "web"]) as t:
                t.hook("api", "userpromptsubmit")
                t.tick(1)
                t.hook("web", "userpromptsubmit")
                t.tick(3)
                t.poll()
                t.tick(4)
                t.poll()
                t.interrupt("api")
                t.glyph["api"] = "\u2733"
                t.tick(2)
                t.poll()
                t.tick(gap)
                t.hook("web", "stop")
                t.glyph["web"] = "\u2733"
                t.tick(1)
                kinds: list[str] = []
                for after in (0, 4, 20, 300):
                    t.tick(after)
                    kinds += [n["kind"] for n in t.poll()["nudges"]]
                self.assertEqual(kinds.count("ai"), 1, (gap, kinds))

    def test_round23_background_agent_prompt_does_not_cause_repeated_done(self) -> None:
        for dropped_stop in (False, True):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["app"]) as t:
                ask = {"tool_name": "Bash", "agent_id": "a1", "tool_input": {"command": "make"}}
                t.hook("app", "userpromptsubmit")
                t.tick(8)
                t.poll()
                if dropped_stop:
                    t.hook("app", "permissionrequest", **ask)
                    t.tick(1)
                    t.hook("app", "stop")  # the main turn ends behind the open prompt
                    t.glyph["app"] = "\u2733"
                    t.tick(4)
                    snap = t.poll()
                    self.assertEqual([a["status"] for a in snap["agents"]], ["waiting"])
                else:
                    t.hook("app", "stop")
                    t.glyph["app"] = "\u2733"
                    t.tick(1)
                    t.poll()
                    t.tick(20)
                    t.hook("app", "permissionrequest", **ask)
                    t.tick(1)
                    self.assertEqual([a["status"] for a in t.poll()["agents"]], ["waiting"])
                t.tick(5)
                t.hook("app", "posttooluse", **ask)  # approved
                t.tick(1)
                snap = t.poll()
                self.assertEqual([a["status"] for a in snap["agents"]], ["done"], dropped_stop)
                # Told once: when the turn ended, or, if a prompt hid that, when the prompt was answered
                self.assertEqual([n["kind"] for n in snap["nudges"]], ["ai"] if dropped_stop else [], dropped_stop)
                kinds: list[str] = []
                for n in range(3):
                    t.tick(15)
                    t.hook("app", "posttooluse", tool_name="Read", agent_id="a1", tool_input={"file_path": f"f{n}"})
                    t.tick(1)
                    kinds += [x["kind"] for x in t.poll()["nudges"]]
                    t.tick(7)
                    snap = t.poll()
                    kinds += [x["kind"] for x in snap["nudges"]]
                    self.assertEqual([a["status"] for a in snap["agents"]], ["done"], (dropped_stop, n))
                self.assertEqual(kinds, [], dropped_stop)

    def test_round24_answered_background_prompt_does_not_announce_a_finish_twice_in_shared_terminals(self) -> None:
        ask = {"tool_name": "Bash", "agent_id": "a1", "tool_input": {"command": "make"}}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["app", "web"]) as t:
            for f in ("app", "web"):
                t.glyph[f] = "\u2733"
            t.poll()
            t.hook("app", "userpromptsubmit")
            t.glyph["app"] = "\u2802"
            t.tick(8)
            t.poll()
            t.hook("app", "stop")
            t.glyph["app"] = "\u2733"
            t.tick(1)
            self.assertEqual([n["kind"] for n in t.poll()["nudges"]], ["ai"])
            t.tick(20)
            t.hook("app", "permissionrequest", **ask)
            t.tick(1)
            self.assertEqual([n["kind"] for n in t.poll()["nudges"]], ["critical"])
            t.tick(5)
            t.hook("app", "posttooluse", **ask)
            t.tick(1)
            snap = t.poll()
            self.assertEqual([n["kind"] for n in snap["nudges"]], [])
            self.assertEqual(sorted(a["status"] for a in snap["agents"]).count("done"), 1, snap["agents"])

    def test_round24_background_prompt_after_esc_and_idle_reminder_keeps_the_turn_cancelled(self) -> None:
        ask = {"tool_name": "Bash", "agent_id": "a1", "tool_input": {"command": "make"}}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["app"]) as t:
            t.hook("app", "userpromptsubmit")
            t.tick(8)
            t.poll()
            t.interrupt("app")
            t.glyph["app"] = "\u2733"
            t.tick(3)
            self.assertEqual([a["status"] for a in t.poll()["agents"]], ["idle"])
            t.tick(60)
            t.hook("app", "notification", notification_type="idle_prompt", message="Claude is waiting for your input")
            t.tick(1)
            t.poll()
            t.tick(20)
            t.hook("app", "permissionrequest", **ask)
            t.tick(1)
            self.assertEqual([a["status"] for a in t.poll()["agents"]], ["waiting"])
            t.tick(5)
            t.hook("app", "posttooluse", **ask)
            t.tick(1)
            kinds: list[str] = []
            for n in range(3):
                snap = t.poll()  # straight after the event, then again once the title has settled
                kinds += [x["kind"] for x in snap["nudges"]]
                self.assertEqual([a["status"] for a in snap["agents"]], ["idle"], (n, "fresh"))
                t.tick(8)
                snap = t.poll()
                kinds += [x["kind"] for x in snap["nudges"]]
                self.assertEqual([a["status"] for a in snap["agents"]], ["idle"], (n, "settled"))
                t.hook("app", "posttooluse", tool_name="Read", agent_id="a1", tool_input={"file_path": f"f{n}"})
                t.tick(1)
            self.assertEqual(kinds, [])

    def test_round24_a_finish_already_shown_on_its_window_gets_no_second_row(self) -> None:
        topics = {"alpha": "Fix login bug", "beta": "Refactor parser"}
        for gap, polled in ((1.5, True), (0.4, True), (0.4, False)):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "beta"], topics) as t:
                t.glyph.update(alpha="\u2733", beta="\u2733")
                t.poll()
                t.hook("alpha", "userpromptsubmit")
                t.hook("beta", "userpromptsubmit")
                t.glyph.update(alpha="\u2802", beta="\u2802")
                t.tick(3)
                t.poll()
                t.hook("beta", "stop")
                t.glyph["beta"] = "\u2733"
                kinds: list[str] = []
                if polled:
                    t.tick(0.5)
                    kinds += [n["kind"] for n in t.poll()["nudges"]]
                t.tick(gap)
                t.hook("alpha", "permissionrequest", tool_name="Bash", tool_input={"command": "make"})
                t.glyph["alpha"] = "\u2733"
                t.tick(0.5)
                snap = t.poll()
                kinds += [n["kind"] for n in snap["nudges"]]
                self.assertEqual(sorted(kinds), ["ai", "critical"], (gap, polled))
                done = [a["id"] for a in snap["agents"] if a["rawStatus"] == "done"]
                self.assertEqual(len(done), 1, (gap, polled, done))
                self.assertEqual(snap["counts"]["done"], 1)
                t.tick(10)
                for a in t.poll()["agents"]:
                    if a["rawStatus"] == "done":
                        ar.cmd_ack(a["id"])
                t.tick(600)
                later = t.poll()
                self.assertEqual(later["counts"]["done"], 0, (gap, polled, later["agents"]))

    def test_round25_a_finish_just_before_a_sibling_prompt_or_stop_is_still_announced(self) -> None:
        topics = {"alpha": "Fix login bug", "beta": "Refactor parser"}
        siblings = {
            "prompt": lambda t: t.hook("beta", "permissionrequest", tool_name="Bash", tool_input={"command": "make"}),
            "esc": lambda t: t.interrupt("beta"),
            "failure": lambda t: t.hook("beta", "stopfailure", last_assistant_message="API Error: 529"),
        }
        for name, act in siblings.items():
            for gap in (2.5, 3.0):
                with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "beta"], topics) as t:
                    t.glyph.update(alpha="\u2733", beta="\u2733")
                    t.poll()
                    t.hook("alpha", "userpromptsubmit")
                    t.hook("beta", "userpromptsubmit")
                    t.glyph.update(alpha="\u2802", beta="\u2802")
                    t.tick(3.5)
                    t.poll()
                    t.tick(0.3)
                    t.hook("alpha", "stop")
                    t.glyph["alpha"] = "\u2733"
                    t.tick(gap)
                    act(t)
                    t.glyph["beta"] = "\u2733"
                    t.tick(3.5 - 0.3 - gap if gap < 3.2 else 0.2)
                    kinds: list[str] = []
                    for _ in range(4):
                        snap = t.poll()
                        kinds += [n["kind"] for n in snap["nudges"]]
                        t.tick(3.5)
                    self.assertEqual(kinds.count("ai"), 1, (name, gap, kinds))
                    self.assertEqual(sum(a["rawStatus"] == "done" for a in snap["agents"]), 1, (name, gap, snap["agents"]))

    def test_round25_a_window_titled_with_another_sessions_folder_does_not_take_its_hook(self) -> None:
        # Another window's topic names this session's folder, and this session's hook is not a working one
        topics = {"alpha": "beta deploy", "beta": "Write the docs"}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "beta"], topics) as t:
            t.glyph.update(alpha="\u2802", beta="\u2802")
            t.hook("alpha", "userpromptsubmit")
            t.hook("beta", "userpromptsubmit")
            t.tick(3.5)
            t.poll()
            t.hook("beta", "stopfailure", last_assistant_message="API Error: 529")
            t.glyph["beta"] = "\u2733"
            t.tick(1)
            snap = t.poll()
            self.assertEqual([n["kind"] for n in snap["nudges"]], ["error"])
            self.assertEqual([a["rawStatus"] for a in snap["agents"] if a["rawStatus"] == "error"], ["error"])
            self.assertIn("working", [a["rawStatus"] for a in snap["agents"]])  # alpha is still running

    def test_round25_two_sessions_in_one_folder_are_not_told_apart_by_a_title_that_names_it(self) -> None:
        topics = {"old": "proj release notes", "live": "Fix login bug"}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["old", "live"], topics, {"old": "proj", "live": "proj"}) as t:
            t.glyph.update(old="\u2733", live="\u2733")
            t.poll()  # the old session was idle before, and has no hook of its own
            t.hook("live", "userpromptsubmit")
            t.glyph["live"] = "\u2802"
            kinds: list[str] = []
            for _ in range(5):
                t.tick(3.5)
                snap = t.poll()
                kinds += [n["kind"] for n in snap["nudges"]]
                self.assertNotIn("done", [a["rawStatus"] for a in snap["agents"]], snap["agents"])
            t.hook("live", "permissionrequest", tool_name="Bash", tool_input={"command": "make"})
            t.glyph["live"] = "\u2733"
            t.tick(1)
            snap = t.poll()
            kinds += [n["kind"] for n in snap["nudges"]]
            self.assertEqual(kinds, ["critical"])
            self.assertNotIn("done", [a["rawStatus"] for a in snap["agents"]], snap["agents"])
            waiting = [a for a in snap["agents"] if a["rawStatus"] == "waiting"]
            self.assertEqual(len(waiting), 1)
            self.assertTrue(waiting[0]["ambiguousAddress"] or not waiting[0]["id"].startswith("win:"), waiting)

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the QML functions")
    def test_round25_clear_and_jump_retire_queued_ready_cards(self) -> None:
        # A jump retires nothing itself: the helper acks it once it worked, and the next snapshot retires the card
        root = Path(__file__).resolve().parent.parent / "quickshell"
        script = r"""
const fs=require('fs');
const agents=fs.readFileSync(process.argv[1],'utf8'), notes=fs.readFileSync(process.argv[2],'utf8');
const grab=(src,n)=>{const i=src.indexOf('    function '+n+'(');return src.slice(i,src.indexOf('\n    }\n',i)+6)};
function world(){
  const retired=[];
  const api=new Function('retired',`let attentionIds={},allActiveItems=[],seenDone={},actionQueue=[],helperPath='h';
    const agentsScope={agentNudge:(a,b,c,kind,t,id)=>{if(kind==='resolve')retired.push(id)}};
    function enqueueAction(){}function close(){}
    ${['resolveToast','focusAgent','ackAgent','ackAll','retireStale'].map(n=>grab(agents,n)).join('\n')}
    return {focusAgent,ackAgent,ackAll,retireStale,set:(a,d,s)=>{allActiveItems=a;attentionIds=d;seenDone=s},seen:()=>seenDone}`)(retired);
  return {...api,retired};
}
const out={};
const done=[{agentId:'t3:A',status:'done'},{agentId:'win:0x1',status:'done'}];
let w=world(); w.set(done,{},{}); w.ackAll(); out.clear=w.retired.slice().sort();
w=world(); w.set(done,{},{}); w.focusAgent('t3:A'); out.jump=w.retired.slice();
w=world(); w.set(done,{},{'t3:A':true,'win:0x1':true});
w.retireStale([{agentId:'t3:A',status:'done',acked:false},{agentId:'win:0x1',status:'working',acked:false}]);
out.moved=w.retired.slice();
console.log(JSON.stringify(out));
"""
        res = subprocess.run(["node", "-e", script, str(root / "AgentsOverlay.qml"), str(root / "NotificationsOverlay.qml")],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {"clear": ["t3:A", "win:0x1"], "jump": [], "moved": ["win:0x1"]})

    def test_round26_a_finish_no_poll_saw_is_announced_after_a_background_prompt_is_answered(self) -> None:
        ask = {"tool_name": "Bash", "tool_input": {"command": "make"}, "agent_id": "sub1"}
        for same_poll in (True, False):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["a", "b"]) as t:
                kinds: list[str] = []

                def poll() -> dict:
                    snap = t.poll()
                    kinds.extend(n["kind"] for n in snap["nudges"])
                    return {x["id"]: x["status"] for x in snap["agents"]}

                t.glyph.update(a="\u2733", b="\u2733")
                poll()
                t.tick(4)
                t.hook("a", "userpromptsubmit")
                t.glyph["a"] = "\u2802"
                t.tick(4)
                poll()
                t.hook("a", "stop")
                t.glyph["a"] = "\u2733"
                if not same_poll:
                    t.tick(2)
                    poll()
                t.tick(1)
                t.hook("a", "permissionrequest", **ask)
                t.tick(1)
                poll()
                t.tick(4)
                t.hook("a", "posttooluse", **ask)
                t.tick(2)
                poll()
                t.tick(4)
                rows = poll()
                self.assertEqual(sorted(kinds), ["ai", "critical"], same_poll)
                self.assertEqual(sorted(v for v in rows.values() if v != "idle"), ["done"], (same_poll, rows))

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the QML functions")
    def test_round26_a_jump_that_fails_keeps_the_ready_card(self) -> None:
        root = Path(__file__).resolve().parent.parent / "quickshell"
        script = r"""
const src=require('fs').readFileSync(process.argv[1],'utf8');
const grab=n=>{const i=src.indexOf('    function '+n+'(');return src.slice(i,src.indexOf('\n    }\n',i)+6)};
const retired=[];
const api=new Function('retired',`let seenDone={},actionQueue=[],helperPath='h';
  const agentsScope={agentNudge:(a,b,c,kind,t,id)=>{if(kind==='resolve')retired.push(id)}};
  function enqueueAction(){}function close(){}
  ${['resolveToast','focusAgent','retireStale'].map(grab).join('\n')}
  return {focusAgent,retireStale}`)(retired);
api.retireStale([{agentId:'t3:A',status:'done',acked:false}]);
api.focusAgent('t3:A');
const afterJump=retired.slice();
api.retireStale([{agentId:'t3:A',status:'done',acked:false}]);  // the jump failed: still unacked
const afterFailed=retired.slice();
api.retireStale([]);                                            // the jump worked: acked, so it left the list
console.log(JSON.stringify({afterJump,afterFailed,afterAck:retired.slice()}));
"""
        res = subprocess.run(["node", "-e", script, str(root / "AgentsOverlay.qml")], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {"afterJump": [], "afterFailed": [], "afterAck": ["t3:A"]})

    def test_round27_a_topic_that_names_another_folder_does_not_take_a_blocked_prompt(self) -> None:
        topics = {"alpha": "Update docs for v2", "docs": "Refactor parser"}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "docs"], topics) as t:
            t.glyph.update(alpha="\u2733", docs="\u2733")
            t.active = "0x0"  # the user is looking at alpha's window
            t.poll()
            t.tick(3.5)
            t.poll()
            t.hook("docs", "userpromptsubmit")
            t.glyph["docs"] = "\u2802"
            t.tick(3.5)
            t.poll()
            t.hook("docs", "permissionrequest", tool_name="Bash", tool_input={"command": "make"})
            t.glyph["docs"] = "\u2733"
            kinds: list[str] = []
            for _ in range(4):
                t.tick(3.5)
                snap = t.poll()
                kinds += [n["kind"] for n in snap["nudges"]]
            self.assertEqual(kinds, ["critical"], kinds)
            waiting = [a for a in snap["agents"] if a["rawStatus"] == "waiting"]
            self.assertEqual(len(waiting), 1, snap["agents"])
            self.assertFalse(waiting[0]["acked"], waiting)  # looking at the wrong window is not looking at the prompt
            self.assertNotIn("done", [a["rawStatus"] for a in snap["agents"]], snap["agents"])

    def test_round27_a_topic_that_names_a_folder_does_not_report_that_sessions_work_as_done(self) -> None:
        topics = {"alpha": "Update docs for v2", "docs": "Refactor parser"}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "docs"], topics) as t:
            t.glyph.update(alpha="\u2733", docs="\u2733")
            t.poll()
            t.tick(3.5)
            t.poll()
            t.hook("docs", "userpromptsubmit")
            t.glyph["docs"] = "\u2802"
            kinds: list[str] = []
            for n in range(6):
                t.tick(3.5)
                if n == 2:
                    t.hook("docs", "posttooluse", tool_name="Read")
                snap = t.poll()
                kinds += [x["kind"] for x in snap["nudges"]]
            self.assertEqual(kinds, [], kinds)
            t.hook("docs", "stop")
            t.glyph["docs"] = "\u2733"
            t.tick(1)
            snap = t.poll()
            self.assertEqual([n["kind"] for n in snap["nudges"]], ["ai"])
            self.assertEqual(sum(a["rawStatus"] == "done" for a in snap["agents"]), 1, snap["agents"])

    def test_round27_a_finish_just_after_a_poll_is_not_swallowed_by_an_older_one(self) -> None:
        folders = ["alpha", "bravo", "vesper"]
        topics = {"alpha": "Topic one", "bravo": "Topic two", "vesper": "Topic three"}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), folders, topics) as t:
            for f in folders:
                t.hook(f, "userpromptsubmit")
            t.tick(3.5)
            t.poll()
            t.hook("alpha", "stop")
            t.glyph["alpha"] = "\u2733"
            t.tick(3.5)
            self.assertEqual([n["kind"] for n in t.poll()["nudges"]], ["ai"])  # alpha, announced once
            t.tick(0.2)
            t.hook("bravo", "permissionrequest", tool_name="Bash", tool_input={"command": "make"})
            t.glyph["bravo"] = "\u2733"
            t.tick(0.5)
            t.hook("vesper", "stop")
            t.glyph["vesper"] = "\u2733"
            t.tick(2.8)
            nudges: list[tuple[str, str]] = []
            for _ in range(5):
                snap = t.poll()
                nudges += [(n["kind"], n["agentId"]) for n in snap["nudges"]]
                t.tick(3.5)
            vesper = {"win:0x2", "hook:claude:106"}  # its window row or its own hook row
            self.assertEqual(sorted(k for k, _ in nudges), ["ai", "critical"], nudges)
            self.assertIn(next(a for k, a in nudges if k == "ai"), vesper, nudges)  # not alpha again
            ids = [a["id"] for a in snap["agents"] if a["rawStatus"] == "done"]
            self.assertNotIn("hook:claude:102", ids)  # alpha's finish keeps the one row its window gave it
            self.assertTrue(vesper & set(ids), ids)

    def test_round28_a_new_turn_in_one_window_does_not_erase_another_sessions_finish(self) -> None:
        folders = ["alpha", "beta", "gamma"]
        topics = {"alpha": "Topic one", "beta": "Topic two", "gamma": "Topic three"}
        ask = {"tool_name": "Bash", "tool_input": {"command": "make deploy"}}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), folders, topics) as t:
            def done_ids() -> list[str]:
                return sorted(a["id"] for a in snap["agents"] if a["rawStatus"] == "done")

            for f in folders:
                t.hook(f, "userpromptsubmit")
            t.tick(3.5)
            t.poll()
            t.hook("alpha", "permissionrequest", **ask)  # alpha asks, and its window goes idle
            t.glyph["alpha"] = "\u2733"
            t.tick(3.5)
            t.poll()
            t.hook("beta", "stop")
            t.glyph["beta"] = "\u2733"
            t.tick(3.5)
            snap = t.poll()
            self.assertEqual(sum(a["rawStatus"] == "done" for a in snap["agents"]), 1, snap["agents"])
            t.hook("alpha", "posttooluse", **ask)  # approved, working again
            t.glyph["alpha"] = "\u2802"
            t.tick(3.5)
            t.poll()
            t.hook("gamma", "stop")
            t.glyph["gamma"] = "\u2733"
            t.tick(3.5)
            snap = t.poll()
            self.assertEqual(len(done_ids()), 2, snap["agents"])
            t.hook("gamma", "userpromptsubmit")  # gamma's window starts a new turn
            t.glyph["gamma"] = "\u2802"
            for _ in range(3):
                t.tick(3.5)
                snap = t.poll()
                self.assertEqual(len(done_ids()), 1, snap["agents"])  # beta's finish is still there, once
            self.assertEqual(snap["counts"]["done"], 1)

    def test_round29_a_topic_naming_a_hidden_tabs_folder_does_not_take_its_title(self) -> None:
        # One terminal window with two tabs: only the visible tab's title shows. Its topic names the hidden
        # tab's folder as a plain word, which must not make the title the hidden tab's.
        for hidden_event, expect, nudge in (("stop", "done", "ai"), ("stopfailure", "error", "error")):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["webapp", "docs"], {"webapp": "Update docs for v2"}) as t:
                every_window = t.clients
                t.clients = lambda: every_window()[:1]  # only the visible tab has a window title
                t.glyph["webapp"] = t.glyph["docs"] = "\u2733"
                t.poll()
                t.tick(3)
                t.hook("webapp", "userpromptsubmit")
                t.glyph["webapp"] = "\u2802"
                t.hook("docs", "userpromptsubmit")
                t.tick(3)
                t.poll()
                t.hook("docs", hidden_event)
                t.tick(3)
                snap = t.poll()
                docs = [a for a in snap["agents"] if a["id"].endswith(":104")]  # the hidden tab's process
                self.assertEqual([(a["title"], a["rawStatus"]) for a in docs], [("docs", expect)], snap["agents"])
                self.assertEqual([n["kind"] for n in snap["nudges"]], [nudge], snap["nudges"])

    def test_round29_an_acknowledged_finish_is_not_announced_again_beside_a_blocked_sibling(self) -> None:
        ask = {"tool_name": "Bash", "tool_input": {"command": "make deploy"}}
        for how in ("ack", "ack_all"):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "beta"]) as t:
                ready = []

                def poll() -> dict:
                    snap = t.poll()
                    ready.extend(n["agentId"] for n in snap["nudges"] if n["kind"] == "ai")
                    return snap

                poll()
                t.hook("alpha", "userpromptsubmit")
                t.hook("beta", "userpromptsubmit")
                t.tick(3.5)
                poll()
                t.tick(5.5)
                t.hook("alpha", "stop")  # alpha finishes, and its window shows it
                t.glyph["alpha"] = "\u2733"
                t.tick(2)
                snap = poll()
                self.assertEqual(len(ready), 1, snap["agents"])
                t.tick(3)
                t.hook("beta", "permissionrequest", **ask)  # within the slack after alpha's finish
                t.glyph["beta"] = "\u2733"
                poll()
                t.tick(5)
                if how == "ack":
                    ar.cmd_ack(ready[0])
                else:
                    ar.cmd_ack_all()
                for _ in range(3):
                    t.tick(2)
                    snap = poll()
                self.assertEqual(len(ready), 1, (how, ready))  # announced once, from alpha's window
                self.assertEqual(sum(a["rawStatus"] == "done" for a in snap["agents"]), 0, (how, snap["agents"]))

    def test_round30_a_topic_starting_with_a_siblings_folder_does_not_swap_their_hooks(self) -> None:
        # alpha's window is titled with a topic that begins with beta's folder name. A session in a shared
        # terminal owns a window by its title only when the title is its folder, so beta's steady stream of
        # events must not make alpha's finished window look busy.
        for topic in ("Fix login bug", "beta deploy", "beta: deploy", "beta - deploy", "deploy - beta"):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "beta"], {"alpha": topic, "beta": "Refactor parser"}) as t:
                ready: list[str] = []

                def beta_reads() -> None:
                    t.hook("beta", "posttooluse", tool_name="Read", tool_input={"file_path": "/x"})

                def poll() -> None:
                    ready.extend(n["agentId"] for n in t.poll()["nudges"] if n["kind"] == "ai")

                t.glyph.update(alpha="\u2733", beta="\u2733")
                t.poll()
                t.hook("alpha", "userpromptsubmit")
                t.hook("beta", "userpromptsubmit")
                t.glyph.update(alpha="\u2802", beta="\u2802")
                for turn in range(2):
                    for _ in range(3):
                        t.tick(3.0)
                        beta_reads()
                        poll()
                    t.tick(1.0)
                    t.hook("alpha", "stop")  # alpha finishes a turn
                    t.glyph["alpha"] = "\u2733"
                    for _ in range(2 if turn == 0 else 1):
                        t.tick(3.0)
                        beta_reads()
                        poll()
                    if turn == 0:
                        t.tick(1.0)
                        t.hook("alpha", "userpromptsubmit")
                        t.glyph["alpha"] = "\u2802"
                self.assertEqual(ready, ["win:0x0", "win:0x0"], topic)

    def test_round31_a_visible_topic_starting_with_a_hidden_tabs_folder_does_not_take_its_row(self) -> None:
        # Same layout as round 29, with topics that start or end with the hidden tab's folder name
        ask = {"tool_name": "Bash", "tool_input": {"command": "make deploy"}}
        for topic in ("Fix login bug", "Docs cleanup", "Fix - docs"):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["webapp", "docs"], {"webapp": topic}) as t:
                every_window = t.clients
                t.clients = lambda: every_window()[:1]  # only the visible tab has a window title
                t.glyph["webapp"] = t.glyph["docs"] = "\u2733"
                t.poll()
                t.tick(3)
                t.hook("webapp", "userpromptsubmit")
                t.hook("docs", "userpromptsubmit")
                t.tick(3)
                snap = t.poll()
                docs = [a for a in snap["agents"] if a["id"].endswith(":104")]
                self.assertEqual([(a["title"], a["rawStatus"]) for a in docs], [("docs", "working")], (topic, snap["agents"]))
                self.assertEqual(snap["nudges"], [], topic)
                t.tick(7)
                snap = t.poll()
                self.assertEqual([n["kind"] for n in snap["nudges"]], [], (topic, snap["nudges"]))
                t.active = "0x0"  # the user is in the visible tab's window
                t.hook("docs", "permissionrequest", **ask)
                t.tick(1)
                snap = t.poll()
                self.assertEqual([n["kind"] for n in snap["nudges"]], ["critical"], (topic, snap["nudges"]))

    def test_round31_a_plain_shell_window_titled_with_a_folder_does_not_take_a_session(self) -> None:
        # api's session shows in window 0x0 (topic title); web's session sits in a background tab. A plain shell in
        # api's folder has its own window titled with that folder, which says nothing about api's session.
        ask = {"tool_name": "Bash", "tool_input": {"command": "make deploy"}}
        for shell_title in ("zsh", "~/u/api"):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["api", "web"]) as t:
                t.children[100].append(105)
                t.children[105] = []
                t.info[105] = ("zsh", "zsh", "/home/u/api")
                every_window = t.clients
                t.clients = lambda: [every_window()[0], {"class": "com.mitchellh.ghostty", "address": "0xSHELL",
                                                         "workspace": {"id": 1}, "pid": 100, "title": shell_title}]
                t.glyph["api"] = t.glyph["web"] = "\u2733"
                t.poll()
                t.tick(3)
                t.hook("api", "userpromptsubmit")
                t.hook("web", "userpromptsubmit")
                t.tick(3)
                t.poll()
                t.hook("api", "stop")
                t.hook("web", "permissionrequest", **ask)
                t.active = "0x0"  # the user is in api's window
                t.tick(1)
                snap = t.poll()
                kinds = sorted(n["kind"] for n in snap["nudges"])
                self.assertIn("critical", kinds, (shell_title, snap["nudges"]))
                by_id = {a["id"]: a for a in snap["agents"]}
                self.assertEqual(by_id["hook:claude:104"]["rawStatus"], "waiting", (shell_title, snap["agents"]))
                self.assertNotEqual(by_id["win:0x0"]["rawStatus"], "waiting", (shell_title, snap["agents"]))
                t.tick(5)
                snap = t.poll()
                self.assertFalse(
                    {a["id"]: a for a in snap["agents"]}["hook:claude:104"]["acked"], (shell_title, snap["agents"])
                )

    def test_round32_an_idle_session_without_a_working_hook_does_not_take_a_spinning_window(self) -> None:
        # alpha is working in a window titled "beta deploy". beta's session never prompted (no hook at all, or only
        # the idle reminder), so the spinning window is not its own and its idle window must stay idle.
        topics = {"alpha": "beta deploy", "beta": "Write the docs"}
        for beta_hook in ("none", "idle"):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "beta"], topics) as t:
                t.glyph.update(alpha="\u2733", beta="\u2733")
                t.poll()
                if beta_hook == "idle":
                    t.hook("beta", "notification", notification_type="idle_prompt", message="Claude is waiting for your input")
                t.tick(3.5)
                t.hook("alpha", "userpromptsubmit")
                t.glyph["alpha"] = "\u2802"
                for _ in range(3):
                    t.tick(3.5)
                    snap = t.poll()
                    beta_window = [a for a in snap["agents"] if a["address"] == "0x1"]
                    self.assertEqual([a["rawStatus"] for a in beta_window], ["idle"], (beta_hook, snap["agents"]))
                    self.assertEqual(snap["nudges"], [], (beta_hook, snap["nudges"]))

    def test_round32_a_sibling_that_went_straight_on_does_not_take_the_finish_a_window_showed(self) -> None:
        idle, spin = "\u2733", "\u2802"
        ask = {"tool_name": "Bash", "tool_input": {"command": "make x"}}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "beta"]) as t:
            ready: list[str] = []

            def poll() -> dict:
                snap = t.poll()
                ready.extend(n["agentId"] for n in snap["nudges"] if n["kind"] == "ai")
                return snap

            t.glyph.update(alpha=idle, beta=idle)
            poll()
            t.tick(3.5)
            poll()
            for folder in ("alpha", "beta"):
                t.hook(folder, "userpromptsubmit")
                t.glyph[folder] = spin
            t.tick(3.5)
            poll()
            t.tick(1.0)
            t.hook("alpha", "stop")  # alpha finishes, and its window goes idle
            t.glyph["alpha"] = idle
            t.tick(0.6)
            t.hook("beta", "stop")  # beta finishes just after and goes straight on
            t.tick(0.6)
            t.hook("beta", "userpromptsubmit")
            t.tick(1.3)
            poll()
            self.assertEqual(ready, ["win:0x0"])
            t.tick(1.0)
            t.hook("beta", "permissionrequest", **ask)
            t.glyph["beta"] = idle
            t.tick(2.5)
            snap = poll()
            self.assertEqual(ready, ["win:0x0"], snap["agents"])  # one finish, announced once
            self.assertEqual(snap["counts"]["done"], 1, snap["agents"])

    def test_round32_a_turn_shorter_than_one_poll_is_still_announced_in_a_shared_terminal(self) -> None:
        idle, spin = "\u2733", "\u2802"
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "beta"]) as t:
            t.glyph.update(alpha=idle, beta=idle)
            t.poll()
            t.tick(3.5)
            t.poll()
            t.tick(0.5)
            t.hook("alpha", "userpromptsubmit")
            t.glyph["alpha"] = spin
            t.tick(2.2)
            t.hook("alpha", "stop")  # the whole turn fits between two polls
            t.glyph["alpha"] = idle
            ready: list[str] = []
            for gap in (0.8, 3.5, 3.5, 3.5):
                t.tick(gap)
                snap = t.poll()
                ready.extend(n["agentId"] for n in snap["nudges"] if n["kind"] == "ai")
            self.assertEqual(len(ready), 1, ready)
            self.assertEqual(snap["counts"]["done"], 1, snap["agents"])

    def test_round32_a_quick_retry_after_a_failed_turn_is_announced_when_it_finishes(self) -> None:
        idle, spin = "\u2733", "\u2802"
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha"]) as t:
            t.glyph["alpha"] = idle
            t.poll()
            t.tick(3.5)
            t.poll()
            t.hook("alpha", "userpromptsubmit")
            t.glyph["alpha"] = spin
            t.tick(3.5)
            t.poll()
            t.tick(1.0)
            t.hook("alpha", "stopfailure", error="API Error: 529")
            t.glyph["alpha"] = idle
            t.tick(2.5)
            snap = t.poll()
            self.assertEqual([n["kind"] for n in snap["nudges"]], ["error"])
            t.tick(0.5)
            t.hook("alpha", "userpromptsubmit")  # retried, and the retry ends before the next poll
            t.glyph["alpha"] = spin
            t.tick(2.0)
            t.hook("alpha", "stop")
            t.glyph["alpha"] = idle
            t.tick(1.0)
            snap = t.poll()
            self.assertEqual([a["rawStatus"] for a in snap["agents"]], ["done"])
            self.assertEqual([n["kind"] for n in snap["nudges"]], ["ai"], snap["nudges"])

    def test_round32_a_second_finish_does_not_erase_a_siblings_unread_finish(self) -> None:
        idle, spin = "\u2733", "\u2802"
        ask = {"tool_name": "Bash", "tool_input": {"command": "make"}}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["svc-a", "svc-b"]) as t:
            t.glyph.update({"svc-a": idle, "svc-b": idle})
            t.poll()
            t.tick(3.5)
            t.poll()

            def step(folder: str, ev: str, glyph: str, **payload) -> list[str]:  # one hook event, then one poll
                t.hook(folder, ev, **payload)
                t.glyph[folder] = glyph
                t.tick(3.5)
                return sorted(a["id"] for a in t.poll()["agents"] if a["rawStatus"] == "done")

            step("svc-a", "userpromptsubmit", spin)
            step("svc-b", "userpromptsubmit", spin)
            step("svc-a", "permissionrequest", idle, **ask)
            self.assertEqual(step("svc-b", "stop", idle), ["hook:claude:104"])
            step("svc-a", "posttooluse", spin, **ask)
            self.assertEqual(step("svc-a", "stop", idle), ["hook:claude:104", "win:0x0"])
            step("svc-a", "userpromptsubmit", spin)
            # svc-b's finish was never read, and svc-a finishing again must not take it for its own
            self.assertEqual(step("svc-a", "stop", idle), ["hook:claude:104", "win:0x0"])

    def test_round33_a_link_request_keeps_asking_through_a_silent_or_failed_later_run(self) -> None:
        # T3 only stops showing a link card for a newer message from the user or a newer completed run that is
        # not an automatic idle compaction, so neither a compaction nor a failed run may turn it into "done"
        compaction = {"text": "/compact", "idleCompaction": "beforeCacheExpires", "createdBy": "agent",
                      "creationSource": "server", "attachments": []}
        for later_run, status, message in (("compaction", "completed", compaction), ("failed retry", "failed", None)):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                conn = make_t3_db(root / "statev2.sqlite")
                conn.executescript(
                    """
                    ALTER TABLE orchestration_v2_projection_runs ADD COLUMN payload_json TEXT;
                    CREATE TABLE orchestration_v2_projection_turn_items (
                      turn_item_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, run_id TEXT,
                      type TEXT NOT NULL, status TEXT NOT NULL, updated_at TEXT
                    );
                    CREATE TABLE orchestration_v2_projection_messages (
                      message_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, role TEXT NOT NULL, payload_json TEXT NOT NULL
                    );
                    """
                )
                conn.execute("INSERT INTO orchestration_v2_projection_threads VALUES ('th','p1','Linking','antigravity',?,NULL,NULL,'{}')", (iso_ago(30),))
                conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r1','th',1,'completed',?,?,?)",
                             (iso_ago(60), iso_ago(50), json.dumps({"startedAt": iso_ago(59)})))
                conn.execute("INSERT INTO orchestration_v2_projection_turn_items VALUES ('ti1','th','r1','link_request','waiting',?)", (iso_ago(50),))
                conn.commit()
                with (
                    mock.patch.object(ar, "T3_DB", root / "statev2.sqlite"),
                    mock.patch.object(ar, "RUNTIME_DIR", root),
                    mock.patch.object(ar, "STATE_FILE", root / "state.json"),
                    mock.patch.object(ar, "LOCK_FILE", root / "state.lock"),
                    mock.patch.object(ar, "PERSIST_DIR", root),
                    mock.patch.object(ar, "ACKED_FILE", root / "acked.json"),
                    mock.patch.object(ar, "get_hypr_clients", return_value=([], "", "", True)),
                    mock.patch.object(ar, "scan_proc_tree", return_value=({}, {})),
                    mock.patch.object(ar, "load_hooks", return_value=[]),
                    mock.patch.object(ar, "_collect_herdr_agents", return_value=([], True)),
                    mock.patch.object(ar, "signal_waybar"),
                ):
                    for _ in range(2):
                        snap = ar.build_snapshot(emit_nudges=True)
                    self.assertEqual([(a["id"], a["rawStatus"]) for a in snap["agents"]], [("t3:th", "waiting")], later_run)
                    if message:
                        conn.execute("INSERT INTO orchestration_v2_projection_messages VALUES ('m2','th','user',?)", (json.dumps(message),))
                    conn.execute("INSERT INTO orchestration_v2_projection_runs VALUES ('r2','th',2,?,?,?,?)",
                                 (status, iso_ago(5), iso_ago(4), json.dumps({"userMessageId": "m2"} if message else {"startedAt": iso_ago(5)})))
                    conn.commit()
                    snap = ar.build_snapshot(emit_nudges=True)
                    self.assertEqual([(a["id"], a["rawStatus"]) for a in snap["agents"]], [("t3:th", "waiting")], (later_run, snap["agents"]))
                    self.assertEqual([n["kind"] for n in snap["nudges"]], [], (later_run, snap["nudges"]))
                conn.close()

    def test_round33_a_headless_sdk_claude_is_not_an_interactive_terminal_session(self) -> None:
        # Hosts such as T3 Code start claude with stream-json in and out and no -p; a terminal that launched the
        # host must not list those sessions as its own
        sdk = "claude\x00--output-format\x00stream-json\x00--verbose\x00--input-format\x00stream-json\x00--model\x00sonnet"
        self.assertTrue(ar._is_oneshot_agent_cmd("claude", sdk))
        self.assertTrue(ar._is_oneshot_agent_cmd("claude", "/usr/bin/claude --output-format=stream-json --verbose"))
        self.assertTrue(ar._is_oneshot_agent_cmd("claude", "claude --input-format stream-json"))
        self.assertFalse(ar._is_oneshot_agent_cmd("claude", "claude\x00--model\x00sonnet\x00fix the stream-json parser"))
        self.assertFalse(ar._is_oneshot_agent_cmd("claude", "claude --resume abc --model sonnet"))
        now = time.time()
        clients = [{"class": "kitty", "address": "0xterm", "workspace": {"id": 1}, "title": "t3code", "pid": 100}]
        children = {100: [101], 101: [102], 102: [103], 103: [104]}
        info = {
            100: ("kitty", "kitty", "/tmp"),
            101: ("zsh", "zsh", "/home/u/t3code"),
            102: ("t3code", "t3code", "/home/u/t3code"),
            103: ("t3", "t3", "/home/u/t3code"),
            104: ("claude", sdk, "/home/u/t3code"),
        }
        hooks = [{"kind": "claude", "status": "done", "ts": now - 3, "message": "", "cwd": "/home/u/t3code",
                  "pid": 104, "agent_pid": 104, "ancestors": [104, 103, 102, 101, 100]}]
        agents, _ = ar.collect_terminal_agents(clients, children, info, hooks, now)
        self.assertEqual([a["id"] for a in agents if a["kind"] == "claude"], [])

    def test_round33_a_quick_turn_finishing_after_a_seen_sibling_is_announced_once_each(self) -> None:
        idle, spin = "\u2733", "\u2802"
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha", "beta"]) as t:
            t.glyph.update(alpha=idle, beta=idle)
            t.poll()
            t.tick(3.5)
            t.poll()
            t.hook("beta", "userpromptsubmit")
            t.glyph["beta"] = spin
            t.tick(3.5)
            t.poll()  # beta is seen working
            t.tick(0.3)
            t.hook("beta", "stop")  # beta's window goes idle, which shows its finish
            t.glyph["beta"] = idle
            t.tick(0.3)
            t.hook("alpha", "userpromptsubmit")
            t.glyph["alpha"] = spin
            t.tick(1.5)
            t.hook("alpha", "stop")  # alpha's whole turn fits before the next poll
            t.glyph["alpha"] = idle
            t.tick(0.5)
            snap = t.poll()
            self.assertEqual(sorted(n["agentId"] for n in snap["nudges"] if n["kind"] == "ai"), ["hook:claude:102", "win:0x1"], snap["nudges"])
            self.assertEqual(sorted(a["id"] for a in snap["agents"] if a["rawStatus"] == "done"), ["hook:claude:102", "win:0x1"], snap["agents"])
            t.tick(3.5)
            snap = t.poll()
            self.assertEqual(snap["nudges"], [])  # and neither is announced again
            self.assertEqual(snap["counts"]["done"], 2, snap["agents"])

    @unittest.skipUnless(shutil.which("node"), "node is needed to run the overlay functions")
    def test_round34_a_critical_card_keeps_its_action_buttons_through_do_not_disturb(self) -> None:
        qml = Path(__file__).resolve().parent.parent / "quickshell" / "NotificationsOverlay.qml"
        script = r"""
const src=require('fs').readFileSync(process.argv[1],'utf8');
const grab=n=>{const i=src.indexOf('    function '+n+'(');return src.slice(i,src.indexOf('\n    }\n',i)+6)};
const names=['setPaused','queueEntry','insertOrUpdateCard','drainQueue','removeById','requestDismiss'];
function world(){
  const rows=[];
  const model={get count(){return rows.length},get:i=>rows[i],insert:(i,e)=>rows.splice(i,0,{...e}),remove:i=>rows.splice(i,1),
    set:(i,e)=>Object.assign(rows[i],e),setProperty:(i,k,v)=>{rows[i][k]=v}};
  const api=new Function('activeModel',`let queuedEntries=[],liveObjects={},paused=false;function playChime(){}function syncPauseFile(){}
    ${names.map(grab).join('\n')}
    return {setPaused,queueEntry,insertOrUpdateCard,requestDismiss,live:liveObjects,q:()=>queuedEntries}`)(model);
  return {...api,rows};
}
const out={};
for (const hasActions of [true,false]) {
  const w=world();
  const c={nid:7,agentId:'',sticky:false,kind:'critical',summary:'pair',detail:'',tone:'',rev:0,hasActions};
  w.live[c.nid]={dismiss:()=>w.requestDismiss(c.nid)};
  w.insertOrUpdateCard(c);
  const before=w.rows.map(r=>r.hasActions);
  w.setPaused(true);
  const queued=w.q().map(r=>r.hasActions);
  w.setPaused(false);
  out[String(hasActions)]={before,queued,after:w.rows.map(r=>r.hasActions)};
}
console.log(JSON.stringify(out));
"""
        res = subprocess.run(["node", "-e", script, str(qml)], capture_output=True, text=True, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(json.loads(res.stdout), {
            "true": {"before": [True], "queued": [True], "after": [True]},
            "false": {"before": [False], "queued": [False], "after": [False]},
        })

    def test_round34_provider_hosts_started_by_t3_are_not_interactive_terminal_sessions(self) -> None:
        n = "\x00"
        for kind, argv in (
            ("codex", ["codex", "app-server", "-c", "x=0"]),
            ("codex", ["codex", "--model", "gpt-5", "mcp-server"]),
            ("opencode", ["opencode", "serve", "--hostname", "127.0.0.1", "--port", "0"]),
            ("opencode", ["opencode", "--log-level", "INFO", "serve"]),
        ):
            self.assertTrue(ar._is_oneshot_agent_cmd(kind, n.join(argv)), argv)
        # Sessions a person types into stay interactive, even when the prompt talks about these commands
        for kind, argv in (
            ("codex", ["codex", "--model", "gpt-5"]),
            ("codex", ["codex", "fix the app-server crash"]),
            ("opencode", ["opencode", "--model", "x"]),
            ("opencode", ["opencode", "fix the serve command"]),
            ("opencode", ["opencode", "--hostname", "127.0.0.1", "--port", "0"]),
        ):
            self.assertFalse(ar._is_oneshot_agent_cmd(kind, n.join(argv)), argv)
        now = time.time()
        clients = [{"class": "com.mitchellh.ghostty", "address": "0xW1", "workspace": {"id": 1}, "title": "zsh", "pid": 100}]
        children = {100: [101], 101: [102], 102: [103]}
        for host in (["codex", "app-server", "-c", "x=0"], ["opencode", "serve", "--port", "0"]):
            info = {
                100: ("ghostty", "ghostty", "/home/u"),
                101: ("zsh", "zsh", "/home/u/proj"),
                102: ("t3code", "/opt/t3code-bin/t3code", "/home/u/proj"),
                103: (host[0], n.join(host), "/home/u/proj"),
            }
            agents, _ = ar.collect_terminal_agents(clients, children, info, [], now)
            self.assertEqual([a["id"] for a in agents if a["kind"] in ("codex", "opencode")], [], host)

    def test_round35_a_session_blocked_on_a_prompt_stays_blocked_past_six_hours(self) -> None:
        ask = {"tool_name": "Bash", "tool_input": {"command": "make deploy"}}
        with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["alpha"]) as t:
            t.glyph["alpha"] = "\u2733"
            t.poll()
            t.tick(3.5)
            t.poll()
            t.hook("alpha", "userpromptsubmit")
            t.glyph["alpha"] = "\u2802"
            t.tick(3.5)
            t.poll()
            t.hook("alpha", "permissionrequest", **ask)
            t.glyph["alpha"] = "\u2733"
            waited = 0
            for hours in (1, 5, 7, 20):  # left overnight, with a poll after each stretch
                t.tick(hours * 3600 - waited)
                waited = hours * 3600
                snap = t.poll()
                self.assertEqual([a["rawStatus"] for a in snap["agents"]], ["waiting"], (hours, snap["agents"]))
            # The record of a session whose process is gone, or one that is no longer blocked, still expires
            hook_file = Path(td) / "hooks" / "alpha.json"
            data = json.loads(hook_file.read_text())
            now = t.clock[0]
            for status, agent_pid, kept in (("waiting", 102, True), ("waiting", 0, False), ("working", 102, False)):
                hook_file.write_text(json.dumps({**data, "status": status, "agent_pid": agent_pid, "ts": now - 7 * 3600}))
                loaded = ar.load_hooks(now, live_pids={102})
                self.assertEqual(bool(loaded), kept, (status, agent_pid))
                self.assertEqual(hook_file.exists(), kept, (status, agent_pid))
                if not kept:
                    hook_file.write_text(json.dumps(data))

    def test_round35_an_acknowledged_waiting_thread_stays_acknowledged_after_a_state_reset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rt, ps = Path(td) / "rt", Path(td) / "ps"
            clock = [time.time()]
            asked_at = clock[0] - 600

            def waiting_row() -> list[dict]:
                return [{"id": "t3:x", "source": "t3", "kind": "t3", "title": "Needs a link", "project": "demo",
                         "status": "waiting", "detail": "Needs link confirmation", "workspace": 2, "address": "0x1",
                         "threadId": "x", "updatedAt": asked_at, "episodeKey": "wait:req:r1"}]

            with (
                mock.patch.object(ar, "RUNTIME_DIR", rt),
                mock.patch.object(ar, "STATE_FILE", rt / "state.json"),
                mock.patch.object(ar, "LOCK_FILE", rt / "state.lock"),
                mock.patch.object(ar, "PERSIST_DIR", ps),
                mock.patch.object(ar, "ACKED_FILE", ps / "acked.json"),
                mock.patch.object(ar, "_collect_all_raw", side_effect=lambda *a, **k: (waiting_row(), "", "")),
                mock.patch.object(ar, "signal_waybar"),
                mock.patch.object(ar.time, "time", lambda: clock[0]),
            ):
                for _ in range(2):
                    snap = ar.build_snapshot(emit_nudges=True)
                    clock[0] += 3.5
                ar.cmd_ack("t3:x")
                clock[0] += 360
                snap = ar.build_snapshot(emit_nudges=True)
                self.assertEqual([(a["rawStatus"], a["acked"]) for a in snap["agents"]], [("waiting", True)])
                self.assertEqual(snap["nudges"], [])

                (rt / "state.json").unlink()  # reboot or tmpfs wipe, with acked.json kept
                kinds: list[str] = []
                for _ in range(3):
                    clock[0] += 3.5
                    snap = ar.build_snapshot(emit_nudges=True)
                    kinds += [n["kind"] for n in snap["nudges"]]
                    self.assertEqual([(a["rawStatus"], a["acked"]) for a in snap["agents"]], [("waiting", True)])
                clock[0] += 360
                snap = ar.build_snapshot(emit_nudges=True)
                kinds += [n["kind"] for n in snap["nudges"]]
                self.assertEqual(kinds, [])  # no alert and no recall for what was already acknowledged

                # A new request after the ack is a new episode and must still alert
                def newer_row() -> list[dict]:
                    row = waiting_row()
                    row[0].update(updatedAt=clock[0] - 5, episodeKey="wait:req:r1,r2")
                    return row

                with mock.patch.object(ar, "_collect_all_raw", side_effect=lambda *a, **k: (newer_row(), "", "")):
                    clock[0] += 3.5
                    snap = ar.build_snapshot(emit_nudges=True)
                self.assertEqual([(a["rawStatus"], a["acked"]) for a in snap["agents"]], [("waiting", False)])
                self.assertEqual([n["kind"] for n in snap["nudges"]], ["critical"], snap["nudges"])

    def test_round35_a_prompt_sent_right_after_esc_is_not_taken_for_the_interrupted_turn(self) -> None:
        idle, spin = "\u2733", "\u2802"
        for gap, after_esc in ((0.06, "idle"), (0.4, "idle"), (0.9, "idle"), (1.6, "idle")):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["api"]) as t:
                t.glyph["api"] = idle
                t.poll()
                t.tick(3.5)
                t.hook("api", "userpromptsubmit")
                t.glyph["api"] = spin
                t.tick(3.5)
                t.poll()
                t.interrupt("api")  # Esc, and the queued prompt follows within a moment
                t.glyph["api"] = idle
                t.tick(gap)
                t.hook("api", "userpromptsubmit")  # the new turn's title has not started to spin yet
                t.tick(1.0)
                hooks = ar.load_hooks(t.clock[0])
                self.assertEqual([(h["status"], bool(h.get("interrupted"))) for h in hooks], [("working", False)], gap)
                snap = t.poll()
                self.assertEqual([a["rawStatus"] for a in snap["agents"]], ["working"], (gap, snap["agents"]))
        # An Esc after the prompt is still read as an interruption, also within a second of the prompt
        for gap in (0.3, 2.0):
            with tempfile.TemporaryDirectory() as td, FakeTerminal(Path(td), ["api"]) as t:
                t.glyph["api"] = idle
                t.poll()
                t.tick(3.5)
                t.hook("api", "userpromptsubmit")
                t.glyph["api"] = spin
                t.tick(gap)
                t.interrupt("api")
                t.glyph["api"] = idle
                t.tick(0.5)
                hooks = ar.load_hooks(t.clock[0])
                self.assertEqual([(h["status"], bool(h.get("interrupted"))) for h in hooks], [("idle", True)], gap)


if __name__ == "__main__":
    unittest.main()
