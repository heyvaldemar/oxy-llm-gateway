#!/usr/bin/env python3
"""
Each proof, shown the violation it exists for.

For every proof in run_proofs.py this plants the bug it is meant to catch in
the engine's source (bind-mounted, so a restart picks it up) or in the live
database, runs that proof and requires it to FAIL, then restores everything.
A proof that still holds with its violation planted proves nothing, and this
script exits non-zero.

A plant has one of three outcomes. CAUGHT: the proof ran to its verdict and
failed. MISSED: it held. UNFINISHED: it raised before its verdict, so nothing is
shown either way; the script exits non-zero and prints the end of the proof's
stderr. A plant whose bug is meant to stop a proof at one step says so, with
"stops_at" and a part of that step's error.

  budget        reservation becomes read, wait, write (not atomic)
  budget_ledger the old ledger: the budget worker moves the spend counter out of
                Redis each cycle and a missing counter reads as zero
  budget_size   the reservation ignores the request's size and its output limit
  dlp           the DLP scan reports nothing
  dlp_body      the DLP scan reads a message's text alone, as up to 1.1.12
  dlp_email     the email pattern is the unbounded one again (quadratic on '%' * n)
  dlp_jwt       the JWT pattern may start inside a base64url run again ('eyJ' * n)
  dlp_stream_tool  the arguments of a streamed tool call are not scanned
  dlp_model_name  a model name goes into the audit row as the caller wrote it
  kill          the gateway ignores a session's kill state
  kill_record   a killed session's row loses who, when and why
  local_key     a local model needs a provider key again (400, never served)
  provider_error_row  the row and the refund of a request the provider could not serve are
                queued as a background task before the error is raised, where FastAPI drops
                them (1.1.3's order): no row, and the reservation stays counted as spent
  provider_key  the Gemini adapter sends the key of whichever organization's provider was built
                last (1.1.1's process-wide setting): concurrent organizations cross
  local_price   a local model's price is ignored: no budget ever caps it
  mcp_ssrf      every address counts as public: an MCP server inside the stack is fetched
  mcp_call      a tool call trusts the URL stored with the tool
  mcp_roles     any member changes a tool's permissions
  mcp_shadow    a tool name reaches any public tool, another organization's included
  mcp_public    a browser role may mark its organization's tool public (1.1.7's policies)
  mcp_session   a tool call does not look at the agent session
  mcp_server    a tool call does not read its MCP server's requirement or switch
  approval_skip       a call that needs a person is sent without one
  approval_other_org  the decider's role is read in whichever organization gives the most
  approval_role       any member of the organization decides
  approval_own        the person who made the call decides it
  approval_key        an API key passes for a signed-in person
  approval_write      a browser role may write the approvals table
  approval_reuse      an approval is not spent by the call it releases
  approval_changed    an approval releases a call with other parameters
  approval_rejected   a rejection is forgotten: the same call is asked again
  approval_expiry     an approval does not expire
  approval_server     a disabled server does not stop an approved call
  approval_kill       a killed session's approved call runs
  approval_limit      a session may queue any number of requests
  approval_record     the call's row does not name who approved it
  approval_trigger    a requirement changed around the engine leaves no record
  toolanswers_shape   only a tool's answer that is an object is cleaned
  toolanswers_key     only the key block is replaced, not the value that holds it
  toolanswers_escape  a key after a JSON escape is taken for the tail of a word
  toolanswers_arguments  a secret in a tool call's arguments is found and returned
  tenancy       agent and session headers are not checked against the key's organization
  revoke        revoking a key leaves its cached record in Redis
  failclosed    with Redis down, the budget check and the kill check fail open
  surface_later a function made after the schema ran is executable by PUBLIC again
                (the global default privilege is back)
  decrypt_check the provider-key function checks neither its caller nor its organization
  prepared_statements PostgREST's prepared statements are on again (its default)
  surface       browser roles may execute every function; webhooks loses RLS;
                a policy lets anyone insert into sso_audit_log
  keys          the Redis cache is named by the raw API key
  vault_iv      the vault encrypts as 1.1.0 did: AES-CBC, one all-zero IV, no integrity
  audit         request_logs rows are never written
  audit_revoke  the dashboard's revoke deletes the key and request_logs.api_key_id
                cascades: the key's audit rows go with it (1.0.2 and before)
  audit_429     a request refused by the burst limit gets no audit row
  audit_minute  a request refused by the per-minute limit gets no audit row
  audit_stream  a stream that does not reach its end has no row and keeps its reservation

Run against a stack started with proofs/docker-compose.proofs.yml. The compose
command is taken from OXY_COMPOSE (default: the two files from the repo root).

  python3 proofs/plant_violations.py [--only budget,dlp,...]
"""

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import run_proofs  # for redact: the stderr of a run is printed and kept

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "packages" / "engine"
COMPOSE = shlex.split(os.getenv("OXY_COMPOSE", "docker compose -f docker-compose.yml -f proofs/docker-compose.proofs.yml"))

