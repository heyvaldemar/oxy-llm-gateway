"""The MCP routes send requests only where an MCP server may be.

Up to 1.1.0:
  * POST /v1/mcp/servers fetched <server_url>/mcp/tools for any URL an
    organization member sent: the engine's own Redis, PostgREST and GoTrue, the
    cloud's metadata service, any address of the stack's network (CodeQL
    py/partial-ssrf). Its docstring said only owners and admins register servers;
    nothing checked it.
  * POST /v1/mcp/invoke posted to the stored URL with no check at all, so a URL
    stored before the check, or a name that resolves elsewhere since, reached
    inside too.
Now both go through core/outbound_url.py and a server is registered, changed or
deleted only by an owner or admin.
"""
import ipaddress

import pytest
from fastapi import BackgroundTasks, HTTPException

import core.outbound_url as outbound
import routes.mcp as mcp
from core import resources

ORG = "0b5c1d6e-0000-4000-8000-000000000001"
AUTH = {"organization_id": ORG, "user_id": "0b5c1d6e-0000-4000-8000-0000000000u1"}
PUBLIC = "93.184.215.14"


class Recorder:
    """Stands in for httpx.AsyncClient and records every request the route makes."""

    calls = []

    def __init__(self, *a, **kw):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kw):
        Recorder.calls.append(("GET", url, kw))
        return Answer(200, {"tools": [{"name": "search", "description": "find things"}]})

    async def post(self, url, **kw):
        Recorder.calls.append(("POST", url, kw))
        return Answer(200, {"result": "ok"})


class Answer:
    def __init__(self, status, payload):
        self.status_code, self._payload, self.request = status, payload, None

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class Query:
    def __init__(self, db, name):
        self.db, self.name, self.insert_row = db, name, None

    def insert(self, row):
        self.insert_row = row
        return self

    def select(self, *a, **kw):
        return self

    def eq(self, *a):
        return self

    def or_(self, *a):
        return self

    def limit(self, *a):
        return self

    async def execute(self):
        if self.insert_row is not None:
            self.db.inserted.setdefault(self.name, []).append(self.insert_row)
            return type("R", (), {"data": [{"id": "server-a", **self.insert_row}]})
        return type("R", (), {"data": list(self.db.rows.get(self.name, []))})


class Db:
    def __init__(self, rows=None):
        self.rows, self.inserted = rows or {}, {}

    def table(self, name):
        return Query(self, name)

    def rpc(self, *a, **kw):
        return Query(self, "_rpc")


class Roles:
    """resources.http_client for require_org_admin: the caller's role in the organization."""

    def __init__(self, role):
        self.role = role

    async def get(self, url, **kw):
        return Answer(200, [{"role": self.role}] if self.role else [])


@pytest.fixture
def env(monkeypatch):
    Recorder.calls = []
    monkeypatch.setattr(mcp.httpx, "AsyncClient", Recorder)
    names = {"tools.example.com": [PUBLIC], "redis": ["172.18.0.5"], "mcp-tools": ["172.18.0.9"]}

    async def resolve(host, port):
        try:
            return [str(ipaddress.ip_address(host))]  # a literal resolves to itself
        except ValueError:
            pass
        if host not in names:
            raise OSError("no such host")
        return names[host]

    monkeypatch.setattr(outbound, "_resolve", resolve)
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    saved = {n: getattr(resources, n, None) for n in ("supabase", "http_client")}
    resources.supabase = Db()
    resources.http_client = Roles("owner")
    yield monkeypatch
    for n, v in saved.items():
        setattr(resources, n, v)


def registration(url):
    return mcp.MCPServerRegistration(name="tools", description="a server of tools", server_url=url)


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["http://redis:6379", "http://127.0.0.1:8000", "http://169.254.169.254",
                                 "http://[::1]:3000", "http://10.0.0.8:3001"])
async def test_registering_a_server_inside_the_stack_is_refused_before_any_request(env, url):
    with pytest.raises(HTTPException) as exc:
        await mcp.register_mcp_server(registration(url), BackgroundTasks(), auth=AUTH)
    assert exc.value.status_code == 400 and "not allowed" in exc.value.detail
    assert Recorder.calls == [], "the engine sent a request to %s" % url
    assert not resources.supabase.inserted, "a refused server was stored"


