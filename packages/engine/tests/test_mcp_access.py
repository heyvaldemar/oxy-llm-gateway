"""Who may change an MCP tool, which tool a call reaches, and what stops the call.

Up to 1.1.7:
  * POST /v1/mcp/tools/{id}/permissions had no role check: any member of the
    organization could change a tool, requires_approval included;
  * a tool was looked up by name among the organization's own and anything
    marked public, whoever had made it, in no particular order;
  * POST /v1/mcp/invoke did not look at the agent session: a killed session's
    tool calls went out, and another organization's session id was accepted;
  * requiring approval on an MCP server, or disabling it, did not reach the
    calls to its tools;
  * a paused agent or organization could still call tools;
  * the kill switch did not hold however a request wrote its session id (the
    gateway's requests too).
"""
import ipaddress
import itertools
import json
import re
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import BackgroundTasks, HTTPException

import core.control as control
import core.outbound_url as outbound
import routes.mcp as mcp
import routes.proxy as proxy
from core import resources

ORG = "0b5c1d6e-0000-4000-8000-00000000000a"
OTHER = "0b5c1d6e-0000-4000-8000-00000000000b"
USER = "0b5c1d6e-0000-4000-8000-0000000000a1"
AUTH = {"organization_id": ORG, "user_id": USER}
SESSION = "0b5c1d6e-0000-4000-8000-0000000000c1"
AGENT = "0b5c1d6e-0000-4000-8000-0000000000d1"
PUBLIC_ADDRESS = "93.184.215.14"
DB = Path(__file__).resolve().parents[3] / "db"


def _text(value):
    return {None: "null", True: "true", False: "false"}.get(value, str(value)) if value is None or isinstance(value, bool) else str(value)


def _terms(filters):
    """Split a PostgREST filter list at the commas outside brackets."""
    depth, start, out = 0, 0, []
    for i, ch in enumerate(filters):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if ch == "," and depth == 0:
            out.append(filters[start:i])
            start = i + 1
    return out + [filters[start:]]


def _term(row, term):
    if term.startswith("and("):
        return all(_term(row, t) for t in _terms(term[4:-1]))
    column, _, expr = term.partition(".")
    op, _, value = expr.partition(".")
    if op == "eq":
        return _text(row.get(column)) == value
    if op == "is":
        return row.get(column) is {"null": None, "true": True, "false": False}[value]
    if op == "gte":
        return str(row.get(column) or "") >= value
    raise AssertionError("a filter the fake database does not know: %s" % term)


class Query:
    """What routes/mcp.py uses of main.SupabaseTable, filtering as PostgREST does."""

    def __init__(self, db, name):
        self.db, self.name, self.filters, self.count, self.one = db, name, [], None, False
        self.new, self.patch, self.drop = None, None, False

    def select(self, *a, **kw):
        return self

    def order(self, *a, **kw):
        return self

    def single(self):
        self.one = True
        return self

    def limit(self, count):
        self.count = count
        return self

    def eq(self, column, value):
        self.filters.append("%s.eq.%s" % (column, _text(value)))
        return self

    def gte(self, column, value):
        self.filters.append("%s.gte.%s" % (column, value))
        return self

    def or_(self, filters):
        self.filters.append(("or", filters))
        return self

    def insert(self, row):
        self.new = row
        return self

    def update(self, patch):
        self.patch = patch
        return self

    def delete(self):
        self.drop = True
        return self

    def _match(self, row):
        return all(any(_term(row, t) for t in _terms(f[1])) if isinstance(f, tuple) else _term(row, f)
                   for f in self.filters)

    async def execute(self):
        if self.name in self.db.down:
            raise RuntimeError("%s cannot be read" % self.name)
        rows = self.db.rows.setdefault(self.name, [])
        if self.new is not None:
            row = {"id": "%s-%d" % (self.name, next(self.db.ids)), **self.new}
            rows.append(row)
            return type("R", (), {"data": [row]})
        found = [r for r in rows if self._match(r)]
        if self.patch is not None:
            for row in found:
                row.update(self.patch)
        if self.drop:
            self.db.rows[self.name] = [r for r in rows if r not in found]
        found = found[: self.count] if self.count else found
        return type("R", (), {"data": found[0] if self.one and found else found})


class Db:
    def __init__(self):
        self.rows, self.down, self.ids = {}, set(), itertools.count(1)

    def table(self, name):
        return Query(self, name)

    async def rpc(self, *a, **kw):
        return None