RESERVE_CALL = (
    "                result = await self._reserve_script(\n"
    "                    keys=[budget_key, credits_key],\n"
    "                    args=[str(amount), str(budget_limit), organization_id]\n"
    "                )\n"
)
NON_ATOMIC_RESERVE = '''                # PLANTED VIOLATION (proofs/plant_violations.py): read, wait, write.
                raw = await self.redis.get(budget_key)
                current = Decimal(str(raw or "0"))
                import asyncio as _asyncio
                await _asyncio.sleep(0.05)
                if current + amount > budget_limit:
                    result = ["BUDGET_EXCEEDED", str(current), str(current), str(budget_limit), "0"]
                else:
                    await self.redis.set(budget_key, str(current + amount))
                    result = ["OK", str(current + amount), str(current), str(budget_limit), "0"]
'''
SEED_CHECK = (
    "if redis.call('EXISTS', budget_key) == 0 then\n"
    "    return {'SEED_REQUIRED', '0', '0', tostring(budget_limit), '0'}\n"
    "end\n"
)

COMPAT = (ROOT / "db" / "supabase-compat.sql").read_text()
SCHEMA = (ROOT / "db" / "schema.sql").read_text()


def _statement(start, end, text=None):
    text = COMPAT if text is None else text
    i = text.index(start)
    return text[i:text.index(end, i) + len(end)]


# The provider-key function as shipped, and as 1.1.6 had it (two arguments here, so the same
# calls reach it): no check of the caller's role, none of the organization.
DECRYPT_NOW = _statement("CREATE OR REPLACE FUNCTION fn_decrypt_provider_key(", "$$;", SCHEMA)
DECRYPT_UNCHECKED = (
    "CREATE OR REPLACE FUNCTION fn_decrypt_provider_key(p_secret_id UUID, p_organization_id UUID) "
    "RETURNS JSON LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, vault, extensions, temp AS $$ "
    "DECLARE v_secret TEXT; BEGIN "
    "SELECT decrypted_secret INTO v_secret FROM vault.decrypted_secrets WHERE id = p_secret_id; "
    "IF v_secret IS NULL THEN SELECT decrypted_secret INTO v_secret FROM vault.decrypted_secrets "
    "WHERE name LIKE '%' || p_secret_id::text || '%'; END IF; "
    "IF v_secret IS NULL THEN RAISE EXCEPTION 'Secret not found: %', p_secret_id; END IF; "
    "RETURN json_build_object('decrypted_secret', v_secret); END; $$;"
)
assert "p_organization_id" in DECRYPT_NOW and "service_role" in DECRYPT_NOW, "the provider-key plant's anchors moved"


# The vault as shipped, and as 1.1.0 had it: put back exactly what the file says afterwards.
VAULT_NOW = (_statement("CREATE OR REPLACE FUNCTION vault.create_secret(", "$$;") + "\n"
             + _statement("CREATE OR REPLACE VIEW vault.decrypted_secrets", "FROM vault.secrets;"))
VAULT_OLD = (VAULT_NOW.replace("pgp_sym_encrypt(new_secret, vault._passphrase(), 'cipher-algo=aes256')",
                               "encrypt(new_secret::BYTEA, vault._key(), 'aes')")
             .replace("pgp_sym_decrypt(secret, vault._passphrase())",
                      "convert_from(decrypt(secret, vault._key(), 'aes'), 'utf8')"))
assert VAULT_OLD.count("'aes'") == VAULT_NOW.count("'aes'") + 2, "the vault plant's anchors moved"

# The two policies on tools as shipped, and as 1.1.7 had them: a browser role may mark a row public.
TOOL_POLICIES = [_statement("CREATE POLICY %s ON tools " % n, "\n);", SCHEMA) for n in ("tools_insert_org", "tools_update_org")]
assert all("is_public IS NOT TRUE" in p for p in TOOL_POLICIES), "the public-tool plant's anchors moved"


def _policies(texts):
    return " ".join("DROP POLICY %s ON tools; %s" % (p.split()[2], p) for p in texts)


# The two approval functions as shipped. A plant replaces one rule and puts the file's back.
CLAIM = _statement("CREATE OR REPLACE FUNCTION public.fn_claim_tool_approval(", "$$;", SCHEMA)
DECIDE = _statement("CREATE OR REPLACE FUNCTION public.fn_decide_tool_approval(", "$$;", SCHEMA)
REQUIREMENT_TRIGGER = _statement("CREATE TRIGGER trg_tools_approval_requirement", ";", SCHEMA)


def _without(statement, *rules):
    """(plant, undo): the function with each (old, new) rule replaced, and as shipped."""
    planted = statement
    for old, new in rules:
        assert planted.count(old) == 1, "an approval plant's anchor moved: %s" % old
        planted = planted.replace(old, new)
    return planted, statement


# name: proof that must fail, proofs to run, source edits (file, old, new), SQL (plant, undo), services to restart,
# a compose file to lay over the stack's (PostgREST is recreated with it, and again without it afterwards)
TOOL_LOG_RULE = "    if privacy_mode != \"debug_full\" or not _debug_full_allowed_env():\n"
CACHE_RULE = "    response_cache = resources.response_cache if keeps_answers else None\n"


