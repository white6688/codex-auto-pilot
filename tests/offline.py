"""Two real desktop app-servers, one disposable profile and a local Responses stub.

Run python -m tests.offline with DESKTOP set to the installed codex.exe path.
No account data, model endpoint or pre-existing conversation is used.
"""

import json
import os
import queue
import tempfile
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rpc import RPC


def check(ok, message):
    if not ok:
        raise AssertionError(message)


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path.split("?")[0] != "/v1/responses":
            self.send_error(404)
            return
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.count += 1
        if not self.server.available.is_set():
            failure = dict(
                type="usage_limit_reached",
                plan_type="pro",
                message="Offline quota fixture",
                resets_at=int(time.time()) + 3600,
            )
            self.reply(429, "application/json", json.dumps(dict(error=failure)))
            return

        item = dict(
            id="msg_local",
            type="message",
            role="assistant",
            status="completed",
            content=[dict(type="output_text", text="fixture executed", annotations=[])],
        )
        response = dict(
            id="resp_local",
            status="completed",
            output=[item],
            usage=dict(input_tokens=1, output_tokens=1, total_tokens=2),
        )
        events = [
            dict(
                type="response.created",
                response=dict(id="resp_local", status="in_progress", output=[]),
            ),
            dict(
                type="response.output_item.added",
                output_index=0,
                item=dict(item, status="in_progress", content=[]),
            ),
            dict(type="response.output_item.done", output_index=0, item=item),
            dict(type="response.completed", response=response),
        ]
        body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        self.reply(200, "text/event-stream", body)

    def reply(self, code, mime, body):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def isolated_profile(root, port):
    home, cwd = root / "home", root / "project"
    home.mkdir()
    cwd.mkdir()
    names = "PATH SystemRoot WINDIR SystemDrive ComSpec PATHEXT PROCESSOR_ARCHITECTURE NUMBER_OF_PROCESSORS"
    env = {k: os.environ[k] for k in names.split() if k in os.environ}
    env.update(
        dict.fromkeys(
            "TEMP TMP USERPROFILE HOME LOCALAPPDATA APPDATA".split(), str(root)
        )
    )
    env.update(
        dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"), "http://127.0.0.1:1")
    )
    env.update(
        CODEX_HOME=str(home),
        NO_PROXY="127.0.0.1,localhost",
        DO_NOT_TRACK="1",
        OTEL_SDK_DISABLED="true",
        RUST_LOG="off",
    )
    (home / "config.toml").write_text(
        f"""
model_provider = "offline"
model = "fixture"
check_for_update_on_startup = false
[analytics]
enabled = false
[model_providers.offline]
name = "Offline"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
""",
        encoding="utf-8",
    )
    return env, str(cwd)


def completed(owner, thread_id):
    deadline = time.monotonic() + 30
    while True:
        try:
            packet = owner.data.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            raise AssertionError(
                "Owner did not report turn/completed within 30 s"
            ) from None
        check(packet is not None, "Owner exited")
        if packet.get("method") == "turn/completed":
            params = packet["params"]
            check(params["threadId"] == thread_id, "Unexpected thread")
            return params["turn"]
        if "id" in packet and "method" in packet:
            raise AssertionError(f"Unexpected request: {packet['method']}")


