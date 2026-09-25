"""木の手入れの提案 — SLM が書き、**人が毎回承認する**。

判定器は木を直接いじらない。書くのは提案だけで、提案は ``proposals/`` に
ファイルとして積まれる。人が管理画面で 1 件ずつ見て、通すか捨てるかを決める。
通したものだけが木に入る（docs/DECISIONS.md D-046）。

なぜ毎回聞くのか。木は**業務そのもの**で、静かに変わると誰も気づけない。
自動化の価値は「同じことが同じように起きる」ことにあるので、その同じことを
モデルが勝手に書き換えられると、価値のほうが消える。慣れてきたら承認を
飛ばす道（``auto``）を足せるように、判断の場所は 1 か所にまとめてある。

**消す提案は作れない。** 足す・直すだけ。消すのは人の仕事のままにしておく。
戻せない操作を、確かめられない相手に渡さない。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

FOLDER = "proposals"
PENDING, APPROVED, REJECTED = "pending", "approved", "rejected"

KINDS = {
    "new_program": "プログラムを作る",
    "new_element": "実行要素を作る",
    "edit": "中身を書き換える",
    "ref": "参照（.ref）を置く",
    "knowledge": "覚えておくことを足す",
    "schedule": "予定を変える",
}


class Refused(Exception):
    """提案を木に入れられない。理由は人に出す。"""


@dataclass
class Proposal:
    """1 件の提案。承認されるまで、木には何も起きない。"""

    kind: str
    target: str  # ワークスペースからの相対パス
    title: str
    why: str = ""
    body: str = ""  # 書き込む中身（edit / new_*）
    extra: dict[str, Any] = field(default_factory=dict)
    ident: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    at: datetime = field(default_factory=datetime.now)
    by: str = "slm"
    status: str = PENDING
    decided_at: datetime | None = None
    note: str = ""  # 人が却下したときの理由

    @property
    def what(self) -> str:
        return KINDS.get(self.kind, self.kind)

    @property
    def headline(self) -> str:
        return f"{self.what}: {self.title}"

    def as_json(self) -> dict[str, Any]:
        out = {"ident": self.ident, "at": self.at.isoformat(timespec="seconds"),
               "kind": self.kind, "target": self.target, "title": self.title,
               "why": self.why, "body": self.body, "extra": self.extra,
               "by": self.by, "status": self.status, "note": self.note}
        if self.decided_at:
            out["decided_at"] = self.decided_at.isoformat(timespec="seconds")
        return out

    @classmethod
    def of(cls, raw: dict[str, Any]) -> "Proposal | None":
        if not isinstance(raw, dict) or not raw.get("kind"):
            return None
        try:
            at = datetime.fromisoformat(str(raw.get("at")))
        except (TypeError, ValueError):
            at = datetime.now()
        decided = raw.get("decided_at")
        try:
            decided_at = datetime.fromisoformat(str(decided)) if decided else None
        except ValueError:
            decided_at = None
        return cls(str(raw["kind"]), str(raw.get("target") or ""),
                   str(raw.get("title") or ""), str(raw.get("why") or ""),
                   str(raw.get("body") or ""), dict(raw.get("extra") or {}),
                   str(raw.get("ident") or uuid.uuid4().hex[:8]), at,
                   str(raw.get("by") or "slm"), str(raw.get("status") or PENDING),
                   decided_at, str(raw.get("note") or ""))


# ---------------------------------------------------------------------------
# 置き場
# ---------------------------------------------------------------------------


class Book:
    """提案のたまり場。1 件 1 ファイル。"""

    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.folder = self.root / FOLDER

    def path_of(self, proposal: Proposal) -> Path:
        return self.folder / f"{proposal.ident}.json"

    def put(self, proposal: Proposal) -> Proposal:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path_of(proposal).write_text(
            json.dumps(proposal.as_json(), ensure_ascii=False, indent=2),
            encoding="utf-8")
        return proposal

    def all(self) -> list[Proposal]:
        out: list[Proposal] = []
        if not self.folder.exists():
            return out
        for path in sorted(self.folder.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            found = Proposal.of(raw)
            if found is not None:
                out.append(found)
        out.sort(key=lambda p: p.at)
        return out

    def pending(self) -> list[Proposal]:
        return [p for p in self.all() if p.status == PENDING]

    def get(self, ident: str) -> Proposal | None:
        return next((p for p in self.all() if p.ident == ident), None)

    # -- 決める ------------------------------------------------------------

    def approve(self, proposal: Proposal, *, workspace=None,
                trail=None) -> list[str]:
        """木に入れる。**入れられないなら入れない**——先に検算する。"""
        changed = apply(self.root, proposal, workspace=workspace)
        proposal.status = APPROVED
        proposal.decided_at = datetime.now()
        self.put(proposal)
        if trail is not None:
            trail.add("approve", f"{proposal.headline}", ident=proposal.ident,
                      target=proposal.target, changed=changed)
        return changed

    def reject(self, proposal: Proposal, note: str = "", *, trail=None) -> Proposal:
        proposal.status = REJECTED
        proposal.note = note
        proposal.decided_at = datetime.now()
        self.put(proposal)
        if trail is not None:
            trail.add("reject", f"{proposal.headline}" + (f"（{note}）" if note else ""),
                      ident=proposal.ident, target=proposal.target)
        return proposal

    def propose(self, proposal: Proposal, *, trail=None) -> Proposal:
        self.put(proposal)
        if trail is not None:
            trail.add("propose", proposal.headline, ident=proposal.ident,
                      target=proposal.target, why=proposal.why)
        return proposal


# ---------------------------------------------------------------------------
# 木に入れる
# ---------------------------------------------------------------------------


def target_path(root: Path, target: str) -> Path:
    """ワークスペースの外を指す提案は、その場で断る。

    提案を書くのは人ではないので、``../../Windows`` のような行き先が来ないと
    決めつけない。**外に出られないことを、書く側の善意ではなく道で保証する。**
    """
    root = Path(root).resolve()
    candidate = (root / target).resolve()
    if candidate != root and root not in candidate.parents:
        raise Refused(f"ワークスペースの外は変更できません: {target}")
    return candidate


def apply(root: Path | str, proposal: Proposal, *, workspace=None) -> list[str]:
    """提案 1 件を木に入れる。入れたファイルの一覧を返す。"""
    from r10.studio.model import ELEMENT_FILE, PROGRAM_FILE

    root = Path(root)
    where = target_path(root, proposal.target)

    if proposal.kind == "knowledge":
        from r10.agent import knowledge

        if not where.is_dir():
            raise Refused(f"節がありません: {proposal.target}")
        refusal = knowledge.refusal(root, where)
        if refusal:
            raise Refused(refusal)
        knowledge.add(where, proposal.extra.get("said", ""), proposal.body, by="slm")
        return [str(knowledge.path_of(where).relative_to(root))]

    if proposal.kind == "ref":
        from r10.studio.model import write_ref

        name = str(proposal.extra.get("name") or "")
        to = target_path(root, str(proposal.extra.get("to") or ""))
        if not name or not to.exists():
            raise Refused("参照の名前か行き先がありません")
        path = write_ref(where, name, to, root)
        return [str(path.relative_to(root))]

    if proposal.kind == "schedule":
        from r10.studio.model import write_meta

        file = where / PROGRAM_FILE
        if not file.exists():
            raise Refused(f"プログラムがありません: {proposal.target}")
        write_meta(file, "schedule", proposal.body.strip() or None)
        return [str(file.relative_to(root))]

    if proposal.kind in ("new_program", "new_element", "edit"):
        name = PROGRAM_FILE if proposal.kind == "new_program" else ELEMENT_FILE
        file = where if where.suffix in (".r10", ".yaml") else where / name
        if proposal.kind == "edit" and not file.exists():
            raise Refused(f"書き換える先がありません: {proposal.target}")
        if proposal.kind != "edit" and file.exists():
            raise Refused(f"すでにあります: {proposal.target}")
        _check(file, proposal.body, root, workspace)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(_ending(proposal.body), encoding="utf-8")
        return [str(file.relative_to(root))]

    raise Refused(f"知らない提案です: {proposal.kind}")


def _ending(text: str) -> str:
    return text if text.endswith("\n") else text + "\n"


def _check(file: Path, body: str, root: Path, workspace) -> None:
    """入れる前に読めるか確かめる。**壊れたものを木に入れない。**

    提案を書いたのがモデルなら、書式の誤りは珍しくない。承認を押した人が
    「通したはずのものが動かない」に出会う前に、ここで止める。
    """
    import tempfile

    from r10.studio.check import check_file

    if workspace is None:
        from r10.studio.model import Workspace

        workspace = Workspace.load(root)
    import shutil

    with tempfile.TemporaryDirectory() as folder:
        scratch = Path(folder) / file.name
        scratch.write_text(_ending(body), encoding="utf-8")
        # 置き場所にある絵も一緒に見せる。見せないと image: の手順が
        # 「絵がありません」で必ず落ちる（押す場所を教わって直す道、6）。
        if file.parent.is_dir():
            for picture in file.parent.glob("*.png"):
                shutil.copy2(picture, Path(folder) / picture.name)
        problems = [p for p in check_file(scratch, workspace) if p.startswith("✗")]
    if problems:
        raise Refused("このままでは動きません:\n  " + "\n  ".join(problems))


def summarise(proposals: Iterable[Proposal]) -> str:
    items = list(proposals)
    if not items:
        return "承認待ちはありません"
    return f"承認待ちが {len(items)} 件あります: " + "、".join(p.title for p in items[:3])
