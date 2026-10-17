"""2026-10-05、画像を受け取るnative相手を足したため、実入力と確率・失敗を確かめる。"""
import base64
import math

import numpy as np
import pytest
from PIL import Image

from r10.judge.backend import Ask, JudgeGone, JudgeUnavailable
from r10.judge.choice import Judge
from r10.judge.jev_omni import JevOmni, head_scores
from r10.judge.mark_pointer import NONE, choose_mark
from r10.loadsets import find
from r10.loop.brain import Brain
from r10.types import Box


@pytest.fixture
def backend(tmp_path):
    path = tmp_path / "decision-head-f32.npz"
    weight = np.zeros((256, 3840), dtype=np.float32)
    weight[1, 0] = 2
    np.savez(path, mu=np.zeros((1, 3840)), sd=np.ones((1, 3840)),
             **{"linear.weight": weight, "linear.bias": np.zeros(256)})
    return JevOmni("http://localhost:1", head=path)


def test_native_delivers_the_actual_media_and_normalizes_log_probabilities(backend, monkeypatch):
    payloads = []
    hidden = [0.] * 3840
    hidden[0] = 1
    monkeypatch.setattr(backend, "props", lambda: {
        "modalities": {"vision": True, "audio": True}, "media_marker": "<media>"})
    monkeypatch.setattr(backend, "_post", lambda path, body:
        payloads.append((path, body)) or [{"embedding": [hidden]}])
    got = Judge(backend).choose("どれ？", ["赤", "青"], images=[b"png"], audio=[b"wav"], allow_ask=False)
    assert got.choice == "青" and got.margin == pytest.approx(2)
    assert sum(math.exp(x) for x in got.scores.values()) == pytest.approx(1)
    path, body = payloads[0]
    assert path == "/embedding" and body["embd_normalize"] == -1
    assert [base64.b64decode(v) for v in body["content"]["multimodal_data"]] == [b"png", b"wav"]
    assert "<media><media>" in body["content"]["prompt_string"]
    assert "渡していません" not in got.reason
    assert len(payloads) == 1


def test_text_uses_the_pinned_last_token_template(backend, monkeypatch):
    payloads = []
    monkeypatch.setattr(backend, "_post", lambda path, body:
        payloads.append((path, body)) or [{"embedding": [[0.] * 3840]}])
    backend.decide("どれ？", ["a", "b"])
    path, body = payloads[0]
    assert path == "/embeddings"
    assert body["input"].endswith("<|channel>thought\n<channel|>")
    assert not body["input"].startswith("<bos>")


def test_cannot_drop_media_or_generate(backend, monkeypatch):
    monkeypatch.setattr(backend, "props", lambda: {"modalities": {}})
    with pytest.raises(JudgeUnavailable):
        backend.decide("どれ", ["a", "b"], images=[b"png"])
    with pytest.raises(JudgeUnavailable):
        backend.say(Ask("次の一手"), schema={})


@pytest.mark.parametrize("method,args", [("finished", (b"png", "保存", [])),
                                        ("classify", ("保存して",))])
def test_native_failure_is_never_a_false_done_or_default_task(backend, monkeypatch, method, args):
    def fail(*args, **kwargs):
        raise JudgeGone("落ちた")
    monkeypatch.setattr(backend, "decide", fail)
    with pytest.raises(JudgeGone):
        getattr(Brain(backend), method)(*args)


def test_small_probabilities_keep_their_log_gap(backend):
    backend.head["linear.bias"][0] = -1000
    scores = head_scores(np.zeros(3840, dtype=np.float32), backend.head, 2)
    assert scores[0] == -1000 and scores[1] == 0


def test_bad_embedding_is_unavailable(backend, monkeypatch):
    monkeypatch.setattr(backend, "_post", lambda *args: [{"embedding": [[float("nan")]]}])
    with pytest.raises(JudgeUnavailable):
        backend.decide("どれ", ["a", "b"])


@pytest.mark.parametrize("data", [b"", b"broken", b"PK\x03\x04broken"])
def test_broken_head_is_unavailable(tmp_path, data):
    path = tmp_path / "head.npz"
    path.write_bytes(data)
    with pytest.raises(JudgeUnavailable):
        JevOmni("http://localhost:1", head=path)


def test_dropped_connection_retries_the_same_embedding_request(backend, monkeypatch):
    seen = []
    def send(request, path):
        seen.append((path, request.data))
        if len(seen) == 1:
            raise JudgeGone("接続が切れた") from ConnectionRefusedError()
        return [{"embedding": [[0.] * 3840]}]
    revived = []
    backend.revive = lambda why: revived.append(why) or True
    monkeypatch.setattr(backend, "_send", send)
    backend.decide("同じ問い", ["はい", "いいえ"])
    assert len(revived) == 1 and len(seen) == 2 and seen[0] == seen[1]


