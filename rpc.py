import json
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path


def binary():
    cli = shutil.which("codex.cmd")
    if cli:
        root = Path(cli).parent / "node_modules/@openai/codex/node_modules/@openai"
        for p in root.glob("codex-win32-*/vendor/*/bin/codex.exe"):
            return str(p)
    return shutil.which("codex.exe") or "codex"


class RPC:
    def __init__(self, proxy=False, exe=None, env=None, cwd=None, on_quota=None):
        self.on_quota = on_quota
        self.p = subprocess.Popen(
            [exe or binary(), "app-server"] + (["proxy"] if proxy else []),
            env=env,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.data = queue.Queue()
        self.n = 0
        threading.Thread(target=self.read, daemon=True).start()
        try:
            self.info = self.call(
                "initialize",
                clientInfo=dict(name="codex_auto_pilot", version="0.4.0"),
                capabilities=dict(experimentalApi=True),
            )
            self.send(dict(method="initialized"))
        except Exception:
            self.close()
            raise

    def send(self, obj):
        self.p.stdin.write(json.dumps(obj).encode() + b"\n")
        self.p.stdin.flush()

    def read(self):
        try:
            import io

            with io.BufferedReader(self.p.stdout) as stream:
                for line in stream:
                    packet = json.loads(line)
                    if (
                        self.on_quota
                        and packet.get("method") == "account/rateLimits/updated"
                        and "id" not in packet
                    ):
                        # A notification is only a wake-up hint. Never authorize from its payload.
                        self.on_quota()
                    else:
                        self.data.put(packet)
        finally:
            self.data.put(None)

    def call(self, method, **params):
        self.n += 1
        self.send(dict(id=self.n, method=method, params=params))
        end = time.monotonic() + 35
        while True:
            msg = self.data.get(timeout=max(0, end - time.monotonic()))
            if msg is None:
                raise ConnectionError("disconnected")
            if msg.get("method"):
                if "id" in msg:
                    self.send(
                        dict(
                            id=msg["id"], error=dict(code=-32601, message="unsupported")
                        )
                    )
                continue
            if msg.get("id") != self.n:
                continue
            if "error" in msg:
                raise RuntimeError(method, msg["error"]["code"])
            return msg["result"]

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
