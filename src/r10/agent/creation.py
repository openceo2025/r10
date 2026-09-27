"""作成モード — 木に無い依頼を、プロジェクトとスキルにする。

docs/AGENT_PLAN.md の 7。常駐が木を歩いて「この木には無い」に着いたら、
ここに来る。

    ① 使えるスキルが既にあるか探す（elements の木を歩く）
    ② 無ければ、どこに置くかを決める（既存のフォルダ／新しいフォルダ）
    ③ 名前を決める（判定器が案を出し、人が決める）
    ④ スキルの中身を誰が書くかを判定器が選ぶ（ChatGPT／手元のモデル／人に任せる）
    ⑤ 木を変える瞬間は 1 操作 1 承認: フォルダ → プロジェクト → スキル
    ⑥ 「これで終えてよいか」を人に聞いて、依頼を閉じる

プロジェクト（``programs/…/program.r10``）はスキルを呼ぶだけの 1 行と、
スキルへの参照（``名前.ref``）でできている。人が管理画面で作るものと同じ形。

画面も音も持たない。人に聞く・承認をもらうは常駐に渡された口を通す。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from r10.agent.resident import SKELETON_MARK, Act, _anything, _said, _shown
from r10.readiness import DRAFT, STATUS_KEY

# ⓪ 何を作るか
FOLDER_ONLY = "フォルダ（業務やアプリのまとまり）を作るだけ"
AUTOMATION = "自動化（プロジェクトとスキル）を作る"
# ① 探す
NO_SKILL = "使えるスキルは無い。新しく作る"
SKILL_BACK = "ここには無さそう。ひとつ上に戻る"
USE = "このスキルを使う"
DONT_USE = "使わない。新しく作る"
# ② 置く
NEW_FOLDER = "新しいフォルダを作って、そこに置く"
TOP = "（いちばん上）"
# ④ 書く
CHATGPT = "ChatGPT に書いてもらう（長い操作・込み入った画面）"
LOCAL = "手元のモデルに下書きを書かせる（短い操作）"
HUMAN = "人に決めてもらう"
RECORD = "やってみせる（押した場所と打った文字がそのまま手順になる）"
# ⑥ 終える
FINISH = "これで終える"
TRY = "作ったプロジェクトを実行してみる"

MAX_STEPS = 12
# 置き場所をすすめるのは、1 位がこれだけ抜けているときだけ。実測（E4B）では
# 上位がほぼ並び（メール要約: 新しいフォルダ 5.3 / mind-atlas 4.6、経費精算:
# codex 4.3 / mind-atlas 4.1 / 新しいフォルダ 4.1）、「おすすめ」は当てずっぽう
# だった。当てずっぽうに★を付けると、人はそれを押す。
PLACE_MARGIN = 1.0
NAME_LIMIT = 20

NAME_PROMPT = """{request}

