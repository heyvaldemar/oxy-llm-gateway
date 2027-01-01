"""The secret scan reads everything a provider would receive.

Up to 1.1.12 it read a message's string content, its `text` parts and a tool's name, description
and parameters. An adapter passes messages on as they came and OpenAI gets every other field of
the body too, so a secret anywhere else went to the provider: in the arguments of a tool call that
an agent sends back as history, in `metadata`, in the model's name, in a part without a type that
the Gemini adapter sends as text, or cut in two parts that it glues back together.
"""
import asyncio
import base64
import json
import random
import string
import time
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import resources

KEY = {
    "organization_id": "org-1", "project_id": "proj-1", "user_id": "user-1", "key_id": "key-1",
    "budget_limit": 0, "api_key": "oxy_live_test", "plan_tier": "free", "org_paused": False,
    "privacy_mode": "metadata_only", "dlp_mode": "block",
}
UP = string.ascii_uppercase + string.digits


# Built at run time: no token-shaped literal lives in the repository.
def _token():
    return "ghp_" + "".join(random.choice(string.ascii_letters + string.digits) for _ in range(36))


def _aws():
    return "AKIA" + "".join(random.choice(UP) for _ in range(16))


class Redis:
    async def incr(self, name):
        return 1

    def __getattr__(self, name):
        async def nothing(*args, **kwargs):
            return None
        return nothing


@pytest.fixture
def proxy(monkeypatch):
    from routes import proxy as p

    rows, sent = [], []

    async def caller():
        return dict(KEY)

    async def record(**kwargs):
        rows.append(kwargs)

    async def org_status(org_id):
        return {"status": "active"}

    async def allowed(**kwargs):
        return {"allowed": True}

    async def provider_key(organization_id, provider_name):
        return "provider-key"

    async def nothing(*args, **kwargs):
        return None

    class Provider:
        async def complete(self, **kwargs):
            sent.append(kwargs)
            return {"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    monkeypatch.setattr(p, "get_user_and_key_from_api_key", lambda: caller())
    monkeypatch.setattr(p, "get_org_status", org_status)
    monkeypatch.setattr(p, "check_execution_allowed", allowed)
    monkeypatch.setattr(p, "record_request", record)
    monkeypatch.setattr(p, "get_provider_api_key", provider_key)
    monkeypatch.setattr(p, "increment_org_monthly_usage", nothing)
    monkeypatch.setattr(p, "check_and_celebrate_first_request", nothing)
    monkeypatch.setattr(p.provider_registry, "get_provider_for_model", lambda **kwargs: Provider())
    monkeypatch.setattr(resources, "redis", Redis())
    monkeypatch.setattr(resources, "response_cache", None)
    app = FastAPI()
    app.include_router(p.router)
    client = TestClient(app, raise_server_exceptions=False)

    def post(body):
        body = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hello"}], **body}
        return client.post("/v1/chat/completions", content=json.dumps(body),
                           headers={"Authorization": "Bearer oxy_live_test", "Content-Type": "application/json"})

    return SimpleNamespace(post=post, rows=rows, sent=sent)


def _user(content):
    return {"messages": [{"role": "user", "content": content}]}


def _after(message):
    return {"messages": [{"role": "user", "content": "x"}, message]}


def _call(arguments):
    return _after({"role": "assistant", "content": None, "tool_calls": [
        {"id": "1", "type": "function", "function": {"name": "f", "arguments": arguments}}]})


def _function(extra):
    return {"tools": [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}, **extra}]}


