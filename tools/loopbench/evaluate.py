"""2026-10-06、完了の問いだけを変えた比較と教示・変形・実入力を測る（D-078）。"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from r10.judge.backend import JudgeUnavailable
from r10.judge.choice import Judge
from r10.judge.server import find_exe, listener
from r10.loadsets import find
from r10.loop.brain import Brain, DONE_NO, DONE_YES
from r10.loopbench import digest, dump, resources, run_case, teach, write_compare, write_report
from r10.loopbench_app import CASES


class OriginalFinishedBrain(Brain):
    """変更前の完了の問いだけを再現。他の判断・位置探しは現在と同一。"""
    def finished(self, screen_png, request, history):
        question = (f"［頼まれたこと］{request}\n［ここまでにしたこと］\n"
                    + ("\n".join(history[-8:]) or "（なし）")
                    + "\n画像はいまの画面です。頼まれたことは、もう済んでいますか。")
        try:
            decision = Judge(self.backend, passes=2, calibrate=False).choose(
                question, [DONE_YES, DONE_NO], images=[screen_png], allow_ask=False,
                kind="依頼は済んだか")
        except JudgeUnavailable:
            return False, 0.0
        return decision.choice == DONE_YES, decision.margin


class CandidateFinishedBrain(OriginalFinishedBrain):
    """2026-10-06、誤終了は減ったが静的21問が悪化したため、本体へ採用しなかった問い。"""
    def finished(self, screen_png, request, history):
        question = (f"［頼まれたこと］{request}\n［ここまでにしたこと］\n"
                    + ("\n".join(history[-8:]) or "（なし）")
                    + "\n画像はいまの画面です。頼まれたことは、もう済んでいますか。"
                    + "\n判定するのは依頼全体の達成です。依頼に含まれる条件・操作を一つずつ、"
                      "現在の画面とここまでの操作に照らして確かめてください。"
                      "対象の名前が一覧に見えていることと、その対象を開いたことは別です。"
                      "入力したこと、保存したこと、その後に開き直して確認したことも別です。"
                      "依頼された操作が残っている、対象や入力内容が違う、必要な状態を確認できない"
                      "場合は、まだ済んでいないと答えてください。画面が変わっただけでは完了ではありません。")
        try:
            decision = Judge(self.backend, passes=2, calibrate=False).choose(
                question, [DONE_YES, DONE_NO], images=[screen_png], allow_ask=False,
                kind="依頼は済んだか")
        except JudgeUnavailable:
            if not getattr(self.backend, "writes", True):
                raise
            return False, 0.0
        return decision.choice == DONE_YES, decision.margin


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "runs/loopbench/paired-evaluation")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--followups-only", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    loadset = find("qwen36-35b-fast", ROOT)
    model = loadset.resolve()
    server = loadset.server(model, "http://127.0.0.1:8098")
    if listener(8098)[0]:
        raise ValueError("専用ポート8098は使用中です")
    source = {name: digest(ROOT / "src/r10" / name) for name in
              ("loop/agent.py", "loop/brain.py", "loop/pointer.py", "loadsets.py", "loopbench.py", "loopbench_app.py")}
    seed = teach("row", args.output / "teaching-seed")
    conditions = {}
    def condition(name, *, variant=False, taught=False, desktop=False, cases=CASES, repeats=3):
        folder = args.output / name
        folder.mkdir()
        run = {"version": "v1", "label": name, "host": __import__("platform").node(),
               "loadset": loadset.as_json(), "mode": "desktop-copy" if desktop else "model-copy",
               "variant": variant, "memory_seed": str(seed) if taught else None,
               "memory_seed_teaching": json.loads((seed / "teaching.json").read_text(encoding="utf-8")) if taught else None,
               "cases": [asdict(c) for c in cases], "repeats": repeats, "source_sha256": source,
               "evaluator_sha256": digest(__file__), "automatic_dream": False,
               "command": server.command(find_exe(), model), "started": datetime.now().astimezone().isoformat(),
               "consultation_policy": "人の返答が必要なら答えず停止"}
        dump(folder / "run.json", run)
        conditions[name] = run
    if not args.followups_only:
        condition("baseline", repeats=args.repeats)
        condition("fixed", repeats=args.repeats)
    condition("heldout", variant=True, repeats=args.repeats)
    condition("taught", taught=True, cases=CASES[:1], repeats=args.repeats)
    condition("taught-heldout", taught=True, variant=True, cases=CASES[:1], repeats=args.repeats)
    if args.desktop:
        condition("desktop", desktop=True, repeats=1)
    try:
        backend = server.ensure(log=lambda s: print(s, flush=True))
        sample = lambda: resources(server.process.pid if server.process else 0)
        schedule = []
        if not args.followups_only:
            for n in range(1, args.repeats + 1):
                for case in CASES:
                    schedule += [("baseline", n, case, OriginalFinishedBrain), ("fixed", n, case, CandidateFinishedBrain)]
        for name in conditions:
            if name in ("baseline", "fixed"):
                continue
            run = conditions[name]
            for n in range(1, run["repeats"] + 1):
                schedule += [(name, n, case, CandidateFinishedBrain) for case in CASES if case.id in {c["id"] for c in run["cases"]}]
        for name, n, case, factory in schedule:
            run = conditions[name]
            print(f"{name}/{case.id}/{n} 開始", flush=True)
            row = run_case(case, backend, loadset, args.output / name / f"{n:02}-{case.id}",
                           variant=run["variant"], desktop=run["mode"] == "desktop-copy",
                           memory_seed=seed if run["memory_seed"] else None, sample=sample,
                           brain_factory=factory)
            print(f'{name}/{case.id}/{n}: {row["status"]} {row["seconds"]:.2f}s '
                  f'操作{row["actual_actions"]} 相談{row["correction_requests"]}', flush=True)
            write_report(args.output / name)
            write_compare(args.output)
            if row["status"] == "error":
                raise RuntimeError("通信・実行エラーで止めました。途中の試行は保存済みです")
    finally:
        server.stop()
        for name, run in conditions.items():
            run["ended"] = datetime.now().astimezone().isoformat()
            dump(args.output / name / "run.json", run)
            write_report(args.output / name)
        print(write_compare(args.output), flush=True)


if __name__ == "__main__":
    main()
