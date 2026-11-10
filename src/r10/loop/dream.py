"""夢 — 日誌を読み返して、知識の木を書き直す（D-072）。

人が仕事を教わるとき、教わった側の頭の中を、教えた側は触れない。
寝ている間に記憶が整理され、次の日には思い出しやすくなっている。ここでも
同じにする。**木を書き直すのはこの夢だけで、人は触らない。**

モデルには木を丸ごと書き直させない。小さなモデルに全部を書かせると、
黙って節を落とす。代わりに**書き換えの指示（ops）**を書かせ、r10 が 1 つ
ずつ当てる。当てられない指示（無い節を指す、など）は捨てる。書き換える前の
木は ``tree-history/`` に残るので、悪い夢は巻き戻せる。

    add       parent の下に節を足す（title・text・steps）
    note      その節に覚えることを 1 文足す
    how       その節のやり方（手順の並び）を書き換える
    rename    名前を変える
    move      別の節の下へ移す
    merge     2 つの節を 1 つにまとめる
    drop_note 間違っていた覚え書きを消す
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from r10.judge.backend import Ask, JudgeUnavailable
from r10.loop.memory import ROOT_ID, Memory, Node, Tree, new_id
from r10.loop.learning import atomic_json, digest, unread_records
import uuid
import copy

JOURNAL_BUDGET = 8000  # 記録の境界で分割。未読の記録は次の夢に残す

PROMPT = """あなたは R10 の記憶係です。R10 は、会社のパソコンを人と一緒に操作する AI 社員です。
［日誌］は最近の R10 の仕事の記録、［知識の木］は今までに覚えたことです。
日誌を読み返して、次に同じ仕事をするときに役立つことを、木に整理してください。

［知識の木］（[ ] の中は節の id）
{tree}

［日誌］
{journal}

［整理のしかた］
- 仕事のまとまりごとに節を作る（例: 「X への投稿」の下に「アカウントの切り替え」）。似た節があれば、新しく作らずそこに書く
- note: 覚えておくこと。画面のどこに何があるか、会社の決まり、人に言われた注意。1 つにつき 1 文
- how: うまくいったやり方を、短い手順の並びで（何を押したか・何を打ったか）
- 人に「違う」と言われたことは、正しいほうを書く。間違っていた覚え書きは drop_note で消す
- その日かぎりのこと（投稿した本文そのもの、など）は書かない
- 直すことが無ければ ops は空でよい
ops の書き方:
  {{"op":"add","parent":"親の id","id":"new1","title":"節の名前","text":"覚えること","steps":["手順1","手順2"]}}
  {{"op":"note","id":"節の id","text":"覚えること"}}
  {{"op":"how","id":"節の id","steps":["手順1","手順2"]}}
  {{"op":"rename","id":"節の id","title":"新しい名前"}}
  {{"op":"move","id":"節の id","parent":"新しい親の id"}}
  {{"op":"merge","id":"消える節の id","into":"残る節の id"}}
  {{"op":"drop_note","id":"節の id","text":"消す覚え書き"}}
