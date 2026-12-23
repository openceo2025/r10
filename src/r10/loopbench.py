"""同じ Agent を最後まで通し、自己申告とは別に達成を採点する（D-078）。"""

from __future__ import annotations

import hashlib
import html
import json
import math
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from r10.loop.agent import Agent, Done, Frame, GO, HALT
from r10.loop.brain import Brain
from r10.loop.memory import Memory, TAUGHT
from r10.loopbench_app import CASES, DesktopApp, Sandbox


VERSION = "v1"


def dump(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def digest(path):
    path = Path(path)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def memory_digest(path):
    path = Path(path)
    files = [(p.relative_to(path).as_posix(), digest(p)) for p in sorted(path.rglob("*")) if p.is_file()]
    return hashlib.sha256(json.dumps(files, ensure_ascii=False).encode("utf-8")).hexdigest()


def resources(pid=0):
    """2026-10-06、負荷の違いをモデルの改善と混ぜないため各呼び出しで残す。"""
    out = {}
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.used,memory.total",
                                 "--format=csv,noheader,nounits"], capture_output=True,
                                text=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            out["gpu_error"] = result.stderr.strip()
        else:
            out["gpu"] = result.stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        out["gpu_error"] = str(exc)
    if os.name == "nt":
        import ctypes
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (k, ctypes.c_ulonglong) for k in ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]
        state = Status()
        state.length = ctypes.sizeof(state)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(state)):
            out.update(ram_used_bytes=state.total - state.available, ram_total_bytes=state.total)
        if pid:
            try:
                import win32api
                import win32process
                handle = win32api.OpenProcess(0x0410, False, pid)
                try:
                    out["server_rss_bytes"] = win32process.GetProcessMemoryInfo(handle)["WorkingSetSize"]
                finally:
                    handle.Close()
            except Exception as exc:
                out["server_memory_error"] = str(exc)
    return out


class TraceBackend:
    def __init__(self, backend, folder, sample=lambda: {}):
        self.backend, self.folder, self.sample = backend, Path(folder), sample
        self.calls = []

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def _call(self, kind, ask, invoke):
        number = len(self.calls) + 1
        media = []
        for i, png in enumerate(ask.images):
            name = f"call-{number:03}-{i}.png"
            (self.folder / name).write_bytes(png)
            media.append(name)
        row = {"kind": kind, "prompt": ask.text, "images": media,
               "audio_count": len(ask.audio), "before": self.sample()}
        start = time.perf_counter()
        try:
            result = invoke()
            row["result"] = result
            if kind == "score":
                options = dict(re.findall(r"^([A-Z]): (.+)$", ask.text, re.MULTILINE))
                ranked = sorted(result, key=result.get, reverse=True)
                row.update(options=options, choice=options.get(ranked[0], ranked[0]),
                           # token の確率であり、校正済みの選択肢確率とは呼ばない。
                           token_probabilities={k: math.exp(v) for k, v in result.items()},
                           margin=result[ranked[0]] - result[ranked[1]] if len(ranked) > 1 else None)
            return result
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            row.update(sec=time.perf_counter() - start, after=self.sample())
            self.calls.append(row)
            with (self.folder / "calls.jsonl").open("a", encoding="utf-8") as file:
                file.write(json.dumps(row, ensure_ascii=False) + "\n")

    def say(self, ask, **kwargs):
        return self._call("say", ask, lambda: self.backend.say(ask, **kwargs))

    def score(self, ask, labels):
        return self._call("score", ask, lambda: self.backend.score(ask, labels))