def test_marks_show_the_image_and_do_not_invent_an_icon_candidate():
    class Choosing:
        def choose(self, question, options, **kwargs):
            assert kwargs["images"][0].startswith(b"\x89PNG")
            assert options == ["印1: 保存", NONE]
            return type("Decision", (), {"choice": NONE})()
    point, candidates = choose_mark(Choosing(), Image.new("RGB", (100, 100)), "歯車",
                                    read=lambda image: [Box("保存", 20, 20, 30, 10)])
    assert point is None and len(candidates) == 1


def test_embedding_loadset_is_excluded_from_pet_and_uses_native_backend(tmp_path):
    ls = find("jev-omni-q4-marks")
    assert not ls.pet_compatible and ls.backend == "jev-omni"
    args = ls.server_args()
    assert args[args.index("--pooling") + 1] == "none"
    assert args[args.index("--embd-normalize") + 1] == "-1"
    assert find("qwen36-35b-fast").pet_compatible


def test_pet_menu_excludes_even_a_custom_native_loadset(tmp_path):
    from r10.pet.app import Pet
    folder = tmp_path / "loadsets"
    folder.mkdir()
    import json
    (folder / "native.json").write_text(json.dumps({"id": "custom-native", "model": "x",
        "backend": "jev-omni", "pet_compatible": True}), encoding="utf-8")
    pet = object.__new__(Pet)
    pet.workspace = tmp_path
    assert all(ls.backend == "llama" for ls in pet.loadsets())


def test_native_measure_skips_json_tasks_and_keeps_probabilities(tmp_path, monkeypatch):
    from r10 import clickbench as cb
    from r10.judge.backend import Scripted
    from r10.loadsets import LoadSet
    class Native(Scripted):
        writes = False
        trace = []
        def decide(self, *args, **kwargs):
            return {"はい": 0., "いいえ": -2.}
    brain = Brain(Native())
    monkeypatch.setattr(cb, "RUNS", tmp_path)
    ls = LoadSet("choice-only", "選ぶだけ", "x", pet_compatible=False)
    got = cb.measure(ls, brain=brain, only="talk", log=lambda text: None)
    import json
    data = json.loads((got / "result.json").read_text(encoding="utf-8"))
    assert data["meta"]["skipped_tasks"] == 22
    assert data["summary"][cb.TALK_KEY]["n"] == 42
    assert "依頼" not in data["summary"]
    assert any(c.meta["loadset"]["id"] == ls.id for c in cb.lineup(cb.FULL))


def test_no_answer_is_never_scored_as_not_done_and_stops_native_run(backend, monkeypatch):
    from r10 import clickbench as cb
    def fail(*args, **kwargs):
        raise JudgeGone("時間切れ")
    monkeypatch.setattr(backend, "decide", fail)
    brain = Brain(backend)
    pointer = find("jev-omni-q4-quarters").pointer(brain)
    case = next(c for c in cb.load_done() if not c.done)
    rows = cb.run(brain, pointer, [], [], dones=[case, case])
    assert len(rows) == 1
    assert not rows[0]["hit"] and rows[0]["error"] == "時間切れ"
    summary = cb.done_summary(rows)
    assert summary["best"] == 0 and summary["open_scores"] == []


def test_fine_pointing_can_reach_small_edge_controls_without_writing_coordinates(backend, monkeypatch):
    from r10.loop.pointer import Pointer
    seen = []
    def choose(self, question, options, **kwargs):
        seen.append(kwargs["images"])
        # 2026-10-05、6段では端の部品に届かなかったため、細分化で端へ届くか確かめる。
        return type("Decision", (), {"choice": options[1], "margin": 5., "scores": {}})()
    brain = Brain(backend)
    monkeypatch.setattr(Judge, "choose", choose)
    picture = Image.new("RGB", (1920, 1080))
    rough = Pointer(brain, method="quarters", check=False).find(picture, "右上", rough=True)
    fine = Pointer(brain, method="quarters-fine", check=False).find(picture, "右上", rough=True)
    assert rough.point[1] == 32
    assert fine.point[1] < 8
    assert len(seen) == 16 and all(images[0].startswith(b"\x89PNG") for images in seen)


def test_probability_gap_summary_uses_sorted_quantiles():
    from r10 import clickbench as cb
    rows = [{"type": "talk", "hit": True, "sec": 1., "margin": 2., "expected": ["chat"],
             "decisions": [{"margin": gap} for gap in [9., 1., 5., 3., 7.]]}]
    got = cb.summarize(rows)["判断の差"]
    assert got["min"] == 1 and got["median"] == 5 and got["max"] == 9
    assert got["p10"] < got["p90"]