def _raw_row(arguments):
    """A tool_call_logs row written past the one writer, arguments as they came."""
    return ("await resources.supabase.table(\"tool_call_logs\").insert({\"organization_id\": organization_id, "
            "\"tool_name\": \"planted\", \"input_parameters\": %s, \"status\": \"success\"}).execute()"
            "  # PLANTED VIOLATION\n" % arguments)


PLANTS = {
    "budget": {
        "proof": "budget", "run": "budget",
        "edits": [("core/budget.py", RESERVE_CALL, NON_ATOMIC_RESERVE)],
    },
    "budget_ledger": {
        "proof": "budget", "run": "budget",
        "edits": [("workers/budget_worker.py",
                   "                        spend = await redis_client.get(key)\n",
                   "                        spend = await redis_client.getdel(key)  # PLANTED VIOLATION\n"),
                  ("core/budget.py", SEED_CHECK, "-- PLANTED VIOLATION: a missing counter reads as zero\n")],
        "restart": ["engine", "worker-budget"],
    },
    "budget_size": {
        "proof": "budget", "run": "budget",
        "edits": [("routes/proxy.py",
                   "    input_tokens, output_tokens = reserved_tokens(provider, model, body)\n",
                   "    input_tokens, output_tokens = 1500, 2000  # PLANTED VIOLATION: the request's size is ignored\n")],
    },
    "dlp": {
        "proof": "dlp", "run": "dlp",
        "edits": [("routes/proxy.py",
                   "    dlp_result = scan_request_for_secrets(messages, body_dict)\n",
                   "    dlp_result = {\"threat_detected\": False, \"threat_type\": \"none\", \"threat_count\": 0, \"details\": []}  # PLANTED VIOLATION\n")],
    },
    "dlp_body": {
        "proof": "dlp", "run": "dlp",
        "edits": [("routes/proxy.py",
                   "    dlp_result = scan_request_for_secrets(messages, body_dict)\n",
                   "    dlp_result = scan_for_secrets(messages)  # PLANTED VIOLATION: only a message's text is read\n")],
    },
    "dlp_stream_tool": {
        "proof": "dlp", "run": "dlp",
        "edits": [("routes/proxy.py",
                   '                for call in [c for same in seen["calls"].values() for c in same]:\n',
                   '                for call in []:  # PLANTED VIOLATION: a streamed tool call is not scanned\n')],
    },
    "dlp_model_name": {
        "proof": "dlp", "run": "dlp",
        "edits": [("routes/proxy.py",
                   '    model = cleaned or "unknown"\n',
                   '    model = model  # PLANTED VIOLATION: the name is used as the caller wrote it\n'),
                  ("core/costs.py",
                   '        "model": model_for_row(model),\n',
                   '        "model": model,  # PLANTED VIOLATION\n')],
    },
    "dlp_email": {
        "proof": "dlp", "run": "dlp",
        "edits": [("core.py",
                   'EMAIL_PATTERN = r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\\.[A-Za-z]{2,63}"\n',
                   'EMAIL_PATTERN = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}"  # PLANTED VIOLATION\n')],
    },
    "dlp_jwt": {
        "proof": "dlp", "run": "dlp",
        "edits": [("core.py",
                   "    \"jwt\": r'(?<![a-zA-Z0-9_-])(?=[a-zA-Z0-9_-]*?eyJ[a-zA-Z0-9_-]{10})[a-zA-Z0-9_-]+\\.",
                   "    \"jwt\": r'eyJ[a-zA-Z0-9_-]{10,}\\.")],  # PLANTED VIOLATION: the 1.1.0 pattern
    },
    "kill": {
        "proof": "kill", "run": "kill",
        "edits": [("routes/proxy.py",
                   "        terminated = bool(row.get(\"terminated\"))\n",
                   "        terminated = False  # PLANTED VIOLATION: the kill state is ignored\n"),
                  ("routes/proxy.py",
                   "        if not terminated and not finished:\n            try:\n                terminated = await is_session_terminated(session_id)\n",
                   "        if False:\n            try:\n                terminated = await is_session_terminated(session_id)\n")],
    },
    "kill_record": {
        "proof": "kill", "run": "kill",
        "sql": ("CREATE FUNCTION planted_forget_kill() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN NEW.kill_requested_at := NULL; NEW.kill_requested_by := NULL; NEW.kill_reason := NULL; RETURN NEW; END $$; "
                "CREATE TRIGGER planted_forget_kill BEFORE UPDATE ON agent_sessions "
                "FOR EACH ROW EXECUTE FUNCTION planted_forget_kill();",
                "DROP TRIGGER IF EXISTS planted_forget_kill ON agent_sessions; DROP FUNCTION IF EXISTS planted_forget_kill();"),
        "edits": [],
    },
    "local_key": {
        "proof": "local", "run": "local",
        "edits": [("routes/proxy.py",
                   "    except ProviderNotConfigured:\n        if provider_name in LOCAL_PROVIDERS:\n",
                   "    except ProviderNotConfigured:\n        if False:  # PLANTED VIOLATION: a local model needs a provider key again\n")],
    },
    "spare_key": {
        "proof": "keyrights", "run": "keyrights",
        "edits": [("routes/api_keys_v1.py",
                   "person_dependency = build_person_dependency(lambda: get_user_and_key_from_api_key)\n",
                   "from dependencies import build_api_key_dependency\nperson_dependency = build_api_key_dependency(lambda: get_user_and_key_from_api_key, allow_session=True)  # PLANTED VIOLATION: a key makes keys again\n")],
    },
    "pause_lift": {
        "proof": "keyrights", "run": "keyrights",
        "edits": [("routes/guardrails.py",
                   "person_dependency = build_person_dependency(lambda: get_user_and_key_from_api_key)\n",
                   "person_dependency = api_key_dependency  # PLANTED VIOLATION: a key lifts the pause again\n")],
    },
    "developer_key": {
        "proof": "keyrights", "run": "keyrights",
        "edits": [("routes/api_keys_v1.py",
                   "    key_data: CacheData = Depends(person_dependency),\n):\n    await require_org_admin(key_data)\n",
                   "    key_data: CacheData = Depends(person_dependency),\n):\n    pass  # PLANTED VIOLATION: any member issues a key\n")],
    },
    "shared_key": {
        "proof": "sharedkeys", "run": "sharedkeys",
        "edits": [("routes/proxy.py",
                   "    if env_fallback_key and not may_use_shared_keys(organization_id):\n",
                   "    if False:  # PLANTED VIOLATION: the operator's key serves every organization\n")],
    },
    "timeout_refund": {
        "proof": "providererrors", "run": "providererrors",
        "edits": [("core/provider_failure.py",
                   "    if error is None:  # refused before any provider was asked\n",
                   "    if True:  # PLANTED VIOLATION: every failure gives the reservation back\n")],
    },
    "provider_error_row": {
        "proof": "providererrors", "run": "providererrors",
        "edits": [("routes/proxy.py",
                   "        await log_request(\n            key_data[\"user_id\"]",
                   "        BackgroundTasks().add_task(log_request,  # PLANTED VIOLATION: queued where a raise drops it\n            key_data[\"user_id\"]")],
    },
    "provider_key": {
        "proof": "providerkeys", "run": "providerkeys",
        "edits": [("providers/google_provider.py",
                   "log = structlog.get_logger()\n",
                   "log = structlog.get_logger()\n_PLANTED_PROCESS_KEY = None  # PLANTED VIOLATION: a setting of the whole process, as genai.configure was\n"),
                  ("providers/google_provider.py",
                   "        self.api_key = api_key\n        self.log = log.bind(provider=\"google\")\n",
                   "        self.api_key = api_key\n        global _PLANTED_PROCESS_KEY\n        _PLANTED_PROCESS_KEY = api_key  # PLANTED VIOLATION\n        self.log = log.bind(provider=\"google\")\n"),
                  ("providers/google_provider.py",
                   "            \"x-goog-api-key\": self.api_key,\n",
                   "            \"x-goog-api-key\": _PLANTED_PROCESS_KEY or self.api_key,  # PLANTED VIOLATION: whoever configured last\n"),
                  # The SDK read its setting later, in a worker thread, after other requests had been served in
                  # between: the request path awaits (the response cache) before the call goes out.
                  ("providers/google_provider.py",
                   "        url = self._model_url(model, \"generateContent\")\n",
                   "        await __import__(\"asyncio\").sleep(0.005)  # PLANTED VIOLATION: the key is read after other requests ran\n"
                   "        url = self._model_url(model, \"generateContent\")\n")],
    },
    "local_price": {
        "proof": "local", "run": "local",
        "edits": [("providers/pricing.py",
                   "            \"prompt_tokens_per_million\": price(\"LOCAL_PROMPT_PRICE_PER_MILLION\"),\n"
                   "            \"completion_tokens_per_million\": price(\"LOCAL_COMPLETION_PRICE_PER_MILLION\"),\n",
                   "            \"prompt_tokens_per_million\": Decimal(\"0\"),  # PLANTED VIOLATION: the operator's price is ignored\n"
                   "            \"completion_tokens_per_million\": Decimal(\"0\"),\n")],
    },
    "mcp_ssrf": {
        "proof": "mcp", "run": "mcp",
        "edits": [("core/outbound_url.py",
                   "    return ip.is_global and not (\n",
                   "    return True or ip.is_global and not (  # PLANTED VIOLATION: every address counts as public\n")],
    },
    "mcp_call": {
        "proof": "mcp", "run": "mcp",
        "edits": [("routes/mcp.py",
                   "            pinned = await check_outbound_url(mcp_url)\n",
                   "            pinned = await check_outbound_url(mcp_url, allowed=[mcp_url.split(\"//\", 1)[-1].split(\"/\", 1)[0].split(\":\", 1)[0]])"
                   "  # PLANTED VIOLATION: the stored URL is trusted\n")],
    },
    "mcp_roles": {
        "proof": "mcpaccess", "run": "mcpaccess",
        "edits": [("routes/mcp.py",
                   "    await require_org_admin(auth)\n\n    # Verify tool belongs to org\n",
                   "\n    # Verify tool belongs to org  # PLANTED VIOLATION: any member changes a tool\n")],
    },
    "mcp_shadow": {
        "proof": "mcpaccess", "run": "mcpaccess",
        "edits": [("routes/mcp.py",
                   "    return f\"organization_id.eq.{organization_id},and(is_public.is.true,organization_id.is.null)\"\n",
                   "    return f\"organization_id.eq.{organization_id},is_public.eq.true\"  # PLANTED VIOLATION: any public tool\n")],
    },
    "mcp_public": {
        "proof": "mcpaccess", "run": "mcpaccess",
        "edits": [],
        "sql": (_policies([p.replace("    is_public IS NOT TRUE AND\n", "") for p in TOOL_POLICIES]),
                _policies(TOOL_POLICIES)),
    },
    "mcp_session": {
        "proof": "mcpaccess", "run": "mcpaccess",
        "edits": [("routes/mcp.py",
                   "    if not session_id:\n        return {\"session_id\": None, \"agent_id\": None}\n    try:\n",
                   "    if True:  # PLANTED VIOLATION: the session is not checked\n        return {\"session_id\": None, \"agent_id\": None}\n    try:\n")],
    },
    "mcp_spelling": {
        "proof": "mcpaccess", "run": "mcpaccess",
        "edits": [("core/control.py",
                   "        return str(uuid.UUID(str(value)))\n",
                   "        uuid.UUID(str(value))\n        return str(value)  # PLANTED VIOLATION: an id stays as the request writes it\n")],
    },
    "mcp_paused": {
        "proof": "mcpaccess", "run": "mcpaccess",
        "edits": [("routes/mcp.py",
                   "    if not control[\"allowed\"]:\n        raise ToolCallRefused(",
                   "    if False:  # PLANTED VIOLATION: a pause does not stop a tool call\n        raise ToolCallRefused(")],
    },
    "mcp_server": {
        "proof": "mcpaccess", "run": "mcpaccess",
        "edits": [("routes/mcp.py",
                   "    if not tool.get(\"mcp_server_id\"):\n",
                   "    if True:  # PLANTED VIOLATION: the server's requirement and switch are not read\n")],
    },
    "approval_skip": {
        "proof": "approval", "run": "approval",
        "edits": [("routes/mcp.py",
                   "    if needs_approval:\n        return await _invoke_held(",
                   "    if False:  # PLANTED VIOLATION: a call that needs a person is sent\n        return await _invoke_held(")],
    },
    "approval_other_org": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": _without(DECIDE, ("WHERE organization_id = v_row.organization_id AND user_id = p_user_id AND status = 'active';",
                                 "WHERE user_id = p_user_id AND status = 'active' ORDER BY role = 'owner' DESC LIMIT 1;")),
    },
    "approval_role": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": _without(DECIDE, ("ELSIF v_role NOT IN ('owner', 'admin') THEN", "ELSIF FALSE THEN")),
    },
    "approval_own": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": _without(DECIDE, ("ELSIF v_row.requested_by IS NULL OR v_row.requested_by = p_user_id THEN", "ELSIF FALSE THEN")),
    },
    "approval_key": {
        "proof": "approval", "run": "approval",
        "edits": [("routes/mcp.py",
                   "async def get_person_from_jwt(request: Request) -> str:\n",
                   "async def get_person_from_jwt(request: Request) -> str:\n"
                   "    if request.headers.get(\"authorization\", \"\").startswith(\"Bearer oxy_\"):\n"
                   "        return \"00000000-0000-4000-8000-000000000001\"  # PLANTED VIOLATION: a key passes as a person\n")],
    },
    "approval_write": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": ("GRANT UPDATE ON tool_approvals TO authenticated; "
                "CREATE POLICY planted_write ON tool_approvals FOR UPDATE TO authenticated USING (true);",
                "DROP POLICY planted_write ON tool_approvals; REVOKE UPDATE ON tool_approvals FROM authenticated;"),
    },
    "approval_reuse": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": _without(CLAIM, ("SET status = 'used', used_at = now(),", "SET used_at = now(),")),
    },
    "approval_changed": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": _without(CLAIM, (" AND request_hash = v_hash", "")),
    },
    "approval_rejected": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": _without(CLAIM, ("OR (status = 'rejected' AND approved_at > now() - INTERVAL '1 hour')", "OR FALSE")),
    },
    "approval_expiry": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": _without(CLAIM, ("AND status IN ('pending', 'approved') AND expires_at <= now();", "AND FALSE;")),
    },
    "approval_server": {
        "proof": "approval", "run": "approval",
        "edits": [("routes/mcp.py",
                   "    if not tool.get(\"mcp_server_id\"):\n",
                   "    if True:  # PLANTED VIOLATION: the server's requirement and switch are not read\n")],
    },
    "approval_kill": {
        "proof": "approval", "run": "approval",
        "edits": [("routes/mcp.py",
                   "    if not session_id:\n        return {\"session_id\": None, \"agent_id\": None}\n    try:\n",
                   "    if True:  # PLANTED VIOLATION: the session is not checked\n        return {\"session_id\": session_id, \"agent_id\": None}\n    try:\n")],
        "sql": _without(CLAIM,
                        ("ELSIF v_session.status = 'killed' OR v_session.kill_requested_at IS NOT NULL THEN", "ELSIF FALSE THEN"),
                        ("ELSIF v_session.status NOT IN ('pending', 'running') THEN", "ELSIF FALSE THEN")),
    },
    "approval_limit": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": _without(CLAIM, (">= 20 THEN", ">= 1000 THEN")),
    },
    "approval_record": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": _without(CLAIM, ("TRUE, v_row.approved_by, v_row.approved_at, 'running')",
                                "TRUE, NULL, v_row.approved_at, 'running')")),
    },
    "approval_trigger": {
        "proof": "approval", "run": "approval", "edits": [],
        "sql": ("DROP TRIGGER trg_tools_approval_requirement ON tools;", REQUIREMENT_TRIGGER),
    },
    "cachemode": {
        "proof": "cachemode", "run": "cachemode",
        "edits": [("routes/proxy.py", CACHE_RULE,
                   "    response_cache = resources.response_cache  # PLANTED VIOLATION: the mode is not looked at\n")],
    },
    "toollog_mode": {
        "proof": "toollog", "run": "toollog",
        "edits": [("core/privacy_logging.py", TOOL_LOG_RULE, "    if False:  # PLANTED VIOLATION: every setting keeps them\n")],
    },
    "toollog_switch": {
        "proof": "toollog", "run": "toollog",
        "edits": [("core/privacy_logging.py", TOOL_LOG_RULE,
                   "    if privacy_mode != \"debug_full\":  # PLANTED VIOLATION: the operator's switch is not read\n")],
    },
    # One per way the table is written: a row that goes round the one writer.
    "toollog_model": {
        "proof": "toollog", "run": "toollog",
        "edits": [("routes/proxy.py", "                        # Log the tool call for audit\n",
                   "                        " + _raw_row('tc.get("function", {}).get("arguments")')
                   + "                        # Log the tool call for audit\n")],
    },
    "toollog_served": {
        "proof": "toollog", "run": "toollog",
        "edits": [("routes/mcp.py", "    # 7. Log tool call\n",
                   "    " + _raw_row("invocation.parameters") + "    # 7. Log tool call\n")],
    },
    "toollog_refused": {
        "proof": "toollog", "run": "toollog",
        "edits": [("routes/mcp.py", "    await log_tool_call(\n        organization_id=organization_id,\n        session_id=own_session_id,\n",
                   "    " + _raw_row("parameters")
                   + "    await log_tool_call(\n        organization_id=organization_id,\n        session_id=own_session_id,\n")],
    },
    "toollog_decision": {
        "proof": "toollog", "run": "toollog",
        "edits": [("routes/mcp.py", "            \"p_log_parameters\": kept_parameters(privacy_mode, invocation.parameters, redact_secrets),\n",
                   "            \"p_log_parameters\": invocation.parameters,  # PLANTED VIOLATION: the approved call keeps them\n")],
    },
    "toolanswers_shape": {
        "proof": "toolanswers", "run": "toolanswers",
        "edits": [("routes/mcp.py", "        return redact_value(output), threats, True\n",
                   "        return (redact_value(output) if isinstance(output, dict) else output), threats, True  # PLANTED VIOLATION\n")],
    },
    "toolanswers_key": {
        "proof": "toolanswers", "run": "toolanswers",
        "edits": [("core/redaction.py", "    if _KEY_LINES.search(text):  # the whole value",
                   "    if False:  # PLANTED VIOLATION: only the key block goes, not the value")],
    },
    "toolanswers_escape": {
        "proof": "toolanswers", "run": "toolanswers",
        "edits": [("core.py", r"""r'sk-(?:(?<![A-Za-z0-9]sk-)|(?<=\\[nrtbf]sk-)|(?<=\\u[0-9a-fA-F]{4}sk-))'""",
                   r"""r'sk-(?<![A-Za-z0-9]sk-)'  # PLANTED VIOLATION: the letter of an escape counts""")],
    },
    "toolanswers_arguments": {
        "proof": "toolanswers", "run": "toolanswers",
        "edits": [("routes/proxy.py", "                    redact_call_arguments(response_data)\n",
                   "                    pass  # PLANTED VIOLATION: found, and returned as it was\n")],
    },
    "tenancy": {
        "proof": "tenancy", "run": "tenancy",
        "edits": [("routes/proxy.py",
                   "        if row is None or row.get(\"organization_id\") != str(organization_id):\n",
                   "        if row is None:  # PLANTED VIOLATION: any organization's session\n"),
                  ("routes/proxy.py",
                   "        if owner != str(organization_id):\n",
                   "        if owner is None:  # PLANTED VIOLATION: any organization's agent\n")],
    },
    "revoke": {
        "proof": "revoke", "run": "revoke",
        "edits": [("routes/api_keys_v1.py",
                   "            await forget_cached_api_key(row.get(\"key_hash\"), row.get(\"project_id\"))\n",
                   "            pass  # PLANTED VIOLATION: the cached record stays\n")],
    },
    "failclosed": {
        "proof": "failclosed", "run": "failclosed",
        "edits": [("routes/proxy.py",
                   "            except Exception as e:\n                log.error(\n                    \"budget_check_failed\",\n",
                   "            except Exception as e:\n                pass  # PLANTED VIOLATION: fail open\n            if False:\n                log.error(\n                    \"budget_check_failed\",\n"),
                  ("routes/proxy.py",
                   "            # Redis cannot answer: the database decides below. Never \"assume alive\".\n"
                   "            log_error_safe(log, \"session_context_cache_failed\", e, session_id=session_id)\n",
                   "            # PLANTED VIOLATION: Redis down, the session is assumed alive.\n"
                   "            row = await _session_row_from_db(session_id)\n"
                   "            return ({**row, \"terminated\": False} if row else None), True\n")],
    },
    "surface": {
        "proof": "surface", "run": "surface",
        "sql": ("GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO anon, authenticated; "
                "ALTER TABLE webhooks DISABLE ROW LEVEL SECURITY; "
                "CREATE POLICY planted_open_insert ON sso_audit_log FOR INSERT WITH CHECK (true);",
                "REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM anon, authenticated; "
                "ALTER TABLE webhooks ENABLE ROW LEVEL SECURITY; "
                "DROP POLICY IF EXISTS planted_open_insert ON sso_audit_log;"),
        "edits": [],
    },
    "surface_later": {
        # PostgreSQL's own default again: a function made after the schema ran starts with EXECUTE for PUBLIC.
        "proof": "surface", "run": "surface",
        "sql": ("ALTER DEFAULT PRIVILEGES FOR ROLE postgres GRANT EXECUTE ON FUNCTIONS TO PUBLIC;",
                "ALTER DEFAULT PRIVILEGES FOR ROLE postgres REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;"),
        "edits": [],
    },
    "decrypt_check": {
        "proof": "surface", "run": "surface",
        "sql": (DECRYPT_UNCHECKED, DECRYPT_NOW),
        "edits": [],
    },
    "prepared_statements": {
        # PostgREST as it ships: the setting docker-compose.yml turns off is back (an overlay, PostgREST recreated).
        "proof": "surface", "run": "surface",
        "overlay": "proofs/docker-compose.plant-prepared.yml",
        "edits": [],
    },
    "keys": {
        "proof": "keys", "run": "dlp,keys",
        "edits": [("dependencies.py",
                   "    return api_key_cache_name_for_hash(hash_key(api_key))\n",
                   "    return f\"api_key:{api_key}\"  # PLANTED VIOLATION\n")],
    },
    "vault_iv": {
        "proof": "keys", "run": "dlp,keys",
        "sql": (VAULT_OLD, VAULT_NOW),
        "edits": [],
    },
    "audit": {
        "proof": "audit", "run": "dlp,audit",
        "edits": [("core/costs.py",
                   "    if supabase_available:\n",
                   "    if False:  # PLANTED VIOLATION\n")],
    },
    "audit_revoke": {
        "proof": "audit", "run": "audit",
        "sql": ("ALTER TABLE request_logs DROP CONSTRAINT request_logs_api_key_id_fkey, "
                "ADD CONSTRAINT request_logs_api_key_id_fkey FOREIGN KEY (api_key_id) REFERENCES api_keys(id) ON DELETE CASCADE;",
                "ALTER TABLE request_logs DROP CONSTRAINT request_logs_api_key_id_fkey, "
                "ADD CONSTRAINT request_logs_api_key_id_fkey FOREIGN KEY (api_key_id) REFERENCES api_keys(id) ON DELETE SET NULL;"),
        "edits": [("main.py",
                   "        res = await core.resources.http_client.patch(\n"
                   "            f\"{SUPABASE_URL}/rest/v1/api_keys\",\n"
                   "            params={\"id\": f\"eq.{key_id}\", \"project_id\": f\"eq.{project_id}\"},\n"
                   "            headers=get_supabase_headers(prefer=\"return=representation\"),\n"
                   "            json={\"is_active\": False, \"deactivated_reason\": \"revoked\",\n"
                   "                  \"deactivated_at\": datetime.now(timezone.utc).isoformat()},\n"
                   "        )\n",
                   "        res = await core.resources.http_client.delete(  # PLANTED VIOLATION: the key is deleted\n"
                   "            f\"{SUPABASE_URL}/rest/v1/api_keys\",\n"
                   "            params={\"id\": f\"eq.{key_id}\", \"project_id\": f\"eq.{project_id}\"},\n"
                   "            headers=get_supabase_headers(prefer=\"return=representation\"),\n"
                   "        )\n")],
    },
    "audit_429": {
        "proof": "audit", "run": "audit",
        "edits": [("routes/proxy.py",
                   "        if exc.status_code == 429:\n            await record_blocked_request(\n",
                   "        if False:  # PLANTED VIOLATION: no audit row for a 429\n            await record_blocked_request(\n")],
    },
    "audit_stream": {
        "proof": "audit", "run": "audit",
        "edits": [("routes/proxy.py",
                   '                end = seen["end"] or "client_disconnected"\n',
                   '                end = seen["end"] or "client_disconnected"\n'
                   '                if end not in ("complete", "failed"):\n'
                   '                    return  # PLANTED VIOLATION: a stream that did not end has no row\n')],
    },
    "audit_minute": {
        "proof": "audit", "run": "audit",
        "edits": [("routes/proxy.py",
                   "        except RateLimitExceeded:\n",
                   "        except RateLimitExceeded:\n            raise  # PLANTED VIOLATION: no audit row\n")],
    },
}


