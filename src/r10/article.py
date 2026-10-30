"""記事の本文 — Markdown を、note の編集画面に貼る形と、照合する形にする（D-083）。

note の本文欄は書式付きの欄で、文字だけを貼ると見出しも箇条書きも消える。
そこで本文を **HTML としてクリップボードに入れて貼る**（Chrome の書式付きの
欄は、HTML を貼ると見出し・箇条書き・リンクを書式のまま受け取る）。

貼ったあとは X と同じく、欄の中身を全部コピーして**1 文字も違わないか**を
確かめる。ただしコピーで戻ってくるのは書式の落ちた文字で、空行の数や箇条書きの
印（・ や 1.）は Chrome の書き出し方しだいで変わる。そこで照合は
:func:`visible` にそろえた形どうしで比べる。そろえるのは

* 行ごとの前後の空白・空行・連続する空白
* 行頭の箇条書きの印（``-`` ``*`` ``+`` ``•`` ``・`` ``1.`` ``1)``）

だけで、**字そのものは 1 文字も寄せない**（全角・半角も、句読点も）。

扱う書き方（Publisher が書く Markdown の小さな部分集合）:

    # / ##   大見出し          ### 以下  小見出し
    - * +    箇条書き          1. 1)     番号付き
    > 引用   ``` コード ```    ---       区切り線
    **太字**  `コード`         [文字](https://…)  リンク

空でない行は 1 行ずつ段落になる（note の編集画面で Enter を押したのと同じ）。
画像（``![…](…)``）は**扱わない**——貼っても上がらず、文字のまま載ってしまう。
:func:`problems` が断る理由を返す。
"""

from __future__ import annotations

