"""依頼の形と決まり（Publisher → R10 投稿実行プロトコル、版 1）。

ここは**画面も通信も持たない**。受け取った JSON を確かめ、指紋を計算し、
「受け付ける／断る／人に回す」を決めるだけ。だから全部テストで試せる。

守ること（依頼元の契約、docs/PUBLISHER.md）:

* 1 依頼 = 1 サービス・1 アカウント・1 投稿
* 中身は改変しない（正規化・要約・翻訳・ハッシュタグ追加もしない）
* アカウントは account_ref の完全一致。ハンドル等から推し量らない
* 送る中身の指紋（content_fingerprint）が、受け取った中身から計算した
  ものと一致しなければ、承認された中身ではないので投稿しない
* 同じ request_id で中身が違えば断る。同じなら同じ答を返す
* 送っていない・結果が分からないものを「成功」と言わない
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

VERSION = "1"
PLATFORMS = ("x", "tiktok", "youtube", "note")
STATES = ("accepted", "validating", "publishing", "succeeded", "failed",
          "manual_required", "outcome_unknown")
FINAL = ("succeeded", "failed", "manual_required", "outcome_unknown")
REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
# 1 依頼の大きさの上限。本文とメタ情報だけで、メディアは別に送る前提。
MAX_BYTES = 256 * 1024
# X の文字数（twitter-text の重み）。範囲内の字は 1、それ以外（日本語など）は 2、
# URL は 23。上限 280。長文を投稿できるアカウントは platform_options で外す。
X_LIMIT = 280
X_LIGHT = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))
URL = re.compile(r"https?://\S+")
# 画像は 1 依頼に 1 枚だけ（D-086）。X は投稿に付ける 1 枚、note は見出し画像。
# 中身は依頼に入れず、同じ PC のファイルを path と sha256 で指す。
MEDIA_KEYS = ("asset_id", "filename", "mime_type", "size_bytes", "sha256",
              "rights_confirmed", "role", "path")
MEDIA_ROLES = {"x": "attachment", "note": "header"}
IMAGE_TYPES = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}
# X の画像の上限は 5MB。note も同じ上限で受ける（大きい見出し画像は要らない）。
IMAGE_MAX_BYTES = 5 * 1024 * 1024
SHA256 = re.compile(r"^[0-9a-f]{64}$")
WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")


class Refusal(Exception):
    """断る理由。``code`` は安定した識別子で、秘密を含まない。"""

    def __init__(self, code: str, message: str, *, http: int = 422,
                 retryable: bool = False, status: str = "failed"):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http = http
        self.retryable = retryable
        self.status = status


@dataclass
class Publication:
    """確かめ終えた 1 件の依頼。"""

    request_id: str
    platform: str
    account_ref: str
    expected_handle: str
    approved_at: str
    scheduled_for: str | None
    package_fingerprint: str
    content_fingerprint: str
    content: dict[str, Any]
    media: list[dict[str, Any]] = field(default_factory=list)
    request_hash: str = ""
    owner_authorization: dict[str, Any] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return str(self.content.get("text") or "")

    @property
    def title(self) -> str:
        return str(self.content.get("title") or "")


# ---------------------------------------------------------------------------
# 指紋
# ---------------------------------------------------------------------------


def canonical(value: Any) -> bytes:
    """指紋を取る前の決まった形。キーを並べ、空白を入れない UTF-8 の JSON。

    Publisher と R10 が**同じ形**から計算しないと一致しない。形は
    docs/PUBLISHER.md に書いてあり、``r10 publisher fingerprint`` で確かめられる。
    """
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def content_fingerprint(content: dict[str, Any], media: list[dict[str, Any]]) -> str:
    """送る中身とメディアの指紋: ``sha256:`` ＋ {"content", "media"} の正規形の SHA-256。"""
    digest = hashlib.sha256(canonical({"content": content, "media": media})).hexdigest()
    return f"sha256:{digest}"


def request_hash(raw: dict[str, Any]) -> str:
    """依頼全体の指紋。同じ request_id の再送が**同じ依頼か**を見分ける。"""
    return "sha256:" + hashlib.sha256(canonical(raw)).hexdigest()


def _same_fingerprint(given: str, computed: str) -> bool:
    given = given.strip().lower()
    return given in (computed, computed.removeprefix("sha256:"))


# ---------------------------------------------------------------------------
# 確かめる
# ---------------------------------------------------------------------------


def parse(body: bytes) -> dict[str, Any]:
    if len(body) > MAX_BYTES:
        raise Refusal("request_too_large", f"依頼が大きすぎます（{MAX_BYTES} バイトまで）",
                      http=413)
    try:
        raw = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise Refusal("invalid_json", "JSON として読めません", http=400) from None
    if not isinstance(raw, dict):
        raise Refusal("invalid_json", "依頼は JSON のオブジェクトです", http=400)
    return raw


def check(raw: dict[str, Any], *, accounts_get, now: datetime | None = None,
          owner_issuer=None) -> Publication:
    """依頼を確かめる。断るときは :class:`Refusal`（投稿は何もしていない）。

    ``accounts_get`` は ref → 登録したアカウント（無ければ None）。
    """
    now = now or datetime.now(timezone.utc)
    if str(raw.get("protocol_version")) != VERSION:
        raise Refusal("unsupported_protocol_version",
                      f"protocol_version は \"{VERSION}\" だけに対応しています", http=400)
    request_id = str(raw.get("request_id") or "")
    if not REQUEST_ID.match(request_id):
        raise Refusal("invalid_request_id",
                      "request_id は英数字と . _ : - の 1〜128 文字です", http=400)

    destination = _object(raw, "destination")
    execution = _object(raw, "execution")
    content = _object(raw, "content")
    media = raw.get("media") or []
    if not isinstance(media, list) or not all(isinstance(m, dict) for m in media):
        raise Refusal("invalid_media", "media はオブジェクトの配列です", http=400)
    check_media(media)

    platform = str(destination.get("platform") or "")
    if platform not in PLATFORMS:
        raise Refusal("unsupported_platform",
                      f"platform は {' / '.join(PLATFORMS)} のどれかです", http=400)
    account_ref = str(destination.get("account_ref") or "")
    if not account_ref:
        raise Refusal("missing_account_ref", "destination.account_ref がありません",
                      http=400)

    existing = content.get("existing_draft")
    mode = execution.get("mode")
    if mode not in ("execute_now", "publish_existing_draft"):
        raise Refusal("unsupported_mode", "execution.mode が対応外です",
                      http=400)
    if (mode == "publish_existing_draft") != ("existing_draft" in content):
        raise Refusal("invalid_existing_draft", "既存下書きの指定と実行モードが一致しません")
    if "existing_draft" in content:
        if platform != "note":
            raise Refusal("invalid_existing_draft", "既存下書きの公開はnoteだけです")
        from r10.publisher.existing_note import check as check_existing

        check_existing(existing)
    approved_at = _moment(execution, "approved_at", required=True)
    if approved_at > now:
        raise Refusal("approval_in_future", "approved_at が未来です（承認を確かめられません）")
    scheduled = _moment(execution, "scheduled_for", required=False)
    package = str(execution.get("package_fingerprint") or "")
    given = str(execution.get("content_fingerprint") or "")
    if not package or not given:
        raise Refusal("missing_fingerprint",
                      "package_fingerprint と content_fingerprint が要ります", http=400)
    proof = raw.get("approval_proof")
    if owner_issuer is not None:
        owner_issuer.verify(raw, now)
    elif proof not in (None, {}) and (not isinstance(proof, dict)
                                      or str(proof.get("scheme") or "none") != "none"):
        # 署名方式は合意していない（利用者の判断: 同じ PC なので署名なし）。
        # 確かめられない証明を「確かめた」ことにはしない。
        raise Refusal("approval_unverifiable",
                      "approval_proof の scheme を確かめられません（合意しているのは none だけ）")

    computed = content_fingerprint(content, media)
    if not _same_fingerprint(given, computed):
        raise Refusal("content_fingerprint_mismatch",
                      "受け取った中身の指紋が、承認された中身の指紋と一致しません")

    account = accounts_get(account_ref)
    if account is None:
        raise Refusal("unknown_account_ref",
                      "account_ref が R10 に登録されていません（完全一致で照合します）")
    if getattr(account, "platform", "") != platform:
        raise Refusal("account_platform_mismatch",
                      "account_ref は別のサービスのアカウントとして登録されています")
    expected = str(destination.get("expected_handle") or "").lstrip("@")
    handle = str(getattr(account, "handle", "") or "")
    if existing and not expected:
        raise Refusal("invalid_existing_draft", "既存下書きには照合するnote IDが要ります")
    if expected and expected.lower() != handle.lower():
        raise Refusal("handle_mismatch",
                      "expected_handle が、登録した接続先の @ID と一致しません")

    return Publication(request_id, platform, account_ref, handle, str(execution["approved_at"]),
                       str(execution.get("scheduled_for")) if scheduled else None,
                       package, computed, content, media, request_hash(raw),
                       raw if owner_issuer is not None else {})


def support(publication: Publication, *, has_procedure) -> None:
    """R10 が**いま**実行できるか。できなければ断るか、人に回す。

    ``has_procedure`` は platform → そのサービスの手順（プログラム）を使えるなら
    空、使えないならその理由（True / False でもよい）。
    """
    def unready(platform: str) -> str:
        answer = has_procedure(platform)
        if answer is True or answer == "":
            return ""
        return answer if isinstance(answer, str) else \
            f"{platform} に投稿する手順が R10 にありません"

    if publication.platform == "note":
        _note(publication)
        problem = unready("note")
        if problem:
            raise Refusal("no_procedure", problem, status="manual_required", http=200)
        return
    if publication.platform == "x":
        if publication.media and publication.media[0]["role"] != MEDIA_ROLES["x"]:
            # 本文だけを勝手に投稿しない（依頼元の契約）。
            raise Refusal("media_unsupported",
                          "X に付けられるのは投稿の画像 1 枚（role: attachment）だけです"
                          "（本文だけの投稿はしません）")
        text = publication.text
        if not text.strip():
            raise Refusal("missing_text", "content.text がありません", http=400)
        options = publication.content.get("platform_options") or {}
        if weighted_length(text) > X_LIMIT and not options.get("x_long_post"):
            raise Refusal("text_too_long",
                          f"X の文字数（重み付き {weighted_length(text)}）が {X_LIMIT} を超えます")
        for unsupported in ("title", "description"):
            if publication.content.get(unsupported):
                raise Refusal("unsupported_field",
                              f"X では content.{unsupported} を使いません（送らないでください）")
        problem = unready("x")
        if problem:
            raise Refusal("no_procedure", problem if publication.media else
                          "X に投稿する手順が R10 にありません",
                          status="manual_required", http=200)
        return
    raise Refusal("no_procedure",
                  f"{publication.platform} に投稿する手順は、R10 にまだありません",
                  status="manual_required", http=200)


# note の記事で受け付けるもの。ほかは**黙って落とさず断る**（承認された中身の
# 一部だけを公開しない）。
NOTE_OPTIONS = ("note_price",)


def _note(publication: Publication) -> None:
    """note の記事として出せるか（D-083）。断るときは何も公開していない。"""
    from r10 import article
    from r10.engine import posted_head

    content = publication.content
    if not publication.title.strip():
        raise Refusal("missing_title", "note の記事には content.title が要ります", http=400)
    if not publication.text.strip():
        raise Refusal("missing_text", "content.text（本文の Markdown）がありません", http=400)
    if not posted_head(publication.title):
        # 公開のあと、記事のページで題名を見て確かめる。読める字が無いと確かめられない。
        raise Refusal("title_unverifiable",
                      "題名に、画面の文字で確かめられる部分がありません（絵文字や URL だけ）")
    if publication.media and (publication.media[0]["role"] != MEDIA_ROLES["note"]
                              or content.get("existing_draft")):
        raise Refusal("media_unsupported",
                      "note で扱う画像は、新しい記事の見出し画像 1 枚（role: header）だけです"
                      "（保存済みの下書きの公開では画像を変えません。本文だけを公開することも"
                      "しません）")
    refused = article.problems(publication.text)
    if refused:
        raise Refusal("media_unsupported", refused[0])
    options = content.get("platform_options") or {}
    if not isinstance(options, dict):
        raise Refusal("invalid_platform_options", "platform_options はオブジェクトです",
                      http=400)
    price = options.get("note_price") or 0
    if not isinstance(price, int) or isinstance(price, bool) or price < 0:
        raise Refusal("invalid_note_price", "platform_options.note_price は 0 以上の整数（円）です",
                      http=400)
    if price > 0:
        raise Refusal("paid_unsupported",
                      "有料の記事はまだ扱いません（有料の設定を画面で確かめるまで。"
                      "無料で公開することもしません）")
    others = sorted(k for k in options if k.startswith("note_") and k not in NOTE_OPTIONS)
    if others:
        raise Refusal("unsupported_field",
                      f"note では platform_options.{others[0]} を扱いません")
    if content.get("tags"):
        raise Refusal("unsupported_field",
                      "note のハッシュタグはまだ扱いません（content.tags は空にしてください）")
    if content.get("description"):
        raise Refusal("unsupported_field", "note では content.description を使いません")
    if content.get("format") not in (None, "", "markdown"):
        raise Refusal("unsupported_field", "note の本文は Markdown（format: markdown）だけです")


def check_media(media: list[dict[str, Any]]) -> None:
    """画像の指し方を確かめる（D-086）。ファイルの中身は走らせる側が確かめる。

    1 依頼に 1 枚。形が違えば、黙って外さず断る（画像を落として本文だけを
    出さない）。
    """
    if not media:
        return
    if len(media) > 1:
        raise Refusal("media_unsupported", "画像は 1 依頼に 1 枚だけです")
    item = media[0]
    if set(item) != set(MEDIA_KEYS):
        raise Refusal("invalid_media", "media の項目は " + "・".join(MEDIA_KEYS) + " です",
                      http=400)
    if item["mime_type"] not in IMAGE_TYPES:
        raise Refusal("media_unsupported", "画像は PNG か JPEG だけです")
    if item["role"] not in MEDIA_ROLES.values():
        raise Refusal("media_unsupported", "media.role は attachment（X）か header（note）です")
    if item["rights_confirmed"] is not True:
        raise Refusal("media_rights_unconfirmed", "画像を使ってよいことが確かめられていません")
    size = item["size_bytes"]
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise Refusal("invalid_media", "media.size_bytes は正の整数です", http=400)
    if size > IMAGE_MAX_BYTES:
        raise Refusal("media_too_large", f"画像は {IMAGE_MAX_BYTES} バイトまでです")
    if not isinstance(item["sha256"], str) or not SHA256.match(item["sha256"]):
        raise Refusal("invalid_media", "media.sha256 は 64 桁の小文字の 16 進です", http=400)
    path = item["path"]
    if not isinstance(path, str) or not WINDOWS_ABSOLUTE.match(path):
        raise Refusal("invalid_media", "media.path は同じ PC のファイルの絶対パスです", http=400)


def read_media(item: dict[str, Any]) -> bytes:
    """指された画像を読み、承認された大きさ・sha256・形と同じか確かめる。

    走らせる前（受け付けたときと、走らせる直前）に呼ぶ。違えば断る——承認の
    あとで差し替わった画像を出さない。
    """
    import hashlib
    from pathlib import Path

    try:
        data = Path(item["path"]).read_bytes()
    except OSError:
        raise Refusal("media_missing", "画像のファイルが読めません（投稿していません）") from None
    if (len(data) != item["size_bytes"]
            or hashlib.sha256(data).hexdigest() != item["sha256"]
            or not data.startswith(IMAGE_TYPES[item["mime_type"]])):
        raise Refusal("media_changed",
                      "画像のファイルが、承認された画像と違います（投稿していません）")
    return data


def weighted_length(text: str) -> int:
    """X の数え方（twitter-text 版 3 の近似）。URL は 23、重い字は 2。"""
    count = 0
    rest = URL.sub(lambda m: "\x00", text)
    count += 23 * rest.count("\x00")
    for char in rest.replace("\x00", ""):
        code = ord(char)
        count += 1 if any(lo <= code <= hi for lo, hi in X_LIGHT) else 2
    return count


def _object(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    if not isinstance(value, dict):
        raise Refusal(f"missing_{key}", f"{key} がありません", http=400)
    return value


def _moment(block: dict[str, Any], key: str, *, required: bool) -> datetime:
    value = block.get(key)
    if value in (None, ""):
        if required:
            raise Refusal(f"missing_{key}", f"execution.{key} がありません", http=400)
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise Refusal(f"invalid_{key}", f"execution.{key} が RFC3339 ではありません",
                      http=400) from None
    if moment.tzinfo is None:
        raise Refusal(f"invalid_{key}", f"execution.{key} に時差（Z や +09:00）が要ります",
                      http=400)
    return moment
