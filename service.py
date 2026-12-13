"""One scheduler owns the SQLite writer and the app-server connection."""

import json
import os
import subprocess
import sys
import threading
import time
import winreg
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
        self.worker = threading.Thread(target=self.run, daemon=True)
        if not smoke:
            self.worker.start()

    def snapshot(self):
        with self.lock:
            return dict(self.view, settings=self.settings.copy())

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
                        self.r = RPC(exe=exe, cwd=str(self.root))
                    self.tick(time.time())
                except Exception as e:
                    msg = "连接或核验失败，稍后复查 " + type(e).__name__
                    if isinstance(e, RuntimeError):
                        msg += " " + str(e.args)[:80]
                    self.view.update(status=msg, plan="当前数据不可用", windows=())
                    with db:
                        self.store.log(time.time(), "", "WAITING_CLIENT", msg)
                    if self.r:
                        self.r.close()
                        self.r = None
                self.publish()
                interval = self.settings["interval"]
                due = db.execute(
                    "SELECT MIN(due) FROM jobs WHERE state IN ('WAITING_QUOTA','WAITING_RETRY','WAITING_CLIENT','RESUMING') AND due>?",
                    (time.time(),),
                ).fetchone()[0]
                if due:
                    interval = min(interval, max(5, due - time.time()))
                self.wake.wait(interval)
        finally:
            if self.r:
                self.r.close()
            db.close()

    def tick(self, now):
        db = self.store.db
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
        for tid in self.goals_seen.keys() - catalog.keys():
            del self.goals_seen[tid]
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
        jobs = list(
            db.execute(
                "SELECT * FROM jobs WHERE state NOT IN ('CANCELLED','BLOCKED','COMPLETED') ORDER BY created DESC"
            )
        )
        busy = set()
        active = 0
        for j in jobs:
            if j["state"] not in SENT + ("RUNNING",):
                continue
            if j["due"] <= now:
                try:
                    self.verify(j, now)
                except RuntimeError:
                    self.store.change(j, "BLOCKED", "无法读取已提交回合，禁止重发", now)
            if j["state"] != "RESUME_UNCERTAIN" or now - j["changed"] < 120:
                busy.add(Path(j["cwd"]))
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

    def verify(self, j, now):
        turns = latest(self.r, j["tid"], 5, True)
        found = evidence(turns, j)
        if found and j["native"]:
            current = self.read_goal(j["tid"])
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
                    verified=1,
                )
        elif j["state"] == "RESUMING" and now - j["changed"] >= 90:
            self.store.change(
                j, "RESUME_UNCERTAIN", "未找到匹配执行证据，禁止重发", now, 60
            )
        elif j["state"] == "RESUME_UNCERTAIN":
            with self.store.db:
                self.store.db.execute(
                    "UPDATE jobs SET due=? WHERE turn=?", (now + 300, j["turn"])
                )
        elif j["state"] == "RUNNING":
            self.store.change(j, "BLOCKED", "已验证执行，最终状态未知", now)

    def attempt(self, j, q, now):
        if j["state"] not in WAIT + ("PAUSED",) or not self.enabled(j):
            return
        tid = j["tid"]

        def wait(state, reason, delay=0, **kw):
            self.store.change(j, state, reason, now, delay, **kw)

        if not q.get("accountId") or digest(q["accountId"]) != j["account"]:
            return wait("BLOCKED", "账号不可核对或已变化")
        if tid not in self.catalog or not Path(j["cwd"]).is_dir():
            return wait("BLOCKED", "会话已归档或项目不可用")

        def inspect():
            s = self.r.call("thread/read", threadId=tid)["thread"]
            g = self.read_goal(tid)
            queued = self.r.call("thread/queue/list", threadId=tid)["data"]
            a = latest(self.r, tid)
            return s, g, queued, a

        s, g, queued, a = inspect()
        if not a or not failed(a[0], j):
            return wait("CANCELLED", "原失败回合已变化，尊重后续操作")
        if queued:
            return wait("CANCELLED", "已有排队消息，交由客户端处理")
        if (
            s["id"] != tid
            or Path(s["cwd"]) != Path(j["cwd"])
            or s["modelProvider"] != "openai"
            or s["originator"] != "Codex Desktop"
            or s.get("canAcceptDirectInput") is False
        ):
            return wait("BLOCKED", "会话归属或目录不匹配")
        if j["fingerprint"] and (
            j["fingerprint"] != identity(s) or j["goal"] != goal_key(g)
        ):
            return wait("BLOCKED", "模型、项目或 Goal 状态已变化")
        if g and not self.settings["goals"]:
            return wait(
                "PAUSED",
                "Goal 自动恢复已关闭",
                fingerprint=identity(s),
                goal=goal_key(g),
            )
        if g and not goals.eligible(g, j, a[0]):
            return wait("BLOCKED", "保护原生 Goal 状态 " + g["status"])
        ok, due, reason = quota(q, j["pool"], now)
        if not ok:
            return wait(
                "WAITING_QUOTA",
                reason,
                due - now,
                fingerprint=identity(s),
                goal=goal_key(g),
            )
        writer = self.home / "thread-writer-locks" / (tid + ".lock")
        if not writer_present(writer):
            if self.settings["launch"] and not j["opened"]:
                if self.store.change(
                    j,
                    "WAITING_CLIENT",
                    "等待桌面加载原会话",
                    now,
                    10,
                    opened=now,
                    fingerprint=identity(s),
                    goal=goal_key(g),
                ) and self.enabled(j):
                    os.startfile("codex://threads/" + tid)
                return
            return wait("WAITING_CLIENT", "等待原会话写入进程", 60)

        # Re-read after independent account and owner checks, before committing intent.
        fresh = self.r.call("account/rateLimits/read")
        if (
            fresh.get("accountId") != q["accountId"]
            or not quota(fresh, j["pool"], time.time())[0]
        ):
            return wait("WAITING_QUOTA", "提交前额度变化", 60)
        if not writer_present(writer) or conflict():
            return
        s2, g2, queued, a = inspect()
        if (
            not a
            or not failed(a[0], j)
            or queued
            or g2 != g
            or identity(s) != identity(s2)
            or s2["id"] != tid
            or s2.get("status", {}).get("type") == "active"
        ):
            return wait("CANCELLED", "提交前会话状态改变")
        if not self.enabled(j):
            return
        if g and not self.settings["goals"]:
            return
        if not self.store.change(
            j,
            "RESUMING",
            "已记录 Goal 激活意图，仅提交一次" if g else "已记录提交意图，仅提交一次",
            now,
            native=goals.signature(g),
            prior_tokens=g["tokensUsed"] if g else None,
        ):
            return
        if not self.enabled(j):
            with self.store.db:
                self.store.db.execute(
                    "UPDATE jobs SET state='PAUSED', reason='提交前用户暂停' WHERE turn=?",
                    (j["turn"],),
                )
            return
        try:
            if g:
                if not self.settings["goals"] or not goals.activate(self.r, tid, g):
                    raise ValueError("activation unconfirmed")
                with self.store.db:
                    self.store.log(
                        time.time(), tid, "RESUMING", "原生 Goal 已激活，等待执行证据"
                    )
                s3, g3, pending, turns = inspect()
                if (
                    not goals.matches_active(g, g3)
                    or pending
                    or not turns
                    or not failed(turns[0], j)
                    or s3["id"] != tid
                    or identity(s3) != identity(s)
                    or s3.get("status", {}).get("type") == "active"
                    or not self.settings["goals"]
                    or not self.enabled(j)
                ):
                    raise ValueError("owner changed after activation")
            result = self.r.call(
                "thread/queue/add",
                threadId=tid,
                clientUserMessageId=j["msg"],
                input=[
                    dict(
                        type="text",
                        text=goals.WAKE if g else self.settings["message"],
                        text_elements=[],
                    )
                ],
            )
            if result["queuedSubmission"]["clientUserMessageId"] != j["msg"]:
                raise ValueError
            with self.store.db:
                self.store.log(
                    time.time(),
                    tid,
                    "RESUMING",
                    "Goal 唤醒已排队，等待原目标用量增长"
                    if g
                    else "队列已接收，等待实际输出",
                )
        except Exception:
            with self.store.db:
                self.store.db.execute(
                    "UPDATE jobs SET state='RESUME_UNCERTAIN', reason='回执不明，仅核验' WHERE turn=?",
                    (j["turn"],),
                )
                self.store.log(time.time(), tid, "RESUME_UNCERTAIN", "回执不明，仅核验")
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
                                self.goals_seen.get(tid),
                            ],
                        )
                    ),
                    due=fmt(j["due"]) if j and j["state"] in WAIT else "—",
                    enabled=enabled,
                    priority=priority,
                )
            )
        logs = [
            f"{fmt(t)}  {tid[:12]}  {STATES.get(s, s)}  {reason}"
            for t, tid, s, reason in db.execute(
                "SELECT * FROM audit ORDER BY rowid DESC LIMIT 500"
            )
        ]
        total, verified = db.execute(
            "SELECT count(*),sum(verified) FROM jobs"
        ).fetchone()
        waiting = sum(j["state"] in WAIT for j in current.values())
        pending = sum(j["state"] in SENT for j in current.values())
        self.view.update(
            sessions=sessions,
            logs=logs,
            stats=(len(self.catalog), total, verified or 0, waiting, pending),
            version=self.version,
        )
