"""A person approves one exact tool call (docs/adr/0001-tool-approval.md).

The database's two functions are proven on Postgres (proofs/run_proofs.py, "approval"). Here:
what the engine asks them, what it does with each answer, what a person is shown, and that the
upgrade script holds the same SQL as the schema.
"""
import json
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import BackgroundTasks, HTTPException

import routes.mcp as mcp
from routes.agents import get_session
from core import resources
from core.tool_approval import (MAX_REQUEST_BYTES, RequestTooLarge, approval_view, canonical_request,
                                effective_status, request_body, shown)
from tests.test_mcp_access import (AGENT, AUTH, ORG, OTHER, SESSION, USER, Answer, ToolServer, db,  # noqa: F401
                                   refused, session_row, tool)

DB = Path(__file__).resolve().parents[3] / "db"
APPROVAL = "0b5c1d6e-0000-4000-8000-0000000000e1"
ADMIN = "0b5c1d6e-0000-4000-8000-0000000000a2"


def stored(parameters=None, **over):
    return canonical_request(**{
        "organization_id": ORG, "tool_id": "tool-own", "destination": "https://own.example.com",
        "tool_name": "delete_index", "parameters": parameters if parameters is not None else {"index": "orders"},
        "agent_session_id": SESSION, "requested_by": USER, **over})


# --------------------------------------------------------------------------------- the request
def test_the_request_is_canonical():
    one = stored({"b": 1, "a": {"d": 2, "c": "\u00e9"}})
    assert one == stored({"a": {"c": "\u00e9", "d": 2}, "b": 1})
    assert " " not in one and "\u00e9" in one
    assert list(json.loads(one)) == sorted(json.loads(one))


@pytest.mark.parametrize("change", [
    {"organization_id": OTHER}, {"tool_id": "tool-2"}, {"destination": "https://own.example.com/2"},
    {"tool_name": "drop_index"}, {"parameters": {"index": "order"}}, {"agent_session_id": AGENT},
    {"requested_by": ADMIN},
])
def test_any_change_is_another_request(change):
    assert stored(**change) != stored()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "\ud800"])
def test_what_json_or_utf8_cannot_carry_is_refused(value):
    with pytest.raises(ValueError):
        stored({"x": value})


def test_a_call_too_large_to_read_is_refused():
    with pytest.raises(RequestTooLarge):
        stored({"x": "a" * MAX_REQUEST_BYTES})


def test_what_is_sent_is_built_from_what_was_stored():
    parameters = {"index": "orders", "note": "\u202eabc\u0000", "n": 1.0, "big": 10 ** 30}
    body = request_body(stored(parameters))
    assert json.loads(body) == {"tool": "delete_index", "parameters": parameters}
    # the parameters are the same bytes in both
    assert body.decode().split('"parameters":', 1)[1].rsplit(',"tool":', 1)[0] in stored(parameters)


@pytest.mark.parametrize("char", [
    "\u202e", "\u2066", "\u200b", "\u200f", "\ufeff", "\u007f", "\u0085", "\u2028", "\ue000",
    "\ufe0f", "\u3164", "\U000e0041", "\U000e0100", "\u00a0", "\u2003", "\u3000", "\u2800",
    "\u05d0", "\u0627", "\u0661",
])
def test_a_person_sees_every_hidden_character(char):
    request = stored({"index": "orders" + char + "x"})
    seen = shown(request)
    assert char not in seen and "\\u" in seen
    assert json.loads(seen) == json.loads(request)


def test_ordinary_text_is_shown_as_it_is():
    request = stored({"index": "\u0437\u0430\u043a\u0430\u0437\u044b \u6ce8\u6587 \u00e9"})
    assert shown(request) == request


def test_a_request_past_its_time_reads_as_expired():
    past, future = "2000-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00"
    for status in ("pending", "approved"):
        assert effective_status({"status": status, "expires_at": past}) == "expired"
        assert effective_status({"status": status, "expires_at": future}) == status
    for status in ("rejected", "used"):
        assert effective_status({"status": status, "expires_at": past}) == status
    view = approval_view({"status": "pending", "expires_at": future, "request_canonical": stored({"a": "\u202e"}),
                          "parameters": {"a": "\u202e"}})
    assert "\u202e" not in json.dumps(view, ensure_ascii=False) and "parameters" not in view


