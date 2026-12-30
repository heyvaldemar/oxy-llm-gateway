"""Text from outside that goes into a column of the audit tables.

Postgres takes no NUL and no unpaired surrogate in a text value, and
request_logs.model is indexed, which bounds its length.
"""
import unicodedata

# Characters. Under the row limit of a btree index in any encoding, and long
# enough for a local model named by its path.
MODEL_NAME_LIMIT = 512


def clean_name(name: object) -> str:
    """A model's or a tool's name as a row may hold it: no control characters or
    surrogates, no longer than MODEL_NAME_LIMIT. "" when it is not a string."""
    if not isinstance(name, str):
        return ""
    # Only the start is read, one character past the limit: a longer name is never kept whole.
    head = name[:MODEL_NAME_LIMIT + 1]
    return "".join(c for c in head if unicodedata.category(c) not in ("Cc", "Cs"))[:MODEL_NAME_LIMIT]


def clean_text(text: str) -> str:
    """Free text as a row may hold it: only what Postgres refuses is replaced."""
    return text.replace("\x00", "\ufffd").encode("utf-8", "replace").decode("utf-8")