# Each takes a text and gives the body that carries it. The text is a secret, then "hello".
MESSAGE_FORMS = {
    "tool_call_arguments": lambda t: _call(json.dumps({"k": t})),
    "tool_call_arguments_escaped": lambda t: _call('{"k": "%s"}' % "".join("\\u%04x" % ord(c) for c in t)),
    "tool_call_arguments_not_json": lambda t: _call("k=" + t),
    "function_call_arguments": lambda t: _after(
        {"role": "assistant", "content": None, "function_call": {"name": "f", "arguments": json.dumps({"k": t})}}),
    "message_name": lambda t: {"messages": [{"role": "user", "name": t, "content": "x"}]},
    "content_object": lambda t: _user({"text": t}),
    "content_bare_strings": lambda t: _user([t]),
    "refusal_part": lambda t: _after({"role": "assistant", "content": [{"type": "refusal", "refusal": t}]}),
    "tool_result_block": lambda t: _user([{"type": "tool_result", "tool_use_id": "t", "content": t}]),
    "tool_result_blocks": lambda t: _user([{"type": "tool_result", "tool_use_id": "t",
                                            "content": [{"type": "text", "text": t}]}]),
    "document_text_source": lambda t: _user(
        [{"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": t}}]),
    "part_without_type": lambda t: _user([{"text": t}]),
    "split_over_parts": lambda t: _user([{"type": "text", "text": t[:7]}, {"type": "text", "text": t[7:]}]),
    "split_over_untyped_parts": lambda t: _user([{"text": t[:7]}, t[7:]]),
    "split_inside_tool_result": lambda t: _user([{"type": "tool_result", "tool_use_id": "t", "content": [
        {"type": "text", "text": t[:7]}, {"type": "text", "text": t[7:]}]}]),
    "model": lambda t: {"model": t},
    "metadata": lambda t: {"metadata": {"note": t}},
    "user": lambda t: {"user": t},
    "prediction": lambda t: {"prediction": {"type": "content", "content": t}},
    "response_format": lambda t: {"response_format": {"type": "json_schema", "json_schema": {
        "name": "a", "description": t, "schema": {"type": "object"}}}},
    "stop": lambda t: {"stop": [t]},
    "prompt_cache_key": lambda t: {"prompt_cache_key": t},
    "a_key": lambda t: {"metadata": {t: "1"}},
    "a_field_of_tomorrow": lambda t: {"some_new_field": {"a": [{"b": t}]}},
}
TOOL_FORMS = {
    "custom_tool": lambda t: {"tools": [{"type": "custom", "custom": {"name": "f", "description": t}}]},
    "key_beside_function": lambda t: _function({"examples": [t]}),
}

# Refused for their shape before the scan reads them (tests/test_request_shape.py).
MISSHAPEN_TOOLS = {
    "tools_as_a_string": lambda t: {"tools": t},
    "functions_as_an_object": lambda t: {"functions": {"name": "f", "description": t}},
}


@pytest.mark.parametrize("form", MISSHAPEN_TOOLS)
def test_a_secret_in_misshapen_tools_is_not_sent_and_not_stored(proxy, form):
    secret = _token()
    r = proxy.post(MISSHAPEN_TOOLS[form](secret))
    assert r.status_code == 400, r.text
    assert proxy.sent == [] and secret not in r.text + repr(proxy.rows)


@pytest.mark.parametrize("form", MESSAGE_FORMS)
def test_a_secret_anywhere_in_the_body_is_refused(proxy, form):
    secret = _token()
    r = proxy.post(MESSAGE_FORMS[form](secret))
    assert r.status_code == 451, r.text
    assert r.json()["error"]["code"] == "DLP_BLOCKED"
    assert "(github_token)" in r.json()["error"]["message"]
    assert proxy.sent == []
    assert [row["threat_type"] for row in proxy.rows] == ["github_token"]


@pytest.mark.parametrize("form", TOOL_FORMS)
def test_a_secret_anywhere_in_the_tools_is_refused(proxy, form):
    r = proxy.post(TOOL_FORMS[form](_token()))
    assert r.status_code == 451, r.text
    assert "(tool_github_token)" in r.json()["error"]["message"]
    assert proxy.sent == []


@pytest.mark.parametrize("form", [f for f in MESSAGE_FORMS if f != "model"])
def test_the_same_form_without_a_secret_reaches_the_provider(proxy, form):
    r = proxy.post(MESSAGE_FORMS[form]("hello there, friend"))
    assert r.status_code == 200, r.text
    assert len(proxy.sent) == 1


def test_a_card_number_written_as_a_number_is_refused(proxy):
    r = proxy.post({"metadata": {"card": 4111111111111111}})
    assert r.status_code == 451, r.text
    assert proxy.sent == []


# Ids of chat platforms and databases: about half of all 18-digit ones hold 16 digits that the card
# pattern takes. Nothing but a message's text was read before, so none of these was refused.
LONG_ID = "412345678901234567"
CARD = "4111111111111111"
CARD_LOOKING_UUID = "3f2b8c1e-4111-1111-1111-111111111111"


@pytest.mark.parametrize("body", [
    lambda: {"user": LONG_ID},
    lambda: {"user": "discord-" + LONG_ID},
    lambda: {"metadata": {"channel_id": int(LONG_ID)}},
    lambda: _call(json.dumps({"channel_id": LONG_ID})),
    lambda: _call(json.dumps({"channel_id": int(LONG_ID)})),
    lambda: {"metadata": {"session": CARD_LOOKING_UUID}},
], ids=["user", "user_with_prefix", "metadata_number", "argument_string", "argument_number", "uuid"])
def test_a_long_identifier_outside_a_messages_text_is_not_a_card(proxy, body):
    r = proxy.post(body())
    assert r.status_code == 200, r.text
    assert len(proxy.sent) == 1


