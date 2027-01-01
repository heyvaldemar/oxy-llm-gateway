#!/usr/bin/env python3
"""Markdown summary of proofs/results.json and proofs/plants.json (for the CI job summary)."""

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name):
    p = HERE / name
    return json.loads(p.read_text()) if p.exists() else {}


def rows(r, plants):
    """(proof, claim, measured, holds, planted violation caught: True/False/"unfinished"/None) per proof in
    results.json. A proof that raised has no measurement: its row says where it stopped."""
    rows = []
    if "budget" in r:
        b = r["budget"]
        z = b.get("size") or {}
        rows.append(("budget", "Budget", "%s requests, %s at a time, budget $%s: provider served %s (the budget buys %s), overspend $%s; "
                     "after the worker's sync cycles %s of %s served, after Redis lost the counter %s of %s; "
                     "on a $%s budget a request for %s output tokens answered %s and a %s-character prompt %s"
                     % (b.get("requests"), b.get("concurrent"), b.get("budget_usd"), b.get("served_by_provider"),
                        b.get("max_affordable"), b.get("overspend_usd"),
                        (b.get("after_sync_cycles") or {}).get("served"), (b.get("after_sync_cycles") or {}).get("requests"),
                        (b.get("after_counter_lost") or {}).get("served"), (b.get("after_counter_lost") or {}).get("requests"),
                        z.get("budget_usd"), z.get("max_tokens_asked"), z.get("max_tokens_status"),
                        z.get("prompt_chars"), z.get("long_prompt_status")), b["ok"]))
    if "dlp" in r:
        d = r["dlp"]
        h = d.get("hostile_prompt") or {}
        f = d.get("forms") or {}
        rows.append(("dlp", "DLP", "%s secret types sent, %s reached the provider; a secret in %s places of a request through %s adapters, %s of those requests reached a provider; a %s-character prompt built for the patterns' worst case answered in %s s; %s of %s streamed tool calls flagged; %s of %s requests with a bad model name left their row"
                     % (d.get("secret_types"), d.get("reached_provider"), f.get("forms"), len(f.get("adapters") or {}),
                        len(f.get("secret_requests_that_reached_a_provider") or []), h.get("chars"), h.get("seconds"),
                        (d.get("streamed_tool_calls") or {}).get("flagged"), (d.get("streamed_tool_calls") or {}).get("requests"),
                        (d.get("model_names") or {}).get("rows"), (d.get("model_names") or {}).get("requests")), d["ok"]))
    if "kill" in r:
        k = r["kill"]
        rows.append(("kill", "Kill switch", "%s requests after the kill, %s reached the provider; first blocked response %s ms after the call"
                     % (k.get("requests_after_kill"), k.get("reached_provider_after_kill"), k.get("first_blocked_response_ms")), k["ok"]))
    if "local" in r:
        l = r["local"]
        rows.append(("local", "Local model", "%s requests for %s, budget $%s: the server served %s (the budget buys %s), overspend $%s; %s secret types sent, %s reached the server; %s requests after the kill, %s reached it"
                     % (l.get("requests"), l.get("model"), l.get("budget_usd"), l.get("served_by_server"), l.get("max_affordable"),
                        l.get("overspend_usd"), (l.get("dlp") or {}).get("secret_types"), (l.get("dlp") or {}).get("reached_server"),
                        len((l.get("kill") or {}).get("statuses_after") or []), (l.get("kill") or {}).get("reached_server_after_kill")), l["ok"]))
    if "providerkeys" in r:
        k = r["providerkeys"]
        rows.append(("providerkeys", "Provider keys", "%s organizations, each with a Google key of its own, sent %s Gemini requests alternating, %s at a time: %s left with the other organization's key, %s with any other"
                     % (k.get("organizations"), k.get("requests"), k.get("concurrent"), k.get("with_the_other_organizations_key"),
                        k.get("with_another_key")), k["ok"]))
    if "providererrors" in r:
        e = r["providererrors"]
        rows.append(("providererrors", "Provider errors", "%s requests the provider answered with HTTP 500, with a dropped connection or with silence: %s audit rows with status error; the %s that got no answer stay charged at their reservations ($%s, %s rows marked `no_answer`); the budget then bought %s of %s requests"
                     % (e.get("failed_requests"), e.get("audit_rows_error"), e.get("unanswered_requests"),
                        e.get("kept_reservations_usd"), e.get("rows_marked_no_answer"), e.get("served_after"),
                        e.get("affordable")), e["ok"]))
    if "mcp" in r:
        m = r["mcp"]
        refused = m.get("refused") or {}
        rows.append(("mcp", "MCP servers", "%s addresses inside the stack refused at registration (%s answered 400), a stored one refused at the call (HTTP %s); %s requests reached inside; the operator's named server registered and called (HTTP %s, %s)"
                     % (len(refused), sum(1 for v in refused.values() if v.get("status") == 400), m.get("stored_url_call_status"),
                        len(m.get("reached_inside") or []), (m.get("allowed") or {}).get("status"), m.get("allowed_call_status")), m["ok"]))
    if "mcpaccess" in r:
        x = r["mcpaccess"]
        refused, served = x.get("refused_calls") or {}, x.get("served_calls") or {}
        rows.append(("mcpaccess", "MCP tool access", "%s calls that must not run a tool: %s answered as expected, %s reached one; %s calls that must run: %s ran"
                     % (len(refused), sum(1 for v in refused.values() if v.get("status") == v.get("expected")),
                        sum(1 for v in refused.values() if v.get("reached_tool")), len(served),
                        sum(1 for v in served.values() if v.get("status") == 200 and v.get("reached_tool"))), x["ok"]))
    if "approval" in r:
        x = r["approval"]
        held, served, decisions = x.get("held_calls") or {}, x.get("served_calls") or {}, x.get("decisions") or {}
        log = x.get("tool_call_log") or {}
        rows.append(("approval", "Tool approval", "%s calls that must not run a tool that needs approval: %s reached it; %s that must: %s ran; %s attempts to decide, %s answered as expected; ten identical calls at once after one approval: %s reached the tool; %s calls that ran, %s of them name who approved"
                     % (len(held), sum(1 for v in held.values() if v.get("reached_tool")), len(served),
                        sum(1 for v in served.values() if v.get("status") == 200 and v.get("reached_tool")),
                        len(decisions), sum(1 for v in decisions.values() if v.get("status") == v.get("expected")),
                        (x.get("ten_at_once_after_one_approval") or {}).get("reached_tool"),
                        log.get("calls_that_ran"), log.get("naming_who_approved")), x["ok"]))
    if "toolanswers" in r:
        x = r["toolanswers"]
        rows.append(("toolanswers", "Tool answers", "%s answers of an MCP tool carrying %s secret types, as JSON of every shape: %s came back with the secret, %s calls failed, %s rows in the tool call log"
                     % (x.get("answers"), x.get("secret_types"), len(x.get("came_back_with_the_secret") or []),
                        len(x.get("calls_that_failed") or []), x.get("tool_call_log_rows")), x["ok"]))
    if "toollog" in r:
        x = r["toollog"]
        settings = (x.get("settings") or {}).values()
        rows.append(("toollog", "Tool call log", "a canary sent through a model's tool call and through served, approved and refused MCP calls under %s privacy settings: %s rows written, %s hold an argument or a result, %s hold the canary; %s approval requests keep the arguments, for the person who decides"
                     % (len(settings), sum(s.get("rows", 0) for s in settings), sum(s.get("rows_with_content", 0) for s in settings),
                        sum(s.get("rows_with_the_canary", 0) for s in settings),
                        sum(s.get("approval_requests_keeping_the_arguments", 0) for s in settings)), x["ok"]))
    if "cachemode" in r:
        x = r["cachemode"]
        kept, zero, purge = (x.get(k) or {} for k in ("metadata_only", "zero_prompt_logging", "purge"))
        rows.append(("cachemode", "Response cache and privacy mode", "a temperature-0 request sent twice: %s provider call in metadata_only; %s calls for the same two after the switch to zero_prompt_logging, with %s new cache entries; the documented delete line left %s entries and %s files naming the cache"
                     % (kept.get("provider_calls"), zero.get("provider_calls_for_the_cached_question"), zero.get("new_entries"),
                        purge.get("entries_after"), purge.get("files_naming_the_cache_after")), x["ok"]))
    if "tenancy" in r:
        t = r["tenancy"]
        rows.append(("tenancy", "Tenancy", "%s requests with another tenant's agent and session ids: %s refused, %s reached the provider"
                     % (t.get("foreign_requests"), t.get("refused_403"), t.get("reached_provider")), t["ok"]))
    if "revoke" in r:
        v = r["revoke"]
        rows.append(("revoke", "Revocation", "%s requests with a cached key after revoking it: %s refused, %s reached the provider"
                     % (v.get("requests_after_revoke"), v.get("refused_401"), v.get("reached_provider_after_revoke")), v["ok"]))
    if "keyrights" in r:
        k = r["keyrights"]
        rows.append(("keyrights", "What a key may do", "with the organization paused, an API key and a developer's account each asked for a new key twice and to lift the pause: %s keys before, %s after; %s requests made while paused, %s reached the provider"
                     % (k.get("keys_before"), k.get("keys_after"), len(k.get("requests_while_paused") or []),
                        k.get("reached_provider_while_paused")), k["ok"]))
    if "sharedkeys" in r:
        s = r["sharedkeys"]
        rows.append(("sharedkeys", "The operator's provider key", "%s requests of an organization the operator did not name, with no key of its own: %s refused, %s reached the provider; the named organization was served (HTTP %s)"
                     % (len(s.get("other_organization_statuses") or []),
                        sum(1 for x in s.get("other_organization_statuses") or [] if x == 400),
                        s.get("reached_provider_from_the_other"), s.get("named_organization_status")), s["ok"]))
    if "failclosed" in r:
        f = r["failclosed"]
        rows.append(("failclosed", "Fail closed", "Redis paused: %s budgeted and %s killed-session requests, %s and %s reached the provider"
                     % ((f.get("budgeted") or {}).get("requests"), (f.get("killed_session") or {}).get("requests"),
                        (f.get("budgeted") or {}).get("reached_provider"), (f.get("killed_session") or {}).get("reached_provider")), f["ok"]))
    if "surface" in r:
        s = r["surface"]
        later = s.get("functions_made_later") or {}
        rows.append(("surface", "Surface", "%s database functions probed with the browser's keys, %s callable; %s functions made after the schema ran, %s callable; "
                     "%s tables, %s without RLS; %s policies open to the browser roles"
                     % (s.get("functions_probed"), len(s.get("callable_by_browser_roles") or []),
                        len(later.get("checked") or []), len(later.get("callable_by_browser_roles") or []), s.get("tables"),
                        len(s.get("tables_without_rls") or []), len(s.get("policies_open_to_browser_roles") or []))
                     # what a failing run found, so the run page itself says which function and which role
                     + ("" if s["ok"] else "".join("; " + x for x in (later.get("callable_by_browser_roles") or [])[:6])), s["ok"]))
    if "keys" in r:
        k = r["keys"]
        v = k.get("vault") or {}
        rows.append(("keys", "Keys at rest", "%s tenant keys checked against every name and value of %s Redis keys: %s found; "
                     "the vault stored one secret twice as %s different ciphertexts, a changed byte %s"
                     % (k.get("tenant_keys_checked"), k.get("redis_keys_scanned"), len(k.get("tenants_whose_key_is_in_redis") or []),
                        v.get("same_secret_twice_distinct_ciphertexts"), "refused" if v.get("changed_byte_refused") else "**accepted**"), k["ok"]))
    if "audit" in r:
        a = r["audit"]
        lim, rev = a.get("rate_limited") or {}, a.get("revoke_keeps_rows") or {}
        minute = a.get("minute_limited") or {}
        rows.append(("audit", "Audit", "%s requests sent (%s refused by the burst limit; at 60 a minute the 60th of one key answered %s and %s after it "
                     "were refused, each with its row; %s streams cut short, each with its row), %s request_logs rows; "
                     "a dashboard revoke kept %s of the key's %s rows"
                     % (a.get("requests_sent"), lim.get("requests"), minute.get("status_of_60th"), minute.get("refused_rows"), (a.get("interrupted_streams") or {}).get("requests"),
                        a.get("request_log_rows"),
                        rev.get("rows_after_revoke"), rev.get("rows_before_revoke")), a["ok"]))

    out = []
    for key, name, text, ok in rows:
        mine = [v for v in plants.values() if v.get("proof") == key]
        caught = None if not mine else all(v.get("caught") for v in mine)
        if caught is False and all(v.get("caught") or v.get("outcome") == "unfinished" for v in mine):
            caught = "unfinished"
        if not r[key].get("finished", True):
            # what raised and where, both from the code: the error stays in the log and the artifact
            text = "did not finish: %s in %s" % (r[key].get("raised", "an error"), r[key].get("at", "an unknown place"))
        out.append((key, name, text, ok, caught))
    return out


def main():
    print("### Proofs\n")
    print("| Claim | Measured | Holds | Planted violation caught |")
    print("|---|---|---|---|")
    results = load("results.json")
    said = {True: "yes", False: "**no**", None: "not run", "unfinished": "**did not finish**"}
    for key, name, text, ok, caught in rows(results, load("plants.json")):
        holds = "yes" if ok else "**no**" if results[key].get("finished", True) else "**no verdict**"
        print("| %s | %s | %s | %s |" % (name, text, holds, said[caught]))


if __name__ == "__main__":
    main()
