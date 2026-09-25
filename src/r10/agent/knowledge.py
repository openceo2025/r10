"""教わったこと — 人が囲んで、言って、その場所に残る。

画面の一部を四角で囲み、「ここの『未』は未処理のこと」と打つ。それだけで
覚える。覚えたものは**その木の節に置かれ**、次に同じ場所を通るとき判定器の
文脈に入る。

覚え方に 2 段ある。

``said``    人が打った言葉。そのまま残す。言い換えない。
``learned`` 判定器が 1 文に均したもの。判定器に渡すのはこちら。

人の言葉をそのまま渡さないのは、書き方が毎回ちがうから。「ここ」「これ」が
指すものは、囲んだ画像とその日の状況の中にしかない。**教わった瞬間の文脈を
畳み込んで、文だけで通じる 1 文にしておく**（日付・曜日・変数も一緒に渡す）。
畳み込みに失敗したら人の言葉をそのまま使う——覚えないより、そのまま覚える
ほうがいい。

節ごとに ``knowledge.yaml``。囲んだ絵は隣の ``knowledge/`` に残す。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

FILE = "knowledge.yaml"
IMAGES = "knowledge"
FOR_JUDGE = 8  # 1 か所につき渡す上限


@dataclass(frozen=True)
class Note:
    at: datetime
    said: str  # 人が打った言葉
    learned: str  # 判定器が均した 1 文
    image: str = ""  # knowledge/001.png（節からの相対）
    region: dict[str, int] = field(default_factory=dict)
    by: str = "human"

    @property
    def text(self) -> str:
        return self.learned or self.said

    def as_yaml(self) -> dict[str, Any]:
        out: dict[str, Any] = {"at": self.at.isoformat(timespec="seconds"),
                               "said": self.said, "learned": self.learned,
                               "by": self.by}
        if self.image:
            out["image"] = self.image
        if self.region:
            out["region"] = dict(self.region)
        return out

    @classmethod
    def of(cls, raw: Any) -> "Note | None":
        if not isinstance(raw, dict):
            return None
        try:
            at = datetime.fromisoformat(str(raw.get("at")))
        except (TypeError, ValueError):
            at = datetime.now()
        said = str(raw.get("said") or "")
        learned = str(raw.get("learned") or "")
        if not (said or learned):
            return None
        return cls(at, said, learned, str(raw.get("image") or ""),
                   dict(raw.get("region") or {}), str(raw.get("by") or "human"))


# 節として使ってよい場所。ワークスペースの直下はどちらでもない。
ROOTS = ("programs", "elements")


def refusal(root: Path | str, folder: Path | str) -> str | None:
    """そこを節として使えないなら、その理由。使えるなら ``None``。

    **ワークスペースの直下には何も置かない。** 根に置かれた知識は、どの業務
    にも効くように見えて、実際にはどこからも探されない場所に溜まる。実際に、
    木で何も選んでいないまま「教える」を使ったら、根に ``knowledge.yaml`` が
    できた（利用者の指摘）。

    r10 の根の下はまず ``programs/`` と ``elements/`` の 2 つで、その下は
    プロジェクトやスキルのフォルダ。覚えたことは**そのどれかに属する**。
    """
    root, folder = Path(root).resolve(), Path(folder).resolve()
    if folder == root:
        return ("ワークスペースの直下には覚えられません。\n"
                "  どの業務（programs/…）か、どのスキル（elements/…）の話かを"
                "選んでから教えてください")
    try:
        rel = folder.relative_to(root)
    except ValueError:
        return f"ワークスペースの外には覚えられません: {folder}"
    if rel.parts[0] not in ROOTS:
        return (f"programs/ か elements/ の中に覚えてください"
                f"（いまの指定: {rel.as_posix()}）")
    return None


def path_of(folder: Path | str) -> Path:
    return Path(folder) / FILE


def load(folder: Path | str) -> list[Note]:
    import yaml

    path = path_of(folder)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, Exception):  # noqa: B014 - YAML が壊れていても止めない
        return []
    if not isinstance(raw, list):
        return []
    return [note for note in (Note.of(item) for item in raw) if note is not None]


def save(folder: Path | str, notes: Sequence[Note]) -> Path:
    import yaml

    path = path_of(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump([note.as_yaml() for note in notes], allow_unicode=True,
                       sort_keys=False),
        encoding="utf-8")
    return path


def add(folder: Path | str, said: str, learned: str = "", *,
        png: bytes | None = None, region: dict[str, int] | None = None,
        by: str = "human") -> Note:
    """1 つ覚える。絵があれば隣に残す。"""
    folder = Path(folder)
    notes = load(folder)
    image = ""
    if png:
        pictures = folder / IMAGES
        pictures.mkdir(parents=True, exist_ok=True)
        name = f"{len(list(pictures.glob('*.png'))) + 1:03d}.png"
        (pictures / name).write_bytes(png)
        image = f"{IMAGES}/{name}"
    note = Note(datetime.now(), said.strip(), learned.strip(), image,
                dict(region or {}), by)
    notes.append(note)
    save(folder, notes)
    return note


def lines(folder: Path | str, limit: int = FOR_JUDGE) -> tuple[str, ...]:
    return tuple(note.text for note in load(folder)[-limit:] if note.text)


def gather(root: Path | str, folder: Path | str, limit: int = FOR_JUDGE) -> tuple[str, ...]:
    """その節と、その上の節ぜんぶから集める。

    「この業務では土日は動かさない」は業務のフォルダに、「この列の『未』は
    未処理」は要素のフォルダに置かれる。**どちらもその場所で効く**ので、
    根に向かって拾い上げる。
    """
    root, folder = Path(root).resolve(), Path(folder).resolve()
    found: list[str] = []
    here = folder
    while True:
        found = [note.text for note in load(here) if note.text] + found
        if here == root or here.parent == here or root not in here.parents:
            break
        here = here.parent
    return tuple(found[-limit:])


# ---------------------------------------------------------------------------
# 判定器に均してもらう
# ---------------------------------------------------------------------------

DISTIL = """人が画面の一部を四角で囲み、次のように説明しました。

