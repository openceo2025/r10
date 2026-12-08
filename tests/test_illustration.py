"""挿絵の生成（r10.illustration）— ネットワークにも ComfyUI にも触らない。

実機の生成は手で確かめる。ここでは、グラフの配線・保存・失敗の伝え方を
固定しておく（qwen_draw.py と同じ配線から外れたら気づけるように）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from r10 import illustration
from r10.illustration import IllustrationError


def test_graph_wires_qwen_image_2_1_like_qwen_draw():
    graph = illustration.build_graph(
        "a soft watercolour escalator handrail", "text, letters",
        width=1216, height=832, seed=7, steps=25)

    assert graph["unet"]["class_type"] == "UnetLoaderGGUF"
    assert graph["unet"]["inputs"]["unet_name"] == "qwen-image-2.1-UC-Q4_K_M.gguf"
    assert graph["cache"]["class_type"] == "QwenImage21Cache"
    assert graph["cache"]["inputs"]["model"] == ["unet", 0]
    assert graph["clip"]["inputs"]["clip_name"] == "qwen3vl_8b_int8_convrot.safetensors"
    assert graph["clip"]["inputs"]["type"] == "qwen_image"
    assert graph["vae"]["inputs"]["vae_name"] == "qwen_image_2.1_vae_bf16.safetensors"
    assert graph["enc"]["class_type"] == "TextEncodeQwenImage21"
    assert graph["enc"]["inputs"]["prompt"] == "a soft watercolour escalator handrail"
    assert graph["enc"]["inputs"]["negative_prompt"] == "text, letters"
    assert graph["enc"]["inputs"]["resolution"] == 1024
    assert graph["latent"]["inputs"] == {"width": 1216, "height": 832, "batch_size": 1}
    assert graph["ks"]["inputs"]["positive"] == ["enc", 0]
    assert graph["ks"]["inputs"]["negative"] == ["enc", 1]
    assert graph["ks"]["inputs"]["latent_image"] == ["latent", 0]
    assert graph["ks"]["inputs"]["seed"] == 7
    assert graph["ks"]["inputs"]["steps"] == 25
    assert graph["ks"]["inputs"]["cfg"] == 1.0
    assert graph["ks"]["inputs"]["sampler_name"] == "euler"
    assert graph["ks"]["inputs"]["scheduler"] == "simple"
    assert graph["dec"]["inputs"] == {"samples": ["ks", 0], "vae": ["vae", 0]}
    assert graph["save"]["inputs"]["images"] == ["dec", 0]


def test_the_header_preset_draws_at_a_multiple_of_eight_and_crops_to_670():
    """note の見出し画像は 1280×670。latent は 8 の倍数なので 672 で描く。"""
    assert (illustration.DEFAULT_WIDTH, illustration.DEFAULT_HEIGHT) == (1280, 670)
    assert illustration.latent_size(1280, 670) == (1280, 672)
    graph = illustration.build_graph("x", "text", width=1280, height=670, seed=1)
    assert graph["latent"]["inputs"] == {"width": 1280, "height": 672, "batch_size": 1}


def test_crop_to_size_takes_the_middle_and_leaves_an_exact_match_alone():
    cropped, size = illustration.crop_to_size(_png_bytes(1280, 672, "red"), 1280, 670)
    assert size == (1280, 670)
    import io
    from PIL import Image
    with Image.open(io.BytesIO(cropped)) as image:
        assert image.size == (1280, 670)

    same = _png_bytes(640, 480, "white")
    passed, size = illustration.crop_to_size(same, 640, 480)
    assert passed == same and size == (640, 480)


def test_crop_to_size_refuses_an_image_smaller_than_requested():
    with pytest.raises(IllustrationError) as exc:
        illustration.crop_to_size(_png_bytes(100, 100, "blue"), 1280, 670)
    assert "小さい" in str(exc.value)


def _png_bytes(width: int, height: int, colour: str) -> bytes:
    import io

    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), colour)
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width // 2, height // 2], fill="white")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_generate_submits_waits_and_saves_the_image(tmp_path: Path, monkeypatch):
    calls: list[tuple[str, object, bool]] = []

    def fake_api(base, path, data=None, *, raw=False, timeout=60.0):
        calls.append((path, data, raw))
        if path == "/prompt":
            graph = json.loads(data)["prompt"]
            assert graph["enc"]["inputs"]["prompt"] == "a quiet illustration"
            return {"prompt_id": "p-1"}
        if path == "/history/p-1":
            return {"p-1": {
                "status": {"status_str": "success", "completed": True},
                "outputs": {"save": {"images": [
                    {"filename": "r10_0001.png", "subfolder": "", "type": "output"}]}},
            }}
        if path.startswith("/view?"):
            assert "filename=r10_0001.png" in path
            return _png_bytes(1280, 672, "red")
        raise AssertionError(path)

    monkeypatch.setattr(illustration, "_api", fake_api)
    out = tmp_path / "illustrations" / "escalator.png"

    result = illustration.generate(
        "a quiet illustration", out, negative="text", seed=11, steps=20, poll=0)

    import io
    from PIL import Image
    with Image.open(io.BytesIO(out.read_bytes())) as image:
        assert image.size == (1280, 670)
    assert result["seed"] == 11 and result["prompt_id"] == "p-1"
    assert (result["width"], result["height"]) == (1280, 670)
    assert [path for path, _, _ in calls] == [
        "/prompt", "/history/p-1",
        "/view?filename=r10_0001.png&subfolder=&type=output",
    ]


def test_generate_reports_a_comfy_error_with_its_messages(tmp_path: Path, monkeypatch):
    def fake_api(base, path, data=None, *, raw=False, timeout=60.0):
        if path == "/prompt":
            return {"prompt_id": "p-2"}
        return {"p-2": {"status": {"status_str": "error", "messages": [
            ["execution_error", {"exception_message": "out of memory"}]]}}}

    monkeypatch.setattr(illustration, "_api", fake_api)
    with pytest.raises(IllustrationError) as exc:
        illustration.generate("x", tmp_path / "x.png", poll=0)
    assert "out of memory" in str(exc.value)


def test_generate_says_it_cannot_reach_comfy(tmp_path: Path, monkeypatch):
    def fake_api(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(illustration, "_api", fake_api)
    with pytest.raises(IllustrationError) as exc:
        illustration.generate("x", tmp_path / "x.png")
    assert "ComfyUI に接続できません" in str(exc.value)


def test_generate_refuses_an_empty_prompt(tmp_path: Path):
    with pytest.raises(IllustrationError) as exc:
        illustration.generate("  ", tmp_path / "x.png")
    assert "プロンプト" in str(exc.value)


def test_ready_tells_a_running_server_from_a_missing_one(monkeypatch):
    monkeypatch.setattr(illustration, "_api", lambda *a, **k: {"system": {}})
    assert illustration.ready()
    monkeypatch.setattr(
        illustration, "_api", lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
    assert not illustration.ready()


# ---------------------------------------------------------------------------
# 自分が起動した ComfyUI の解放（2026-11-23 社長「使い終わったら解放」）
# ---------------------------------------------------------------------------


class _FakeProcess:
    def __init__(self, pid: int = 4321):
        self.pid = pid
        self.alive = True

    def poll(self):
        return None if self.alive else 0

    def wait(self, timeout=None):
        self.alive = False
        return 0


class _Done:
    def __init__(self, returncode: int = 0):
        self.returncode = returncode


def _fake_comfy(monkeypatch, tmp_path, *, ready_after_launch: bool = True,
                pid: int = 4321):
    """ensure_server が tmp_path のバッチで起動し、起動後に応答する状態にする。"""
    monkeypatch.setattr(illustration, "COMFY_HOME", str(tmp_path))
    (tmp_path / illustration.COMFY_BAT).write_text("@echo off\n", encoding="utf-8")
    state = {"ready": False, "commands": []}

    def fake_ready(*args, **kwargs):
        return state["ready"]

    def fake_popen(command, **kwargs):
        state["commands"].append(list(command))
        state["ready"] = ready_after_launch
        return _FakeProcess(pid)

    monkeypatch.setattr(illustration, "ready", fake_ready)
    monkeypatch.setattr(illustration.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        illustration, "_process_info",
        lambda proc_id: {"pid": int(proc_id), "created": 100.0,
                         "exe": r"C:\Windows\System32\cmd.exe"})
    monkeypatch.setattr(illustration, "_LAUNCHED", {})
    return state


def test_release_server_frees_the_model_and_stops_the_one_it_launched(
        tmp_path: Path, monkeypatch):
    _fake_comfy(monkeypatch, tmp_path)
    freed: list[tuple[str, dict, bool]] = []

    def fake_api(base, path, data=None, **kwargs):
        # ComfyUI の /free は 200 と空の本文を返す（JSON ではない）。
        freed.append((path, json.loads(data), bool(kwargs.get("raw"))))
        return b""

    monkeypatch.setattr(illustration, "_api", fake_api)
    runs: list[list[str]] = []
    monkeypatch.setattr(
        illustration.subprocess, "run",
        lambda command, **kwargs: runs.append(list(command)) or _Done(0))

    assert illustration.ensure_server() is True
    result = illustration.release_server()

    assert freed == [("/free", {"unload_models": True, "free_memory": True}, True)]
    assert runs == [["taskkill", "/PID", "4321", "/T", "/F"]]
    assert result == {"server": illustration.DEFAULT_SERVER, "launched": True,
                      "freed": True, "stopped": True, "pid": 4321}


def test_release_server_leaves_a_comfy_it_did_not_start_alone(monkeypatch):
    monkeypatch.setattr(illustration, "ready", lambda *a, **k: True)
    monkeypatch.setattr(illustration, "_LAUNCHED", {})
    calls: list[tuple] = []
    runs: list[tuple] = []
    monkeypatch.setattr(illustration, "_api", lambda *a, **k: calls.append(a) or {})
    monkeypatch.setattr(illustration.subprocess, "run", lambda *a, **k: runs.append(a))

    assert illustration.ensure_server() is False
    result = illustration.release_server()

    assert calls == [] and runs == []
    assert result == {"server": illustration.DEFAULT_SERVER, "launched": False,
                      "freed": False, "stopped": False, "pid": None}


def test_release_server_does_not_stop_a_pid_that_is_no_longer_ours(
        tmp_path: Path, monkeypatch):
    _fake_comfy(monkeypatch, tmp_path)
    monkeypatch.setattr(illustration, "_api", lambda *a, **k: {})
    runs: list[list[str]] = []
    monkeypatch.setattr(
        illustration.subprocess, "run",
        lambda command, **kwargs: runs.append(list(command)) or _Done(0))

    assert illustration.ensure_server() is True
    # 起動したあとで PID が使い回され、起動時刻の違う別のプロセスになっていた。
    monkeypatch.setattr(
        illustration, "_process_info",
        lambda proc_id: {"pid": int(proc_id), "created": 999.0,
                         "exe": r"C:\Windows\System32\cmd.exe"})

    result = illustration.release_server()

    assert runs == []
    assert result["stopped"] is False


def test_ensure_server_cleans_up_a_launch_that_never_answers(
        tmp_path: Path, monkeypatch):
    _fake_comfy(monkeypatch, tmp_path, ready_after_launch=False)
    monkeypatch.setattr(illustration, "_api", lambda *a, **k: {})
    runs: list[list[str]] = []
    monkeypatch.setattr(
        illustration.subprocess, "run",
        lambda command, **kwargs: runs.append(list(command)) or _Done(0))

    with pytest.raises(IllustrationError):
        illustration.ensure_server(wait=0)

    assert runs == [["taskkill", "/PID", "4321", "/T", "/F"]]
    assert illustration._LAUNCHED == {}


def test_cli_releases_a_server_it_launched(tmp_path: Path, monkeypatch):
    released: list[tuple] = []
    monkeypatch.setattr(illustration, "ensure_server", lambda *a, **k: True)
    monkeypatch.setattr(illustration, "release_server",
                        lambda *a, **k: released.append(a) or {})
    monkeypatch.setattr(illustration, "generate",
                        lambda *a, **k: {"width": 1280, "height": 670})

    code = illustration.main(
        ["--prompt", "x", "--out", str(tmp_path / "x.png"), "--launch"])

    assert code == 0
    assert released == [(None,)]


def test_cli_keep_leaves_a_server_it_launched(tmp_path: Path, monkeypatch):
    released: list[tuple] = []
    monkeypatch.setattr(illustration, "ensure_server", lambda *a, **k: True)
    monkeypatch.setattr(illustration, "release_server",
                        lambda *a, **k: released.append(a) or {})
    monkeypatch.setattr(illustration, "generate",
                        lambda *a, **k: {"width": 1280, "height": 670})

    code = illustration.main(
        ["--prompt", "x", "--out", str(tmp_path / "x.png"),
         "--launch", "--keep"])

    assert code == 0
    assert released == []


def test_cli_releases_the_server_when_drawing_fails(tmp_path: Path, monkeypatch):
    released: list[tuple] = []
    monkeypatch.setattr(illustration, "ensure_server", lambda *a, **k: True)
    monkeypatch.setattr(illustration, "release_server",
                        lambda *a, **k: released.append(a) or {})

    def boom(*args, **kwargs):
        raise IllustrationError("out of memory")

    monkeypatch.setattr(illustration, "generate", boom)

    code = illustration.main(
        ["--prompt", "x", "--out", str(tmp_path / "x.png"), "--launch"])

    assert code == 1
    assert released == [(None,)]


# ---------------------------------------------------------------------------
# 使い回した ComfyUI からモデルだけ降ろす（2026-11-25、P42）
# ---------------------------------------------------------------------------


def test_free_models_unloads_the_model_on_a_server_it_reused(monkeypatch):
    calls: list[tuple[str, bytes | None, dict]] = []

    def fake_api(base, path, data=None, **kwargs):
        calls.append((path, data, kwargs))
        if path == "/queue":
            return {"queue_running": [], "queue_pending": []}
        return b""  # /free は 200 と空の本文

    monkeypatch.setattr(illustration, "_api", fake_api)
    gpus = [{"used_mib": 10023, "total_mib": 12288, "free_mib": 2265, "count": 1},
            {"used_mib": 1700, "total_mib": 12288, "free_mib": 10588, "count": 1}]
    monkeypatch.setattr(illustration, "gpu_memory",
                        lambda: gpus.pop(0) if len(gpus) > 1 else gpus[0])
    monkeypatch.setattr(
        illustration.subprocess, "run",
        lambda *a, **k: pytest.fail("モデルを降ろすだけで、プロセスは止めない"))

    result = illustration.free_models(settle=0)

    assert [call[0] for call in calls] == ["/queue", "/free"]
    assert json.loads(calls[1][1]) == {"unload_models": True, "free_memory": True}
    assert calls[1][2].get("raw") is True
    assert result["freed"] is True
    assert result["stopped"] is False
    assert result["launched"] is False
    assert result["reason"] == "freed"
    assert result["queue"] == {"running": 0, "pending": 0}
    assert result["gpu"]["before"]["used_mib"] == 10023
    assert result["gpu"]["after"]["used_mib"] == 1700
    assert result["gpu"]["reduced"] is True


def test_free_models_does_not_unload_while_another_job_is_running(monkeypatch):
    calls: list[str] = []

    def fake_api(base, path, data=None, **kwargs):
        calls.append(path)
        return {"queue_running": [[1]], "queue_pending": []}

    monkeypatch.setattr(illustration, "_api", fake_api)
    monkeypatch.setattr(illustration, "gpu_memory",
                        lambda: pytest.fail("降ろさないときは GPU を測る必要はない"))

    result = illustration.free_models()

    assert calls == ["/queue"]
    assert result["freed"] is False
    assert result["reason"] == "queue_busy"
    assert result["queue"] == {"running": 1, "pending": 0}


def test_free_models_keeps_the_model_when_the_queue_cannot_be_read(monkeypatch):
    import urllib.error

    monkeypatch.setattr(
        illustration, "_api",
        lambda *a, **k: (_ for _ in ()).throw(
            urllib.error.URLError("connection refused")))

    result = illustration.free_models()

    assert result["freed"] is False
    assert result["reason"] == "queue_unreadable"
    assert result["queue"] is None


def test_free_models_reports_a_failed_free_without_raising(monkeypatch):
    import urllib.error

    def fake_api(base, path, data=None, **kwargs):
        if path == "/queue":
            return {"queue_running": [], "queue_pending": []}
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(illustration, "_api", fake_api)
    monkeypatch.setattr(illustration, "gpu_memory",
                        lambda: {"used_mib": 9000, "total_mib": 12288,
                                 "free_mib": 3288, "count": 1})

    result = illustration.free_models(settle=0)

    assert result["freed"] is False
    assert result["reason"].startswith("free_failed")
    assert result["gpu"]["after"] is None


def test_gpu_memory_reads_the_numbers_from_nvidia_smi(monkeypatch):
    monkeypatch.setattr(
        illustration.subprocess, "run",
        lambda command, **kwargs: type("Done", (), {
            "returncode": 0, "stdout": "10023, 12288\n", "stderr": ""})())

    assert illustration.gpu_memory() == {
        "used_mib": 10023, "total_mib": 12288, "free_mib": 2265, "count": 1}


def test_gpu_memory_returns_none_when_nvidia_smi_is_not_available(monkeypatch):
    monkeypatch.setattr(
        illustration.subprocess, "run",
        lambda command, **kwargs: type("Done", (), {
            "returncode": 9, "stdout": "", "stderr": "no devices"})())

    assert illustration.gpu_memory() is None

    def missing(command, **kwargs):
        raise OSError("nvidia-smi not found")

    monkeypatch.setattr(illustration.subprocess, "run", missing)

    assert illustration.gpu_memory() is None


def test_queue_state_returns_none_when_the_server_does_not_answer(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(illustration, "_api", boom)

    assert illustration.queue_state() is None
