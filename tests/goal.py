"""Offline real App Server acceptance test. Only the HTTP model and account are simulated."""

import json
import os
import tempfile
import threading
import time
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from core import Ledger, latest
from service import Service
from tests.offline import (
    RPC,
    Responses,
    ThreadingHTTPServer,
    check,
    completed,
    isolated_profile,
)


class Limited(Responses):
    def do_POST(self):
        # Admit exactly one response, then stop the automatic native continuation.
        if self.server.count == 1 and self.server.network:
            self.server.count += 1
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.reply(
                503,
                "application/json",
                '{"error":{"type":"server_error","message":"offline fixture"}}',
            )
            return
        if self.server.count >= 3:
            self.server.available.clear()
        super().do_POST()


def run(cold, network=False, lose_activation=False):
    with ExitStack() as stack:
        root = Path(
            stack.enter_context(tempfile.TemporaryDirectory(prefix="pilot-goal-"))
        )
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Limited))
        server.network = network
        server.count = 0
        server.available = threading.Event()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        env, cwd = isolated_profile(root, server.server_port)

        def connect():
            return stack.enter_context(
                closing(RPC(exe=os.environ["DESKTOP"], env=env, cwd=cwd))
            )

        owner = connect()
        writer = connect()
        t = owner.call(
            "thread/start",
            cwd=cwd,
            model="fixture",
            modelProvider="offline",
            sandbox="read-only",
            approvalPolicy="never",
            ephemeral=False,
        )["thread"]
        tid = t["id"]
        check(t["modelProvider"] == "offline", "isolated profile required")
        owner.call(
            "turn/start",
            threadId=tid,
            input=[dict(type="text", text="offline", text_elements=[])],
        )
        completed(owner, tid)
        owner.call(
            "thread/goal/set",
            threadId=tid,
            objective="offline goal",
            **({} if cold else {"tokenBudget": 64}),
            status="active",
            origin="user",
        )
        failure = completed(owner, tid)
        check(
            failure["error"]["codexErrorInfo"]
            == (
                {"httpConnectionFailed": {"httpStatusCode": 503}}
                if network
                else "usageLimitExceeded"
            ),
            "missing quota failure",
        )

        def goal():
            return writer.call("thread/goal/get", threadId=tid)["goal"]

        before = goal()
        check(
            before["status"] == ("blocked" if network else "usageLimited")
            and server.count == 2,
            "goal not suspended",
        )
        if cold:
            owner.close()
        app = Service(root, True)
        app.home = Path(env["CODEX_HOME"])
        app.catalog = {tid: dict(name="fixture", cwd=cwd)}
        app.store = Ledger(root / "state.sqlite")
        db = stack.enter_context(closing(app.store.db))
        now = time.time()
        # Replay actual structured events. Map only the disposable session's origin and provider.
        original = next(app.home.glob("sessions/*/*/*/rollout-*.jsonl"))
        data = original.read_bytes().splitlines(keepends=True)
        header = json.loads(data[0])
        header["payload"].update(
            originator="Codex Desktop",
            source="vscode",
            creator_account_id="local",
            model_provider="openai",
        )
        replay = root / "replay.jsonl"
        replay.write_bytes(json.dumps(header).encode() + b"\n" + b"".join(data[1:]))
        app.store.scan(replay, False, now)

        def job():
            return db.execute(
                "SELECT * FROM jobs WHERE turn=?", (failure["id"],)
            ).fetchone()

        q = dict(
            accountId="local",
            ordinaryUsageAllowed=True,
            rateLimits=dict(limitId="codex", primary=dict(usedPercent=100)),
        )

        class Adapter:
            writes = []

            def call(self, method, **params):
                if method == "account/rateLimits/read":
                    return q
                if method == "thread/goal/set":
                    check(
                        params
                        == dict(threadId=tid, status="active", origin="automatic"),
                        "changed objective or budget",
                    )
                if method in ("thread/queue/add", "thread/goal/set"):
                    self.writes.append(method)
                result = writer.call(method, **params)
                if method == "thread/goal/set" and lose_activation:
                    raise TimeoutError("simulated loss after successful activation")
                if method == "thread/read":
                    result["thread"].update(
                        originator="Codex Desktop", modelProvider="openai"
                    )
                return result

        app.r = Adapter()
        stack.enter_context(patch("service.conflict", return_value=False))

        open_count = 0

        def open_target(uri):
            nonlocal owner, open_count
            check(cold and uri == "codex://threads/" + tid, "unexpected launch")
            open_count += 1
            if lose_activation and open_count == 1:
                raise OSError("simulated desktop unavailable")
            owner = connect()
            result = owner.call("thread/resume", threadId=tid, excludeTurns=True)
            check(
                result["sandbox"]["type"] == "readOnly"
                and result["approvalPolicy"] == "never",
                "permission drift",
            )

        stack.enter_context(patch("os.startfile", side_effect=open_target))
        check(job() is not None, "Goal failure not persisted")
        if network:
            check(job()["due"] > now, "missing retry backoff")
            now = job()["due"]
        app.attempt(job(), q, now)
        check(job()["state"] == "WAITING_QUOTA", job()["reason"])
        q["rateLimits"]["primary"]["usedPercent"] = 0
        server.available.set()
        app.attempt(job(), q, now + 1)
        if cold:
            check(job()["state"] == "WAITING_CLIENT", job()["reason"])
            app.attempt(job(), q, now + 15)
        if lose_activation:
            check(open_count == 1 and not app.r.writes, "failed launch must back off")
            app.attempt(job(), q, now + 32)
            check(open_count == 2 and not app.r.writes, "expected second launch")
            app.attempt(job(), q, now + 44)
            check(
                job()["activation"] == "intent" and app.r.writes == ["thread/goal/set"],
                "activation and queue claims not separated",
            )
            db.close()
            app.store = Ledger(root / "state.sqlite")
            db = stack.enter_context(closing(app.store.db))
            app.attempt(job(), q, now + 62)
            print(
                "PASS resumed after lost Goal activation receipt and ledger restart",
                flush=True,
            )
        check(job()["state"] == "RESUMING", job()["reason"])
        for _ in range(160):
            time.sleep(0.2)
            if server.count == 4 and goal()["status"] == "usageLimited":
                break
        turns = latest(writer, tid, 5, True)
        print(
            "cold",
            cold,
            "requests",
            server.count,
            "history",
            [(x["status"], [i["type"] for i in x["items"]]) for x in turns],
            flush=True,
        )
        check(
            server.count == 4 and turns[2]["id"] == failure["id"],
            "expected native continuation",
        )
        check(
            turns[0]["status"] == "failed"
            and not any(i["type"] == "userMessage" for i in turns[0]["items"]),
            "native follow-up missing",
        )
        check(
            turns[1]["status"] == "completed"
            and any(i.get("text") == "fixture executed" for i in turns[1]["items"]),
            "output missing",
        )
        after = goal()
        check(
            after["tokensUsed"] > before["tokensUsed"]
            and all(
                before.get(k) == after.get(k)
                for k in ("objective", "createdAt", "threadId", "tokenBudget")
            ),
            "goal identity or accounting",
        )
        # Simulate process loss after both writes. No wake can be repeated.
        db.close()
        app.store = Ledger(root / "state.sqlite")
        db = stack.enter_context(closing(app.store.db))
        check(job()["state"] == "RESUME_UNCERTAIN", "missing restart barrier")
        app.verify(job(), time.time())
        app.attempt(job(), q, time.time())
        check(
            job()["verified"] == 1
            and app.r.writes == ["thread/goal/set", "thread/queue/add"],
            "duplicate or unverified",
        )
        print(
            "PASS native Goal retained, accounted and continued automatically",
            flush=True,
        )


if __name__ == "__main__":
    run(False)
    run(True)
    run(False, True)
    run(True, lose_activation=True)