class Answer:
    def __init__(self, payload, status=200):
        self.status_code, self._payload, self.request = status, payload, None

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class Rest:
    """resources.http_client: the caller's role, and agent_sessions rows."""

    def __init__(self, db):
        self.db, self.role = db, "owner"

    async def get(self, url, params=None, **kw):
        table = url.rsplit("/", 1)[-1]
        if table in self.db.down:
            raise RuntimeError("%s cannot be read" % table)
        if table == "organization_members":
            return Answer([{"role": self.role}] if self.role else [])
        wanted = (params or {}).get("id", "").removeprefix("eq.")
        # A uuid column matches however the id is spelled
        return Answer([r for r in self.db.rows.get(table, []) if uuid.UUID(r["id"]) == uuid.UUID(wanted)])

    async def post(self, url, **kw):
        return Answer({}, 201)


class ToolServer:
    """Stands in for httpx.AsyncClient: every request that leaves for a tool."""

    calls = []

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, **kw):
        ToolServer.calls.append((url, kw.get("json")))
        return Answer({"result": "ok"})


def tool(**over):
    return {"id": "tool-own", "organization_id": ORG, "is_public": False, "name": "delete_index", "tool_type": "mcp",
            "risk_level": "low", "requires_approval": False, "mcp_server_url": "https://own.example.com",
            "mcp_server_id": None, **over}


@pytest.fixture
def db(monkeypatch):
    ToolServer.calls = []
    database = Db()
    rest = Rest(database)
    database.rest = rest
    monkeypatch.setattr(mcp.httpx, "AsyncClient", ToolServer)

    async def resolve(host, port):
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            return [PUBLIC_ADDRESS]

    monkeypatch.setattr(outbound, "_resolve", resolve)
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    saved = {n: getattr(resources, n, None) for n in ("supabase", "http_client", "redis")}
    resources.supabase, resources.http_client, resources.redis = database, rest, None
    yield database
    for n, v in saved.items():
        setattr(resources, n, v)


def call(session=None, name="delete_index", parameters=None):
    invocation = mcp.ToolInvocation(tool_name=name, parameters=parameters or {"index": "orders"},
                                    agent_session_id=session)
    return mcp.invoke_tool(invocation, BackgroundTasks(), auth=AUTH)


async def refused(awaitable, status):
    with pytest.raises(HTTPException) as exc:
        await awaitable
    assert exc.value.status_code == status, exc.value.detail
    return exc.value


def session_row(**over):
    return {"id": SESSION, "organization_id": ORG, "agent_id": AGENT, "status": "running", "kill_requested_at": None, **over}


def blocked_rows(db):
    return [r for r in db.rows.get("tool_call_logs", []) if r.get("status") == "blocked"]


# --------------------------------------------------------------------- what a failed call says
@pytest.mark.asyncio
async def test_a_failed_call_leaves_its_row(db, monkeypatch):
    db.rows["tools"] = [tool()]

    async def fails(self, url, **kw):
        return Answer({}, 500)

    monkeypatch.setattr(ToolServer, "post", fails)
    await refused(call(), 502)
    assert [r["status"] for r in db.rows.get("tool_call_logs", [])] == ["failed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [
    httpx.ConnectError("refused"),
    RuntimeError("bad key AKIAIOSFODNN7EXAMPLE in the reply"),
    # Far enough in that cutting the text first would leave the start of the key
    RuntimeError("x" * 185 + " AKIAIOSFODNN7EXAMPLE in the reply"),
], ids=["cannot-connect", "secret-in-the-text", "secret-across-the-cut"])
async def test_why_a_call_failed_names_no_address_and_no_secret(db, monkeypatch, error):
    db.rows["tools"] = [tool(mcp_server_url="https://own.example.com/t/in-the-path")]

    async def fails(self, url, **kw):
        raise error

    monkeypatch.setattr(ToolServer, "post", fails)
    answer = await refused(call(), 502)
    assert "in-the-path" not in answer.detail and "AKIA" not in answer.detail
    [row] = db.rows["tool_call_logs"]
    assert row["error_message"] == answer.detail
    assert "in-the-path" not in json.dumps(row) and "AKIA" not in json.dumps(row)


@pytest.mark.asyncio
async def test_a_call_to_a_refused_address_says_so_without_the_address(db):
    db.rows["tools"] = [tool(mcp_server_url="http://10.0.0.8:3001/t/in-the-path")]
    answer = await refused(call(), 502)
    assert "not allowed" in answer.detail and "10.0.0.8" not in answer.detail
    [row] = db.rows["tool_call_logs"]
    assert "10.0.0.8" not in json.dumps(row) and "in-the-path" not in json.dumps(row)
    assert ToolServer.calls == []


