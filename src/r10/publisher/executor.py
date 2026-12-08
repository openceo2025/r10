"""受け付けた依頼を走らせ、結果を状態に直す（D-064）。

走らせるのは**人が使うのと同じプログラム**（``programs/X/投稿する``、
``programs/note/公開する``）。
Publisher のために別の道を作らない——人が声で頼んで直してきた手順が、その
まま Publisher の依頼にも効くように。

違うのは 3 つだけ。

* 人への確認（confirm:）は省く。**人は Publisher で最終承認している**
* 本文をログに書かない（``<本文 N 文字>`` に伏せる）
* 結果を状態に直すときに、**戻れない一手**（X は Ctrl+Enter、note は「投稿する」）
  の前か後かを見る。
  前で止まったなら何も送っていない（failed）。後なら送ったかもしれない
  （outcome_unknown）——**自動で投稿し直さない**
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from r10.publisher import protocol
from r10.publisher.protocol import Refusal
from r10.publisher.store import Record, Store


@dataclass(frozen=True)
class Procedure:
    """あるサービスに投稿する手順。"""

    program: str  # programs/ からの場所（"X/投稿する"）
    element: str  # 戻れない一手のある実行要素の name
    element_file: str  # elements/ からの場所
    commit: tuple[str, str] = ("key", "ctrl+enter")  # 戻れない一手（動詞, 引数）
    # 実機で確かめて「使える」になるまで、Publisher の依頼では走らせない（D-083）。
    # 画面で一度も通していない手順で、取り返しのつかない一手を押さないため。
    ready_required: bool = False
    # 公開した場所を返す出力の名前と、その URL の形（{handle} は登録した ID）。
    url_output: str = ""
    url_prefix: str = ""

    def commit_step(self, root: Path) -> int:
        """戻れない一手が、実行要素の何手目か（1 から）。見つからなければ 1。

        見つからないときは**いちばん前**とみなす——どこで止まっても「送った
        かもしれない」側に倒れる。
        """
        try:
            data = yaml.safe_load((root / "elements" / self.element_file / "element.yaml")
                                  .read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return 1
        verb, argument = self.commit
        for index, step in enumerate((data or {}).get("steps") or [], start=1):
            if isinstance(step, dict) and str(step.get(verb, "")).strip() == argument:
                return index
        return 1


PROCEDURES = {
    # X は投稿のあと、その投稿を開いて URL を読む（D-087）。読めなければ成功と言わない
    "x": Procedure(program="X/投稿する", element="x.投稿する", element_file="x/投稿する",
                   url_output="投稿のURL", url_prefix="https://x.com/{handle}/status/"),
    "note": Procedure(program="note/公開する", element="note.公開する",
                      element_file="note/公開する", commit=("click", "投稿する"),
                      ready_required=True, url_output="記事のURL",
                      url_prefix="https://note.com/{handle}/n/"),
}
EXISTING_NOTE = Procedure(
    program="note/保存済みの下書きを公開する", element="note.保存済みの下書きを公開する",
    element_file="note/保存済みの下書きを公開する", commit=("click", "投稿する"),
    ready_required=True, url_output="記事のURL", url_prefix="https://note.com/{handle}/n/")
# 画像 1 枚つきの依頼の手順（D-086）。画像の無い手順はそのまま残し、画像が
# あるときだけこちらを走らせる。どちらも実機で「使える」になるまで走らせない。
WITH_IMAGE = {
    "x": Procedure(program="X/画像つきで投稿する", element="x.画像つきで投稿する",
                   element_file="x/画像つきで投稿する", ready_required=True,
                   url_output="投稿のURL", url_prefix="https://x.com/{handle}/status/"),
    "note": Procedure(program="note/見出し画像つきで公開する",
                      element="note.見出し画像つきで公開する",
                      element_file="note/見出し画像つきで公開する", commit=("click", "投稿する"),
                      ready_required=True, url_output="記事のURL",
                      url_prefix="https://note.com/{handle}/n/"),
}
# 単体ポスト（リンク無し）＋その返信（note の実URL）を、1回の Ctrl+Enter で
# 2本つづきのスレッドとして出す手順（2026-12-01、X改善案A）。本文に目印
# X_REPLY_MARKER があるときだけ、こちらを走らせる。戻れない一手は同じ Ctrl+Enter。
WITH_REPLY = {
    "x": Procedure(program="X/リプライつきで投稿する", element="x.リプライつきで投稿する",
                   element_file="x/リプライつきで投稿する",
                   url_output="投稿のURL", url_prefix="https://x.com/{handle}/status/"),
}
# 失敗の理由のうち、**何も送っていないなら**もう一度頼んでよいもの。
RETRYABLE = ("wrong_window", "timeout", "not_found")

# 2026-12-01 X改善案A（単体ポスト8本＋従来告知8本の2週間テスト）。
# 単体ポストでは、note の実URL を「1本目への自分のリプライ」にだけ置く。
# Publisher の依頼は content.text 1本なので、**本文の中に目印を1つ置き**、
# 走らせる直前に2本へ割って要素へ渡す（依頼の形＝protocol は変えない）。
# 承認される本文にも目印がそのまま出るので、何がどこへ行くかは読めば分かる。
X_REPLY_MARKER = "\n\n<<リプライ>>\n\n"


def is_reply_post(platform: str, text: str) -> bool:
    """この依頼は「1本目＋その返信」のスレッドで出すか。"""
    return platform == "x" and X_REPLY_MARKER in (text or "")


def split_reply(text: str) -> tuple[str, str]:
    """目印で本文を（1本目, リプライ）に割る。前後の空行は落とす。"""
    main, _, reply = str(text).partition(X_REPLY_MARKER)
    return main.rstrip(), reply.strip()


def procedure_for(platform: str, *, existing: bool = False,
                  media: bool = False, reply: bool = False) -> Procedure | None:
    if platform == "note" and existing:
        return EXISTING_NOTE
    if reply and not media:
        # 画像つきの依頼を黙ってスレッドの手順（画像を貼らない）に回さない。
        return WITH_REPLY.get(platform)
    return (WITH_IMAGE if media else PROCEDURES).get(platform)


def procedure_problem(root: Path, platform: str, *, existing: bool = False,
                      media: bool = False, reply: bool = False) -> str:
    """そのサービスの手順を、いま Publisher の依頼で走らせられない理由（無ければ空）。"""
    procedure = procedure_for(platform, existing=existing, media=media, reply=reply)
    if procedure is None or not (root / "programs" / procedure.program / "program.r10").exists():
        return f"{platform} に投稿する手順が R10 にありません"
    if procedure.ready_required:
        from r10 import readiness

        state = readiness.of_skill(root / "elements" / procedure.element_file)
        if not state.ready:
            return (f"{platform} の手順（elements/{procedure.element_file}）は、まだ実機で"
                    f"確かめていません（{state.why() or state.status}）。人が画面で確かめて"
                    "「使える」にするまで、R10 では実行しません")
    return ""


def has_procedure(root: Path, platform: str) -> bool:
    return not procedure_problem(root, platform)


def inputs_for(record: Record) -> dict[str, Any]:
    inputs = {"アカウント": record.account_ref, "本文": record.text}
    if is_reply_post(record.platform, record.text) and not record.media:
        # 目印で（1本目, リプライ）に割って、要素へは2つに分けて渡す。
        inputs["本文"], inputs["リプライ"] = split_reply(record.text)
    if record.media_copy:
        # 走らせる直前に確かめて R10 の記録の横に写した画像。元のファイルは使わない。
        copy = Path(record.media_copy)
        inputs["見出し画像" if record.platform == "note" else "画像"] = str(copy)
        inputs["確認の画像"] = str(copy.with_name(f"{record.request_id}-before.png"))
        if record.platform == "note":
            inputs["公開の画像"] = str(copy.with_name(f"{record.request_id}-after.png"))
    if record.platform == "note":
        inputs["題名"] = record.title
        if record.existing_draft:
            from r10 import article

            ref = record.existing_draft
            resume = record.resume_hint
            inputs.update({"ハンドル": record.expected_handle,
                           "下書きのURL": ref["edit_url"],
                           "公開設定URL": ref["edit_url"].replace("/edit/", "/publish/"),
                           "公開URL": f"https://note.com/{record.expected_handle}/n/{ref['note_key']}",
                           "本文の形": article.expected(record.text),
                           "題名の目印": ref["title_marker"], "本文の目印": ref["body_marker"],
                           "ウィンドウ": resume.get("window_title", ""),
                           "現在URL": resume.get("current_url", "")})
    return inputs


def x_work_for(record: Record) -> str | None:
    if record.platform != "x":
        return None
    # Publisher appends .try2/.try3 to the same operation when it can retry.
    operation = re.sub(r"[.:]try[23]$", "", record.request_id)
    return f"publisher:{operation}"


def secrets_of(record: Record) -> tuple[str, ...]:
    """ログで伏せる文字。本文そのものと、note なら貼って照合する形も。"""
    out = [record.text]
    if is_reply_post(record.platform, record.text):
        # 割った2本は本文そのものと違う文字列なので、それぞれも伏せる
        # （貼り付けの記録に1本目・リプライがそのまま出てしまう）。
        out += list(split_reply(record.text))
    if record.platform == "note" and record.text:
        from r10 import article

        shown = article.render(record.text)[1]
        out += [shown, article.visible(shown)]
    return tuple(dict.fromkeys(t for t in out if t))


def _own(where: dict[str, Any], procedure: Procedure, root: Path) -> bool:
    """この記録が、戻れない一手のある実行要素のものか。

    名前は ``name:``（note.公開する）でも、プログラムの中の呼び名（.ref の
    名前、公開する）でも来る。2026-10-30 まで呼び名だけを ``name:`` と比べて
    いたので一致せず、「投稿する」を押したあとの失敗を「押す前」と記録した。
    名前のどちらかか、実行要素の場所が合えば、その実行要素とみなす。
    """
    if procedure.element in (where.get("element"), where.get("element_name")):
        return True
    folder = where.get("folder")
    if not folder:
        return False
    try:
        return Path(folder).resolve() == (root / "elements" / procedure.element_file).resolve()
    except OSError:
        return False


def committed(result, procedure: Procedure, root: Path) -> bool:
    """戻れない一手（note の「投稿する」、X の Ctrl+Enter）を打ちかけたか。

    **手を出し始めた手順の記録で見る。** 止まった手順の理由（照合の失敗・時間
    切れなど）には左右されない。記録の無い結果（古い形）は、止まった場所が
    一手より後かで見る。
    """
    commit = procedure.commit_step(root)
    verb, argument = procedure.commit
    for mark in getattr(result, "begun", None) or ():
        if _own(mark, procedure, root) and (
                int(mark.get("step") or 0) >= commit
                or (mark.get("verb") == verb
                    and str(mark.get("argument", "")).strip() == argument)):
            return True
    failure = dict(getattr(result, "failure", {}) or {})
    return bool(failure) and _own(failure, procedure, root)         and int(failure.get("step") or 0) >= commit


def outcome(result, procedure: Procedure, root: Path) -> tuple[str, dict[str, Any] | None]:
    """走らせた結果を、プロトコルの状態に直す。**分からないものを成功と言わない。**"""
    status = getattr(result, "status", "")
    if status == "ok":
        return "succeeded", None
    failure = dict(getattr(result, "failure", {}) or {})
    reason = str(failure.get("reason") or "")
    hold = failure.get("hold_mark")
    hold_suffix = f"\n{hold}" if isinstance(hold, str) and hold else ""
    if status == "stopped":
        return "outcome_unknown", {
            "code": "stopped_by_operator", "retryable": False,
            "message": "実行中に人が止めました。投稿されたかどうか、画面で確かめてください"}
    if committed(result, procedure, root):
        return "outcome_unknown", {
            "code": "sent_but_unconfirmed", "retryable": False,
            "message": "投稿の操作のあとで、送信できたことを確かめられませんでした。"
                       "投稿されたかどうか、画面で確かめてください（自動で投稿し直しません）"
                       + hold_suffix}
    if not failure:  # 何も走らせる前に止めた（足りないもの・読めないプログラム）
        return "failed", {"code": "not_started", "retryable": False,
                          "message": "R10 が走り出す前に止まりました（投稿はしていません）"}
    return "failed", {
        "code": {"wrong_account": "account_not_verified", "verify_failed": "content_not_verified",
                 "no_account": "unknown_account_ref", "preflight": "not_started",
                 "blocked": "page_blocked", "no_field": "field_not_ready"}
        .get(reason, reason or "failed_before_posting"),
        "retryable": reason in RETRYABLE,
        "message": {"wrong_account": "画面のアカウントが、依頼のアカウントと一致しませんでした"
                                     "（投稿していません）",
                    "verify_failed": "投稿欄の中身が本文と一致しなかったので止めました"
                                     "（投稿していません）",
                    "blocked": "画面の案内が投稿欄の上に出ていたので、選ばずに止めました。"
                               "人が案内を閉じてから依頼し直してください（投稿していません）",
                    "no_field": "カーソルが投稿欄になく、欄を空にできなかったので、"
                                "本文を貼る手前で止めました（投稿していません）"}
        .get(reason, "投稿の操作の手前で止まりました（投稿はしていません）") + hold_suffix}


class Desk:
    """受け口と実行の間。管理画面が 1 つ持つ。"""

    def __init__(self, root: Path, *, store: Store | None = None,
                 accounts_get: Callable[[str], Any] | None = None,
                 accounts_for: Callable[[str], list] | None = None,
                 wake: Callable[[], None] | None = None,
                 log: Callable[[str], None] | None = None,
                 owner_issuer=None, existing_note_canary: bool = False,
                 image_canary: bool = False):
        from r10 import accounts

        self.root = Path(root)
        self.store = store or Store()
        self.accounts_get = accounts_get or accounts.get
        self.accounts_for = accounts_for or accounts.for_platform
        self.wake = wake or (lambda: None)
        self.log = log or (lambda _m: None)
        self.owner_issuer = owner_issuer
        # The first run of the saved-draft procedure, started on purpose. It
        # needs no pinned issuer: Publisher has verified the owner's request
        # (OpenCEO ADR 0100 / Publisher ADR 0047), and R10 trusts this PC.
        self._existing_note_canary = existing_note_canary
        # The first runs of the with-image procedures (D-086), started on purpose
        # with --image-canary. Every content/account/image guard still runs, and
        # nothing is promoted to ready by the flag itself.
        self.image_canary = image_canary
        if owner_issuer is not None:
            self.store.owner_ledger.require_issuer(owner_issuer)

    @property
    def existing_note_canary(self) -> bool:
        return self._existing_note_canary or bool(
            self.owner_issuer is not None and self.owner_issuer.existing_note_canary)

    @existing_note_canary.setter
    def existing_note_canary(self, on: bool) -> None:
        self._existing_note_canary = on

    # -- 受け口から --------------------------------------------------------

    def procedure_problem(self, platform: str, *, existing: bool = False,
                          media: bool = False, reply: bool = False) -> str:
        problem = procedure_problem(self.root, platform, existing=existing, media=media,
                                    reply=reply)
        procedure = procedure_for(platform, existing=existing, media=media, reply=reply)
        if (problem and media and not existing and self.image_canary and procedure
                and (self.root / "programs" / procedure.program / "program.r10").is_file()
                and (self.root / "elements" / procedure.element_file / "element.yaml").is_file()):
            return ""
        if (problem and platform == "note" and existing and self.existing_note_canary
                and (self.root / "programs" / EXISTING_NOTE.program / "program.r10").is_file()
                and (self.root / "elements" / EXISTING_NOTE.element_file / "element.yaml").is_file()):
            # Explicit startup trial; no readiness record is promoted and every
            # content/account/note-key guard still runs.
            return ""
        return problem

    def submit(self, body: bytes) -> tuple[int, dict[str, Any]]:
        if self.owner_issuer is not None:
            self.store.owner_ledger.require_issuer(self.owner_issuer)
        raw = protocol.parse(body)
        request_id = str(raw.get("request_id") or "")
        # **同じ request_id の再送は、中身を確かめ直す前に見る。** 受け付けたあと
        # でアカウントの登録が変わっても、再送に別の答を返さない。
        if protocol.REQUEST_ID.match(request_id):
            known = self.store.get(request_id)
            if known is not None:
                if known.request_hash != protocol.request_hash(raw):
                    raise Refusal("request_id_conflict",
                                  "同じ request_id で、中身の違う依頼がすでに届いています",
                                  http=409)
                return 200, known.public()
        publication = protocol.check(raw, accounts_get=self.accounts_get,
                                     owner_issuer=self.owner_issuer)
        try:
            protocol.support(publication,
                             has_procedure=lambda p: self.procedure_problem(
                                 p, existing=bool(publication.content.get("existing_draft")),
                                 media=bool(publication.media),
                                 reply=is_reply_post(p, publication.text)
                                 and not publication.media))
        except Refusal as refusal:
            if refusal.status == "manual_required":
                record = self.store.remember_refusal(publication, refusal)
                self.log(f"publisher {publication.request_id}: manual_required（{refusal.code}）")
                return 200, record.public()
            raise
        for item in publication.media:
            protocol.read_media(item)  # A missing or changed image is refused now, not queued.
        record, _fresh = self.store.admit(publication)
        self.log(f"publisher {record.request_id}: 受け付けました（{record.platform}・"
                 f"{record.account_ref}・本文 {record.text_length} 文字・"
                 f"{record.content_fingerprint[:19]}…）")
        self.wake()
        return 202, record.public()

    def status(self, request_id: str) -> dict[str, Any] | None:
        record = self.store.get(request_id)
        if record is not None and not (record.owner_authorization or record.owner_decision_id):
            return record.public()  # Independent Sites lane never needs owner-ledger health.
        ledger = self.store.owner_ledger.get(request_id)
        if ledger:
            import json

            result = json.loads(ledger["public_json"])
            if result["status"] not in protocol.FINAL and (
                    record is None or record.status != result["status"]):
                result.update(status="outcome_unknown", error={
                    "code": "owner_queue_missing", "retryable": False,
                    "message": "受領済み依頼のキューがありません。再送せず照合してください"})
            return result
        return record.public() if record is not None else None

    def _media_capability(self, platform: str) -> dict[str, Any]:
        """画像 1 枚を受け付けるか（D-086）。手順が使えないなら、その理由を返す。"""
        problem = self.procedure_problem(platform, media=True)
        verified = not procedure_problem(self.root, platform, media=True)
        return {"supported": not problem,
                "status": "ready" if verified else "image_canary" if not problem
                          else "manual_required",
                "reason": problem or None, "screen_verified": verified,
                "max_items": 1, "roles": [protocol.MEDIA_ROLES[platform]],
                "mime_types": sorted(protocol.IMAGE_TYPES),
                "max_bytes": protocol.IMAGE_MAX_BYTES,
                "fields": list(protocol.MEDIA_KEYS)}

    def capabilities(self) -> dict[str, Any]:
        platforms: dict[str, Any] = {}
        for platform in protocol.PLATFORMS:
            problem = procedure_problem(self.root, platform)
            ready = not problem
            registered = [{"account_ref": a.ref, "handle": a.handle or None,
                           "status": "registered"} for a in self.accounts_for(platform)]
            if platform == "note" and ready:
                platforms[platform] = {
                    "supported": True,
                    "operations": ["publish_article"],
                    "required": ["destination.account_ref", "content.title", "content.text",
                                 "execution.content_fingerprint",
                                 "execution.package_fingerprint", "execution.approved_at"],
                    "text_format": {"format": "markdown",
                                    "supports": ["# / ## 大見出し", "### 小見出し",
                                                 "- 箇条書き", "1. 番号付き", "> 引用",
                                                 "``` コード", "---", "**太字**", "`コード`",
                                                 "[文字](https://…)"]},
                    "media": self._media_capability("note"),
                    "paid": {"supported": False, "option": "platform_options.note_price",
                             "reason": "有料の設定を画面で確かめるまで受け付けません"},
                    "tags": {"supported": False},
                    "result": {"public_url": "https://note.com/{note ID}/n/{記事の鍵}",
                               "provider_post_id": "記事の鍵"},
                    "accounts": registered,
                    "auth": {"method": "chrome_profile",
                             "note": "R10 は資格情報を持たない。登録した Chrome の"
                                     "プロファイルに人がログインしておく"},
                }
            elif platform == "x" and ready:
                platforms[platform] = {
                    "supported": True,
                    "operations": ["post_text"],
                    "required": ["destination.account_ref", "content.text",
                                 "execution.content_fingerprint",
                                 "execution.package_fingerprint", "execution.approved_at"],
                    "media": self._media_capability("x"),
                    "limits": {"text_weighted_length": protocol.X_LIMIT,
                               "long_post_option": "platform_options.x_long_post"},
                    "accounts": registered,
                    "auth": {"method": "chrome_profile",
                             "note": "R10 は資格情報を持たない。登録した Chrome の"
                                     "プロファイルに人がログインしておく"},
                }
            else:
                platforms[platform] = {
                    "supported": False, "status": "manual_required",
                    "reason": problem or f"{platform} に投稿する手順が R10 にまだありません",
                    "accounts": registered,
                }
        existing_problem = self.procedure_problem("note", existing=True)
        canary = self.existing_note_canary
        platforms["note"]["existing_draft"] = {
            "supported": not existing_problem,
            "status": "owner_canary" if canary and not existing_problem else
                      "ready" if not existing_problem else "manual_required",
            "reason": existing_problem or None,
            "screen_verified": not procedure_problem(self.root, "note", existing=True),
            "mode": "publish_existing_draft",
        }
        if not existing_problem:
            platforms["note"].setdefault("operations", []).append("publish_existing_draft")
        return {"protocol_version": protocol.VERSION, "platforms": platforms,
                "approval_proof": self.owner_issuer.capabilities() if self.owner_issuer else
                                  {"schemes": ["none"]},
                "execution": {"async": True,
                              "runs_when": "R10 の管理画面が開いていて、ほかの実行・依頼・"
                                           "録画が無いとき（画面を占有するので 1 件ずつ）"},
                "states": list(protocol.STATES)}

    # -- 走らせる側 ---------------------------------------------------------

    def next(self) -> Record | None:
        waiting = self.store.waiting()
        for record in waiting:
            owned = bool(record.owner_authorization or record.owner_decision_id)
            # Keep other authority lanes untouched, rather than irreversibly
            # failing their queued requests during an exclusive owner trial.
            if owned != (self.owner_issuer is not None):
                continue
            if owned:
                try:
                    import json

                    row = self.store.owner_ledger.get(record.request_id)
                    if not row or json.loads(row["public_json"])["status"] != "accepted":
                        continue
                    payload = json.loads(record.owner_authorization["approval_proof"]["receipt"]["payload"])
                    if payload["fingerprint"] != self.owner_issuer.review_fingerprint:
                        continue
                except (KeyError, TypeError, ValueError):
                    continue
            return record
        return None

    def begin(self, record: Record) -> Procedure | None:
        """走らせる直前にもう一度確かめる。だめなら記録を閉じて None。"""
        owned = bool(record.owner_authorization or record.owner_decision_id)
        if owned != (self.owner_issuer is not None):
            return None  # Another lane's pending request remains pending.
        if self.owner_issuer is not None:
            self.store.owner_ledger.require_issuer(self.owner_issuer)
        self.store.move(record, "validating")
        if record.owner_authorization or self.owner_issuer is not None:
            try:
                if self.owner_issuer is None:
                    raise Refusal("owner_receipt_invalid", "本人決定の信頼登録がありません")
                protocol.check(record.owner_authorization, accounts_get=self.accounts_get,
                               owner_issuer=self.owner_issuer)
                self.store.owner_ledger.check(record)
                # Queue-file changes cannot replace the authorized input.
                signed = record.owner_authorization
                if (protocol.request_hash(signed) != record.request_hash
                        or signed["request_id"] != record.request_id
                        or signed["content"]["text"] != record.text
                        or signed["content"].get("title", "") != record.title
                        or signed["content"].get("existing_draft", {}) != record.existing_draft
                        or signed["destination"]["account_ref"] != record.account_ref
                        or signed["destination"]["platform"] != record.platform
                        or signed["destination"]["expected_handle"] != record.expected_handle):
                    raise Refusal("owner_receipt_invalid", "待機中の依頼が本人決定と違います")
            except Refusal as refusal:
                self.store.finish(record, "failed", error={
                    "code": refusal.code, "retryable": False, "message": refusal.message})
                return None
        procedure = procedure_for(record.platform, existing=bool(record.existing_draft),
                                  media=bool(record.media),
                                  reply=is_reply_post(record.platform, record.text)
                                  and not record.media)
        account = self.accounts_get(record.account_ref)
        if procedure is None or self.procedure_problem(record.platform,
                                                       existing=bool(record.existing_draft),
                                                       media=bool(record.media),
                                                       reply=is_reply_post(record.platform,
                                                                           record.text)
                                                       and not record.media):
            self.store.finish(record, "manual_required", error={
                "code": "no_procedure", "retryable": False,
                "message": f"{record.platform} に投稿する手順が R10 にありません"})
            return None
        if account is None:
            self.store.finish(record, "failed", error={
                "code": "unknown_account_ref", "retryable": False,
                "message": "account_ref の登録がなくなっていました（投稿していません）"})
            return None
        if record.existing_draft and (not record.expected_handle or
                                     account.handle != record.expected_handle):
            self.store.finish(record, "failed", error={
                "code": "handle_mismatch", "retryable": False,
                "message": "承認時のnote IDと登録が一致しません（投稿していません）"})
            return None
        if record.existing_draft:
            from r10.publisher.existing_note import runtime_resume

            try:
                record.resume_hint = runtime_resume(self.root, record.existing_draft, record.text)
            except Refusal as refusal:
                self.store.finish(record, "failed", error={
                    "code": refusal.code, "retryable": False, "message": refusal.message})
                return None
        if record.media:
            # Check the approved bytes once more and run from R10's own copy, so
            # a file replaced after this point cannot reach the post.
            try:
                record.media_copy = str(self.store.keep_media(record, protocol.read_media(
                    record.media[0])))
            except Refusal as refusal:
                self.store.finish(record, "failed", error={
                    "code": refusal.code, "retryable": False, "message": refusal.message})
                return None
        record.verified_handle = ""
        self.store.move(record, "publishing")
        return procedure

    def end(self, record: Record, result, procedure: Procedure) -> Record:
        status, error = outcome(result, procedure, self.root)
        handle, url, key = "", None, None
        if status == "succeeded":
            account = self.accounts_get(record.account_ref)
            handle = getattr(account, "handle", "") or ""
        if status == "succeeded" and procedure.url_output:
            # 公開した場所は、手順が記事のページで確かめた URL。登録した ID の下の
            # 記事の形でなければ、成功とは言わない（D-083）。
            from r10.article import article_key, article_url

            seen = str((getattr(result, "outputs", None) or {}).get(procedure.url_output)
                       or "")
            url = article_url(seen, procedure.url_prefix.format(handle=handle)) or None
            if handle and url and (not record.existing_draft or
                                   article_key(url) == record.existing_draft["note_key"]):
                key = article_key(url)
            else:
                status, handle, url = "outcome_unknown", "", None
                error = {"code": "published_url_unverified", "retryable": False,
                         "message": "公開の操作のあとで、登録したアカウントの記事の URL を"
                                    "確かめられませんでした。公開されたかどうか、画面で"
                                    "確かめてください（自動でやり直しません）"}
        reference = record.existing_draft
        done = self.store.finish(record, status, error=error, verified_handle=handle,
                                 provider_post_id=key, public_url=url)
        self.log(f"publisher {record.request_id}: {status}"
                 + (f"（{error['code']}）" if error else ""))
        if status == "succeeded" and reference and key:
            # The draft is now an article: never resume or publish it again.
            # A bookkeeping failure here does not undo a verified publication.
            from r10.publisher.existing_note import mark_published

            try:
                marked = mark_published(self.root, reference)
            except OSError as exc:
                self.log(f"publisher {record.request_id}: 再開情報を公開済みにできませんでした（{exc}）")
            else:
                if not marked:
                    self.log(f"publisher {record.request_id}: 再開情報に {reference['note_key']} が"
                             "見つからず、公開済みと書けませんでした")
        return done
