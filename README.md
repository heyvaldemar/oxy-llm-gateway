# Oxy

[![CI](https://github.com/heyvaldemar/oxy-llm-gateway/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/heyvaldemar/oxy-llm-gateway/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/heyvaldemar/oxy-llm-gateway/badge)](https://scorecard.dev/viewer/?uri=github.com/heyvaldemar/oxy-llm-gateway)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/17376/badge)](https://www.bestpractices.dev/projects/17376)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![proofs, last 30 days](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fheyvaldemar%2Foxy-llm-gateway%2Fstatus%2Fbadge-days.json)](https://github.com/heyvaldemar/oxy-llm-gateway/blob/status/status.json)
[![proofs](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fheyvaldemar%2Foxy-llm-gateway%2Fstatus%2Fbadge-checks.json)](https://github.com/heyvaldemar/oxy-llm-gateway/blob/status/status.json)

A self-hosted LLM gateway with budgets, guardrails, DLP, kill switch, and cost analytics. Runs end-to-end on a single `docker compose up` — no cloud accounts required.

**[oxy.dev](https://oxy.dev/)** shows it at work, on recorded answers: a leaked secret, an overspent budget and a stopped agent, each refused.

Built together by **[Tatiana Mikhaleva](https://github.com/DevOpsPink)** (Docker Captain, CNCF Ambassador, AWS Community Builder, IBM Champion) and **[Vladimir Mikhalev](https://github.com/heyvaldemar)** (Docker Captain, CNCF Ambassador, AWS Community Builder, IBM Champion).

> Apache 2.0, a reference implementation of an LLM gateway. The main claims below are measured in CI against a recording fake provider, and each measurement is shown the bug it exists to catch: see [Proofs](#proofs).

The last two badges are not typed by hand: they are CI's proofs over the last 30 days on main, rewritten after every run by [`.github/workflows/status.yml`](.github/workflows/status.yml) into the [`status`](https://github.com/heyvaldemar/oxy-llm-gateway/tree/status) branch.

## What's here

A complete control plane for LLM traffic, split across:

- **`packages/engine`** — FastAPI gateway exposing an OpenAI-compatible `/v1/chat/completions` endpoint with provider routing (OpenAI, Anthropic, Gemini, and any OpenAI-compatible endpoint through `OPENAI_API_BASE`), per-project budgets, response caching, DLP, kill switch, audit logs, and cost attribution. 1632 offline unit tests.
- **`packages/ui`** — Next.js dashboard for keys, agents, budgets, privacy modes, audit logs, billing, intelligence, and playground.
- **`db/`** — Postgres golden schema plus a Supabase-compatibility shim so the same code runs on either a hosted Supabase project or a local self-hosted stack.
- **`docker-compose.yml`** — the local stack: Postgres, PostgREST, GoTrue (auth), Mailpit (local mail for magic links), nginx (URL-shape adapter), Redis, the engine with six background workers, and the UI.

## Quickstart

```bash
git clone https://github.com/heyvaldemar/oxy-llm-gateway.git
cd oxy-llm-gateway
docker compose up -d --build --wait
```

![From a clean clone to "pong": docker compose up, a magic link through Mailpit, an Oxy API key, a request through the gateway](docs/walkthrough.gif)

The terminal recording comes from Walkthrough run [43813025035](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/43813025035) on 2026-11-16, with the script as of `6add5aa` (the magic link, the session token and the API key reach curl on its standard input): [`.github/workflows/walkthrough.yml`](.github/workflows/walkthrough.yml) ran [`scripts/walkthrough.sh`](scripts/walkthrough.sh) under asciinema on a clean GitHub runner, and the script prints every command and runs it as printed. That run's cast is [`docs/walkthrough.cast`](docs/walkthrough.cast) (`asciinema play docs/walkthrough.cast`); the GIF was rendered from it afterwards, outside CI, with `agg --speed 2` (the script hides the build output).

The first build takes a few minutes. No `.env` file, cloud account or provider key is needed to start. Then:

- Dashboard: <http://localhost:3000>
- Engine: <http://localhost:8000/health>
- Mail: <http://localhost:8025> (Mailpit catches the sign-in links)
- Auth + REST API: <http://localhost:8080> (Supabase URL shape)

Sign in at <http://localhost:3000/login> with any email address and open the magic link in Mailpit. During onboarding, add a provider key (OpenAI, Anthropic or Gemini), or add it later in Settings; until a provider is connected the dashboard shows demo data. Then create an API key in the dashboard and send a request:

```bash
# curl reads the key from its standard input (--config -), so it never stands on
# curl's command line, where any user of the machine could read it with ps.
oxy() { printf 'header = "Authorization: Bearer %s"\n' "$OXY_API_KEY" | curl --config - "$@"; }

oxy -X POST http://localhost:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-6-luna",
    "messages": [{"role": "user", "content": "hello"}]
  }'
```

To check the whole path without a provider key, run the same end-to-end test CI runs. It signs up a throwaway user, follows a magic link through Mailpit, gets an Oxy API key and asks the gateway's healthcheck model for "pong":

```bash
bash scripts/stack_smoke.sh
```

To go further by hand, the [workshop](docs/workshop/README.md) is a lab of about 80 minutes that starts from this quickstart and has you meet each control: a request the budget cannot cover, a secret stopped by DLP, a killed agent session, a revoked key, and the audit row each one leaves.

Before you run it for other people, [Operating Oxy](docs/operating.md) answers: [how long logs are kept and how they leave](docs/operating.md#how-long-are-the-logs-kept-and-how-do-they-leave-oxy), [what runs and where provider keys live](docs/operating.md#what-runs-and-where-do-the-provider-keys-live), [Kubernetes and more than one copy](docs/operating.md#can-it-run-on-kubernetes-or-as-more-than-one-copy), [what to watch](docs/operating.md#what-should-i-watch), [how an agent calls it](docs/operating.md#how-does-my-agent-call-it) and [when Oxy is the wrong choice](docs/operating.md#when-is-oxy-the-wrong-choice).

## Try it in a Codespace

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/heyvaldemar/oxy-llm-gateway?quickstart=1)

The codespace (4 cores, 16 GB) builds and starts the whole stack with the recording fake provider from `proofs/` in place of a model provider, so no key is needed and no request leaves the codespace. The stack runs on secrets generated for the codespace on its first start, not on the published development defaults, and on every start `.devcontainer/start.sh` makes a fresh demo organization, project, API key and agent session and puts them in the terminal's environment; none of it is stored in the repository. The dashboard opens on port 3080: sign in as `$OXY_DEMO_EMAIL`, and the link arrives in Mailpit on port 8025.

In a terminal:

<!-- codespace-requests:start -->
```bash
# curl reads the key from its standard input (--config -), so it never stands on
# curl's command line, where any user of the machine could read it with ps.
oxy() { printf 'header = "Authorization: Bearer %s"\n' "$OXY_API_KEY" | curl --config - "$@"; }

# 1. A request through the gateway; the fake provider answers
oxy -s -w '\nHTTP %{http_code}\n' localhost:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"gpt-6-luna","messages":[{"role":"user","content":"Summarize yesterday'\''s deploy log"}]}'

# 2. A request carrying a GitHub token, made up on the spot: DLP refuses it (451)
oxy -s -w '\nHTTP %{http_code}\n' localhost:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"gpt-6-luna","messages":[{"role":"user","content":"Deploy with token ghp_'"$(openssl rand -hex 18)"'"}]}'

# 3. Kill the demo agent session, then send one more request in it (410)
oxy -s -w '\nHTTP %{http_code}\n' -X POST localhost:8000/v1/agent-sessions/$OXY_SESSION_ID/kill
oxy -s -w '\nHTTP %{http_code}\n' localhost:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H "X-Oxy-Agent-Id: $OXY_AGENT_ID" -H "X-Oxy-Session-Id: $OXY_SESSION_ID" \
  -d '{"model":"gpt-6-luna","messages":[{"role":"user","content":"Delete the old backups"}]}'
```
<!-- codespace-requests:end -->

A demonstration, not a measurement: CI builds this devcontainer and runs these requests as printed, plus the smoke test (job **Codespace devcontainer, smoke and the README's requests**), and the measured claims are the [Proofs](#proofs). The session stays killed: a second run of the third request answers 404 for the kill and 410 again.

## Architecture

```
        ┌──────────┐                                 ┌─────────────────┐
Browser │   UI     │────────── HTTP :3000 ───────────│  Next.js 16     │
        │ (Next.js)│                                 │  + Turbopack    │
        └────┬─────┘                                 └────────┬────────┘
             │                                                │ SSR
             │                          ┌─────────────────────┘
             │ /auth/v1 + /rest/v1                            
             ▼                                                
        ┌──────────────────────────────────────────────────┐   
        │  nginx-postgrest :8080  (path-shape adapter)     │   
        │  /auth/v1/*  →  gotrue:9999                      │   
        │  /rest/v1/*  →  postgrest:3000                   │   
        └─────────┬─────────────────────────┬───────────────┘   
                  │                         │                  
                  ▼                         ▼                  
            ┌──────────┐              ┌──────────┐             
            │ GoTrue   │              │ PostgREST│             
            │ (auth)   │              │ (REST)   │             
            └─────┬────┘              └─────┬────┘             
                  │                         │                  
                  └────────────┬────────────┘                  
                               ▼                               
                      ┌─────────────────┐                      
                      │   Postgres 16   │                      
                      │  schema + RLS   │                      
                      └─────────────────┘                      
                                                               
        ┌─────────────────┐         ┌─────────────────┐        
   API  │  Engine :8000   │◄────────│  Redis 7        │        
        │  (FastAPI)      │         │  cache + state  │        
        └────────┬────────┘         └─────────────────┘        
                 │                                             
                 ▼                                             
        ┌─────────────────┐                                    
        │ OpenAI /Anthropic                                    
        │ /Gemini /Ollama │  outbound LLM calls                
        │ /vLLM           │                                    
        └─────────────────┘                                    
```

The same gateway code path runs against a hosted Supabase project (set `SUPABASE_URL` to your project) or against the bundled local stack (the default). PostgREST + GoTrue replace the equivalent Supabase Cloud services, sharing one JWT secret so tokens flow through to row-level security unchanged.

## Feature surface

What the gateway does today (heuristic where noted, best-effort, no SLA); what is not wired yet is listed under [Scope and honest limitations](#scope-and-honest-limitations):

- **Budgets** — a spend cap per project, reserved atomically before a request reaches a provider, from the request's size and the output limit it sets, and settled at the real cost after it (a stream that ends early, with no usage reported by the provider, is settled at no less than the amount reserved, so a client that cuts off a short answer is charged more than the answer cost; a request that reached a provider and got no answer stays charged at its reservation too, [what a budget counts](docs/security/budgets.md)); alerts at 80, 95 and 100%: by email through SendGrid when `EMAIL_ENABLED` and `SENDGRID_API_KEY` are set, and to the organization's Slack, Discord and Zapier webhooks enabled in its notification settings (tested against a recorded webhook, not a live workspace). The reservation is an estimate, not a bound. A request that sets no limit is reserved at 2,000 output tokens (4,096 for Anthropic and Gemini), and a file it carries or names at 50,000 input tokens, so a request can cost more than its reservation. It can then take the project past its cap, by what the requests already in flight cost above their reservations, and the next request is refused. Agents have budget fields in the schema, but the request path enforces the project's cap only
- **Kill switch** — best-effort stop on agent sessions, blocks further requests. The stop is for a session, not for the API key: the key keeps working, also for requests that name no session. To stop the agent itself, revoke its key; an agent with an account of its own is also suspended ([kill switch](docs/agents/kill-switch.md)). A key can stop a session and cannot lift a stop. A completed or failed session takes no more requests either. An MCP tool call is checked against it when the call names its session; a tool call without `agent_session_id` is not stopped, and neither is a call already sent
- **Tool approvals** — a tool marked `requires_approval` runs only after an owner or admin of the organization approved that exact call, and once ([design and limits](docs/adr/0001-tool-approval.md)). Decisions are made on the Approvals page of the dashboard or through the API
- **Keys and people** — an Oxy API key is for requests to models, tools and agent sessions, and does not manage the gateway: keys, the pause, privacy, providers, notifications and the team are changed by a signed-in person with the role for it, and only owners and admins issue keys ([SECURITY.md](SECURITY.md#how-oxy-handles-secrets-and-data)). A provider key the operator sets in the engine's environment serves only the organizations named in `OXY_SHARED_PROVIDER_KEYS`
- **Response caching** — deterministic requests (`temperature` 0) cached in Redis per organization for 7 days; a hit is still recorded and charged to the budget
- **Cost optimizer** — heuristic recommendations (model switch, caching, throttling) based on recent request logs
- **Request export** — the organization's request log as CSV (`GET /v1/exports/requests.csv`)
- **Privacy modes** — `zero_prompt_logging`, `metadata_only`, `debug_full`
- **DLP** — regex detection before a request leaves the gateway: API keys and tokens (OpenAI, Anthropic, AWS, Stripe live, GitHub, Slack, Google), JWTs, private keys and card numbers. Email addresses alone are not blocked.
- **Audit logs** — a `request_logs` row for every request whose key the gateway accepted, refusals included (by the budget, DLP, the kill switch, the per-minute and burst limits, a suspended organization, a body that is not JSON) and requests the provider could not serve (after an error status or no connection the reserved budget is returned; after a dropped connection or no answer it stays charged and the row says `no_answer`), kept when the key is revoked; and an admin audit log; a retention window per organization is stored (`/v1/privacy`)
- **Rate limiting and security headers** — per-key throttling, HSTS/CSP/etc.
- **Geo / IP protections** — header-first country/region blocking
- **Notification settings** — Slack, Discord and Zapier webhook URLs and events per organization are stored (`/v1/notifications/settings`); budget alerts are sent to them, see below for the rest
- **Self-hosted models** — a model named `vllm/<name>`, `ollama/<name>` or `local/<name>` goes to your own server, with no provider key: `VLLM_BASE_URL`, `OLLAMA_BASE_URL` or `LOCAL_HTTP_BASE_URL` say where (a server started with its own key gets it as `VLLM_API_KEY` and the like, or on the provider page). A local model bills nothing per token unless you set `LOCAL_PROMPT_PRICE_PER_MILLION` and `LOCAL_COMPLETION_PRICE_PER_MILLION` to what a million tokens cost you, and then a project's budget caps it like a hosted one. DLP, the kill switch, budgets and the audit trail run on it as on any other model, and the **local** proof measures that against the recording fake. Any other OpenAI-compatible endpoint, an inference gateway included, still goes through `OPENAI_API_BASE`.
- **Intelligence + security score** — heuristic dashboard signals (advisory only)

For the canonical mapping between feature, code, tests, and docs see `docs/product/FEATURE_MATRIX.yml`.

## Where it fits

Three public repositories, three places to stop an AI request before it does damage:

| Repository | Where it stands | What it enforces |
|---|---|---|
| [kubernetes-air-gapped-ai-agent](https://github.com/heyvaldemar/kubernetes-air-gapped-ai-agent) | inside a cluster with no route to the internet | the boundary at the tool server: the agent reaches tools only through MCP, models arrive as signed weights checked at admission |
| [kubernetes-llm-inference-gateway](https://github.com/heyvaldemar/kubernetes-llm-inference-gateway) | in front of self-hosted model replicas | routing by queue and cache across vLLM replicas behind the Gateway API Inference Extension, cost per token measured |
| Oxy (this repository) | in front of model providers, hosted or self-hosted | a budget per project, DLP, a kill switch for agent sessions, an audit row for every authenticated request |

Oxy speaks the OpenAI API on both sides, so an inference gateway like the second one can sit behind it as one more OpenAI-compatible provider. The three have not been run together yet.

## Proofs

`proofs/run_proofs.py` starts from a running stack whose engine sends every OpenAI-model request to a fake provider that records what it receives (`proofs/docker-compose.proofs.yml`). Each proof signs up its own users; secrets are generated at random on every run.

| Claim | Measured |
|---|---|
| A budget holds under a burst of concurrent requests | 541 requests, 100 at a time, against a $0.05 budget: the provider served 42 completions, exactly what the budget buys; overspend $0. After the budget worker's sync cycles, 0 of 20 more were served, and 0 of 20 after Redis lost the spend counter |
| DLP stops secrets before the provider | 11 secret types sent; 0 reached the provider; a clean control request did. A 400,018-character prompt built for the patterns' worst case was answered in 0.21 s; with a 1.1.0 pattern planted back, the email one or the JWT one, no answer came within 60 s, past the proof's limit of 10 s. A secret put in 21 places of a request to OpenAI, and in 20 of them through each of the Anthropic, Google and local adapters: 0 of those requests reached a provider |
| The kill switch stops a session | 251 requests started after `POST /v1/agent-sessions/{id}/kill` returned; 0 reached the provider; first blocked response 109 ms after the call. Another tenant's kill attempt answered 404. The killed session's row records who, when and why |
| A local model gets the same gateway | 12 requests for `vllm/proof-model` against a $0.02 budget, at a price of $0.0055 a request that the operator sets: the server served 3, exactly what the budget buys; overspend $0, 9 answered 402. 11 secret types sent to it: 11 refused with 451, 0 reached the server, a clean control request did. A killed session's next 5 requests answered 410; 0 reached the server. No provider key is configured anywhere |
| Each organization's requests leave with its own provider key | 80 Gemini requests alternating between two organizations, each with a Google key of its own in the vault, 40 in flight at a time: the recording fake saw 80 with the sender's own key, 0 with the other organization's and 0 with any other. With the key made a setting of the whole process again, as 1.1.1 had it, 23 of the 80 crossed |
| A request the provider fails to answer is audited, and one it may charge for stays on the budget | 9 requests to a project with a $0.05 budget, three answered by the recording fake with HTTP 500, three with a dropped connection and three with silence: 9 `request_logs` rows with the status `error`; the 3 answered with an error give their reservation back, the 6 that got no answer stay charged at it ($0.007128 in all), their rows marked `no_answer`, and the budget then bought all 35 requests it still could, the next one answered 402. With every failure giving its reservation back, as up to 1.1.12, those 6 cost the budget nothing |
| An MCP server is reached only where the operator allows | 4 addresses inside the stack (the fake provider under its own name, 127.0.0.1, the metadata address 169.254.169.254, Redis) refused with 400 at registration; a URL stored before the check refused when its tool was called (502); 0 requests reached inside. The server named in `MCP_ALLOWED_HOSTS` was registered and called (200) |
| A tool call passes its checks | 13 calls that must not run a tool: 13 answered as expected, 0 reached one; 11 calls that must run: 11 ran. 4 other spellings of a killed session's id in model requests: each answered 410, 0 reached the provider |
| A call that needs approval is sent once, and only after a person approved it | 15 calls that must not reach the tool (not yet approved, a changed parameter, the same call again, after a rejection, after an expiry, the server disabled or the session killed after the approval, and others): 0 reached it. 2 approved calls: 2 ran. 12 attempts to decide: 12 answered as expected, those of the agent, an API key, the service key, the requester and an owner of another organization refused. Ten identical calls at once after one approval: 1 reached the tool. 3 calls ran, and 3 log rows name who approved. Not part of the run named below: CI run [52425114922](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/52425114922) on 2026-12-29, pull request #85 at `2f0b760` |
| Tool answers | An MCP tool answered with secrets of 13 types as an object, a list, a string, JSON inside a text field and a number: 57 answers, 0 came back with the secret, 57 `tool_call_logs` rows. Nor did the arguments of 4 model tool calls carry one. Not part of the run named below: CI run [52419522263](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/52419522263) on 2026-12-29, pull request #84 at `9d3ea1e`, the code of 1.1.11 |
| A tool call's arguments and result stay out of its log | In `metadata_only`, `zero_prompt_logging` and `debug_full` with `OXY_DEBUG_FULL_LOGS` off, a canary went through a tool call in the model's answer (streamed and not), a served MCP call, a held one, approved and then run, and a refused one, and the caller got it back. 4 `tool_call_logs` rows in each mode: 0 with arguments or results, 0 with the canary. The approval request keeps the arguments, for the person who decides. Not part of the run named below: CI run [52425114922](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/52425114922) on 2026-12-29, pull request #85 at `2f0b760` |
| One tenant cannot act as another's agent | 25 requests carrying another tenant's agent and session ids: 25 refused with 403, 0 reached the provider, 0 logged against that tenant's agent |
| A revoked key stops at once | a key used a moment before (so cached) is revoked: 10 of 10 next requests refused with 401, 0 reached the provider |
| A key does not manage the gateway | with the organization paused by its owner, an API key and a developer's account each ask for a new key on both routes and to lift the pause: all refused, the number of keys unchanged, 0 requests reach the provider until the owner lifts the pause |
| The operator's provider key serves whom the operator names | with one organization named in `OXY_SHARED_PROVIDER_KEYS`, another one with no key of its own sends 5 requests: all answered 400, 0 reach the provider; the named one is served |
| Without Redis, nothing unchecked gets through | Redis paused for 8.2 s: 4 requests against a budget answered 503, 4 in a killed session 410 (decided by Postgres); 0 of the 8 reached the provider. 2 requests needing neither check were served |
| The browser cannot reach the engine's data | 27 database functions called through PostgREST with the public anon key and with a user's token: 0 callable; 41 tables, all with row-level security; 0 policies open to the browser roles |
| No key is stored in the clear | 32 tenants' keys checked against every name and value of 140 Redis keys: 0 found. One provider secret stored twice in the bundled vault: 2 different ciphertexts; one changed byte: refused |
| Every request with an accepted key is audited | 1,376 requests sent with a valid key by the proofs above, 1,376 `request_logs` rows, refusals and the 9 requests the provider failed included, 5 of them refused by the burst limit (429). A key revoked in the dashboard kept all 4 of its rows; `request_logs.api_key_id` is `ON DELETE SET NULL` |

`proofs/plant_violations.py` then plants, one at a time, the bug each proof exists for (a non-atomic reservation, a reservation that ignores the request's size, the old spend ledger that reset every minute, DLP switched off, the email and JWT patterns made quadratic again, the kill state ignored, another tenant's ids accepted, a revoked key left in the cache, fail-open checks when Redis is down, the database functions and an open policy re-granted to the browser roles, the cache named by the raw key, audit writes dropped, a dashboard revoke that deletes the key and cascades its audit rows, a burst-limited request left without its row, a killed session's row that forgets who killed it and why, a local model that needs a provider key again, a provider failure whose row and refund are queued where the error drops them, a local model's price ignored, the Gemini adapter's key a setting of the whole process again (two organizations' requests cross), every address counted as public for an MCP server, a tool call that trusts the stored URL, any member changing a tool's permissions, any public tool found by name, a browser role publishing a tool, a tool call that does not look at its agent session or at its server's settings, a paused agent or organization whose tool calls still go out, the kill switch's reading of a session id weakened, the vault's old AES-CBC with one all-zero IV, a tool call's arguments written to its log, a tool's answer or a key in it returned uncleaned, a call that needs a person sent without one, decided by the wrong one or released twice, an API key that makes keys or lifts the pause again, a developer who issues keys, the operator's provider key serving every organization, an unanswered request that gives its reservation back), requires that proof to fail, and restores the code. A proof that raises before its verdict is reported as not finished, with the end of its error output: it counts neither as catching the bug nor as missing it, and the run fails. CI runs both on every push and daily (job **Proofs, each shown its planted violation**) and keeps the JSON; the branch `status` keeps the last 30 days.

```bash
docker compose -f docker-compose.yml -f proofs/docker-compose.proofs.yml up -d --build --wait
python3 proofs/run_proofs.py
python3 proofs/plant_violations.py
```

Every number in this table, except in a row that names its own run, comes from one run: CI run [53075665425](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/53075665425) (job [Proofs, each shown its planted violation](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/53075665425/job/164353335220)) on 2027-01-01, on `release/1.1.13` at `951979a`, the code of 1.1.13 (what follows that commit is this table's text and the changelog), where all nineteen proofs held and all fifty-four planted violations were caught. The proofs bill `gpt-6-luna`, at $0.001188 a request. The stack is the default one, a single engine process on a GitHub-hosted runner. The latest run's numbers, with its run id, are in [`status.json`](https://github.com/heyvaldemar/oxy-llm-gateway/blob/status/status.json); they move a little from run to run (the kill switch's first refusal, the number of requests sent).

## Scope and honest limitations

- **No SLAs.** Uptime, latency, retention, savings, and security are all best-effort.
- **Intelligence, optimizer, forecasts, and scores are heuristic.** Treat them as advisory, not billing truth or compliance certification.
- **The vault shim uses pgcrypto's OpenPGP symmetric encryption with a configurable key** (AES-256, a fresh salt and IV per secret, a changed ciphertext fails to decrypt). It is not an AEAD construction and is weaker than Supabase's pgsodium-backed Vault. Review `db/supabase-compat.sql` before storing real provider keys in it.
- **Email auto-confirm is on by default** so signups work without SMTP. Disable `GOTRUE_MAILER_AUTOCONFIRM` and configure SMTP for any deployment that handles real users.
- **A budget is the project's total spend**, not a monthly allowance: nothing resets it. The Redis counter is the ledger; the budget worker copies it to `projects.current_spend` every 60 s, and if the counter is gone from Redis it resumes from that copy: with the budget worker running, at most the last minute's spend can then be spent again.
- **Not wired in this release.** These have code or schema in the repository but do not work end to end, and the dashboard does not offer them: accepting team invitations (`/management/team/invite/accept` answers 501; an operator adds members in `organization_members`); SSO sign-in (`/auth/sso/callback` answers 501, three database functions are missing); exporting a user's data (`/management/export-data` answers 501, its database function is missing); delivery to registered webhooks, and Slack, Discord and Zapier alerts other than the budget's; cost-spike auto-suspend (the worker reads a column that does not exist); every check of the anomaly worker, loop detection included (loops, bursts, sustained volume, tool-call spikes, high-risk tools, budget and DLP anomalies): its container starts without a database client and skips every cycle; scheduled deletion by the retention window; redeeming referral credits; cost attribution tags (nothing writes them); key-rotation headers; enforcing agent budgets, team-member caps and per-tool MCP limits; the usage counters of agents and their sessions (requests, tool calls, tokens, spend), which nothing adds to, so they stay at zero in the API; `allowed_roles` and `allowed_agents` on a tool or an MCP server, which are stored and which `/v1/mcp/invoke` does not read; agent templates (the engine serves no route for them); an organization's DLP mode (no setting exists, and a secret found in a request blocks it).
- **Costs are computed, not read from the provider's bill.** The tokens a provider reports are priced from the engine's table (standard tier, read from the providers' pages on 2026-12-31) or from `MODEL_PRICES`; a model in neither counts at the dearest rate in the table. Not counted: per-call fees of search models, separate rates for audio tokens, regional and FedRAMP uplifts, and discounts (cached input counts at the full input price, `flex` at the standard price). A request asking for a `service_tier` other than `auto`, `default` or `flex`, or for a prompt cache lifetime other than `30m`, is refused.
- **Without Redis the gateway refuses what it cannot check.** A request against a budget answers 503; a request in an agent session is decided by the session's row in Postgres, or refused. Other requests are still served, a little slower (the API key is looked up in Postgres).

## Tech stack

- Backend: Python 3.12, FastAPI, asyncpg-style PostgREST client (custom over httpx), structlog, Redis with Lua scripts for atomic budget operations
- Frontend: Next.js 16 (App Router, Turbopack), TypeScript strict, supabase-js + `@supabase/ssr`, Radix UI primitives, Tailwind
- Data: Postgres 16, PostgREST 12, GoTrue (Supabase Auth) v2
- Infra: docker-compose, nginx (path adapter), Caddy for TLS
- Tests: pytest (1632 offline tests), Playwright + Vitest on the UI

## Repository layout

```
oxy/
├── packages/
│   ├── engine/        # FastAPI gateway (routes/, core/, middleware/, providers/, workers/)
│   └── ui/            # Next.js dashboard (src/app/, src/components/, src/lib/)
├── db/
│   ├── schema.sql              # Golden schema (3000+ lines)
│   └── supabase-compat.sql     # Auth/vault/role shim for self-hosted Postgres
├── nginx/postgrest.conf        # URL-shape adapter for local stack
├── docker-compose.yml          # Local stack (14 containers)
├── docker-compose.prod.yml     # Deployment with TLS via Caddy
├── docs/                       # Operator documentation
├── scripts/                    # Dev menu, test runners, schema initializer
├── DEPLOY.md                   # Hosted-Supabase deployment guide
├── SECURITY.md                 # Cryptography, RLS, audit, incident response
└── DEV_NOTES.md                # Daily development workflows
```

## Running the tests

```bash
make test-core          # 1632 offline unit tests, about ten seconds
make test-integration   # requires a running engine + live external services
```

UI:

```bash
cd packages/ui
pnpm test               # vitest
pnpm test:e2e           # playwright
```

## Configuration

The dev stack ships local defaults in `docker-compose.yml`; `packages/engine/.env` and `packages/ui/.env.local` are optional overrides. Read [SECURITY.md](SECURITY.md) before exposing it. For a deployment others can reach, see `packages/engine/ENV.example` and `DEPLOY.md`. Key environment variables:

| Variable | Purpose |
|---|---|
| `SUPABASE_URL` | Point engine at hosted Supabase or local nginx (default `http://nginx-postgrest:8080`) |
| `SUPABASE_SERVICE_KEY` | Service-role JWT signed with `SUPABASE_JWT_SECRET` |
| `SUPABASE_JWT_SECRET` | Shared between GoTrue, PostgREST, and JWTs (default is dev-only) |
| `SUPABASE_VAULT_KEY` | key for `vault.create_secret` (pgp_sym_encrypt) in the compat shim |
| `REDIS_URL` / `REDIS_PASSWORD` | Cache and atomic state |
| `AUTHENTICATOR_PASSWORD` | PostgREST's database password. Unset, the database's first boot generates one (`db/03-authenticator-password.sh`) |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY` | Optional org-wide provider keys (or configure them per organization in the UI) |
| `MODEL_PRICES` | Optional. Your price for a model instead of the built-in table, as `model=input/output` in USD per million tokens, comma separated: `my-model=1.25/10`. Behind `OPENAI_API_BASE` name your models here: a model nobody has priced counts at the dearest rate in the table, and the engine logs `unknown_model_pricing` once for it |
| `GEMINI_API_BASE` | Optional. Another server that speaks Gemini's API, as `OPENAI_API_BASE` does for OpenAI-compatible endpoints (default Google's) |
| `ALLOWED_ORIGINS` | Browser origins allowed to call the engine (default `http://localhost:3000`) |
| `NEXT_PUBLIC_SITE_URL` | Public URL of the UI, used for sign-in redirects and metadata |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | Optional. Without them the Stripe endpoints answer 503 and everything else works |

## Dependencies

Dependabot proposes patch and minor updates once a week, once a release is seven days old, one grouped pull request per ecosystem: GitHub Actions, the engine's Python packages, the UI's npm packages and the Dockerfiles' base images. [`dependabot-automerge.yml`](.github/workflows/dependabot-automerge.yml) merges such a pull request once CI, with the proofs and the devcontainer, and CodeQL pass for its commit, and only when every dependency it moves is stated as a patch or minor update. The images pinned by digest in the compose files are checked each week by [`freshness.yml`](.github/workflows/freshness.yml), the fleet's freshness check. They are not refreshed automatically: a pin that fell behind fails that workflow, the fleet's heartbeat reports the red run (it watches every public repository's workflows, including a schedule GitHub switches off after 60 quiet days), and the bump is made by hand in a pull request that passes the same checks as any other.

Major versions are not proposed: each is a migration, made by hand in its own pull request. A known vulnerability is not left to them: CI runs `pip-audit` on the engine's requirements and `pnpm audit` on the UI's production dependencies (high and critical) on every push and pull request and every day, and fails when it finds one, whether its fix is a major version or not. Held back on 2026-11-15 and 2026-12-13, to be reviewed on **2027-02-15**:

- base images: Python 3.12 (3.15 is out) and Node 22 LTS (26 is out);
- engine: `anthropic` 2, `redis` 8, `stripe` 17, `structlog` 26 (`redis` stays on 5.2: with 5.3, concurrent commands queue behind each timeout while Redis does not answer, and the fail-closed proof timed out; `httpx` stays on 0.28: the newest `supabase` release, 2.34.1, requires `httpx<0.29`, so pip cannot install 0.29 beside it), and for development `pytest` 9, `pytest-asyncio` 1, `pytest-cov` 7, `black` 26, `isort` 9, `mypy` 2;
- UI: TypeScript 7, ESLint 10, Vite 8 with `@vitejs/plugin-react` 6, Vitest 5, jsdom 31, `@sentry/nextjs` 11, `framer-motion` 14, `lucide-react` 1, `sonner` 2, `@testing-library/jest-dom` 7, `@types/node` 26.

`pnpm-workspace.yaml` lifts three build-time packages past their advisories until the packages that pull them in ship the fixes: `glob` 14 and `minimatch` 11 under `@sentry/nextjs` 10 (its bundler plugins) and typescript-eslint, and `webpack` 5.104.1 or later, the peer of Sentry's webpack plugin. None of them reaches the running services.

## License

Apache License 2.0: [LICENSE](LICENSE) holds the license text unchanged, [NOTICE](NOTICE) the copyright.

## Authors

Oxy has two co-authors and maintainers, with an equal share in it. Both of us shaped every part of it, from the first idea to the architecture, and each of us brought a different side of the same decade in DevOps.

- **Tatiana Mikhaleva** ([DevOpsPink](https://github.com/DevOpsPink), [devops.pink](https://devops.pink)), Docker Captain: the developer experience. How a team gets from `git clone` to its first working key with one `docker compose up`, the dashboard where a project owner sees spend, keys and every refusal, and the documentation that makes the gateway's rules obvious before they bite.
- **Vladimir Mikhalev** ([heyvaldemar](https://github.com/heyvaldemar), [heyvaldemar.com](https://heyvaldemar.com)): the security model. What Oxy refuses and why, behind the budgets, DLP, the kill switch and the audit trail, and the proofs in CI that show each control holding, each one shown the bug it exists to catch.

See [MAINTAINERS.md](MAINTAINERS.md).

## Status

A reference implementation, not a managed service: there is no SLA, and the heuristic features (optimizer, intelligence, scores) are advisory. Issues and pull requests are welcome.
