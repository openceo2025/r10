"""2026-10-06、完了の問いの変更が既存21問を悪化させないか、同じ頭で比べる。"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image
from evaluate import CandidateFinishedBrain, OriginalFinishedBrain
from r10.clickbench import load_done
from r10.judge.server import find_exe, listener
from r10.loadsets import find
from r10.loop.pointer import png_of
from r10.loopbench import TraceBackend, digest, dump, resources


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "runs/loopbench/finished-regression")
    args = parser.parse_args()
    if listener(8098)[0]:
        raise ValueError("専用ポート8098は使用中です")
    args.output.mkdir(parents=True, exist_ok=False)
    loadset = find("qwen36-35b-fast", ROOT)
    model = loadset.resolve()
    server = loadset.server(model, "http://127.0.0.1:8098")
    meta = {"scope": "既存の静的な済んだか21問", "loadset": loadset.as_json(),
            "source_sha256": digest(ROOT / "src/r10/loop/brain.py"),
            "command": server.command(find_exe(), model),
            "started": datetime.now().astimezone().isoformat()}
    rows = []
    try:
        backend = server.ensure(log=lambda s: print(s, flush=True))
        traced = TraceBackend(backend, args.output,
                              lambda: resources(server.process.pid if server.process else 0))
        for n, case in enumerate(load_done(), 1):
            png = png_of(Image.open(case.image).convert("RGB"), loadset.shown)
            for name, factory in (("baseline", OriginalFinishedBrain), ("fixed", CandidateFinishedBrain)):
                before, start = len(traced.calls), time.perf_counter()
                answer, margin = factory(traced).finished(png, case.say, list(case.history))
                errors = [c["error"] for c in traced.calls[before:] if c.get("error")]
                row = {"condition": name, "case": n, "page": case.page, "request": case.say,
                       "history": list(case.history), "expected": case.done, "answer": answer,
                       "margin": margin, "score": margin if answer else -margin,
                       "hit": not errors and answer == case.done,
                       "hit_at_threshold": not errors and (answer and margin >= loadset.finished_margin) == case.done,
                       "seconds": time.perf_counter() - start, "errors": errors,
                       "call_range": [before + 1, len(traced.calls)]}
                rows.append(row)
                dump(args.output / "records.json", rows)
                print(f'{name} {n}/21: {"○" if row["hit"] else "×"} '
                      f'{margin:.3f} {row["seconds"]:.2f}s', flush=True)
                if errors:
                    return 1
        return 0
    finally:
        server.stop()
        meta["ended"] = datetime.now().astimezone().isoformat()
        summary = {}
        for name in ("baseline", "fixed"):
            mine = [r for r in rows if r["condition"] == name]
            summary[name] = {"n": len(mine), "hits": sum(r["hit"] for r in mine),
                             "hits_at_threshold": sum(r["hit_at_threshold"] for r in mine),
                             "errors": sum(bool(r["errors"]) for r in mine),
                             "seconds": [r["seconds"] for r in mine]}
        dump(args.output / "result.json", {"meta": meta, "summary": summary})
        print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