def exercise(exe, root, server):
    env, cwd = isolated_profile(root, server.server_port)
    options = dict(exe=exe, env=env, cwd=cwd)
    with closing(RPC(**options)) as owner:
        thread = owner.call(
            "thread/start",
            cwd=cwd,
            model="fixture",
            modelProvider="offline",
            sandbox="read-only",
            approvalPolicy="never",
            ephemeral=False,
        )["thread"]
        tid = thread["id"]
        check(thread["modelProvider"] == "offline", "Unexpected provider")
        first = owner.call(
            "turn/start",
            threadId=tid,
            input=[dict(type="text", text="offline first", text_elements=[])],
        )["turn"]
        failed = completed(owner, tid)
        check(
            failed["id"] == first["id"] and failed["status"] == "failed",
            failed["status"],
        )
        check(
            failed["error"]["codexErrorInfo"] == "usageLimitExceeded",
            failed["error"]["codexErrorInfo"],
        )
        check(server.count == 1, "Unexpected initial request count")
        print("PASS owner received usageLimitExceeded", tid, failed["id"], flush=True)
        from unittest.mock import patch

        from core import Ledger, digest
        from service import Service

        app = Service(root, smoke=True)
        app.settings["launch"] = False
        app.home = Path(env["CODEX_HOME"])
        app.catalog = {tid: dict(name="fixture", cwd=cwd)}
        app.store = Ledger(root / "state.sqlite")
        db = app.store.db
        db.execute("PRAGMA busy_timeout=5000")
        now = time.time()
        with db:
            app.store.add(
                tid,
                failed["id"],
                digest("local"),
                cwd,
                "usageLimitExceeded",
                "codex",
                now,
            )

        def job():
            return db.execute("select * from jobs").fetchone()

        client_id = job()["msg"]
        text = app.settings["message"]
        q = dict(
            accountId="local",
            ordinaryUsageAllowed=True,
            rateLimits=dict(limitId="codex", primary=dict(usedPercent=100)),
        )
        with (
            closing(RPC(**options)) as writer,
            patch("service.conflict", return_value=False),
        ):
            check(owner.p.pid != writer.p.pid, "Expected independent app-servers")
            check(
                not writer.call("thread/queue/list", threadId=tid)["data"],
                "Unexpected pending input",
            )

            class Adapter:
                writes = 0

                def call(self, method, **params):
                    if method == "account/rateLimits/read":
                        return q
                    if method == "thread/goal/get":
                        return {"goal": None}
                    result = writer.call(method, **params)
                    if method == "thread/read":
                        result["thread"].update(
                            originator="Codex Desktop", modelProvider="openai"
                        )
                    if method == "thread/queue/add":
                        self.writes += 1
                        check(
                            result["queuedSubmission"]["clientUserMessageId"]
                            == client_id,
                            "Wrong receipt",
                        )
                        raise TimeoutError("simulate lost reply")
                    return result

            app.r = Adapter()
            app.attempt(job(), q, now)
            check(job()["state"] == "WAITING_QUOTA", job()["reason"])
            q["rateLimits"]["primary"]["usedPercent"] = 3
            server.available.set()
            app.attempt(job(), q, now + 10)
            check(job()["state"] == "RESUME_UNCERTAIN", job()["reason"])
            print("PASS early recovery and simulated lost receipt", flush=True)
            resumed = completed(owner, tid)
            check(
                resumed["id"] != first["id"] and resumed["status"] == "completed",
                resumed["status"],
            )
            history = owner.call(
                "thread/turns/list",
                threadId=tid,
                sortDirection="desc",
                itemsView="full",
                limit=3,
            )["data"]
            check(
                [t["id"] for t in history] == [resumed["id"], failed["id"]],
                "Unexpected history",
            )
            check(
                server.count == 2, f"Expected 2 provider requests, got {server.count}"
            )
            check(
                not writer.call("thread/queue/list", threadId=tid)["data"],
                "Queue not drained",
            )
            items = history[0]["items"]
            messages = [i for i in items if i["type"] == "userMessage"]
            check(
                len(messages) == 1 and messages[0]["content"][0]["text"] == text,
                "Wrong resume input",
            )
            check(
                any(
                    i["type"] == "agentMessage" and i["text"] == "fixture executed"
                    for i in items
                ),
                "Missing output from fixture",
            )
            print(
                "PASS owner completed",
                resumed["id"],
                "provider requests",
                server.count,
                flush=True,
            )
            observed = messages[0].get("clientId")
            check(
                observed == client_id,
                f"Stored clientId {observed!r} differs from receipt {client_id}",
            )
            print("PASS queued clientId preserved in original history")
            db.close()
            app.store = Ledger(root / "state.sqlite")
            db = app.store.db
            app.verify(job(), now + 20)
            check(
                job()["verified"] == 1 and app.r.writes == 1,
                "Missing evidence after restart",
            )
            print("PASS durable evidence after restart")
            db.close()


def main():
    exe = Path(os.environ["DESKTOP"])
    check(
        exe.is_absolute() and exe.is_file() and exe.name.lower() == "codex.exe",
        "Invalid DESKTOP",
    )
    with tempfile.TemporaryDirectory(prefix="pilot-offline-") as folder:
        with ThreadingHTTPServer(("127.0.0.1", 0), Responses) as server:
            server.count = 0
            server.available = threading.Event()
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                exercise(str(exe), Path(folder), server)
            finally:
                server.shutdown()
                worker.join()


if __name__ == "__main__":
    main()