def test_a_tool_name_is_shown_without_hidden_characters():
    view = approval_view({"status": "pending", "tool_name": "drop\u202eindex", "request_canonical": stored({"a": "b"})})
    assert view["tool_name"] == "drop\\u202eindex"
    assert approval_view({"status": "pending", "tool_name": "drop_index"})["tool_name"] == "drop_index"


# ----------------------------------------------------------------------- the call that is held
def held(db, **over):
    db.rows["tools"] = [tool(requires_approval=True, **over)]
    db.rows["agent_sessions"] = [session_row()]
    db.rows["tool_call_logs"] = []


def invoke(parameters=None, session=SESSION, bt=None):
    invocation = mcp.ToolInvocation(tool_name="delete_index", agent_session_id=session,
                                    parameters=parameters if parameters is not None else {"index": "orders"})
    return mcp.invoke_tool(invocation, bt if bt is not None else BackgroundTasks(), auth=AUTH)


def nothing_left(db):
    assert ToolServer.calls == [] and db.asked == []
    [row] = db.rows["tool_call_logs"]
    assert row["status"] == "blocked" and row["was_blocked"] is True


@pytest.mark.asyncio
async def test_no_session_no_call(db):
    held(db)
    error = await refused(invoke(session=None), 403)
    assert error.detail["code"] == "approval_needs_session"
    nothing_left(db)


@pytest.mark.asyncio
@pytest.mark.parametrize("parameters,status", [
    ({"key": "AKIAIOSFODNN7EXAMPLE"}, 403),
    ({"x": "a" * MAX_REQUEST_BYTES}, 413),
    ({"x": float("nan")}, 400),
])
async def test_what_a_person_cannot_be_asked_is_never_queued(db, parameters, status):
    held(db)  # a low-risk tool: the secret scan refuses it here all the same
    await refused(invoke(parameters), status)
    nothing_left(db)


@pytest.mark.asyncio
async def test_a_refused_address_spends_no_approval(db):
    held(db, mcp_server_url="http://127.0.0.1:9")
    error = await refused(invoke(), 502)
    assert error.detail["code"] == "server_url_refused"
    nothing_left(db)


@pytest.mark.asyncio
async def test_a_new_request_is_answered_202_and_announced(db, monkeypatch):
    held(db)
    announced = []

    async def announce(**kw):
        announced.append(kw)

    monkeypatch.setattr(mcp, "send_approval_notification", announce)
    for outcome, status in (("created", "approval_required"), ("pending", "pending_approval")):
        db.answers["fn_claim_tool_approval"] = {"outcome": outcome, "approval_id": APPROVAL}
        bt = BackgroundTasks()
        answer = await invoke(bt=bt)
        await bt()
        assert answer.status_code == 202
        assert json.loads(answer.body)["detail"]["status"] == status
    assert [a["approval_id"] for a in announced] == [APPROVAL]
    assert ToolServer.calls == []
    name, asked = db.asked[0]
    assert name == "fn_claim_tool_approval" and asked["p_request"] == stored()
    assert asked["p_session_id"] == SESSION and asked["p_requested_by"] == USER
    assert asked["p_log_parameters"] == {}  # a private mode: the call's row keeps no arguments


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,status,code", [
    ("rejected", 403, "approval_rejected"),
    ("too_many_pending", 429, "too_many_pending_approvals"),
    ("session_killed", 410, "session_terminated"),
    ("session_ended", 409, "session_not_live"),
    ("session_unknown", 403, "session_not_in_organization"),
])
async def test_a_refusal_of_the_database_sends_nothing(db, outcome, status, code):
    held(db)
    db.answers["fn_claim_tool_approval"] = {"outcome": outcome, "approval_id": APPROVAL}
    error = await refused(invoke(), status)
    assert error.detail["code"] == code and ToolServer.calls == []
    assert [r["status"] for r in db.rows["tool_call_logs"]] == ["blocked"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [None, {}, {"outcome": "something else"}])
async def test_an_answer_the_engine_does_not_know_sends_nothing(db, answer):
    held(db)
    db.answers["fn_claim_tool_approval"] = answer
    await refused(invoke(), 503)
    assert ToolServer.calls == []


@pytest.mark.asyncio
async def test_a_database_that_cannot_answer_sends_nothing(db):
    held(db)
    db.down.add("fn_claim_tool_approval")
    await refused(invoke(), 503)
    assert ToolServer.calls == []


