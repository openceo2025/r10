"""依頼の言葉から、プログラムの入力の案を作る（D-066）。

「OpenCEO のアカウントで X に投稿して。本文はテスト 2 回目です」——人は依頼の
中で、**どのアカウントで・何を**を、もう言っている。r10 はそれを捨てて、
走らせてから「アカウントはどれですか」「本文を書いてください」と聞き直して
いた（利用者の報告）。

ここでは判定器に**案**を作らせる。案は人に見せて確かめてから使う——入力の窓
に最初から入れておき、人が「送る」を押したものだけを使う。声の書き起こしを
そのまま使わないのと同じ理由で、聞き違いがそのまま投稿になってはいけない
（D-055、D-063）。

    @input アカウント = アカウント(x)  登録したアカウントから、依頼で言われたものを選ばせる
    @input 本文 = 聞く                 依頼の中で、その入力として言われた言葉を書き出させる

判定器には、依頼が声なら声だけを渡す（文字を渡さない、D-055）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

NOT_SAID = "依頼では言っていない"
NOTHING = "なし"
# アカウントを判定器だけで決めてよい差。届かなければ案を出さない（人が選ぶ）。
ACCOUNT_MARGIN = 1.0
TEXT_LIMIT = 600


@dataclass(frozen=True)
class Proposal:
    """入力 1 つぶんの案。"""

    name: str
    kind: str  # account / text
    value: str  # account なら ref、text なら文
    shown: str  # 人に見せる形


def wanted(program: Any) -> list[tuple[str, Any]]:
    """走らせるときに人に聞く入力（``聞く`` / ``アカウント(x)``）。"""
    from r10.program import AskFor, default_value

    out: list[tuple[str, Any]] = []
    for spec in getattr(program, "inputs", None) or []:
        name, _sep, default = (part.strip() for part in str(spec).partition("="))
        value = default_value(default, datetime.now()) if default else None
        if isinstance(value, AskFor):
            out.append((name, value))
    return out


def propose(resident, program: Any) -> dict[str, Proposal]:
    """依頼から入力の案を作る。判定器が無い・言われていないものは入れない。"""
    errand = getattr(resident, "errand", None)
    if errand is None or getattr(resident, "judge", None) is None:
        return {}
    out: dict[str, Proposal] = {}
    for name, ask in wanted(program):
        try:
            item = (account_for(resident, name, ask.arg) if ask.kind == "account"
                    else text_for(resident, name))
        except Exception as exc:  # noqa: BLE001 - 案が作れなくても、走らせるときに聞く
            resident.log(f"judge  入力「{name}」の案を作れませんでした: {exc}")
            item = None
        if item is not None:
            out[name] = item
    if out:
        resident.trail.add("note", "依頼から入力の案: " + "、".join(
            f"{name} → {item.shown}" for name, item in out.items()))
    return out


def account_for(resident, name: str, platform: str) -> Proposal | None:
    """依頼で言われたアカウント。**登録したものの中からしか選ばない。**"""
    from r10 import accounts

    mine = accounts.for_platform(platform)
    if not mine:
        return None
    decision = resident.judge.choose(
        f"{resident.request_line()}\n依頼の中で、「{name}」にどの {platform} の"
        f"アカウントを使うと言っていますか。言っていなければ「{NOT_SAID}」を"
        "選んでください。",
        [a.choice for a in mine] + [NOT_SAID],
        context=resident.context(), audio=resident.voices(),
        margin=ACCOUNT_MARGIN, kind=f"依頼から入力: {name}")
    if decision.ask or decision.choice == NOT_SAID:
        return None
    chosen = next((a for a in mine if a.choice == decision.choice), None)
    if chosen is None:
        return None
    return Proposal(name, "account", chosen.ref, chosen.choice)


def text_for(resident, name: str) -> Proposal | None:
    """依頼の中で、その入力として言われた言葉。言われていなければ None。"""
    got = resident.judge.write(
        f"{resident.request_line()}\n依頼の中で「{name}」として言われた言葉を、"
        "言われたとおりに書き出してください。\n"
        "条件: 書き出した言葉だけを書く。かぎかっこ・前置き・説明を付けない。"
        f"「{name}」を言っていなければ「{NOTHING}」とだけ書く。",
        audio=resident.voices(), limit=TEXT_LIMIT)
    text = clean(got, name)
    if not text:
        return None
    return Proposal(name, "text", text, f"「{text}」")


def clean(written: str | None, name: str) -> str:
    """判定器が書いたものから、言葉だけを取り出す。無ければ空。"""
    lines = [line.strip() for line in (written or "").strip().splitlines() if line.strip()]
    if not lines:
        return ""
    text = "\n".join(lines).strip()
    for head in (f"{name}：", f"{name}:", f"{name}は", f"{name}　", f"{name} "):
        if text.startswith(head):
            text = text[len(head):].strip()
    text = text.strip("「」『』\"'“” 　")
    if not text or text == NOTHING or text.startswith(f"{NOTHING}（") or text in (
            f"{NOTHING}。", "言っていない", "言っていません"):
        return ""
    return text


__all__ = ["NOT_SAID", "NOTHING", "Proposal", "account_for", "clean", "propose",
           "text_for", "wanted"]