class BenchWindow:
    """自動試験は人の返事を捏造しない。相談が必要なら記録して止まる。"""
    def __init__(self, seconds, clock=time.perf_counter, stopped=lambda: False,
                 remarks=lambda: []):
        self.clock, self.start, self.seconds = clock, clock(), seconds
        self.closed = stopped
        self.questions, self.confirms, self.plans, self.steps = [], [], [], {}
        self.timed_out = False
        self.needs_human = False
        self.read_remarks = remarks
        self.delivered_remarks = []

    def show(self, *_):
        pass

    def look(self, *_):
        pass

    def announce(self, plan):
        self.plans.append(asdict(plan))
        return HALT if self.stopped() else GO

    def record(self, step):
        row = {k: v for k, v in asdict(step).items() if k != "crop"}
        self.steps[step.n] = row

    def ask(self, question, *, can_point=False):
        self.needs_human = True
        self.questions.append({"question": question, "can_point": can_point, "answer": None})
        return None

    def confirm(self, text, spot=None):
        self.needs_human = True
        self.confirms.append({"text": text, "point": list(spot.point) if spot else None,
                              "kind": "approval" if text.startswith("取り消せない操作") else "correction",
                              "answer": None})
        # Window の型は bool。False で許可を出さず、stopped で返答待ちの終了にする。
        return False

    def hold(self):
        return not self.stopped()

    def stopped(self):
        self.timed_out = self.timed_out or self.clock() - self.start >= self.seconds
        return self.timed_out or self.needs_human or self.closed()

    def remarks(self):
        out = list(self.read_remarks())
        self.delivered_remarks.extend(out)
        return out


class ModelHands:
    """合成画面でも、入力が外れれば画面は進まない。"""
    def __init__(self, sandbox):
        self.sandbox, self.actions = sandbox, []

    def _act(self, kind, *args, **kwargs):
        self.actions.append((kind, args, kwargs))
        getattr(self.sandbox, kind)(*args, **kwargs)

    def click(self, x, y, **kwargs):
        self._act("click", x, y, **kwargs)

    def scroll(self, direction, amount, at=None):
        self._act("scroll", direction, amount, at=at)

    def type_text(self, text):
        self._act("type_text", text)

    def paste(self, text):
        self._act("paste", text)

    def key(self, combo):
        self._act("key", combo)

    def drag(self, *_args, **_kwargs):
        raise ValueError("この試験用コピーではドラッグを受け取れません")


def evaluate(done, sandbox, window, actions, seconds, initial):
    achieved = sandbox.achieved()
    status = ("error" if done.status == "error" else "timeout" if window.timed_out else
              "achieved" if achieved else "false_done" if done.status == "done" else
              "stopped" if done.status == "stopped" else "not_achieved")
    return {"status": status, "achieved": achieved, "completed": status == "achieved" and done.status == "done",
            "claimed_done": done.status == "done",
            "agent_status": done.status, "report": done.report, "seconds": seconds,
            "initially_achieved": initial, "decision_iterations": done.steps,
            "actual_actions": len(actions), "actions": actions,
            "correction_requests": len(window.questions) + sum(x["kind"] == "correction" for x in window.confirms),
            "approval_requests": sum(x["kind"] == "approval" for x in window.confirms),
            "human_interventions": 0, "human_wait_seconds": 0,
            "simulated_interventions": len(window.delivered_remarks),
            "assistance": "相談には自動で答えず停止。人の介入回数を推定しない",
            "questions": window.questions, "confirms": window.confirms,
            "injected_remarks": window.delivered_remarks,
            "plans": window.plans, "steps": list(window.steps.values()),
            "expected": sandbox.case.expected, "observed": sandbox.snapshot()}