def released(db, **over):
    held(db, **over)
    db.rows["tool_call_logs"] = [{"id": "log-1", "status": "running"}]
    db.rows["tool_approvals"] = [{"id": APPROVAL, "status": "used"}]
    db.answers["fn_claim_tool_approval"] = {
        "outcome": "release", "approval_id": APPROVAL, "log_id": "log-1", "request": stored()}


@pytest.mark.asyncio
async def test_a_released_call_is_sent_as_stored_and_its_outcome_recorded(db):
    released(db)
    answer = await invoke()
    assert answer["success"] is True and answer["metadata"]["approval_id"] == APPROVAL
    [(url, sent)] = ToolServer.calls
    assert url.endswith("/mcp/call") and sent == request_body(stored())
    [row] = db.rows["tool_call_logs"]
    assert row["status"] == "success" and row["output_result"] is None  # a private mode
    assert db.rows["tool_approvals"][0]["outcome"] == "success"


@pytest.mark.asyncio
async def test_a_released_call_that_fails_has_spent_its_approval(db, monkeypatch):
    released(db)

    async def fails(self, url, **kw):
        ToolServer.calls.append((url, kw.get("content")))
        return Answer({}, 500)

    monkeypatch.setattr(ToolServer, "post", fails)
    error = await refused(invoke(), 502)
    assert "a retry needs a new one" in error.detail and len(ToolServer.calls) == 1
    assert db.rows["tool_call_logs"][0]["status"] == "failed"
    assert db.rows["tool_approvals"][0]["outcome"] == "failed"


# ------------------------------------------------------------ every refused or failed call
@pytest.mark.asyncio
async def test_a_secret_blocked_for_a_high_risk_tool_leaves_its_row(db):
    """The row was a background task, which FastAPI drops when the route raises."""
    db.rows["tools"] = [tool(risk_level="high")]
    bt = BackgroundTasks()
    await refused(invoke({"key": "AKIAIOSFODNN7EXAMPLE"}, session=None, bt=bt), 403)
    assert [r["status"] for r in db.rows["tool_call_logs"]] == ["blocked"]


@pytest.mark.asyncio
async def test_a_failed_call_leaves_its_row(db, monkeypatch):
    db.rows["tools"] = [tool()]

    async def fails(self, url, **kw):
        return Answer({}, 500)

    monkeypatch.setattr(ToolServer, "post", fails)
    bt = BackgroundTasks()
    await refused(invoke(session=None, bt=bt), 502)
    assert [r["status"] for r in db.rows["tool_call_logs"]] == ["failed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    httpx.ConnectError("refused"), RuntimeError("bad key AKIAIOSFODNN7EXAMPLE in the reply"),
], ids=["cannot-connect", "secret-in-the-text"])
async def test_why_a_call_failed_names_no_address_and_no_secret(db, monkeypatch, error):
    db.rows["tools"] = [tool(mcp_server_url="https://own.example.com/t/in-the-path")]

    async def fails(self, url, **kw):
        raise error

    monkeypatch.setattr(ToolServer, "post", fails)
    answer = await refused(invoke(session=None), 502)
    [row] = db.rows["tool_call_logs"]
    said = answer.detail + json.dumps(row)
    assert "in-the-path" not in said and "AKIAIOSFODNN7EXAMPLE" not in said


@pytest.mark.asyncio
@pytest.mark.parametrize("needs_a_person", [False, True], ids=["sent-at-once", "held"])
async def test_a_refused_address_is_not_named_to_the_caller(db, needs_a_person):
    db.rows["tools"] = [tool(requires_approval=needs_a_person, mcp_server_url="http://10.1.2.3/t/in-the-path")]
    db.rows["agent_sessions"] = [session_row()]
    answer = await refused(invoke(), 502)
    said = json.dumps(answer.detail) + json.dumps(db.rows["tool_call_logs"])
    assert "10.1.2.3" not in said and "private network" not in said


# -------------------------------------------------------------------------- who reads and decides
def signed_in(db, user=ADMIN, role="authenticated", status=200):
    async def get(url, **kw):
        return Answer({"id": user, "role": role}, status)

    resources.http_client.get = get


class Request:
    def __init__(self, header="Bearer token"):
        self.headers = {"authorization": header} if header else {}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [
    {"status": 401}, {"role": "service_role"}, {"role": "anon"}, {"user": None},
])
async def test_only_a_persons_session_is_a_person(db, answer):
    signed_in(db, **answer)
    await refused(mcp.get_person_from_jwt(Request()), 401)


