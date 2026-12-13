import ctypes
import os
import sys
import tempfile
import threading
from pathlib import Path

from service import Service
from ui import run


def main():
    if "--smoke" in sys.argv:
        with tempfile.TemporaryDirectory() as d:
            run(Service(Path(d), smoke=True), hidden=True, smoke=True)
        return
    root = Path(os.environ["LOCALAPPDATA"]) / "CodexAutoPilot"
    root.mkdir(parents=True, exist_ok=True)
    quitfile = root / "quit.signal"
    if "--quit" in sys.argv:
        quitfile.touch()
        return
    import msvcrt

    with (root / "instance.lock").open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            if "--hidden" not in sys.argv:
                ctypes.windll.user32.MessageBoxW(
                    None, "软件已运行，请从系统托盘打开。", "Codex Auto Pilot", 64
                )
            return
        quitfile.unlink(missing_ok=True)
        service = Service(root)

        def watch():
            while not service.quit_event.wait(0.5):
                if quitfile.exists():
                    service.quit_event.set()

        threading.Thread(target=watch, daemon=True).start()
        try:
            run(service, hidden="--hidden" in sys.argv)
        finally:
            service.stop()


if __name__ == "__main__":
    main()