@pytest.mark.parametrize("body", [
    lambda: {"user": CARD},
    lambda: {"user": "card " + CARD},
    lambda: {"metadata": {"note": "4111-1111-1111-1111"}},
    lambda: _call(json.dumps({"number": CARD})),
    lambda: {"metadata": {"id": CARD_LOOKING_UUID, "card": CARD}},
    # A message's text is read as it was: a card number glued to other digits is still found there.
    lambda: _user("order 99" + CARD + "99"),
    lambda: _user([{"type": "text", "text": "order 99" + CARD + "99"}]),
], ids=["user", "user_with_words", "with_dashes", "argument", "beside_a_uuid", "content", "text_part"])
def test_a_card_number_is_still_found(proxy, body):
    r = proxy.post(body())
    assert r.status_code == 451, r.text
    assert "(credit_card)" in r.json()["error"]["message"]
    assert proxy.sent == []


def _image(url):
    return _user([{"type": "image_url", "image_url": {"url": url}}])


def _binary(secret_like):
    """A base64 payload that begins as a PNG does and in which a search for secrets finds one:
    what the bytes of a picture can spell by chance."""
    return "iVBORw0KGgoA" + "A" * 80 + secret_like + "B" * 80


# The fields whose shape says they hold a picture, a sound or a file in base64.
BINARY_FORMS = {
    "image_data_url": lambda b: _image("data:image/png;base64," + b),
    "audio": lambda b: _user([{"type": "input_audio", "input_audio": {"data": b, "format": "wav"}}]),
    "file_data_url": lambda b: _user(
        [{"type": "file", "file": {"filename": "a.pdf", "file_data": "data:application/pdf;base64," + b}}]),
    "file_raw": lambda b: _user([{"type": "file", "file": {"filename": "a.pdf", "file_data": b}}]),
    "image_source": lambda b: _user(
        [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b}}]),
    "document_source": lambda b: _user([{"type": "tool_result", "tool_use_id": "t", "content": [
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b}}]}]),
    "ollama_images": lambda b: {"messages": [{"role": "user", "content": "what is this", "images": [b]}]},
}


@pytest.mark.parametrize("form", BINARY_FORMS)
def test_the_bytes_of_a_file_are_not_read(proxy, form):
    r = proxy.post(BINARY_FORMS[form](_binary(_aws())))
    assert r.status_code == 200, r.text
    assert len(proxy.sent) == 1


@pytest.mark.parametrize("form", BINARY_FORMS)
def test_base64_characters_that_are_no_file_are_read(proxy, form):
    # The shape of base64 is not enough: a key padded to the length of a file is made of it too.
    r = proxy.post(BINARY_FORMS[form]("A" * 80 + _aws() + "B" * 80))
    assert r.status_code == 451, r.text
    assert proxy.sent == []


FILE_HEADS = {
    "png": b"\x89PNG\r\n\x1a\n", "jpeg": b"\xff\xd8\xff\xe0", "gif": b"GIF89a", "webp": b"RIFF\x10\0\0\0WEBPVP8 ",
    "bmp": b"BM", "tiff": b"II*\x00", "wav": b"RIFF\x10\0\0\0WAVEfmt ", "mp3_tag": b"ID3\x03", "mp3": b"\xff\xfb\x90\x00",
    "aac": b"\xff\xf1\x50\x80", "ogg": b"OggS", "flac": b"fLaC", "mp4": b"\0\0\0\x20ftypisom", "webm": b"\x1aE\xdf\xa3",
    "pdf": b"%PDF-1.7", "docx": b"PK\x03\x04", "doc": b"\xd0\xcf\x11\xe0",
}


@pytest.mark.parametrize("kind", FILE_HEADS)
def test_a_file_is_known_by_how_it_begins(kind):
    from core.request_scan import _is_file

    encoded = base64.b64encode(FILE_HEADS[kind] + bytes(200)).decode()
    assert _is_file(encoded)
    # Wrapped in lines, as MIME writes it.
    assert _is_file("\r\n".join(encoded[at:at + 20] for at in range(0, len(encoded), 20)))


