import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from core import Ledger, classify, digest, evidence, quota
from service import Service


def limits(u=5):
    return dict(
        accountId="abc",
        ordinaryUsageAllowed=True,
        rateLimits=dict(limitId="codex", primary=dict(usedPercent=u, resetsAt=120)),
    )


class Fake:
    def __init__(self, case):
        self.case = case
        self.writes = []
        self.goal = None
        self.activations = []
        self.hook = lambda: None
        self.queued = []
        self.status = "failed"
        self.q = limits()

    def call(self, m, **params):
        if m == "thread/list":
            return dict(
                data=[
                    dict(
                        id=self.case.tid,
                        cwd=str(self.case.root),
                        originator="Codex Desktop",
                        source="vscode",
                        modelProvider="openai",
                    )
                ]
            )
        if m == "account/rateLimits/read":
            return self.q
        assert params["threadId"] == self.case.tid
        if m == "thread/read":
            return dict(
                thread=dict(
                    id=self.case.tid,
                    cwd=str(self.case.root),
                    modelProvider="openai",
                    originator="Codex Desktop",
                )
            )
        if m == "thread/goal/get":
            return dict(goal=self.goal.copy() if self.goal else None)
        if m == "thread/goal/set":
            self.activations.append(params)
            self.goal.update(status="active")
            self.hook()
            return dict(goal=self.goal.copy())
        if m == "thread/queue/list":
            return dict(data=self.queued)
        if m == "thread/turns/list":
            return dict(
                data=[
                    dict(
                        id=self.case.turn,
                        status=self.status,
                        completedAt=99,
                        error=dict(codexErrorInfo="usageLimitExceeded"),
                        items=[],
                    )
                ]
            )
        assert m == "thread/queue/add"
        self.writes.append(params)
        return dict(queuedSubmission=dict(params, id="queue-1"))


