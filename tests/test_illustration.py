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
