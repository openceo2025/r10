"""2026-10-05、入力が届くか確かめるため、公開アダプタの確率をruns/に残す。"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import subprocess
import time
from pathlib import Path

from PIL import Image


def resources(pid):
    gpu = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
        text=True).strip()
    raw = subprocess.check_output(["powershell", "-NoProfile", "-Command",
        f"$p=Get-Process -Id {int(pid)}; $m=Get-CimInstance Win32_OperatingSystem; "
        "@{server_rss_bytes=$p.WorkingSet64; host_memory_used_bytes="
        "(($m.TotalVisibleMemorySize-$m.FreePhysicalMemory)*1024)} | ConvertTo-Json -Compress"], text=True)
    return {"gpu_mib_used_total": gpu, **json.loads(raw)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--server", default="http://127.0.0.1:8097")
    parser.add_argument("--output", type=Path, default=Path("runs/jev-omni/stage0"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location("upstream", args.assets / "jev_omni_gguf_decide.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for color in ("red", "blue"):
        Image.new("RGB", (320, 240), color).save(args.output / f"{color}.png")
    rows = []
    # 2026-10-05、文字を同じにして絵だけ変える。OCRの文を見た証拠にしないため。
    cases = [("text", "The meeting starts at 10 AM. It is now 9 AM.",
              "Has the meeting started?", ["Yes", "No"], None)]
    cases += [(color, "", "What color is the image?", ["Red", "Blue"],
               args.output / f"{color}.png") for color in ("red", "blue", "red", "blue", "red")]
    for name, state, question, options, media in cases:
        before = resources(args.pid)
        start = time.perf_counter()
        try:
            result = module.decide(args.server, args.assets / "decision-head-f32.npz",
                                   state, question, options, image=media)
            row = {"case": name, "question": question, "state": state, "options": options,
                   "media": str(media) if media else None, **result}
            ranked = sorted(result["probabilities"].values(), reverse=True)
            row["margin_log"] = math.log(ranked[0]) - math.log(ranked[1])
        except Exception as exc:
            row = {"case": name, "error": f"{type(exc).__name__}: {exc}"}
        row.update(sec=time.perf_counter() - start, before=before, after=resources(args.pid))
        rows.append(row)
        (args.output / "records.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in row.items() if k not in ("before", "after")}, ensure_ascii=False), flush=True)
        if "error" in row:
            break


if __name__ == "__main__":
    main()
