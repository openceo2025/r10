"""OCR エンジンの選び方と、実画面に近い表での読み取り。

**エンジンが入っていない環境でも通る。** 入っていないものは skip する——
テストが「その PC に何が入っているか」に依存すると、別の PC で赤くなる。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from r10 import layout
from r10.ocr import OcrUnavailable, select
from r10.types import Screen

FONT = Path(r"C:\Windows\Fonts\meiryo.ttc")


def socia_like():
    """Socia の勤務表に寄せた表。**日は 1 文字**（8, 9）。"""
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(str(FONT), 13)
    small = ImageFont.truetype(str(FONT), 12)
    image = Image.new("RGB", (900, 220), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    draw.text((14, 12), "勤務表（当月）", font=ImageFont.truetype(str(FONT), 16),
              fill=(20, 20, 20))

    columns = [("状況", 20), ("日", 90), ("曜", 140), ("勤務", 200),
               ("出勤", 400), ("退勤", 500)]
    y = 50
    draw.rectangle((10, y - 4, 890, y + 20), fill=(232, 236, 242))
    for label, x in columns:
        draw.text((x, y), label, font=font, fill=(20, 20, 20))

    y += 28
    for row in [("未", "8", "火", "出勤1(FLEX)", "", ""),
                ("未", "9", "水", "出勤1(FLEX)", "", ""),
                ("済", "10", "木", "出勤1(FLEX)", "09:00", "18:00")]:
        for (_label, x), value in zip(columns, row):
            if value:
                draw.text((x, y), value, font=small, fill=(20, 20, 20))
        y += 26
    return image


def engine_or_skip(name: str):
    try:
        return select(name)
    except OcrUnavailable as exc:
        pytest.skip(f"{name} は入っていません: {exc}")


ENGINES = ["windows", "rapid", "ndl"]


# --- 選び方 -----------------------------------------------------------------


def test_the_same_engine_is_reused():
    """モデルの読み込みが重い。呼ぶたびに作り直すと待つことができない。"""
    engine_or_skip("windows")
    assert select("windows") is select("windows")


def test_asking_for_something_missing_says_how_to_install(monkeypatch):
    """黙って別のエンジンに落ちない。入れ方が分かる文で止める。"""
    import r10.ocr as module

    class Missing:
        name = "rapid"

        def available(self):
            return False, "rapidocr が import できません（pip install rapidocr）"

    monkeypatch.setattr(module, "_engines", {})
    monkeypatch.setattr(module, "_build", lambda name, **kw: Missing())
    with pytest.raises(OcrUnavailable) as exc:
        module.select("rapid")
    assert "pip install rapidocr" in str(exc.value)


def test_an_element_can_choose_its_engine(tmp_path: Path):
    """options.ocr が実行要素ごとに効くこと（配線されているかの確認）。"""
    from r10.engine import load_scenario

    path = tmp_path / "element.yaml"
    path.write_text("name: t\ntitle: t\noptions:\n  ocr: rapid\nsteps: []\n",
                    encoding="utf-8")
    assert load_scenario(path).options["ocr"] == "rapid"


# --- 実画面に近い表を読む ---------------------------------------------------


@pytest.mark.skipif(not FONT.exists(), reason="日本語フォントがありません")
@pytest.mark.parametrize("name", ENGINES)
def test_what_each_engine_makes_of_a_dense_table(name: str):
    """読めても読めなくても記録する。**どこで落ちるかを固定するのが目的。**

    実測（この表で）:
      windows  「8」も「日」も別の箱で読む  → click_cell が通る
      rapid    「8」も「日」も読む
      ndl      行を 1 つの箱にまとめる（'未 8 火'）→ 1 文字のセルを指せない
    """
    engine = engine_or_skip(name)
    image = socia_like()
    boxes = engine.read(image)
    assert boxes, f"{name} が何も読めていません"

    screen = Screen.of(boxes, width=image.width, height=image.height, source=name)
    texts = [b.text for b in boxes]

    # 何が起きても、切り分けの材料は出せること
    explanation = layout.explain_table(screen, "日")
    assert "見出し" in explanation

    if any(t == "8" for t in texts):
        # 「8」が単独で読めているなら、行の解決まで通るはず
        row, hit = layout.find_row(screen, "8", column="日")
        assert hit.ok, f"{name}: 「8」は読めているのに行にできない\n{explanation}"


@pytest.mark.skipif(not FONT.exists(), reason="日本語フォントがありません")
def test_windows_ocr_resolves_the_single_character_day_cell():
    """Socia の「8 の行の勤務セル」が最後まで解決すること。"""
    engine = engine_or_skip("windows")
    image = socia_like()
    screen = Screen.of(engine.read(image), width=image.width,
                       height=image.height, source="windows")

    got = layout.cell(screen, in_row="8", column="勤務", row_column="日")
    assert got.ok, layout.explain_table(screen, "日")
    assert got.click_point is not None
    x, y = got.click_point
    assert 200 <= x <= 400, f"勤務列の中を押していない: {got.click_point}"