この依頼のために作る{what}に、短い名前を 1 つ付けてください。
依頼の**中身**（どのアプリか、何の業務か）から名前を付けます。
「A はあるけど B を作って」「B を作って」のように、**作ってほしいもの**の名前が
言われていれば、それ（B）をそのまま使います。例に出ただけのもの（A）は使いません。
「音声」「声」「依頼」「自動化」という言葉は名前に入れないでください。
条件: {limit} 文字以内。フォルダ名になるので記号（\\ / : * ? " < > | .）を使わない。
名前だけを書く。前置きを書かない。"""


@dataclass
class Plan:
    """何をどこに作るか。承認を 1 つずつもらいながら埋まっていく。"""

    skill: Path | None = None  # 使う（または作った）スキルのフォルダ
    skill_is_new: bool = False
    skill_name: str = ""
    folder: Path | None = None  # プロジェクトを置くフォルダ
    folder_is_new: bool = False
    project_name: str = ""
    route: str = ""  # CHATGPT / LOCAL / RECORD
    body: str = ""  # LOCAL のときの element.yaml
    made: list[str] = field(default_factory=list)

    @property
    def project(self) -> Path | None:
        return (self.folder / self.project_name) if self.folder and self.project_name else None


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def create(resident) -> Act:
    """木に無い依頼を形にする。返す手:

        done    — 作って依頼を閉じた
        run     — 作ったプロジェクトを実行する（人が「実行してみる」を選んだ）
        chatgpt — スキルの骨組みを作った。続きはエディタと ChatGPT で
                  （``program`` に element.yaml の場所、``why`` に貼る依頼文）
        record  — スキルの中身はやってみせて作る（``program`` にスキルの名前）
        stop    — 人が止めた／承認されなかった
    """
    if resident.errand is None:
        return Act("done", why="依頼がありません")
    plan = Plan()
    resident.trail.add("note", "作成モードに入りました")

    what = kind(resident)
    if what is STOPPED:
        return _stop(resident)
    if what == FOLDER_ONLY:
        return folder_only(resident)

    found = find_skill(resident)
    if found is STOPPED:
        return _stop(resident)
    plan.skill = found

    where = place(resident)
    if where is STOPPED:
        return _stop(resident)
    plan.folder, plan.folder_is_new = where

    plan.project_name = name(resident, "プロジェクト（業務のまとまり）",
                             default=_title_of(plan.skill) if plan.skill else "")
    if not plan.project_name:
        return _stop(resident)

    if plan.skill is None:
        plan.skill_is_new = True
        plan.skill_name = name(resident, "スキル（画面を操作する部品）",
                               default=plan.project_name)
        if not plan.skill_name:
            return _stop(resident)
        plan.skill = _free(Path(resident.workspace.elements_root) / plan.skill_name)
        plan.skill_name = plan.skill.name
        plan.route = route(resident)
        if not plan.route:
            return _stop(resident)
        if plan.route == LOCAL:
            plan.body = _draft(resident, plan)

    return build(resident, plan)


def kind(resident):
    """何を作るか。**フォルダだけ**か、プロジェクトとスキルか。

    「コーデックスってあるけど、クロードを作って」はフォルダ（まとまり）を
    1 つ作ってほしいという依頼だった。作成モードがプロジェクトとスキルしか
    作れず、関係のない自動化の骨組みが 3 つできた（利用者の報告、D-058）。
    判定器がすすめ、人が決める。
    """
    choices = [AUTOMATION, FOLDER_ONLY]
    recommended = None
    if resident.judge is not None:
        decision = resident.judge.choose(
            f"{resident.request_line()}\n利用者は、何を新しく作ってほしいと言って"
            "いますか。", choices, context=resident.context(),
            audio=resident.voices(), kind="作成: 何を作るか", allow_ask=False)
        if decision.margin >= PLACE_MARGIN:
            recommended = decision.choice
    ordered = ([recommended] if recommended else []) + [c for c in choices if c != recommended]
    reply = resident.ask(
        "何を作りますか？", ordered,
        note=(f"おすすめ: {recommended}（いちばん上）。" if recommended else "")
        + "決めるのはあなたです。")
    if _stopped(reply):
        return STOPPED
    choice = getattr(reply, "choice", "")
    return choice if choice in choices else AUTOMATION


def folder_only(resident) -> Act:
    """フォルダを 1 つ作るだけ。置く場所 → 名前 → 承認 → 終わり。"""
    root = Path(resident.workspace.programs_root)
    groups = [root] + _groups(root)
    labels = [_where(root, folder) for folder in groups]
    reply = resident.ask("どこの下に作りますか？", labels,
                         note="いちばん上なら「（いちばん上）」です。")
    if _stopped(reply):
        return _stop(resident)
    choice = getattr(reply, "choice", "")
    parent = groups[labels.index(choice)] if choice in labels else root
    folder_name = name(resident, "フォルダ（業務やアプリのまとまり）")
    if not folder_name:
        return _stop(resident)
    folder = _free(parent / folder_name)
    shown = _shown(Path(resident.workspace.root), folder)
    if not resident.approve("フォルダを作る",
                            f"{shown} を作ります。中はまだ空です。"):
        return _declined(resident, "フォルダ")
    folder.mkdir(parents=True, exist_ok=True)
    resident.trail.add("approve", f"フォルダ {shown} を作りました")
    resident.workspace.reload()
    return _close(resident, f"フォルダを作りました: {shown}")


class _Stopped:
    def __repr__(self) -> str:  # pragma: no cover - 表示用
        return "STOPPED"


STOPPED: Any = _Stopped()


# ---------------------------------------------------------------------------
# ① 使えるスキルが既にあるか
# ---------------------------------------------------------------------------


def find_skill(resident) -> Path | None | Any:
    """elements の木を歩いて、使えるスキルを探す。無ければ None。

    歩き方は programs と同じ（呼べるのは直下だけ、1 段ずつ）。判定器が迷えば
    人に聞く。見つけたら「これを使いますか」と人に確かめる——**作らずに済む
    なら作らない**のが先。
    """
    root = Path(resident.workspace.elements_root)
    if not root.is_dir():
        return None
    here = root
    for _ in range(MAX_STEPS):
        nodes = _skill_nodes(here)
        if not nodes:
            return None
        labels = [label for _folder, label, _leaf in nodes]
        extra = [SKILL_BACK] if here != root else []
        choices = labels + extra + [NO_SKILL]
        picked = _choose(resident,
                         f"{resident.request_line()}\nこの依頼を自動化するのに"
                         f"使えるスキル（画面を操作する部品）を探しています。"
                         f"いま {_where(root, here)} にいます。次のどれですか。",
                         choices, kind="作成: 使えるスキルを探す",
                         ask="使えるスキルはありますか？")
        if picked is STOPPED:
            return STOPPED
        if picked == NO_SKILL or picked is None:
            return None
        if picked == SKILL_BACK:
            here = here.parent
            continue
        folder, label, leaf = nodes[labels.index(picked)]
        if not leaf:
            here = folder
            continue
        reply = resident.ask(
            f"判定器は「{label}」が使えそうだと言っています。これを使いますか？",
            [USE, DONT_USE],
            note="使うなら、このスキルを呼ぶプロジェクトを作ります。\n"
                 "※ 判定器は、関係の薄いスキルでも「使える」と言いがちです"
                 "（ログインのように、どの仕事の前にもありそうなもの）。"
                 "違うと思ったら「使わない」を押してください。")
        if _stopped(reply):
            return STOPPED
        if getattr(reply, "choice", "") == USE:
            resident.trail.add("note", f"既にあるスキル {_shown(resident.workspace.root, folder)} を使います")
            return folder
        return None
    return None


def _skill_nodes(folder: Path) -> list[tuple[Path, str, bool]]:
    """直下のスキル（element.yaml があるフォルダ）と、スキルを含むフォルダ。"""
    from r10.studio.model import ELEMENT_FILE

    out: list[tuple[Path, str, bool]] = []
    try:
        entries = sorted(Path(folder).iterdir())
    except OSError:
        return out
    for sub in entries:
        if not sub.is_dir() or sub.name.startswith((".", "_")):
            continue
        if (sub / ELEMENT_FILE).exists():
            out.append((sub, _title_line(sub), True))
        elif any(sub.rglob(ELEMENT_FILE)):
            inside = [p.name for p in sorted(sub.iterdir())
                      if p.is_dir() and not p.name.startswith((".", "_"))]
            out.append((sub, f"{sub.name} — 中にあるもの: {'、'.join(inside[:6])}", False))
    return out


def _title_line(folder: Path) -> str:
    title = _title_of(folder)
    return title if title == folder.name else f"{folder.name} — {title}"


def _title_of(folder: Path | None) -> str:
    import yaml

    from r10.studio.model import ELEMENT_FILE

    if folder is None:
        return ""
    try:
        data = yaml.safe_load((Path(folder) / ELEMENT_FILE).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 読めなければ名前だけ
        return Path(folder).name
    title = str((data or {}).get("title") or "").strip() if isinstance(data, dict) else ""
    return title or Path(folder).name


# ---------------------------------------------------------------------------
# ② どこに置くか
# ---------------------------------------------------------------------------


def place(resident) -> tuple[Path, bool] | Any:
    """プロジェクトを置くフォルダ。**判定器がすすめ、人が決める。**

    候補は programs の下の「まとまり」（program.r10 を持たないフォルダ）と、
    新しいフォルダ。歩いていた階層があれば、それを先にすすめる。
    """
    root = Path(resident.workspace.programs_root)
    groups = [root] + _groups(root)
    labels = [_where(root, folder) for folder in groups]
    choices = labels + [NEW_FOLDER]
    walked = resident.errand.at if resident.errand is not None else None
    recommended = None
    if walked is not None and Path(walked) in groups:
        recommended = labels[groups.index(Path(walked))]
    elif resident.judge is not None:
        decision = resident.judge.choose(
            f"{resident.request_line()}\nこの依頼のプロジェクトを、どこに置くのが"
            "よいですか。",
            choices, context=resident.context(), audio=resident.voices(),
            kind="作成: 置く場所", allow_ask=False)
        if decision.margin >= PLACE_MARGIN:
            recommended = decision.choice or None
    ordered = ([recommended] if recommended else []) + [c for c in choices if c != recommended]
    reply = resident.ask(
        "プロジェクトをどこに置きますか？", ordered,
        note=(f"おすすめ: {recommended}（いちばん上）。" if recommended else "")
        + "決めるのはあなたです。")
    if _stopped(reply):
        return STOPPED
    choice = getattr(reply, "choice", "")
    if choice in labels:
        return groups[labels.index(choice)], False
    # 新しいフォルダ。名前は欄に書いてもらうか、判定器の案を使う。
    typed = (getattr(reply, "text", "") or "").strip()
    folder_name = _clean(typed) if typed else name(resident, "フォルダ（業務の分類）")
    if not folder_name:
        return STOPPED
    return _free(root / folder_name), True


def _groups(root: Path, depth: int = 2) -> list[Path]:
    from r10.studio.model import PROGRAM_FILE

    out: list[Path] = []

    def walk(folder: Path, level: int) -> None:
        if level > depth:
            return
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            return
        for sub in entries:
            if not sub.is_dir() or sub.name.startswith((".", "_")):
                continue
            if (sub / PROGRAM_FILE).exists():
                continue
            out.append(sub)
            walk(sub, level + 1)

    walk(Path(root), 1)
    return out


# ---------------------------------------------------------------------------
# ③ 名前
# ---------------------------------------------------------------------------


def name(resident, what: str, *, default: str = "") -> str:
    """名前を決める。判定器が案を出し、人がそのまま使うか書き換える。"""
    suggestion = _clean(default)
    if resident.judge is not None:
        try:
            got = resident.judge.write(
                NAME_PROMPT.format(request=resident.request_line(), what=what,
                                   limit=NAME_LIMIT),
                audio=resident.voices(), limit=40)
            lines = (got or "").strip().splitlines()
            suggestion = _clean(lines[0]) if lines else suggestion
        except Exception as exc:  # noqa: BLE001 - 案が出なくても人が決められる
            resident.log(f"judge  名前の案を出せませんでした: {exc}")
    suggestion = suggestion or "新しいもの"
    return settle_text(resident, f"{what}の名前はこれでよいですか？", suggestion,
                       note="違う名前にするなら、下の欄に書くか、押しながら話して"
                            "「送る」を押してください。フォルダ名になります。",
                       clean=_clean)


# 「それでいい」の類。声で答えられたら、名前ではなく「案のままでよい」という返事。
AGREE = re.compile(r"^(はい|うん|ええ|そう|それで|そのまま|いい|良い|よい|ok|OK|"
                   r"オッケー|おっけー|大丈夫|だいじょうぶ|了解|問題ない)")


def settle_text(resident, question: str, suggestion: str, *, note: str,
                clean) -> str:
    """案を見せて、そのまま使うか書き換えるかを決めてもらう。止められたら空。

    書けば書いたもの、話せば話したもの（起こして「こう聞こえました」と確かめる）。
    ただし声が「それでいいよ」の類なら、それは**案を受ける**という返事——
    名前にしていたころは「『それでいいよ』と聞こえました。この名前で…」と
    聞き返した（利用者の報告、D-062）。
    """
    reply = resident.ask(question, [suggestion], note=note)
    if _stopped(reply):
        return ""
    if getattr(reply, "choice", "") == suggestion:
        return suggestion
    typed = clean(getattr(reply, "text", "") or "")
    if typed:
        return suggestion if agrees(typed) else typed
    # **声で答えられたら、その声が答。** 声を捨てて案のほうを使っていた
    # ため、話した名前がどれも無視された（利用者の報告、D-058）。
    spoken = clean(_heard(resident, getattr(reply, "wav", None)))
    if not spoken:
        return suggestion
    if agrees(spoken):
        return suggestion
    confirm = resident.ask(f"「{spoken}」と聞こえました。これでよいですか？",
                           [spoken, suggestion],
                           note="違えば、下の欄に書いて「送る」を押してください。")
    if _stopped(confirm):
        return ""
    if getattr(confirm, "choice", "") in (spoken, suggestion):
        return confirm.choice
    return clean(getattr(confirm, "text", "") or "") or spoken


def agrees(text: str) -> bool:
    """「それでいいよ」「はい」「OK」の類か。短いものだけ（名前と取り違えない）。"""
    text = text.strip().strip("。、！!　 ")
    return len(text) <= 12 and bool(AGREE.match(text))


def _heard(resident, wav) -> str:
    """声を文字に起こす。**名前は文字にしないと付けられない**ので、ここだけは
    起こした文字を使い、人に「こう聞こえた」と確かめてもらう。"""
    if not wav or resident.judge is None:
        return ""
    from r10.judge.hearing import transcribe

    try:
        return transcribe(resident.judge, wav)
    except Exception as exc:  # noqa: BLE001 - 起こせなければ案を使う
        resident.log(f"judge  名前を聞き取れませんでした: {exc}")
        return ""


def _clean(text: str) -> str:
    from r10.studio.model import ILLEGAL_NAME

    return ILLEGAL_NAME.sub("", str(text).strip().strip("「」\"' 　"))[:NAME_LIMIT].strip()


def _free(path: Path) -> Path:
    """ぶつからない名前。すでにあれば「名前2」「名前3」…。"""
    if not path.exists():
        return path
    for index in range(2, 100):
        candidate = path.with_name(f"{path.name}{index}")
        if not candidate.exists():
            return candidate
    raise ValueError(f"名前が決められません: {path.name}")


# ---------------------------------------------------------------------------
# ④ 誰が書くか
# ---------------------------------------------------------------------------


def route(resident) -> str:
    """スキルの中身を誰が書くか。**判定器が選び、迷えば人が決める。**

    「人に決めてもらう」を選んだら、やってみせる道も含めた 3 つを人に並べる。
    """
    picked = None
    if resident.judge is not None:
        decision = resident.judge.choose(
            f"{resident.request_line()}\nこの依頼の画面操作（スキル）を新しく作ります。"
            "中身を誰に書いてもらうのがよいですか。",
            [CHATGPT, LOCAL, HUMAN], context=resident.context(),
            audio=resident.voices(), kind="作成: 誰が書くか")
        if not decision.ask:
            picked = decision.choice
            resident.trail.add("note", f"スキルの書き方: {picked}（{decision.reason}）")
    if picked in (CHATGPT, LOCAL):
        return picked
    reply = resident.ask("スキルの中身を、どうやって作りますか？", [RECORD, CHATGPT, LOCAL])
    if _stopped(reply):
        return ""
    choice = getattr(reply, "choice", "")
    return choice if choice in (RECORD, CHATGPT, LOCAL) else CHATGPT


def _draft(resident, plan: Plan) -> str:
    from r10.agent import authoring

    errand = resident.errand
    try:
        return authoring.draft(resident.judge, "" if errand.voice_only else errand.said,
                               context=resident.context(), audio=resident.voices())
    except Exception as exc:  # noqa: BLE001 - 書けなければ骨組みで作る
        resident.log(f"judge  下書きを書けませんでした: {exc}")
        return ""


# ---------------------------------------------------------------------------
# ⑤ 1 操作 1 承認で作る
# ---------------------------------------------------------------------------


def build(resident, plan: Plan) -> Act:
    """フォルダ → プロジェクト → スキルの順に、1 つずつ承認をもらって作る。"""
    from r10.studio.model import PROGRAM_FILE

    workspace = resident.workspace
    root = Path(workspace.root)

    if plan.folder_is_new:
        if not resident.approve("フォルダを作る",
                                f"{_shown(root, plan.folder)} を作ります。"
                                "業務の分類です（中はまだ空です）。"):
            return _declined(resident, "フォルダ")
        plan.folder.mkdir(parents=True, exist_ok=True)
        plan.made.append(_shown(root, plan.folder))
        resident.trail.add("approve", f"フォルダ {_shown(root, plan.folder)} を作りました")

    project = _free(plan.project)
    plan.project_name = project.name
    call = plan.skill.name
    does = settle_text(resident, "このプロジェクトの説明（すること）はこれでよいですか？",
                       purpose(resident),
                       note="説明は、次に依頼されたとき判定器が「このプログラムが"
                            "すること」として読みます。違えば書き換えてください。",
                       clean=lambda text: str(text).replace('"""', "").strip()[:60])
    if not does:
        return _stop(resident)
    program_text = project_body(project.name, call, does)
    if not resident.approve(
            "プロジェクトを作る",
            f"{_shown(root, project)} を作ります。\n\n{PROGRAM_FILE}:\n{program_text}\n"
            f"参照: {call}.ref → {_shown(root, plan.skill)}"
            + ("（このあと作ります）" if plan.skill_is_new else "")):
        return _declined(resident, "プロジェクト")
    from r10.studio.model import write_ref

    project.mkdir(parents=True, exist_ok=True)
    (project / PROGRAM_FILE).write_text(program_text, encoding="utf-8")
    write_ref(project, call, plan.skill, root)
    plan.made.append(_shown(root, project))
    resident.trail.add("approve", f"プロジェクト {_shown(root, project)} を作りました")

    if plan.skill_is_new:
        act = _make_skill(resident, plan)
        if act is not None:
            return act

    workspace.reload()
    made = "、".join(plan.made)
    reply = resident.ask(f"作りました: {made}\nこれで依頼を終えてよいですか？",
                         [FINISH, TRY])
    if getattr(reply, "choice", "") == TRY:
        program = workspace.program(project)
        if program is not None:
            return Act("run", program, why="作ったプロジェクトを実行してみます")
    return _close(resident, f"作りました: {made}")


