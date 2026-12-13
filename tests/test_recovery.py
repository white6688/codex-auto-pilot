"""Run scheduler cycles against an isolated ledger, advancing virtual time."""

import unittest
from unittest.mock import patch

from core import Ledger
from tests import test_core


class Recovery(unittest.TestCase):
    def setUp(self):
        f = self.fixture = test_core.Tests("test_timing")
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.s = f.s
        self.r = f.s.r
        self.original = self.r.call

    def job(self):
        return self.s.store.job(self.fixture.turn)

    def restart(self):
        self.s.store.db.close()
        self.s.store = Ledger(self.fixture.root / "test.db")
        self.addCleanup(self.s.store.db.close)

    def report_success(self, **params):
        return dict(
            data=[
                dict(
                    id="wake",
                    status="completed",
                    items=[
                        dict(type="userMessage", clientId=self.job()["msg"]),
                        dict(type="agentMessage", text="done"),
                    ],
                ),
                dict(id=self.fixture.turn, status="failed", items=[]),
            ]
        )

    def test_deep_link_failure_restart_and_recovery(self):
        self.r.q = test_core.limits(100)
        self.s.tick(100)
        self.fixture.owner.unlink()
        self.r.q = test_core.limits()
        with patch("os.startfile", side_effect=[OSError(), None]) as launch:
            self.s.tick(122)
            self.restart()
            self.s.tick(132)
            self.assertEqual(launch.call_count, 1)
            self.s.tick(180)
            self.assertEqual(launch.call_count, 2)
            self.assertFalse(self.r.writes)
            self.fixture.owner.touch()
            self.s.tick(195)
            self.s.tick(220)
        self.assertEqual(len(self.r.writes), 1)
        self.assertEqual(self.job()["queue_id"], "queue-1")

    def test_open_budget_continues_monitoring(self):
        self.fixture.owner.unlink()
        with patch("os.startfile") as launch:
            for now in (100, 130, 220, 400, 900, 3600, 36000):
                self.s.tick(now)
            self.assertEqual(launch.call_count, 4)
            self.assertFalse(self.r.writes)
            self.fixture.owner.touch()
            self.s.tick(36200)
        self.assertEqual(len(self.r.writes), 1)

    def test_catalog_directory_and_input_return(self):
        def offline(method, **params):
            data = self.original(method, **params)
            if method == "thread/list":
                data["data"] = []
            return data

        self.r.call = offline
        self.s.tick(100)
        self.assertEqual(self.job()["state"], "WAITING_CLIENT")
        self.r.call = self.original
        with patch("service.Path.is_dir", return_value=False):
            self.s.tick(160)

        def unavailable(method, **params):
            data = self.original(method, **params)
            if method == "thread/read":
                data["thread"]["canAcceptDirectInput"] = False
            return data

        self.r.call = unavailable
        self.s.tick(220)
        self.assertFalse(self.r.writes)
        self.assertEqual(self.job()["state"], "WAITING_CLIENT")
        self.r.call = self.original
        self.s.tick(250)
        self.assertEqual(len(self.r.writes), 1)

    def drop_activation(self):
        self.fixture.goal_fixture()

        def drop():
            raise TimeoutError

        self.r.hook = drop
        self.s.tick(100)
        self.assertEqual(self.job()["activation"], "intent")
        self.assertFalse(self.r.writes)
        self.restart()

    def test_restart_after_goal_activation_reply_lost(self):
        self.drop_activation()
        self.r.q = test_core.limits(100)
        self.s.tick(120)
        self.assertFalse(self.r.writes)
        self.r.q = test_core.limits()
        self.s.tick(130)
        self.restart()
        self.s.tick(160)
        self.assertEqual(len(self.r.writes), 1)
        self.assertEqual(len(self.r.activations), 1)

    def test_manual_pause_after_lost_reply(self):
        self.drop_activation()
        self.r.goal["status"] = "paused"
        self.s.tick(120)
        self.assertFalse(self.r.writes)
        self.assertEqual(self.job()["state"], "BLOCKED")

    def test_cancel_on_new_turn_after_activation(self):
        self.drop_activation()
        self.r.status = "completed"
        self.s.tick(120)
        self.assertFalse(self.r.writes)
        self.assertEqual(self.job()["state"], "CANCELLED")

    def test_activation_unconfirmed_never_blindly_activate_or_send(self):
        self.drop_activation()
        self.r.goal["status"] = "usageLimited"
        for t in (120, 300, 3600):
            self.s.tick(t)
        self.assertFalse(self.r.writes)
        self.assertEqual(len(self.r.activations), 1)

    def test_restart_after_goal_ready_before_enqueue(self):
        self.fixture.goal_fixture()
        self.r.hook = lambda: self.fixture.owner.unlink()
        self.s.tick(100)
        self.assertEqual(self.job()["activation"], "ready")
        self.assertFalse(self.r.writes)
        self.restart()
        self.fixture.owner.touch()
        self.s.tick(130)
        self.assertEqual(len(self.r.activations), 1)
        self.assertEqual(len(self.r.writes), 1)

    def test_lost_queue_receipt_pending_restart_and_consumption(self):
        def drop(method, **params):
            data = self.original(method, **params)
            if method == "thread/queue/add":
                self.r.queued = [data["queuedSubmission"]]
                raise TimeoutError
            return data

        self.r.call = drop
        self.s.tick(100)
        self.restart()
        self.fixture.owner.unlink()
        with patch("os.startfile") as launch:
            self.s.tick(120)
            self.assertEqual(self.job()["queue_id"], "queue-1")
            launch.assert_called_once()
            self.r.queued.append(dict(id="user", clientUserMessageId="manual"))
            self.s.tick(200)
            launch.assert_called_once()
        self.r.queued.clear()
        self.r.call = lambda m, **kw: (
            self.report_success()
            if m == "thread/turns/list"
            else self.original(m, **kw)
        )
        self.s.tick(400)
        self.assertEqual(self.job()["verified"], 1)
        self.assertEqual(len(self.r.writes), 1)

    def test_temporary_verify_error_then_paginated_execution(self):
        self.s.tick(100)

        def verify(method, **params):
            if method == "thread/turns/list":
                if broken:
                    raise RuntimeError("thread/turns/list", -32000)
                if params.get("cursor") is None:
                    return dict(
                        data=[dict(id=str(n), items=[]) for n in range(5)],
                        nextCursor="next",
                    )
                return self.report_success()
            return self.original(method, **params)

        self.r.call = verify
        broken = True
        self.s.tick(120)
        self.assertNotEqual(self.job()["state"], "BLOCKED")
        broken = False
        self.s.tick(160)
        self.assertEqual(self.job()["verified"], 1)
        self.assertEqual(len(self.r.writes), 1)

    def test_multiple_pools_missing_window_and_early_recovery(self):
        q = self.r.q
        pools = q["rateLimitsByLimitId"] = {
            "codex": q["rateLimits"],
            "other": dict(
                primary=dict(usedPercent=0),
                secondary=dict(usedPercent=100, resetsAt=36000),
            ),
        }
        self.s.tick(100)
        self.assertEqual(self.job()["state"], "WAITING_QUOTA")
        self.restart()
        other = pools.pop("other")
        self.s.tick(122)
        pools["other"] = other
        other.pop("secondary")
        self.s.tick(150)
        self.assertFalse(self.r.writes)
        other["secondary"] = dict(usedPercent=0)
        q["ordinaryUsageAllowed"] = None
        self.s.tick(180)
        self.assertFalse(self.r.writes)
        q["ordinaryUsageAllowed"] = True
        self.s.tick(200)
        self.assertEqual(len(self.r.writes), 1)

    def test_unknown_pool_recheck_disallows_shrinking_snapshot(self):
        q = test_core.limits()
        q["rateLimitsByLimitId"] = {
            "codex": q["rateLimits"],
            "other": dict(primary=dict(usedPercent=2)),
        }
        self.s.attempt(self.job(), q, 100)
        self.assertFalse(self.r.writes)
        self.assertEqual(self.job()["state"], "WAITING_QUOTA")
        self.r.q = q
        self.s.tick(120)
        self.assertEqual(len(self.r.writes), 1)

    def test_long_queue_only_reserves_its_project(self):
        self.s.tick(100)
        self.r.queued = [dict(self.r.writes[0], id="queue-1")]
        self.s.tick(150)
        self.assertEqual(self.job()["state"], "QUEUED")
        # A second project can use the global slot. The original directory
        # and its descendants must remain reserved for the pending message.
        with self.s.store.db:
            for name, path in (
                ("sub", self.fixture.root / "sub"),
                ("other", self.fixture.root.parent / "other"),
            ):
                self.s.store.add(
                    name,
                    name,
                    self.job()["account"],
                    str(path),
                    "usageLimitExceeded",
                    None,
                    151,
                )
        with patch.object(self.s, "attempt", return_value=False) as attempt:
            self.s.tick(160)
            attempt.assert_not_called()
            self.s.tick(240)
            attempt.assert_called_once()
            self.assertEqual(attempt.call_args.args[0]["tid"], "other")

    def test_do_not_open_user_edited_queued_message(self):
        self.s.tick(100)
        self.r.queued = [
            dict(
                self.r.writes[0], id="queue-1", input=[dict(type="text", text="edited")]
            )
        ]
        self.fixture.owner.unlink()
        with patch("os.startfile") as launch:
            self.s.tick(130)
            launch.assert_not_called()
        self.assertEqual(len(self.r.writes), 1)

    def test_idle_catalog_cache_and_manual_refresh(self):
        with self.s.store.db:
            self.s.store.db.execute("DELETE FROM jobs")
        with patch.object(self.r, "call", wraps=self.original) as call:
            self.s.tick(100)
            self.s.tick(130)
            self.s.refresh()
            self.s.tick(145)
            methods = [args.args[0] for args in call.call_args_list]
            self.assertEqual(methods.count("thread/list"), 2)
            self.assertEqual(methods.count("account/rateLimits/read"), 3)

    def test_quota_notice_is_a_hint_and_is_throttled(self):
        with patch("service.time.monotonic", side_effect=[5, 6, 16]):
            self.s.quota_changed()
            self.assertTrue(self.s.wake.is_set())
            self.s.wake.clear()
            self.s.quota_changed()
            self.assertFalse(self.s.wake.is_set())
            self.s.quota_changed()
            self.assertTrue(self.s.wake.is_set())
        self.r.q = test_core.limits(100)
        self.s.tick(100)
        self.assertFalse(self.r.writes)

    def test_reconnect_after_worker_fault(self):
        def worker():
            if not self.s.r:
                self.assertIn("后台异常", self.s.snapshot()["status"])
                self.s.quit_event.set()
                return
            raise RuntimeError

        with patch.object(self.s, "run", side_effect=worker) as run:
            with patch.object(self.s.quit_event, "wait") as delay:
                self.s.supervise()
            self.assertEqual(run.call_count, 2)
            delay.assert_called_once_with(15)

    def test_stale_health_never_displays_connected(self):
        self.s.tick(100)
        self.s.last_check = 100
        with patch("service.time.time", return_value=500):
            self.assertFalse(self.s.snapshot()["diagnostic"])
            self.assertIn("延迟", self.s.snapshot()["status"])
