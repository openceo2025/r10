"""大きな MoE モデル（Qwen3.8-Flash-Next）を判定器に使う（D-071）。

実物（72GB〜）は使わない。置き方・立ち上げ方・渡す中身だけを見る。

    分割された gguf は 1 本目だけを 1 つのモデルとして数え、mmproj は 1 つ上も探す
    モデルごとの立ち上げ方（-ngl を付けず --fit、n-gram 表は CPU）。gemma には残らない
    耳の無いモデルには音を渡さない。声の依頼は文字で書いてもらう
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from r10.judge import server as srv
from r10.judge.backend import Ask, Llama


def hf_layout(root: Path) -> Path:
    """Hugging Face から量子化のフォルダごと落としたときの置き方。"""
    repo = root / "unsloth" / "Qwen3.8-Flash-Next-GGUF"
    quant = repo / "UD-IQ1_S"
    quant.mkdir(parents=True)
    for part in (1, 2, 3):
        (quant / f"Qwen3.8-Flash-Next-UD-IQ1_S-0000{part}-of-00003.gguf").write_bytes(b"x")
    (repo / "mmproj-F16.gguf").write_bytes(b"x")
    (repo / "MTP").mkdir()
    (repo / "MTP" / "mtp-Qwen3.8-Flash-Next-shared-Q8_0.gguf").write_bytes(b"x")
    gemma = root / "lmstudio-community" / "gemma-4-E4B-it-GGUF"
    gemma.mkdir(parents=True)
    (gemma / "gemma-4-E4B-it-Q4_K_M.gguf").write_bytes(b"x")
    (gemma / "mmproj-gemma-4-E4B-it-BF16.gguf").write_bytes(b"x")
    return quant / "Qwen3.8-Flash-Next-UD-IQ1_S-00001-of-00003.gguf"


def test_a_split_model_is_one_model_with_the_projector_one_level_up(tmp_path: Path):
    first = hf_layout(tmp_path)
    models = srv.find_models([tmp_path])
    names = [m.name for m in models]
    assert names == ["gemma-4-E4B-it-Q4_K_M", "Qwen3.8-Flash-Next-UD-IQ1_S"]  # gemma が先
    flash = models[1]
    assert flash.path == first
    assert flash.mmproj == first.parent.parent / "mmproj-F16.gguf" and flash.sees


def test_flash_next_starts_with_its_own_arguments_and_gemma_does_not_get_them(
        tmp_path: Path, monkeypatch):
    first = hf_layout(tmp_path)
    started: list[list[str]] = []
    monkeypatch.setattr(srv, "find_exe", lambda: Path("llama-server.exe"))
    monkeypatch.setattr(srv.subprocess, "Popen",
                        lambda command, **_k: started.append(command) or SimpleNamespace())
    monkeypatch.setenv("TEMP", str(tmp_path))

    flash = srv.Server(srv.Settings(model=str(first)))
    flash.start()
    command = started[-1]
    assert "-ngl" not in command  # 載せ方は --fit に任せる
    assert command[command.index("--fit") + 1] == "on"
    assert command[command.index("-ot") + 1] == "ple_ngram_embd=CPU"
    assert command[command.index("--mmproj") + 1].endswith("mmproj-F16.gguf")
    assert flash.profile().start_timeout >= 900
    assert flash.client().timeout >= 300

    gemma = next(tmp_path.rglob("gemma-4-E4B-it-Q4_K_M.gguf"))
    srv.Server(srv.Settings(model=str(gemma))).start()
    command = started[-1]
    assert command[command.index("-ngl") + 1] == "99"
    assert "--fit" not in command and "-ot" not in command


def test_a_model_without_ears_is_not_sent_sound(monkeypatch):
    llama = Llama("http://127.0.0.1:1")
    llama._props = {"modalities": {"vision": True, "audio": False}}
    ask = Ask("どれ？", (b"PNG",), (b"RIFFvoice",))
    fitted = llama.fit(ask)
    assert fitted.images == (b"PNG",) and fitted.audio == ()
    llama._props = {}  # 分からなければ、そのまま
    assert llama.fit(ask) is ask


def test_thinking_is_turned_off_by_both_names(monkeypatch):
    llama = Llama("http://127.0.0.1:1")
    llama._props = {"modalities": {"vision": True}}
    sent: list[dict] = []
    monkeypatch.setattr(llama, "_post", lambda path, body: sent.append(body) or {
        "choices": [{"message": {"content": "はい"}}]})
    assert llama.say(Ask("こんにちは")) == "はい"
    assert sent[0]["chat_template_kwargs"] == {"enable_thinking": False,
                                               "reasoning_effort": "none"}