def _make_skill(resident, plan: Plan) -> Act | None:
    """3 つめの承認。LOCAL なら中身ごと、それ以外は骨組みを作って続きを渡す。"""
    from r10.agent.proposals import Proposal, Refused, apply
    from r10.studio.model import ELEMENT_FILE

    root = Path(resident.workspace.root)
    shown = _shown(root, plan.skill)
    address = ".".join(plan.skill.relative_to(resident.workspace.elements_root).parts)
    body = plan.body if plan.route == LOCAL and plan.body else skeleton(address, plan.skill_name)
    how = {LOCAL: "手元のモデルが書いた下書き", CHATGPT: "骨組み（中身は ChatGPT）",
           RECORD: "骨組み（中身はやってみせて作る）"}.get(plan.route, "骨組み")
    if not resident.approve("スキルを作る",
                            f"{shown} を作ります（{how}）。\n\n{ELEMENT_FILE}:\n{body}"):
        return _declined(resident, "スキル")
    try:
        apply(root, Proposal("new_element", shown, f"{shown} を作る", body=body, by="human"),
              workspace=resident.workspace)
    except Refused as exc:
        # モデルの下書きが検査を通らなければ、骨組みで作って人に言う。
        plan.skill.mkdir(parents=True, exist_ok=True)
        (plan.skill / ELEMENT_FILE).write_text(skeleton(address, plan.skill_name),
                                               encoding="utf-8")
        resident.tell(f"下書きはそのままでは動かないので、骨組みで作りました。\n{exc}")
    plan.made.append(shown)
    resident.trail.add("approve", f"スキル {shown} を作りました（{how}）")
    resident.workspace.reload()

    # 依頼文は**閉じる前に**組む。閉じると依頼の言葉もメモも消える。
    if plan.route == CHATGPT:
        request = chatgpt_request(resident, plan)
        resident.finish(f"{shown} の骨組みを作りました。続きは ChatGPT で", kind="note")
        return Act("chatgpt", plan.skill / ELEMENT_FILE, why=request)
    if plan.route == RECORD:
        request = _request(resident)
        resident.finish(f"{shown} の骨組みを作りました。続きはやってみせて", kind="note")
        return Act("record", plan.skill, why=request)
    return None


