"""Inkling 2 Mini を、並べて置いた llama.cpp で、考えさせずに動かす（D-095）。

本物のモデルは使わない。立ち上げる行・聞き方・座標の読み方を見る。聞き方は、本物の
llama.cpp v1.2.0 でも確かめた（docs/INKLING.md「確かめたこと」）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from r10 import loadsets as L
from r10.judge import server as srv
from r10.judge.backend import Ask, JudgeUnavailable, Llama, Scripted
from r10.loop.brain import Brain, png_size, read_point
from r10.loop.pointer import png_of

IDS = ("inkling2-mini", "inkling2-mini-zoom", "inkling2-mini-k", "inkling2-mini-think")


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """いつもの llama.cpp と、並べて置いた新しい llama.cpp と、モデルのある PC。"""
    for folder in ("llama.cpp", "llama.cpp-v1.2.0"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / srv.EXE).write_bytes(b"")
    models = tmp_path / "models" / "Inkling-2-Mini"
    models.mkdir(parents=True)
    for name in ("Inkling-2-Mini-NVFP4.gguf", "mmproj-Inkling-2-Mini-BF16.gguf"):
        (models / name).write_bytes(b"test-only-gguf")
    monkeypatch.delenv(srv.ENV_LLAMA, raising=False)
    monkeypatch.setattr(srv, "LLAMA_DIRS", (str(tmp_path / "llama.cpp"),))
    return tmp_path, srv.find_models([tmp_path / "models"])


@pytest.mark.parametrize("loadset_id", IDS)
def test_inkling_starts_on_its_own_llama_cpp(pc, loadset_id):
    root, models = pc
    loadset = L.find(loadset_id)
    model = loadset.resolve(models)
    server = loadset.server(model)
    assert server.exe() == root / "llama.cpp-v1.2.0" / srv.EXE
    line = " ".join(server.command(server.exe(), model))
    assert "Inkling-2-Mini-NVFP4.gguf" in line and "mmproj-Inkling-2-Mini-BF16.gguf" in line
    # 3 回まわる 6〜17 層は GPU。--fit は使わない（置き場所の指定と一緒には使えない）
    assert r"-ot blk\.([0-5]|1[89]|2[0-3])\.ffn_.*_exps=CPU" in line and "--fit" not in line
    # 前の問いの計算を使い回すと、この PC では落ちた（2026-12-26）
    assert "--no-cache-prompt --ctx-checkpoints 0" in line and not loadset.check
    assert "--cache-ram 0" in line and "--image-max-tokens 1300" in line


def test_other_models_keep_the_usual_llama_cpp(pc):
    root, _ = pc
    for loadset in L.BUILTIN:
        if loadset.id not in IDS:
            assert not loadset.llama_dir and not loadset.answer_first, loadset.id
    assert srv.Server(srv.Settings(model="gemma-4-E4B-it.gguf")).exe() == root / "llama.cpp" / srv.EXE


def test_a_missing_llama_cpp_is_said_not_replaced(pc, monkeypatch):
    root, models = pc
    (root / "llama.cpp-v1.2.0" / srv.EXE).unlink()
    server = L.find("inkling2-mini").server(L.find("inkling2-mini").resolve(models))
    assert server.exe() is None  # いつもの llama.cpp に落ちない
    with pytest.raises(JudgeUnavailable) as stopped:
        server.start()
    assert "llama.cpp-v1.2.0" in str(stopped.value) and "INKLING.md" in str(stopped.value)


def test_the_loop_layers_are_the_ones_left_on_the_gpu():
    import re

    pattern = L.find("inkling2-mini").extra[1].split("=")[0]
    on_cpu = [n for n in range(24) if re.search(pattern, f"blk.{n}.ffn_down_exps.weight")]
    assert on_cpu == [*range(6), *range(18, 24)]


# -- 聞き方 -------------------------------------------------------------------


class Recorded(Llama):
    """HTTP に出る中身を控えるだけの llama-server。"""

    def __init__(self, reply: str = '{"x": 960, "y": 540}', **kw):
        super().__init__("http://127.0.0.1:1", **kw)
        self._props = {"modalities": {"vision": True}}
        self.sent: list[dict] = []
        self.reply = reply

    def _post(self, path, body):
        self.sent.append(body)
        return {"choices": [{"message": {"content": self.reply}, "logprobs": {"content": [
            {"top_logprobs": [{"token": "A", "logprob": -0.1}]}]}}]}


def test_the_answer_block_is_opened_so_the_model_does_not_think():
    llama = Recorded(answer_first=True)
    llama.say(Ask("どこ"), limit=60, schema={"type": "object"})
    llama.score(Ask("どれ"), ["A", "B"])
    for body in llama.sent:
        last = body["messages"][-1]
        assert last["role"] == "assistant"
        # 空の文字列だと llama.cpp v1.2.0 が発言ごと捨てる。空の文を 1 つ持つ並びにする
        assert last["content"] == [{"type": "text", "text": ""}]
        assert body["chat_template_kwargs"]["reasoning_effort"] == "none"
    assert llama.sent[0]["max_tokens"] == 60


def test_the_thinking_variant_gets_room_to_think_but_choices_do_not():
    llama = Recorded(answer_first=True, think_tokens=600)
    llama.say(Ask("どこ"), limit=60)
    llama.score(Ask("どれ"), ["A", "B"])
    said, scored = llama.sent
    assert [m["role"] for m in said["messages"]] == ["user"] and said["max_tokens"] == 660
    assert said["chat_template_kwargs"]["reasoning_effort"] == "minimal"
    assert scored["messages"][-1]["role"] == "assistant" and scored["max_tokens"] == 1


def test_other_models_are_asked_exactly_as_before():
    llama = Recorded()
    llama.say(Ask("どこ"), limit=60)
    llama.score(Ask("どれ"), ["A", "B"])
    for body in llama.sent:
        assert [m["role"] for m in body["messages"]] == ["user"]
        assert body["chat_template_kwargs"] == {"enable_thinking": False, "reasoning_effort": "none"}


# -- 座標 ---------------------------------------------------------------------


def test_pixels_are_read_against_the_picture_that_was_shown():
    png = png_of(Image.new("RGB", (1920, 1080), "white"), 1920)
    assert png_size(png) == (1920, 1080)
    backend = Scripted(words=['{"x": 480, "y": 810}'])
    assert Brain(backend).where(png, "保存", style="px") == (0.25, 0.75)
    assert "幅 1920・高さ 1080 ピクセル" in backend.asked[0].text


def test_a_point_outside_the_picture_is_no_answer():
    assert read_point('{"x": 1900, "y": 1200}', "px", (1920, 1080)) is None
    assert read_point('{"x": 1900, "y": 100}', "px", (0, 0)) is None  # 大きさが分からない
    assert read_point('{"x": 1500, "y": 100}', "k") is None  # 目盛りで聞いたのにピクセル


def test_a_wide_window_is_pointed_at_in_screen_coordinates():
    backend = Scripted(words=['{"x": 640, "y": 360}'])
    pointer = L.find("inkling2-mini").pointer(Brain(backend))
    pointer.check = False
    spot = pointer.find(Image.new("RGB", (960, 540), "white"), "保存", origin=(100, 50))
    # 960×540 は 1920×1080 に広げて見せる。(640, 360) はその 1/3 の所
    assert spot.point == (100 + 320, 50 + 180)


def test_the_picture_fits_the_token_cap():
    """上限を超えると llama.cpp が黙って縮め、ピクセルの答えがずれる（40px 四方で 1 トークン）。"""
    for loadset_id in IDS:
        loadset = L.find(loadset_id)
        assert (loadset.shown / 40) * (loadset.shown * 9 / 16 / 40) <= loadset.image_max_tokens


def test_the_profile_and_the_loadset_start_the_same_way(pc):
    """実験室（judge.json）から選んでも、ロードセットと同じ置き方で動く。"""
    _, models = pc
    model = L.find("inkling2-mini").resolve(models)
    plain = srv.Server(srv.Settings(model=str(model.path), mmproj=str(model.mmproj)))
    loadset = L.find("inkling2-mini").server(model)
    assert plain.exe() == loadset.exe()
    a, b = plain.command(Path("x"), model), loadset.command(Path("x"), model)
    assert sorted(a) == sorted(b)
    assert plain.client().answer_first and loadset.client().answer_first
    assert json.dumps(L.find("inkling2-mini").as_json())
