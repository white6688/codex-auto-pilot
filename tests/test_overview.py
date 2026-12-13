"""Display calculations run without opening a window or contacting Codex."""

import unittest

from service import quota_windows
from ui import window_label


class OverviewTests(unittest.TestCase):
    def test_duration_uses_official_minutes(self):
        for minutes, display in [
            (None, "当前周期"),
            (30, "30 分钟"),
            (90, "90 分钟"),
            (300, "5 小时"),
            (10080, "7 天"),
        ]:
            self.assertEqual(window_label(minutes), display)

    def test_multiple_pools(self):
        five = dict(windowDurationMins=300, usedPercent=0)
        week = dict(windowDurationMins=10080, usedPercent=80)
        pools = {
            "codex": dict(primary=five, secondary=week),
            "other": dict(primary=week, secondary=None),
        }
        self.assertEqual(
            quota_windows(dict(rateLimitsByLimitId=pools)),
            (
                ("codex", 300, 0, "—"),
                ("codex", 10080, 80, "—"),
                ("other", 10080, 80, "—"),
            ),
        )

    def test_single_window(self):
        self.assertEqual(
            quota_windows(dict(rateLimits=dict(primary=dict(usedPercent=45.5)))),
            (("codex", None, 45.5, "—"),),
        )