import html
import re

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBER = re.compile(r"^\s*\d{1,3}[.)]\s+(.*)$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_FENCE = re.compile(r"^\s*```")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_INLINE = re.compile(
    r"\[(?P<label>[^\]\n]+)\]\((?P<href>https?://[^)\s]+)\)"
    r"|\*\*(?P<bold>[^*\n]+)\*\*"
    r"|`(?P<code>[^`\n]+)`")
# 照合でそろえる、行頭の箇条書きの印。
_MARK = re.compile(r"^(?:[-*+•・●◦▪]|\d{1,3}[.)])\s+")
_SPACES = re.compile(r"[ \t 　]+")


def problems(markdown: str) -> list[str]:
    """この本文を note に貼れない理由（無ければ空）。"""
    out = []
    if _IMAGE.search(markdown or ""):
        out.append("本文に画像（![…](…)）があります。画像の手順を確かめるまで扱いません")
    return out


def _inline(text: str) -> tuple[str, str]:
    """1 行の中の書式。(HTML, 画面に出る文字)。"""
    pieces_html: list[str] = []
    pieces_text: list[str] = []
    at = 0
    for found in _INLINE.finditer(text):
        plain = text[at:found.start()]
        pieces_html.append(html.escape(plain, quote=False))
        pieces_text.append(plain)
        if found.group("label") is not None:
            label, href = found.group("label"), found.group("href")
            pieces_html.append(f'<a href="{html.escape(href)}">'
                               f"{html.escape(label, quote=False)}</a>")
            pieces_text.append(label)
        elif found.group("bold") is not None:
            bold = found.group("bold")
            pieces_html.append(f"<strong>{html.escape(bold, quote=False)}</strong>")
            pieces_text.append(bold)
        else:
            code = found.group("code")
            pieces_html.append(f"<code>{html.escape(code, quote=False)}</code>")
            pieces_text.append(code)
        at = found.end()
    pieces_html.append(html.escape(text[at:], quote=False))
    pieces_text.append(text[at:])
    return "".join(pieces_html), "".join(pieces_text)


def render(markdown: str) -> tuple[str, str]:
    """本文を (貼る HTML, 画面に出る文字) にする。文字は 1 行 1 つの塊。"""
    out_html: list[str] = []
    out_text: list[str] = []
    listing = ""  # いま開いている箇条書き（ul / ol）
    quoting = False
    code: list[str] | None = None

    def close() -> None:
        nonlocal listing, quoting
        if listing:
            out_html.append(f"</{listing}>")
            listing = ""
        if quoting:
            out_html.append("</blockquote>")
            quoting = False

    for raw in str(markdown or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if code is not None:
            if _FENCE.match(raw):
                out_html.append("<pre><code>" + html.escape("\n".join(code), quote=False)
                                + "</code></pre>")
                out_text.extend(code)
                code = None
            else:
                code.append(raw)
            continue
        if _FENCE.match(raw):
            close()
            code = []
            continue
        if not raw.strip():
            close()
            continue
        if _RULE.match(raw):
            close()
            out_html.append("<hr>")
            continue
        heading = _HEADING.match(raw)
        if heading:
            close()
            tag = "h2" if len(heading.group(1)) <= 2 else "h3"
            body, text = _inline(heading.group(2))
            out_html.append(f"<{tag}>{body}</{tag}>")
            out_text.append(text)
            continue
        item = _BULLET.match(raw)
        kind = "ul"
        if item is None:
            item, kind = _NUMBER.match(raw), "ol"
        if item is not None:
            if listing != kind:
                close()
                out_html.append(f"<{kind}>")
                listing = kind
            body, text = _inline(item.group(1))
            out_html.append(f"<li>{body}</li>")
            out_text.append(text)
            continue
        quote = _QUOTE.match(raw)
        if quote is not None:
            if not quoting:
                close()
                out_html.append("<blockquote>")
                quoting = True
            body, text = _inline(quote.group(1))
            out_html.append(f"<p>{body}</p>")
            out_text.append(text)
            continue
        close()
        body, text = _inline(raw.strip())
        out_html.append(f"<p>{body}</p>")
        out_text.append(text)
    if code is not None:  # 閉じていないコードも、書いたとおりに出す
        out_html.append("<pre><code>" + html.escape("\n".join(code), quote=False)
                        + "</code></pre>")
        out_text.extend(code)
    close()
    return "".join(out_html), "\n".join(out_text)


def visible(text: str) -> str:
    """照合のためにそろえた形。空行・前後の空白・行頭の箇条書きの印だけを落とす。"""
    lines = []
    for line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = _SPACES.sub(" ", line).strip()
        line = _MARK.sub("", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def expected(markdown: str) -> str:
    """貼った本文が欄に入ったとき、コピーして :func:`visible` にそろえた形。"""
    return visible(render(markdown)[1])


def cf_html(fragment: str) -> bytes:
    """Windows のクリップボードの「HTML Format」（CF_HTML）の中身。

    先頭に、HTML 全体と貼る部分（fragment）がどこからどこまでかを**バイトの
    位置**で書く決まり。位置は 10 桁で書くので、書き込んだあとも長さが変わらない。
    """
    head = ("Version:0.9\r\nStartHTML:{0:010d}\r\nEndHTML:{1:010d}\r\n"
            "StartFragment:{2:010d}\r\nEndFragment:{3:010d}\r\n")
    before = "<html><body>\r\n<!--StartFragment-->"
    after = "<!--EndFragment-->\r\n</body></html>"
    size = len(head.format(0, 0, 0, 0).encode("utf-8"))
    body = fragment.encode("utf-8")
    start_html = size
    start_fragment = start_html + len(before.encode("utf-8"))
    end_fragment = start_fragment + len(body)
    end_html = end_fragment + len(after.encode("utf-8"))
    return (head.format(start_html, end_html, start_fragment, end_fragment).encode("utf-8")
            + before.encode("utf-8") + body + after.encode("utf-8"))


def article_url(seen: str, prefix: str) -> str:
    """アドレス欄の文字が、``prefix`` の下の**公開された記事**の URL なら、その URL。

    ``prefix`` は ``https://note.com/{note ID}/n/``。そのあとに記事の鍵（英数字）が
    1 つだけ続くものだけを通す。問い合わせ（``?``）の付いたもの——下書きの
    プレビューなど——は通さない。違えば空。
    """
    url = str(seen or "").strip()
    prefix = str(prefix or "").strip()
    if not prefix.startswith("https://") or not url:
        return ""
    url = url.split("#", 1)[0].rstrip("/")
    if "?" in url:
        return ""
    if not url.lower().startswith(prefix.lower()):
        return ""
    key = url[len(prefix):]
    if not re.fullmatch(r"[A-Za-z0-9]{4,64}", key):
        return ""
    return prefix + key


def published_key(seen: str) -> str:
    """アドレス欄が公開設定の画面（``editor.note.com/notes/{鍵}/publish/``）なら、記事の鍵。

    note は「投稿する」を押しても記事のページに移らない。公開設定の画面のまま
    公開の知らせの窓を出す（言葉は日によって違う。実機、2026-10-17・18）。そこで記事の鍵を
    このアドレスから取る。押す前も同じアドレスなので、これだけでは公開した
    証拠にならない——記事のページを開いて題名を確かめるまでが一組。違えば空。
    """
    url = str(seen or "").strip().split("#", 1)[0]
    found = re.fullmatch(r"https://editor\.note\.com/notes/([A-Za-z0-9]{4,64})/publish/?", url)
    return found.group(1) if found else ""


def article_key(url: str) -> str:
    """記事の URL の最後のかたまり（note の記事の鍵）。"""
    return str(url or "").rstrip("/").rsplit("/", 1)[-1]