（add で作った節は、同じ答えの中で id に書いた仮の名前で指せる）
JSON だけを書いてください。"""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ops": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "op": {"type": "string", "enum": ["add", "note", "how", "rename", "move", "merge",
                                              "drop_note"]},
            "id": {"type": "string"}, "parent": {"type": "string"},
            "title": {"type": "string"}, "text": {"type": "string"},
            "steps": {"type": "array", "items": {"type": "string"}},
            "into": {"type": "string"}},
        "required": ["op"]}}},
    "required": ["ops"],
}


@dataclass
class Dreamt:
    changes: list[str] = field(default_factory=list)  # 当てた指示（人が読む）
    skipped: list[str] = field(default_factory=list)  # 当てられなかった指示
    read: int = 0  # 読み返した日誌の行数
    raw: str = ""
    unread: int = 0
    candidate: str = ""
    promoted: bool = False

    def describe(self) -> str:
        if self.skipped and not self.promoted:
            return "夢は保留です。読了位置は進めていません: " + "; ".join(self.skipped)
        if not self.read:
            return "新しく覚えることはありませんでした（日誌が空です）"
        head = f"日誌 {self.read} 行を読み返して、{len(self.changes)} か所を整理しました"
        result = head if self.changes else f"日誌 {self.read} 行を読み返しました。木は変えませんでした"
        return result + (f"。未読 {self.unread} 行は次の夢に残しています" if self.unread else "")


def dream(memory: Memory, backend, *, until: datetime | None = None) -> Dreamt:
    """Process an oldest-first bounded batch under a process lease.

    Validated operations retain their candidate and source cursors before promotion.
    A crash before the cursor commit replays reference learning, never desktop actions.
    """
    memory.folder.mkdir(parents=True, exist_ok=True)
    lock = memory.folder / "dream.lock"
    try:
        lease = lock.open("x", encoding="utf-8")
    except FileExistsError:
        return Dreamt(skipped=["別の夢が実行中、または中断した lease の確認が必要です"])
    try:
        with lease:
            lease.write(str(uuid.uuid4()))
        return _dream_batch(memory, backend, until=until)
    finally:
        lock.unlink()


def _dream_batch(memory: Memory, backend, *, until: datetime | None) -> Dreamt:
    try:
        pending = unread_records(memory)
    except ValueError as error:
        return Dreamt(skipped=[str(error)])
    eligible = [one for one in pending
                if until is None or str(one.get("at", "")) <= until.isoformat()]
    entries = []
    for entry in eligible:
        trial = entries + [entry]
        # Render a whole record; never pretend to have read a truncated prefix/tail.
        if len(journal_text(trial, budget=10**12)) > JOURNAL_BUDGET:
            break
        entries = trial
    if not entries:
        return Dreamt(unread=len(pending), skipped=["先頭の記録が日誌予算を超えています。記録を確認してください"] if pending else [])
    base = digest(memory.tree_path)
    tree = memory.tree()
    text = PROMPT.format(tree=tree.render(ids=True), journal=journal_text(entries))
    try:
        raw = backend.say(Ask(text), limit=1500, schema=SCHEMA)
    except JudgeUnavailable as exc:
        return Dreamt(skipped=[f"モデルに聞けませんでした: {exc}"], unread=len(pending))
    try:
        parsed = json.loads(raw)
        if (not isinstance(parsed, dict) or not isinstance(parsed.get("ops"), list)
                or not all(isinstance(op, dict) for op in parsed["ops"])):
            raise ValueError("ops must be a list of objects")
        for op in parsed["ops"]:
            kind = op.get("op")
            if kind not in ("add", "note", "how", "rename", "move", "merge", "drop_note"):
                raise ValueError("unknown operation")
            required = {"add": ("parent", "title"), "note": ("id", "text"),
                        "how": ("id",), "rename": ("id", "title"),
                        "move": ("id", "parent"), "merge": ("id", "into"),
                        "drop_note": ("id", "text")}[kind]
            if any(not isinstance(op.get(key), str) or not op[key].strip() for key in required):
                raise ValueError("operation fields missing")
            if "steps" in op and (not isinstance(op["steps"], list) or len(op["steps"]) > 30
                                  or any(not isinstance(step, str) or len(step) > 400 for step in op["steps"])):
                raise ValueError("steps must be a bounded string list")
            if kind == "how" and not op.get("steps"):
                raise ValueError("how needs steps")
    except (ValueError, TypeError) as error:
        return Dreamt(skipped=[f"夢の形式が不正です: {error}"], raw=raw, unread=len(pending))
    candidate_tree = copy.deepcopy(tree)
    got = apply(candidate_tree, parsed["ops"])
    got.raw, got.read = raw, len(entries)
    got.unread = len(pending) - len(entries)
    version = uuid.uuid4().hex
    got.candidate = version
    record = {"schema_version": 1, "id": version, "status": "candidate",
              "base_sha256": base, "at": datetime.now().isoformat(),
              "sources": [one["_cursor"] for one in entries],
              "changes": got.changes, "skipped": got.skipped,
              "tree": candidate_tree.as_json(), "verified_execution": False}
    destination = memory.folder / "dream-candidates" / (version + ".json")
    atomic_json(destination, record)
    if got.skipped or digest(memory.tree_path) != base:
        got.skipped.append("候補を保留しました。知識も読了位置も変更しません")
        return got
    if got.changes:
        memory.save_tree(candidate_tree, why=f"夢 {version}: {len(got.changes)} か所")
    record["status"] = "active"
    record["promoted_sha256"] = digest(memory.tree_path)
    atomic_json(destination, record)
    memory.set_state(dreamed_at=str(entries[-1].get("at", "")),
                     dream_cursor=entries[-1]["_cursor"], active_dream=version,
                     dream_unread=got.unread)
    got.promoted = True
    memory.write("dream", changes=got.changes, skipped=got.skipped, read=got.read,
                 candidate=version, sources=record["sources"], unread=got.unread)
    return got


def rollback_dream(memory: Memory, candidate_id: str) -> None:
    """Retire an active dream by restoring its exact base from immutable history.

    Refuse if another writer changed the active tree. Read cursors remain advanced;
    rollback never re-executes an episode or grants an action.
    """
    if not re.fullmatch(r"[a-f0-9]{32}", candidate_id):
        raise ValueError("invalid candidate id")
    path = memory.folder / "dream-candidates" / (candidate_id + ".json")
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("status") != "active" or digest(memory.tree_path) != record.get("promoted_sha256"):
        raise ValueError("active knowledge changed; inspect before rollback")
    base = record["base_sha256"]
    for old in (memory.folder / "tree-history").glob("*.json"):
        if digest(old) == base:
            body = json.loads(old.read_text(encoding="utf-8"))
            memory.save_tree(Tree(Node.of(body["root"])), why=f"rollback {candidate_id}")
            break
    else:
        if base != __import__("hashlib").sha256(b"").hexdigest():
            raise ValueError("base knowledge backup missing")
        memory.save_tree(Tree(), why=f"rollback {candidate_id}")
    record["status"] = "retired"
    atomic_json(path, record)
    memory.set_state(active_dream=None)


def journal_text(entries: Sequence[dict[str, Any]], budget: int = JOURNAL_BUDGET) -> str:
    """日誌を、モデルが読める短い文にする。入りきらなければ古いほうを落とす。"""
    lines: list[str] = []
    for entry in entries:
        kind = entry.get("kind")
        clock = str(entry.get("at", ""))[11:16]
        if kind == "request":
            lines.append(f"[{clock}] 依頼: 「{entry.get('text', '')}」")
        elif kind == "did":
            lines.append(f"  した: {entry.get('move', '')}")
        elif kind == "outcome":
            lines.append(f"    → {entry.get('was', '')}")
        elif kind == "heard":
            lines.append(f"  人が言った: {entry.get('text', '')}")
        elif kind == "ask":
            lines.append(f"  R10 が聞いた: {entry.get('text', '')}")
        elif kind == "answer":
            lines.append(f"  人の答え: {entry.get('text', '')}")
        elif kind == "refused":
            lines.append(f"  人が止めた: {entry.get('move', '')}")
        elif kind == "wrong_spot":
            lines.append(f"  押す場所を間違えた: {entry.get('target', '')}")
        elif kind == "not_found":
            lines.append(f"  見つからなかった: {entry.get('target', '')}")
        elif kind == "teach":
            lines.append(f"  人に教わった: {entry.get('text', '')}")
        elif kind == "loop":
            lines.append(f"  同じところを押し続けようとしたので、押さずに人に聞いた: "
                         f"{entry.get('move', '')}")
        elif kind == "finished" and entry.get("done"):
            lines.append("  （ここで頼まれたことは済んだと判断した）")
        elif kind == "correction":
            lines.append(f"  訂正: {entry.get('text', '')}")
        elif kind == "note":
            lines.append(f"[{clock}] 人のメモ: {entry.get('text', '')}")
        elif kind == "chat":
            lines.append(f"[{clock}] 人と話した: 人「{entry.get('text', '')}」"
                         f" R10「{entry.get('answer', '')}」")
        elif kind == "procedure":
            steps = " → ".join(entry.get("steps") or [])
            lines.append(f"[{clock}] 教わった手順「{entry.get('name', '')}」: {steps}")
        elif kind == "end":
            lines.append(f"  終わり（{entry.get('status', '')}）: {entry.get('report', '')}")
        else:
            # A new/unknown journal kind still reaches the model as a complete
            # record. Otherwise its cursor could advance without being shown.
            detail = {key: value for key, value in entry.items() if key not in ("at", "kind", "_cursor")}
            lines.append(f"[{clock}] {kind}: " + json.dumps(detail, ensure_ascii=False))
    text = "\n".join(lines)
    if len(text) > budget:
        text = "…（古いほうは省きました）\n" + text[-budget:]
    return text


def apply(tree: Tree, ops: Sequence[dict[str, Any]]) -> Dreamt:
    """指示を 1 つずつ当てる。当てられないものは捨てて、理由を残す。"""
    got = Dreamt()
    names: dict[str, str] = {}  # add の仮の名前 → 本当の id

    def node(ref: Any) -> Node | None:
        ref = str(ref or "").strip().strip("[]")
        return tree.find(names.get(ref, ref) or ROOT_ID)

    for op in ops:
        if not isinstance(op, dict):
            continue
        kind = str(op.get("op", ""))
        text = str(op.get("text") or "").strip()
        steps = [str(s).strip() for s in op.get("steps") or [] if str(s).strip()]
        title = str(op.get("title") or "").strip()
        if kind == "add":
            parent = node(op.get("parent"))
            if parent is None or not title:
                got.skipped.append(f"add: 親 {op.get('parent')!r} が無いか、名前がありません")
                continue
            twin = next((c for c in parent.children if c.title == title), None)
            fresh = twin or Node(new_id(), title)
            if text and text not in fresh.notes:
                fresh.notes.append(text)
            if steps:
                fresh.how = steps
            if twin is None:
                parent.children.append(fresh)
            if op.get("id"):
                names[str(op["id"])] = fresh.id
            got.changes.append(f"「{parent.title}」の下に「{title}」" +
                               ("（既にあったので書き足し）" if twin else ""))
            continue
        target = node(op.get("id"))
        if target is None or (target.id == ROOT_ID and kind in ("move", "merge")):
            got.skipped.append(f"{kind}: 節 {op.get('id')!r} がありません")
            continue
        if kind == "note" and text:
            if text not in target.notes:
                target.notes.append(text)
                got.changes.append(f"「{target.title}」に覚え書き: {text}")
        elif kind == "how" and steps:
            target.how = steps
            got.changes.append(f"「{target.title}」のやり方を書き直し（{len(steps)} 手）")
        elif kind == "rename" and title:
            got.changes.append(f"「{target.title}」→「{title}」")
            target.title = title
        elif kind == "move":
            parent = node(op.get("parent"))
            if parent is None or _inside(target, parent):
                got.skipped.append(f"move: 「{target.title}」を {op.get('parent')!r} へは移せません")
                continue
            old = tree.parent_of(target.id)
            if old is not None:
                old.children = [c for c in old.children if c.id != target.id]
            parent.children.append(target)
            got.changes.append(f"「{target.title}」を「{parent.title}」の下へ")
        elif kind == "merge":
            into = node(op.get("into"))
            if into is None or into is target or _inside(target, into):
                got.skipped.append(f"merge: 「{target.title}」をまとめる先がありません")
                continue
            old = tree.parent_of(target.id)
            if old is not None:
                old.children = [c for c in old.children if c.id != target.id]
            into.notes += [n for n in target.notes if n not in into.notes]
            into.how = into.how or target.how
            into.images += [i for i in target.images if i not in into.images]
            into.children += target.children
            got.changes.append(f"「{target.title}」を「{into.title}」にまとめた")
        elif kind == "drop_note" and text:
            kept = [n for n in target.notes if n != text]
            if len(kept) != len(target.notes):
                target.notes = kept
                got.changes.append(f"「{target.title}」から覚え書きを消した: {text}")
            else:
                got.skipped.append(f"drop_note: 「{target.title}」に「{text}」はありません")
        else:
            got.skipped.append(f"{kind}: 中身が足りません")
    return got


def _inside(node: Node, maybe_child: Node) -> bool:
    """``maybe_child`` が ``node`` 自身か、その子孫か（自分の下へは移せない）。"""
    return any(n is maybe_child for n, _ in node.walk())


def _ops(raw: str) -> list[dict[str, Any]]:
    try:
        found = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw or "", re.S)
        try:
            found = json.loads(match.group(0)) if match else {}
        except json.JSONDecodeError:
            found = {}
    ops = found.get("ops") if isinstance(found, dict) else None
    return [op for op in ops or [] if isinstance(op, dict)]


# ---------------------------------------------------------------------------
# 前の r10 で作ったスキルを、はじめの記憶にする
# ---------------------------------------------------------------------------


OLD_SKILLS = "前の R10 で作ったスキル（参考）"


def seed_from_old(memory: Memory, workspace: Path | str) -> int:
    """``elements/`` と ``programs/`` を、木の 1 つの節の下に写す。足した数を返す。

    前の r10 のスキルは、人が書いた手順（``say:``）を持っている。いまの
    やり方では手順は使わないが、「前にこうやった」という記憶としては役に
    立つ。一度写したら、あとは夢が整理する。
    """
    import yaml

    workspace = Path(workspace)
    tree = memory.tree()
    if any(c.title == OLD_SKILLS for c in tree.root.children):
        return 0
    holder = Node(new_id(), OLD_SKILLS)
    for path in sorted((workspace / "elements").rglob("element.yaml")):
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        steps = [str(s.get("say")) for s in raw.get("steps") or []
                 if isinstance(s, dict) and s.get("say")]
        title = str(raw.get("title") or raw.get("name") or path.parent.name)
        holder.children.append(Node(new_id(), title, how=steps[:30],
                                    notes=[f"場所: {path.parent.relative_to(workspace).as_posix()}"]))
    for path in sorted((workspace / "programs").rglob("program.r10")):
        first = next((line.strip("# ").strip()
                      for line in path.read_text(encoding="utf-8").splitlines()
                      if line.strip()), "")
        holder.children.append(Node(new_id(), path.parent.name, notes=[
            f"場所: {path.parent.relative_to(workspace).as_posix()}"] + ([first] if first else [])))
    if not holder.children:
        return 0
    tree.root.children.append(holder)
    memory.save_tree(tree, why="前の R10 のスキルを写した")
    return len(holder.children)