def compose(*args):
    subprocess.run(COMPOSE + list(args), cwd=ROOT, check=True, stdout=subprocess.DEVNULL)


def restart(services=("engine",)):
    compose("restart", *services)
    deadline = time.time() + 180
    while time.time() < deadline:
        try:
            with urllib.request.urlopen("http://localhost:8000/health", timeout=3) as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        time.sleep(2)
    sys.exit("engine did not come back after restart")


def psql(sql):
    compose("exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "oxy", "-v", "ON_ERROR_STOP=1", "-c", sql)


def recreate_postgrest(overlay=None):
    """PostgREST again from the compose files, with one more file over them when given. It may come
    back on another address, so the nginx in front of it is restarted, and the services that talk
    to it through that nginx."""
    subprocess.run(COMPOSE + (["-f", overlay] if overlay else []) + ["up", "-d", "--no-deps", "--force-recreate", "postgrest"],
                   cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
    restart(["nginx-postgrest", "engine", "worker-budget"])
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            urllib.request.urlopen("http://localhost:8080/rest/v1/", timeout=3).close()
            return
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return  # PostgREST answered, with a refusal
        except Exception:
            pass
        time.sleep(2)
    sys.exit("PostgREST did not come back")


def run_proof(names, out):
    """The results the proofs wrote, and their stderr."""
    out.unlink(missing_ok=True)  # never an earlier run's results
    r = subprocess.run([sys.executable, str(ROOT / "proofs" / "run_proofs.py"), "--only", names, "--out", str(out)], cwd=ROOT,
                       capture_output=True, text=True)
    return json.loads(out.read_text()) if out.exists() else {}, run_proofs.redact(r.stderr)


SAID = {"caught": "FAILED, as it must",
        "missed": "STILL HOLDS: the proof cannot see this bug",
        "unfinished": "DID NOT FINISH: nothing is shown either way"}


def outcome(plant, results):
    """What the proofs' results say about one plant: "caught", "missed" or "unfinished".

    A proof that did not finish gives no verdict, and one that runs beside the named proof
    (as dlp does before audit) can turn it red for a reason that is not the plant."""
    result = results.get(plant["proof"])
    if result is None:
        return "unfinished"
    stopped = [r["error"] for r in results.values() if not r.get("finished", True)]
    if stopped and not (plant.get("stops_at") and all(plant["stops_at"] in e for e in stopped)):
        return "unfinished"
    return "missed" if result["ok"] else "caught"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default=",".join(PLANTS))
    ap.add_argument("--out", default=str(ROOT / "proofs" / "plants.json"))
    args = ap.parse_args()
    report = {}
    for name in [s.strip() for s in args.only.split(",") if s.strip()]:
        plant = PLANTS[name]
        services = plant.get("restart", ["engine"])
        originals = {}
        try:
            for rel, old, new in plant["edits"]:
                path = ENGINE / rel
                originals.setdefault(path, path.read_text())
                current = path.read_text()
                if current.count(old) != 1:
                    sys.exit("plant %s: anchor not found exactly once in %s" % (name, rel))
                path.write_text(current.replace(old, new))
            if plant.get("sql"):
                psql(plant["sql"][0])
            if plant.get("overlay"):
                recreate_postgrest(plant["overlay"])
            if plant["edits"]:
                restart(services)
            out = ROOT / "proofs" / ("plant-%s.json" % name)
            results, stderr = run_proof(plant["run"], out)
            proof = plant["proof"]
            what = outcome(plant, results)
            report[name] = {"proof": proof, "outcome": what, "caught": what == "caught", "proof_result": results.get(proof)}
            print("%-13s planted -> proof %-10s %s" % (name, proof, SAID[what]), flush=True)
            if what == "unfinished":
                report[name]["stderr"] = stderr[-3000:]
                errors = [r["error"] for r in results.values() if not r.get("finished", True)]
                print("\n".join(errors or ["no results were written"]))
                print(stderr[-3000:], flush=True)
        finally:
            if plant.get("sql"):
                psql(plant["sql"][1])
            for path, text in originals.items():
                path.write_text(text)
            if originals:
                restart(services)
            if plant.get("overlay"):
                recreate_postgrest()
    Path(args.out).write_text(json.dumps(report, indent=2) + "\n")
    counts = {what: sum(1 for r in report.values() if r["outcome"] == what) for what in SAID}
    print("%d planted: %d caught, %d missed, %d did not finish" % (len(report), counts["caught"], counts["missed"], counts["unfinished"]))
    sys.exit(0 if counts["caught"] == len(report) else 1)


if __name__ == "__main__":
    main()
