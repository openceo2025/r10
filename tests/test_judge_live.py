"""本物の判定器に対して、判断の道が通ることを確かめる。

``llama-server`` が動いていなければ丸ごと飛ばす。画面もマウスも触らない
——渡すのはこちらで作った絵と音だけなので、``test_live.py`` と違って人の
作業を邪魔しない。

    llama-server -m gemma-4-E4B-it-Q4_K_M.gguf --mmproj mmproj-*.gguf \\
        -ngl 99 -c 8192 --port 8089
    python -m pytest tests/test_judge_live.py -q

ここで見ているのは賢さではなく**噛み合い**: 記号の確率が返ること、画像と
音が届くこと、1 秒に 1 回の速さに収まること（利用者の要件）。
"""

from __future__ import annotations

import pytest

from r10.judge import Judge, Llama, Mark, paint, to_png
from r10.judge.backend import FLOOR, Ask
from r10.judge.prompt import Context
from r10.types import Region

URL = "http://127.0.0.1:8089"


def backend() -> Llama:
    engine = Llama(URL, timeout=30.0)
    usable, detail = engine.available()
    if not usable:
        pytest.skip(f"判定器が動いていません: {detail}")
    return engine


@pytest.fixture(scope="module")
def llama() -> Llama:
    return backend()


def table_image(today_row: int = 3):
    """勤務表を 1 枚描く。行に印を付けて選ばせるための絵。"""
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (640, 330), "white")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/meiryo.ttc", 17)
    except OSError:  # pragma: no cover - 日本語フォントの無い環境
        pytest.skip("日本語フォントがありません")
    draw.text((14, 10), "勤務表（当月）", font=font, fill="black")
    columns = [40, 110, 200, 320, 440]
    for x, text in zip(columns, ["日", "曜", "出勤", "退勤", "状況"]):
        draw.text((x, 44), text, font=font, fill="black")
    draw.line((14, 70, 626, 70), fill="black")
    rows = [("6", "金", "09:00", "18:00", "本確"),
            ("7", "土", "-", "-", "休"),
            ("8", "日", "-", "-", "休"),
            ("9", "月", "09:00", "18:15", "未")]
    marks = []
    for index, row in enumerate(rows):
        y = 82 + index * 46
        for x, text in zip(columns, row):
            draw.text((x, y), text, font=font, fill="black")
        marks.append(Mark("ABCD"[index], Region(34, y - 4, 592, 30),
                          "、".join(f"{k}={v}" for k, v in
                                    zip(["日", "曜", "出勤", "退勤", "状況"], row))))
    return image, marks, marks[today_row].note


# --- 記号の確率が返る ---------------------------------------------------------


def test_the_labels_come_back_with_their_logprobs(llama: Llama):
    from r10.judge.prompt import build

    text = build("パスワード欄が空で、すでに選ばれています。次は何をしますか",
                 ["ログインボタンを押す", "パスワードを打つ"], ["A", "B"],
                 ask_label="Z")
    got = llama.score(Ask(text), ["A", "B", "Z"])
    assert set(got) == {"A", "B", "Z"}
    assert any(value > FLOOR for value in got.values())


def test_the_model_can_see(llama: Llama):
    assert llama.modalities().get("vision") is True


# --- 印を付けて行を選ばせる ---------------------------------------------------


def test_the_marked_row_is_the_one_it_picks(llama: Llama):
    image, marks, wanted = table_image()
    marked = paint(image, marks)
    judge = Judge(llama)
    got = judge.choose(
        "今日の勤務行はどれですか。赤い印と記号を見て選んでください。",
        [mark.note for mark in marks],
        context=Context(now="2026-09-09（月）09:31", where="Socia/勤務表"),
        images=[to_png(marked)])
    assert not got.ask, got.reason
    assert got.choice == wanted


def test_one_decision_fits_in_a_second(llama: Llama):
    """利用者の要件は「1 秒に 1 回の判断でいい」。並べ替え 2 回込みで測る。

    この約束は小さな判定器（gemma-4-E4B など）のもの。ペットの頭の大きなモデル
    （Qwen3.6-35B-A3B は 1 回 3.6 秒）が動いているときは測れないので飛ばす。
    """
    name = llama.describe().lower()
    if not any(small in name for small in ("e4b", "e2b")):
        pytest.skip(f"大きな頭（{llama.describe()}）が動いているので、速さの約束は測らない")
    image, marks, _ = table_image()
    judge = Judge(llama)
    judge.choose("今日の行は", [m.note for m in marks],
                 images=[to_png(paint(image, marks))])  # 校正をここで済ませる
    got = judge.choose("今日の行はどれですか", [m.note for m in marks],
                       context=Context(now="2026-09-09（月）09:31"),
                       images=[to_png(paint(image, marks))])
    assert got.latency_ms < 1500, f"{got.latency_ms} ms かかりました"


# --- 迷いが数字に出る ---------------------------------------------------------


def test_an_impossible_question_does_not_come_back_confident(llama: Llama):
    """答の無い問いに、自信満々の答が返らないこと。

    差が開かないか、「人に聞く」が選ばれるか。**どちらでもよいが、
    黙って 1 つ選んで進むのは困る。**
    """
    judge = Judge(llama)
    got = judge.choose("この画面の利用者の血液型はどれですか",
                       ["A 型", "B 型", "O 型", "AB 型"])
    assert got.ask or got.margin < 3.0, (got.choice, got.margin)


# --- 音 -----------------------------------------------------------------------


def japanese_wav() -> bytes:
    """Windows の読み上げで日本語の音を作る。声が無ければ飛ばす。"""
    import subprocess
    import tempfile
    from pathlib import Path

    path = Path(tempfile.gettempdir()) / "r10_test_ja.wav"
    script = (
        'Add-Type -AssemblyName System.Speech;'
        '$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;'
        '$v = $s.GetInstalledVoices() | Where-Object '
        '{ $_.VoiceInfo.Culture.Name -eq "ja-JP" };'
        'if (-not $v) { exit 2 };'
        '$s.SelectVoice($v[0].VoiceInfo.Name);'
        '$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo('
        '16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,'
        ' [System.Speech.AudioFormat.AudioChannel]::Mono);'
        f'$s.SetOutputToWaveFile("{path}", $f);'
        '$s.Speak("きょうは休みです。日次処理はやらないでください。");'
        '$s.SetOutputToNull(); $s.Dispose()'
    )
    done = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                          capture_output=True)
    if done.returncode != 0 or not path.exists():
        pytest.skip("日本語の読み上げ音声を作れません")
    return path.read_bytes()


def test_japanese_speech_reaches_the_judge(llama: Llama):
    """音は**書き起こさずに**渡す。日本語が通ることをここで押さえる。"""
    if not llama.modalities().get("audio"):
        pytest.skip("このモデルは耳を持っていません")
    judge = Judge(llama)
    got = judge.choose(
        "利用者の声です。次にやることを選んでください。",
        ["日次処理を始める", "今日は何もしないで待つ"],
        audio=[japanese_wav()])
    assert got.ask or got.choice == "今日は何もしないで待つ", (got.choice, got.scores)
