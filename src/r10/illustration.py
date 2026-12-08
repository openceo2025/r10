"""挿絵を描く — ローカルの ComfyUI と Qwen-Image 2.1。

note に貼る挿絵を、この PC の ComfyUI（既定 http://127.0.0.1:8189）で作る。
配線は ``ステイルメイト/manga/Qwen/qwen_draw.py`` と同じ（ComfyUI 同梱の
「Qwen-Image-2.1-GGUF」のグラフ）。違いは、参照画像を使わず、1 枚の挿絵の
ためのプロンプトを渡すところだけ。

    from r10 import illustration

    illustration.generate("soft watercolour …", "illustrations/escalator.png")

    python -m r10.illustration --prompt "…" --out 挿絵.png
    python -m r10.illustration --prompts illustration-prompts.yaml --out illustrations/
    python -m r10.illustration --prompt "…" --out 見出し.png --header

既定の仕上がりは note の見出し画像に合わせた 1280×670。ComfyUI には 8 の
倍数（1280×672）で渡し、受け取ったあとに中央を切り出す。

**ライセンス**: Qwen-Image 2.1 は Qwen Research License（非商用のみ）。
この会社では、にっちの無料の note 記事の挿絵に使う、と社長が決めている。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_SERVER = "http://127.0.0.1:8189"
SERVER_ENV = "R10_COMFY"

# ComfyUI のフォルダと起動用のバッチ（この PC の場所）。R10_COMFY_HOME で変えられる。
COMFY_HOME = os.environ.get(
    "R10_COMFY_HOME",
    r"E:\stablediffusion\comfyUI\ComfyUI_windows_portable_qwen21\ComfyUI_windows_portable",
)
COMFY_BAT = "run_qwen21_lowvram.bat"

UNET = "qwen-image-2.1-UC-Q4_K_M.gguf"
CLIP = "qwen3vl_8b_int8_convrot.safetensors"
VAE = "qwen_image_2.1_vae_bf16.safetensors"

# 文字を描かせないための共通の否定。硬貨・電池の「無地」は各プロンプトで足す。
NEGATIVE = (
    "text, letters, numbers, words, watermark, signature, logo, caption, "
    "speech bubble, frame, border, photorealistic, 3d render, deformed, "
    "extra objects, clutter"
)

DEFAULT_WIDTH = 1280
DEFAULT_HEIGHT = 670
# 見出し画像（note の記事画像）の推奨は 1280×670（約 1.91:1）。`--header` でも同じ。
HEADER_WIDTH = 1280
HEADER_HEIGHT = 670
# ComfyUI の latent は 8 の倍数。1280×670 はそのままでは描けないので、
# 縦を 672 に上げて描き、受け取ったあと中央を 670 に切り出す。
LATENT_ALIGN = 8
DEFAULT_STEPS = 25
DEFAULT_TIMEOUT = 900.0  # 初回のモデル読み込み（約3分）＋1枚（約70秒）に余裕をみる


def latent_size(width: int, height: int) -> tuple[int, int]:
    """ComfyUI に渡す大きさ。8 の倍数に切り上げる（縮めない）。"""
    def up(value: int) -> int:
        return max(LATENT_ALIGN, (int(value) + LATENT_ALIGN - 1)
                   // LATENT_ALIGN * LATENT_ALIGN)
    return up(width), up(height)


def crop_to_size(data: bytes, width: int, height: int) -> tuple[bytes, tuple[int, int]]:
    """受け取った画像を、ちょうど ``width``×``height`` にする。

    バイト列を書き出す前にここを通す。中央を基準に切り出すので、被写体を
    真ん中に描かせておけば左右（または上下）が少しだけ落ちる。
    すでにその大きさなら、バイト列はそのまま返す（再圧縮しない）。
    """
    import io

    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as opened:
            image = opened.convert("RGB")
            size = image.size
            if size == (int(width), int(height)):
                return data, size
            if size[0] < width or size[1] < height:
                raise IllustrationError(
                    f"描けた絵が {size[0]}×{size[1]} で、指定の {width}×{height} "
                    "より小さいため切り出せません")
            left = (size[0] - int(width)) // 2
            top = (size[1] - int(height)) // 2
            cropped = image.crop((left, top, left + int(width), top + int(height)))
    except IllustrationError:
        raise
    except Exception as exc:  # noqa: BLE001 - PIL の例外は種類が多い
        raise IllustrationError(f"受け取った絵を画像として読めませんでした: {exc}") from exc

    buffer = io.BytesIO()
    cropped.save(buffer, "PNG")
    return buffer.getvalue(), (int(width), int(height))


class IllustrationError(RuntimeError):
    """挿絵を作れなかった。理由は人にそのまま出す。"""


def server_url(server: str | None = None) -> str:
    """使う ComfyUI の URL。引数 > 環境変数 > 既定。"""
    return (server or os.environ.get(SERVER_ENV) or DEFAULT_SERVER).rstrip("/")


def build_graph(
    prompt: str,
    negative: str = NEGATIVE,
    *,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    seed: int,
    steps: int = DEFAULT_STEPS,
) -> dict[str, Any]:
    """ComfyUI の API 形式のグラフを組む（qwen_draw.build_graph と同じ配線）。

    ``width`` / ``height`` は**仕上がりの大きさ**。ComfyUI の latent は 8 の
    倍数しか取らないので、ここで切り上げて渡す（1280×670 → 1280×672）。
    受け取ったあとに :func:`crop_to_size` で仕上がりの大きさへ切り出す。
    """
    latent_width, latent_height = latent_size(width, height)
    return {
        "unet": {
            "class_type": "UnetLoaderGGUF",
            "inputs": {"unet_name": UNET},
        },
        "cache": {
            "class_type": "QwenImage21Cache",
            "inputs": {"model": ["unet", 0], "device": "auto", "dtype": "default"},
        },
        "clip": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": CLIP, "type": "qwen_image", "device": "default"},
        },
        "vae": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": VAE},
        },
        "enc": {
            "class_type": "TextEncodeQwenImage21",
            "inputs": {
                "clip": ["clip", 0],
                "vae": ["vae", 0],
                "prompt": prompt,
                "negative_prompt": negative,
                "resolution": 1024,
            },
        },
        "latent": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": latent_width, "height": latent_height, "batch_size": 1},
        },
        "ks": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["cache", 0],
                "positive": ["enc", 0],
                "negative": ["enc", 1],
                "latent_image": ["latent", 0],
                "seed": int(seed),
                "steps": int(steps),
                "cfg": 1.0,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1.0,
            },
        },
        "dec": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["ks", 0], "vae": ["vae", 0]},
        },
        "save": {
            "class_type": "SaveImage",
            "inputs": {"images": ["dec", 0], "filename_prefix": "r10_illustration"},
        },
    }


# ---------------------------------------------------------------------------
# ComfyUI とのやりとり
# ---------------------------------------------------------------------------


def _api(
    base: str,
    path: str,
    data: bytes | None = None,
    *,
    raw: bool = False,
    timeout: float = 60.0,
) -> Any:
    request = urllib.request.Request(base + path, data=data)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
    return body if raw else json.loads(body)


def ready(server: str | None = None, *, timeout: float = 3.0) -> bool:
    """ComfyUI が応答するか。起動していないだけなら False。"""
    try:
        _api(server_url(server), "/system_stats", timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError):
        return False
    return True


# 自分で起動した ComfyUI（サーバーの URL → 起動の記録）。release_server が使う。
# もともと動いていた ComfyUI はここに入らない（止めてはいけないもの。P31）。
_LAUNCHED: dict[str, dict[str, Any]] = {}


def _process_info(pid: int) -> dict[str, Any] | None:
    """PID の実行ファイルと起動時刻（UNIX 時間）。読めなければ None。

    自分が起動したプロセスを、あとで同じものだと確かめるために使う。
    プロセスがもう無いとき（PID が使い回されたときも）None。
    """
    if os.name != "nt" or int(pid) <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:  # noqa: BLE001 - ctypes が無い環境では照合できない
        return None
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD,
            wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
    except (AttributeError, OSError):
        return None
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        created = wintypes.FILETIME()
        exited = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not kernel32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exited),
                ctypes.byref(kernel), ctypes.byref(user)):
            return None
        ticks = (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
        when = ticks / 1e7 - 11644473600.0  # FILETIME → UNIX 時間
        buffer = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buffer))
        exe = ""
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            exe = buffer.value
        return {"pid": int(pid), "created": when, "exe": exe}
    finally:
        kernel32.CloseHandle(handle)


def _launch_record(process: Any, bat: Path) -> dict[str, Any]:
    """起動したプロセスの記録。あとで「同じものか」を照合できるようにする。"""
    info = _process_info(getattr(process, "pid", 0)) or {}
    return {
        "pid": int(getattr(process, "pid", 0) or 0),
        "exe": str(info.get("exe") or ""),
        "created": info.get("created"),
        "process": process,
        "bat": str(bat),
        "started_at": time.time(),
    }


def _still_ours(record: dict[str, Any]) -> bool:
    """その PID が、いまも自分が起動したプロセスか（起動時刻と実行ファイルで照合）。"""
    pid = int(record.get("pid") or 0)
    if pid <= 0:
        return False
    info = _process_info(pid)
    if info is None:
        # 起動時刻を読めないときは、Popen の持ち手が生きていることだけを根拠にする。
        # 持ち手が生きた同じプロセスを指しているので、PID の使い回しは起きない。
        poll = getattr(record.get("process"), "poll", None)
        return callable(poll) and poll() is None
    wanted = str(record.get("exe") or "")
    if wanted and os.path.basename(info.get("exe") or "").lower() \
            != os.path.basename(wanted).lower():
        return False
    created = record.get("created")
    if created is not None \
            and abs(float(info.get("created") or 0) - float(created)) > 2.0:
        return False
    return True


def ensure_server(
    server: str | None = None,
    *,
    launch: bool = True,
    wait: float = 300.0,
) -> bool:
    """ComfyUI が動いていることを確かめる。必要なら起動する。

    戻り値は「自分で起動したか」。呼んだ側が、終了時に止めてよいかを決められる。
    起動した場合は ComfyUI の窓を前に出さない（``CREATE_NO_WINDOW``）。
    自分で起動したプロセスは、サーバーの URL ごとに覚えておき、
    :func:`release_server` で解放できるようにする。
    """
    base = server_url(server)
    if ready(base):
        return False
    if not launch:
        raise IllustrationError(
            f"ComfyUI が動いていません（{base}）。\n"
            f"  {COMFY_HOME}\\{COMFY_BAT} を起動してから、もう一度実行してください"
        )
    home = Path(COMFY_HOME)
    bat = home / COMFY_BAT
    if not bat.is_file():
        raise IllustrationError(
            f"ComfyUI の起動用のバッチが見つかりません: {bat}\n"
            f"  {SERVER_ENV} でサーバーの URL を、{COMFY_HOME} の代わりに "
            "R10_COMFY_HOME でフォルダを指定できます"
        )
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    log = home / "r10_comfy_launch.log"
    with open(log, "ab") as out:
        process = subprocess.Popen(  # noqa: S603 - この PC の決まったバッチ
            ["cmd.exe", "/c", str(bat)],
            cwd=str(home),
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )
    _LAUNCHED[base] = _launch_record(process, bat)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if ready(base):
            return True
        time.sleep(2.0)
    # 起動したのに応答しないものは、こちらのものなので片付けてから失敗を伝える。
    release_server(base)
    raise IllustrationError(
        f"ComfyUI を起動しましたが、{wait:.0f} 秒たっても応答しません"
        f"（{base}）。ログ: {log}"
    )


def release_server(
    server: str | None = None,
    *,
    stop_process: bool = True,
) -> dict[str, Any]:
    """自分が起動した ComfyUI を解放する（モデルを降ろし、プロセスを止める）。

    :func:`ensure_server` が起動したものだけを対象にする。もともと動いていた
    ComfyUI には何もしない（ほかの人の使用を壊さない。P31）。止める前に、
    起動時刻と実行ファイルを照合し、同じプロセスだと確かめたものだけを止める。
    失敗しても例外は出さない（finally から呼べるように）。戻り値は何をしたか。
    """
    base = server_url(server)
    record = _LAUNCHED.pop(base, None)
    if record is None:
        return {"server": base, "launched": False, "freed": False,
                "stopped": False, "pid": None}

    freed = False
    try:
        payload = json.dumps(
            {"unload_models": True, "free_memory": True}).encode()
        # ComfyUI の /free は 200 と空の本文を返す（JSON ではない）。raw で受ける。
        _api(base, "/free", payload, raw=True, timeout=30.0)
        freed = True
    except (urllib.error.URLError, OSError, ValueError):
        pass  # もう落ちている・応答しない。止める側で片付ける

    pid = int(record.get("pid") or 0)
    stopped = False
    if stop_process and pid > 0 and _still_ours(record):
        try:
            done = subprocess.run(  # noqa: S603 - 自分が起動したプロセスの停止
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=30,
                creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                               if os.name == "nt" else 0),
            )
            stopped = getattr(done, "returncode", 1) == 0
        except (OSError, subprocess.SubprocessError):
            stopped = False
        process = record.get("process")
        wait = getattr(process, "wait", None)
        if callable(wait):
            try:
                wait(timeout=10)
            except Exception:  # noqa: BLE001 - 待てなくても記録は返す
                pass
    return {"server": base, "launched": True, "freed": freed,
            "stopped": stopped, "pid": pid or None}


def queue_state(server: str | None = None, *, timeout: float = 10.0) -> dict[str, int] | None:
    """ComfyUI の /queue を読み、実行中・待ちの件数を返す。読めなければ None。

    /free でモデルを降ろす前に「ほかの生成が動いていないか」を確かめるのに使う。
    """
    try:
        reply = _api(server_url(server), "/queue", timeout=timeout)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    if not isinstance(reply, dict):
        return None
    return {
        "running": len(reply.get("queue_running") or []),
        "pending": len(reply.get("queue_pending") or []),
    }


def gpu_memory() -> dict[str, int] | None:
    """nvidia-smi で GPU の使用・合計・空き（MiB）を読む。読めなければ None。

    解放の前後を残して、本当に空いたかを人と次の判断が確かめられるようにする。
    """
    if os.name != "nt" and not shutil.which("nvidia-smi"):
        return None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        done = subprocess.run(  # noqa: S603 - この PC の決まった道具
            ["nvidia-smi", "--query-gpu=memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if getattr(done, "returncode", 1) != 0:
        return None
    used_total: list[tuple[int, int]] = []
    for line in (done.stdout or "").splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            used_total.append((int(float(parts[0])), int(float(parts[1]))))
        except ValueError:
            continue
    if not used_total:
        return None
    used = sum(item[0] for item in used_total)
    total = sum(item[1] for item in used_total)
    return {"used_mib": used, "total_mib": total,
            "free_mib": total - used, "count": len(used_total)}


def free_models(
    server: str | None = None,
    *,
    require_empty: bool = True,
    measure: bool = True,
    settle: float = 0.6,
    tries: int = 3,
) -> dict[str, Any]:
    """もともと動いていた ComfyUI から、モデルだけを降ろす（プロセスは止めない）。

    自分で起動したときは :func:`release_server` がモデルもプロセスも片付ける。
    ここは、使い回した ComfyUI が読み込んだままのモデルを、作業の終わりに
    降ろすため（2026-11-24 の Shorts が空き不足で止まった原因。P42）。
    動いているプロセスには触らない（P31）。

    降ろす前に ``/queue`` を読み、実行中・待ちが残っていれば降ろさない
    （``require_empty``）。失敗しても例外は出さず、何をしたかを返す。
    戻り値の ``freed`` は /free が通ったか、``reason`` は通らなかった理由、
    ``gpu`` は前後の使用量（測れるとき）。``stopped`` は常に False（止めない）。
    """
    base = server_url(server)
    result: dict[str, Any] = {
        "server": base, "launched": False, "freed": False, "stopped": False,
        "pid": None, "reason": "", "queue": None, "gpu": None,
    }
    queue = queue_state(base)
    result["queue"] = queue
    if queue is None:
        result["reason"] = "queue_unreadable"
        return result
    if require_empty and (queue["running"] or queue["pending"]):
        result["reason"] = "queue_busy"
        return result

    before = gpu_memory() if measure else None
    try:
        payload = json.dumps(
            {"unload_models": True, "free_memory": True}).encode()
        # ComfyUI の /free は 200 と空の本文を返す（JSON ではない）。raw で受ける。
        _api(base, "/free", payload, raw=True, timeout=30.0)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        result["reason"] = f"free_failed: {exc}"
        result["gpu"] = {"before": before, "after": None}
        return result

    result["freed"] = True
    result["reason"] = "freed"
    after = None
    if measure:
        # /free のあと、VRAM が実際に戻るまで少し時間がかかることがある。
        # 減ったと読めたらそこで止め、読めなければ数回だけ測り直す。
        rounds = max(1, int(tries))
        for attempt in range(rounds):
            if settle and attempt:
                time.sleep(settle)
            after = gpu_memory()
            if before and after and after["used_mib"] < before["used_mib"]:
                break
    result["gpu"] = {
        "before": before,
        "after": after,
        "reduced": (None if not before or not after
                    else after["used_mib"] < before["used_mib"]),
    }
    return result


def generate(
    prompt: str,
    out: str | Path,
    *,
    negative: str = NEGATIVE,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    seed: int | None = None,
    steps: int = DEFAULT_STEPS,
    server: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    poll: float = 3.0,
    client_id: str = "r10-illustration",
) -> dict[str, Any]:
    """1 枚描いて ``out`` に保存する。描けた絵の情報を返す。

    失敗はすべて :class:`IllustrationError` にまとめ、次に何をすればよいかを
    分かる言葉にする。``seed`` を省くと毎回変わる（同じ絵が欲しければ指定する）。
    """
    prompt = str(prompt or "").strip()
    if not prompt:
        raise IllustrationError("挿絵のプロンプトが空です")
    if seed is None:
        seed = random.randrange(2**48)
    graph = build_graph(prompt, negative, width=width, height=height,
                        seed=seed, steps=steps)
    base = server_url(server)
    payload = json.dumps({"prompt": graph, "client_id": client_id}).encode()

    try:
        reply = _api(base, "/prompt", payload, timeout=60.0)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise IllustrationError(
            f"ComfyUI に接続できません（{base}）。\n"
            "  起動しているか、URL が合っているかを確かめてください\n"
            f"  {exc}"
        ) from exc
    prompt_id = str(reply.get("prompt_id") or "")
    if not prompt_id:
        raise IllustrationError(
            f"ComfyUI が prompt_id を返しませんでした: {str(reply)[:500]}")

    started = time.monotonic()
    image: dict[str, Any] | None = None
    while True:
        try:
            history = _api(base, f"/history/{urllib.parse.quote(prompt_id)}",
                           timeout=60.0)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise IllustrationError(
                f"ComfyUI の進み具合を読めませんでした（{base}）: {exc}") from exc
        entry = history.get(prompt_id) if isinstance(history, dict) else None
        if entry:
            status = entry.get("status") or {}
            if status.get("status_str") == "error":
                messages = status.get("messages") or []
                raise IllustrationError(
                    "ComfyUI が絵を描けずに止まりました:\n"
                    + json.dumps(messages, ensure_ascii=False)[:2000])
            images = _images_in(entry.get("outputs") or {})
            if images:
                image = images[0]
                break
            if status.get("completed") or status.get("status_str") == "success":
                raise IllustrationError(
                    "ComfyUI は終わりましたが、画像がありませんでした")
        if time.monotonic() - started > timeout:
            raise IllustrationError(
                f"{timeout:.0f} 秒たっても絵ができませんでした（{base}）")
        time.sleep(poll)

    query = urllib.parse.urlencode({
        "filename": image.get("filename", ""),
        "subfolder": image.get("subfolder", ""),
        "type": image.get("type", "output"),
    })
    try:
        body = _api(base, f"/view?{query}", raw=True, timeout=120.0)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise IllustrationError(f"描けた絵を受け取れませんでした: {exc}") from exc

    destination = Path(out)
    destination.parent.mkdir(parents=True, exist_ok=True)
    body, size = crop_to_size(body, width, height)
    destination.write_bytes(body)
    return {
        "path": str(destination),
        "seed": seed,
        "seconds": round(time.monotonic() - started, 1),
        "prompt_id": prompt_id,
        "width": size[0],
        "height": size[1],
    }


def _images_in(outputs: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for node in outputs.values():
        if isinstance(node, dict):
            for item in node.get("images") or []:
                if isinstance(item, dict) and item.get("filename"):
                    out.append(item)
    return out


# ---------------------------------------------------------------------------
# コマンドから
# ---------------------------------------------------------------------------


def _load_prompts(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise IllustrationError(f"{path}: YAML の最上位はマッピングである必要があります")
    images = data.get("images")
    if not isinstance(images, list) or not images:
        raise IllustrationError(
            f"{path}: images に挿絵の一覧（slug と prompt）が必要です")
    return data, images


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m r10.illustration",
        description="ComfyUI と Qwen-Image 2.1 で挿絵を1枚（またはまとめて）描く")
    parser.add_argument("--prompt", help="描くもの（英語がよく効く）")
    parser.add_argument("--prompts", help="slug と prompt を並べた YAML")
    parser.add_argument("--only", action="append", default=[],
                        help="--prompts のうち、この slug だけ描く（複数回書ける）")
    parser.add_argument("--out", required=True,
                        help="1枚ならファイル、--prompts なら保存するフォルダ")
    parser.add_argument("--negative", default=None)
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--height", type=int, default=None)
    parser.add_argument("--header", action="store_true",
                        help=f"見出し画像の大きさにする（{HEADER_WIDTH}×{HEADER_HEIGHT}）")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--steps", type=int, default=None)
    parser.add_argument("--server", default=None,
                        help=f"ComfyUI の URL（既定 {DEFAULT_SERVER}、環境変数 {SERVER_ENV}）")
    parser.add_argument("--launch", action="store_true",
                        help="ComfyUI が動いていなければ起動する")
    parser.add_argument("--keep", action="store_true",
                        help="--launch で起動した ComfyUI を終了時に残す"
                             "（既定はモデルを降ろしてプロセスを止める）")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help="1枚あたりに待つ秒数")
    args = parser.parse_args(argv)

    if bool(args.prompt) == bool(args.prompts):
        parser.error("--prompt か --prompts のどちらか一方を指定してください")

    started = False
    if args.launch:
        started = ensure_server(args.server)
        if started:
            print(f"ComfyUI を起動しました（{server_url(args.server)}）", file=sys.stderr)

    try:
        if args.prompt:
            try:
                result = generate(
                    args.prompt, args.out,
                    negative=args.negative or NEGATIVE,
                    width=args.width or (HEADER_WIDTH if args.header else DEFAULT_WIDTH),
                    height=args.height or (HEADER_HEIGHT if args.header else DEFAULT_HEIGHT),
                    seed=args.seed, steps=args.steps or DEFAULT_STEPS,
                    server=args.server, timeout=args.timeout)
            except IllustrationError as exc:
                print(f"✗ {exc}", file=sys.stderr)
                return 1
            print(json.dumps(result, ensure_ascii=False))
            return 0

        prompts_path = Path(args.prompts)
        try:
            defaults, images = _load_prompts(prompts_path)
        except IllustrationError as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        out_dir = Path(args.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        failed = 0
        for item in images:
            slug = str(item.get("slug") or "").strip()
            prompt = str(item.get("prompt") or "").strip()
            if not slug or not prompt:
                print(f"✗ {prompts_path}: slug か prompt が空の項目があります",
                      file=sys.stderr)
                failed += 1
                continue
            if args.only and slug not in args.only:
                continue
            destination = out_dir / f"{slug}.png"
            default_width = args.width or defaults.get("width") or (
                HEADER_WIDTH if args.header else DEFAULT_WIDTH)
            default_height = args.height or defaults.get("height") or (
                HEADER_HEIGHT if args.header else DEFAULT_HEIGHT)
            try:
                result = generate(
                    prompt, destination,
                    negative=str(item.get("negative") or args.negative
                                 or defaults.get("negative") or NEGATIVE),
                    width=int(item.get("width") or default_width),
                    height=int(item.get("height") or default_height),
                    seed=args.seed if args.seed is not None else item.get("seed"),
                    steps=int(item.get("steps") or args.steps
                              or defaults.get("steps") or DEFAULT_STEPS),
                    server=args.server, timeout=args.timeout)
            except IllustrationError as exc:
                print(f"✗ {slug}: {exc}", file=sys.stderr)
                failed += 1
                continue
            print(json.dumps({"slug": slug, **result}, ensure_ascii=False), flush=True)
        return 1 if failed else 0
    finally:
        if started and not args.keep:
            release_server(args.server)


if __name__ == "__main__":
    raise SystemExit(main())
