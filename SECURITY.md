# Security Policy

## Supported versions

The `main` branch. Fixes land there; tags mark releases.

## Reporting a vulnerability

Report privately through GitHub: [**Security → Report a vulnerability**](https://github.com/heyvaldemar/oxy-llm-gateway/security/advisories/new) on this repository. Email to connect@valdemar.ai also works. The process is described at [heyvaldemar.com/security](https://heyvaldemar.com/security/).

You can expect an acknowledgment within 7 days. This project does not operate a bounty program; researchers who submit valid, responsibly disclosed reports receive public credit in the changelog.

## What Oxy is, and is not

Oxy is Apache 2.0 software and a reference implementation, not a hosted or certified service. No SOC 2, ISO 27001, HIPAA or similar certification applies to this code. Whoever deploys it is responsible for that deployment, its secrets and its data.

## How Oxy handles secrets and data

- **Provider API keys** are stored through `vault.create_secret`. On the bundled self-hosted stack that is the pgcrypto shim in `db/supabase-compat.sql`, keyed by `SUPABASE_VAULT_KEY`: OpenPGP symmetric encryption (`pgp_sym_encrypt`, AES-256, a fresh salt and IV for every secret, and a modification-detection code, so a changed ciphertext fails to decrypt). It is not an AEAD construction and it is weaker than Supabase's pgsodium-backed Vault; up to 1.1.0 the shim used AES-CBC with one all-zero IV and no integrity check (an existing database re-encrypts with the statement in the CHANGELOG, 1.1.1). On a hosted Supabase project, Supabase Vault is used.
- **Oxy API keys** are stored as SHA-256 hashes (`api_keys.key_hash`); only the prefix is shown after creation. A key carries at least 128 random bits, so a deliberately slow password hash would add nothing and cost time on every request.
- **An Oxy API key does not manage the gateway.** It is for requests to models, for tools and for an agent's sessions. Keys, the organization's pause, privacy mode, provider keys, prompts, notifications and webhooks, the organization and the team are changed by a signed-in person with the role for it, and the request log, its export and the administrator's log are read by one. Only owners and admins issue keys; any member revokes one. An operator whose scripts did this with a key can set `OXY_ALLOW_API_KEY_MANAGEMENT=true`. That weakens the gateway: whoever holds a key, an agent too, then manages it with the rights of the person who made the key (the administrator's log stays closed to keys). Up to 1.1.12 every key managed it.
- **Tenant isolation** relies on Postgres row-level security policies in `db/schema.sql`.
- **Prompt logging** follows the organization's privacy mode: `metadata_only` by default, `zero_prompt_logging` or `debug_full` on request. See `docs/security/privacy-modes.md`. A tool call's arguments and result follow it too: the audit log of tool calls (`tool_call_logs`) keeps them only in `debug_full` with `OXY_DEBUG_FULL_LOGS` enabled, with detected secrets redacted; an approval request keeps the arguments in every mode, for the person who decides, and a rejection's reason, and an agent session keeps what your own code writes on it (`initial_context`, `metadata`, `final_output`). The body of a provider's error answer, which can echo part of a request, and the body of the database's, which carries the values of the row that failed, are in the engine's log only in `debug_full` with `OXY_DEBUG_FULL_LOGS` enabled.
- **DLP** is regex-based: card numbers, API-key-like strings and JWTs are detected before a request leaves the gateway, and an email address together with an `api_key=` token. Every pattern is linear in the prompt's length (up to 1.1.0 two were quadratic: one long prompt held the gateway for minutes). It is a heuristic, not a guarantee. See `docs/security/dlp-checks.md`.
- **Cached responses** in Redis are compressed, not encrypted; `zero_prompt_logging` writes none (`docs/security/privacy-modes.md`). The cached record of an API key is encrypted with Fernet (`security_utils.py`).
- **Budgets** are reserved and settled with atomic Redis Lua scripts, so two concurrent requests cannot take the same room under a cap. A budget that cannot be checked (Redis down) is not spent: the request is refused with 503 and recorded.
- **Agent and session headers** (`X-Oxy-Agent-Id`, `X-Oxy-Session-Id`) are checked against the API key's organization; another tenant's ids are refused with 403. A killed session is refused whether or not Redis still holds its kill flag: the session's row in Postgres decides.
- **MCP servers** are registered and called only at a public address, or at one inside the operator's network named in `MCP_ALLOWED_HOSTS`; the name is resolved once, every address it resolves to is checked, the request goes to the checked address, and redirects are not followed (`core/outbound_url.py`). Only an organization's owners and admins register, change or delete them.
- **Tool approvals**: a call to a tool that needs approval is sent only after an owner or admin of the organization, signed in as a person and not the one who made the call, approved that exact call; one approval releases one call. An agent that reaches the tool server around the gateway is outside this: a network policy covers that. See `docs/adr/0001-tool-approval.md`.
- **Oxy API keys in Redis**: the cache is named by the key's SHA-256 and the key itself is encrypted inside the record; no key appears in Redis in plain text. Revoking a key drops its cached record at once.

## Local defaults are for local use only

`docker-compose.yml` ships development values: the JWT secret and the anon and service-role JWTs signed with it, `SUPABASE_VAULT_KEY`, the Postgres and Redis passwords, and auto-confirmed sign-ups with mail caught by Mailpit. That is why it publishes every port on 127.0.0.1 only. Before the stack is reachable by anyone else:

1. Set your own `SUPABASE_JWT_SECRET` and sign new anon and service-role keys with it.
2. Set `SUPABASE_VAULT_KEY`, `POSTGRES_PASSWORD` and `REDIS_PASSWORD`. PostgREST's own database password is generated on each install's first boot; set `AUTHENTICATOR_PASSWORD` to choose it instead.
3. Point GoTrue at a real SMTP server and set `GOTRUE_MAILER_AUTOCONFIRM` to `false`. If nobody new needs to register, close sign-up (`GOTRUE_DISABLE_SIGNUP: "true"`). While it is open, anyone who reaches the sign-up page gets an organization of their own, and a new project has no budget: do not share your provider keys with every organization (`OXY_SHARED_PROVIDER_KEYS`, which `docker-compose.yml` sets to `all`).
4. Serve everything over TLS; `docker-compose.prod.yml` and the `Caddyfile` show one way.

`DEPLOY.md` walks through a deployment others can reach.

## Credentials in this repository

The repository holds no real credentials. The JWTs in `docker-compose.yml` are signed with the published development secret. Key-shaped strings in tests and UI placeholders are fixtures: the example key from the AWS documentation and obviously fake `sk-…` strings.
