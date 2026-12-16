"""One scheduler owns recovery and the app-server connection."""

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import winreg
from contextlib import closing
from pathlib import Path

import psutil

import goals
from core import (
    MESSAGE,
    SENT,
    STATES,
    WAIT,
    Ledger,
    allowed,
    digest,
    evidence,
    failed,
    goal_key,
    identity,
    latest,
    observe_windows,
    quota,
)
from owner import writer_present
from rpc import RPC

DEFAULT = dict(
    enabled=True,
    autostart=False,
    message=MESSAGE,
    interval=30,
    include="",
    exclude="",
    dark=False,
    launch=True,
    goals=True,
    concurrency=1,
)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def startup(enable=None):
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        RUN_KEY,
        0,
        winreg.KEY_READ | (winreg.KEY_SET_VALUE if enable is not None else 0),
    ) as k:
        if enable:
            cmd = (
                [sys.executable]
                + (
                    []
                    if getattr(sys, "frozen", False)
                    else [str(Path(__file__).with_name("main.py"))]
                )
                + ["--hidden"]
            )
            winreg.SetValueEx(
                k,
                "CodexAutoPilot",
                0,
                winreg.REG_SZ,
                (
                    f'"{sys.executable}" --hidden'
                    if getattr(sys, "frozen", False)
                    else subprocess.list2cmdline(cmd)
                ),
            )
        elif enable is False:
            try:
                winreg.DeleteValue(k, "CodexAutoPilot")
            except FileNotFoundError:
                pass
        try:
            return bool(winreg.QueryValueEx(k, "CodexAutoPilot")[0])
        except FileNotFoundError:
            return False


