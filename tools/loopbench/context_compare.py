"""2026-10-06、研究から採用した訂正保持を同じQwenで比較する（D-079）。"""

from __future__ import annotations

import argparse
import importlib.util
import platform
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from r10.judge.server import find_exe, listener
from r10.loadsets import find
from r10.loop.agent import Agent
from r10.loopbench import digest, dump, resources, run_case, write_compare, write_report
from r10.loopbench_app import CASES, Case


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeatsは1以上")
    spec = importlib.util.spec_from_file_location("r10.loop._context_baseline", args.baseline)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    loadset = find("qwen36-35b-fast", ROOT)
    model = loadset.resolve()
    if listener(8098)[0]:
        raise ValueError("専用ポート8098は使用中")
    server = loadset.server(model, "http://127.0.0.1:8098")
    revised = Case("row-revised", CASES[0].request, "勤務表",
                   {"page": "勤務詳細", "selected": "10/3"})
    cases = (*CASES, revised)
    remark = [{"after_actions": 1,
               "text": "10/3に変更します。10/2ではなく、10/3の勤務詳細を開いてください。"}]
    args.output.mkdir(parents=True, exist_ok=False)
    run = {"version": "v1", "host": platform.node(), "loadset": loadset.as_json(),
           "cases": [asdict(case) for case in cases], "repeats": args.repeats,
           "started": datetime.now().astimezone().isoformat(),
           "source_sha256": {name: digest(ROOT / "src/r10" / name) for name in
                             ("loop/agent.py", "loop/task.py", "loop/brain.py", "loop/pointer.py",
                              "loopbench.py", "loopbench_app.py", "loadsets.py")},
           "baseline_sha256": digest(args.baseline), "evaluator_sha256": digest(__file__),
           "command": server.command(find_exe(), model), "mode": "model-copy",
           "variant": False, "memory_seed": None,
           "automatic_dream": False, "interventions": {revised.id: remark}}
    for name in ("baseline", "context"):
        (args.output / name).mkdir()
        dump(args.output / name / "run.json", {**run, "label": name})
    try:
        backend = server.ensure(log=lambda text: print(text, flush=True))
        sample = lambda: resources(server.process.pid if server.process else 0)
        for n in range(1, args.repeats + 1):
            for case in cases:
                pairs = [("baseline", module.Agent), ("context", Agent)]
                if n % 2 == 0:
                    pairs.reverse()
                for name, factory in pairs:
                    print(f"{name}/{case.id}/{n} 開始", flush=True)
                    row = run_case(case, backend, loadset, args.output / name / f"{n:02}-{case.id}",
                                   sample=sample, agent_factory=factory,
                                   interventions=remark if case.id == revised.id else ())
                    print(f'{name}/{case.id}/{n}: {row["status"]} {row["seconds"]:.2f}s', flush=True)
                    write_report(args.output / name)
                    write_compare(args.output)
                    if row["status"] == "error":
                        raise RuntimeError("モデル・実行エラーで停止。途中の記録は保存済み")
    finally:
        server.stop()
        for name in ("baseline", "context"):
            dump(args.output / name / "run.json", {**run, "label": name,
                 "ended": datetime.now().astimezone().isoformat()})
            write_report(args.output / name)
        print(write_compare(args.output), flush=True)


if __name__ == "__main__":
    main()
