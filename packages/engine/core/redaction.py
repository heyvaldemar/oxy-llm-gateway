"""
Secrets out of what goes back to a caller: a tool's answer, the arguments of a model's
tool call.

Each value of a JSON document is cleaned on its own, so the document stays JSON. A value
that holds a private key goes as a whole. When a document cannot be cleaned that way, or
cannot be sent back, none of it is returned.
"""

from __future__ import annotations

import json
import re
from typing import Any

from core import DLP_PATTERNS

WITHHELD = {"redacted": True}

_KEY_LINES = re.compile(r"-----(BEGIN|END) [A-Z0-9 ]{0,40}PRIVATE KEY", re.IGNORECASE)
_ESCAPE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|(.))", re.DOTALL)


def unescaped(text: str) -> str:
    """JSON string escapes read as what they stand for, in text that need not be JSON."""
    return _ESCAPE.sub(
        lambda m: chr(int(m[1], 16)) if m[1] else {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f"}.get(m[2], m[2]), text)


class _Unclean(Exception):
    """A value that cannot be cleaned on its own."""


def _replace(text: str) -> str:
    for name, pattern in DLP_PATTERNS.items():
        text = re.sub(pattern, "[REDACTED_%s]" % name.upper(), text, flags=re.IGNORECASE)
    return text


def _found(text: str) -> bool:
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in DLP_PATTERNS.values())


def _key_in_part(text: str) -> bool:
    """A private key that begins here and does not end here, or ends here without having
    begun: the rest of it may be in another value, where nothing would recognize it."""
    inside = False
    for line in _KEY_LINES.finditer(text):
        begins = line.group(1).upper() == "BEGIN"
        if begins == inside:
            return True
        inside = begins
    return inside


def _text(text: str) -> str:
    if _key_in_part(text):
        raise _Unclean
    if _KEY_LINES.search(text):  # the whole value, as the audit log does (privacy_logging)
        return "[REDACTED_PRIVATE_KEY]"
    return _replace(text)


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, dict):
        return {_text(str(key)): _clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if value is None or isinstance(value, bool):
        return value
    written = json.dumps(value)
    replaced = _replace(written)
    return value if replaced == written else replaced


def redact_value(value: Any) -> Any:
    """A JSON value with every found secret replaced, or WITHHELD."""
    try:
        cleaned = _clean(value)
        # What a response can carry: no NaN, no half of a surrogate pair.
        json.dumps(cleaned, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if _found(json.dumps(cleaned)):
            return dict(WITHHELD)
    except Exception:  # whatever went wrong, the value was not cleaned
        return dict(WITHHELD)
    return cleaned


def redact_json_text(text: str) -> str:
    """The same for a string that holds JSON, as a tool call's arguments do. A string that
    is not JSON is cleaned as text, and withheld if its escapes still spell a secret."""
    try:
        value = json.loads(text, strict=False)
    except (ValueError, RecursionError):
        try:
            cleaned = _text(text)
        except _Unclean:
            return json.dumps(WITHHELD)
        plain = unescaped(cleaned)
        if plain != cleaned and (_found(plain) or _KEY_LINES.search(plain)):
            return json.dumps(WITHHELD)
        return cleaned
    return json.dumps(redact_value(value), ensure_ascii=False)


def _strings(value: Any):
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif value is not None and not isinstance(value, bool):
        yield value if isinstance(value, str) else json.dumps(value)


def as_searched(arguments: Any) -> str:
    """The text in which to look for secrets in a tool call's arguments: as they are
    written, with their escapes read, and as each of their strings reads once the JSON
    is parsed."""
    written = arguments if isinstance(arguments, str) else json.dumps(arguments)
    plain = unescaped(written)
    searched = [written] if plain == written else [written, plain]
    try:
        searched.extend(_strings(json.loads(written, strict=False)))
    except (ValueError, RecursionError):
        pass  # not JSON: the text as written and with its escapes read is what there is
    return "\n".join(searched)


def redact_arguments(arguments: Any) -> Any:
    """A tool call's arguments cleaned, whether they came as a string or as a value."""
    return redact_json_text(arguments) if isinstance(arguments, str) else redact_value(arguments)


def redact_call_arguments(response: dict) -> None:
    """Clean, in place, the arguments of every tool call in a model's answer: in every
    choice, the older function_call among them."""
    for choice in response.get("choices") or []:
        message = choice.get("message") or {}
        functions = [call.get("function") for call in message.get("tool_calls") or []]
        for function in functions + [message.get("function_call")]:
            arguments = function.get("arguments") if function else None
            if arguments is not None:
                function["arguments"] = redact_arguments(arguments)