「{said}」

この説明を、あとで別の日に読んでも通じる 1 文に書き直してください。
「ここ」「これ」のような指す言葉は、囲まれた画像の中身で置き換えてください。
条件: 60 文字以内。事実だけ。前置きを書かない。1 文だけを書く。"""


def distil(judge, said: str, *, png: bytes | None = None, context=None) -> str:
    """人の言葉を、その場の文脈ごと 1 文に畳む。失敗したら元の言葉を返す。"""
    from r10.judge.backend import JudgeUnavailable

    try:
        got = judge.write(DISTIL.format(said=said.strip()), context=context,
                          images=[png] if png else (), limit=120)
    except (JudgeUnavailable, Exception):  # noqa: B014 - 覚えるほうを優先
        return said.strip()
    got = (got or "").strip().splitlines()
    first = got[0].strip() if got else ""
    return first.strip("「」\"' ") or said.strip()


def teach(judge, folder: Path | str, said: str, *, png: bytes | None = None,
          region: dict[str, int] | None = None, context=None) -> Note:
    """囲んだ絵と言葉を、この節の知識にする。"""
    return add(folder, said, distil(judge, said, png=png, context=context),
               png=png, region=region)


# 退かしたものの置き場。圧縮（1 フォルダ 1200 文字）で退かす元の言葉も、
# 人が初期化で退かしたものもここに積む。**消さない**——あとで要るかもしれない。
ARCHIVE = "archive.yaml"


def reset(folder: Path | str) -> int:
    """この節のナレッジを空にする。**上の節にも下の節にも触らない。**

    中身は ``archive.yaml`` の後ろに移すだけで、消さない。判定器に渡るのは
    ``knowledge.yaml`` だけなので、これで次の判断からは効かなくなる。
    退かした数を返す（0 なら何もしていない）。
    """
    folder = Path(folder)
    notes = load(folder)
    if not notes:
        return 0
    _archive(folder, notes, "人が初期化した")
    path_of(folder).unlink()
    return len(notes)


def _archive(folder: Path, notes: Sequence[Note], why: str) -> None:
    """退かす。``archive.yaml`` の後ろに足すだけで、消さない。"""
    import yaml

    archive = folder / ARCHIVE
    kept: list[Any] = []
    try:
        loaded = yaml.safe_load(archive.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            kept = loaded
    except (OSError, Exception):  # noqa: B014 - 壊れた退避先は上書きしない
        if archive.exists():
            archive = folder / f"archive-{datetime.now():%Y%m%d%H%M%S}.yaml"
    moved = datetime.now().isoformat(timespec="seconds")
    kept += [dict(note.as_yaml(), moved=moved, why=why) for note in notes]
    archive.write_text(yaml.safe_dump(kept, allow_unicode=True, sort_keys=False),
                       encoding="utf-8")


def remove(folder: Path | str, at: str) -> Note | None:
    """1 件だけ退かす。``at`` は覚えた時刻（``Note.as_yaml`` の ``at``）。

    判定器が**正しい枝を誤って捨てた**ときも、それはそのままナレッジになる。
    木が静かに汚れていくので、人が「きょう」から 1 件ずつ消せる道を持つ
    （docs/AGENT_PLAN.md の 5）。消したものも ``archive.yaml`` に残る。
    """
    folder = Path(folder)
    notes = load(folder)
    for index, note in enumerate(notes):
        if note.at.isoformat(timespec="seconds") == at:
            _archive(folder, [note], "人が消した")
            rest = notes[:index] + notes[index + 1:]
            if rest:
                save(folder, rest)
            else:
                path_of(folder).unlink(missing_ok=True)
            return note
    return None


# 1 フォルダのナレッジがこの文字数を超えたら、判定器が圧縮する（利用者の指定）。
# 毎回すべてを文脈に入れるので、際限なく増えると判定器の文脈を食い潰す。
LIMIT = 1200

COMPACT = """次は、業務ロボット R10 がこの場所で覚えていることの一覧です。