@pytest.mark.parametrize("text", ["A" * 200, "AB==" + "\n" * 80, "ABC" + "\n" * 80, "A" + "\n" * 80, "word" * 40])
def test_base64_that_is_no_file_is_text(text):
    from core.request_scan import _is_file

    assert not _is_file(text)


@pytest.mark.parametrize("form", BINARY_FORMS)
def test_what_is_not_base64_is_read_there_too(proxy, form):
    # A token with "_" in it is no base64, whatever field holds it.
    r = proxy.post(BINARY_FORMS[form]("A" * 80 + _token()))
    assert r.status_code == 451, r.text
    assert proxy.sent == []


@pytest.mark.parametrize("form", BINARY_FORMS)
def test_a_payload_too_short_to_be_a_file_is_read(proxy, form):
    r = proxy.post(BINARY_FORMS[form](_aws()))
    assert r.status_code == 451, r.text
    assert proxy.sent == []


@pytest.mark.parametrize("body", [
    lambda b: {"metadata": {"image_url": {"url": "data:image/png;base64," + b}}},
    lambda b: _user("data:image/png;base64," + b),
    lambda b: _user([{"type": "text", "text": "data:image/png;base64," + b}]),
    lambda b: _image("data:text/plain;base64," + b),
    lambda b: _user([{"type": "image", "source": {"type": "text", "data": b}}]),
    lambda b: _call(json.dumps({"data": b})),
], ids=["metadata", "string_content", "text_part", "not_a_picture_type", "text_source", "arguments"])
def test_base64_outside_its_field_is_read(proxy, body):
    r = proxy.post(body(_binary(_aws())))
    assert r.status_code == 451, r.text
    assert proxy.sent == []


def test_a_secret_in_the_address_of_a_picture_is_refused(proxy):
    r = proxy.post(_image("https://example.com/a.png?token=" + _token()))
    assert r.status_code == 451, r.text


def test_a_real_picture_passes(proxy):
    picture = base64.b64encode(FILE_HEADS["png"] + bytes(random.getrandbits(8) for _ in range(30000))).decode()
    r = proxy.post(_image("data:image/png;base64," + picture))
    assert r.status_code == 200, r.text


def test_no_row_keeps_a_model_name_that_holds_a_secret():
    from core.redaction import model_for_row

    secret = _token()
    for name in (secret, "gpt-" + secret, secret[:10] + "\x00" + secret[10:], "m" * 490 + secret):
        kept = model_for_row(name)
        assert kept == "[REDACTED_GITHUB_TOKEN]", name
    assert model_for_row("gpt-4o-mini") == "gpt-4o-mini"
    assert model_for_row("m api_key=abcd1234efgh5678") == "[REDACTED_MALFORMED_NAME]"
    assert model_for_row("tuned-" + LONG_ID) == "tuned-" + LONG_ID
    assert model_for_row("m" * 600) == "m" * 512
    assert model_for_row("gpt-4\x00") == "gpt-4"
    for nothing in (None, 7, "", {"name": "gpt-4"}):
        assert model_for_row(nothing) == "unknown"


def test_the_row_writer_keeps_no_secret_in_a_model_name(monkeypatch):
    from core import costs

    written = []

    def keep(**kwargs):
        written.append(kwargs["event"])
        raise RuntimeError("nothing to write to")

    monkeypatch.setattr(costs, "sanitize_event_for_logging", keep)
    secret = _token()
    try:
        asyncio.run(costs.record_request(
            user_id="u", project_id="p", organization_id="o", api_key_id="k", model=secret, provider="blocked",
            status="blocked", threat="blocked", threat_type="github_token", prompt_tokens=0, completion_tokens=0,
            cost=Decimal("0"), subscription_id=None, reserved_amount=Decimal("0"), cache_hit=False,
            privacy_mode="metadata_only", prompt_text="[]", response_text=None, latency_ms=1))
    except RuntimeError:
        pass
    assert [event["model"] for event in written] == ["[REDACTED_GITHUB_TOKEN]"]


def test_a_model_is_asked_for_under_the_name_the_caller_gave(proxy):
    """A label is for the row alone: it is never sent to a provider as a model's name."""
    name = "tuned-" + LONG_ID
    r = proxy.post({"model": name})
    assert r.status_code == 200, r.text
    assert [call["model"] for call in proxy.sent] == [name]