class BoundedHands:
    """2026-10-06、モデルが窓外の座標やOSのキーを書いても試験用コピーに閉じ込める。"""
    KEYS = {"ctrl+a", "ctrl+s", "tab", "enter", "esc", "backspace", "delete", "home", "end",
            "left", "right", "up", "down"}

    def __init__(self, hands, origin, size):
        self.hands, self.origin, self.size = hands, origin, size

    @property
    def actions(self):
        return self.hands.actions

    def _point(self, point):
        from r10.input import InputError
        x, y = point
        ox, oy = self.origin
        w, h = self.size
        if not (ox <= x < ox + w and oy <= y < oy + h):
            raise InputError("試験用の窓の外には入力しません")

    def click(self, x, y, **kwargs):
        self._point((x, y))
        self.hands.click(x, y, **kwargs)

    def scroll(self, direction, amount, at=None):
        if at is not None:
            self._point(at)
        self.hands.scroll(direction, amount, at=at)

    def key(self, combo):
        from r10.input import InputError
        if combo not in self.KEYS:
            raise InputError(f"試験用コピーの外へ働くキーは送れません: {combo}")
        self.hands.key(combo)

    def drag(self, *_args, **_kwargs):
        from r10.input import InputError
        raise InputError("試験用コピーではドラッグを受け取りません")

    def type_text(self, text):
        self.hands.type_text(text)

    def paste(self, text):
        self.hands.paste(text)