class Tests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.tid = str(uuid.uuid4())
        self.turn = str(uuid.uuid4())
        self.s = Service(self.root, True)
        self.s.store = Ledger(self.root / "test.db")
        self.db = self.s.store.db
        self.addCleanup(self.db.close)
        self.s.home = self.root
        self.s.catalog = {self.tid: dict(name="test", cwd=str(self.root))}
        folder = self.root / "thread-writer-locks"
        folder.mkdir()
        self.owner = folder / (self.tid + ".lock")
        self.owner.touch()
        self.s.r = Fake(self)
        header = dict(
            type="session_meta",
            payload=dict(
                id=self.tid,
                cwd=str(self.root),
                creator_account_id="abc",
                originator="Codex Desktop",
                model_provider="openai",
                source="vscode",
            ),
        )
        self.file = self.root / ("rollout-" + self.tid + ".jsonl")
        self.file.write_text(json.dumps(header) + "\n")
        self.s.store.scan(self.file, True, 0)
        self.line = json.dumps(
            dict(
                type="event_msg",
                payload=dict(
                    type="task_complete",
                    turn_id=self.turn,
                    error=dict(codex_error_info="usage_limit_exceeded"),
                ),
            )
        )
        with self.file.open("a") as f:
            f.write(self.line)
        self.s.store.scan(self.file, False, 1)
        self.assertIsNone(self.job())
        with self.file.open("a") as f:
            f.write("\n")
        self.s.store.scan(self.file, False, 2)
        lock_patch = patch("service.writer_present", side_effect=lambda f: f.exists())
        lock_patch.start()
        self.addCleanup(lock_patch.stop)
        p = patch("service.conflict", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def job(self):
        return self.db.execute("select * from jobs").fetchone()

    def attempt(self, q=None):
        self.s.attempt(self.job(), q or limits(), 100)
        return self.job()["state"]

    def test_duplicate_and_competing_claims(self):
        with self.file.open("a") as f:
            f.write(self.line + "\n")
        self.s.store.scan(self.file, False, 3)
        self.assertEqual(self.db.execute("select count(*) from jobs").fetchone()[0], 1)
        j = self.job()
        self.assertEqual(self.attempt(), "RESUMING")
        self.s.attempt(j, limits(), 100)
        self.assertEqual(len(self.s.r.writes), 1)
        other = Ledger(self.root / "test.db")
        other.db.close()
        self.assertEqual(self.attempt(), "RESUME_UNCERTAIN")
        self.assertEqual(len(self.s.r.writes), 1)

    def test_timing(self):
        self.assertEqual(self.attempt(limits(100)), "WAITING_QUOTA")
        self.assertEqual(self.job()["due"], 122)
        self.assertEqual(self.attempt(), "RESUMING")

    def test_changed_before_submit(self):
        self.s.r.q = limits(100)
        self.assertEqual(self.attempt(), "WAITING_QUOTA")

    def test_user(self):
        self.s.r.status = "interrupted"
        self.assertEqual(self.attempt(), "CANCELLED")

    def test_complete(self):
        self.s.r.status = "completed"
        self.assertEqual(self.attempt(), "CANCELLED")

    def test_queue(self):
        self.s.r.queued = [1]
        self.assertEqual(self.attempt(), "CANCELLED")

    def test_goal(self):
        self.s.r.goal = dict(status="paused")
        self.assertEqual(self.attempt(), "BLOCKED")

    def test_no_goal_replacement(self):
        self.s.r.goal = dict(status="usageLimited")
        self.assertEqual(self.attempt(), "BLOCKED")

    def goal_fixture(self, **changes):
        self.s.r.goal = (
            dict(
                threadId=self.tid,
                status="usageLimited",
                objective="test only",
                createdAt=1,
                updatedAt=99,
                tokenBudget=256,
                tokensUsed=35,
                timeUsedSeconds=1,
            )
            | changes
        )

    def test_goal_active_and_queue_exactly_once(self):
        self.goal_fixture()
        claim = self.job()
        self.assertEqual(self.attempt(), "RESUMING")
        self.s.attempt(claim, limits(), 200)
        self.assertEqual(
            self.s.r.activations,
            [dict(threadId=self.tid, status="active", origin="automatic")],
        )
        self.assertEqual(len(self.s.r.writes), 1)
        self.assertNotEqual(
            self.s.r.writes[0]["input"][0]["text"], self.s.settings["message"]
        )
        self.s.verify(self.job(), 201)
        self.assertEqual(self.job()["verified"], 0)
        self.assertEqual(self.job()["state"], "RESUME_UNCERTAIN")

    def test_goal_activation_response_lost(self):
        self.goal_fixture()

        def timeout():
            raise TimeoutError

        self.s.r.hook = timeout
        self.assertEqual(self.attempt(), "WAITING_CLIENT")
        self.assertEqual(self.job()["activation"], "intent")
        self.assertFalse(self.s.r.writes)
        self.assertEqual(self.attempt(), "RESUMING")
        self.attempt()
        self.assertEqual(len(self.s.r.activations), 1)
        self.assertEqual(len(self.s.r.writes), 1)

    def test_goal_manual_pause_during_activation(self):
        self.goal_fixture()
        self.s.r.hook = lambda: self.s.r.goal.update(status="paused")
        self.assertEqual(self.attempt(), "WAITING_CLIENT")
        self.assertEqual(self.attempt(), "BLOCKED")
        self.assertFalse(self.s.r.writes)

    def test_goal_config_off(self):
        self.s.settings["goals"] = False
        self.goal_fixture()
        self.assertEqual(self.attempt(), "PAUSED")
        self.assertFalse(self.s.r.activations)

    def test_goal_changed_while_waiting(self):
        self.goal_fixture()
        self.assertEqual(self.attempt(limits(100)), "WAITING_QUOTA")
        self.s.r.goal.update(objective="replaced")
        self.assertEqual(self.attempt(), "BLOCKED")
        self.assertFalse(self.s.r.activations)

    def test_budget_and_pause_guards(self):
        for changes in [
            dict(status=k)
            for k in ("paused", "complete", "budgetLimited", "blocked", "active")
        ] + [dict(tokensUsed=256), dict(updatedAt=500), dict(threadId="wrong")]:
            with self.subTest(changes=changes):
                self.db.execute("UPDATE jobs SET state='VERIFYING'")
                self.goal_fixture(**changes)
                self.assertEqual(self.attempt(), "BLOCKED")
                self.assertFalse(self.s.r.activations)

    def test_goal_manual_queue_during_activation(self):
        self.goal_fixture()
        self.s.r.hook = lambda: self.s.r.queued.append(1)
        self.assertEqual(self.attempt(), "CANCELLED")
        self.assertFalse(self.s.r.writes)

    def test_account(self):
        self.assertEqual(self.attempt(limits() | dict(accountId="other")), "BLOCKED")

    def test_stop(self):
        self.s.stop()
        self.attempt()
        self.assertFalse(self.s.r.writes)

    def test_no_repeated_open_during_cooldown(self):
        self.owner.unlink()
        with patch("os.startfile") as launch:
            self.assertEqual(self.attempt(), "WAITING_CLIENT")
            self.attempt()
            launch.assert_called_once_with("codex://threads/" + self.tid)

    def test_disabled(self):
        self.s.session(self.tid, False, 1)
        self.attempt()
        self.assertFalse(self.s.r.writes)

    def test_blacklist(self):
        self.s.configure(exclude=str(self.root))
        self.attempt()
        self.assertFalse(self.s.r.writes)

    def test_pools(self):
        q = limits()
        q["rateLimitsByLimitId"] = {
            "codex": q["rateLimits"],
            "other": limits(100)["rateLimits"],
        }
        self.assertFalse(quota(q, None, 10)[0])
        self.assertFalse(quota(q, "other", 10)[0])
        self.assertTrue(quota(q, "codex", 10)[0])
        q["rateLimits"]["secondary"] = dict(usedPercent=100, resetsAt=500000)
        self.assertFalse(quota(q, "codex", 800000)[0])

    def test_not_authorized(self):
        for v in [
            "unauthorized",
            "sandbox_error",
            "other",
            "session_budget_exceeded",
            {"httpConnectionFailed": {"httpStatusCode": 403}},
        ]:
            self.assertIsNone(classify(v))
        self.assertEqual(
            classify("response_stream_disconnected"), "responseStreamDisconnected"
        )

    def test_not_same_turn(self):
        self.assertIsNone(
            evidence(
                [
                    dict(id="a", items=[dict(type="agentMessage", text="done")]),
                    dict(
                        id="b",
                        items=[dict(type="userMessage", clientId=self.job()["msg"])],
                    ),
                ],
                self.job(),
            )
        )

    def test_stress(self):
        with self.db:
            for i in range(2000):
                self.s.store.add(
                    self.tid,
                    self.turn,
                    digest("abc"),
                    str(self.root),
                    "usageLimitExceeded",
                    None,
                    i,
                )
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 1)
