"""選定の1位を、夜の3時〜5時に声つきの Shorts にする（投稿はしない）。

pick_shorts.py が作った selection JSON を読み、順位順に
openceo-publisher の ``shorts/nicchi_short.py`` で 1 本ずつ作る。

    python -X utf8 tools/run_shorts_selection.py --plan-only \
        --selection operations/shorts-selection/test-20261128.json \
        --run-root operations/shorts-test-runs

    python -X utf8 tools/run_shorts_selection.py    # 最新の 8 桁日付.json を使う

決めたこと:
  - 選定は 18 時間より古いものを使わない（前日 21:00 の選定を、翌 03:00 に使う）
  - nicchi_short.py の plan は visual_prompt（映像の英語指示）を空で作る。
    空のまま generate すると GPU を使う前に止まるので、この道具は
    ① plan を作る → ② 空なら status=needs_prompts で止まる →
    ③ 指示が書き込まれた同じ run を見つけたら generate → render へ進む、の順で動く
  - 開始前と各本の前に GPU の空きを測る。9000MiB 未満なら ComfyUI のモデルだけを
    降ろし（/queue が空のときだけ /free。プロセスは止めない。P31/P42/P44）、
    それでも 6000MiB 未満なら作らずに止まる
  - 1日1本・声つき（2026-12-17 社長決定）。既定は --count 1 --voice nicchi-b。
    plan → generate → voice → render の順。caption（画面の文）か narration（読む文）が
    空の行があれば、映像の指示が空のときと同じ needs_prompts で、GPU を使う前に止まる
  - 声が作れない・読み間違いが残る・時間が足りない日は、無音の1本を作り、
    理由を voice_error に残す（ready.json と handoff.json）
  - 05:00 までに 1 本（目安 25 分＋声 5 分）が終わらない見込みなら、次の本を始めない
  - 同じ request_id の run が final.mp4 と upload.json つきで既にあれば作り直さない
  - 各 run に handoff.json、operations/shorts-selection/<date>-ready.json に結果を残す
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
PUBLISHER_HOME = Path(r"C:\Users\satof\sato\openceo-publisher")
NICCHI_SHORT = PUBLISHER_HOME / "shorts" / "nicchi_short.py"
DEFAULT_RUN_ROOT = PUBLISHER_HOME / "shorts" / "runs"
DEFAULT_SELECTION_DIR = ROOT / "operations" / "shorts-selection"

sys.path.insert(0, str(ROOT / "src"))
from r10.illustration import free_models, gpu_memory  # noqa: E402

SCHEMA_READY = "nicchi-shorts-ready/v1"
SCHEMA_HANDOFF = "nicchi-shorts-handoff/v1"
JST = timezone(timedelta(hours=9))
ESTIMATE_SECONDS = 25 * 60
VOICE_SECONDS = 5 * 60
DEFAULT_COUNT = 1
DEFAULT_VOICE = "nicchi-b"
FREE_TRY_MIB = 9000
MAX_AGE_HOURS = 18

_SELECTION_NAME = re.compile(r"^\d{8}\.json$")
_RUN_LINE = re.compile(r"^\s*run:\s*(.+?)\s*$")


class ShortsError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _now() -> datetime:
    return datetime.now(JST)


def latest_selection(directory: Path, *, now: datetime | None = None,
                     max_age_hours: int = MAX_AGE_HOURS) -> Path:
    """operations/shorts-selection の最新の 8 桁日付.json を返す。古ければ止まる。"""
    folder = Path(directory)
    if not folder.is_dir():
        raise ShortsError("selection_dir_missing", f"選定のフォルダがありません: {folder}")
    names = sorted(
        (path for path in folder.iterdir() if path.is_file() and _SELECTION_NAME.match(path.name)),
        key=lambda path: path.name,
    )
    if not names:
        raise ShortsError("selection_missing", f"選定の JSON がありません: {folder}")
    newest = names[-1]
    created = selection_created_at(newest)
    moment = now or _now()
    age = moment - created.astimezone(JST)
    if age > timedelta(hours=max_age_hours):
        raise ShortsError(
            "selection_stale",
            f"選定が古すぎます（{created.isoformat()}、{age.total_seconds() / 3600:.1f} 時間前）: {newest}",
        )
    if age < timedelta(0):
        raise ShortsError(
            "selection_future",
            f"選定の created_at が未来です: {created.isoformat()} {newest}",
        )
    return newest


def selection_created_at(path: Path) -> datetime:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ShortsError("selection_unreadable", f"選定を読めません: {exc}") from exc
    raw = str(data.get("created_at") or "").strip()
    if not raw:
        raise ShortsError("selection_created_at_missing", f"選定に created_at がありません: {path}")
    try:
        created = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ShortsError("selection_created_at_invalid", f"created_at を読めません: {raw!r}") from exc
    if created.tzinfo is None:
        created = created.replace(tzinfo=JST)
    return created


def load_selection(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ShortsError("selection_unreadable", f"選定を読めません: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != "nicchi-shorts-selection/v1":
        raise ShortsError("selection_schema", f"選定の schema が違います: {path}")
    articles = data.get("articles")
    if not isinstance(articles, list) or not articles:
        raise ShortsError("selection_empty", f"選定に記事がありません: {path}")
    for item in articles:
        if not isinstance(item, dict) or not item.get("request_id") or not item.get("article_path"):
            raise ShortsError("selection_bad_article", f"選定の記事の行が不完全です: {item!r}")
    data["articles"] = sorted(articles, key=lambda item: int(item.get("rank") or 0))
    return data


def _deadline_moment(day: datetime, hhmm: str) -> datetime:
    try:
        hour, minute = (int(part) for part in str(hhmm).split(":", 1))
    except (TypeError, ValueError) as exc:
        raise ShortsError("bad_deadline", f"期限は HH:MM です: {hhmm!r}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ShortsError("bad_deadline", f"期限は HH:MM です: {hhmm!r}")
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _gpu_summary(gpu: dict[str, int] | None) -> dict[str, int] | None:
    return None if gpu is None else dict(gpu)


def ensure_gpu(min_free_mib: int, *, measure: Callable[[], dict | None] | None = None,
               release: Callable[..., dict] | None = None) -> dict[str, Any]:
    """GPU の空きを確かめ、足りなければ ComfyUI のモデルだけを降ろす。

    プロセスは止めない。戻り値の ok が False なら、その本は始めない。
    """
    measure = measure or gpu_memory
    release = release or free_models
    gpu = measure()
    if gpu is None:
        return {"ok": False, "reason": "gpu_unreadable", "gpu": None,
                "release": None, "release_mode": "not_used"}
    freed = None
    if int(gpu.get("free_mib") or 0) < FREE_TRY_MIB:
        freed = release()
        after = None
        if isinstance(freed, dict):
            measured = freed.get("gpu")
            if isinstance(measured, dict):
                after = measured.get("after")
        gpu = after or measure() or gpu
    if int(gpu.get("free_mib") or 0) < int(min_free_mib):
        mode = "not_used"
        if freed is not None:
            mode = "reused_freed" if freed.get("freed") else "reused_kept"
        return {"ok": False, "reason": "gpu_low", "gpu": _gpu_summary(gpu),
                "release": freed, "release_mode": mode}
    mode = "reused_kept"
    if freed is not None and freed.get("freed"):
        mode = "reused_freed"
    return {"ok": True, "reason": "ok", "gpu": _gpu_summary(gpu),
            "release": freed, "release_mode": mode}


def existing_run(run_root: Path, request_id: str) -> Path | None:
    """同じ request_id の、final.mp4 と upload.json がそろった run を探す。"""
    folder = Path(run_root)
    if not folder.is_dir():
        return None
    for run in sorted(folder.iterdir()):
        if not run.is_dir():
            continue
        if not (run / "final.mp4").is_file() or not (run / "upload.json").is_file():
            continue
        if run.name.endswith(request_id):
            return run
        handoff = run / "handoff.json"
        if handoff.is_file():
            try:
                data = json.loads(handoff.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if str(data.get("request_id") or "") == request_id:
                return run
        plan = run / "plan.json"
        if plan.is_file():
            try:
                data = json.loads(plan.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            article = data.get("article") if isinstance(data, dict) else None
            if isinstance(article, dict):
                parent = Path(str(article.get("path") or "")).parent.name
                if parent == request_id:
                    return run
    return None


def _load_plan(run: Path) -> dict[str, Any]:
    try:
        data = json.loads((Path(run) / "plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _plan_article_path(run: Path) -> str:
    article = _load_plan(run).get("article")
    if isinstance(article, dict):
        return str(article.get("path") or "")
    return ""


def pending_plan(run_root: Path, request_id: str) -> Path | None:
    """同じ request_id の、まだ final.mp4 / upload.json が無い plan の run。

    21:00 の選定のあとに plan と visual_prompt を用意しておけば、03:00 は
    この run を引き継いで generate → render だけを行う。同じ記事の run が
    複数あれば新しいものを選ぶ。
    """
    folder = Path(run_root)
    if not folder.is_dir():
        return None
    found: list[Path] = []
    for run in sorted(folder.iterdir()):
        if not run.is_dir():
            continue
        if (run / "final.mp4").is_file() and (run / "upload.json").is_file():
            continue
        if Path(_plan_article_path(run)).parent.name == request_id:
            found.append(run)
    return found[-1] if found else None


def missing_text(run: Path, *, voice: str | None = None) -> str:
    """plan.json にまだ書かれていないもの。そろっていれば空。"""
    lines = _load_plan(run).get("lines")
    if not isinstance(lines, list) or not lines:
        return "plan.json が読めません"
    fields = ["visual_prompt"] + (["caption", "narration"] if voice else [])
    problems = []
    for field in fields:
        empty = [
            str(line.get("id") or "?") if isinstance(line, dict) else "?"
            for line in lines
            if not isinstance(line, dict) or not str(line.get(field) or "").strip()
        ]
        if empty:
            problems.append(f"{field} が空: " + ", ".join(empty))
    return " / ".join(problems)


def _reason(completed: subprocess.CompletedProcess, otherwise: str) -> str:
    """終わりの3行。最後の1行だけだと「もう一度…」で、肝心の理由が消える。"""
    tail = [line.strip() for line in (completed.stderr or completed.stdout or "").splitlines()]
    return (" / ".join([line for line in tail if line][-3:]) or otherwise)[:400]


def run_nicchi_short_run(mode: str, run_dir: Path, *,
                         voice: str | None = None) -> subprocess.CompletedProcess:
    """nicchi_short.py の run フォルダ向けの手順（generate / voice / render）。"""
    command = [
        sys.executable,
        "-X", "utf8", str(NICCHI_SHORT), mode,
        "--run", str(run_dir),
    ]
    if voice:
        command += ["--voice", voice]
    return subprocess.run(
        command,
        cwd=str(PUBLISHER_HOME),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def run_nicchi_short(mode: str, article_path: str, run_root: Path, *,
                     clips: int = 4, python: str | None = None) -> subprocess.CompletedProcess:
    """nicchi_short.py の plan を走らせる（投稿はしない）。"""
    command = [
        python or sys.executable,
        "-X", "utf8", str(NICCHI_SHORT), mode,
        "--article", str(article_path),
        "--clips", str(clips),
        "--run-root", str(run_root),
    ]
    return subprocess.run(
        command,
        cwd=str(PUBLISHER_HOME),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _run_from_stdout(stdout: str) -> Path | None:
    for line in (stdout or "").splitlines():
        match = _RUN_LINE.match(line)
        if match:
            return Path(match.group(1).strip().strip('"'))
    return None


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _write_handoff(run_dir: Path, selection_path: Path, article: dict[str, Any],
                   request_id: str, rank: int, record: dict[str, Any],
                   moment: datetime) -> None:
    handoff = {
        "schema": SCHEMA_HANDOFF,
        "request_id": request_id,
        "rank": rank,
        "title": str(article.get("title") or ""),
        "article": str(article["article_path"]),
        "article_url": str(article.get("url") or ""),
        "impressions": article.get("impressions"),
        "run": str(run_dir),
        "status": record["status"],
        "gpu_before": record["gpu_before"],
        "gpu_after": record["gpu_after"],
        "release_mode": record["release_mode"],
        "voice": record["voice"],
        "voice_error": record["voice_error"],
        "created_at": moment.isoformat(timespec="seconds"),
        "selection": str(Path(selection_path).resolve()),
        "error": record["error"],
    }
    _write_json(Path(run_dir) / "handoff.json", handoff)


def make_ready(
    selection_path: Path,
    *,
    run_root: Path,
    out_path: Path,
    plan_only: bool = False,
    count: int | None = None,
    voice: str | None = None,
    deadline: str = "05:00",
    min_free_mib: int = 6000,
    now: datetime | None = None,
    measure: Callable[[], dict | None] | None = None,
    release: Callable[..., dict] | None = None,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    run_runner: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """選定の上から count 本を作り、ready.json を書く（試運転では plan_only=True）。

    voice を渡すと声つきで作る。声だけが失敗したら、同じ映像で無音の1本にする。
    """
    measure = measure or gpu_memory
    release = release or free_models
    runner = runner or run_nicchi_short
    run_runner = run_runner or run_nicchi_short_run
    # 相対の --run-root は、この道具を呼んだフォルダ（r10）を基点にする。
    # nicchi_short.py は Publisher のフォルダで走るので、そのまま渡すと別の場所にできる。
    run_root = Path(run_root).expanduser().resolve()
    selection_path = Path(selection_path).expanduser().resolve()
    selection = load_selection(selection_path)
    moment = (now or _now()).astimezone(JST)
    limit = _deadline_moment(moment, deadline)
    started = time.monotonic()

    def clock() -> datetime:
        return moment + timedelta(seconds=time.monotonic() - started)

    estimate = timedelta(seconds=ESTIMATE_SECONDS + (VOICE_SECONDS if voice else 0))
    runs: list[dict[str, Any]] = []
    overall_gpu: dict[str, int] | None = None
    attempted = False
    status = "ok"

    if not plan_only and moment >= limit:
        status = "deadline"

    for article in selection["articles"][:count]:
        rank = int(article.get("rank") or len(runs) + 1)
        request_id = str(article["request_id"])
        record: dict[str, Any] = {
            "rank": rank,
            "request_id": request_id,
            "title": str(article.get("title") or ""),
            "run": None,
            "status": "pending",
            "gpu_before": None,
            "gpu_after": None,
            "release_mode": "not_used",
            "seconds": None,
            "voice": None,
            "voice_error": "",
            "error": "",
        }
        runs.append(record)
        if status in {"blocked", "deadline"} and not plan_only:
            record["status"] = "skipped"
            continue

        found = existing_run(run_root, request_id)
        if found is not None:
            record["run"] = str(found)
            record["status"] = "existing"
            continue

        if plan_only:
            started_item = time.monotonic()
            record["status"] = "planned"
            try:
                completed = runner("plan", str(article["article_path"]), run_root)
            except OSError as exc:
                record["status"] = "failed"
                record["error"] = f"起動できません: {exc}"
                status = "partial" if status == "ok" else status
                continue
            record["seconds"] = round(time.monotonic() - started_item, 1)
            run_dir = _run_from_stdout(completed.stdout)
            if run_dir is not None:
                record["run"] = str(run_dir)
            if int(completed.returncode) != 0:
                record["status"] = "failed"
                tail = (completed.stderr or completed.stdout or "").strip().splitlines()
                record["error"] = (tail[-1] if tail else "")[:300]
                if status == "ok":
                    status = "partial"
                continue
            if run_dir is not None:
                _write_handoff(run_dir, selection_path, article, request_id, rank,
                               record, moment)
            continue

        # 生成の道: 05:00 までに1本が終わらない見込みなら、plan も作らない。
        if clock() + estimate > limit:
            record["status"] = "skipped"
            status = "deadline"
            continue

        # 21:00 に用意した plan があれば、それを使う（同じ記事を二重に plan しない）。
        run_dir = pending_plan(run_root, request_id)
        if run_dir is None:
            started_item = time.monotonic()
            try:
                completed = runner("plan", str(article["article_path"]), run_root)
            except OSError as exc:
                record["status"] = "failed"
                record["error"] = f"起動できません: {exc}"
                status = "partial" if status == "ok" else status
                continue
            record["seconds"] = round(time.monotonic() - started_item, 1)
            run_dir = _run_from_stdout(completed.stdout)
            if run_dir is not None:
                record["run"] = str(run_dir)
            if int(completed.returncode) != 0 or run_dir is None:
                record["status"] = "failed"
                tail = (completed.stderr or completed.stdout or "").strip().splitlines()
                record["error"] = (tail[-1] if tail else "run フォルダを読めません")[:300]
                if status == "ok":
                    status = "partial"
                continue

        missing = missing_text(run_dir, voice=voice)
        if missing:
            record["run"] = str(run_dir)
            record["status"] = "needs_prompts"
            record["error"] = missing
            if status == "ok":
                status = "needs_prompts"
            _write_handoff(run_dir, selection_path, article, request_id, rank,
                           record, moment)
            continue

        if clock() + estimate > limit:
            record["status"] = "skipped"
            status = "deadline"
            continue

        guard = ensure_gpu(min_free_mib, measure=measure, release=release)
        record["gpu_before"] = guard["gpu"]
        record["release_mode"] = guard["release_mode"]
        if overall_gpu is None:
            overall_gpu = guard["gpu"]
        if not guard["ok"]:
            record["status"] = "blocked"
            record["error"] = guard["reason"]
            status = "blocked"
            continue

        attempted = True
        started_item = time.monotonic()
        generated = run_runner("generate", run_dir)
        if int(generated.returncode or 0) != 0:
            record["status"] = "failed"
            record["error"] = _reason(generated, "generate が失敗")
            record["seconds"] = round(time.monotonic() - started_item, 1)
            if status in {"ok", "needs_prompts"}:
                status = "partial"
            continue
        if voice:
            if clock() + timedelta(seconds=VOICE_SECONDS) > limit:
                record["voice_error"] = "期限までに声を作る時間がありませんでした"
            else:
                spoken = run_runner("voice", run_dir, voice=voice)
                if int(spoken.returncode or 0) != 0:
                    record["voice_error"] = _reason(spoken, "voice が失敗")
            if not record["voice_error"]:
                rendered = run_runner("render", run_dir, voice=voice)
                if int(rendered.returncode or 0) == 0:
                    record["voice"] = voice
                else:
                    record["voice_error"] = _reason(rendered, "声つきの render が失敗")
        if not record["voice"]:
            rendered = run_runner("render", run_dir)
        record["seconds"] = round(time.monotonic() - started_item, 1)
        if int(rendered.returncode or 0) != 0:
            record["status"] = "failed"
            record["error"] = _reason(rendered, "render が失敗")
            if status in {"ok", "needs_prompts"}:
                status = "partial"
            continue
        record["status"] = "created"
        record["run"] = str(run_dir)
        record["gpu_after"] = _gpu_summary(measure())
        _write_handoff(run_dir, selection_path, article, request_id, rank,
                       record, moment)

    final_release = None
    final_gpu = None
    if not plan_only and attempted:
        # P44: 仕事の終わりに、使い回した ComfyUI のモデルだけを降ろして空きを測る。
        final_release = release()
        measured = (final_release or {}).get("gpu") if isinstance(final_release, dict) else None
        after = measured.get("after") if isinstance(measured, dict) else None
        final_gpu = _gpu_summary(after or measure())
        if overall_gpu is None:
            overall_gpu = _gpu_summary(measure())

    if not plan_only and status == "ok" and any(r["status"] == "failed" for r in runs):
        status = "partial"
    ready = {
        "schema": SCHEMA_READY,
        "date": str(selection.get("date") or ""),
        "created_at": moment.isoformat(timespec="seconds"),
        "selection": str(Path(selection_path).resolve()),
        "selection_created_at": selection.get("created_at"),
        "deadline": deadline,
        "min_free_mib": int(min_free_mib),
        "plan_only": bool(plan_only),
        "count": count,
        "voice": voice,
        "gpu_before": overall_gpu,
        "gpu_after": final_gpu,
        "release": final_release if not plan_only else None,
        "runs": runs,
        "status": status,
        "seconds": round(time.monotonic() - started, 1),
    }
    _write_json(out_path, ready)
    return ready


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="選定の1位を夜の枠で声つきの Shorts にする（投稿はしない）")
    parser.add_argument("--selection", help="selection JSON（既定: 最新の 8 桁日付.json）")
    parser.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT), help="run の置き場所")
    parser.add_argument("--plan-only", action="store_true",
                        help="plan とプレビューだけ作る（GPU 生成をしない）")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT,
                        help=f"順位の上から何本作るか（既定 {DEFAULT_COUNT}）")
    parser.add_argument("--voice", default=DEFAULT_VOICE,
                        help=f"語りの声（既定 {DEFAULT_VOICE}）")
    parser.add_argument("--silent", action="store_true", help="声を入れない（前の形）")
    parser.add_argument("--deadline", default="05:00", help="この時刻までに終える（HH:MM）")
    parser.add_argument("--min-free-mib", type=int, default=6000,
                        help="この空きが無ければ作らない（MiB）")
    parser.add_argument("--out-dir", default=str(DEFAULT_SELECTION_DIR),
                        help="ready.json を置くフォルダ")
    args = parser.parse_args(argv)
    if args.count < 1:
        parser.error("--count は 1 以上です")

    try:
        selection_path = Path(args.selection) if args.selection else latest_selection(DEFAULT_SELECTION_DIR)
        selection = load_selection(selection_path)
        date = str(selection.get("date") or "").strip()
        if not date:
            raise ShortsError("selection_date_missing", f"選定に date がありません: {selection_path}")
        out_path = Path(args.out_dir) / f"{date}-ready.json"
        ready = make_ready(
            selection_path,
            run_root=Path(args.run_root),
            out_path=out_path,
            plan_only=args.plan_only,
            count=args.count,
            voice=None if args.silent else args.voice,
            deadline=args.deadline,
            min_free_mib=args.min_free_mib,
        )
    except ShortsError as exc:
        print(f"作りませんでした [{exc.code}]: {exc}", file=sys.stderr)
        return 2
    print(f"結果: {out_path}（status={ready['status']}）")
    for record in ready["runs"]:
        run = record.get("run") or "-"
        print(f"  {record['rank']}. {record['status']}: {record['title']} → {run}")
        if record["error"]:
            print(f"     {record['error']}")
        if record["voice"]:
            print(f"     声つき: {record['voice']}")
        elif record["voice_error"]:
            print(f"     ⚠ 声つきにできず、無音の1本にしました: {record['voice_error']}")
    if ready["status"] == "needs_prompts":
        print(
            "まだ書かれていない行があります。plan.json に visual_prompt（英語の映像指示）、"
            "caption（画面の文）、narration（読む文）を書いてから、もう一度走らせてください"
            "（同じ run を引き継いで generate → voice → render します）。"
        )
    if ready["status"] in {"blocked", "deadline", "needs_prompts"}:
        return 3
    if ready["status"] in {"partial", "failed"}:
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