def run_case(case, backend, loadset, folder, *, variant=False, desktop=False,
             memory_seed=None, sample=lambda: {}, brain_factory=Brain,
             agent_factory=Agent, interventions=()):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    sandbox = Sandbox(case, variant=variant)
    memory_folder = folder / "memory"
    if memory_seed:
        shutil.copytree(memory_seed, memory_folder)
    memory = Memory(memory_folder)
    traced = TraceBackend(backend, folder, sample)
    brain = brain_factory(traced)
    app = None
    hands = ModelHands(sandbox)
    eyes = lambda: Frame(sandbox.render())
    pending = [dict(item) for item in interventions]
    def remarks():
        # 2026-10-06、訂正の試験で窓口の読み取り回数や正解状態を発火条件にしない。
        # 両Agentへ同じ実操作数で、人の原文だけを渡す。
        due = [item for item in pending if len(hands.actions) >= item["after_actions"]]
        for item in due:
            pending.remove(item)
        return [item["text"] for item in due]
    window = BenchWindow(case.seconds, stopped=lambda: bool(app and app.closed), remarks=remarks)
    initial = sandbox.achieved()
    result = []
    start = time.perf_counter()
    try:
        if desktop:
            from r10.input import Hands
            app = DesktopApp(sandbox)
            hands = BoundedHands(Hands(guard=app.guard), app.origin, (sandbox.width, sandbox.height))
            eyes = app.capture
        pointer = loadset.pointer(brain)
        agent = agent_factory(brain=brain, pointer=pointer, memory=memory, window=window,
                      eyes=eyes, hands=hands, max_steps=case.limit, finished_margin=loadset.finished_margin,
                      settle=0.3 if desktop else 0, sleep=time.sleep if desktop else lambda _: None)
        eyes().image.save(folder / "initial.png")
        def work():
            result.append(agent.run(case.request))
        if app:
            worker = threading.Thread(target=work)
            worker.start()
            app.wait(worker)
            worker.join()
        else:
            work()
        row = evaluate(result[0], sandbox, window, hands.actions,
                       time.perf_counter() - start, initial)
        row["effective_request"] = getattr(result[0], "request", "")
    except Exception as exc:
        row = evaluate(Done("error", f"測定側で停止: {type(exc).__name__}: {exc}", 0, "", []),
                       sandbox, window, hands.actions, time.perf_counter() - start, initial)
        row["measurement_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if app and not app.closed:
            try:
                eyes().image.save(folder / "final-desktop.png")
            except Exception:
                pass  # 前面を失ったら、他の窓の写しを残さない。
            app.close()
    row.update(case=case.id, request=case.request, variant=variant,
               mode="desktop-copy" if desktop else "model-copy", version=VERSION,
               brain_policy=brain_factory.__name__,
               agent_policy=agent_factory.__name__, interventions=list(interventions),
               memory_seed=str(memory_seed) if memory_seed else None,
               memory_seed_sha256=memory_digest(memory_seed) if memory_seed else None,
               memory_seed_tree_sha256=digest(Path(memory_seed) / "tree.json") if memory_seed else None,
               resources=sample(), model=backend.describe())
    sandbox.render().save(folder / "final.png")
    dump(folder / "result.json", row)
    return row


def write_report(folder):
    folder = Path(folder)
    rows = []
    for path in sorted(folder.glob("*/result.json")):
        rows.append((path.parent.name, json.loads(path.read_text(encoding="utf-8"))))
    body = ["<!doctype html><meta charset=utf-8><title>R10 連続作業の測定</title>",
            "<style>body{font-family:sans-serif;margin:2em}td,th{padding:.5em;border:1px solid #ccc}table{border-collapse:collapse}</style>",
            "<h1>R10 連続作業の測定</h1><p>試験用コピーの結果。実業務・声・ペットの会話UIの合格とは区別する。</p>",
            "<table><tr><th>試行</th><th>方法</th><th>結果</th><th>秒</th><th>実操作</th><th>判断</th><th>修正の相談</th></tr>"]
    for name, row in rows:
        body.append(f'<tr><td><a href="{html.escape(name)}/result.json">{html.escape(name)}</a></td>'
                    f'<td>{html.escape(row["mode"])}</td><td>{html.escape(row["status"])}</td>'
                    f'<td>{row["seconds"]:.2f}</td><td>{row["actual_actions"]}</td>'
                    f'<td>{row["decision_iterations"]}</td><td>{row["correction_requests"]}</td></tr>')
    body.append("</table><p>失敗・停止・時間切れも含む。相談回数は、人が実際に修正した回数とは異なる。</p>")
    planned = None
    if (folder / "run.json").is_file():
        run = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        planned = len(run["cases"]) * run["repeats"]
    body.append(f"<p>記録 {len(rows)} / 予定 {planned if planned is not None else '不明'} 試行。</p>")
    body.append("<p>false_doneは、独立した達成条件が未成立なのにAgentがdoneで終了した記録です。"
                "失敗と報告しながらdoneで終わった場合も含みます。</p>")
    (folder / "report.html").write_text("\n".join(body), encoding="utf-8")
    dump(folder / "summary.json", {"n": len(rows), "planned": planned,
                                  "achieved": sum(r["achieved"] for _, r in rows),
                                  "completed": sum(r["status"] == "achieved" and r["claimed_done"] for _, r in rows),
                                  "false_done": sum(r["status"] == "false_done" for _, r in rows),
                                  "seconds_all_trials": [r["seconds"] for _, r in rows],
                                  "results": [{"trial": n, **r} for n, r in rows]})
    return folder / "report.html"


def write_compare(root):
    """条件の違いを見えるまま並べる。別モード・別記憶をひとまとめにしない。"""
    root = Path(root)
    if not root.is_dir():
        raise ValueError("比較する測定フォルダがありません")
    body = ["<!doctype html><meta charset=utf-8><title>R10 連続作業の比較</title>",
            "<style>body{font-family:sans-serif;margin:2em}table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.5em}</style>",
            "<h1>連続作業の比較</h1><p>試験用コピー。実業務の成功率ではありません。すべての試行の時間を載せます。</p>",
            "<table><tr><th>測定</th><th>扱い</th><th>記録/予定</th><th>環境</th><th>配置</th><th>記憶</th><th>ケース</th><th>完遂</th><th>未達のdone終了</th><th>秒（全試行）</th><th>確認/質問</th></tr>"]
    for path in sorted(root.rglob("run.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        write_report(path.parent)
        rows = json.loads((path.parent / "summary.json").read_text(encoding="utf-8"))["results"]
        for case in sorted({r["case"] for r in rows}):
            subset = [r for r in rows if r["case"] == case]
            link = (path.parent / "report.html").relative_to(root).as_posix()
            cells = [f'<a href="{html.escape(link)}">{html.escape(run["label"])}</a>',
                     html.escape(run.get("evaluation_status", "通常測定")),
                     f'{len(rows)}/{len(run["cases"]) * run["repeats"]}',
                     html.escape(run["mode"]), "変形" if run["variant"] else "標準",
                     ("模擬教示" if (run.get("memory_seed_teaching") or {}).get("source") == "simulated"
                      else "記憶の元あり") if run["memory_seed"] else "教示なし", html.escape(case),
                     f'{sum(r["status"] == "achieved" and r["claimed_done"] for r in subset)}/{len(subset)}',
                     str(sum(r["status"] == "false_done" for r in subset)),
                     ", ".join(f'{r["seconds"]:.2f}' for r in subset),
                     ", ".join(str(r["correction_requests"]) for r in subset)]
            body.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
    body.append("</table><p>完遂＝達成条件が成立し、R10も完了して終了。未達のdone終了には、"
                "失敗と報告しながらdoneで終わった場合も含みます。確認/質問は記録されたイベント数で、"
                "実際の人の介入回数ではありません。pilotは採用判断に使いません。</p>")
    (root / "compare.html").write_text("\n".join(body), encoding="utf-8")
    return root / "compare.html"


def teach(case_id, folder, target=""):
    """模擬教示を既存の _learn に通す。利用者が教えた実測とは区別する。"""
    case = next(c for c in CASES if c.id == case_id)
    sandbox = Sandbox(case)
    controls = {"row": "day:10/2", "search": "file:請求書_2026_09", "draft": "input"}
    names = {"row": "10/2の行の右側にある「詳細」リンク", "search": "請求書_2026_09",
             "draft": "備考欄"}
    if case_id == "search":
        sandbox.scroll("down", 7)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    memory = Memory(folder)
    a, b, c, d = sandbox.controls()[controls[case_id]]
    point = ((a + c) // 2, (b + d) // 2)
    name = target or names[case_id]
    agent = Agent(brain=None, pointer=None, memory=memory, window=None, eyes=None, hands=None)
    agent._learn(Frame(sandbox.render()), point, name, "loopbench-simulated-teaching", TAUGHT)
    dump(folder / "teaching.json", {"source": "simulated", "case": case_id,
                                   "target": name, "point": point,
                                   "note": "試験側が一度教えた場所。実際の人による教示ではない"})
    return folder


def validate_resume(previous, current):
    keys = ("version", "host", "loadset", "model", "mode", "cases", "repeats", "variant", "memory_seed",
            "memory_seed_sha256", "memory_seed_teaching", "consultation_policy", "command")
    for key in keys:
        if previous.get(key) != current.get(key):
            raise ValueError(f"再開条件が変わっています: {key}")
    # 計測の書式は足せても、判断・画面・操作が変われば同じ測定には混ぜない。
    for name in ("loop/agent.py", "loop/brain.py", "loop/pointer.py", "loadsets.py", "loopbench_app.py"):
        if previous.get("source_sha256", {}).get(name) != current["source_sha256"][name]:
            raise ValueError(f"再開時に振る舞いのコードが変わっています: {name}")


def measure(args):
    from r10.loadsets import find
    from r10.judge.server import find_exe, listener
    chosen = [c for c in CASES if args.case in ("all", c.id)]
    if not chosen or args.repeats < 1:
        raise ValueError("問題と反復回数を確認してください")
    loadset = find(args.loadset, args.workspace)
    if loadset is None or loadset.backend != "llama":
        raise ValueError("連続作業は文章を書けるllamaのロードセットを指定してください")
    model = loadset.resolve()
    if model is None:
        raise ValueError("ロードセットのモデルが見つかりません")
    folder = Path(args.output or Path(args.workspace) / "runs" / "loopbench" /
                  (datetime.now().strftime("%Y%m%d-%H%M%S") + "_" + args.label))
    if args.resume and not (folder / "run.json").is_file():
        raise ValueError("再開する測定の run.json がありません")
    folder.mkdir(parents=True, exist_ok=args.resume)
    seed = Path(args.memory_seed).resolve() if args.memory_seed else None
    if seed and (not seed.is_dir() or seed == folder.resolve() or folder.resolve().is_relative_to(seed)):
        raise ValueError("記憶の元は測定先と別のフォルダを指定してください")
    server = loadset.server(model, args.url)
    # 2026-10-06、普段の頭の起動設定や別プロセスを測定が変えないよう専用ポートを使う。
    if listener(server.port())[0]:
        raise ValueError(f"測定用ポート {server.port()} は使用中です。別の --url を指定してください")
    source_files = ("loop/agent.py", "loop/brain.py", "loop/pointer.py", "loadsets.py", "loopbench.py", "loopbench_app.py")
    source_hashes = {name: digest(Path(__file__).parent / name) for name in source_files}
    # 並べて置いた llama.cpp で動くロードセット（D-095）は、その実行ファイルを控える
    exe_folder = [loadset.llama_dir] if getattr(loadset, "llama_dir", "") else []
    provenance = {"version": VERSION, "label": args.label, "host": platform.node(),
                  "platform": platform.platform(), "loadset": loadset.as_json(),
                  "model": str(model.path), "mode": "desktop-copy" if args.desktop else "model-copy",
                  "cases": [asdict(c) for c in chosen], "repeats": args.repeats,
                  "variant": args.variant, "memory_seed": str(seed) if seed else None,
                  "memory_seed_sha256": memory_digest(seed) if seed else None,
                  "consultation_policy": "人の返答が必要なら答えず停止",
                  "automatic_dream": False, "source_sha256": source_hashes,
                  "memory_seed_teaching": json.loads((seed / "teaching.json").read_text(encoding="utf-8"))
                  if seed and (seed / "teaching.json").is_file() else None,
                  "command": server.command(find_exe(*exe_folder), model),
                  "started": datetime.now().astimezone().isoformat(), "resources_before": resources()}
    if args.resume:
        previous = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        validate_resume(previous, provenance)
        provenance = previous
    attempt = {"started": datetime.now().astimezone().isoformat(), "source_sha256": source_hashes}
    provenance.setdefault("attempts", []).append(attempt)
    snapshot = folder / "source" / str(len(provenance["attempts"]))
    for name in source_files:
        target = snapshot / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(__file__).parent / name, target)
    dump(folder / "run.json", provenance)
    try:
        backend = server.ensure(log=lambda s: print(s, flush=True))
        sample = lambda: resources(server.process.pid if server.process else 0)
        for repeat in range(1, args.repeats + 1):
            for case in chosen:
                trial = folder / f"{repeat:02}-{case.id}"
                if (trial / "result.json").is_file():
                    print(f"{case.id} {repeat}/{args.repeats} 記録済み（失敗も上書きしません）", flush=True)
                    continue
                if trial.exists():
                    archive = trial.with_name(trial.name + "-interrupted-" + str(time.time_ns()))
                    if trial.resolve().parent != folder.resolve() or archive.resolve().parent != folder.resolve():
                        raise ValueError("途中の記録を測定フォルダの外へ移しません")
                    trial.rename(archive)
                print(f"{case.id} {repeat}/{args.repeats} 開始", flush=True)
                row = run_case(case, backend, loadset, trial,
                               variant=args.variant, desktop=args.desktop,
                               memory_seed=seed, sample=sample)
                print(f'{case.id}: {row["status"]} {row["seconds"]:.2f}s '
                      f'操作{row["actual_actions"]} 判断{row["decision_iterations"]} '
                      f'相談{row["correction_requests"]}', flush=True)
                write_report(folder)
                if row["status"] == "error":
                    provenance["run_error"] = row["report"]
                    return 1
        return 0
    except Exception as exc:
        provenance["run_error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        server.stop()
        provenance.update(ended=datetime.now().astimezone().isoformat(), resources_after=resources())
        attempt.update(ended=provenance["ended"], resources_after=provenance["resources_after"])
        dump(folder / "run.json", provenance)
        print(write_report(folder), flush=True)
        write_compare(folder.parent)
