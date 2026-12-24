"""Cleans model replies and converts their light Markdown to Telegram HTML."""
import html
import re
import unicodedata
from typing import List

_TICKS = re.compile(r"[✅☑✔]\ufe0f?[ \t]*")
# Stock closing lines the smaller models add whatever the prompt says
_CLOSER = re.compile(
    r"(?:^|(?<=[.!?])\s+|\n+)(?:(?:just |please )?(?:let me know (?:if|when|once)|feel free to)|(?:is there )?anything else)\b[^.!?\n]*[.!?]?\s*$", re.I)
_CODE = re.compile(r"```(?:\w+\n)?(.*?)```|`([^`\n]+)`", re.S)
_BOLD = re.compile(r"\*\*(\S(?:[^\n]*?\S)?)\*\*|(?<![\w*])\*(\S(?:[^*\n]*?\S)?)\*(?![\w*])")
_ITALIC = re.compile(r"(?<![\w/._])_([^\s_](?:[^_\n]*[^\s_])?)_(?![\w/_])")


# Stand in for the characters of a title that must not act as Markdown, until the message is sent
_LITERAL, _PLAIN = str.maketrans("*_`", "\ue000\ue001\ue002"), str.maketrans("\ue000\ue001\ue002", "*_`")


def literal(text: str) -> str:
    """Text shown exactly as written, except that `code` still becomes code."""
    return _outside_code(text, lambda t: t.translate(_LITERAL))


def plain(text: str) -> str:
    """The message with the characters literal() replaced put back."""
    return text.translate(_PLAIN)


def words(text: str) -> List[str]:
    """Lowercase words for comparing text. Keeps vowel signs, which \\w drops: without them माँ and मामा look the same."""
    text = unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold()).replace("\u200c", "").replace("\u200d", "")
    found = "".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else " " for c in text).split()
    return [w for w in found if any(c.isalnum() for c in w)]


def clean_reply(text: str) -> str:
    """Drops tick emojis, odd spaces, long dashes and stock closers, and collapses a reply the model emitted twice in a row."""
    text = re.sub(r"[\u202f\u00a0]", " ", text or "")
    text = _TICKS.sub("", text).strip()
    text = _outside_code(text, lambda t: re.sub(r"(?<=\S)[ \t]*—[ \t]*(?=\S)", ", ", t))
    # Two copies back to back: "ABAB", with optional whitespace between them
    for mid in range(len(text) // 2 - 2, len(text) // 2 + 3):
        first, second = text[:max(mid, 0)].strip(), text[max(mid, 0):].strip()
        if len(first) >= 12 and first == second:
            text = first
            break
    return _CLOSER.sub("", text).strip() or text


def _outside_code(text: str, change) -> str:
    out, pos = [], 0
    for m in _CODE.finditer(text):
        out += [change(text[pos:m.start()]), m.group(0)]
        pos = m.end()
    return "".join(out + [change(text[pos:])])


def _inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = _BOLD.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", text)
    return _ITALIC.sub(r"<i>\1</i>", text)


def to_html(text: str) -> str:
    """Bold, italic and code only. Leaves snake_case and other identifiers untouched."""
    out, pos = [], 0
    for m in _CODE.finditer(text):
        out.append(_inline(text[pos:m.start()]))
        if m.group(1) is not None:
            out.append(f"<pre>{html.escape(m.group(1).strip(), quote=False)}</pre>")
        else:
            out.append(f"<code>{html.escape(m.group(2), quote=False)}</code>")
        pos = m.end()
    out.append(_inline(text[pos:]))
    return plain("".join(out))


def split_text(text: str, limit: int = 4000):
    """Splits at line breaks where possible so each part fits in one Telegram message."""
    parts = []
    while len(text) > limit:
        cut = text.rfind("\n", 1, limit)
        cut = cut if cut > 0 else limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return parts + [text]
