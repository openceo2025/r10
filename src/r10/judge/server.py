"""判定器を動かす場所を見つけ、要れば自分で立ち上げる。

利用者に「まず llama-server をこの引数で起動してください」と毎朝打たせない。
入っていれば見つけて、立ち上げて、健康になるまで待つ。**入っていなければ、
黙って別のやり方に落ちずに、入れ方を出して止まる**（OCR と同じ立場、
docs/DECISIONS.md D-041）。

探す場所は決め打ちしない。環境変数 → よくある場所 → PATH の順。モデルも
同じで、LM Studio が置いた場所をそのまま使う——すでに手元にあるものを使う
のがいちばん早い、という利用者の指示による。

**画像と音が要る。** 判定器は画面を見て、押しボタンを聞く。だから
``mmproj``（目と耳の重み）を持たないモデルは候補にしない。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from r10.judge.backend import DEFAULT_URL, JudgeUnavailable, Llama

ENV_URL = "R10_JUDGE_URL"
ENV_MODEL = "R10_JUDGE_MODEL"
ENV_LLAMA = "R10_LLAMA_DIR"
ENV_OFF = "R10_JUDGE_OFF"

EXE = "llama-server.exe" if sys.platform == "win32" else "llama-server"
LLAMA_DIRS = (r"C:\tools\llama.cpp", r"C:\tools\llama-cpp", "/usr/local/bin", "/opt/llama.cpp")
MODEL_DIRS = (
    Path.home() / ".cache" / "lm-studio" / "models",
    Path.home() / ".lmstudio" / "models",
    Path(r"C:\tools\models"),
    Path(r"C:\models\Jev-Omni-GGUF"),
)
# 12GB の VRAM に載り、目と耳の両方を持つものを先に見る。
PREFERRED = ("gemma-4-e4b", "gemma-4-e2b", "gemma-3n-e4b", "gemma-4-12b", "gemma-3-12b")
START_TIMEOUT = 180.0
# 落ちた llama-server を立て直すのは、この時間の中でこの回数まで（落ち続けるなら人に言う）
REVIVE_LIMIT = 3
REVIVE_WINDOW = 600.0
CONTEXT = 8192
# 分割された gguf（``…-00001-of-00003.gguf``）。モデルとして数えるのは 1 本目だけ。
_PART = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)


@dataclass(frozen=True)
class Profile:
    """モデルごとの立ち上げ方（D-071）。名前に ``match`` を含むモデルに使う。

    どのモデルにも同じ引数（``-ngl 99`` など）で立ち上げていたので、VRAM に
    収まらない大きな MoE モデルは立ち上がらなかった。モデルごとの引数を
    ``judge.json`` の ``extra`` に書くと、gemma に戻したときにも残ってしまう。
    """

    match: str
    args: tuple[str, ...] = ()
    gpu_layers: bool = True  # False なら -ngl を付けず、--fit に収め方を任せる
    start_timeout: float = START_TIMEOUT
    request_timeout: float = 60.0
    note: str = ""
    llama_dir: str = ""  # このモデルだけ別の llama.cpp で動かすときの、フォルダの名前
    answer_first: bool = False  # 考える段を開かせず、答えから書かせる（D-095）


PROFILES = (
    # Qwen3.8-Flash-Next（125B の MoE、1 トークンあたり 6B）。12GB の VRAM には
    # 載らないので、-ngl を付けず --fit に「載るぶんだけ GPU、残りは RAM」を
    # 決めさせる。-ot（置き場所の指定）を足すと --fit が諦めて遅くなった（実測:
    # 立ち上げ 112 秒→30 秒、選ばせる 1 問 20.8 秒→13.7 秒、画像つき 43 秒→20 秒）。
    # gguf は RAM より大きいので mmap で SSD から読む。最初の立ち上げは数分かかる
    # ことがある。**耳は無い**（画像のみ）。
    Profile("qwen3.8-flash-next",
            args=("--fit", "on"),
            gpu_layers=False, start_timeout=1800.0, request_timeout=600.0,
            note="12GB の VRAM に載らない MoE。--fit と RAM・SSD で動かす。耳は無い"),
    # gemma-4-26B-A4B（MoE、Q4_K_M で 16GB）。12GB には載らないので --fit に任せる。
    # 画像のトークンが既定の ubatch（512）を超えると「non-causal attention requires
    # n_ubatch >= n_tokens」で落ちる（実測、D-072）。-ub / -b を広げる。耳は無い。
    Profile("gemma-4-26b",
            args=("--fit", "on", "-ub", "4096", "-b", "4096"),
            gpu_layers=False, start_timeout=900.0, request_timeout=300.0,
            note="12GB の VRAM に載らない MoE。--fit で動かす。耳は無い"),
    # Qwen3.6-35B-A3B（MoE、Q4_K_M で 21GB）。押す場所を拡大して 88% 当てた（D-072）。
    Profile("qwen3.6-35b",
            args=("--fit", "on"),
            gpu_layers=False, start_timeout=900.0, request_timeout=300.0,
            note="12GB の VRAM に載らない MoE。--fit で動かす。耳は無い"),
    # Inkling 2 Mini（D-095）。10 月の llama.cpp では読めないので、並べて置いた新しいほうで
    # 動かす。読み込み方の理由はロードセット（r10.loadsets の _INKLING）に書いた。
    Profile("inkling-2-mini",
            args=("-ngl", "99", "-ot", r"blk\.([0-5]|1[89]|2[0-3])\.ffn_.*_exps=CPU",
                  "-ub", "256", "-fa", "on", "--image-max-tokens", "1300", "--parallel", "1",
                  "--cache-ram", "0", "--no-cache-prompt", "--ctx-checkpoints", "0"),
            gpu_layers=False, start_timeout=900.0, request_timeout=180.0,
            llama_dir="llama.cpp-v1.2.0", answer_first=True,
            note="12GB の VRAM に載らない MoE。3 回まわる層だけ GPU に置く。耳は無い"),
)


def profile_for(path: Path | str | None) -> Profile:
    """そのモデルの立ち上げ方。決めていなければ既定（全部 GPU）。"""
    name = Path(str(path or "")).name.lower()
    for profile in PROFILES:
        if profile.match in name:
            return profile
    return Profile("")


def settings_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".config")
    return Path(base) / "r10" / "judge.json"


@dataclass
class Settings:
    """この PC で判定器をどう動かすか。``judge.json`` に残す。"""

    url: str = DEFAULT_URL
    model: str = ""  # gguf の場所。空なら探す
    mmproj: str = ""  # 目と耳の重み。空なら model の隣から探す
    autostart: bool = True
    layers: int = 99  # -ngl。GPU に載せる層
    context: int = CONTEXT
    passes: int = 2
    margin: float = 0.7
    extra: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or settings_path()
        found = cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
        if not isinstance(raw, dict):  # 壊れた中身でも起動は止めない
            raw = {}
        for key, value in raw.items():
            if hasattr(found, key):
                setattr(found, key, value)
        found.url = os.environ.get(ENV_URL, found.url)
        # 環境変数のモデルは**既定**。実験室で選んで保存したモデルがあれば、
        # そちらが勝つ。環境変数が常に勝っていたころは、R10_JUDGE_MODEL を
        # 入れた PC で実験室の切り替えが黙って効かなかった（D-060）。
        if not raw.get("model"):
            found.model = os.environ.get(ENV_MODEL, found.model)
        return found

    def save(self, path: Path | None = None) -> Path:
        path = path or settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2),
                        encoding="utf-8")
        return path


# ---------------------------------------------------------------------------
# 探す
# ---------------------------------------------------------------------------


def find_exe(folder: str = "") -> Path | None:
    """llama-server の場所。``folder`` は、その組だけ別の llama.cpp を使うときの名前。

    名前を言われたら**そこだけ**を見る。無いからといっていつもの llama.cpp で立ち上げると、
    読めないモデルを読ませて分かりにくい止まり方をするか、違う版で測ってしまう（D-095）。
    """
    if folder:
        places = [Path(folder)] if Path(folder).is_absolute() else \
            [Path(root).parent / folder for root in (os.environ.get(ENV_LLAMA), *LLAMA_DIRS)
             if root]
        return next((place / EXE for place in places if (place / EXE).exists()), None)
    configured = os.environ.get(ENV_LLAMA)
    roots = [configured] if configured else list(LLAMA_DIRS)
    roots.append(str(Path(__file__).resolve().parents[4] / "tools" / "llama.cpp"))
    for root in roots:
        if not root:
            continue
        candidate = Path(root) / EXE
        if candidate.exists():
            return candidate
    from shutil import which

    found = which(EXE)
    return Path(found) if found else None


@dataclass(frozen=True)
class Model:
    """目と耳を持つモデル 1 つ。"""

    path: Path
    mmproj: Path | None

    @property
    def name(self) -> str:
        return _PART.sub("", self.path.name).removesuffix(".gguf") \
            if _PART.search(self.path.name) else self.path.stem

    @property
    def sees(self) -> bool:
        return self.mmproj is not None


def find_models(dirs=MODEL_DIRS) -> list[Model]:
    """置いてある gguf のうち、目と耳を持つものを好みの順に並べる。"""
    out: list[Model] = []
    for root in dirs:
        root = Path(root)
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.gguf")):
            name = path.name.lower()
            if name.startswith(("mmproj", "mtp-")):
                continue
            part = _PART.search(name)
            if part and part.group(1) != "00001":
                continue  # 分割の 2 本目以降は、1 本目と一緒に読まれる
            out.append(Model(path, mmproj_for(path)))
    out.sort(key=_rank)
    return out


def mmproj_for(model: Path) -> Path | None:
    """``mmproj*.gguf``。LM Studio は同じフォルダに置く。Hugging Face から量子化の
    フォルダごと落とすと（``…/UD-IQ1_S/…-00001-of-00003.gguf``）、mmproj は
    1 つ上の階層にあるので、分割されたものは 1 つ上も見る。"""
    found = sorted(model.parent.glob("mmproj*.gguf"))
    if not found and _PART.search(model.name):
        found = sorted(model.parent.parent.glob("mmproj*.gguf"))
    return found[0] if found else None


def _rank(model: Model) -> tuple:
    name = model.path.name.lower()
    for index, wanted in enumerate(PREFERRED):
        if wanted in name:
            return (0 if model.sees else 1, index, name)
    return (0 if model.sees else 1, len(PREFERRED), name)


def pick_model(settings: Settings) -> Model | None:
    if settings.model:
        path = Path(settings.model)
        if path.exists():
            mmproj = Path(settings.mmproj) if settings.mmproj else mmproj_for(path)
            return Model(path, mmproj if mmproj and mmproj.exists() else None)
        return None
    seeing = [m for m in find_models() if m.sees]
    return seeing[0] if seeing else None


# ---------------------------------------------------------------------------
# 立ち上げる
# ---------------------------------------------------------------------------


class Server:
    """``llama-server`` を 1 つ抱える。すでに動いていれば何もしない。"""

    def __init__(self, settings: Settings | None = None, *, env: dict[str, str] | None = None,
                 loadset=None):
        self.settings = settings or Settings.load()
        self.env = dict(env or {})  # この llama-server にだけ渡す環境変数
        # ロードセット（r10.loadsets.LoadSet）。あれば、モデルごとの立ち上げ方
        # （PROFILES）の代わりに、その読み込み方で立ち上げる（D-073）
        self.loadset = loadset
        self.process: subprocess.Popen | None = None
        self.model: Model | None = None
        self.log_path: Path | None = None
        # 落ちたときの立て直し（D-075）。on_revive は立て直しを始める前に呼ぶ（ペットが知らせる）
        self.on_revive = None
        self._say = lambda _m: None
        self._reviving = threading.Lock()
        self._revived: list[float] = []

    def profile(self) -> Profile:
        if self.loadset is not None:
            ls = self.loadset
            return Profile("", gpu_layers=not ls.fit, start_timeout=ls.start_timeout,
                           request_timeout=ls.request_timeout, note=ls.note)
        model = self.model or pick_model(self.settings)
        return profile_for(model.path if model else self.settings.model)

    def llama_dir(self) -> str:
        """この組だけの llama.cpp のフォルダの名前。空ならいつものもの。"""
        if self.loadset is not None:
            return getattr(self.loadset, "llama_dir", "")
        return self.profile().llama_dir

    def exe(self) -> Path | None:
        folder = self.llama_dir()
        return find_exe(folder) if folder else find_exe()

    def command(self, exe: Path, model: Model) -> list[str]:
        """llama-server を立ち上げる行（実行ファイルから）。"""
        port = self.settings.url.rsplit(":", 1)[-1].strip("/")
        command = [str(exe), "-m", str(model.path)]
        if self.loadset is not None:
            command += list(self.loadset.server_args())
        elif profile_for(model.path).gpu_layers:
            command += ["-ngl", str(self.settings.layers)]
        command += ["-c", str(self.settings.context), "--port", port, "--host", "127.0.0.1"]
        if model.mmproj is not None:
            command += ["--mmproj", str(model.mmproj)]
        if self.loadset is None:
            command += list(profile_for(model.path).args)
            command += [str(item) for item in self.settings.extra]
        return command

    def record_path(self) -> Path:
        """いま動いている llama-server を、どう立ち上げたかの控え（ポートごと）。"""
        folder = Path(os.environ.get("TEMP") or Path.home()) / "r10"
        return folder / f"llama-server-{self.port()}.json"

    def _same_start(self) -> bool:
        """動いている llama-server が、このロードセットと同じ立ち上げ方か。

        控えが無い（r10 の外で立ち上げた・前の版の r10 が立ち上げた）なら、
        違うものとして扱う。同じモデルでも読み込み方が違えば立て直す。
        """
        exe, model = self.exe(), pick_model(self.settings)
        if exe is None or model is None:
            return False
        try:
            recorded = json.loads(self.record_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return isinstance(recorded, dict) and \
            recorded.get("command") == self.command(exe, model)[1:]

    def client(self) -> Llama:
        if self.loadset is not None:
            return self.loadset.client(self.settings.url, self.settings.model)
        profile = self.profile()
        return Llama(self.settings.url, model="", timeout=profile.request_timeout,
                     answer_first=profile.answer_first)

    def _ready(self, client: Llama) -> Llama:
        """返す判定器に、落ちたら立て直す道を付ける。"""
        client.revive = self.revive
        return client

    def revive(self, why: str = "") -> bool:
        """落ちた llama-server を、同じ立ち上げ方で立て直す。立て直せたら（動いていたら）True。

        2026-10-04、Qwen3.6-35B-A3B（速さ優先）が 6 時間 40 分・約 2300 問のあとに
        ``CUDA error: an illegal memory access`` で落ちた。r10 は立て直さず、つながらない
        ことを「質問」として人に見せて止まった。いまは、聞いている最中に接続を切られたら
        ここで立て直し、同じ問いをもう一度聞く（:meth:`Llama._post`）。何本もの糸が同時に
        気づいても、立て直すのは 1 回。落ち続けるなら（10 分に 3 回）諦めて人に言う。
        """
        with self._reviving:
            if self.alive():
                return True  # ほかの糸がもう立て直した
            if os.environ.get(ENV_OFF) or not self.settings.autostart:
                return False
            now = time.monotonic()
            self._revived = [t for t in self._revived if now - t < REVIVE_WINDOW]
            say = self._say
            if len(self._revived) >= REVIVE_LIMIT:
                say(f"judge  llama-server が {int(REVIVE_WINDOW // 60)} 分に {REVIVE_LIMIT} 回"
                    "落ちました。もう立て直しません")
                return False
            self._revived.append(now)
            crash = self.tail(4)
            kept = self._keep_crash_log()
            reason = (why.splitlines() or [""])[0][:160]
            say(f"judge  llama-server が落ちていました（{reason}）。同じ立ち上げ方で立て直します"
                + (f"\n{crash}" if crash else "") + (f"\n落ちたときの記録: {kept}" if kept else ""))
            if self.on_revive is not None:
                try:
                    self.on_revive()
                except Exception:  # noqa: BLE001 - 知らせられなくても立て直す
                    pass
            self.process = None
            if listener(self.port())[0]:  # 答えないのにポートを握ったまま残っている
                self.stop_whatever_listens()
            try:
                self.ensure(log=say)
            except JudgeUnavailable as exc:
                say(f"judge  立て直せませんでした: {str(exc).splitlines()[0]}")
                return False
            return True

    def alive(self) -> bool:
        usable, _ = self.client().available()
        return usable

    def ensure(self, *, timeout: float | None = None,
               log=None) -> Llama:
        """動いている判定器を返す。要れば立ち上げて、待つ。"""
        from r10.judge.lifecycle import OnDemandLlama, enabled
        if enabled() and self.settings.layers != 0:
            if log is not None:
                self._say = log
            return OnDemandLlama(self, timeout=timeout)
        say = log or (lambda _m: None)
        if log is not None:
            self._say = log  # 立て直すときにも同じところへ書く
        timeout = timeout if timeout is not None else self.profile().start_timeout
        client = self.client()
        usable, detail = client.available()
        if usable and self.loadset is not None and not self._same_start():
            say(f"judge  動いている llama-server は、ロードセット「{self.loadset.name}」と"
                "立ち上げ方が違います。立て直します")
            if self.stop_whatever_listens():
                client = self.client()
                usable, detail = False, "立て直し中"
        if usable and self._wrong_model(detail):
            # **前に開いたときの llama-server が、別のモデルのまま残っている。**
            # 管理画面を閉じても llama-server は落ちない。そのまま使うと、
            # 実験室でモデルを切り替えても必ず gemma になった（D-054）。
            say(f"judge  動いているのは {detail.split('（')[0]}。"
                "頼まれたモデルに立て直します")
            if self.stop_whatever_listens():
                client = self.client()
                usable, detail = False, "立て直し中"
        if usable:
            return self._ready(client)
        if os.environ.get(ENV_OFF):
            raise JudgeUnavailable(f"{ENV_OFF} が立っているので判定器は使いません")
        if not self.settings.autostart:
            raise JudgeUnavailable(explain(detail, self))
        self.start(log=say)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            usable, detail = client.available()
            if usable:
                say(f"judge  用意できました: {detail}")
                return self._ready(client)
            if self.process is not None and self.process.poll() is not None:
                raise JudgeUnavailable(explain(self.tail(), self))
            time.sleep(1.0)
        raise JudgeUnavailable(
            f"判定器が {int(timeout)} 秒たっても応答しません。\n{self.tail()}")

    def start(self, *, log=None) -> None:
        say = log or (lambda _m: None)
        exe = self.exe()
        if exe is None:
            raise JudgeUnavailable(explain("llama-server が見つかりません", self))
        model = pick_model(self.settings)
        if model is None:
            raise JudgeUnavailable(explain("使えるモデルが見つかりません", self))
        self.model = model

        profile = self.profile()
        command = self.command(exe, model)
        if profile.note:
            say(f"judge  {model.name}: {profile.note}")

        self.log_path = self.log_file()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        try:  # 前の記録（落ちたときの様子が残っている）は 1 つ前として取っておく
            if self.log_path.exists() and self.log_path.stat().st_size:
                os.replace(self.log_path, self.log_path.with_suffix(".prev.log"))
        except OSError:
            pass
        say(f"judge  {model.name} を立ち上げます（{exe}）")
        handle = open(self.log_path, "w", encoding="utf-8", errors="replace")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.process = subprocess.Popen(command, stdout=handle, stderr=handle,
                                        creationflags=flags,
                                        env={**os.environ, **self.env} if self.env else None)
        try:  # どう立ち上げたかを控える（次に同じ立ち上げ方なら使い回すため）
            self.record_path().write_text(json.dumps(
                {"pid": getattr(self.process, "pid", 0), "command": command[1:],
                 "loadset": getattr(self.loadset, "id", "")}, ensure_ascii=False),
                encoding="utf-8")
        except (OSError, TypeError, ValueError):  # 控えは無くても動く
            pass

    def stop(self) -> None:
        from r10.judge.lifecycle import in_use
        if in_use(self):
            return  # A switch/close may not interrupt another job's lease.
        if self.process is None:
            return
        try:
            self.process.terminate()
            self.process.wait(timeout=10)
        except Exception:  # pragma: no cover - 落とせなければ放っておく
            pass
        self.process = None

    def _wrong_model(self, detail: str) -> bool:
        """動いているものが、設定で頼んだモデルと違うか。

        設定でモデルを決めていない（自動で選ぶ）なら、何が動いていても
        それでよい。
        """
        if not self.settings.model:
            return False
        wanted = Path(self.settings.model).name
        running = detail.split("（")[0].strip()
        return bool(running) and running != wanted

    def port(self) -> int:
        try:
            return int(self.settings.url.rsplit(":", 1)[-1].strip("/"))
        except ValueError:
            return 0

    def stop_whatever_listens(self) -> bool:
        """このポートで待っている **llama-server** を落とす。落とせたら True。

        自分で立てたものでなくても落とす。ただし中身が llama-server の
        ときだけ——同じポートで LM Studio などが動いていたら、それは人の
        ものなので触らない（:func:`listener`）。
        """
        self.stop()
        pid, image = listener(self.port())
        if not pid or image.lower() != "llama-server.exe":
            return False
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            return False
        for _ in range(20):  # ポートが空くまで待つ
            if not listener(self.port())[0]:
                return True
            time.sleep(0.25)
        return False

    def using(self) -> str:
        """いま動いている判定器が使っているモデルの名前。"""
        usable, detail = self.client().available()
        return detail.split("（")[0].strip() if usable else ""

    def _keep_crash_log(self, keep: int = 5) -> Path | None:
        """落ちたときの記録を、日時つきで取っておく（立て直すと記録は書き直されるので）。"""
        log = self.log_path or self.log_file()
        if not log.exists():
            return None
        kept = log.with_name(f"{log.stem}-crash-{time.strftime('%Y%m%d-%H%M%S')}.log")
        try:
            kept.write_bytes(log.read_bytes())
        except OSError:
            return None
        for old in sorted(log.parent.glob(f"{log.stem}-crash-*.log"))[:-keep]:
            try:
                old.unlink()
            except OSError:
                pass
        return kept

    def log_file(self) -> Path:
        """llama-server の記録。既定のポート以外（ペットの耳など、2 つ目）は別の記録に書く。"""
        folder = Path(os.environ.get("TEMP") or Path.home()) / "r10"
        return folder / ("llama-server.log" if self.settings.url == DEFAULT_URL
                         else f"llama-server-{self.port()}.log")

    def tail(self, lines: int = 12) -> str:
        # 自分で立てていなくても（前のペットが立てたものを使い回している）、記録は同じ場所
        path = self.log_path or self.log_file()
        if not path.exists():
            return ""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])


def listener(port: int) -> tuple[int, str]:
    """このポートで待っているプロセスの (PID, 実行ファイル名)。いなければ (0, "")。

    Windows に最初からある ``netstat`` と ``tasklist`` だけで調べる。
    """
    if not port or sys.platform != "win32":
        return 0, ""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        table = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                               text=True, errors="replace", timeout=15,
                               creationflags=flags).stdout
    except Exception:
        return 0, ""
    pid = 0
    for line in table.splitlines():
        parts = line.split()
        if (len(parts) >= 5 and parts[1].endswith(f":{port}")
                and parts[3].upper() == "LISTENING" and parts[4].isdigit()):
            pid = int(parts[4])
            break
    if not pid:
        return 0, ""
    try:
        row = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, errors="replace",
                             timeout=15, creationflags=flags).stdout.strip()
    except Exception:
        return pid, ""
    image = row.split(",")[0].strip('"') if row.startswith('"') else ""
    return pid, image


# ---------------------------------------------------------------------------
# 使えないときの直し方
# ---------------------------------------------------------------------------


def explain(detail: str, server: "Server | None" = None) -> str:
    """次に打つものまで書いた文にする。"""
    settings = server.settings if server else Settings.load()
    lines = ["判定器（SLM）を使えません", f"  理由: {detail}", ""]

    folder = server.llama_dir() if server else ""
    exe = find_exe(folder) if folder else find_exe()
    if exe is None and folder:
        lines += [
            f"  ■ このモデルは、並べて置いた llama.cpp（{folder}）で動かします。",
            "    入れ方は docs/INKLING.md にあります。いつもの llama.cpp は変えません",
            "",
        ]
    elif exe is None:
        lines += [
            "  ■ llama.cpp を入れてください（CUDA 版の zip を展開するだけです）:",
            "    https://github.com/ggml-org/llama.cpp/releases",
            r"    展開先を C:\tools\llama.cpp にすると、r10 が自分で見つけます",
            f"    別の場所なら {ENV_LLAMA} にそのフォルダを入れてください",
            "",
        ]
    else:
        lines += [f"  llama-server: {exe}", ""]

    models = [m for m in find_models() if m.sees]
    if not models:
        lines += [
            "  ■ 目と耳を持つモデル（gguf ＋ mmproj）が見つかりません。",
            "    LM Studio で gemma-4-E4B-it を入れると、ここから見つかります:",
            f"    {MODEL_DIRS[0]}",
            f"    別の場所なら {ENV_MODEL} に gguf の場所を入れてください",
            "",
        ]
    else:
        lines += ["  使えるモデル:"] + [f"    {m.name}" for m in models[:5]] + [""]

    lines += [
        "  ■ 自分で立ち上げるなら:",
        f"    llama-server -m <model.gguf> --mmproj <mmproj.gguf> "
        f"-ngl 99 -c {settings.context} --port {settings.url.rsplit(':', 1)[-1]}",
        "",
        f"  設定は {settings_path()} にあります（autostart を false にすると",
        "  r10 は自分で立ち上げません）。",
    ]
    if server is not None and server.tail():
        lines += ["", "  直前のログ:", *(f"    {line}" for line in server.tail().splitlines())]
    return "\n".join(lines)