@pytest.mark.asyncio
async def test_a_person_is_the_tokens_user(db):
    signed_in(db)
    assert await mcp.get_person_from_jwt(Request()) == ADMIN
    await refused(mcp.get_person_from_jwt(Request(header=None)), 401)


def members(db, *rows):
    db.rows["organization_members"] = [
        {"user_id": user, "organization_id": org, "role": role, "status": "active"} for user, org, role in rows]


def request_row(org=ORG, requested_by=USER, **over):
    return {"id": APPROVAL, "organization_id": org, "requested_by": requested_by, "status": "pending",
            "expires_at": "2999-01-01T00:00:00+00:00", "request_canonical": stored(), **over}


@pytest.mark.asyncio
async def test_an_admin_of_two_organizations_lists_both(db):
    members(db, (ADMIN, ORG, "admin"), (ADMIN, OTHER, "owner"))
    db.rows["tool_approvals"] = [request_row(), request_row(org=OTHER, id=str(uuid.uuid4())),
                                 request_row(org=str(uuid.uuid4()), id=str(uuid.uuid4()))]
    listed = await mcp.list_pending_approvals(status="pending", user_id=ADMIN)
    assert {a["organization_id"] for a in listed["approvals"]} == {ORG, OTHER}


@pytest.mark.asyncio
async def test_a_developer_does_not_list(db):
    members(db, (USER, ORG, "developer"))
    await refused(mcp.list_pending_approvals(status="pending", user_id=USER), 403)


@pytest.mark.asyncio
async def test_one_request_is_read_by_an_admin_or_its_requester(db):
    other_developer = str(uuid.uuid4())
    members(db, (ADMIN, ORG, "admin"), (USER, ORG, "developer"), (other_developer, ORG, "developer"),
            (OTHER, OTHER, "owner"))
    db.rows["tool_approvals"] = [request_row()]
    for reader in (ADMIN, USER):
        assert (await mcp.get_approval_status(APPROVAL, user_id=reader))["approval"]["id"] == APPROVAL
    for reader in (other_developer, OTHER):
        await refused(mcp.get_approval_status(APPROVAL, user_id=reader), 404)
    await refused(mcp.get_approval_status("not-a-uuid", user_id=ADMIN), 404)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,status", [
    ("not_found", 404), ("forbidden", 403), ("own_request", 403), ("closed", 409), ("something else", 503),
])
async def test_the_databases_answer_to_a_decision(db, outcome, status):
    db.answers["fn_decide_tool_approval"] = {"outcome": outcome, "status": "approved"}
    await refused(mcp.process_approval(APPROVAL, mcp.ApprovalAction(action="approve"), user_id=ADMIN), status)


@pytest.mark.asyncio
async def test_a_decision_is_asked_of_the_database_as_the_person(db):
    db.answers["fn_decide_tool_approval"] = {"outcome": "decided", "status": "rejected", "tool_name": "delete_index"}
    answer = await mcp.process_approval(
        APPROVAL, mcp.ApprovalAction(action="reject", reason="not today"), user_id=ADMIN)
    assert answer["status"] == "rejected"
    assert db.asked == [("fn_decide_tool_approval",
                         {"p_approval_id": APPROVAL, "p_user_id": ADMIN, "p_approve": False, "p_reason": "not today"})]


# ------------------------------------------------------------------- who changed a requirement
@pytest.mark.asyncio
async def test_a_change_of_a_requirement_names_the_person(db, monkeypatch):
    recorded = []

    async def record(**event):
        recorded.append(event)

    monkeypatch.setattr(mcp, "log_admin_event", record)
    db.rows["tools"] = [tool(requires_approval=True)]
    keep = mcp.ToolPermission(tool_id="tool-own", requires_approval=True)
    await mcp.set_tool_permissions("tool-own", keep, auth=AUTH)
    assert recorded == []
    drop = mcp.ToolPermission(tool_id="tool-own", requires_approval=False)
    await mcp.set_tool_permissions("tool-own", drop, auth=AUTH)
    db.rows["mcp_servers"] = [{"id": "server-1", "organization_id": ORG, "requires_approval": True}]
    await mcp.update_mcp_server("server-1", mcp.MCPServerUpdate(requires_approval=False), auth=AUTH)
    db.rows["mcp_servers"][0]["requires_approval"] = True
    await mcp.delete_mcp_server("server-1", auth=AUTH)
    assert [(e["actor_id"], e["metadata"]["table"], e["metadata"]["after"]) for e in recorded] == [
        (USER, "tools", False), (USER, "mcp_servers", False), (USER, "mcp_servers", None)]


