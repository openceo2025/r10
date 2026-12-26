"""ロードセット — 「どのモデルを、どう読み込んで、どう使うか」の 1 単位（D-073）。

同じモデルでも、読み込み方（GPU への載せ方・読み込みの単位・文脈の記憶の型）と
r10 側の使い方（モデルに見せる画像の大きさ・押す場所の探し方・確かめの有無）で、
速さも押す場所の当たりも変わる。それを**名前の付いた 1 つの単位**にまとめ、
ペット（通知領域のアイコン）から選べるようにし、クリック性能テスト
（:mod:`r10.clickbench`）でどれも同じ物差しで測れるようにする。

    llama-server の読み込み方      fit / gpu_layers / n_cpu_moe / ubatch / batch /
                                   flash_attn / cache_k / cache_v / context /
                                   image_max_tokens / extra
    r10 の使い方                   shown（画像の長辺）/ pointing / style / zooms / check

r10 が最初から用意するもの（:data:`BUILTIN`）に、``loadsets/*.json``（作業場所の
フォルダ）を足せる。書き方は :meth:`LoadSet.of` が読める形（:meth:`LoadSet.as_json`
と同じ）。モデルはファイル名の一部（``model``）で探すので、PC ごとの置き場所の
違いは気にしなくてよい。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any, Iterable

FOLDER = "loadsets"


@dataclass(frozen=True)
class LoadSet:
    id: str
    name: str
    model: str  # gguf のファイル名に含まれる文字（大文字小文字は区別しない）
    note: str = ""
    # -- llama-server の読み込み方 --
    fit: bool = False  # --fit on（載るぶんだけ GPU、残りは RAM）。False なら -ngl gpu_layers
    gpu_layers: int = 99
    n_cpu_moe: int = 0  # MoE の専門家の重みを CPU に置く層の数（0 は付けない）
    context: int = 8192
    ubatch: int = 0  # -ub（0 は既定）
    batch: int = 0  # -b（0 は既定）
    flash_attn: bool = False  # -fa on
    cache_k: str = ""  # --cache-type-k（q8_0 など。空は既定）
    cache_v: str = ""
    image_max_tokens: int = 0  # --image-max-tokens（0 は既定）
    extra: tuple[str, ...] = ()
    start_timeout: float = 300.0
    request_timeout: float = 120.0
    # -- r10 の使い方 --
    shown: int = 1280  # モデルに見せる画像の長辺
    pointing: str = "zoom"  # direct / zoom / quarters
    style: str = "k"  # k（0〜1000 の座標）/ box
    zooms: int = 1
    check: bool = True  # 押す前の確かめ（赤い丸の 2 択）
    # 「頼まれたことはもう済んだか」の 2 択で、「済んでいる」がこれ以上の差で勝ったら終わる。
    # モデルで癖が違うので組ごとに持つ。クリック性能テストの「済んだかの見分け」で測った
    # 値があれば、ペットはそちらを使う（D-074）
    finished_margin: float = 2.0
    builtin: bool = True
    backend: str = "llama"
    embedding: bool = False
    head: str = "decision-head-f32.npz"
    pet_compatible: bool = True
    quantization: str = ""  # 空なら従来の部分一致。指定時は量子化名も照合する
    preset: str = ""  # 同じモデル・量子化の中で選ぶ運用設定
    # この組だけ別の llama.cpp で動かすときの、フォルダの名前（``C:\\tools`` の下）。空なら
    # いつもの llama.cpp。新しいモデルのためにいつもの版を上げると、ほかの組の速さと答えまで
    # 変わり、前の測定と比べられなくなるので、並べて置く（D-095）
    llama_dir: str = ""
    # 考える段を開かせず、答えの段から書き始めさせる（考えるのを切れないモデル、D-095）
    answer_first: bool = False
    # 0 より大きければ、場所を言う前にこのトークン数まで考えさせる（浅く考える、D-095）
    think_tokens: int = 0
    vram_mib: int = 0  # 立ち上げに要る GPU の空き（分かっているときだけ）

    # -- 読み書き -------------------------------------------------------------

    @classmethod
    def of(cls, raw: Any, *, builtin: bool = False) -> "LoadSet | None":
        if not isinstance(raw, dict) or not raw.get("id") or not raw.get("model"):
            return None
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in raw.items() if k in known}
        values.setdefault("name", str(raw["id"]))
        if "extra" in values:
            values["extra"] = tuple(str(x) for x in values["extra"] or ())
        values["builtin"] = builtin
        try:
            return cls(**values)
        except TypeError:
            return None

    def as_json(self) -> dict[str, Any]:
        out = asdict(self)
        out["extra"] = list(self.extra)
        out.pop("builtin", None)
        return out

    def describe(self) -> str:
        """人が読む 1 行（読み込み方と使い方）。"""
        use = f"画像 {self.shown}px・{POINTING_JA.get(self.pointing, self.pointing)}" + \
            ("・確かめあり" if self.check else "・確かめなし") + \
            f"・済んだかの基準 {self.finished_margin:g}"
        return f"{' '.join(self.server_args())}　／　{use}"

    # -- llama-server -------------------------------------------------------

    def server_args(self) -> list[str]:
        """モデル・ポート・文脈の長さ・mmproj 以外の、llama-server への引数。"""
        args: list[str] = ["--fit", "on"] if self.fit else ["-ngl", str(self.gpu_layers)]
        if self.n_cpu_moe:
            args += ["--n-cpu-moe", str(self.n_cpu_moe)]
        if self.ubatch:
            args += ["-ub", str(self.ubatch)]
        if self.batch:
            args += ["-b", str(self.batch)]
        if self.flash_attn:
            args += ["-fa", "on"]
        if self.cache_k:
            args += ["--cache-type-k", self.cache_k]
        if self.cache_v:
            args += ["--cache-type-v", self.cache_v]
        if self.image_max_tokens:
            args += ["--image-max-tokens", str(self.image_max_tokens)]
        if self.embedding:
            args += ["--embedding", "--pooling", "none", "--embd-normalize", "-1"]
        return args + list(self.extra)

    def resolve(self, models: Iterable | None = None):
        """この PC にあるモデル（:class:`r10.judge.server.Model`）。無ければ None。"""
        from r10.judge.server import find_models

        for model in models if models is not None else find_models():
            if self.matches(model.path) and model.mmproj is not None:
                return model
        return None

    def matches(self, model_path: Path | str) -> bool:
        """モデル名と、指定があれば量子化名。探索と以前の設定の復元で共用する。"""
        name = Path(model_path).name.lower()
        if self.model.lower() not in name:
            return False
        if not self.quantization:
            return True
        # 2026-10-06、会社PCにQ4・IQ2・IQ1を置いても同じ先頭ファイルを選んでいた。
        # 量子化名を独立に照合し、IQ1_MとIQ1_M別名や別量子化を取り違えない（D-080）。
        return re.search(rf"(?:^|[-_.]){re.escape(self.quantization.lower())}(?=[-.]|$)", name) is not None

    @property
    def model_label(self) -> str:
        return f"{self.model} {self.quantization}" if self.quantization else self.model

    @property
    def menu_group(self) -> str:
        return self.model_label if self.quantization and self.preset else ""

    def settings(self, model, url: str | None = None):
        """このロードセットで立ち上げるための :class:`r10.judge.server.Settings`。"""
        from r10.judge.backend import DEFAULT_URL
        from r10.judge.server import Settings

        return Settings(url=url or DEFAULT_URL, model=str(model.path),
                        mmproj=str(model.mmproj or ""), layers=self.gpu_layers,
                        context=self.context)

    def server(self, model, url: str | None = None):
        from r10.judge.server import Server

        return Server(self.settings(model, url), loadset=self)

    # -- r10 の使い方 ---------------------------------------------------------

    def pointer(self, brain):
        from r10.loop.pointer import Pointer

        return Pointer(brain, method=self.pointing, style=self.style, check=self.check,
                       zooms=self.zooms, shown=self.shown)

    def client(self, url, model):
        from r10.judge.backend import JudgeUnavailable, Llama
        if self.backend == "llama":
            return Llama(url, timeout=self.request_timeout, answer_first=self.answer_first,
                         think_tokens=self.think_tokens)
        if self.backend == "jev-omni" and self.embedding:
            from r10.judge.jev_omni import JevOmni
            return JevOmni(url, head=Path(model).parent / self.head,
                           timeout=self.request_timeout)
        raise JudgeUnavailable(f"未対応のBackend・立ち上げ方: {self.backend}")


POINTING_JA = {"direct": "座標 1 回", "zoom": "座標→拡大", "quarters": "4 分割", "marks": "印",
               "quarters-fine": "4 分割（10段）"}

# r10 が最初から用意する組み合わせ。数字は D-072 の実験と、2026-10-04 に調べた
# 12GB の GPU での報告から。測り直したら、クリック性能テストの結果で選び直す。
BUILTIN: tuple[LoadSet, ...] = (
    # 2026-10-05、選ぶ頭を測る。JSONを書けないのでペットの献立から除く（D-077）。
    LoadSet("jev-omni-q4-marks", "Jev-Omni Q4（印・測定専用）", "Jev-Omni-Q4_K_M",
            backend="jev-omni", embedding=True, pet_compatible=False,
            fit=True, context=4096, batch=2048, ubatch=1024,
            extra=("--parallel", "1", "--cache-ram", "0", "--fit-target", "2048"),
            pointing="marks", check=False, finished_margin=0.5),
    LoadSet("jev-omni-q4-quarters", "Jev-Omni Q4（4分割・測定専用）", "Jev-Omni-Q4_K_M",
            backend="jev-omni", embedding=True, pet_compatible=False,
            fit=True, context=4096, batch=2048, ubatch=1024,
            extra=("--parallel", "1", "--cache-ram", "0", "--fit-target", "2048"),
            pointing="quarters", check=False, finished_margin=0.5),
    LoadSet("gemma-e4b", "gemma-4-E4B（標準）", "gemma-4-E4B-it",
            note="速い（1 問 1 秒前後）。耳あり。押す場所は苦手（D-072: 10/56）",
            gpu_layers=99, request_timeout=60.0),
    LoadSet("gemma-26b", "gemma-4-26B-A4B（標準）", "gemma-4-26B-A4B",
            note="中くらい（D-072 を正しい四角で採点し直して、拡大つきで 40/56・1 か所 5 秒）。耳なし",
            fit=True, ubatch=4096, batch=4096, context=16384),
    LoadSet("qwen36-35b", "Qwen3.6-35B-A3B Q4_K_M（標準）", "Qwen3.6-35B-A3B",
            quantization="Q4_K_M", preset="標準",
            note="D-072 の実験で使った読み込み方（正しい四角で採点し直して、拡大つきで 53/56・1 か所 7 秒）。耳なし",
            fit=True, context=16384, finished_margin=1.0),
    LoadSet("qwen36-35b-fast", "Qwen3.6-35B-A3B Q4_K_M（速さ優先）", "Qwen3.6-35B-A3B",
            quantization="Q4_K_M", preset="速さ優先",
            note="読み込みの単位を広げ、文脈の記憶を 8 ビットにし、画像を 1024px にする"
                 "（2026-10-04: 標準と同じ当たりで 37% 速かった）",
            fit=True, context=16384, ubatch=2048, batch=2048, flash_attn=True,
            cache_k="q8_0", cache_v="q8_0", shown=1024,
            # 済んだかの見分け 21/21 で測ったすすめ（2026-10-04、基準 0〜1.0 のどれでも全問当たり）。
            # 測った回は runs/ に残り、別の PC へは運ばないので、既定にも入れておく
            finished_margin=0.5),
    LoadSet("qwen36-35b-nocheck", "Qwen3.6-35B-A3B Q4_K_M（確かめなし）", "Qwen3.6-35B-A3B",
            quantization="Q4_K_M", preset="確かめなし",
            note="標準から、押す前の確かめ（2 回の問い合わせ）を外したもの",
            fit=True, context=16384, check=False, finished_margin=1.0),
    LoadSet("qwen38-flash", "Qwen3.8-Flash-Next（標準）", "Qwen3.8-Flash-Next",
            note="いちばん当たる（D-072 を採点し直して、座標 1 回で 56/56）が遅い（1 か所 17 秒）。耳なし",
            fit=True, context=16384, pointing="direct", start_timeout=1800.0,
            request_timeout=600.0, finished_margin=1.0),
)

# 2026-10-06、会社PCのファイル名にQwen_接頭辞があっても量子化ごとに選ぶ（D-080）。
# 既存のQ4のidと設定は保ち、IQの測定と保存先を分ける。Q4の実測値をIQへ流用しない。
BUILTIN += tuple(
    replace(base, id=base.id.replace("qwen36-35b", f"qwen36-35b-{short}"),
            name=base.name.replace("Q4_K_M", quantization), quantization=quantization,
            finished_margin=2.0,
            note="この量子化の当たり・時間・済んだかの差は未測定。"
                 "運用設定はQ4と共通、済んだかの基準は未測定時の2.0。会社PCで測って選ぶ")
    for quantization, short in (("IQ2_S", "iq2s"), ("IQ1_M", "iq1m"))
    for base in BUILTIN if base.model == "Qwen3.6-35B-A3B" and base.quantization == "Q4_K_M"
)


# Inkling 2 Mini（Thinking Machines、26.4B の MoE。24 層のうち真ん中の 12 層を 3 回まわす）。
# 2026-12-23、利用者の指示で、押す場所を言う役に採る（D-095）。**速さも当たりもこの PC では
# まだ測っていない。** 測ったら note を実測に書き換える。
#
# * 読み込み方: 3 回まわる 6〜17 層の専門家を GPU に、残りを CPU に置く。12GB の GPU の
#   Windows で動いた報告（RTX 3060、2026-11-20）と同じ置き方。``--fit`` は層を同じ重さで
#   数えるので使わない
# * ``-ub 256``: 既定（512）だと計算用の置き場が約 0.8GB 大きい（同じ報告の見積もり）。
#   2026-12-26、既定のままこの PC で動かすと GPU の空きが 0.4GB しか残らなかった
# * ``--no-cache-prompt --ctx-checkpoints 0``: 前の問いの計算を使い回さない。2026-12-26、この PC で
#   落ちた記録（読めた 3 回とも）は、直前と同じ画像の問いを使い回し始めた行で切れていた
# * 押す前の確かめ（check）はしない。同じ画像を続けて 2 回聞くので、使い回さないと 1 か所に
#   10 秒ほど足される。当たりの数は確かめの答えを見ないので変わらない。投稿では、いまの
#   やり方で見つけた四角で確かめる
# * ``--cache-ram 0``: 既定（8GB）のままだと、画面を 1 枚見せるたびに RAM の控えが増える
# * 画像は 40px 四方で 1 トークン。1920×1080 は 1296 トークンで、llama.cpp の既定の上限
#   （1024）だと黙って縮められ、ピクセルで答えさせた座標がずれる → 上限を上げる
# * 考えるのを 0 にしても考えることがある（作った側の説明）→ answer_first
# * NVFP4: 作った側が配っている 4 ビットの重みのまま。同じ 17.6GB の IQ4_NL より元に近い
#   （配布元の表で KL 0.0029 と 0.0095）
_INKLING = LoadSet(
    "inkling2-mini", "Inkling 2 Mini NVFP4（標準）", "Inkling-2-Mini",
    quantization="NVFP4", preset="標準", llama_dir="llama.cpp-v1.2.0",
    note="画面をそのままの大きさで見せ、ピクセルの座標を 1 回言わせる。耳なし。この PC では未測定",
    gpu_layers=99, context=8192, ubatch=256, flash_attn=True, image_max_tokens=1300,
    extra=("-ot", r"blk\.([0-5]|1[89]|2[0-3])\.ffn_.*_exps=CPU",
           "--parallel", "1", "--cache-ram", "0", "--no-cache-prompt", "--ctx-checkpoints", "0"),
    start_timeout=900.0, request_timeout=180.0, vram_mib=10500, check=False,
    shown=1920, pointing="direct", style="px", answer_first=True)
BUILTIN += (
    _INKLING,
    replace(_INKLING, id="inkling2-mini-zoom", name="Inkling 2 Mini NVFP4（拡大つき）",
            preset="拡大つき", shown=1280, pointing="zoom",
            note="1280px で 1 回言わせ、その周りを拡大してもう一度言わせる。耳なし。この PC では未測定"),
    replace(_INKLING, id="inkling2-mini-k", name="Inkling 2 Mini NVFP4（0〜1000 の目盛り）",
            preset="0〜1000 の目盛り", style="k",
            note="標準と同じ見せ方で、ほかのモデルと同じ 0〜1000 の目盛りで答えさせる。耳なし。この PC では未測定"),
    replace(_INKLING, id="inkling2-mini-think", name="Inkling 2 Mini NVFP4（少し考える）",
            preset="少し考える", think_tokens=600,
            note="標準から、答える前に少し考えさせたもの。遅いぶん当たるかを見る。耳なし。この PC では未測定"),
)


def load_all(workspace: Path | str | None = None) -> list[LoadSet]:
    """r10 が用意したものと、``loadsets/*.json`` に人が置いたもの。同じ id なら人のもの。"""
    found: dict[str, LoadSet] = {ls.id: ls for ls in BUILTIN}
    folder = Path(workspace) / FOLDER if workspace else None
    if folder is not None and folder.is_dir():
        for path in sorted(folder.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            for item in raw if isinstance(raw, list) else [raw]:
                loadset = LoadSet.of(item)
                if loadset is not None:
                    found[loadset.id] = loadset
    return list(found.values())


def find(loadset_id: str, workspace: Path | str | None = None) -> LoadSet | None:
    return next((ls for ls in load_all(workspace) if ls.id == loadset_id), None)


# ペットが初めて起きるとき（前に選んだ頭が無いとき）に選ぶ順。押す場所の当たりと速さの
# 釣り合いで（D-073 の測定）。前は、前の r10 の設定（judge.json のモデル）に合うものを選んで
# いたので、押す場所を当てられない gemma-4-E4B で起きた（2026-10-04）
RECOMMENDED = ("qwen36-35b-fast", "qwen36-35b", "qwen38-flash", "gemma-26b", "gemma-e4b")


def recommended(loadsets: Iterable[LoadSet]) -> LoadSet | None:
    """渡したロードセット（この PC で使えるもの）のうち、すすめる順でいちばん先のもの。"""
    by_id = {ls.id: ls for ls in loadsets}
    return next((by_id[i] for i in RECOMMENDED if i in by_id), None)


def default_for(model_path: str, loadsets: Iterable[LoadSet]) -> LoadSet | None:
    """前の r10 の設定（judge.json のモデル）に合う、いちばん先のロードセット。"""
    return next((ls for ls in loadsets if ls.matches(model_path)), None) if model_path else None

