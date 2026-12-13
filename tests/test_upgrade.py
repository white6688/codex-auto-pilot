"""Regression checks for persisted tasks from the 0.1 preview."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from core import Ledger


class Upgrade(unittest.TestCase):
    def test_upgrade_preserves_waiting_and_uncertain_tasks(self):
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as folder:
            path = Path(folder) / "history.sqlite"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE jobs(tid TEXT, turn TEXT PRIMARY KEY, account TEXT,
                cwd TEXT, kind TEXT, pool TEXT, state TEXT, reason TEXT, due REAL,
                msg TEXT UNIQUE, created REAL, changed REAL, fingerprint TEXT, goal TEXT,
                opened REAL DEFAULT 0, verified INTEGER DEFAULT 0);
                INSERT INTO jobs(tid,turn,state,due,msg,goal) VALUES
                ('a','one','WAITING_QUOTA',800000,'msg1','saved'),
                ('b','two','RESUMING',1200,'msg2',''),
                ('c','three','COMPLETED',1000,'msg3','');
            """)
            db.close()
            for _ in range(2):
                upgraded = Ledger(path)
                try:
                    tasks = list(upgraded.db.execute("SELECT * FROM jobs ORDER BY tid"))
                    self.assertEqual(
                        [j["state"] for j in tasks],
                        ["WAITING_QUOTA", "RESUME_UNCERTAIN", "COMPLETED"],
                    )
                    self.assertEqual(tasks[0]["due"], 800000)
                    self.assertEqual(tasks[0]["goal"], "saved")
                    self.assertEqual(tasks[1]["msg"], "msg2")
                    self.assertIsNone(tasks[1]["native"])
                    self.assertEqual(
                        upgraded.db.execute("PRAGMA integrity_check").fetchone()[0],
                        "ok",
                    )
                finally:
                    upgraded.db.close()