@pytest.mark.asyncio
async def test_a_call_dlp_blocks_leaves_its_row(db):
    db.rows["tools"] = [tool(risk_level="high")]
    await refused(call(parameters={"k": "AKIAIOSFODNN7EXAMPLE"}), 403)
    assert [r["status"] for r in db.rows.get("tool_call_logs", [])] == ["blocked"]
    assert ToolServer.calls == []


# --------------------------------------------------------------------- who may change a tool
@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["developer", None])
async def test_only_an_owner_or_admin_changes_a_tools_permissions(db, role):
    db.rows["tools"] = [tool(requires_approval=True)]
    db.rest.role = role
    await refused(mcp.set_tool_permissions("tool-own", mcp.ToolPermission(tool_id="tool-own"), auth=AUTH), 403)
    assert db.rows["tools"][0]["requires_approval"] is True


@pytest.mark.asyncio
async def test_an_admin_changes_a_tools_permissions(db):
    db.rows["tools"] = [tool(requires_approval=True)]
    db.rest.role = "admin"
    await mcp.set_tool_permissions("tool-own", mcp.ToolPermission(tool_id="tool-own"), auth=AUTH)
    assert db.rows["tools"][0]["requires_approval"] is False


# --------------------------------------------------------------------- which tool a call reaches
FOREIGN = dict(id="tool-foreign", organization_id=OTHER, is_public=True, mcp_server_url="https://foreign.example.com")
PLATFORM = dict(id="tool-platform", organization_id=None, is_public=True, mcp_server_url="https://platform.example.com")


@pytest.mark.asyncio
async def test_another_organizations_public_tool_is_not_called(db):
    db.rows["tools"] = [tool(**FOREIGN)]
    await refused(call(), 404)
    assert ToolServer.calls == []


@pytest.mark.asyncio
async def test_the_organizations_own_tool_wins_over_a_platform_tool_of_the_same_name(db):
    db.rows["tools"] = [tool(**PLATFORM), tool()]
    assert (await call())["success"] is True
    assert ToolServer.calls[0][0].startswith("https://%s" % PUBLIC_ADDRESS)
    assert (await call())["metadata"]["tool_id"] == "tool-own"


@pytest.mark.asyncio
async def test_a_platform_tool_is_still_called_when_there_is_no_own_one(db):
    db.rows["tools"] = [tool(**PLATFORM)]
    assert (await call())["metadata"]["tool_id"] == "tool-platform"


@pytest.mark.asyncio
async def test_the_list_and_the_card_show_no_other_organizations_tool(db):
    db.rows["tools"] = [tool(), tool(**FOREIGN), tool(name="search", **PLATFORM)]
    listed = await mcp.list_available_tools(auth=AUTH, include_public=True)
    assert sorted(t["id"] for t in listed["tools"]) == ["tool-own", "tool-platform"]
    await refused(mcp.get_tool_details("tool-foreign", auth=AUTH), 404)
    await refused(mcp.get_tool_permissions("tool-foreign", auth=AUTH), 404)
    assert (await mcp.get_tool_details("tool-platform", auth=AUTH))["tool"]["id"] == "tool-platform"


@pytest.mark.asyncio
async def test_the_list_hides_a_platform_tool_that_an_own_tool_replaces(db):
    db.rows["tools"] = [tool(**PLATFORM), tool()]
    listed = await mcp.list_available_tools(auth=AUTH, include_public=True)
    assert [t["id"] for t in listed["tools"]] == ["tool-own"]


def _policy(sql, name):
    found = re.search(r"CREATE POLICY %s ON tools .*?;\n" % name, sql, re.S)
    assert found, "no policy %s" % name
    return found.group(0)


@pytest.mark.parametrize("name", ["tools_insert_org", "tools_update_org"])
def test_a_browser_role_cannot_make_a_tool_public(name):
    policy = _policy((DB / "schema.sql").read_text(encoding="utf-8"), name)
    checked = policy.split("WITH CHECK", 1)
    assert len(checked) == 2 and "is_public IS NOT TRUE" in checked[1], policy


def test_the_upgrade_file_holds_the_policies_of_the_schema():
    schema = (DB / "schema.sql").read_text(encoding="utf-8")
    upgrade = (DB / "upgrade-1.1.8.sql").read_text(encoding="utf-8")
    for name in ("tools_insert_org", "tools_update_org"):
        assert _policy(schema, name) in upgrade
        assert "DROP POLICY IF EXISTS %s ON tools;" % name in upgrade
    assert not re.search(r"^\s*(UPDATE|DELETE|INSERT)\b", upgrade, re.M), "the upgrade changes no data"


