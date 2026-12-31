# Operating Oxy

Questions from the person who has to run the gateway. Each answer says what the code does today.

## How long are the logs kept, and how do they leave Oxy?

The request log is the `request_logs` table in Postgres. In `zero_prompt_logging` and `metadata_only` (the default privacy mode) its rows hold no prompt or response text. `debug_full` stores both as they were sent, with nothing masked, and only when the operator has also set `OXY_DEBUG_FULL_LOGS` ([`core/privacy_logging.py`](../packages/engine/core/privacy_logging.py)). Answers are kept in one other place: unless the mode is `zero_prompt_logging`, the whole answer to a request that is not streamed and has `temperature` 0 stays in Redis for 7 days ([the response cache](security/privacy-modes.md#the-response-cache)).

**Nothing deletes old rows.** A retention window is stored for each organization (`/v1/privacy`), but nothing in the shipped stack runs the job or the database function that would apply it ([`workers/log_retention.py`](../packages/engine/workers/log_retention.py), `fn_enforce_request_log_retention` in [`schema.sql`](../db/schema.sql)). To remove rows after a period, run your own scheduled delete.

The logs leave Oxy when you ask for them:

- `GET /v1/exports/requests.csv` returns the organization's request log: `id`, `created_at`, `provider`, `model`, `status`, `latency_ms`, the three token counts, `cost_usd` and `project_id`, with no prompt or response text. It covers the last 30 days unless `from` and `to` say otherwise, 10,000 rows unless `limit` asks for more, up to 50,000 ([`routes/exports.py`](../packages/engine/routes/exports.py)).
- `GET /v1/audit/logs` returns the admin audit log, the last 30 days unless `since` and `until` say otherwise, up to 200 rows a call ([`routes/audit.py`](../packages/engine/routes/audit.py)).

Oxy does not send logs to another system: there is no log drain and no OTLP export. Anything else is read from Postgres.

## What runs, and where do the provider keys live?

`docker compose up` with [`docker-compose.yml`](../docker-compose.yml) starts:

- `engine`, the gateway (port 8000), `ui`, the dashboard (3000), `mailpit`, a local mail catcher (8025), and `nginx-postgrest` (8080), all published on 127.0.0.1 only;
- `postgres`, which holds the data (volume `postgres_data`), with `postgrest` in front of it and `gotrue` for sign-in;
- `redis`, which holds the budget's spend counter, the kill flags, caches and rate counters (volume `redis_data`);
- six worker containers. Budgets depend on one, `worker-budget`, which copies each project's spend from Redis to Postgres every 60 seconds. The other five do no work in this release: nothing feeds the queues of `worker-logs` and `worker-webhook-retry`; `worker-cost-anomaly` and `worker-intelligence` cannot complete their database queries; and `worker-anomaly`, which would detect loops, starts without a database client and skips every cycle.

[`docker-compose.prod.yml`](../docker-compose.prod.yml) has no database (it expects a hosted Supabase project) and adds Caddy on ports 80 and 443, Prometheus and Grafana.

**Provider keys** that an organization saves are kept in the database's vault, encrypted with pgcrypto (`pgp_sym_encrypt`, AES-256) under `SUPABASE_VAULT_KEY` ([`db/supabase-compat.sql`](../db/supabase-compat.sql)). Without that variable the local stack uses the published development value: set your own before you store a real key, and keep a copy apart from database dumps, which cannot be read under another key. With hosted Supabase its own Vault holds them. A provider key in the engine's environment (`OPENAI_API_KEY` and the like) serves every organization that has saved none of its own.

## Can it run on Kubernetes, or as more than one copy?

There is no Helm chart and no Kubernetes manifest in this repository. Every number in [Proofs](../README.md#proofs) was measured on one engine process, and nothing has been measured with more than one.

The spend counter, the kill flags, the key and session caches, the response cache and the burst and failed-authentication counters are in Redis; organizations, projects, keys, sessions and logs are in Postgres. Copies must share both, and the same `SUPABASE_SERVICE_KEY`, which the cached key records are encrypted with. The per-minute request limit is counted in each process's memory, so it applies to a process and not to the deployment: the production compose file already runs four.

## What should I watch?

- `GET /health` answers 200 when both Redis and the database API answer, and 503 otherwise.
- `GET /metrics` is behind basic authentication (`METRICS_USER`, `METRICS_PASSWORD`: set both). Today it reports the Python process's own series. The `oxy_*` series are declared but nothing updates them, so the rules in `prometheus/alerts.yml` and the Grafana dashboard that read them have nothing to show, and `prometheus.yml` does not load the rules file.
- Until that changes, watch `/health`, the `status` column of `request_logs`, the engine's log, and Redis and Postgres themselves.

**Without Redis** a request against a budget answers 503 `budget_unavailable`, and a request in an agent session is decided from Postgres. The engine still serves requests that need neither, but the production compose file's Caddy checks `/health`, so behind it nothing reaches the engine until Redis is back.

## How does my agent call it?

Point any client of the OpenAI API at the gateway, `http://localhost:8000/v1` after `docker compose up`, with an Oxy API key in place of the provider's. In Python:

<!-- agent-example:start -->
```python
import os

from openai import OpenAI

client = OpenAI(
    base_url=os.environ.get("OXY_BASE_URL", "http://localhost:8000/v1"),
    api_key=os.environ["OXY_API_KEY"],
    default_headers={
        "X-Oxy-Agent-Id": os.environ["OXY_AGENT_ID"],
        "X-Oxy-Session-Id": os.environ["OXY_SESSION_ID"],
    },
)
answer = client.chat.completions.create(
    model="gpt-6-luna",
    messages=[{"role": "user", "content": "next step"}],
)
print(answer.choices[0].message.content)
```
<!-- agent-example:end -->

The two headers name an agent and one of its sessions. `POST /v1/agents` creates the agent and `POST /v1/agents/{agent_id}/sessions` starts a session; both calls take a signed-in session rather than an API key ([workshop, module 6](workshop/06-kill-switch.md) shows how to get one from a terminal). In the [Codespace](../README.md#try-it-in-a-codespace) all three variables are already set, and CI runs this example there as printed. A request without the two headers is served and charged to the project's budget like any other, but a session stop does not reach it.

A refusal arrives as an HTTP status: 402 the budget is spent, 410 the session is stopped, 451 a secret was found in the request. The library does not retry these, and your agent's own loop should not either.

## When is Oxy the wrong choice?

- People have to sign in through your identity provider. SSO sign-in does not work in this release.
- You need several engine copies under load. Nothing here has been measured with more than one.
- You need contractual support or an uptime promise. There is none.
- You want a service someone else runs. Oxy is software that you run.
- You need hundreds of providers behind one address. Oxy has adapters for OpenAI, Anthropic and Gemini, and takes OpenAI-compatible endpoints.

What Oxy does instead is a small set of checks, each measured in CI and each shown the bug it exists to catch: see [Proofs](../README.md#proofs).
