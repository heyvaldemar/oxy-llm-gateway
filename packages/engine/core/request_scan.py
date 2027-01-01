"""
Every string of a request body, as the search for secrets has to read it.

A provider receives the whole body: an adapter passes messages on as they came, and OpenAI gets
every other field too. So everything is read, values, keys and numbers, not a list of the fields
known today. A secret can also be in what is sent and in no one string of it, so these are read
as well:

- a string with backslashes, as its escapes read;
- a tool call's arguments, as their JSON reads (core/redaction.as_searched);
- the text of a message's parts joined with nothing between them, as the Gemini adapter joins it
  and a model reads it.

One thing is left out: the bytes of a picture, a sound or a file, in base64, that begin as such
a file does, in the field whose shape says that is what it holds (docs/security/dlp-checks.md).
Nothing is searched inside them: only their first bytes are decoded, to tell a file from text.

No recursion: a body nested past Python's limit is read to its end. Time grows with the body's
size.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from core.redaction import as_searched, unescaped

# A real file is longer than this. What is shorter is read wherever it is: a key or a card number
# is made of the same characters as base64.
MIN_FILE_CHARS = 64
_DATA_URL = re.compile(
    r"data:([a-z]{1,20})/[\w.+-]{1,100}(?:;[\w.+-]{1,100}=[\w.+-]{1,100}){0,5};base64,", re.IGNORECASE)

# How the files a model is given begin.
_SIGNATURES = (
    b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"BM", b"II*\x00", b"MM\x00*",  # pictures
    b"ID3", b"OggS", b"fLaC", b"\x1aE\xdf\xa3",  # sounds and video
    b"%PDF", b"PK\x03\x04", b"\xd0\xcf\x11\xe0",  # documents
)


def _begins_a_file(head: bytes) -> bool:
    if head.startswith(_SIGNATURES):
        return True
    if head[4:8] == b"ftyp":  # MP4, M4A, HEIC, AVIF
        return True
    if head[:4] == b"RIFF" and head[8:12] in (b"WAVE", b"WEBP"):
        return True
    # MPEG audio with no tag before its first frame, and AAC.
    return len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0


def _is_base64(text: str) -> bool:
    """Base64 in lines of any length, with at most two "=" at its end. No pattern: each step
    here reads the string once."""
    written = text.replace("\r", "").replace("\n", "")
    data = written.rstrip("=")
    return len(written) - len(data) <= 2 and data.isascii() and data.replace("+", "A").replace("/", "A").isalnum()


def _is_file(text: str) -> bool:
    if len(text) < MIN_FILE_CHARS or not _is_base64(text):
        return False
    head = "".join(text[:128].split())[:32]
    return _begins_a_file(base64.b64decode(head[:len(head) // 4 * 4]))


def _without_file(value: str, url_types, bare: bool) -> str:
    """What is left to read of a field that may hold a file: nothing of base64 written bare
    (where `bare`), the head alone of a data: URL whose type is one of `url_types` (any type
    when None), and otherwise all of it."""
    if bare and _is_file(value):
        return ""
    head = _DATA_URL.match(value)
    if head and (url_types is None or head[1].lower() in url_types) and _is_file(value[head.end():]):
        return head[0]
    return value


def _file_field(part: dict):
    """(holder, key, data: URL types, bare base64) of the field a content part holds a file in."""
    kind = part.get("type")
    if kind == "image_url":
        return part.get("image_url"), "url", ("image",), False
    if kind == "input_audio":
        return part.get("input_audio"), "data", (), True
    if kind == "file":
        return part.get("file"), "file_data", None, True
    source = part.get("source")
    if kind in ("image", "document") and isinstance(source, dict) and source.get("type") == "base64":
        return source, "data", (), True
    return None


def _part_lists(messages: list):
    """Each list of content parts in the messages: a message's content, a tool result's inside
    it, and a document's that is made of parts."""
    waiting = [message.get("content") for message in messages if isinstance(message, dict)]
    while waiting:
        parts = waiting.pop()
        if not isinstance(parts, list):
            continue
        yield parts
        for part in parts:
            if isinstance(part, dict):
                waiting.append(part.get("content"))
                if isinstance(part.get("source"), dict):
                    waiting.append(part["source"].get("content"))


def _joined_text(parts: list) -> str:
    """The text of a list of parts with nothing between, or "" when there is one piece or none."""
    pieces = []
    for part in parts:
        if isinstance(part, str):
            pieces.append(part)
        elif isinstance(part, dict):
            # A part without a type is text to the Gemini adapter.
            if part.get("type", "text") == "text" and isinstance(part.get("text"), str):
                pieces.append(part["text"])
        elif isinstance(part, (int, float)) and not isinstance(part, bool):
            pieces.append(json.dumps(part))
    return "".join(pieces) if len(pieces) > 1 else ""


def _as_read(text: str) -> list:
    if "\\" in text:
        plain = unescaped(text)
        if plain != text:
            return [text, plain]
    return [text]


def body_texts(body: Any) -> list:
    """The strings in which to look for secrets in a request body, or in a part of one."""
    texts: list = []
    files: dict = {}  # (id of the holder, key or index) -> how a file may be written there
    messages = body.get("messages") if isinstance(body, dict) else None
    if isinstance(messages, list):
        for message in messages:
            images = message.get("images") if isinstance(message, dict) else None
            if isinstance(images, list):  # Ollama's own format
                files.update({(id(images), index): ((), True) for index in range(len(images))})
        for parts in _part_lists(messages):
            for part in parts:
                field = _file_field(part) if isinstance(part, dict) else None
                if field and isinstance(field[0], dict):
                    files[id(field[0]), field[1]] = field[2:]
            joined = _joined_text(parts)
            if joined:
                texts.extend(_as_read(joined))

    stack = [(body, "")]
    while stack:
        node, key = stack.pop()
        if isinstance(node, (dict, list)):
            named = isinstance(node, dict)
            for name, value in node.items() if named else enumerate(node):
                if named:
                    texts.extend(_as_read(str(name)))
                how = files.get((id(node), name))
                if how is not None and isinstance(value, str):
                    value = _without_file(value, *how)
                stack.append((value, name if named else key))
        elif isinstance(node, str):
            texts.extend([as_searched(node)] if key == "arguments" else _as_read(node))
        elif node is not None and not isinstance(node, bool):
            texts.append(json.dumps(node))
    return texts
