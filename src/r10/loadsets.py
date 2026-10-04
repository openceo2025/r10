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
from dataclasses import asdict, dataclass, fields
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
        return args + list(self.extra)

    def resolve(self, models: Iterable | None = None):
        """この PC にあるモデル（:class:`r10.judge.server.Model`）。無ければ None。"""
        from r10.judge.server import find_models

        wanted = self.model.lower()
        for model in models if models is not None else find_models():
            if wanted in model.path.name.lower() and model.mmproj is not None:
                return model
        return None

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


POINTING_JA = {"direct": "座標 1 回", "zoom": "座標→拡大", "quarters": "4 分割"}

# r10 が最初から用意する組み合わせ。数字は D-072 の実験と、2026-10-04 に調べた
# 12GB の GPU での報告から。測り直したら、クリック性能テストの結果で選び直す。
BUILTIN: tuple[LoadSet, ...] = (
    LoadSet("gemma-e4b", "gemma-4-E4B（標準）", "gemma-4-E4B-it",
            note="速い（1 問 1 秒前後）。耳あり。押す場所は苦手（D-072: 10/56）",
            gpu_layers=99, request_timeout=60.0),
    LoadSet("gemma-26b", "gemma-4-26B-A4B（標準）", "gemma-4-26B-A4B",
            note="中くらい（D-072 を正しい四角で採点し直して、拡大つきで 40/56・1 か所 5 秒）。耳なし",
            fit=True, ubatch=4096, batch=4096, context=16384),
    LoadSet("qwen36-35b", "Qwen3.6-35B-A3B（標準）", "Qwen3.6-35B-A3B",
            note="D-072 の実験で使った読み込み方（正しい四角で採点し直して、拡大つきで 53/56・1 か所 7 秒）。耳なし",
            fit=True, context=16384, finished_margin=1.0),
    LoadSet("qwen36-35b-fast", "Qwen3.6-35B-A3B（速さ優先）", "Qwen3.6-35B-A3B",
            note="読み込みの単位を広げ、文脈の記憶を 8 ビットにし、画像を 1024px にする"
                 "（2026-10-04: 標準と同じ当たりで 37% 速かった）",
            fit=True, context=16384, ubatch=2048, batch=2048, flash_attn=True,
            cache_k="q8_0", cache_v="q8_0", shown=1024,
            # 済んだかの見分け 21/21 で測ったすすめ（2026-10-04、基準 0〜1.0 のどれでも全問当たり）。
            # 測った回は runs/ に残り、別の PC へは運ばないので、既定にも入れておく
            finished_margin=0.5),
    LoadSet("qwen36-35b-nocheck", "Qwen3.6-35B-A3B（確かめなし）", "Qwen3.6-35B-A3B",
            note="標準から、押す前の確かめ（2 回の問い合わせ）を外したもの",
            fit=True, context=16384, check=False, finished_margin=1.0),
    LoadSet("qwen38-flash", "Qwen3.8-Flash-Next（標準）", "Qwen3.8-Flash-Next",
            note="いちばん当たる（D-072 を採点し直して、座標 1 回で 56/56）が遅い（1 か所 17 秒）。耳なし",
            fit=True, context=16384, pointing="direct", start_timeout=1800.0,
            request_timeout=600.0, finished_margin=1.0),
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
    name = Path(model_path or "").name.lower()
    return next((ls for ls in loadsets if ls.model.lower() in name), None) if name else None