{notes}

同じことや似たことをまとめて、短い箇条書きに書き直してください。
条件: 全体で {limit} 文字以内。事実だけ。1 行に 1 つ。行頭は「- 」。
前置きや結びを書かない。元にない事実を足さない。"""


def size(folder: Path | str) -> int:
    """このフォルダで判定器に渡る文字数。"""
    return sum(len(note.text) for note in load(folder))


def compact(judge, folder: Path | str, *, limit: int = LIMIT) -> bool:
    """文字数が ``limit`` を超えていたら、判定器に圧縮させる。圧縮したら True。

    圧縮版を現役（``knowledge.yaml``）にし、**元の言葉は** ``archive.yaml``
    **に退かす**（利用者の指定）。圧縮に失敗したら何もしない——覚えている
    ものを壊すより、長いままのほうがいい。
    """
    folder = Path(folder)
    notes = load(folder)
    if judge is None or sum(len(note.text) for note in notes) <= limit:
        return False
    listing = "\n".join(f"- {note.text}" for note in notes)
    try:
        got = judge.write(COMPACT.format(notes=listing, limit=int(limit * 0.8)),
                          limit=max(200, limit))
    except Exception:  # noqa: BLE001 - 圧縮できなくても覚えたものは残す
        return False
    lines = [line.strip()[2:].strip() for line in (got or "").splitlines()
             if line.strip().startswith("- ")]
    lines = [line for line in lines if line]
    if not lines or sum(len(line) for line in lines) > limit:
        return False
    _archive(folder, notes, "圧縮した元")
    now = datetime.now()
    save(folder, [Note(now, "（圧縮）", line, by="slm-compact") for line in lines])
    return True
