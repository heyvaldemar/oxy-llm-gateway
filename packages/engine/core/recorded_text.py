"""Text from outside that goes into a column of the audit tables.

Postgres takes no NUL and no unpaired surrogate in a text value, and
request_logs.model is indexed, which bounds its length.
"""
import json
import unicodedata
from typing import Callable

# Characters. Under the row limit of a btree index in any encoding, and long
# enough for a local model named by its path.
MODEL_NAME_LIMIT = 512

TOOL_NAME_LIMIT = 128
# A tool's name longer than this is not kept: the label stands for it.
KEPT_NAME_LIMIT = 8192
# One label for every name that is not kept. It holds nothing of the name, not its length either.
UNFIT_NAME = "[REDACTED_MALFORMED_NAME]"


def _printable(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cs"))


def clean_name(name: object) -> str:
    """A model's name as a row may hold it: no control characters or surrogates, no
    longer than MODEL_NAME_LIMIT. "" when it is not a string."""
    if not isinstance(name, str):
        return ""
    # Only the start is read, one character past the limit: a longer name is never kept whole.
    return _printable(name[:MODEL_NAME_LIMIT + 1])[:MODEL_NAME_LIMIT]


def name_forms(name: object) -> list:
    """A tool's name as a search for secrets has to read it: as it is written and, when that
    differs, with its control characters and surrogates out."""
    if name is None:
        return []
    text = name if isinstance(name, str) else json.dumps(name)
    printable = _printable(text)
    return [text] if printable == text else [text, printable]


def tool_name_for_row(name: object, redact: Callable[[str], str]) -> str:
    """A tool's name as its row and the engine log keep it: redacted whole, then cut. One with
    a control character or a surrogate, or one too long, is not a name; the label stands for it."""
    if not isinstance(name, str):
        return "unknown"
    if len(name) > KEPT_NAME_LIMIT or _printable(name) != name:
        return UNFIT_NAME
    return redact(name)[:TOOL_NAME_LIMIT] or "unknown"


def clean_text(text: str) -> str:
    """Free text as a row may hold it: only what Postgres refuses is replaced."""
    return text.replace("\x00", "\ufffd").encode("utf-8", "replace").decode("utf-8")
