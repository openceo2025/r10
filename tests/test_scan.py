"""画面から取り込む部分。窓は開かず、座標と保存と書式だけを見る。"""

from __future__ import annotations

from pathlib import Path

import pytest

from r10.studio.scan import (
    IMAGE_SUFFIX,
    MIN_SIDE,
    count_lines,
    image_path,
    is_selection,
    read_text,
    save_image,
    to_screen,
)


def image(width: int = 24, height: int = 12):
    from PIL import Image

    return Image.new("RGB", (width, height), (200, 40, 40))


# --- 座標 -------------------------------------------------------------------


def test_a_box_on_the_primary_monitor_is_already_screen_coordinates():
    assert to_screen((10, 20, 40, 60), (0, 0)) == (10, 20, 40, 60)


def test_a_monitor_to_the_left_of_the_primary_has_a_negative_origin():
    """仮想デスクトップの原点は (0,0) とは限らない。

    主モニタの左にもう 1 枚あると原点は負になる。原点を足さないと、切り抜きは
    正しいのに座標だけが 1 画面ぶんずれる——後で照合に使うときに効いてくる。
    """
    assert to_screen((10, 20, 40, 60), (-1920, 0)) == (-1910, 20, -1880, 60)


def test_a_monitor_above_the_primary_shifts_the_top():
    assert to_screen((0, 0, 10, 10), (0, -1080)) == (0, -1080, 10, -1070)


# --- 保存 -------------------------------------------------------------------


def test_the_crop_is_saved_as_png(tmp_path: Path):
    """劣化させない。後で照合に使う絵を JPEG にしてはいけない。"""
    saved = save_image(image(), tmp_path, "パスワード候補")
    assert saved.name == "パスワード候補" + IMAGE_SUFFIX

    from PIL import Image

    back = Image.open(saved)
    assert back.format == "PNG"
    assert back.size == (24, 12)


def test_saving_creates_the_folder_when_it_is_missing(tmp_path: Path):
    saved = save_image(image(), tmp_path / "codex" / "朝の確認", "確定ボタン")
    assert saved.exists()


def test_the_name_decides_the_file_name(tmp_path: Path):
    assert image_path(tmp_path, "確定").name == "確定.png"


def test_a_saved_image_is_visible_to_the_workspace(tmp_path: Path):
    """置いた絵が r10 から見えること。見えない場所に置いても意味がない。"""
    from r10.studio.model import IMAGE_SUFFIXES

    saved = save_image(image(), tmp_path, "確定")
    assert saved.suffix in IMAGE_SUFFIXES


# --- 読む -------------------------------------------------------------------


class FakeOcr:
    name = "fake"

    def read(self, _image):
        from r10.types import Box

        return [Box("日次計算", 100, 200, 80, 20), Box("月次確定", 300, 200, 80, 20)]


def test_reading_produces_the_same_shape_as_the_cli(monkeypatch):
    """貼る側から見て `r10 scan` と区別がつかないこと。"""
    from r10.screen import Frame

    monkeypatch.setattr("r10.ocr.select", lambda *a, **k: FakeOcr())
    text = read_text(Frame(image(400, 300), (0, 0)))

    # 先頭に窓の一覧、そのあとが scan 本体（§4.5）
    assert "# いま開いているウィンドウ" in text or "取れませんでした" in text
    assert "# r10 scan" in text
    assert "日次計算 @100," in text
    assert count_lines(text) == 1  # 同じ行に 2 つ


def test_reading_shifts_by_the_origin(monkeypatch):
    """副モニタを読んだら、座標も副モニタのものでなければならない。"""
    from r10.screen import Frame

    monkeypatch.setattr("r10.ocr.select", lambda *a, **k: FakeOcr())
    text = read_text(Frame(image(400, 300), (1920, 0)))
    assert "日次計算 @2020," in text


def test_count_lines_ignores_the_header():
    assert count_lines("# r10 scan\n# 範囲\n\ny=10  a\ny=20  b") == 2


# --- 選択の下限 -------------------------------------------------------------


@pytest.mark.parametrize("side", [0, 1, MIN_SIDE - 1])
def test_a_stray_click_is_not_a_selection(side: int):
    """掴み損ねた 1 ピクセルを保存させない。選び直させる。"""
    assert not is_selection((100, 100, 100 + side, 100 + side))


def test_a_thin_strip_counts_only_if_both_sides_are_big_enough():
    """横に長いだけの帯は、たいてい掴み損ね。両辺で見る。"""
    assert not is_selection((0, 0, 400, MIN_SIDE - 1))
    assert is_selection((0, 0, MIN_SIDE, MIN_SIDE))