@pytest.mark.asyncio
@pytest.mark.parametrize("url,address", [("http://redis:6379", "172.18.0.5"), ("http://10.0.0.8:3001", "10.0.0.8")])
async def test_the_refusal_says_how_to_allow_the_server_and_the_log_alone_keeps_the_address(env, url, address):
    logged = []

    class Log:
        def warning(self, event, **kw):
            logged.append(kw.get("reason", ""))

        def info(self, event, **kw):
            pass

    env.setattr(mcp, "log", Log())
    with pytest.raises(HTTPException) as exc:
        await mcp.register_mcp_server(registration(url), BackgroundTasks(), auth=AUTH)
    assert address not in exc.value.detail and "MCP_ALLOWED_HOSTS" in exc.value.detail
    assert address in logged[0]


@pytest.mark.asyncio
async def test_a_failed_discovery_repeats_no_secret_from_the_errors_text(env):
    async def fails(self, url, **kw):
        # Far enough in that cutting the text first would leave the start of the key
        raise RuntimeError("x" * 85 + " AKIAIOSFODNN7EXAMPLE in the reply")

    logged = []

    class Log:
        def error(self, event, **kw):
            logged.append(kw.get("error", ""))

        def info(self, event, **kw):
            pass

    env.setattr(Recorder, "get", fails)
    env.setattr(mcp, "log", Log())
    with pytest.raises(HTTPException) as exc:
        await mcp.register_mcp_server(registration("https://tools.example.com"), BackgroundTasks(), auth=AUTH)
    assert exc.value.status_code == 400 and "AKIA" not in exc.value.detail
    assert logged and "AKIA" not in logged[0]
    assert not resources.supabase.inserted


@pytest.mark.asyncio
async def test_a_public_server_is_fetched_at_the_address_that_was_checked(env):
    out = await mcp.register_mcp_server(registration("https://tools.example.com"), BackgroundTasks(), auth=AUTH)
    assert out["success"] is True and out["tools"] == ["search"]
    method, url, kw = Recorder.calls[0]
    assert (method, url) == ("GET", "https://%s:443/mcp/tools" % PUBLIC)
    assert kw["headers"]["Host"] == "tools.example.com" and kw["extensions"] == {"sni_hostname": "tools.example.com"}
    assert kw["follow_redirects"] is False


@pytest.mark.asyncio
async def test_the_operator_lets_a_server_on_its_own_network_in(env):
    env.setenv("MCP_ALLOWED_HOSTS", "mcp-tools:3001")
    out = await mcp.register_mcp_server(registration("http://mcp-tools:3001"), BackgroundTasks(), auth=AUTH)
    assert out["success"] is True
    assert Recorder.calls[0][1] == "http://172.18.0.9:3001/mcp/tools"


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["developer", "viewer", None])
async def test_only_an_owner_or_admin_registers_changes_or_deletes_a_server(env, role):
    resources.http_client = Roles(role)
    with pytest.raises(HTTPException) as exc:
        await mcp.register_mcp_server(registration("https://tools.example.com"), BackgroundTasks(), auth=AUTH)
    assert exc.value.status_code == 403 and Recorder.calls == []
    with pytest.raises(HTTPException) as exc:
        await mcp.update_mcp_server("server-a", mcp.MCPServerUpdate(name="renamed"), auth=AUTH)
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        await mcp.delete_mcp_server("server-a", auth=AUTH)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_a_stored_url_inside_the_stack_is_refused_at_every_call(env):
    tool = {"id": "tool-1", "name": "search", "tool_type": "mcp", "risk_level": "low", "requires_approval": False,
            "mcp_server_url": "http://redis:6379"}
    resources.supabase = Db({"tools": [tool]})
    invocation = mcp.ToolInvocation(tool_name="search", parameters={"q": "x"})
    with pytest.raises(HTTPException) as exc:
        await mcp.invoke_tool(invocation, BackgroundTasks(), auth=AUTH)
    assert exc.value.status_code == 502 and "not allowed" in exc.value.detail
    assert Recorder.calls == [], "the engine posted to a stored internal URL"

    tool["mcp_server_url"] = "https://tools.example.com"
    out = await mcp.invoke_tool(invocation, BackgroundTasks(), auth=AUTH)
    assert out["success"] is True
    assert Recorder.calls[0][:2] == ("POST", "https://%s:443/mcp/call" % PUBLIC)