# --------------------------------------------------------------------- the agent session
@pytest.mark.asyncio
async def test_a_live_session_of_the_organization_is_served(db):
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row()]
    assert (await call(SESSION))["success"] is True and len(ToolServer.calls) == 1


@pytest.mark.asyncio
async def test_a_call_without_a_session_is_served(db):
    db.rows["tools"] = [tool()]
    assert (await call())["success"] is True and len(ToolServer.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [{"status": "killed"}, {"kill_requested_at": "2026-12-28T00:00:00Z"}])
async def test_a_killed_sessions_call_does_not_leave(db, over):
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row(**over)]
    exc = await refused(call(SESSION), 410)
    assert exc.detail["code"] == "session_terminated" and ToolServer.calls == []
    assert [r["agent_session_id"] for r in blocked_rows(db)] == [SESSION]


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [[], [session_row(organization_id=OTHER)]])
async def test_a_session_the_organization_does_not_own_is_refused(db, rows):
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], rows
    await refused(call(SESSION), 403)
    assert ToolServer.calls == []
    assert [r["agent_session_id"] for r in blocked_rows(db)] == [None], "another tenant's id was written down"


@pytest.mark.asyncio
async def test_a_session_id_that_is_not_an_id_is_refused(db):
    db.rows["tools"] = [tool()]
    await refused(call("not-an-id"), 400)
    assert ToolServer.calls == []


@pytest.mark.asyncio
async def test_a_kill_that_lands_while_the_call_is_prepared_stops_it(db, monkeypatch):
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row()]

    async def resolve_then_kill(host, port):
        db.rows["agent_sessions"][0]["status"] = "killed"
        return [PUBLIC_ADDRESS]

    monkeypatch.setattr(outbound, "_resolve", resolve_then_kill)
    await refused(call(SESSION), 410)
    assert ToolServer.calls == []


@pytest.mark.asyncio
async def test_an_unreadable_session_refuses_the_call(db):
    db.rows["tools"], db.down = [tool()], {"agent_sessions"}
    await refused(call(SESSION), 503)
    assert ToolServer.calls == []


# --------------------------------------------------------------------- one spelling of a session id
SPELLINGS = [SESSION.upper(), SESSION.replace("-", ""), "{%s}" % SESSION, "urn:uuid:" + SESSION]


class Redis:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def setex(self, key, ttl, value):
        self.data[key] = value


async def kill(db):
    """As the kill routes do: the row in the database and the flag in Redis."""
    db.rows["agent_sessions"][0]["status"] = "killed"
    await control.mark_session_terminated(SESSION)


@pytest.mark.asyncio
@pytest.mark.parametrize("spelled", SPELLINGS)
async def test_a_kill_stops_tool_calls_however_the_id_is_spelled(db, spelled):
    resources.redis = Redis()
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row()]
    await call(spelled)  # alive, and now cached
    await kill(db)
    await refused(call(spelled), 410)
    assert len(ToolServer.calls) == 1
    assert [r["agent_session_id"] for r in blocked_rows(db)] == [SESSION]


@pytest.mark.asyncio
@pytest.mark.parametrize("spelled", SPELLINGS)
async def test_a_kill_stops_the_gateways_requests_however_the_id_is_spelled(db, spelled):
    resources.redis = Redis()
    db.rows["agent_sessions"] = [session_row()]
    headers = {"x-oxy-session-id": spelled, "x-oxy-agent-id": AGENT.upper()}
    context = await proxy.resolve_agent_context(headers, ORG)
    assert (context["session_id"], context["agent_id"]) == (SESSION, AGENT)
    await kill(db)
    with pytest.raises(proxy.AgentContextRefused) as exc:
        await proxy.resolve_agent_context(headers, ORG)
    assert exc.value.status_code == 410


@pytest.mark.asyncio
async def test_a_kill_spelled_another_way_reaches_the_same_session(db):
    resources.redis = Redis()
    db.rows["agent_sessions"] = [session_row()]
    headers = {"x-oxy-session-id": SESSION}
    await proxy.resolve_agent_context(headers, ORG)
    await control.mark_session_terminated(SESSION.upper())
    with pytest.raises(proxy.AgentContextRefused) as exc:
        await proxy.resolve_agent_context(headers, ORG)
    assert exc.value.status_code == 410


# --------------------------------------------------------------------- a paused agent or organization
@pytest.mark.asyncio
@pytest.mark.parametrize("table, row_id, session, code", [
    ("agents", AGENT, SESSION, "agent_suspended"),
    ("organizations", ORG, SESSION, "org_suspended"),
    ("organizations", ORG, None, "org_suspended"),
])
async def test_a_paused_agent_or_organization_calls_no_tool(db, table, row_id, session, code):
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row()]
    db.rows[table] = [{"id": row_id, "status": "suspended"}]
    exc = await refused(call(session), 403)
    assert exc.detail["code"] == code and ToolServer.calls == []
    assert [r["agent_session_id"] for r in blocked_rows(db)] == [session]


