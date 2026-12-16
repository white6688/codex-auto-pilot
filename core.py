"""Fail closed unless a structured failure and a fresh official account snapshot agree."""

import hashlib
import json
import sqlite3
import time
import uuid
from pathlib import Path

STATES = dict(
    CONNECTED="已连接",
    WAITING_QUOTA="等待额度",
    WAITING_RETRY="等待重试",
    WAITING_CLIENT="等待客户端",
    VERIFYING="核验中",
    RESUMING="已提交待核验",
    QUEUED="已排队",
    RESUME_UNCERTAIN="提交结果未知",
    PAUSED="已暂停",
    COMPLETED="已完成",
    CANCELLED="已取消",
    BLOCKED="需处理",
    RUNNING="已执行",
)
MESSAGE = "请继续完成之前因异常中断而未完成的任务，遵循原有要求和约束，先检查当前进度，避免重复执行。如果任务已经完成则停止。"
TRANSIENT = {
    "rateLimitExceeded",
    "serverOverloaded",
    "internalServerError",
    "httpConnectionFailed",
    "responseStreamConnectionFailed",
    "responseStreamDisconnected",
    "responseTooManyFailedAttempts",
}
WAIT = ("VERIFYING", "WAITING_QUOTA", "WAITING_RETRY", "WAITING_CLIENT")
SENT = ("RESUMING", "RESUME_UNCERTAIN", "QUEUED")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def complete_end(stream, end):
    """Find the last complete line without reading a whole historical rollout."""
    while end:
        start = max(0, end - 8192)
        stream.seek(start)
        index = stream.read(end - start).rfind(b"\n")
        if index >= 0:
            return start + index + 1
        end = start
    return 0


def classify(info):
    if isinstance(info, dict) and len(info) == 1:
        info, details = next(iter(info.items()))
        if isinstance(details, dict):
            status = details.get("httpStatusCode", details.get("http_status_code"))
            if status and status not in (408, 429, 500, 502, 503, 504):
                return
    if not isinstance(info, str):
        return
    head, *rest = info.split("_")
    name = head + "".join(t.title() for t in rest)
    if name == "usageLimitExceeded" or name in TRANSIENT:
        return name


def quota_pools(q):
    pools = q.get("rateLimitsByLimitId") or {}
    if not pools and q.get("rateLimits"):
        pools = {q["rateLimits"].get("limitId"): q["rateLimits"]}
    return pools


def observe_windows(q, pool, previous=None):
    """Keep the first sample of every relevant window, never account or chat data."""
    seen = json.loads(previous) if previous else {}
    for name, p in quota_pools(q).items():
        if not name or (pool and name not in (pool, "codex")):
            continue
        windows = seen.setdefault(name, {})
        for key in ("primary", "secondary"):
            w = p.get(key)
            if w and key not in windows:
                windows[key] = [
                    w.get(k) for k in ("windowDurationMins", "usedPercent", "resetsAt")
                ]
    return json.dumps(seen, sort_keys=True)


def quota(q, pool, now, observed=None):
    pools = quota_pools(q)
    if not pools or not all(pools) or (pool and pool not in pools):
        return False, now + 300, "无法确定阻塞额度池"
    # Without a per-turn pool ID, require every possible pool to be open.
    # A missing pool/window is not evidence that a previous limit cleared.
    seen = json.loads(observed) if observed else {}
    for name, previous in seen.items():
        if name not in pools or any(not pools[name].get(k) for k in previous):
            return False, now + 60, "等待先前的额度池和窗口重新出现"
    names = {pool, "codex"} & pools.keys() if pool else pools.keys()
    windows = []
    blocked = False
    for name in sorted(names):
        p = pools[name]
        if (
            p.get("spendControlReached")
            or p.get("rateLimitReachedType")
            or (
                p.get("individualLimit") is not None
                and not (
                    0
                    < (p.get("individualLimit") or {}).get("remainingPercent", 0)
                    <= 100
                )
            )
        ):
            return False, now + 300, "存在额外限制，等待官方解除"
        past = len(windows)
        for k in ("primary", "secondary"):
            w = p.get(k)
            if not w:
                continue
            u = w.get("usedPercent")
            if type(u) not in (int, float) or not 0 <= u <= 100:
                return False, now + 300, "额度数据异常"
            windows.append(f"{name} {w.get('windowDurationMins', '?')} 分钟 已用 {u}%")
            if u >= 100:
                blocked = True
        if past == len(windows):
            return False, now + 300, "缺少额度窗口"
    if blocked or q.get("ordinaryUsageAllowed") is not True:
        resets = [
            w["resetsAt"]
            for n, p in pools.items()
            if n in names
            for w in (p.get("primary"), p.get("secondary"))
            if w
            and w.get("usedPercent", 0) >= 100
            and isinstance(w.get("resetsAt"), int)
            and w["resetsAt"] > now
        ]
        reason = (
            "等待额度复查"
            if blocked
            else (
                "官方尚未允许使用"
                if q.get("ordinaryUsageAllowed") is False
                else "等待官方账户使用许可数据"
            )
        )
        return False, min(now + 300, max(resets, default=now + 300) + 2), reason
    return True, now, " · ".join(windows)


