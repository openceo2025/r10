"""前の起動の残りものと、足りないものの言い方（D-054）。

* 管理画面を閉じても llama-server は残る。次に開いたとき、**別のモデルの
  まま残っていたら立て直す**。実験室で切り替えても必ず gemma になった
* NDLOCR-Lite が要るものが足りないなら、NDL を「使える」と言わない。
  言うと自動選択で選ばれ、読む瞬間に落ちた
* 足りないものは**入る組の名前で**言う。networkx が足りないのに
  「pip install -e .」と言われ、何度打っても直らなかった
"""

from __future__ import annotations

from types import SimpleNamespace

from r10 import needs
from r10.judge import server as server_module
from r10.judge.server import Server, Settings


def _settings(model: str = "") -> Settings:
    settings = Settings()
    settings.model = model
    return settings


def test_a_server_left_with_another_model_is_noticed():
    wanted = r"C:\models\gemma-4-12B-it-QAT-Q4_0.gguf"
    server = Server(_settings(wanted))
    assert server._wrong_model("gemma-4-E4B-it-Q4_K_M.gguf（vision、audio）@ x")
    assert not server._wrong_model("gemma-4-12B-it-QAT-Q4_0.gguf（vision）@ x")


def test_with_no_model_chosen_whatever_runs_is_fine():
    assert not Server(_settings("")).\
        _wrong_model("gemma-4-E4B-it-Q4_K_M.gguf（vision）@ x")


def _fake_run(netstat: str, tasklist: str, killed: list):
    def run(command, **_kw):
        if command[0] == "netstat":
            return SimpleNamespace(stdout=netstat)
        if command[0] == "tasklist":
            return SimpleNamespace(stdout=tasklist)
        killed.append(command)
        return SimpleNamespace(stdout="")
    return run


NETSTAT = """
  プロトコル  ローカル アドレス      外部アドレス          状態            PID
  TCP         127.0.0.1:8089         0.0.0.0:0              LISTENING       13488
  TCP         127.0.0.1:18089        0.0.0.0:0              LISTENING       999
"""


def test_the_listener_on_the_port_is_found(monkeypatch):
    monkeypatch.setattr(server_module.sys, "platform", "win32")
    monkeypatch.setattr(server_module.subprocess, "run", _fake_run(
        NETSTAT, '"llama-server.exe","13488","Console","1","1,473,948 K"', []))
    assert server_module.listener(8089) == (13488, "llama-server.exe")
    assert server_module.listener(9999) == (0, "")


def test_someone_elses_server_on_the_port_is_left_alone(monkeypatch):
    """同じポートで LM Studio が動いていたら、それは人のもの。落とさない。"""
    killed: list = []
    monkeypatch.setattr(server_module.sys, "platform", "win32")
    monkeypatch.setattr(server_module.subprocess, "run", _fake_run(
        NETSTAT, '"LM Studio.exe","13488","Console","1","1 K"', killed))
    assert not Server(_settings("x.gguf")).stop_whatever_listens()
    assert killed == []


def test_ndl_is_not_offered_when_its_own_needs_are_missing(monkeypatch, tmp_path):
    from r10.ocr import ndl

    root = tmp_path / "ndlocr-lite"
    (root / "src" / "model").mkdir(parents=True)
    (root / "src" / "ocr.py").write_text("", encoding="utf-8")
    (root / "src" / "model" / "deim-s-1024x1024.onnx").write_bytes(b"")
    monkeypatch.setattr(ndl, "_importable", lambda name: name != "networkx")
    usable, detail = ndl.NdlOcr(install=root).available()
    assert not usable
    assert "networkx" in detail and "ocr-ndl" in detail


def test_a_missing_extra_names_the_extra_not_the_bare_install():
    report = needs.report([needs.of_missing("networkx")])
    assert 'pip install -e ".[ocr-ndl]"' in report
    assert "pip install -e .\n" not in report


def test_a_missing_core_module_still_says_the_plain_install():
    assert needs.install_line([needs.of_missing("mss")]) == needs.INSTALL


def test_an_unknown_module_is_named_as_it_is():
    assert needs.install_line([needs.of_missing("foo.bar")]) == "pip install foo"


def test_a_model_picked_in_the_lab_beats_the_environment(monkeypatch, tmp_path):
    """R10_JUDGE_MODEL は既定。保存した選択が勝つ（D-060）。"""
    import json

    from r10.judge.server import ENV_MODEL

    monkeypatch.setenv(ENV_MODEL, r"C:\models\env.gguf")
    path = tmp_path / "judge.json"
    assert Settings.load(path).model == r"C:\models\env.gguf"  # 何も選んでいない
    path.write_text(json.dumps({"model": r"C:\models\picked.gguf"}), encoding="utf-8")
    assert Settings.load(path).model == r"C:\models\picked.gguf"


def test_a_settings_file_that_is_not_an_object_does_not_stop_start_up(tmp_path):
    path = tmp_path / "judge.json"
    path.write_text("[1, 2]", encoding="utf-8")
    assert Settings.load(path).url