# ------------------------------------------------------------------------------------ the SQL
def block(sql, name):
    start, end = f"-- >>> tool approvals: {name}\n", f"-- <<< tool approvals: {name}\n"
    return sql[sql.index(start):sql.index(end)]


@pytest.mark.parametrize("name", ["columns", "functions", "triggers", "policies", "grants"])
def test_the_upgrade_script_is_the_schema(name):
    schema = (DB / "schema.sql").read_text(encoding="utf-8")
    upgrade = (DB / "upgrade-1.2.0.sql").read_text(encoding="utf-8")
    assert block(upgrade, name) == block(schema, name)


def test_the_upgrade_script_replaces_the_offboarding_function_with_the_schemas():
    schema, upgrade = ((DB / name).read_text(encoding="utf-8") for name in ("schema.sql", "upgrade-1.2.0.sql"))
    body = lambda sql: sql[sql.index("-- >>> offboarding\n") : sql.index("-- <<< offboarding\n")]  # noqa: E731
    assert body(upgrade) == body(schema)


def test_no_browser_role_writes_the_approvals():
    schema = (DB / "schema.sql").read_text(encoding="utf-8")
    catch_all = schema.index("GRANT ALL ON ALL TABLES IN SCHEMA public")
    assert schema.index("REVOKE ALL ON TABLE tool_approvals FROM anon, authenticated;") > catch_all
    assert "tool_approvals FOR UPDATE" not in schema and "tool_approvals FOR INSERT WITH CHECK ((SELECT auth.jwt())" in schema


# -------------------------------------------------------- a tool's name, where a person reads it
NAMES = ["drop\u202eindex", "index` <https://example.com|Review Request>"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", NAMES)
async def test_a_tool_name_is_plain_text_in_a_notification(db, monkeypatch, name):
    posted = []

    class Slack(ToolServer):
        async def post(self, url, **kw):
            posted.append(kw["json"]["text"])
            return Answer({})

    async def setting(organization_id, key):
        return mcp.SLACK_PREFIX + "x"

    monkeypatch.setattr(mcp.httpx, "AsyncClient", Slack)
    monkeypatch.setattr(mcp, "_get_org_setting", setting)
    # The engine has no address of the dashboard yet, so no Slack message goes out today.
    monkeypatch.setattr(resources, "app_url", "https://dashboard.example.com", raising=False)
    await mcp.send_approval_notification(ORG, APPROVAL, name, "high")

    [row] = db.rows["notifications"]
    [text] = posted
    for said in (row["title"], row["message"], row["metadata"]["tool_name"], text):
        assert "\u202e" not in said
    # The one link and the one code span are the engine's own.
    assert (text.count("<"), text.count(">"), text.count("`")) == (1, 1, 2)
    assert text.endswith("/dashboard/approvals/%s|Review Request>" % APPROVAL)


@pytest.mark.asyncio
async def test_a_tool_name_is_shown_in_the_answer_to_a_decision(db):
    db.answers["fn_decide_tool_approval"] = {"outcome": "decided", "status": "approved", "tool_name": NAMES[0]}
    answer = await mcp.process_approval(APPROVAL, mcp.ApprovalAction(action="approve"), user_id=ADMIN)
    assert answer["tool_name"] == "drop\\u202eindex"


@pytest.mark.asyncio
async def test_a_tool_name_is_shown_in_the_view_of_a_session(db):
    members(db, (USER, ORG, "owner"))
    session = session_row()
    db.rows["agent_sessions"] = [session]
    db.rows["tool_approvals"] = [request_row(tool_name=NAMES[0], agent_session_id=session["id"])]
    db.rows["tool_call_logs"] = [{"id": "call-1", "tool_name": NAMES[0], "agent_session_id": session["id"]}]
    view = await get_session(session["agent_id"], session["id"], auth=AUTH)
    for listed in (view["approvals"], view["tool_calls"]):
        assert [row["tool_name"] for row in listed] == ["drop\\u202eindex"]
