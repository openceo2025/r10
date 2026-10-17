"""2026-10-05、置き換え前に測るため、ペットの設定を保存せず専用ポートで動かす。"""
from __future__ import annotations

import argparse
from dataclasses import replace
import io
import json
import wave
from pathlib import Path

import numpy as np

from r10 import clickbench as cb
from r10.loadsets import load_all
from probe import resources


def audio(path):
    with wave.open(str(path)) as source:
        rate = source.getframerate()
        samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
        samples = samples.reshape(-1, source.getnchannels()).mean(axis=1)
    length = int(len(samples) * 16000 / rate)
    samples = np.interp(np.arange(length) * rate / 16000, np.arange(len(samples)), samples)
    output = io.BytesIO()
    with wave.open(output, "wb") as dest:
        dest.setnchannels(1)
        dest.setsampwidth(2)
        dest.setframerate(16000)
        dest.writeframes(samples.astype("<i2").tobytes())
    return output.getvalue()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--loadset", default="jev-omni-q4-marks")
    parser.add_argument("--only", choices=["stage0", "revive", "talk", "done", "point"], required=True)
    parser.add_argument("--quant", choices=["q4", "q6"], default="q4")
    parser.add_argument("--small-batch", action="store_true")
    parser.add_argument("--fine", action="store_true")
    parser.add_argument("--resume", type=Path)
    args = parser.parse_args()
    ls = next(ls for ls in load_all() if ls.id == args.loadset)
    if args.quant == "q6":
        ls = replace(ls, id=ls.id.replace("q4", "q6"), name=ls.name.replace("Q4", "Q6"),
                     model="Jev-Omni-Q6_K")
    if args.small_batch:
        ls = replace(ls, id=ls.id + "-small-batch", name=ls.name + "・小バッチ",
                     ubatch=1024, batch=2048,
                     extra=("--parallel", "1", "--cache-ram", "0", "--fit-target", "2048"))
    if args.fine:
        if ls.pointing != "quarters":
            raise ValueError("--fine は4分割のロードセットに使ってください")
        ls = replace(ls, id=ls.id + "-fine", name=ls.name + "・10段", pointing="quarters-fine")
    model = ls.resolve()
    if model is None:
        raise RuntimeError("指定したモデルがありません")
    server = ls.server(model, "http://127.0.0.1:8097")
    backend = server.ensure(log=lambda s: print(s, flush=True))
    from r10.judge.server import listener
    pid = listener(8097)[0]
    backend.resources = lambda: resources(listener(8097)[0])
    from r10.loop.brain import Brain
    brain = Brain(backend)
    output = Path("runs/jev-omni")
    output.mkdir(parents=True, exist_ok=True)
    if args.only == "revive":
        import subprocess
        import time
        before = backend.decide("The meeting starts at 10 AM. It is now 9 AM. Has it started?", ["Yes", "No"])
        before_resources = backend.resources()
        # 2026-10-05、専用ポートで自分が起こしたプロセスだけを落とす。D-075と同じ問いを再送する。
        assert listener(8097) == (pid, "llama-server.exe")
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], check=True, capture_output=True)
        start = time.perf_counter()
        after = backend.decide("The meeting starts at 10 AM. It is now 9 AM. Has it started?", ["Yes", "No"])
        row = {"before": before, "after": after, "sec": time.perf_counter()-start,
               "old_pid": pid, "new_pid": listener(8097)[0],
               "decisions": list(backend.trace), "before_resources": before_resources,
               "after_resources": backend.resources(), "loadset": ls.as_json()}
        (output / "revive.json").write_text(json.dumps(row, indent=2), encoding="utf-8")
        print(row, flush=True)
        return
    if args.only == "stage0":
        from r10.judge.choice import Judge
        judge = Judge(backend)
        rows = []
        def ask(name, question, options, **media):
            decision = judge.choose(question, options, allow_ask=False, **media)
            row = {"case": name, **backend.last_decision, "latency_ms": decision.latency_ms,
                   "resources": backend.resources()}
            rows.append(row)
            (output / "stage0-extra.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(row, ensure_ascii=False), flush=True)
        cases = cb.load_done()
        case = next(c for c in cases if c.done)
        wrong = next(c for c in cases if c.page != case.page)
        question = (f"［頼まれたこと］{case.say}\n［ここまでにしたこと］\n"
                    + "\n".join(case.history)
                    + "\n画像はいまの画面です。頼まれたことは、もう済んでいますか。")
        for name, path in [("correct-screen", case.image), ("wrong-screen", wrong.image), ("correct-screen-repeat", case.image)]:
            ask(name, question, ["もう済んでいる", "まだ済んでいない"], images=[path.read_bytes()])
        voice = audio(output / "stage0/voice.wav")
        with wave.open(io.BytesIO(voice)) as source:
            samples = source.getnframes()
        silence = io.BytesIO()
        with wave.open(silence, "wb") as dest:
            dest.setnchannels(1); dest.setsampwidth(2); dest.setframerate(16000)
            dest.writeframes(bytes(samples * 2))
        try:
            for name, wav in [("voice", voice), ("silence", silence.getvalue()), ("voice-repeat", voice)]:
                ask(name, "What do you hear?", ["A person speaking", "Silence"], audio=[wav])
        except Exception as exc:
            rows.append({"case": "audio-error", "error": str(exc)})
            (output / "stage0-extra.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        return
    with (output / f"{ls.id}-{args.only}-progress.jsonl").open("w", encoding="utf-8") as sink:
        def progress(n, total, row):
            sink.write(json.dumps(row, ensure_ascii=False) + "\n"); sink.flush()
            print(f"{n}/{total} {row.get('id', row.get('page'))}: {'○' if row['hit'] else '×'} {row['sec']}秒", flush=True)
        if args.resume:
            from datetime import datetime
            if args.only != "point":
                raise ValueError("再開は指す力の測定だけです")
            saved = json.loads((args.resume / "result.json").read_text(encoding="utf-8"))
            meta = saved["meta"]
            if meta["loadset"] != ls.as_json():
                raise ValueError("再開する測定とロードセットが違います")
            previous = [json.loads(line) for line in (args.resume / "records.jsonl").read_text(encoding="utf-8").splitlines()]
            failed = next((i for i, row in enumerate(previous) if row.get("error")), len(previous))
            items, _ = cb.load(cb.STANDARD)
            fresh = cb.run(brain, ls.pointer(brain), items[failed:], [], progress=progress)
            # 2026-10-05、129問目だけ接続が切れた。再試行前の時間も残し、成功だけの速さにしない。
            if failed < len(previous) and fresh:
                fresh[0]["retry_attempts"] = previous[failed:]
                fresh[0]["sec"] = round(fresh[0]["sec"] + previous[failed]["sec"], 3)
            records = previous[:failed] + fresh
            meta.update(finished=datetime.now().isoformat(timespec="seconds"),
                        complete=len(records) == len(items) and not any(r.get("error") for r in records),
                        resumed_from=str(args.resume))
            result = cb.save(records, meta)
        else:
            result = cb.measure(ls, brain=brain, which=cb.STANDARD, only=args.only,
                                progress=progress)
    print(result, flush=True)


if __name__ == "__main__":
    main()