PURPOSE = """{request}

この依頼のために、画面操作を自動でするプログラムを作ります。そのプログラムが
**何をするのか**を、説明欄に書く 1 文にしてください。
条件: 40 文字以内。「〜する。」の形。依頼の言い回しをそのまま写さない。
「音声」「依頼」という言葉を使わない。前置きを書かない。"""


def purpose(resident) -> str:
    """プロジェクトの説明欄に書く 1 文。**依頼の文をそのまま書き込まない。**

    依頼の文（声なら書き起こし）をそのまま説明にしていたため、聞き違いの
    「コーデックスってあるけど、クロードを作って」が説明欄に残り、次の依頼
    で判定器が「このプログラムがすること」として読んだ（D-061）。判定器が
    中身から 1 文にし、承認の窓で人が見てから入る。書けなければ雛形のまま。
    """
    from r10.studio.model import PLACEHOLDER

    if resident.judge is None:
        return PLACEHOLDER
    try:
        got = resident.judge.write(PURPOSE.format(request=resident.request_line()),
                                   audio=resident.voices(), limit=80)
    except Exception as exc:  # noqa: BLE001 - 書けなければ雛形
        resident.log(f"judge  説明を書けませんでした: {exc}")
        return PLACEHOLDER
    lines = (got or "").strip().splitlines()
    text = lines[0].strip("「」\"' 　") if lines else ""
    return text[:60] if text else PLACEHOLDER