def test_a_request_refused_before_its_body_is_read_keeps_no_secret_either(proxy, monkeypatch):
    from fastapi import HTTPException

    from routes import proxy as p

    async def over(request, user_id):
        raise HTTPException(status_code=429, detail="slow down")

    monkeypatch.setattr(p, "check_burst_rate_limit", over)
    secret = _token()
    assert proxy.post({"model": secret}).status_code == 429
    assert [row["model"] for row in proxy.rows] == ["[REDACTED_GITHUB_TOKEN]"]


HOSTILE = "%" * 130_000 + " " + "eyJ" * 45_000 + " " + "\\" * 130_000
KEY_HEADER = "-----%s PRIVATE KEY-----" % "BEGIN"  # put together here, as in test_dlp_linear.py


@pytest.mark.parametrize("body", [
    lambda: _call(json.dumps({"q": HOSTILE})),
    lambda: _call(HOSTILE),
    lambda: {"messages": [{"role": "user", "content": [{"type": "text", "text": "%"}] * 100_000}]},
    lambda: {"metadata": {"a": ["x" * 4] * 100_000}},
    lambda: _user(KEY_HEADER * 15_000),
], ids=["arguments", "arguments_not_json", "many_parts", "many_strings", "many_key_headers"])
def test_the_time_to_read_a_body_grows_with_its_size(body):
    from core.request_scan import body_texts
    from routes.proxy import scan_for_secrets

    built = body()
    started = time.monotonic()
    scan_for_secrets([{"content": "\n".join(body_texts(built))}])
    assert time.monotonic() - started < 5


ODD_FILE = "a" + "\n" * 200_000 + "!"  # no file: two parts of a pattern must not share its line breaks


def _part_of(kind, **fields):
    return _user([{"type": kind, **fields}])


@pytest.mark.parametrize("body", [
    lambda: _part_of("input_audio", input_audio={"data": ODD_FILE}),
    lambda: _part_of("file", file={"file_data": ODD_FILE}),
    lambda: _part_of("image", source={"type": "base64", "data": ODD_FILE}),
    lambda: _part_of("document", source={"type": "base64", "data": ODD_FILE}),
    lambda: _image("data:image/png;base64," + ODD_FILE),
    lambda: {"messages": [{"role": "user", "content": "hi", "images": [ODD_FILE]}]},
], ids=["audio", "file", "image_source", "document_source", "data_url", "ollama_images"])
def test_the_time_to_tell_a_file_grows_with_its_size(body):
    from core.request_scan import body_texts

    built = body()
    started = time.monotonic()
    read = body_texts(built)
    assert time.monotonic() - started < 5
    assert any(text.endswith("\n!") for text in read)  # it is no file, so it is searched


@pytest.mark.parametrize("written, left_out", [
    ("iVBORw0KGgoAAAANSUhEUg" + "A" * 76 + "\r\n" + "B" * 76 + "\r\n", True),
    ("iVBORw0KGgoAAAANSUhEUg" + "A" * 76 + "\n" + "B" * 30 + "==\r\n", True),
    ("\n" * 100, False),
    ("", False),
    ("iVBORw0KGgoAAAANSUhEUg" + "A" * 76 + "===", False),
    ("iVBORw0KGgoAAAANSUhEUg" + "A" * 40 + "=" + "A" * 40, False),
    ("iVBORw0KGgoAAAANSUhEUg" + "A" * 76 + "\u00e9", False),
], ids=["wrapped", "padded_at_the_end", "line_breaks_alone", "empty", "three_equals", "equals_inside",
        "a_letter_outside_ascii"])
def test_a_wrapped_file_is_still_a_file(written, left_out):
    from core.request_scan import body_texts

    read = body_texts(_part_of("input_audio", input_audio={"data": written}))
    assert (written not in read) is left_out


def test_deeply_nested_arguments_take_no_longer_than_their_size():
    from core.redaction import as_searched

    written = "[" * 900 + "1," * 1_000_000 + "1" + "]" * 900
    started = time.monotonic()
    searched = as_searched(written)
    assert time.monotonic() - started < 5
    assert searched.count("\n") == 1_000_001  # every value of it is there


def test_arguments_are_read_in_the_order_written():
    from core.redaction import as_searched

    written = json.dumps({"a": ["b", {"c": 1}, None, True], "d": "e"})
    assert as_searched(written).split("\n")[1:] == ["a", "b", "c", "1", "d", "e"]


def test_a_body_nested_past_the_recursion_limit_is_read():
    from core.request_scan import body_texts

    secret = _token()
    deep = {"messages": []}
    node = deep
    for _ in range(20_000):
        node["x"] = [{}]
        node = node["x"][0]
    node["s"] = secret
    assert any(secret in text for text in body_texts(deep))
