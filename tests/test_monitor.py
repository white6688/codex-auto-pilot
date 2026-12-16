"""Regression checks for the scanner, log controls and connection recovery."""

import json
import unittest
import uuid
from unittest.mock import Mock, patch

from tests import test_core
from ui import Dashboard, compact_activity


class Monitor(unittest.TestCase):
    def setUp(self):
        f = self.f = test_core.Tests("test_timing")
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.s = f.s
        self.db = f.db

    def test_bad_record_does_not_block_following_failure(self):
        event = json.loads(self.f.line)
        turn = str(uuid.uuid4())
        with self.f.file.open("a", encoding="utf8") as out:
            for bad in (False, [], "bad-id", None):
                event["payload"]["turn_id"] = bad
                print(json.dumps(event), file=out)
            print('[ "event_msg" ]', file=out)
            print(
                json.dumps(
                    dict(
                        type="event_msg",
                        payload=dict(
                            type="token_count",
                            rate_limits=dict(primary=dict(used_percent=None)),
                        ),
                    )
                ),
                file=out,
            )
            event["payload"]["turn_id"] = turn
            print(json.dumps({"padding": "x" * 300, **event}), file=out)
        self.s.store.scan(self.f.file, False, 50)
        self.assertIsNotNone(self.s.store.job(turn))
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 2)

    def test_first_scan_ignores_history_but_keeps_unfinished_line(self):
        new = self.f.root / "new.jsonl"
        event = json.loads(self.f.line)
        turn = str(uuid.uuid4())
        event["payload"]["turn_id"] = turn
        line = json.dumps({"padding": "x" * 12000, **event}).encode()
        new.write_bytes(self.f.file.read_bytes() + line[:-6])
        with self.db:
            self.db.execute("DELETE FROM jobs")
        self.s.store.scan(new, True, 50)
        self.assertIsNone(self.f.job())
        with new.open("ab") as out:
            out.write(line[-6:] + b"\n")
        self.s.store.scan(new, False, 60)
        self.assertEqual(self.f.job()["turn"], turn)
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)

    def test_clear_retains_tasks_samples_offsets_and_cooldown(self):
        j = self.f.job()
        with self.db:
            self.db.execute("UPDATE jobs SET sent_at=80,state='RESUME_UNCERTAIN'")
            self.db.execute("INSERT INTO samples VALUES(50,'sample')")
            self.db.execute(
                "INSERT INTO jobs(tid,turn,sent_at,state,created,cwd) VALUES(?, 'previous',70,'COMPLETED',1,?)",
                (j["tid"], j["cwd"]),
            )
        self.s.publish()
        self.assertTrue(self.s.snapshot()["logs"])
        self.s.clear_logs()
        self.s.publish()
        self.assertEqual(self.s.snapshot()["logs"], [])
        self.assertEqual(self.s.snapshot()["activity"], [])
        self.assertEqual(self.s.store.job(j["turn"])["msg"], j["msg"])
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM cursors").fetchone()[0], 1
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM samples").fetchone()[0], 1
        )
        with self.db:
            self.s.store.add(
                j["tid"], "new", j["account"], j["cwd"], j["kind"], None, 100
            )
        self.assertEqual(self.s.store.job("new")["due"], 1000)

    def test_clear_cancel_does_nothing(self):
        dashboard = Mock(logs=["abc"])
        with patch("ui.messagebox.askyesno", return_value=False):
            Dashboard.clear_logs(dashboard)
        dashboard.service.clear_logs.assert_not_called()

    def test_no_flood_during_outage_then_ok(self):
        server = self.s.r = Mock()
        for n in range(3):
            self.s.connection_error(RuntimeError("account/rateLimits/read", -32603))
            self.assertFalse(self.s.snapshot()["windows"])
            if n < 2:
                server.close.assert_not_called()
        server.close.assert_called_once()
        self.assertIsNone(self.s.r)
        self.s.checked()
        self.s.publish()
        self.assertEqual(
            [x[2] for x in self.s.snapshot()["activity"][:2]], ["已连接", "等待客户端"]
        )
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM audit WHERE state='WAITING_CLIENT'"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.db.execute("SELECT checked FROM heartbeat").fetchone()[0],
            self.s.last_check,
        )

    def test_collapse_only_consecutive_identical_events(self):
        rows = [
            ("1", "", "等待客户端", "连接中"),
            ("2", "", "等待客户端", "连接中"),
            ("3", "a", "等待客户端", "连接中"),
        ]
        compact = compact_activity(rows)
        self.assertEqual(len(compact), 2)
        self.assertIn("2 次", compact[0][3])
        self.assertEqual(compact[-1], rows[-1])

    def test_three_recent_submissions_still_count_after_status_change(self):
        j = self.f.job()
        with self.db:
            for k in range(3):
                self.db.execute(
                    "INSERT INTO jobs(tid,turn,kind,state,created,sent_at) VALUES(?,?,'httpConnectionFailed','BLOCKED',1,?)",
                    (j["tid"], str(k), 4990 + k),
                )
            self.s.store.add(
                j["tid"],
                "new",
                j["account"],
                j["cwd"],
                "httpConnectionFailed",
                None,
                5000,
            )
        self.assertEqual(self.s.store.job("new")["state"], "BLOCKED")