def project_body(title: str, call: str, request: str) -> str:
    """スキルを 1 つ呼ぶだけのプロジェクト。人が管理画面で作るものと同じ形。"""
    line = request.replace('"""', "").strip() or "（何をするプログラムか、1 行で）"
    return f'"""{title}\n\n{line}\n\n@schedule 手動\n"""\n\n{call}()\n'


def skeleton(address: str, title: str) -> str:
    """中身を後で入れるスキルの骨組み。**そのままでも検査は通る。**"""
    return (f"# ChatGPT が出した element.yaml で、丸ごと置き換えて使う。\n"
            f"name: {address}\n"
            f"title: {title}\n"
            f"{STATUS_KEY}: {DRAFT}\n"
            "steps:\n"
            f"  - say: {SKELETON_MARK}\n"
            "    confirm: このスキルの中身はまだありません。書いてから使ってください\n")


def chatgpt_request(resident, plan: Plan) -> str:
    """ChatGPT に渡す依頼文。**人の要望をそのまま入れる**（利用者の指示）。

    指示書（docs/CHATGPT_SKILL.md）の後ろに付けて、クリップボードに入る。
    声の依頼は書き起こししか無いので、聞き違いがありうると書き添える。
    """
    errand = resident.errand
    said = errand.said if errand is not None else ""
    heard = "（声で頼まれたものを書き起こしました。聞き違いがありえます）" \
        if errand is not None and errand.voice_only else ""
    notes = "\n".join(f"- {note}" for note in (errand.notes if errand else []))
    lines = ["---", "## 今回作ってほしいもの", "",
             f"利用者の要望{heard}:", f"「{said}」", "",
             f"スキルの名前（name）: {'.'.join(plan.skill.relative_to(resident.workspace.elements_root).parts)}",
             f"題（title）: {plan.skill_name}"]
    if notes:
        lines += ["", "やりとりの中で利用者が足したこと:", notes]
    # **いきなり書かせない。** やってみせて作った X の投稿は、アカウントが複数
    # あること・開きっぱなしのタブ・残っていたメンションを想定しておらず、
    # 1 手目で止まった（D-063）。先に想定を洗い出させ、分からないことを聞かせる。
    lines += ["", "進め方（必ずこの順で）:",
              "1. いきなり element.yaml を書かないでください。指示書の §7「その前に、"
              "設計する」の表を、この要望について埋めて見せてください",
              "2. 決まっていないところだけを、番号付きで一度に聞いてください"
              "（それぞれ「こうしようと思います」という案を添えて）",
              "3. 答えがそろってから、element.yaml と program.r10 を書いてください。"
              "投稿・送信・削除のような取り返しのつかない一手の前には、必ず照合を入れること"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 共通
# ---------------------------------------------------------------------------


def _choose(resident, question: str, choices: list[str], *, kind: str, ask: str):
    """判定器に選ばせ、迷えば同じ選択肢を人に並べる。"""
    png = resident.screen()
    if resident.judge is not None:
        decision = resident.judge.choose(question, choices, context=resident.context(),
                                         images=[png] if png else (),
                                         audio=resident.voices(), kind=kind)
        if not decision.ask and decision.choice:
            return decision.choice
    reply = resident.ask(ask, choices)
    if _stopped(reply):
        return STOPPED
    choice = getattr(reply, "choice", "")
    if choice in choices:
        return choice
    if _anything(reply):
        resident.errand.remember(_said(reply))
    return None


def _request(resident) -> str:
    errand = resident.errand
    return errand.said if errand is not None else ""


def _where(root: Path, folder: Path) -> str:
    return TOP if Path(folder) == Path(root) else _shown(root, folder).split("/", 1)[-1]


def _stopped(reply) -> bool:
    return reply is None or bool(getattr(reply, "stopped", False))


def _stop(resident) -> Act:
    resident.stop()
    return Act("stop")


def _declined(resident, what: str) -> Act:
    why = f"{what}を作るのは承認されませんでした。ここで止めます"
    resident.tell(why)
    resident.finish(why, kind="note")
    return Act("stop", why=why)


def _close(resident, why: str) -> Act:
    resident.tell(why)
    resident.finish(why, kind="done")
    return Act("done", why=why)
