"""The command line.

``scan`` is the most important command here even though it does the least: its
output is what the scenario author pastes into the chat so the model can see
what is actually on screen instead of guessing at labels.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from r10 import ocr as ocr_module
from r10.engine import (
    Runner,
    ScenarioError,
    Status,
    default_ask,
    default_confirm,
    flatten,
    load_scenario,
    validate,
)
from r10.input import Hands
from r10.layout import section_region
from r10.screen import Eyes, capture, ensure_dpi_aware
from r10.types import FULL_SCREEN, Region, Screen


def _stdout_utf8() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # pragma: no cover - very old shells
        pass


def _build_eyes(args: argparse.Namespace) -> Eyes:
    if getattr(args, "replay", None):
        engine: Any = ocr_module.Replay.from_file(args.replay)
    else:
        engine = ocr_module.select(getattr(args, "ocr", None))
    return Eyes(engine)


def _target_window(title: str | None, *, activate: bool = False,
                   front: bool = True) -> Any:
    """``--window`` の窓。**前面にあって、1 つに決まる窓だけ。**

    撮るのは窓そのものではなく、その矩形に見えている画面の画素。覆われていると
    手前の別の窓を読む（2026-11-06: 「Home / X」を指定して ChatGPT の画面を
    読み、成功として返した）。前面になければ止める。前に出すのは ``--activate``
    を付けたときだけ——人が使っている PC の前面を黙って奪わない（P2）。
    """
    if not title:
        return None
    from r10 import window as win

    matches = win.match_windows(title)
    if not matches:
        titles = "\n".join(f"    「{w.title}」" for w in win.list_windows()[:15])
        raise SystemExit(
            f"ウィンドウ「{title}」が見つかりません。開いているもの:\n{titles}"
        )
    # 最小化した窓（幅が狭い）は、ほかに候補があれば数えない
    shown = [w for w in matches if w.rect[2] - w.rect[0] >= 300] or matches
    if len(shown) > 1:
        names = "\n".join(f"    「{w.title}」[{w.process}]" for w in shown[:8])
        raise SystemExit(
            f"「{title}」に合う窓が {len(shown)} 個あり、どれを読むか決められません:\n"
            f"{names}\n  もっと具体的な題名で指定してください")
    info = shown[0]
    if activate:
        info = win.activate(info)
    if front:
        _require_front(info)
    return info


def _require_front(info: Any) -> None:
    from r10 import window as win

    current = win.foreground_handle()
    if current == info.handle:
        return
    raise SystemExit(
        f"ウィンドウ「{info.title}」が前面にありません"
        f"（いま前面: 「{win.title_of(current) or '不明'}」）。\n"
        "  覆われた窓の範囲を撮ると、手前の別の窓を読んでしまうので止めました。\n"
        "  前に出してから読むときは --activate を付けてください"
        "（人の使っている前面を奪うので、P2 で手が止まっているのを確かめてから）")


def _still_front(info: Any) -> None:
    """撮ったあとも同じ窓が前面か。撮っている間に入れ替わった画は使わない。"""
    if info is None:
        return
    from r10 import window as win

    current = win.foreground_handle()
    if current == info.handle:
        return
    raise SystemExit(
        f"撮っている間に前面が「{win.title_of(current) or '不明'}」に変わりました。"
        "この画は使いません。もう一度読んでください")


# ---------------------------------------------------------------------------
# scan
# ---------------------------------------------------------------------------


def render_scan(screen: Screen, region: Region | None = None) -> str:
    """Group boxes into rows and print them with coordinates.

    Rows rather than a flat list, because the structure is most of the
    information: a reader can see which labels share a line and therefore which
    ``in_row`` / ``column`` pairs are available.
    """
    view = screen.within(region) if region else screen
    lines = [
        f"# r10 scan  —  {len(view.boxes)} 個の文字列 / エンジン {screen.source}",
        f"# 範囲: {region.label if region else '画面全体'}",
        "",
    ]
    for row in view.rows():
        lines.append(f"y={row.cy:<5} " + "  |  ".join(f"{b.text} @{b.x},{b.cx}" for b in row))
    return "\n".join(lines)


def cmd_scan(args: argparse.Namespace) -> int:
    eyes = _build_eyes(args)
    # 記録した OCR を読み直すときは画面を撮らないので、前面は問わない
    live = not getattr(args, "replay", None)
    target = _target_window(args.window, activate=args.activate, front=live)
    region = target.region if target else None
    screen = eyes.look(region)
    if live:
        _still_front(target)
    scope: Region | None = region
    if args.section:
        found, hit = section_region(screen, args.section, region=region or FULL_SCREEN)
        if found is None:
            print(f"節「{args.section}」が見つかりません（{hit.status.value}）")
            return 2
        scope = found
    from r10.window import render_windows

    text = render_windows() + "\n\n" + render_scan(screen, scope)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"{args.out} に書き出しました（{len(screen.boxes)} 件）")
    else:
        print(text)
    return 0


def cmd_shot(args: argparse.Namespace) -> int:
    target = _target_window(args.window, activate=args.activate)
    frame = capture(target.region if target else None)
    _still_front(target)
    out = Path(args.out or "r10-shot.png")
    frame.image.save(out)
    print(f"{out} ({frame.width}x{frame.height}) を保存しました")
    return 0


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace) -> int:
    from r10 import needs

    print("r10 doctor")
    gaps = needs.missing()
    if gaps:
        print("  足りないもの   : " + "、".join(g.package for g in gaps))
        print(f"    → {needs.INSTALL}")
    else:
        print("  必要なもの     : 揃っています")
    print(f"  DPI awareness : {ensure_dpi_aware()}")

    try:
        frame = capture()
        print(f"  画面取得       : OK  {frame.width}x{frame.height} at {frame.origin}")
    except Exception as exc:
        print(f"  画面取得       : NG  {exc}")

    print("  OCR エンジン:")
    usable_any = False
    for info in ocr_module.available_engines():
        mark = "OK " if info.usable else "NG "
        usable_any = usable_any or info.usable
        print(f"    {mark}{info.name:8} {info.detail}")
    if not usable_any:
        print("    → 使える OCR がありません。日本語では Windows OCR を推奨します")

    # 判定器（SLM）。**使えなくても doctor は失敗にしない**——印を付けた
    # 場所でしか呼ばれないので、使わない木なら要らない（D-042）。
    print("  判定器（SLM）:")
    from r10.judge.server import Server, find_exe, find_models

    server = Server()
    usable, detail = server.client().available()
    print(f"    {'OK ' if usable else '－ '}{detail}")
    if not usable:
        exe = find_exe()
        print(f"       llama-server : {exe or '見つかりません'}")
        seeing = [m for m in find_models() if m.sees]
        print("       モデル       : "
              + (seeing[0].name if seeing else "目と耳を持つものが見つかりません"))
        print("       → 判断の印（judge:）を使うときだけ要ります。"
              "使うなら r10 judge で確かめてください")

    try:
        from r10 import audio

        mic = audio.Microphone()
        print(f"  マイク         : OK  {mic.available()[1]}")
        if mic.backend.name == "mci":
            print("       ⚠ 8bit でしか録れないことがあり、声がモデルに届きにくくなります"
                  "（D-053）\n"
                  "         pip install sounddevice で 16bit になります")
    except Exception as exc:
        print(f"  マイク         : －  {exc}".splitlines()[0])

    print("  r10 コマンド   : " + where_r10())

    try:
        from r10 import window as win

        windows = win.list_windows()
        print(f"  ウィンドウ     : {len(windows)} 個")
        for w in windows[:8]:
            print(f"      「{w.title}」")
    except Exception as exc:
        print(f"  ウィンドウ     : NG  {exc}")
    return 0 if usable_any else 1


def script_dirs() -> list[Path]:
    """``r10.exe`` が置かれうる場所。ユーザー領域を先に見る。"""
    import sysconfig

    out: list[Path] = []
    for scheme in (f"{os.name}_user", sysconfig.get_default_scheme()):
        try:
            out.append(Path(sysconfig.get_path("scripts", scheme)))
        except (KeyError, ValueError):
            continue
    return out


def where_r10() -> str:
    """``r10`` と打てるか。打てないなら、**どこに在って何をすればいいか**。

    `pip install --user` で入れると、``r10.exe`` はユーザー領域の Scripts に
    置かれる。**そこが PATH に入っていないことがある**（実際に入っていな
    かった）。「r10 は認識されていません」だけでは、入っていないのか PATH の
    問題なのか分からない。
    """
    from shutil import which

    found = which("r10")
    if found:
        return f"OK  {found}"
    for folder in script_dirs():
        exe = folder / ("r10.exe" if os.name == "nt" else "r10")
        if exe.exists():
            return ("－  入っていますが PATH にありません\n"
                    f"       {exe}\n"
                    "       すぐ使うなら: python -m r10.cli <コマンド>\n"
                    "       短く打ちたいなら、この 1 行のあと開き直してください:\n"
                    f'       setx PATH "%PATH%;{folder}"')
    return ('－  入っていません（python -m r10.cli で同じことができます）\n'
            '       入れるなら: pip install -e .')


# ---------------------------------------------------------------------------
# judge
# ---------------------------------------------------------------------------


def cmd_judge(args: argparse.Namespace) -> int:
    """判定器に 1 回だけ聞いてみる。**入れた直後に効く確かめ方**。

        r10 judge "今日は日次処理をやる日ですか" やる やらない --look
    """
    from r10.judge import JudgeUnavailable, open_judge
    from r10.judge.marks import to_png

    try:
        judge = open_judge(log=lambda m: print(f"  {m}"))
    except JudgeUnavailable as exc:
        print(exc)
        return 1

    images: list[bytes] = []
    if args.look:
        images.append(to_png(capture().image))
        print("  いまの画面を見せます")

    decision = judge.choose(args.question, args.choices, images=images,
                            kind="r10 judge")
    print()
    if decision.ask:
        print(f"  決められませんでした: {decision.reason}")
        print(f"  人に聞くなら: {decision.question}")
    else:
        print(f"  選んだのは: 「{decision.choice}」")
    print(f"  差 {decision.margin:.2f}　{decision.latency_ms} ms　{decision.model}")
    for name, value in decision.scores.items():
        print(f"      {value:+.2f}  {name}")
    return 0


def cmd_senses(args: argparse.Namespace) -> int:
    """目と耳が本当に届いているかを、当てさせて確かめる。

    ``/props`` が vision: true と言っていても、渡した絵が着いているとは
    限らない。判定器は必ず何かを選ぶので、**届いていないことが当たり外れ
    の形でしか出てこない**（docs/DECISIONS.md D-052）。
    """
    from r10.judge import JudgeUnavailable, open_judge
    from r10.judge.selftest import check_all, report

    try:
        judge = open_judge(log=lambda m: print(f"  {m}"))
    except JudgeUnavailable as exc:
        print(exc)
        return 1
    results = check_all(judge, rounds=args.rounds)
    print()
    print(report(results))
    return 0 if all(r.ok or r.skipped for r in results) else 1


def cmd_accounts(args: argparse.Namespace) -> int:
    """つなぎ先（アカウント ↔ Chrome のプロファイル）を見る・足す・消す（D-063）。"""
    from r10 import accounts

    if args.action == "profiles":
        for profile in accounts.chrome_profiles():
            print(f"  {profile.folder:<12} {profile.name}")
        return 0
    if args.action == "add":
        account = accounts.Account(ref=args.ref, platform=args.platform, label=args.label,
                                   handle=(args.handle or "").lstrip("@"),
                                   profile=args.profile)
        try:
            accounts.add(account)
        except accounts.AccountError as exc:
            print(f"登録できません:\n{exc}")
            return 1
        print(f"登録しました: {account.choice}（{account.ref}）")
        return 0
    if args.action == "remove":
        if not accounts.remove(args.ref):
            print(f"{args.ref} は登録されていません")
            return 1
        print(f"消しました: {args.ref}")
        return 0
    mine = accounts.load()
    print(f"つなぎ先（{accounts.path()}）:")
    for account in mine:
        print(f"  {account.ref:<22} {account.platform:<8} {account.choice}  "
              f"Chrome: {account.profile}")
    if not mine:
        print("  まだありません。r10 accounts add … か、管理画面の「つなぎ先」タブで")
    return 0


def cmd_publisher(args: argparse.Namespace) -> int:
    """Publisher の受け口を確かめる。指紋の計算と、最近の依頼（D-064）。"""
    import json as json_module

    from r10.publisher import protocol
    from r10.publisher.store import Store

    if args.action == "fingerprint":
        raw = json_module.loads(Path(args.file).read_text(encoding="utf-8"))
        computed = protocol.content_fingerprint(raw.get("content") or {},
                                                raw.get("media") or [])
        given = str((raw.get("execution") or {}).get("content_fingerprint") or "")
        print(f"R10 が計算した指紋: {computed}")
        if given:
            same = given.strip().lower() in (computed, computed.removeprefix("sha256:"))
            print(f"依頼に書いてある指紋: {given}  → {'一致' if same else '不一致'}")
            return 0 if same else 1
        return 0
    for record in Store().recent(args.limit):
        error = f"  {record.error.get('code')}" if record.error else ""
        print(f"  {record.updated_at}  {record.status:<16} {record.platform}  "
              f"{record.account_ref}  {record.request_id}{error}")
    return 0


def cmd_locate(args: argparse.Namespace) -> int:
    """押す場所を、画面を 4 つに割って判定器に選ばせて探す（D-059）。

    押しはしない。見つけた点と道筋を出し、``--save`` なら道筋を描いた絵を残す。
    画像ファイルを渡せばそれで、無ければいまのメインモニタで探す。
    """
    from PIL import Image

    from r10.judge import JudgeUnavailable, open_judge
    from r10.judge.locate import available, draw_path, locate, snap

    try:
        judge = open_judge(log=lambda m: print(f"  {m}"))
    except JudgeUnavailable as exc:
        print(exc)
        return 1
    usable, why = available(judge)
    if not usable:
        print(why)
        return 1
    if args.image:
        image, origin = Image.open(args.image).convert("RGB"), (0, 0)
    else:
        frame = capture()
        image, origin = frame.image, frame.origin
    seen: list = []

    def show(step) -> None:
        seen.append(step)
        chose = step.chose + 1 if step.chose >= 0 else "どこにも無い"
        print(f"  {len(seen)} 段目: 区画 {step.region.w}×{step.region.h}px → {chose}"
              f"（差 {step.margin:.2f}）")

    found = locate(judge, image, args.target, origin=origin, on_step=show)
    try:
        from r10 import ocr as ocr_module

        engine = ocr_module.select("windows")
    except Exception:  # noqa: BLE001 - OCR が無ければ判定器だけの答
        engine = None
    found = snap(found, image, args.target, engine, origin=origin)
    print()
    print(found.describe())
    if args.save:
        draw_path(image, found, origin).save(args.save)
        print(f"道筋を描いた絵: {args.save}")
    return 0 if found.sure else 1


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def _parse_inputs(pairs: Sequence[str] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep:
            raise SystemExit(f"--input は key=value の形です: {pair!r}")
        out[key.strip()] = value
    return out


_MARK = {
    Status.OK: "✓",
    Status.FAILED: "✗",
    Status.SKIPPED: "·",
    Status.UNCHECKED: "?",
}


def cmd_run(args: argparse.Namespace) -> int:
    try:
        scenario = load_scenario(args.scenario)
        steps = flatten(scenario)
    except ScenarioError as exc:
        print(f"✗ {exc}")
        return 2

    diagnostics = validate(scenario, steps)
    errors = [d for d in diagnostics if d.severity == "error"]
    if diagnostics:
        print("静的チェック:")
        for d in diagnostics:
            print(d)
        print()
    if errors:
        print("エラーがあるため実行しません。")
        return 2
    if args.check:
        print("静的チェックのみ実行しました。")
        return 0

    if not args.ocr:
        # スキルの options.ocr に従う（Publisher や管理画面から走らせたときと同じ目）
        args.ocr = scenario.options.get("ocr")
    eyes = _build_eyes(args)
    hands = Hands(dry=args.dry)
    runner = Runner(
        eyes,
        hands,
        dry=args.dry,
        step_mode=args.step,
        assume_yes=args.yes,
        confirm=default_confirm,
        ask=default_ask,
        log=print,
        activate_windows=not args.dry,
    )

    mode = "dry（操作しません）" if args.dry else "実行"
    print(f"── {scenario.title} [{mode}] ──")
    result = runner.run(scenario, _parse_inputs(args.input))

    print()
    print("結果:")
    for outcome in result.outcomes:
        mark = _MARK[outcome.status]
        head = outcome.detail.splitlines()[0] if outcome.detail else ""
        print(f"  {mark} {outcome.step.label}  {head}")

    if result.outputs:
        print()
        print("outputs:")
        print(json.dumps(result.outputs, ensure_ascii=False, indent=2))

    if args.dry:
        unchecked = [o for o in result.outcomes if o.status is Status.UNCHECKED]
        print()
        print(
            f"dry 判定: 解決 {sum(1 for o in result.outcomes if o.status is Status.OK)} / "
            f"未検証 {len(unchecked)} / 全 {len(result.outcomes)}"
        )
        print(
            "  未検証は、クリックしていないため画面がそこまで進んでいないという意味です。"
        )
        return 0 if result.ok else 1

    print()
    print("成功" if result.ok else "失敗")
    return 0 if result.ok else 1


# ---------------------------------------------------------------------------


def cmd_studio(args: argparse.Namespace) -> int:
    from r10.studio.app import main as studio_main

    return studio_main([args.workspace])


def cmd_pet(args: argparse.Namespace) -> int:
    from r10.pet.app import main as pet_main

    return pet_main([args.workspace])


def cmd_dream(args: argparse.Namespace) -> int:
    """日誌を読み返して知識の木を書き直す（ペットの「夢を見る」と同じ）。"""
    from pathlib import Path

    from r10.judge import open_judge
    from r10.loop.dream import dream, seed_from_old
    from r10.loop.memory import Memory

    memory = Memory(Path(args.workspace) / "memory")
    if args.seed:
        print(f"前の R10 のスキル {seed_from_old(memory, args.workspace)} 個を記憶に入れました")
    if args.show:
        print(memory.tree().render(budget=200_000))
        return 0
    judge = open_judge(log=print)
    got = dream(memory, judge.backend)
    print(got.describe())
    for line in got.changes:
        print(f"  ・{line}")
    for line in got.skipped:
        print(f"  （捨てた指示）{line}")
    return 0


def cmd_loadsets(args: argparse.Namespace) -> int:
    """ロードセット（モデルと読み込み方の組）の一覧。この PC で使えるかも出す。"""
    from r10 import loadsets
    from r10.judge.server import find_models

    models = find_models()
    for ls in loadsets.load_all(args.workspace):
        model = ls.resolve(models)
        mark = "○" if model else "×"
        print(f"{mark} {ls.id:<22} {ls.name}")
        print(f"    {ls.describe()}")
        print(f"    モデル: {model.path.name if model else f'（{ls.model_label} が見つかりません）'}")
        if ls.note:
            print(f"    {ls.note}")
    return 0


def cmd_clickbench(args: argparse.Namespace) -> int:
    """クリック性能テスト（D-073・D-074）。"""
    from r10 import clickbench, loadsets

    if args.action == "build":
        base = clickbench.POSTING_BENCH if args.set == clickbench.POSTING else None
        print(f"{args.set if base else '標準'}の画面を描きました: {clickbench.build(base=base)}")
        return 0
    if args.action == "scoreboard":
        path = clickbench.write_scoreboard()  # モデルごとに 1 行、速さと正確さだけ（D-095）
        print(clickbench.scoreboard_text())
        print(path)
        if not args.no_open:
            clickbench.open_page(path)
        return 0
    if args.action == "report":
        clickbench.write_index()
        path = clickbench.write_compare()  # ロードセットを横並びで比べる表
        print(path)
        if not args.no_open:
            clickbench.open_page(path)  # .html の関連付けではなく、ブラウザで開く
        return 0
    chosen = loadsets.load_all(args.workspace)
    posting = args.set in (clickbench.POSTING, clickbench.POSTED)
    if args.loadset == clickbench.OCR:
        if not posting:
            print("✗ 文字読み取りで測れるのは --set 投稿の画面 だけです")
            return 2
        chosen = [clickbench.ocr_loadset()]
    elif args.loadset != "all":
        chosen = [ls for ls in chosen if ls.id == args.loadset]
        if not chosen:
            print(f"✗ ロードセット「{args.loadset}」がありません（python -m r10.cli loadsets）")
            return 2
    else:
        chosen = [ls for ls in chosen if ls.resolve()]
    only = "done" if args.only_done else (args.only or "")
    for ls in chosen:
        total = clickbench.count(args.quick, only, writes=ls.backend == "llama") \
            if not posting else len(clickbench.load(args.set)[0][::4 if args.quick else 1])
        if not total:
            print("✗ 問題がありません（済んだかの見分けは python -m r10.cli clickbench build の"
                  "あとで測れます）")
            return 2
        part = {"done": "・済んだかの見分けだけ", "talk": "・話しかけの振り分けだけ",
                "point": "・指す力だけ"}.get(only, "")
        print(f"── {ls.name}（{total} 問{'・手早く' if args.quick else ''}{part}）")

        def progress(n, all_, record):
            mark = "○" if record["hit"] else "×"
            if record["type"] == "talk":
                name = f"話/{record['say']} → {record['choice']}（{record['margin']:.2f}）"
            else:
                name = f"{record['page']}/{record.get('id') or record.get('say')}"
            print(f"  {n:>3}/{all_} {mark} {name}  {record['sec']}s", flush=True)

        folder = clickbench.measure(ls, quick_only=args.quick, which=args.set, only=only,
                                    progress=progress)
        summary = json.loads((folder / "result.json").read_text(encoding="utf-8"))["summary"]
        for name in clickbench.SETS:
            score = summary.get(name, {})
            if score:
                print(f"  指す力（{name}）: {score.get('hits')}/{score.get('n')}"
                      f"　1 か所 {score.get('sec_mean')} 秒")
        done = summary.get("済んだか", {})
        if done:
            print(f"  済んだかの見分け: {done.get('hits')}/{done.get('n')}"
                  f"　終わりどきの基準 {done.get('recommended')}")
        talk = summary.get(clickbench.TALK_KEY, {})
        if talk:
            print(f"  話しかけの振り分け: {talk.get('hits')}/{talk.get('n')}"
                  f"　迷わずに取り違えた {talk.get('wrong_sure')}・迷った {talk.get('unsure')}")
        print(f"  → {folder / 'report.html'}")
    return 0


def cmd_clickmodel(args: argparse.Namespace) -> int:
    """毎日の投稿で、押す場所をモデルに言わせるか（D-095）。"""
    from dataclasses import replace

    from r10 import aim, clickbench, loadsets

    settings = aim.AimSettings.load()
    if args.mode or args.loadset:
        loadset = loadsets.find(args.loadset or settings.loadset, args.workspace)
        if loadset is None:
            print(f"✗ ロードセット「{args.loadset}」がありません（python -m r10.cli loadsets）")
            return 2
        settings = replace(settings, mode=args.mode or settings.mode, loadset=loadset.id)
        if settings.mode == aim.LEAD and loadset.resolve() is None:
            print(f"✗ 「{loadset.name}」のモデルがこの PC に見つかりません（docs/INKLING.md）")
            return 2
        settings.save()
    does = {aim.OFF: "使わない（文字読み取りと絵の照合だけ）",
            aim.RECORD: "押すのは今までどおり。押した画面だけ残す",
            aim.LEAD: "モデルが先に指し、文字か絵で確かめて押す"}
    print(f"毎日の投稿の押す場所: {does[settings.mode]}")
    print(f"  モデル: {settings.loadset}　対象: {'・'.join(settings.elements)}")
    print(f"  設定: {aim.settings_path()}")
    kept = len(clickbench.load(clickbench.POSTED)[0])
    print(f"  ためた本番の画面: {kept} か所")
    for name, row in aim.tally(Path(args.workspace)).items():
        print(f"  {name}: 本番で {row['same']}/{row['n']} か所がいまのやり方と同じ・"
              f"1 か所 {row['sec']} 秒・モデルだけで押した {row['rescued']}")
    return 0


def cmd_loopbench(args: argparse.Namespace) -> int:
    """2026-10-06、一手の採点では分からない完遂と誤完了を別に測る（D-078）。"""
    from pathlib import Path
    from r10.judge.backend import JudgeUnavailable
    from r10.loopbench import measure, teach, write_compare, write_report

    try:
        if args.action == "report":
            if not args.output:
                raise ValueError("report には --output で測定フォルダを指定してください")
            folder = Path(args.output)
            print(write_report(folder) if (folder / "run.json").is_file() else write_compare(folder))
            return 0
        if args.action == "teach":
            if not args.output or args.case == "all":
                raise ValueError("teach は --case と新しい --output を指定してください")
            print(teach(args.case, args.output, args.teach_target))
            return 0
        return measure(args)
    except (ValueError, OSError, JudgeUnavailable) as exc:
        print(f"連続作業の測定を止めました: {exc}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="r10", description="画面の文字を読んで業務システムを操作する"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--ocr", help=f"OCR エンジン ({', '.join(ocr_module.PREFERENCE)})")
        p.add_argument("--replay", help="記録済み OCR フレーム(JSON)を使う")
        p.add_argument("--window", help="このウィンドウに範囲を限定する")

    scan = sub.add_parser("scan", help="画面の文字と座標を一覧する")
    add_common(scan)
    scan.add_argument("--section", help="この節に限定する")
    scan.add_argument("--out", help="ファイルに書き出す")
    scan.add_argument("--activate", action="store_true",
                      help="--window の窓を前に出してから読む（P2 を守る）")
    scan.set_defaults(func=cmd_scan)

    shot = sub.add_parser("shot", help="スクリーンショットを保存する")
    shot.add_argument("--window", help="このウィンドウだけ撮る")
    shot.add_argument("--out", help="保存先 (既定 r10-shot.png)")
    shot.add_argument("--activate", action="store_true",
                      help="--window の窓を前に出してから撮る（P2 を守る）")
    shot.set_defaults(func=cmd_shot)

    run = sub.add_parser("run", help="シナリオを実行する")
    add_common(run)
    run.add_argument("scenario")
    run.add_argument("--dry", action="store_true", help="操作せず解決可否だけ調べる")
    run.add_argument("--check", action="store_true", help="静的チェックだけ行う")
    run.add_argument("--step", action="store_true", help="1 ステップずつ確認する")
    run.add_argument("--yes", action="store_true", help="confirm を自動承認する")
    run.add_argument("--input", action="append", help="key=value")
    run.set_defaults(func=cmd_run)

    doctor = sub.add_parser("doctor", help="環境を自己診断する")
    doctor.set_defaults(func=cmd_doctor)

    judge = sub.add_parser("judge", help="判定器に 1 回聞いてみる")
    judge.add_argument("question", help="決めたいこと")
    judge.add_argument("choices", nargs="+", help="選択肢（2 つ以上）")
    judge.add_argument("--look", action="store_true", help="いまの画面も見せる")
    judge.set_defaults(func=cmd_judge)

    senses = sub.add_parser("senses", help="目と耳が届いているか確かめる")
    senses.add_argument("--rounds", type=int, default=3, help="何回試すか")
    senses.set_defaults(func=cmd_senses)

    where = sub.add_parser("locate", help="押す場所を判定器に探させる（押さない）")
    where.add_argument("target", help='押すもの（例: "「保存」ボタン"）')
    where.add_argument("--image", help="画面の代わりに使う画像ファイル")
    where.add_argument("--save", help="道筋を描いた絵を保存する場所（.png）")
    where.set_defaults(func=cmd_locate)

    connect = sub.add_parser("accounts", help="つなぎ先（アカウントと Chrome）")
    connect.add_argument("action", nargs="?", default="list",
                         choices=("list", "add", "remove", "profiles"))
    connect.add_argument("--ref", default="", help="登録の ID（例: x-openceo）")
    connect.add_argument("--platform", default="x", help="x / youtube / tiktok / note")
    connect.add_argument("--label", default="", help="呼び名（例: openceo）")
    connect.add_argument("--handle", default="", help="@ID（@ は付けなくてよい）")
    connect.add_argument("--profile", default="",
                         help='Chrome のプロファイルのフォルダ名（例: "Profile 5"）')
    connect.set_defaults(func=cmd_accounts)

    publish = sub.add_parser("publisher", help="Publisher の受け口を確かめる")
    publish.add_argument("action", nargs="?", default="status",
                         choices=("status", "fingerprint"))
    publish.add_argument("file", nargs="?", help="指紋を確かめる依頼の JSON")
    publish.add_argument("--limit", type=int, default=20)
    publish.set_defaults(func=cmd_publisher)

    studio = sub.add_parser("studio", help="管理画面を開く")
    studio.add_argument("workspace", nargs="?", default=".",
                        help="programs/ と elements/ を置いた場所")
    studio.set_defaults(func=cmd_studio)

    pet = sub.add_parser("pet", help="画面の隅にペットを出す（話しかけて仕事を頼む）")
    pet.add_argument("workspace", nargs="?", default=".", help="memory/ を置く場所")
    pet.set_defaults(func=cmd_pet)

    sleep = sub.add_parser("dream", help="日誌を読み返して記憶（知識の木）を整理する")
    sleep.add_argument("workspace", nargs="?", default=".", help="memory/ を置いた場所")
    sleep.add_argument("--seed", action="store_true", help="前の R10 のスキルを記憶に入れてから")
    sleep.add_argument("--show", action="store_true", help="整理せず、いまの木を見せるだけ")
    sleep.set_defaults(func=cmd_dream)

    sets = sub.add_parser("loadsets", help="ロードセット（モデルと読み込み方の組）の一覧")
    sets.add_argument("workspace", nargs="?", default=".", help="loadsets/ を置いた場所")
    sets.set_defaults(func=cmd_loadsets)

    bench = sub.add_parser("clickbench", help="クリック性能テスト（押す場所を当てる力を測る）")
    bench.add_argument("action", nargs="?", default="run",
                       choices=("run", "report", "build", "scoreboard"))
    bench.add_argument("--loadset", default="qwen36-35b",
                       help="測るロードセットの id（all でこの PC の全部）")
    bench.add_argument("--quick", action="store_true", help="4 問に 1 問だけ（手早く）")
    bench.add_argument("--set", default="all",
                       type=lambda name: {"standard": "標準", "local": "実画面", "posting": "投稿の画面",
                                          "posted": "実際の投稿"}.get(name, name),
                       choices=("all", "標準", "実画面", "投稿の画面", "実際の投稿"),
                       help="測る画面の組（投稿の画面 = posting と 実際の投稿 = posted は、毎日の投稿で押す場所だけ。"
                            "--loadset ocr でいまのやり方も測れる）")
    bench.add_argument("--workspace", default=".", help="loadsets/ を置いた場所")
    bench.add_argument("--only", choices=("done", "talk", "point"),
                       help="done: 済んだかの見分けだけ（終わりどきの基準を決める）・"
                            "talk: 話しかけの振り分けだけ・point: 指す力だけ")
    bench.add_argument("--only-done", action="store_true", help="--only done と同じ")
    bench.add_argument("--no-open", action="store_true", help="report で表を開かない")
    bench.set_defaults(func=cmd_clickbench)

    aims = sub.add_parser("clickmodel", help="毎日の投稿で、押す場所をモデルに言わせるか")
    aims.add_argument("mode", nargs="?", choices=("off", "record", "lead"),
                      help="off: 使わない・record: 押した画面だけ残す・lead: モデルが先に指し、"
                           "文字か絵で確かめて押す（省くと、いまの設定と数字を出す）")
    aims.add_argument("--loadset", help="使うロードセットの id（既定 inkling2-mini）")
    aims.add_argument("--workspace", default=".", help="runs/ と loadsets/ を置いた場所")
    aims.set_defaults(func=cmd_clickmodel)

    loop = sub.add_parser("loopbench", help="連続作業の達成・誤完了・相談を測る")
    loop.add_argument("action", nargs="?", default="run", choices=("run", "report", "teach"))
    loop.add_argument("--loadset", default="qwen36-35b-fast")
    loop.add_argument("--workspace", default=".")
    loop.add_argument("--url", default="http://127.0.0.1:8098", help="専用の未使用ポート")
    loop.add_argument("--case", default="all", choices=("all", "row", "search", "draft"))
    loop.add_argument("--repeats", type=int, default=3)
    loop.add_argument("--label", default="baseline")
    loop.add_argument("--output", help="新しく作る測定フォルダ（reportでは既存フォルダ）")
    loop.add_argument("--variant", action="store_true", help="行順・配置を変えた確認用ケース")
    loop.add_argument("--desktop", action="store_true", help="試験用窓に本物の入力を送りmssで撮る")
    loop.add_argument("--memory-seed", help="読み取りだけで複製する試験用の記憶")
    loop.add_argument("--teach-target", default="", help="模擬教示する場所の名前（teachだけ）")
    loop.add_argument("--resume", action="store_true", help="同じ条件の未実行試行だけを再開する")
    loop.set_defaults(func=cmd_loopbench)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _stdout_utf8()
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ocr_module.OcrUnavailable as exc:
        print(f"✗ OCR が使えません:\n{exc}")
        return 3
    except ScenarioError as exc:
        print(f"✗ {exc}")
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