def allowed(cwd, settings):
    def match(lines):
        return any(
            Path(cwd).is_relative_to(Path(x.strip()))
            for x in lines.splitlines()
            if x.strip()
        )

    return (
        settings["enabled"]
        and not match(settings["exclude"])
        and (not settings["include"].strip() or match(settings["include"]))
    )


def identity(s):
    return digest(
        json.dumps(
            [
                s.get(k)
                for k in (
                    "cwd",
                    "model",
                    "reasoningEffort",
                    "modelProvider",
                    "originator",
                )
            ],
            ensure_ascii=False,
        )
    )


def goal_key(g):
    if not g:
        return ""
    return digest(
        json.dumps(
            [
                g.get(k)
                for k in (
                    "threadId",
                    "objective",
                    "tokenBudget",
                    "createdAt",
                    "updatedAt",
                    "status",
                )
            ]
        )
    )


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
  CREATE TABLE IF NOT EXISTS jobs(tid TEXT, turn TEXT PRIMARY KEY, account TEXT, cwd TEXT, kind TEXT, pool TEXT, state TEXT, reason TEXT, due REAL, msg TEXT UNIQUE, created REAL, changed REAL, fingerprint TEXT, goal TEXT, opened REAL DEFAULT 0, verified INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS cursors(path TEXT PRIMARY KEY, offset INTEGER, stamp TEXT, pool TEXT);
  CREATE TABLE IF NOT EXISTS audit(at REAL,tid TEXT,state TEXT,reason TEXT);
  CREATE TABLE IF NOT EXISTS samples(at REAL, summary TEXT);
  CREATE TABLE IF NOT EXISTS heartbeat(id INTEGER PRIMARY KEY CHECK(id=1), checked REAL);
  """)
        with self.db:
            existing = {c[1] for c in self.db.execute("PRAGMA table_info(jobs)")}
            for name, kind in [
                ("native", "TEXT"),
                ("prior_tokens", "INTEGER"),
                ("prior_seconds", "INTEGER"),
                ("activation", "TEXT"),
                ("queue_id", "TEXT"),
                ("sent_at", "REAL"),
                ("input_hash", "TEXT"),
                ("observed", "TEXT"),
                ("opens", "INTEGER NOT NULL DEFAULT 0"),
            ]:
                if name not in existing:
                    self.db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
            self.db.execute(
                "UPDATE jobs SET state='RESUME_UNCERTAIN',reason='重启后只核验，不重发' WHERE state='RESUMING'"
            )
            self.db.execute(
                "DELETE FROM audit WHERE rowid NOT IN (SELECT rowid FROM audit ORDER BY rowid DESC LIMIT 5000)"
            )
            self.db.execute(
                "DELETE FROM samples WHERE at<?", (time.time() - 30 * 86400,)
            )

    def log(self, now, tid, state, reason):
        self.db.execute("INSERT INTO audit VALUES(?,?,?,?)", (now, tid, state, reason))

    def job(self, turn):
        return self.db.execute("SELECT * FROM jobs WHERE turn=?", (turn,)).fetchone()

    def defer(self, j, now, delay, reason):
        # Don't reset the time spent awaiting a receipt on every poll.
        with self.db:
            updated = self.db.execute(
                "UPDATE jobs SET due=?,reason=? WHERE turn=? AND state=? AND changed=?",
                (now + delay, reason, j["turn"], j["state"], j["changed"]),
            ).rowcount
            if updated and j["reason"] != reason:
                self.log(now, j["tid"], j["state"], reason)

    def change(self, j, state, reason, now, delay=0, **fields):
        fields.update(state=state, reason=reason, changed=now, due=now + delay)
        with self.db:
            changed = self.db.execute(
                "UPDATE jobs SET "
                + ",".join(k + "=?" for k in fields)
                + " WHERE turn=? AND state=? AND changed=?",
                (*fields.values(), j["turn"], j["state"], j["changed"]),
            ).rowcount
            if changed and (state != j["state"] or reason != j["reason"]):
                self.log(now, j["tid"], state, reason)
        return changed

    def add(self, tid, turn, account, cwd, kind, pool, now):
        msg = str(
            uuid.uuid5(uuid.NAMESPACE_URL, "codex-auto-pilot/" + tid + "/" + turn)
        )
        count = self.db.execute(
            """SELECT count(*) FROM jobs WHERE tid=? AND kind!='usageLimitExceeded'
               AND COALESCE(sent_at,created)>?
               AND (sent_at IS NOT NULL OR state IN ('RUNNING','COMPLETED','RESUMING','RESUME_UNCERTAIN','QUEUED'))""",
            (tid, now - 1800),
        ).fetchone()[0]
        state = "VERIFYING"
        delay = 0
        reason = kind
        if kind != "usageLimitExceeded":
            state = "WAITING_RETRY"
            delay = 30 * (2 ** min(count, 3))
            if count >= 3:
                state = "BLOCKED"
                reason = "30 分钟内已重试三次"
        else:
            # Do not burn model requests when a provider keeps rejecting a nominally open pool.
            previous = self.db.execute(
                "SELECT count(*) FROM jobs WHERE tid=? AND sent_at>?",
                (tid, now - 900),
            ).fetchone()[0]
            if previous >= 2:
                delay = 900
                state = "WAITING_RETRY"
                reason = "重复中断，冷却后重新查询额度"
        if self.db.execute(
            "INSERT OR IGNORE INTO jobs(tid,turn,account,cwd,kind,pool,state,reason,due,msg,created,changed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                tid,
                turn,
                account,
                cwd,
                kind,
                pool,
                state,
                reason,
                now + delay,
                msg,
                now,
                now,
            ),
        ).rowcount:
            self.log(now, tid, state, reason)

    def scan(self, path, initial, now):
        st = path.stat()
        stamp = str(st.st_ino)
        key = str(path)
        row = self.db.execute("SELECT * FROM cursors WHERE path=?", (key,)).fetchone()
        offset, pool = (
            (row["offset"], row["pool"])
            if row and row["stamp"] == stamp and row["offset"] <= st.st_size
            else (0, None)
        )
        if st.st_size == offset:
            return
        with path.open("rb") as f, self.db:
            first = f.readline()
            if not first.endswith(b"\n"):
                return
            header = json.loads(first)
            if header.get("type") != "session_meta":
                return
            m = header["payload"]
            tid = str(uuid.UUID(m["id"]))
            if (
                m.get("source") != "vscode"
                or m.get("originator") != "Codex Desktop"
                or m.get("model_provider") != "openai"
                or not m.get("creator_account_id")
            ):
                self.db.execute(
                    "INSERT OR REPLACE INTO cursors VALUES(?,?,?,?)",
                    (key, st.st_size, stamp, None),
                )
                return
            if initial and not row:
                offset = complete_end(f, st.st_size)
            f.seek(offset)
            while True:
                line = f.readline()
                if not line.endswith(b"\n"):
                    break
                offset = f.tell()
                if b"event_msg" not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                x = event.get("payload")
                if event.get("type") != "event_msg" or not isinstance(x, dict):
                    continue
                if x.get("type") == "task_started":
                    pool = None
                if x.get("type") == "token_count" and isinstance(
                    x.get("rate_limits"), dict
                ):
                    limits = x["rate_limits"]
                    for key_name in ("primary", "secondary"):
                        window = limits.get(key_name)
                        used = (
                            window.get("used_percent")
                            if isinstance(window, dict)
                            else None
                        )
                        if type(used) in (int, float) and used >= 100:
                            candidate = limits.get("limit_id")
                            pool = candidate if isinstance(candidate, str) else None
                if x.get("type") != "task_complete" or not isinstance(
                    x.get("error"), dict
                ):
                    continue
                kind = classify(x["error"].get("codex_error_info"))
                if kind:
                    if not isinstance(x.get("turn_id"), str):
                        continue
                    try:
                        turn = str(uuid.UUID(x["turn_id"]))
                    except ValueError:
                        continue
                    self.add(
                        tid,
                        turn,
                        digest(m["creator_account_id"]),
                        m["cwd"],
                        kind,
                        pool,
                        now,
                    )
            self.db.execute(
                "INSERT OR REPLACE INTO cursors VALUES(?,?,?,?)",
                (key, offset, stamp, pool),
            )


def latest(r, tid, limit=1, full=False, until=None):
    turns = []
    cursor = None
    for _ in range(10 if until else 1):
        page = r.call(
            "thread/turns/list",
            threadId=tid,
            limit=limit,
            sortDirection="desc",
            itemsView="full" if full else "notLoaded",
            cursor=cursor,
        )
        turns.extend(page["data"])
        cursor = page.get("nextCursor")
        if not cursor or any(t["id"] == until for t in page["data"]):
            break
    return turns


def failed(turn, j):
    return (
        turn["id"] == j["turn"]
        and turn["status"] == "failed"
        and classify((turn.get("error") or {}).get("codexErrorInfo")) == j["kind"]
    )


def evidence(turns, j):
    for t in turns:
        if t["id"] == j["turn"]:
            break
        items = t["items"]
        if any(
            x.get("type") == "userMessage" and x.get("clientId") == j["msg"]
            for x in items
        ):
            if any(
                (x["type"] == "agentMessage" and x.get("text", "").strip())
                or (x["type"] == "commandExecution" and x.get("status") == "completed")
                for x in items
            ):
                return t["status"]
    return None
