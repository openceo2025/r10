"""X改善案Aの毎朝の計測: 前日の16本のポスト分析を1本ずつ撮る（読むだけ）。

`operations/metrics/x-ab-20261201/posts.jsonl` の date が指定日の投稿を、
`read-post-analytics.yaml` で1本ずつ開いて撮る。投稿も送信もしない。

    python -X utf8 tools/x_ab_measure.py --date 20261201

画像は `daily/<date>-<request_id>.png`、ログは `daily/read-<request_id>.log`。
すでに画像がある投稿は飛ばす（途中から再開できる）。数字を読むのは別の段
（tools/x_ab_ocr_analytics.py → daily/<date>.json）で、この道具は撮るだけ。
R10 は呼ぶ側が reserve_foundation で取ってから走らせる。

止まるとき（2026-12-07 に、Xの人間確認の画面へ16本続けて当たったため）:
- OpenCEO がにっちXを「人の確認待ち」にしている間は、1本も開かない（終了コード 3）。
- 1本でも人間確認の画面に当たったら、その場で全体を止める（終了コード 3）。
  OpenCEO が読む1行 `OPENCEO_ACCOUNT_HOLD {...}` を出すので、会社はにっちXを
  止め、オーナーが確認を通して外すまで、だれもにっちXに触らない。
- それ以外の失敗でも、2本続いたら止める（開いたままのタブを溜めない）。
- 失敗した回の画像は使わない。`daily/rejected-<date>/` へ移す。
- 同じアカウントで X のページは、1回の作業に5ページまでしか開かない（P61）。
  親は開いたページを数え、6ページ目を開く前に止める（`stopped: "page_limit"`）。
  撮った分はそのまま残すので、次回は撮影済みを飛ばして続きから撮る。人間確認で
  止まる回も失敗で止まる回も、開いたページとして1ページに数える。
- 子（python -m r10.cli）へ `R10_X_WORK_ID=x-ab-measure:<日付>` を渡す。
  共通ガード（engine.py）が子の画面操作の直前に同じ作業のページを消費する。
  親は子を起動する前に、停止記録と同日の残枠を x_safety で照合する（アオイ版）。
  --only や再実行でも作業 ID は同じで、残数は増えない。
- 子が行頭 `OPENCEO_ACCOUNT_HOLD {...}` を出したら、その行を1行だけ再出力して
  止める（後続の子は0回、終了コード 3、`stopped: "human_check"`）。
- 子が `X_PAGE_LIMIT` を出したら、それ以上 capture を呼ばず、残件は未計測の
  まま止める（`stopped: "page_limit"`）。
- OpenCEO の停止記録（account-holds.json）が読めない・JSON が壊れているときは、
  空扱いにせず、1本も開かずに止める（`stopped: "hold_store_unreadable"`）。
  ファイルが無い・項目の形が違う等で共通ガードが判定できないときも止める
  （`stopped: "safety_unavailable"`）。各 capture の前にも停止を照合し、途中で
  止められたらそこで止める（`stopped: "held"`）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from r10 import x_safety

ROOT = Path(__file__).resolve().parents[1]
METRICS = ROOT / "operations" / "metrics" / "x-ab-20261201"
ELEMENT = METRICS / "read-post-analytics.yaml"

# R10 の登録参照名。OpenCEO の停止キーは x_safety で x/名前 に解決する。
R10_ACCOUNT = "x-nicchi"
X_PAGE_LIMIT_MARK = "X_PAGE_LIMIT"
# 子（共通ガード）へ渡す作業 id。日付だけで決まり、--only や再実行でも変えない
WORK_ID_PREFIX = "x-ab-measure:"
# 人間確認の画面だと分かる文字（R10 のログに出る形）。見出しは2行に折れる
CHALLENGE = (
    "account/access",
    "let's confirm you",
    "scan code with a phone camera",
    "人間であることを確認",
    "cloudflareによる",
    "cloudfiareによる",
)
CHALLENGE_EXIT = 3
MAX_FAILURES_IN_A_ROW = 2
# P61: 同じアカウントで1回の作業に開く X のページは5ページまで（計測・確認の合計）
MAX_PAGES_PER_RUN = 5


def posts_for(date: str) -> list[dict]:
    path = METRICS / "posts.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]
    ours = [row for row in rows if row.get("date") == date and row.get("x_url")]
    ours.sort(key=lambda row: (row.get("slot", ""), row.get("order", 0)))
    return ours


class HoldStoreError(RuntimeError):
    """OpenCEO の停止記録が読めない。空（だれも止めていない）扱いにはしない。"""


def company_holds() -> list[dict]:
    """OpenCEO が止めているアカウント（読むだけ。書くのは OpenCEO だけ）。

    ファイルが無いときだけ「だれも止めていない」とみなす。あるのに読めない・
    JSON が壊れている・形が違うときは HoldStoreError にして、呼ぶ側で止める。
    文字コードが壊れているときは、x_safety 側の判定（safety_unavailable）に
    任せるため、そのまま送出する。
    """
    data = os.environ.get("OPENCEO_DATA_DIR", "").strip() or str(Path.home() / ".openceo")
    path = Path(data) / "companies" / "default" / "account-holds.json"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except UnicodeDecodeError:
        raise
    except OSError as exc:
        raise HoldStoreError(f"停止記録を読めません: {path}: {exc}") from exc
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise HoldStoreError(f"停止記録の JSON が壊れています: {path}") from exc
    if not isinstance(payload, dict):
        raise HoldStoreError(f"停止記録の形が違います（辞書ではない）: {path}")
    holds = payload.get("holds")
    if holds is None:
        return []
    if not isinstance(holds, list):
        raise HoldStoreError(f"停止記録の holds が一覧ではありません: {path}")
    return [one for one in holds if isinstance(one, dict)]


def held(account: str) -> dict | None:
    for one in company_holds():
        if str(one.get("account", "")).strip().lower() == account:
            return one
    return None


def account_key() -> str:
    """R10 の登録参照名（x-名前）から OpenCEO の停止キー（x/名前）を作る。"""
    return x_safety.account_key(R10_ACCOUNT)


def preflight(work_id: str) -> tuple[str, str]:
    """1ページ開く前の照合。(止める理由, 伝える文) を返す。理由が空なら進んでよい。

    リク版の停止記録の精査（読取不能・JSON不正は hold_store_unreadable）と、
    アオイ版の共通ガードによる停止・同日の残枠の照合（x_safety）の両方を行う。
    どちらか一方が止まれと言えば、画面は開かない。
    """
    account = account_key()
    try:
        hold = held(account)
    except HoldStoreError as exc:
        return "hold_store_unreadable", f"OpenCEO の停止記録が読めないので止めました: {exc}"
    except UnicodeDecodeError:
        # 文字コードが壊れた記録は、下の x_safety で safety_unavailable として止まる
        hold = None
    if hold:
        return "held", (f"{account} は OpenCEO で「人の確認待ち」になっています"
                        f"（{hold.get('since', '')} から: {hold.get('reason', '')}）。"
                        "オーナーが確認を通して止めを外すまで、1ページも開きません。")
    try:
        x_safety.PageBudget(R10_ACCOUNT, work_id).reserve(check_only=True)
    except x_safety.SafetyStop as exc:
        if exc.reason == "x_page_limit":
            return "page_limit", (f"X のページの残りが無いので、ここで止めました（P61）。"
                                  "撮影済みは次回飛ばすので、続きは次の作業で撮ってください。")
        if exc.reason == "account_held":
            return "held", str(exc)
        try:
            company_holds()
        except HoldStoreError as inner:
            return ("hold_store_unreadable",
                    f"OpenCEO の停止記録が読めないので止めました: {inner}")
        except UnicodeDecodeError:
            pass
        return "safety_unavailable", str(exc)
    return "", ""


def block_work(work_id: str) -> None:
    """人間確認が出た作業を共通ガードでも止める（後続の子を開かせない）。"""
    try:
        x_safety.PageBudget(R10_ACCOUNT, work_id).block_work()
    except x_safety.SafetyStop as exc:
        print(exc)


def is_challenge(log_text: str) -> bool:
    lowered = log_text.lower()
    return any(word in lowered for word in CHALLENGE)


def child_hold_line(stdout: str) -> str:
    """子の標準出力から、行頭の OPENCEO_ACCOUNT_HOLD の行を1行だけ取り出す。"""
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith(x_safety.HOLD_MARK + " "):
            return stripped
    return ""


def put_aside(output: Path, date: str) -> Path | None:
    """失敗した回の画像を、計測に数えない場所へ移す。"""
    if not output.is_file():
        return None
    rejected = output.parent / f"rejected-{date}"
    rejected.mkdir(parents=True, exist_ok=True)
    target = rejected / output.name
    if target.exists():
        target.unlink()
    output.replace(target)
    return target


def capture(post: dict, output: Path, work_id: str = "") -> tuple[int, bool, str, str]:
    """1本を撮る。戻り値は (終了コード, 画像が使えるか, ログ, 子の停止行)。

    子へは既存の環境をコピーして `R10_X_WORK_ID` を足して渡す（共通ガードが
    同じ作業として残りページ数を数える）。子の停止行（行頭 OPENCEO_ACCOUNT_HOLD）
    があれば、親はその行をそのまま1行だけ出す。
    """
    url = str(post["x_url"]).rstrip("/") + "/analytics"
    command = [
        sys.executable, "-X", "utf8", "-m", "r10.cli", "run", str(ELEMENT), "--yes",
        "--input", f"アカウント={R10_ACCOUNT}",
        "--input", f"URL={url}",
        "--input", f"出力={output}",
    ]
    env = os.environ.copy()
    if work_id:
        env[x_safety.WORK_ENV] = work_id
    completed = subprocess.run(
        command, cwd=str(ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env,
    )
    log = METRICS / "daily" / f"read-{post['request_id']}.log"
    text = completed.stdout or ""
    if completed.stderr:
        text += "\n" + completed.stderr
    log.write_text(text, encoding="utf-8")
    # R10 は最後の行に「成功」か「失敗」を書く。画像があるだけでは成功にしない
    lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
    succeeded = completed.returncode == 0 and bool(lines) and lines[-1] == "成功"
    return (int(completed.returncode or 0), succeeded and output.is_file(), text,
            child_hold_line(completed.stdout or ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, help="投稿した日（YYYYMMDD）")
    parser.add_argument("--only", help="この request_id だけ撮る")
    args = parser.parse_args(argv)
    work_id = f"{WORK_ID_PREFIX}{args.date}"

    reason, message = preflight(work_id)
    if reason:
        print(message)
        print(json.dumps({"date": args.date, "captured": 0, "failed": [],
                          "pages_opened": 0, "stopped": reason}, ensure_ascii=False))
        return 0 if reason == "page_limit" else CHALLENGE_EXIT

    daily = METRICS / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    posts = posts_for(args.date)
    if args.only:
        posts = [p for p in posts if p["request_id"] == args.only]
    if not posts:
        print(f"{args.date} の投稿が posts.jsonl にありません")
        return 2

    failed: list[str] = []
    captured = 0
    in_a_row = 0
    pages_opened = 0
    stopped = ""
    for post in posts:
        output = daily / f"{args.date}-{post['request_id']}.png"
        if output.is_file() and output.stat().st_size > 10_000:
            print(f"skip（撮影済み）: {post['request_id']}")
            continue
        # 子を起動する前に、停止記録と同日の残枠を照合する（アオイ版の共通ガード）。
        # 途中で OpenCEO が止めた場合も、次を開く前にここで止まる
        reason, message = preflight(work_id)
        if reason:
            print(message)
            stopped = reason
            break
        if pages_opened >= MAX_PAGES_PER_RUN:
            print(f"X のページを{MAX_PAGES_PER_RUN}ページ開いたので、ここで止めました（P61）。"
                  "撮影済みは次回飛ばすので、続きは次の作業で撮ってください。")
            stopped = "page_limit"
            break
        pages_opened += 1
        code, saved, text, child_hold = capture(post, output, work_id)
        if child_hold:
            put_aside(output, args.date)
            failed.append(post["request_id"])
            block_work(work_id)
            # 子が出した停止行を、そのまま1行だけ再出力する
            print(child_hold)
            print("Xの人間確認で止まったので、ここで全体を止めました（何も押していません）。"
                  "オーナーがスマホで確認を通すまで、にっちXを開かないでください。")
            stopped = "human_check"
            break
        if is_challenge(text):
            put_aside(output, args.date)
            failed.append(post["request_id"])
            block_work(work_id)
            print(f"{x_safety.HOLD_MARK} " + json.dumps({
                "account": account_key(),
                "reason": "Xの人間確認の画面（x.com/account/access）が出た",
                "evidence": f"r10 x_ab_measure {args.date} {post['request_id']}",
            }, ensure_ascii=False))
            print("Xの人間確認の画面に当たったので、ここで全体を止めました（何も押していません）。"
                  "オーナーがスマホで確認を通すまで、にっちXを開かないでください。")
            stopped = "human_check"
            break
        if X_PAGE_LIMIT_MARK in text:
            # 子の共通ガードは開く前に止めたので、この1ページは開いていない
            pages_opened -= 1
            print("子の共通ガードが X_PAGE_LIMIT を出したので、ここで止めました。"
                  "残りは未計測です。")
            stopped = "page_limit"
            break
        if code == 0 and saved:
            captured += 1
            in_a_row = 0
            print(f"ok     {post['request_id']}")
            continue
        put_aside(output, args.date)
        failed.append(post["request_id"])
        # 停止が親の照合より後に登録された場合も、結果に反映する（アオイ版）。
        reason, message = preflight(work_id)
        if reason:
            print(message)
            stopped = reason
            break
        in_a_row += 1
        print(f"failed {post['request_id']}  (exit {code})")
        if in_a_row >= MAX_FAILURES_IN_A_ROW:
            print(f"{MAX_FAILURES_IN_A_ROW}本続けて失敗したので止めました。ログを見てから、もう一度依頼してください。")
            stopped = "failures_in_a_row"
            break

    print(json.dumps({"date": args.date, "captured": captured, "failed": failed,
                      "pages_opened": pages_opened,
                      "stopped": stopped or None}, ensure_ascii=False))
    if stopped in {"human_check", "held", "safety_unavailable", "hold_store_unreadable"}:
        return CHALLENGE_EXIT
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
