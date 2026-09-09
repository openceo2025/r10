"""定期実行——`@schedule` を、表示ではなく実行にする。

これまで予定タブは「いつ走る予定か」を並べるだけで、9 時になっても誰も起こさ
なかった。押さずに済むことが自動化の本体なので、そこを埋める。

## 判断は 1 つの関数に閉じてある

`due_now()` は時計もファイルも触らない。**いまの時刻・プログラムの一覧・実行
履歴**を受け取って、走らせるべきものを返すだけ。画面を出さずに全部試せる形に
しておかないと、「9 時に走るか」を確かめるのに 9 時まで待つことになる。

## 遅れたものは走らせない

朝 9 時のものを夕方に開いたからといって、黙って走らせてはいけない。勤怠の
確定も、締めも、後戻りできない操作を含む。だから**猶予（既定 2 時間）**を
置き、それを過ぎたものは走らせずに要対応へ回す。人が見て ▶ を押せばいい。

早すぎる側も同じで、時刻より前には走らせない。「毎日 09:00」は 09:00 以降の
最初の点検で走る。

## 管理画面が開いている間だけ

OS のサービスにはしない。r10 は人の PC を借りて動く道具で、画面が要る。
閉じている間の予定は、次に開いたときに猶予の中なら走り、外なら要対応に出る。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

GRACE = timedelta(hours=2)  # これを過ぎた予定は自動で走らせない
INTERVAL_MS = 30_000  # 点検の間隔


def slot_on(when: date, clock: str) -> datetime | None:
    """``09:00`` のような文字列を、その日の時刻にする。"""
    if not clock or ":" not in clock:
        return None
    hour, _, minute = clock.partition(":")
    try:
        return datetime.combine(when, datetime.min.time()).replace(
            hour=int(hour), minute=int(minute))
    except ValueError:
        return None


def due_now(programs, records, now: datetime, *, grace: timedelta = GRACE):
    """いま走らせるべきものと、走らせずに知らせるべきものを分ける。

    返すのは ``(走らせる, 遅れすぎた)`` の 2 つ。どちらも `@order` の順に
    並べる——同じ時刻のものの順序はプログラムの属性であって日の属性ではない、
    という設計（model.sort_key）をここでも守る。
    """
    from r10.studio.history import last_run_of
    from r10.studio.model import sort_key

    run: list = []
    late: list = []
    for program in sorted(programs, key=sort_key):
        schedule = program.schedule
        if not schedule.scheduled or not schedule.occurs_on(now.date()):
            continue
        slot = slot_on(now.date(), schedule.time)
        if slot is None or now < slot:
            continue  # まだ時刻が来ていない
        previous = last_run_of(records, program.address)
        if previous is not None and previous.started is not None \
                and previous.started >= slot:
            continue  # この回はもう走った
        (run if now - slot <= grace else late).append(program)
    return run, late


def describe_late(program, now: datetime) -> str:
    slot = slot_on(now.date(), program.schedule.time)
    if slot is None:
        return f"{program.title} の予定を読めません"
    behind = now - slot
    hours = int(behind.total_seconds() // 3600)
    return (f"{program.title} は {program.schedule.time} の予定でしたが "
            f"{hours} 時間以上過ぎています。中身を確かめてから ▶ で走らせて"
            "ください")
