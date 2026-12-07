#!/usr/bin/env python3
"""Unit and regression tests for Swarmbar (agent-radar.py)."""
from __future__ import annotations

import importlib.util
import json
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
          status TEXT NOT NULL
        );
        """
    )
    conn.execute("INSERT INTO projection_projects VALUES ('p1', 'demo-proj')")
    return conn


class SwarmbarRegressionTests(unittest.TestCase):
    def test_title_matches_truncated_and_curly_quotes(self) -> None:
        self.assertTrue(ar.title_matches_window("Karpathy’s Current Employer", "No project / Karpathy's Current Employer"))
        self.assertTrue(ar.title_matches_window("AICharli Project Architecture and Verification", "aicharli-sandbox / AICharli Project Architecture..."))
        self.assertTrue(ar.title_matches_window("Find Best Qwen Model for Device", "No project / Find Best Qwen Model…"))
        self.assertFalse(ar.title_matches_window("Swarmbar", "No project / Prompting"))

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

            conn.commit()
            conn.close()

            with mock.patch.object(ar, "T3_DB", db):
                res = ar.collect_t3_agents({"workspace": 2, "address": "0x1"}, now, acked, is_cold_start=False)
                by_id = {a["id"]: a for a in res}

                self.assertEqual(by_id["t3:t-orphan"]["status"], "done")
                self.assertEqual(by_id["t3:t-parent"]["status"], "working")
                self.assertIn("waiting on 1 subagent", by_id["t3:t-parent"]["detail"])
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


if __name__ == "__main__":
    unittest.main()