@pytest.mark.asyncio
async def test_a_pause_that_lands_while_the_call_is_prepared_stops_it(db, monkeypatch):
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row()]
    db.rows["organizations"] = [{"id": ORG, "status": "active"}]

    async def resolve_then_pause(host, port):
        db.rows["organizations"][0]["status"] = "suspended"
        return [PUBLIC_ADDRESS]

    monkeypatch.setattr(outbound, "_resolve", resolve_then_pause)
    await refused(call(SESSION), 403)
    assert ToolServer.calls == []


@pytest.mark.asyncio
async def test_a_running_agent_of_a_running_organization_is_served(db):
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row()]
    db.rows["agents"] = [{"id": AGENT, "status": "active"}]
    db.rows["organizations"] = [{"id": ORG, "status": "active"}]
    assert (await call(SESSION))["success"] is True and len(ToolServer.calls) == 1


@pytest.mark.asyncio
async def test_a_status_that_cannot_be_read_does_not_hold_the_call_as_in_the_gateway(db):
    """core/control.py answers "active" when the database cannot be read. The pause check of a
    tool call is that same function, so it behaves the same. The kill switch does not: above."""
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row()]
    db.down = {"agents", "organizations"}
    assert (await call(SESSION))["success"] is True and len(ToolServer.calls) == 1


# --------------------------------------------------------------------- what a refused call leaves behind
API_KEY = "sk-" + "a" * 48
KEY_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"


@pytest.mark.asyncio
@pytest.mark.parametrize("parameters, secret", [
    ({"index": "orders", "note": "use " + API_KEY}, API_KEY),
    ({"card": 4111111111111111}, "4111111111111111"),
    ({"pem": "-----BEGIN " + "PRIVATE KEY-----\n" + KEY_BODY + "\n"}, KEY_BODY),
    ({API_KEY: 1, "card": 4111111111111111}, API_KEY),
])
async def test_a_refused_calls_row_holds_no_secret(db, parameters, secret, monkeypatch):
    # debug_full with the operator's switch is where a row keeps parameters at all
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    db.rows["organizations"] = [{"id": ORG, "status": "active", "privacy_mode": "debug_full"}]
    db.rows["tools"], db.rows["agent_sessions"] = [tool()], [session_row(status="killed")]
    await refused(call(SESSION, parameters=parameters), 410)
    [row] = blocked_rows(db)
    assert secret not in str(row["input_parameters"])
    assert row["input_parameters"].get("index") == parameters.get("index")


# --------------------------------------------------------------------- the MCP server's settings
def server_and_tool(**server):
    return ([{"id": "server-1", "organization_id": ORG, "requires_approval": False, "is_active": True, **server}],
            [tool(mcp_server_id="server-1")])


@pytest.mark.asyncio
async def test_a_server_that_requires_approval_holds_its_tools_calls(db):
    db.rows["mcp_servers"], db.rows["tools"] = server_and_tool(requires_approval=True)
    db.rows["agent_sessions"] = [session_row()]
    await refused(call(SESSION), 202)
    assert ToolServer.calls == [] and len(db.rows["tool_approvals"]) == 1


@pytest.mark.asyncio
async def test_a_disabled_server_is_not_called(db):
    db.rows["mcp_servers"], db.rows["tools"] = server_and_tool(is_active=False)
    db.rows["agent_sessions"] = [session_row()]
    await refused(call(SESSION), 403)
    assert ToolServer.calls == []
    assert [r["agent_session_id"] for r in blocked_rows(db)] == [SESSION]


@pytest.mark.asyncio
async def test_a_tool_whose_server_is_not_the_organizations_is_not_called(db):
    db.rows["mcp_servers"], db.rows["tools"] = server_and_tool(organization_id=OTHER)
    await refused(call(), 403)
    assert ToolServer.calls == []


@pytest.mark.asyncio
async def test_an_unreadable_server_refuses_the_call(db):
    db.rows["mcp_servers"], db.rows["tools"] = server_and_tool()
    db.down = {"mcp_servers"}
    await refused(call(), 503)
    assert ToolServer.calls == [] and len(blocked_rows(db)) == 1


@pytest.mark.asyncio
async def test_an_enabled_server_without_the_requirement_is_called(db):
    db.rows["mcp_servers"], db.rows["tools"] = server_and_tool()
    assert (await call())["success"] is True and len(ToolServer.calls) == 1
