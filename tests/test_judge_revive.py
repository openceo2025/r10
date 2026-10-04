"""頭（llama-server）が落ちたとき — 立て直して、同じ問いを聞き直す（D-075）。

2026-10-04、Qwen3.6-35B-A3B が 6 時間 40 分・約 2300 問のあとに CUDA の illegal memory
access で落ちた。r10 は立て直さず、つながらないことを「質問」として人に見せて止まった。

モデルもネットワークも要らない。HTTP の手前（urlopen）と、立ち上げ（ensure）を差し替える。
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import urllib.error

import pytest

from r10.judge import backend as B
from r10.judge import server as srv
from r10.judge.backend import Ask, JudgeGone, JudgeUnavailable, Llama, dropped


class Answer:
    def __init__(self, content: str = "", *, body: dict | None = None):
        self.body = json.dumps(body if body is not None else
                               {"choices": [{"message": {"content": content}}]}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.body


def falls_once(monkeypatch, error: BaseException, content: str = "はい") -> list:
    """1 回目は ``error``、2 回目からは答える llama-server（何を持つかの /props はいつも答える）。"""
    calls = []

    def urlopen(request, timeout=None):
        if request.full_url.endswith("/props"):
            return Answer(body={"modalities": {"vision": True}})
        calls.append(request.full_url)
        if len(calls) == 1:
            raise error
        return Answer(content)

    monkeypatch.setattr(B.urllib.request, "urlopen", urlopen)
    return calls


def test_a_dropped_connection_is_told_from_a_slow_answer():
    assert dropped(ConnectionResetError(10054, "強制的に切断"))
    assert dropped(urllib.error.URLError(ConnectionRefusedError(10061, "拒否")))
    assert dropped(http.client.RemoteDisconnected("closed"))
    assert not dropped(TimeoutError("timed out"))
    assert not dropped(urllib.error.URLError(socket.timeout("timed out")))
    assert not dropped(None)


def test_when_the_server_falls_it_is_revived_and_asked_again(monkeypatch):
    calls = falls_once(monkeypatch, ConnectionResetError(10054, "強制的に切断"))
    revived = []
    llama = Llama("http://127.0.0.1:8089", revive=lambda why: revived.append(why) or True)
    assert llama.say(Ask("済んだ？")) == "はい"
    assert len(calls) == 2 and len(revived) == 1
    assert "つながりません" in revived[0]


def test_without_a_way_to_revive_the_fall_is_told(monkeypatch):
    falls_once(monkeypatch, urllib.error.URLError(ConnectionRefusedError(10061, "拒否")))
    with pytest.raises(JudgeGone):
        Llama("http://127.0.0.1:8089").say(Ask("済んだ？"))
    falls_once(monkeypatch, urllib.error.URLError(ConnectionRefusedError(10061, "拒否")))
    with pytest.raises(JudgeGone):  # 立て直せなかった
        Llama("http://127.0.0.1:8089", revive=lambda why: False).say(Ask("済んだ？"))


def test_a_slow_answer_is_not_a_reason_to_restart(monkeypatch):
    falls_once(monkeypatch, TimeoutError("timed out"))
    revived = []
    with pytest.raises(JudgeGone):
        Llama("http://127.0.0.1:8089",
              revive=lambda why: revived.append(why) or True).say(Ask("済んだ？"))
    assert not revived


def test_a_bad_answer_is_not_a_fall(monkeypatch):
    def urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, None)

    monkeypatch.setattr(B.urllib.request, "urlopen", urlopen)
    with pytest.raises(JudgeUnavailable) as caught:
        Llama("http://127.0.0.1:8089", revive=lambda why: True).score(Ask("q"), ["A", "B"])
    assert not isinstance(caught.value, JudgeGone)


# ---------------------------------------------------------------------------
# 立て直す（Server.revive）
# ---------------------------------------------------------------------------


def fake_server(monkeypatch, *, start_seconds: float = 0.0):
    server = srv.Server(srv.Settings(autostart=True))
    state = {"alive": False, "starts": 0, "told": 0}

    def ensure(*, timeout=None, log=None):
        time.sleep(start_seconds)
        state["starts"] += 1
        state["alive"] = True
        return server.client()

    monkeypatch.setattr(server, "alive", lambda: state["alive"])
    monkeypatch.setattr(server, "ensure", ensure)
    monkeypatch.setattr(srv, "listener", lambda port: (0, ""))
    monkeypatch.delenv(srv.ENV_OFF, raising=False)
    server.on_revive = lambda: state.__setitem__("told", state["told"] + 1)
    return server, state


def test_a_fallen_server_is_started_again_and_the_person_is_told(monkeypatch):
    server, state = fake_server(monkeypatch)
    said = []
    server._say = said.append
    assert server.revive("判定器（http://127.0.0.1:8089）につながりません: [WinError 10054]")
    assert state["starts"] == 1 and state["told"] == 1
    assert "落ちていました" in said[0] and "10054" in said[0]
    assert server.revive("もう一度")  # 動いていれば立て直さない
    assert state["starts"] == 1


def test_many_threads_noticing_at_once_restart_it_once(monkeypatch):
    server, state = fake_server(monkeypatch, start_seconds=0.2)
    results = []
    threads = [threading.Thread(target=lambda: results.append(server.revive("切れた")))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [True] * 4 and state["starts"] == 1


def test_a_server_that_keeps_falling_is_given_up(monkeypatch):
    server, state = fake_server(monkeypatch)
    said = []
    server._say = said.append
    for _ in range(srv.REVIVE_LIMIT):
        assert server.revive("切れた")
        state["alive"] = False  # また落ちた
    assert not server.revive("切れた")
    assert state["starts"] == srv.REVIVE_LIMIT
    assert "もう立て直しません" in said[-1]


def test_the_judge_handed_out_knows_how_to_revive(monkeypatch):
    server = srv.Server(srv.Settings(autostart=True))
    monkeypatch.setattr(Llama, "available", lambda self: (True, "model.gguf（vision）"))
    monkeypatch.setattr(server, "_wrong_model", lambda detail: False)
    assert server.ensure().revive == server.revive


def test_the_log_of_a_fall_is_kept_when_starting_again(tmp_path, monkeypatch):
    monkeypatch.setenv("TEMP", str(tmp_path))
    server = srv.Server(srv.Settings(autostart=True))
    log = server.log_file()
    log.parent.mkdir(parents=True)
    log.write_text("E CUDA error: an illegal memory access was encountered\n", encoding="utf-8")
    assert "illegal memory access" in server.tail()  # 自分で立てていなくても読める
    monkeypatch.setattr(srv, "find_exe", lambda: tmp_path / "llama-server.exe")
    monkeypatch.setattr(srv, "pick_model", lambda settings: srv.Model(tmp_path / "m.gguf", None))
    monkeypatch.setattr(srv.subprocess, "Popen", lambda *a, **k: type("P", (), {"pid": 1})())
    server.start()
    kept = log.with_suffix(".prev.log").read_text(encoding="utf-8")
    assert "illegal memory access" in kept


def test_the_log_of_each_fall_is_kept_with_its_time(tmp_path, monkeypatch):
    monkeypatch.setenv("TEMP", str(tmp_path))
    server, state = fake_server(monkeypatch)
    said = []
    server._say = said.append
    log = server.log_file()
    log.parent.mkdir(parents=True)
    log.write_text("E CUDA error: an illegal memory access was encountered\n", encoding="utf-8")
    assert server.revive("切れた")
    kept = list(log.parent.glob("llama-server-crash-*.log"))
    assert len(kept) == 1 and "illegal memory access" in kept[0].read_text(encoding="utf-8")
    assert "illegal memory access" in said[0] and str(kept[0]) in said[0]
