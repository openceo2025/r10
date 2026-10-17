"""2026-10-06、試験用窓だけに実入力が届くことをモデル抜きで確かめる。"""

import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from r10.input import Hands
from r10.loopbench import BoundedHands
from r10.loopbench_app import CASES, DesktopApp, Sandbox


def main():
    sandbox = Sandbox(CASES[2])
    app = DesktopApp(sandbox)
    hands = BoundedHands(Hands(guard=app.guard), app.origin, (sandbox.width, sandbox.height))
    errors = []
    def work():
        try:
            for name in ("input", "save", "back", "draft"):
                a, b, c, d = sandbox.controls()[name]
                hands.click(app.origin[0] + (a + c) // 2, app.origin[1] + (b + d) // 2)
                time.sleep(.25)
                if name == "input":
                    hands.type_text("meeting 10/6")
                    time.sleep(.3)
            frame = app.capture()
            folder = Path("runs/loopbench/desktop-smoke")
            folder.mkdir(parents=True, exist_ok=True)
            frame.image.save(folder / "final.png")
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
    worker = threading.Thread(target=work)
    worker.start()
    try:
        app.wait(worker)
        worker.join()
        print(json.dumps({"achieved": sandbox.achieved(), "state": sandbox.snapshot(),
                          "errors": errors}, ensure_ascii=False), flush=True)
        return 0 if sandbox.achieved() and not errors else 1
    finally:
        if not app.closed:
            app.close()


if __name__ == "__main__":
    raise SystemExit(main())
