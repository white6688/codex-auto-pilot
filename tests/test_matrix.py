"""Accelerated fault matrix independent of service internals. No Codex process is started."""

import unittest
from itertools import product
from unittest.mock import patch

from tests import test_core


class GuardMatrix(unittest.TestCase):
    def test_single_delivery(self):
        # Model read-side races at the boundary between state change and queue submission.
        fixture = test_core.Tests("test_timing")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        s = fixture.s
        original = fixture.job()
        db = fixture.db
        for (
            state,
            account_match,
            quota_open,
            pending,
            enabled,
            has_writer,
            fail_while_activating,
        ) in product(
            [
                "usageLimited",
                "blocked",
                "paused",
                "complete",
                "budgetLimited",
                "active",
            ],
            *[range(2)] * 6,
        ):
            with self.subTest(
                state=state,
                account=account_match,
                quota=quota_open,
                pending=pending,
                enabled=enabled,
                writer=has_writer,
                timeout=fail_while_activating,
            ):
                s.settings.update(launch=False, enabled=enabled)
                s.r.activations.clear()
                s.r.writes.clear()
                s.r.queued = [{}] if pending else []
                fixture.goal_fixture(status=state)

                def interrupt():
                    if fail_while_activating:
                        raise TimeoutError

                s.r.hook = interrupt
                q = {
                    "accountId": "abc" if account_match else "other",
                    "ordinaryUsageAllowed": bool(quota_open),
                    "rateLimits": {"limitId": "codex", "primary": {"usedPercent": 0}},
                }
                with db:
                    db.execute("DELETE FROM jobs")
                    db.execute(
                        "INSERT INTO jobs VALUES("
                        + ",".join("?" * len(original))
                        + ")",
                        tuple(original),
                    )
                with patch("service.writer_present", return_value=has_writer):
                    for now in (100, 120, 360000):
                        s.attempt(fixture.job(), q, now)
                permitted = (
                    state == "usageLimited"
                    and enabled
                    and account_match
                    and quota_open
                    and not pending
                    and has_writer
                )
                self.assertEqual(len(s.r.activations), int(permitted))
                # The hook drops the reply AFTER applying the change. A later
                # read may confirm it, but a second activation must never occur.
                self.assertEqual(len(s.r.writes), int(permitted))