def desktop():
    shell = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    base = (
        subprocess.check_output(
            [
                str(shell),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "(Get-AppxPackage OpenAI.Codex).InstallLocation",
            ],
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        .decode("mbcs")
        .strip()
    )
    if not base or not Path(base).is_absolute():
        raise FileNotFoundError
    exe = Path(base) / "app/resources/codex.exe"
    if not exe.is_file():
        raise FileNotFoundError
    return str(exe)


def conflict():
    return any(
        (p.info["name"] or "").casefold()
        in {
            "codex-auto-retry.exe",
            "codex-auto-resume.exe",
            "codex-auto-resume-windows.exe",
            "unsnooze.exe",
        }
        for p in psutil.process_iter(["name"])
    )


def fmt(ts):
    return time.strftime("%m-%d %H:%M:%S", time.localtime(ts)) if ts else "—"


def quota_windows(q):
    pools = q.get("rateLimitsByLimitId") or {"codex": q["rateLimits"]}
    return tuple(
        (name, w.get("windowDurationMins"), w["usedPercent"], fmt(w.get("resetsAt")))
        for name, pool in pools.items()
        for w in (pool.get("primary"), pool.get("secondary"))
        if w
    )


class Service:
    def __init__(self, root, smoke=False):
        self.root = root
        self.home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.file = root / "settings.json"
        config = json.loads(self.file.read_text("utf8")) if self.file.exists() else {}
        self.settings = DEFAULT | config.get("settings", {})
        if not smoke:
            self.settings["autostart"] = startup()
        self.prefs = config.get("prefs", {})
        self.view = dict(
            status="准备连接 Codex",
            plan="等待读取官方额度",
            windows=(),
            sessions=[],
            logs=[],
            stats=("—",) * 5,
            version="",
        )
        self.quit_event = threading.Event()
        self.wake = threading.Event()
        self.lock = threading.RLock()
        self.r = None
        self.catalog = {}
        self.goals_seen = {}
        self.version = ""
        self.worker = threading.Thread(target=self.supervise, daemon=True)
        self.last_check = 0
        self.connection_failures = 0
        self.last_error = ""
        self.last_notice = 0
        self.catalog_at = 0
        if not smoke:
            self.worker.start()

    def snapshot(self):
        with self.lock:
            view = dict(self.view, settings=self.settings.copy())
            if (
                self.last_check
                and not self.last_error
                and time.time() - self.last_check > self.settings["interval"] + 90
            ):
                view["status"] = "监控检查延迟 · 上次成功 " + fmt(self.last_check)
                view["diagnostic"] = ""
            return view

    def configure(self, **changes):
        with self.lock:
            if "autostart" in changes:
                startup(changes["autostart"])
            new = self.settings | changes
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    dict(settings=new, prefs=self.prefs), ensure_ascii=False, indent=2
                ),
                "utf8",
            )
            tmp.replace(self.file)
            self.settings = new
            self.refresh()

    def session(self, id, enabled, priority):
        with self.lock:
            self.prefs[id] = [enabled, priority]
            self.configure()

    def refresh(self):
        self.catalog_at = 0
        self.wake.set()

    def clear_logs(self):
        # Clearing the visible history should not wait behind a network request.
        with self.lock:
            path = self.store.path.resolve().as_uri() + "?mode=rw"
            with closing(sqlite3.connect(path, uri=True, timeout=1)) as db, db:
                db.execute("DELETE FROM audit")
            self.view.update(logs=[], activity=[])

    def connection_error(self, exc):
        self.connection_failures += 1
        method = exc.args[0] if isinstance(exc, RuntimeError) and exc.args else None
        quota_error = method == "account/rateLimits/read"
        now = time.time()
        msg = (
            "暂时读不到官方额度，已暂停提交"
            if quota_error
            else "连接或核验失败，正在重试"
        )
        reason = msg + " · " + (str(exc.args)[:80] if method else type(exc).__name__)
        self.view.update(
            status=msg,
            plan="暂不可用",
            windows=(),
            diagnostic="上次检查成功  " + fmt(self.last_check),
        )
        if reason != self.last_error:
            with self.store.db:
                self.store.log(now, "", "WAITING_CLIENT", reason)
            self.last_error = reason
        # A failed usage read does not imply that the local server is dead.
        if self.r and (not quota_error or self.connection_failures % 3 == 0):
            self.r.close()
            self.r = None

    def checked(self):
        self.last_check = time.time()
        with self.store.db:
            self.store.db.execute(
                "INSERT OR REPLACE INTO heartbeat VALUES(1,?)", (self.last_check,)
            )
            if self.last_error:
                self.store.log(
                    self.last_check, "", "CONNECTED", "已重新连接并读取官方额度"
                )
        self.last_error = ""
        self.connection_failures = 0

    def quota_changed(self):
        now = time.monotonic()
        if not self.last_notice or now - self.last_notice >= 10:
            self.last_notice = now
            self.wake.set()

    def stop(self):
        self.quit_event.set()
        self.refresh()
        if self.worker.is_alive():
            self.worker.join(timeout=4)

    def enabled(self, j):
        return (
            not self.quit_event.is_set()
            and self.prefs.get(j["tid"], [True])[0]
            and allowed(j["cwd"], self.settings)
        )

    def supervise(self):
        while not self.quit_event.is_set():
            try:
                self.run()
            except Exception as exc:
                self.view.update(
                    status="后台异常，稍后重连 · " + type(exc).__name__,
                    windows=(),
                    diagnostic="",
                )
                self.r = None
                self.quit_event.wait(15)

    def run(self):
        self.store = Ledger(self.root / "history.sqlite")
        db = self.store.db
        initial = not db.execute("SELECT 1 FROM cursors LIMIT 1").fetchone()
        try:
            while not self.quit_event.is_set():
                self.wake.clear()
                try:
                    now = time.time()
                    for path in (self.home / "sessions").glob("*/*/*/rollout-*.jsonl"):
                        if self.quit_event.is_set():
                            return
                        try:
                            self.store.scan(path, initial, now)
                        except (
                            ValueError,
                            KeyError,
                            TypeError,
                            AttributeError,
                            OSError,
                        ) as err:
                            with db:
                                self.store.log(
                                    now,
                                    "",
                                    "BLOCKED",
                                    "跳过不可解析日志 " + type(err).__name__,
                                )
                    initial = False
                    if not self.r:
                        exe = desktop()
                        self.version = (
                            subprocess.check_output(
                                [exe, "--version"],
                                creationflags=subprocess.CREATE_NO_WINDOW,
                                timeout=12,
                            )
                            .decode("utf8")
                            .strip()
                        )
                        self.r = RPC(
                            exe=exe, cwd=str(self.root), on_quota=self.quota_changed
                        )
                        self.catalog_at = 0
                    self.tick(time.time())
                    self.checked()
                except Exception as e:
                    self.connection_error(e)
                self.publish()
                interval = self.settings["interval"]
                if self.connection_failures:
                    interval = (10, 30, 60, 120)[min(self.connection_failures - 1, 3)]
                due = db.execute(
                    "SELECT MIN(due) FROM jobs WHERE state IN ('WAITING_QUOTA','WAITING_RETRY','WAITING_CLIENT','RESUMING','RESUME_UNCERTAIN','QUEUED','RUNNING') AND due>?",
                    (time.time(),),
                ).fetchone()[0]
                if due and not self.connection_failures:
                    interval = min(interval, max(5, due - time.time()))
                # Check wall time in short slices even if a long sleep suspended this process.
                deadline = time.time() + interval
                while not self.quit_event.is_set() and time.time() < deadline:
                    if self.wake.wait(min(10, max(0, deadline - time.time()))):
                        break
        finally:
            try:
                if self.r:
                    self.r.close()
            finally:
                db.close()

    def read_catalog(self, now):
        catalog = {}
        cursor = None
        while True:
            page = self.r.call(
                "thread/list", sortKey="updated_at", limit=100, cursor=cursor
            )
            for x in page["data"]:
                if (
                    x.get("originator") == "Codex Desktop"
                    and x["source"] == "vscode"
                    and x["modelProvider"] == "openai"
                ):
                    catalog[x["id"]] = dict(
                        name=x.get("name") or x["id"][:12], cwd=x["cwd"]
                    )
            cursor = page.get("nextCursor")
            if not cursor or self.quit_event.is_set():
                break
        self.catalog = catalog
        self.catalog_at = now
        for tid in self.goals_seen.keys() - catalog.keys():
            del self.goals_seen[tid]

    def tick(self, now):
        db = self.store.db
        jobs = list(
            db.execute(
                "SELECT * FROM jobs WHERE state NOT IN ('CANCELLED','BLOCKED','COMPLETED') ORDER BY created DESC"
            )
        )
        if jobs or not self.catalog_at or not 0 <= now - self.catalog_at < 90:
            self.read_catalog(now)
        q = self.r.call("account/rateLimits/read")
        plan = str(q["rateLimits"].get("planType") or "—")
        windows = quota_windows(q)
        text = " · ".join(
            [plan]
            + [
                f"{name}  {mins or '?'} 分钟  已用 {used}%  重置 {reset}"
                for name, mins, used, reset in windows
            ]
        )
        clash = conflict()
        self.view.update(
            status="检测到其他恢复程序，已暂停提交"
            if clash
            else ("监控中" if self.settings["enabled"] else "全局暂停")
            + " · "
            + fmt(now),
            plan=plan,
            windows=windows,
        )
        with db:
            prev = db.execute(
                "SELECT summary FROM samples ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            if not prev or prev[0] != text:
                db.execute("INSERT INTO samples VALUES(?,?)", (now, text))
        self.view["diagnostic"] = "   ·   ".join(
            (
                "✓ 服务已连接",
                "✓ 已读取账号" if q.get("accountId") else "等待账号数据",
                "✓ 官方允许使用"
                if q.get("ordinaryUsageAllowed") is True
                else (
                    "官方暂未放行"
                    if q.get("ordinaryUsageAllowed") is False
                    else "等待使用许可数据"
                ),
            )
        )
        busy = set()
        active = 0
        for j in jobs:
            if j["state"] not in SENT + ("RUNNING",):
                continue
            if j["due"] <= now:
                try:
                    self.verify(j, now, q, clash)
                except (RuntimeError, OSError):
                    reason = "读取回合暂时失败，稍后核验，不重发"
                    if (
                        j["state"] in ("RESUMING", "RUNNING")
                        and now - j["changed"] >= 90
                    ):
                        self.store.change(j, "RESUME_UNCERTAIN", reason, now, 30)
                    else:
                        self.store.defer(j, now, 30, reason)
                j = self.store.job(j["turn"])
                if j["state"] not in SENT + ("RUNNING",):
                    continue
            stalled = (
                j["state"] in ("RESUME_UNCERTAIN", "QUEUED")
                and now - (j["sent_at"] or j["changed"]) >= 120
            )
            if not stalled or j["state"] == "QUEUED":
                busy.add(Path(j["cwd"]))
            if not stalled:
                active += 1
        for j in sorted(jobs, key=lambda x: -self.prefs.get(x["tid"], [True, 50])[1]):
            if self.quit_event.is_set():
                return
            if j["state"] not in WAIT + ("PAUSED",):
                continue
            if not self.enabled(j):
                if j["state"] != "PAUSED":
                    self.store.change(j, "PAUSED", "用户配置暂停", now)
                continue
            if q.get("accountId") and digest(q["accountId"]) == j["account"]:
                j = self.observe(j, q)
                if j["state"] == "WAITING_QUOTA" and now < j["due"]:
                    ok, due, reason = quota(q, j["pool"], now, j["observed"])
                    if not ok:
                        if reason != j["reason"] or due < j["due"]:
                            self.store.defer(j, now, min(j["due"], due) - now, reason)
                        continue
            if clash or (j["due"] > now and j["state"] != "WAITING_QUOTA"):
                continue
            cwd = Path(j["cwd"])
            if active >= self.settings["concurrency"] or any(
                cwd.is_relative_to(b) or b.is_relative_to(cwd) for b in busy
            ):
                continue
            try:
                if self.attempt(j, q, now):
                    busy.add(cwd)
                    active += 1
            except OSError:
                self.store.change(
                    j, "WAITING_CLIENT", "无法验证桌面写入进程或打开会话", now, 90
                )
            except RuntimeError as exc:
                self.store.change(
                    j, "WAITING_CLIENT", "接口不可用 " + str(exc.args[0]), now, 90
                )

    def observe(self, j, q):
        saved = observe_windows(q, j["pool"], j["observed"])
        if saved != j["observed"]:
            with self.store.db:
                self.store.db.execute(
                    "UPDATE jobs SET observed=? WHERE turn=? AND state=? AND changed=?",
                    (saved, j["turn"], j["state"], j["changed"]),
                )
            # Keep the caller's claim so a stale attempt cannot take over a newer job.
            return dict(j, observed=saved)
        return j

    def read_goal(self, tid):
        goal = self.r.call("thread/goal/get", threadId=tid)["goal"]
        if goal:
            state = {
                "usageLimited": "等待额度",
                "active": "进行中",
                "paused": "已暂停",
                "blocked": "受阻",
                "budgetLimited": "预算用尽",
                "complete": "完成",
            }.get(goal["status"], "状态未知")
            self.goals_seen[tid] = (
                f"Goal {state} · 已用 {goal.get('tokensUsed', '—')} / {goal.get('tokenBudget') or '未指定'} Token · 已用时 {goal.get('timeUsedSeconds', 0)} 秒"
            )
        else:
            self.goals_seen.pop(tid, None)
        return goal

    def writer(self, tid):
        return writer_present(self.home / "thread-writer-locks" / (tid + ".lock"))

    def open_session(self, j, now, queued=False, **fields):
        # Persist before the deep link. Opening a thread never enqueues new input.
        attempts = j["opens"]
        delays = (0, 30, 90, 180)
        launch = (
            self.settings["launch"]
            and attempts < len(delays)
            and now >= j["opened"] + delays[attempts]
        )
        reason = "消息仍在队列，" if queued else ""
        if launch:
            fields.update(opened=now, opens=attempts + 1)
            reason += f"尝试打开原会话（{attempts + 1}/4）"
        else:
            reason += "等待原会话加载" if attempts < 4 else "请手动打开原会话，仍在检查"
        if queued:
            state = "QUEUED"
            if not launch and state == j["state"] and not fields:
                self.store.defer(j, now, 30, reason)
                return
        else:
            state = "WAITING_CLIENT"
        delay = 10 if launch else (30 if attempts < 4 else 120)
        if not launch and self.settings["launch"] and attempts < len(delays):
            delay = min(delay, max(5, j["opened"] + delays[attempts] - now))
        if self.store.change(j, state, reason, now, delay, **fields) and launch:
            if self.enabled(j) and self.settings["launch"] and not conflict():
                try:
                    os.startfile("codex://threads/" + j["tid"])
                except OSError:
                    self.store.defer(
                        self.store.job(j["turn"]),
                        now,
                        delay,
                        "打开原会话失败，等待重新检查",
                    )

    def verify(self, j, now, q=None, clash=False):
        tid = j["tid"]
        turns = latest(self.r, tid, 5, True, until=j["turn"])
        found = evidence(turns, j)
        if found and j["native"]:
            current = self.read_goal(tid)
            if not goals.confirmed(j, turns, current):
                found = None
        if found:
            state = {"completed": "COMPLETED", "inProgress": "RUNNING"}.get(
                found, "BLOCKED"
            )
            if j["state"] != state:
                self.store.change(
                    j,
                    state,
                    (
                        "已核对原 Goal、预算、用量增长及执行结果 "
                        if j["native"]
                        else "已核对消息 ID 和执行结果，回合状态 "
                    )
                    + found,
                    now,
                    15,
                    verified=1,
                )
            else:
                self.store.defer(j, now, 15, j["reason"])
            return

        page = self.r.call("thread/queue/list", threadId=tid)
        pending = list(page["data"])
        for _ in range(9):
            if not page.get("nextCursor"):
                break
            page = self.r.call(
                "thread/queue/list", threadId=tid, cursor=page["nextCursor"]
            )
            pending.extend(page["data"])
        own = next(
            (
                x
                for x in pending
                if x.get("clientUserMessageId") == j["msg"]
                and x.get("id")
                and (not j["queue_id"] or x["id"] == j["queue_id"])
            ),
            None,
        )
        if own:
            fields = {} if j["queue_id"] else {"queue_id": own["id"]}
            # Only wake an unchanged, unloaded thread containing our sole queued message.
            if (
                q
                and not clash
                and len(pending) == 1
                and not page.get("nextCursor")
                and len(own.get("input", [])) == 1
                and own["input"][0].get("type") == "text"
                and digest(own["input"][0].get("text", "")) == j["input_hash"]
                and turns
                and failed(turns[0], j)
                and tid in self.catalog
                and self.enabled(j)
                and self.settings["launch"]
                and q.get("accountId")
                and digest(q["accountId"]) == j["account"]
                and quota(q, j["pool"], now, j["observed"])[0]
                and Path(j["cwd"]).is_dir()
                and not self.writer(tid)
            ):
                thread = self.r.call("thread/read", threadId=tid)["thread"]
                goal = self.read_goal(tid)
                if (
                    thread["id"] == tid
                    and identity(thread) == j["fingerprint"]
                    and thread.get("status", {}).get("type") != "active"
                    and thread.get("canAcceptDirectInput") is not False
                    and goal_key(goal) == j["goal"]
                    and (
                        not goal
                        or (self.settings["goals"] and goals.unchanged_active(j, goal))
                    )
                ):
                    return self.open_session(j, now, queued=True, **fields)
            reason = "消息仍在队列，等待原会话执行"
            if fields or j["state"] != "QUEUED":
                self.store.change(j, "QUEUED", reason, now, 15, **fields)
            else:
                self.store.defer(j, now, 15, reason)
        elif j["state"] == "QUEUED":
            self.store.change(
                j, "RESUME_UNCERTAIN", "消息已离开队列，等待执行证据", now, 10
            )
        elif j["state"] == "RESUMING" and now - j["changed"] >= 90:
            self.store.change(
                j, "RESUME_UNCERTAIN", "未找到匹配执行证据，禁止重发", now, 60
            )
        elif j["state"] == "RESUME_UNCERTAIN":
            self.store.defer(j, now, 120, "队列未见该消息，继续核验执行结果，不重发")
        elif j["state"] == "RUNNING":
            self.store.change(
                j, "RESUME_UNCERTAIN", "已验证执行，等待最终状态", now, 60
            )
        else:
            self.store.defer(j, now, 10, "已提交，等待匹配执行证据")

    def attempt(self, j, q, now):
        if j["state"] not in WAIT + ("PAUSED",) or not self.enabled(j):
            return
        tid = j["tid"]

        def wait(state, reason, delay=0, **kw):
            self.store.change(j, state, reason, now, delay, **kw)

        if not q.get("accountId"):
            return wait("WAITING_CLIENT", "等待账户身份数据", 30)
        if digest(q["accountId"]) != j["account"]:
            return wait("BLOCKED", "登录账号已变化")
        j = self.observe(j, q)
        if tid not in self.catalog or not Path(j["cwd"]).is_dir():
            return wait("WAITING_CLIENT", "会话未列出或目录暂不可用，等待复查", 60)

        def inspect():
            s = self.r.call("thread/read", threadId=tid)["thread"]
            g = self.read_goal(tid)
            queued = self.r.call("thread/queue/list", threadId=tid)["data"]
            a = latest(self.r, tid)
            return s, g, queued, a

        def check(s, g, queued, a):
            if not a:
                return wait("WAITING_CLIENT", "等待原回合数据", 30)
            if not failed(a[0], j):
                return wait("CANCELLED", "原失败回合已变化，尊重后续操作")
            if queued:
                return wait("CANCELLED", "已有排队消息，交由客户端处理")
            if (
                s["id"] != tid
                or Path(s["cwd"]) != Path(j["cwd"])
                or s["modelProvider"] != "openai"
                or s["originator"] != "Codex Desktop"
            ):
                return wait("BLOCKED", "会话归属或目录不匹配")
            if j["fingerprint"] and j["fingerprint"] != identity(s):
                return wait("BLOCKED", "模型或项目已变化")
            if j["activation"]:
                if not goals.unchanged_active(j, g):
                    if j["activation"] == "intent" and goal_key(g) == j["goal"]:
                        return wait(
                            "WAITING_CLIENT", "等待确认 Goal 激活结果，不重复激活", 60
                        )
                    return wait("BLOCKED", "原 Goal 已变化，停止唤醒")
                if j["activation"] == "ready" and goal_key(g) != j["goal"]:
                    return wait("BLOCKED", "已激活的 Goal 后续发生变化")
            elif j["fingerprint"] and j["goal"] != goal_key(g):
                return wait("BLOCKED", "Goal 状态已变化")
            if g and not self.settings["goals"]:
                return wait(
                    "PAUSED",
                    "Goal 自动恢复已关闭",
                    fingerprint=identity(s),
                    goal=goal_key(g),
                )
            if g and not j["activation"] and not goals.eligible(g, j, a[0]):
                return wait("BLOCKED", "保护原生 Goal 状态 " + g["status"])
            if s.get("status", {}).get("type") == "active":
                return wait("CANCELLED", "原会话已开始执行")
            if s.get("canAcceptDirectInput") is False:
                return wait(
                    "WAITING_CLIENT",
                    "客户端暂不接受输入",
                    30,
                    fingerprint=identity(s),
                    goal=goal_key(g),
                )
            return True

        s, g, queued, a = inspect()
        if not check(s, g, queued, a):
            return
        fingerprint = identity(s)
        key = goal_key(g)

        def available(snapshot):
            if snapshot.get("accountId") != q["accountId"]:
                return wait("WAITING_CLIENT", "提交前重新核对账号", 30)
            ok, due, reason = quota(snapshot, j["pool"], now, j["observed"])
            if not ok:
                return wait(
                    "WAITING_QUOTA",
                    reason,
                    due - now,
                    fingerprint=fingerprint,
                    goal=key,
                )
            return True

        if not available(q):
            return
        if not self.writer(tid):
            return self.open_session(j, now, fingerprint=fingerprint, goal=key)

        def recheck():
            nonlocal j
            fresh = self.r.call("account/rateLimits/read")
            if fresh.get("accountId") == q["accountId"]:
                j = self.observe(j, fresh)
            if not available(fresh) or not self.writer(tid) or conflict():
                return False
            s2, g2, queued, turns = inspect()
            if not check(s2, g2, queued, turns):
                return False
            if identity(s2) != fingerprint or g2 != g:
                return wait("CANCELLED", "提交前会话状态改变")
            return self.enabled(j) and (not g or self.settings["goals"])

        if not recheck():
            return
        if g and not j["activation"]:
            # This claim can only activate a Goal. No queue call is legal until a
            # second, durable RESUMING claim has been made below.
            if not self.store.change(
                j,
                "WAITING_CLIENT",
                "已记录 Goal 激活意图，尚未提交消息",
                now,
                15,
                activation="intent",
                native=goals.signature(g),
                prior_tokens=g["tokensUsed"],
                prior_seconds=g.get("timeUsedSeconds"),
                fingerprint=fingerprint,
                goal=key,
            ):
                return
            j = self.store.job(j["turn"])
            if not self.settings["goals"] or not self.enabled(j):
                return wait("PAUSED", "激活前已暂停", activation=None)
            try:
                activated = goals.activate(self.r, tid, g)
            except Exception:
                return wait("WAITING_CLIENT", "Goal 激活回执不明，等待读回原目标", 15)
            if not activated:
                return wait("WAITING_CLIENT", "等待读回 Goal 激活结果", 15)
            g = activated
            key = goal_key(g)

        if g and j["activation"] == "intent":
            if not self.store.change(
                j,
                "WAITING_CLIENT",
                "原 Goal 已激活，尚未提交消息",
                now,
                10,
                activation="ready",
                goal=key,
            ):
                return
            j = self.store.job(j["turn"])
            try:
                if not recheck():
                    return
            except (RuntimeError, OSError):
                return wait("WAITING_CLIENT", "Goal 已激活，等待重新核验客户端", 30)

        message = goals.WAKE if g else self.settings["message"]
        if not self.store.change(
            j,
            "RESUMING",
            "已记录提交意图，仅提交一次",
            now,
            10,
            fingerprint=fingerprint,
            goal=key,
            sent_at=now,
            input_hash=digest(message),
        ):
            return
        j = self.store.job(j["turn"])
        if not self.enabled(j) or (g and not self.settings["goals"]):
            return wait("PAUSED", "提交前用户暂停")
        try:
            result = self.r.call(
                "thread/queue/add",
                threadId=tid,
                clientUserMessageId=j["msg"],
                input=[
                    dict(
                        type="text",
                        text=message,
                        text_elements=[],
                    )
                ],
            )
            item = result["queuedSubmission"]
            if item["clientUserMessageId"] != j["msg"]:
                raise ValueError
        except Exception:
            wait("RESUME_UNCERTAIN", "排队回执不明，仅核验，不重发", 10)
        else:
            wait("RESUMING", "队列已接收，等待实际执行", 10, queue_id=item.get("id"))
        return True

    def publish(self):
        db = self.store.db
        current = {
            j["tid"]: j for j in db.execute("SELECT * FROM jobs ORDER BY created")
        }
        sessions = []
        for tid in dict.fromkeys([*reversed(current), *self.catalog]):
            j = current.get(tid)
            meta = self.catalog.get(tid) or dict(name=tid[:12], cwd=j["cwd"])
            enabled, priority = self.prefs.get(tid, [True, 50])
            stage = ""
            if j and j["state"] in WAIT + SENT:
                details = []
                if j["opens"]:
                    details.append(f"已尝试打开 {j['opens']}/4 次")
                if j["activation"] == "ready":
                    details.append("✓ 已核对 Goal 激活")
                if j["queue_id"]:
                    details.append("✓ 已取得队列 ID")
                stage = " · ".join(details)
            sessions.append(
                dict(
                    id=tid,
                    **meta,
                    state=STATES[j["state"]] if j else "监控",
                    reason="  ·  ".join(
                        filter(
                            None,
                            [
                                j["reason"] if j else "未发现新中断",
                                stage,
                                self.goals_seen.get(tid),
                            ],
                        )
                    ),
                    due=fmt(j["due"])
                    if j and j["state"] in WAIT + SENT + ("RUNNING",)
                    else "—",
                    enabled=enabled,
                    priority=priority,
                )
            )
        with self.lock:
            activity = [
                (fmt(t), tid[:12], STATES.get(s, s), reason)
                for t, tid, s, reason in db.execute(
                    "SELECT * FROM audit ORDER BY rowid DESC LIMIT 500"
                )
            ]
            self.view.update(
                activity=activity, logs=["  ".join(row) for row in activity]
            )
        total, verified = db.execute(
            "SELECT count(*),sum(verified) FROM jobs"
        ).fetchone()
        waiting = sum(j["state"] in WAIT for j in current.values())
        pending = sum(j["state"] in SENT for j in current.values())
        self.view.update(
            sessions=sessions,
            stats=(len(self.catalog), total, verified or 0, waiting, pending),
            version=self.version,
        )
