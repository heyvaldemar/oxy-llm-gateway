# Changelog

## [Unreleased]

A tool that needs approval now runs: once, for the exact call a person approved. Design and limits: `docs/adr/0001-tool-approval.md`.

### Added
- A call to a tool that needs approval (`requires_approval` on the tool or its MCP server) answers 202 with an `approval_id`. Once an owner or admin of the organization approves it (`POST /v1/mcp/approvals/{id}`), the same `/v1/mcp/invoke` answers 200 and the tool gets the call. A changed parameter, a second use, a rejection or an expiry sends nothing.
- The dashboard lists the requests at `/dashboard/approvals` and shows each exact call with the decision and what became of it.
- Who decides: an owner or admin of that organization, signed in as a person, who did not make the call. API keys, the anon key and the service key are refused.
- A request waits 1 hour; an approval has to be used within 10 minutes; a rejection holds for 1 hour; a session holds at most 20 waiting requests (429).
- The tool call log has a row for a call that was sent or refused; the row of an approved call is written before it is sent and names who approved it. A session's view lists `approvals` and `tool_calls` apart.
- A database trigger records every change of an approval requirement, also one made around the engine.
- A new proof, `approval`, makes 20 proofs, and its 15 planted violations make 69. 1632 offline engine tests.

### Fixed
- A tool's `usage_count` moves when its tool is called. The request to count it was never sent, and the error was dropped.
- The dashboard can create an agent. The form sent no `project_id`, so the engine refused every submission. It now has two steps with only the fields the engine acts on, says what limits an agent, and names the field an error is about.
- The buttons on the agents page work. Pause, resume, stop a session, stop all sessions and delete were refused by the engine, and "Create Your First Agent" on an empty list did nothing.
- A name already taken is answered 409 "Agent with this name already exists", not 500.
- The agents page shows only what is recorded: the request, tool call, spend, budget and last-active figures nothing writes are gone. A paused agent offers Resume, deleting an agent asks first, and the dead "New Agent" button is removed.
- The top menu scrolls on a narrow desktop window, and Approvals is visible at 1200 px.
- Send Invitation on the Team page and configuring SSO in Settings reach the engine, which refused both.
- A browser that had asked the engine nothing yet no longer has its first change refused, such as creating a project.
- A test fails if the dashboard sends a request that changes something past its request helper.
- Delete Account works; before, it only showed an error. It deletes the profile and the organization with its projects, API keys, the provider keys in use and logs, and the prompts the account published; the deleted API keys stop working at once. The sign-in record stays, and Settings says so.
- Text in dialogs, such as New Project, is readable: titles, labels and what you type were white on white.
- The dialog that deletes an agent says what the logs keep of it.
- The DLP document claims the one mode that exists (a finding blocks), and the landing page no longer says email addresses are detected.

### Removed
- The Budget Oracle in the New Project dialog. The engine has no route that answers it, so it showed the same built-in figures as a forecast. The budget is typed in, as when a project is edited.
- Dashboard code that no page used: the tool marketplace and anomaly panels, the SSO login form, the install prompt, an image component, and the billing hook with its four server routes.

### Changed
- Delete Account is refused with 409, and removes nothing, while the organization has other members or another organization holds records in the account's name, such as projects, keys, agents, invitations, or entries in its logs and approvals. The answer lists what holds it.
- A call that needs approval names a running agent session (`agent_session_id`); without one it is refused with 403. A call whose parameters the secret scan flags, or larger than 64 KB, is refused and not queued.
- Listing approval requests is for owners and admins; one request can also be read by the user who made the call.
- A tool's name is written the same way in the notification, the session view and the answer to a decision as in the request itself.

### Upgrading

Run `db/upgrade-1.2.0.sql` before the new engine starts (a database older than 1.1.8 runs the earlier scripts first):

```bash
docker compose stop
docker compose up -d postgres
docker compose exec -T postgres psql -U postgres -d oxy -v ON_ERROR_STOP=1 < db/upgrade-1.2.0.sql
docker compose up -d --build
```

The script adds columns to `tool_approvals`, three functions and two triggers, takes the browser roles' write access to that table away, and can run twice. On a database you do not run yourself, such as a hosted Supabase project, run it in its SQL editor as the owner role. A request that was waiting when you upgrade runs nothing: the agent calls again. An agent that calls such a tool needs its own account with the `developer` role, so a single operator needs two accounts.
## [1.1.13] - 2027-01-01

Security fixes. Upgrade recommended; 1.1.12 and earlier are affected. An Oxy API key, the thing an agent holds, managed the gateway: it could make itself a spare before being revoked, lift the organization's pause, read the request log, and change the privacy mode, the log retention, which providers are on and the webhooks. Secrets passed the scan in parts of a request it did not read, a request that outlasted the gateway's wait cost the budget nothing, and the operator's own provider key served whoever signed up.

After upgrading, look through each organization's API keys and revoke every one you do not recognize. Then check what a key could have changed: the pause, the privacy mode and log retention, which providers are on, notification settings and webhooks, the organization's settings, team invites and prompts.

Read before upgrading, several things that worked before are now refused:
- An API key is for requests to models, tools and agent sessions. It gets 403 on managing keys, on changing the pause, privacy mode, which providers are on, the organization or prompts, on notifications and webhooks, the team, the request log, its export and the administrator's log. Sign in and send the session's access token instead. `OXY_ALLOW_API_KEY_MANAGEMENT=true` gives keys these routes back, all but the administrator's log. It weakens the gateway: whoever holds a key, an agent too, then manages it with the rights of the person who made the key.
- Only an owner or admin creates an API key (`POST /v1/api-keys`, `POST /management/key`), and only an owner or admin resumes a suspended agent. Any member still revokes a key and suspends an agent.
- A provider key in the engine's environment serves only the organizations named in `OXY_SHARED_PROVIDER_KEYS`: their ids, comma separated, or `all`. Unset, it serves nobody, and an organization with no key of its own gets 400. `docker-compose.yml`, which listens on 127.0.0.1 only, sets `all`. `docker-compose.prod.yml` does not start without a value in `.env`, which may be empty (`DEPLOY.md`). The same holds for the keys of your own model servers (`VLLM_API_KEY` and the like).
- A request that reached a provider and got no answer stays charged at its reservation: a dropped connection, a timeout, or a 408, 504 or 524. Up to 1.1.12 the reservation was returned. The request's row says `no_answer`, and its cost is that estimate. `PROVIDER_TIMEOUT_SECONDS` (default 60) sets how long the gateway waits for a whole answer ([what a budget counts](docs/security/budgets.md)).
- A request that names a completed, failed, cancelled or timed-out agent session is refused with `410 session_finished`, and stopping such a session answers 409.
- `messages`, `tools` and `functions` must be lists of objects: anything else is refused with 400 `INVALID_REQUEST_SHAPE`.
- `/metrics` no longer opens with the password `changeme`. It answers 403 until `METRICS_PASSWORD` is set.

### Security
- The routes that manage the gateway need a signed-in person with the role for it. Up to 1.1.12 an API key was enough, with the rights of whoever made it.
- A developer's account could issue keys through `POST /management/key`, and so replace one that had been revoked.
- The secret scan reads everything a provider receives: every string, key and number of the request body, tool definitions of any shape, `metadata`, `user`, fields the gateway does not know, the arguments of tool calls sent back as history, and the model's name. Up to 1.1.12 much of the body went unread. The bytes of a picture, sound or file in the field that holds them are still not searched ([DLP checks](docs/security/dlp-checks.md)).
- A request the provider had and did not answer no longer gives its reservation back. Up to 1.1.12 requests that outlasted the gateway's 60 s wait could go on past a project's budget without limit.
- An organization that signs up cannot spend the operator's provider key unless the operator names it.
- A finished agent session takes no more requests.
- A model the gateway sends to a hosted provider is priced from the table or `MODEL_PRICES`, also when its name begins like an open-weight one (`llama`, `mistral`, `qwen`, `deepseek`, `gemma`, `phi`), for example behind `OPENAI_API_BASE`. Up to 1.1.12 such a model got the local model's price, zero unless the operator set one, and no budget stopped it.

### Fixed
- A request whose `messages` or `tools` had the wrong shape could answer 500 and leave no `request_logs` row.
- `docker-compose.prod.yml` starts on a server with two CPUs, the size DEPLOY.md recommends. The engine asked for up to four, and Docker refuses a limit above what the server has.
- SECURITY.md and the dashboard's security page said cached responses are encrypted. They are compressed, not encrypted, as `docs/security/privacy-modes.md` says; only the key inside a cached key record is encrypted.

### Added
- The `keyrights` and `sharedkeys` proofs, and planted violations for them and for the reservation of an unanswered request.
- An entry in the administrator's log says whether a person or an API key made the change.
- Issuing and revoking a key from the dashboard (`POST` and `DELETE /management/key`) writes an entry to the administrator's log, as `/v1/api-keys` does.
- `ANTHROPIC_API_BASE` names another server that speaks the Anthropic API, as `OPENAI_API_BASE` does for OpenAI.
- 54 planted violations, up from 48, and 1539 offline engine tests. Every proof held and every violation was caught in [CI run 53075665425](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/53075665425), and the README's proofs table has that run's numbers.

## [1.1.12] - 2026-12-31

Security fixes: a secret in the arguments of a model's tool call could still reach the caller, and the response cache did not follow the organization's privacy mode. Upgrade recommended. 1.1.11 and earlier are affected. The release also fixes streamed answers from local models, makes the audit log keep a row in more cases, and changes how requests are priced and how much the budget reserves.

Read before upgrading, the way requests are priced changed:
- The budget reserves from a request's size and the output limit it sets (`max_tokens`, `max_completion_tokens`, times `n`), not only from the number of messages: a long prompt, a large limit or an image can now be refused with 402 where it was admitted before. The input is never reserved below the old estimate. An image is reserved at 10,000 tokens (50,000 for `gpt-4o-mini`) and a file or document at 50,000 on top of its bytes, whatever they hold. A request that sets no limit is reserved at 2,000 output tokens (4,096 for Anthropic and Gemini) and can cost more than was reserved.
- A model the price table does not know counts at the dearest input and output rates in the table (before: $10 and $30 per million). If `OPENAI_API_BASE` points at another provider, give your models their prices in `MODEL_PRICES`, for example `MODEL_PRICES=my-model=1.25/10`; the engine logs `unknown_model_pricing` once for each model that has none. Local models are priced as before.
- A request with a `service_tier` other than `auto`, `default` or `flex` is refused with 400. An answer the provider says it served on a dearer tier counts at the dearest rates.
- A request asking for a prompt cache lifetime other than `30m` (`ttl: "12h"`, for the request or for a part of it) is refused with 400: OpenAI bills writing such a cache at 2.5 times the input price, which is not counted.
- The table has the providers' current models and their prices, read on 2026-12-31. `gpt-4o` is now $2.50 and $10 per million (was $5 and $15) and `claude-opus-4-6` $5 and $25 (was $15 and $75).
- Token counts follow what the providers bill: Gemini thinking and tool-use tokens, Anthropic cache reads and writes, also in streams, and input written to a provider's cache above the input price.

### Security
- A tool call's arguments are searched with their JSON escapes read, whether or not they parse; arguments that do not parse and hold a secret are withheld. The log of a flagged call is given the cleaned arguments.
- The arguments of a streamed answer's tool calls are scanned and a finding is recorded, as for its text; each choice's text is read on its own. In an agent session a flagged call is also entered in `tool_call_logs`, without its arguments.
- The name of a tool a model's answer calls is checked for secrets like its arguments; the tool call log and the engine log keep it redacted, or a fixed label for a name with control characters, a very long one, or one where a finding is left after redaction.
- The response cache, which keeps whole answers, follows the privacy mode. In `zero_prompt_logging` nothing is written to it and nothing is served from it, also when the organization's mode cannot be read. In `metadata_only` (the default) and `debug_full` it works as before. Up to 1.1.11 the mode was not looked at.
- Up to 1.1.11 the answer to a failed MCP tool call could carry the server's URL and the error's text as it came, and a refused address was named to the caller. The answer now says only that the server cannot be reached or that the address is not allowed, secrets found in an error's text are replaced, also when registering a server fails, and the address stays in the engine's log. The organization's members still see a server's URL where the MCP routes list servers and tools.

### Fixed
- A tool call that fails, and one a high-risk tool refuses for a secret in its parameters, is recorded in `tool_call_logs`. Up to 1.1.11 neither left a row: the route raised, and FastAPI dropped the write.
- A request refused by the per-minute limit has its `request_logs` row.
- A streamed request has its `request_logs` row and its reservation settled however the stream ends. A stream that ends early, with no usage reported by the provider, is counted at no less than the amount reserved for it, so a client that cuts off a short answer is charged more than the answer cost.
- A streamed answer from a local model (`ollama/`, `vllm/`, `docker/`, `local/`) reaches the client: each server-sent event ends with a blank line, which is what clients read them by.
- A streamed request to an Ollama server that cannot be reached is recorded as an error, and the client receives the same stream error as for other providers.
- A request's model name is checked before the request is processed (a string of 1 to 512 characters without control characters, otherwise 400 `invalid_request`), and the audit row is written whatever the name is.
- The audit row of a request refused before its body is parsed reads at most 1 MiB of it and keeps at most 512 characters of the model name.
- `RATE_LIMIT_PER_MINUTE` in the engine's environment is read, as `DEPLOY.md` and `ENV.example` describe it.
- A stopped session's `410 session_terminated` carries a hint, at `/v1/chat/completions` and for tool calls: it was stopped, do not retry or open a new session, contact the operator. The message no longer tells the caller to create a new session.
- If you run your own models: a streamed request to vLLM, Docker Model Runner or a `local/` server now keeps your `max_tokens` and `temperature`, and one to Ollama your `tool_choice`, as a request without streaming did. Before, the server never got them and used its own settings, so streamed answers can now be shorter than they were, and can differ.
- A streamed answer from OpenAI is costed from the tokens the provider reports, reasoning tokens included: the gateway asks for them (`stream_options.include_usage`) and keeps the extra chunk from a client that did not ask for it with `include_usage: true` (any other value is replaced with `true`). Before, the cost was estimated from the visible text. A server set with `OPENAI_API_BASE` that refuses the field is asked again without it, and a stream that reports no usage is estimated as before and logged (`stream_usage_missing`).

### Added
- Proofs of the per-minute limit, of a stream cut short, of the arguments of a streamed tool call, of a model's name and of the response cache under the privacy mode.
- The `budget` proof also sends a request too large for its budget, and a planted violation ignores the request's size.
- 48 planted violations, up from 42. Every proof held and every violation was caught in [CI run 53009109816](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/53009109816), and the README's proofs table now has that run's numbers.
- `status.json` names the secret types the DLP proof sent (`dlp.secret_type_names`), next to their count.
- 1172 offline engine tests.
- A planted violation now has three outcomes: caught, missed, or the proof did not finish. A proof that raises reaches no verdict, fails the run under that name with the end of its error output, and no longer stops the proofs after it. The public summary and the status page name only what raised and where; keys and tokens are removed from the error and the traceback the run keeps. An answer a proof does not expect is named with its status and text, and a proof that does not hold prints the last answers outside 2xx it got.
- The proofs, the recording fake provider, the Codespaces demo and the commands in the README and the scripts use current models (`gpt-6-luna`, `gemini-3.8-flash`), the first two named once in `proofs/example_models.py`. The healthcheck prompt the scripts send stays on `gpt-4.1-mini`, the one model the gateway answers it for without calling a provider. The workshop keeps the models of the release it checks out.

### Not covered
- A streamed answer is still not checked before it reaches the caller: what is found in it is only recorded.
- The kill switch stops an agent session, not an API key: the key keeps working, also for requests that name no session. To stop the agent itself, revoke its key.

### Upgrading
- No database change. One new optional setting, `MODEL_PRICES`. Upgrade with `docker compose up -d --build` (production: `docker compose -f docker-compose.prod.yml up -d --build`).
- Treat a secret that a model put into a tool call before the upgrade as seen by the caller, and rotate it.
- Tool calls that failed before the upgrade have no row in `tool_call_logs`, so none holds their error's text. The engine's log has them as `tool_invocation_url_refused`, `tool_invocation_connect_failed`, `tool_invocation_timeout`, `tool_invocation_http_error` and `tool_invocation_failed`. Calls refused for a secret in their parameters left no row either; they are there as `dlp_tool_input_threat`.
- Answers cached before the upgrade expire on their own within 7 days, and `zero_prompt_logging` no longer serves them. To delete them at once (production: add `-f docker-compose.prod.yml` after `docker compose`): `docker compose exec redis sh -c 'export REDISCLI_AUTH="$REDIS_PASSWORD"; redis-cli --scan --pattern "response_cache:*" | xargs -r redis-cli del; redis-cli bgrewriteaof; redis-cli bgsave schedule'`.
- `request_logs.status` has a new value, `interrupted`, for a streamed answer that ended before its end. Its `threat_type` then says why (`client_disconnected`, `session_killed` or `kill_switch_unavailable`), unless it already names a finding. Reports that group by `status` will see it.
- `ENV.example` up to 1.1.11 carried `RATE_LIMIT_PER_MINUTE=60`, and the engine did not read it. It does now. If your `packages/engine/.env` was copied from that file and `ENVIRONMENT` is not `production`, the limit per key becomes 60 a minute instead of 6000: remove the line to keep 6000. Any other value written there takes effect as well, in production too.
- A request whose model name holds a control character or is longer than 512 characters is now refused with 400.

## [1.1.11] - 2026-12-29

A security fix: a secret could still reach the caller in what the gateway returns. Upgrade recommended. 1.1.10 and earlier are affected.

### Security
- A tool's answer (`/v1/mcp/invoke`) and the arguments of a model's tool call (`/v1/chat/completions`, not streamed) could reach the caller with a secret in them, whole or in part, in some cases although the call was reported as redacted.
- Some answers that held a secret failed with a `500` after the tool had run, and left no row in the tool call log. An answer that cannot be cleaned is now replaced by `{"redacted": true}`. A call that ran is logged before its answer is built, so an answer that cannot be sent no longer takes its row with it.
- A private key is now removed together with the whole value that holds it, as the audit log already did.
- Detection now covers the longer OpenAI keys (`sk-proj-`, `sk-svcacct-`, `sk-admin-`), encrypted and PGP private keys, and the `END` line of a key on its own.

### Changed
- The wider patterns apply to requests too: a key whose DLP mode is `block` (the default) now refuses a request that carries one of these, and a high-risk or critical MCP tool refuses it as a parameter.

### Upgrading
- No database change and no new setting. Upgrade with `docker compose up -d --build` (production: `docker compose -f docker-compose.prod.yml up -d --build`).
- Treat a secret that a tool returned through `/v1/mcp/invoke`, or that a model put into a tool call, before the upgrade as seen by the caller, and rotate it.
- A client that reads these values should expect `[REDACTED_PRIVATE_KEY]` in place of a whole value that held a key, and `{"redacted": true}` in place of an answer that could not be cleaned.

## [1.1.10] - 2026-12-28

The production stack of `DEPLOY.md` step 5 (`docker-compose.prod.yml`) comes up. In no release from 1.0.0 to 1.1.9 did it.

### Fixed
- The engine did not start, for three reasons. Compose ran it with `--loop uvloop`, which the image does not have ([CI run](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/52355337810)). Past that, in production mode it refused an ordinary Redis password ([CI run](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/52357323597)). Past that, its image lacked the `core`, `integrations` and `templates` folders: `docker-compose.yml` mounts the sources over the image, so development never saw it.
- The interface did not start ([CI run](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/52363898367)). `Dockerfile.ui` filtered a package that does not exist, so the image was built without the interface and the build passed. `pnpm` downloaded itself at the first start, on a read-only filesystem. The `NEXT_PUBLIC_*` settings never reached the build, `pnpm prune --prod` removed Next.js, and Compose required a file `DEPLOY.md` never asks for.
- The rest of the stack: Redis had no password to start with; the dashboard's health check asked for a path that does not exist; Caddy refused its configuration; the workers had no way out to the database; the settings of `DEPLOY.md` refused the domain; and the proxy sent `/billing`, `/auth/sso` and `/organizations` to the dashboard.

### Added
- CI brings the production stack up from a clean clone, as `DEPLOY.md` says, and starts the engine's image with no sources mounted over it, after seeing an image without `core/` fail.

### Changed
- The pinned `python:3.12.16-slim` image, the base of the engine's image and of the proofs' fake provider, moved to the digest the tag points at now (`sha256:df5f432edede`).

### Upgrading
- `DEPLOY.md` says that the production file has no database and serves a hosted Supabase. Read its steps 3 and 5 again: both `.env` files need more than before.
- Upgrade with `docker compose -f docker-compose.prod.yml up -d --build`.
- In production mode `REDIS_URL` has to carry a password, and `docker-compose.prod.yml` builds that URL from `REDIS_PASSWORD`. A `/`, `?` or `#` in the password breaks the address: generate it with `openssl rand -hex 32`.

## [1.1.9] - 2026-12-28

A privacy fix in the audit log of tool calls. Upgrade recommended, and check the rows earlier releases wrote (Upgrading).

### Security
- The audit log of tool calls (`tool_call_logs`) follows the organization's privacy mode, in the gateway and in the MCP routes: a call's arguments and result are kept only in `debug_full` with `OXY_DEBUG_FULL_LOGS` enabled, with detected secrets redacted. Up to 1.1.8 they were written in every mode: the arguments of MCP calls and of model tool calls in which a secret was found, as they were sent, secrets included, and the results of MCP calls.
- Two places keep content in every mode, on purpose, and `SECURITY.md` now says so: an approval request (the arguments in `tool_approvals.parameters`, for the person who decides, and a rejection's `rejection_reason`), and what your own code writes on an agent session (`initial_context`, `metadata`, `final_output`).
- `docs/security/dlp-checks.md` now says what is not scanned: a streamed answer is not checked before it reaches the caller, and the arguments of its tool calls are not scanned at all.

### Added
- The `toollog` proof: a canary sent through every way a tool call is written down, in each privacy mode, with six planted violations.

### Fixed
- Decisions on approval requests now reach the audit log of tool calls: an approval as `success`, with a note that the call has not run, and a rejection as `blocked`. Up to 1.1.8 the database refused these rows. `tool_approvals` has who decided and when (`approved_by`, `approved_at`), for rejections too.

### Upgrading
- Upgrade with `docker compose up -d --build`: without `--build` Compose starts the images built before. `docker-compose.prod.yml` as shipped does not start, in this release and in the earlier ones: its engine asks for `uvloop`, which the image does not have ([CI run](https://github.com/heyvaldemar/oxy-llm-gateway/actions/runs/52355337810)); past that, in production mode it refuses an ordinary Redis password, and its image lacks the `core`, `integrations` and `templates` folders. The fix is in #81. If you run an adapted copy of that file, it needs `--build` too.
- Rows written by earlier releases keep what they held: this release deletes and rewrites nothing. The commands below are for the bundled Postgres of `docker-compose.yml`. `docker-compose.prod.yml` runs no database: there, as with any hosted Supabase, paste the SQL between the quotes into the Supabase SQL editor. Count the rows that hold content in organizations that are not in `debug_full`:

```bash
docker compose exec -T postgres psql -U postgres -d oxy -c "SELECT count(*) FROM tool_call_logs t JOIN organizations o ON o.id = t.organization_id WHERE o.privacy_mode <> 'debug_full' AND (t.input_parameters <> '{}'::jsonb OR t.output_result IS NOT NULL);"
```

- To clear them, run this yourself:

```bash
docker compose exec -T postgres psql -U postgres -d oxy -v ON_ERROR_STOP=1 -c "UPDATE tool_call_logs t SET input_parameters = '{}', output_result = NULL FROM organizations o WHERE o.id = t.organization_id AND o.privacy_mode <> 'debug_full' AND (t.input_parameters <> '{}'::jsonb OR t.output_result IS NOT NULL);"
```

- Both commands leave out the organizations in `debug_full`. Their earlier rows stay as they were written, without redaction.
- If you never turned `OXY_DEBUG_FULL_LOGS` on, nothing should have been kept for any organization: drop `o.privacy_mode <> 'debug_full' AND` from both.
- If the count is not zero, treat the keys and passwords that passed through tool calls as readable by anyone who can read the database or its backups, and replace them. Backups made before the cleanup still hold the rows.

## [1.1.8] - 2026-12-28

Security fixes in the MCP tool routes and the kill switch. Upgrade recommended.
All of them concern signed-in users and agents of an installation; none is reachable without an account. Where sign-up is open, as in the local defaults of `docker-compose.yml`, anyone who can reach the server can create one.

### Security

The fixes cover, in the routes under `/v1/mcp`:

- who may change a tool's permissions;
- which tools an organization can see and call by name;
- the agent session named by a tool call;
- a paused agent or organization;
- the settings of the MCP server a tool belongs to;

and the kill switch on an agent session, for tool calls and requests to the model alike.

A database that already ran `db/schema.sql` needs `db/upgrade-1.1.8.sql`: see Upgrading.

### Changed

- **An MCP server's approval requirement now applies to the calls to its tools**, and a disabled server's tools answer 403. Before, only the tool's own setting was read. Approving a call still does not release it (see README, "Not wired in this release"), so a tool behind a server with `requires_approval` stops running until the requirement is taken off.
- A tool call that names an agent session is refused when the session is not the organization's (403) or has been killed (410), and with 503 when neither Redis nor the database can say.
- A tool call is refused with 403 while the organization, or the agent of the call's session, is paused, as a request to the model already is. A call that names no session names no agent: only the organization's pause applies to it.
- Public tools are the platform's only (no organization): `GET /v1/mcp/tools`, a tool's card and `POST /v1/mcp/invoke` show and call an organization's own tools and those, and its own wins when the names match.
- 815 offline engine tests, 771 before (44 more, all in `tests/test_mcp_access.py`); 1 is skipped without `OXY_API_KEY`. A new proof, `mcpaccess`, makes 14 proofs; 7 new planted violations make 32.

### Upgrading

A database older than 1.1.7 runs `db/upgrade-1.1.7.sql` first. Then stop the stack, run the script, start 1.1.8:

```bash
docker compose stop
docker compose up -d postgres
docker compose exec -T postgres psql -U postgres -d oxy -v ON_ERROR_STOP=1 < db/upgrade-1.1.8.sql
docker compose up -d --build
```

The script changes two row-security policies and no data, and can run twice. On a database you do not run yourself, such as a hosted Supabase project, run it in its SQL editor as the owner role.

## [1.1.7] - 2026-12-21

Tightened default function privileges.

### Security

- Tightened default function privileges (#69). A database that already ran `db/schema.sql` keeps its old privileges until `db/upgrade-1.1.7.sql` runs: see Upgrading.

### Changed

- PostgREST in `docker-compose.yml` runs with `PGRST_DB_PREPARED_STATEMENTS: "false"`. A stack started from that file takes it with `docker compose up -d postgrest`; a PostgREST of your own needs the same variable.
- fastapi 0.168.0 and uvicorn 0.56.0 (#70), the actions in the CodeQL and Scorecard workflows (#71) and the UI's 19 updates (#72): Dependabot's run of 2026-12-20.
- 771 offline engine tests, 762 before (9 more, all in `tests/test_function_privileges.py`). 1 is skipped without `OXY_API_KEY`. The 13 proofs are unchanged; the planted violations are 25, 22 before: CI run 50706104277 on 435d1e3.

### Upgrading

`db/schema.sql` runs once, on a fresh volume, so a database made by an earlier release needs `db/upgrade-1.1.7.sql`, and the engine and the database change together: stop the stack, run the script, start 1.1.7.

```bash
docker compose stop
docker compose up -d postgres
docker compose exec -T postgres psql -U postgres -d oxy -v ON_ERROR_STOP=1 < db/upgrade-1.1.7.sql
docker compose up -d --build
```

The script is one transaction and can run twice. It also repeats the schema's closing `REVOKE` and `GRANT` over the functions in `public`: a function of your own that a browser role has to call needs its own `GRANT` after it. On a database you do not run yourself, such as a hosted Supabase project, run the script in its SQL editor as the owner role.

## [1.1.6] - 2026-12-14

What a failed call to the database or to a mail service says stays out of the log, and an answer to the client no longer repeats the database's text. PostgREST fills the body of a failed write with the values of the row (`Key (email)=(someone@example.com) already exists.`); up to 1.1.5 the engine wrote that body to its log in every privacy mode, and wrote the address an e-mail was going to beside the mail service's answer.

### Security

- The database's error body is out of the log (#65). Up to 1.1.5 it was written, in every privacy mode, by key creation (twice) and the status check in `main.py`; by the lookup of a provider's key and the vault's decryption in `routes/proxy.py`; by the sign-up's profile, the onboarding call (its refusal's message can echo a refused value) and the profile's metadata update in `routes/auth.py`; by creating and accepting an invitation in `routes/team.py` (the row carries the invitee's address and the token's hash); and by the subscriptions query in `workers/dunning_emails.py`. The onboarding call also logged the first 200 characters of every answer, successful ones too, and that answer carries the new organization's API key. A log line about a failed database call now says the HTTP status, PostgREST's error code and the request id, each only when it is a short token. The body is logged only for a call made for an organization in `debug_full` while the operator's `OXY_DEBUG_FULL_LOGS` is on, and never for a call that is not for an organization, such as a sign-up.
- A recipient's address is masked in the log (#66): `p***@example.com`, the first letter and the domain, in 16 log lines of `routes/billing.py`, `routes/team.py`, `routes/sso.py`, `workers/budget_alerts.py` and `workers/dunning_emails.py`. A mail service's refusal (SendGrid, Resend) is logged by its HTTP status and not by its body, which can echo the recipient. Both come whole only while `OXY_DEBUG_FULL_LOGS` is on.
- The client is no longer told what the database said (#66). The status check answered with the first 500 characters of the database's body and the onboarding call with PostgREST's `message`; both carry the values of the failed row. They answer `Database query failed (HTTP 400, code 22P02, request id ...)` and `Database error (HTTP 400, code 22P02, request id ...)` now: what failed and the tokens the log line carries, so one finds the other. The HTTP status of the answer is unchanged.
- Measured: `tests/test_db_error_bodies_privacy.py` (49 tests) plants a canary in the body of the database's answer and looks for it in the log through the real handlers; 33 of the 36 tests that drive the handlers fail on 1.1.5 (the other 3 are `debug_full` with the switch, where the body belongs). `tests/test_email_and_client_errors_privacy.py` (25 tests) plants a canary in a recipient's address and in the database's answer and looks for it in the log and in what the client receives; all 25 fail without #66. A test in each file fails on any log line that reads an answer's body by hand or carries an address unmasked.

### Changed

- An operator who read the database's errors, or the recipients' addresses, in the log now reads the status, the code, the request id and a masked address there, and turns on `debug_full` with `OXY_DEBUG_FULL_LOGS` to read the rest.
- 762 offline engine tests, 688 before (74 more: 49 and 25 of them the two files above). 1 is skipped without `OXY_API_KEY`. The 13 proofs and the 22 planted violations are unchanged: CI run 49131241631 on 0325558.

`get_user_organizations` still logs the database's body in the development environment only.

## [1.1.5] - 2026-12-13

A provider's error answer stays out of the log unless the organization asked for `debug_full`. The body of an error is the provider's own free text and can echo part of the request; up to 1.1.4 the Anthropic adapter wrote the first 500 characters of it to the log in every privacy mode, unredacted.

### Security

- The Anthropic adapter logged `error_body`, the first 500 characters of the answer to a refused request, for every error status in every privacy mode, with nothing removed from it; for an error event inside a stream it logged the provider's message, and for a line of a stream it could not parse the line itself. Two more places wrote the same text: the request path logged the body again for any adapter whose `httpx.HTTPStatusError` it caught (so fixing the adapter alone changes nothing), and the OpenAI and Google adapters logged a 500-character body of theirs: OpenAI's with the key removed and a body that looks like it carries a secret withheld, Google's with the key removed, both otherwise as it came. `docs/security/privacy-modes.md` promises no prompt or response text in `zero_prompt_logging` and `metadata_only`.
- A log line about a provider's error now says the HTTP status and a redacted message (`log_error_safe`) and no body. The body is logged only when the organization's privacy mode is `debug_full` and the operator set `OXY_DEBUG_FULL_LOGS`, the two conditions under which `request_logs` keeps prompt text, and then with the provider's key removed. `zero_prompt_logging`, `metadata_only`, a mode nobody defined and a provider built without a mode all log no body. The registry hands the organization's mode to the adapter it builds (`get_provider_for_model(..., privacy_mode=...)`). An operator who read provider errors in the default mode's log now reads the status there and turns on `debug_full` with the switch to read the rest.
- Measured: `tests/test_provider_error_bodies_privacy.py` (65 tests) plants a canary in the body of each provider's error, in the error event and in an unparseable line of an Anthropic stream, and fails when the canary reaches any log line or the message of the exception that carries the error on; 57 of the 65 fail on 1.1.4. It checks the request path of all three providers in both private modes, and that `debug_full` with the switch still logs the body, without the key, and without the switch does not. With the adapters fixed and the request path as it was, 7 fail. A last test fails on any adapter or handler that writes `error_body=` by hand again.

### Fixed

- An error status in an Anthropic stream raised `httpx.StreamClosed` instead of the HTTP status, and the status was never logged: the adapter read the error's body after the stream had closed, the fault OpenAI's adapter had until 1.1.3. The body is read while the stream is open.
- The exception raised for an Anthropic stream's `error` event no longer carries Anthropic's message: the request path logs an exception's message, and it was the provider's text.

### Changed

- uvicorn 0.55.0 (#60), the half of Dependabot's #58 that installs. httpx stays on 0.28.1: the newest supabase release requires `httpx<0.29`, so pip cannot install 0.29 beside it; Dependabot leaves httpx's minor updates alone and the README's Dependencies section lists it with the other held-back versions.
- 688 offline engine tests, 622 before (66 more, 65 of them the file above and one parametrization of an OpenAI stream test that now checks both modes).

## [1.1.4] - 2026-12-02

A request the provider could not serve is audited, and the budget reserved for it comes back.

### Fixed

- A request that the provider answered with an error, that could not reach the provider, or for which no provider could be built left no `request_logs` row, and the budget reserved for it stayed counted as spent. The row and the refund were queued as a background task right before an error was raised, and FastAPI does not run the background tasks of a request that raises. The refusals the gateway makes itself were fixed in this way earlier (awaited, so that the audit trail does not depend on background tasks); the five handlers for the provider's failures were not. Streams were not affected: their errors are recorded from inside the stream.
- Measured on the proofs' stack against the recording fake, 9 requests to a project with a $0.05 budget, three answered with HTTP 500, three with a dropped connection and three with silence, left no row and kept 9 reservations of $0.001425 (the project's spend counter went from $0.001425 to $0.01425); the budget then bought 25 of the 34 requests it buys. With the fix the same 9 requests have 9 rows with the status `error`, the counter is where it was and the budget buys all 34.
- **Nothing was overspent.** A reservation that is not returned makes the project's spend counter higher than what was spent, so the budget runs out early; it never lets a project spend more than its limit. Every failed request cost its project one reservation for good, because nothing returned it and nothing resets a project's budget. A project with no budget (limit 0) reserves nothing and was only missing the row. A project that was hit before this release has a spend counter above what it spent, by one reservation for each failed request; its real spend is the sum of the costs in its `request_logs` rows, and the counter can be set back to that.
- The same handlers now cover two failures that came before the provider call and were never recorded: no key for the provider once the budget was reserved (still answered 400, now recorded), and a key an adapter refuses when it is built, such as a Google key of the wrong shape: the request path answered an unhandled 500, and now answers 400 `PROVIDER_CONFIG_MISSING`, as its handler was written to.
- The README's claim, a row for every request made with a valid key, named the refusals and was silent about provider failures, for which it did not hold; it names them now and the proof below measures them (`tests/test_provider_error_path.py`, 9 more tests, 8 of them failing on 1.1.3).

### Proofs

- A new proof, **providererrors**: 9 requests the recording fake fails (HTTP 500, a dropped connection, silence for longer than the engine waits), then the project's request_logs rows by status, its spend counter in Redis, and how many requests its budget buys afterwards. Planted violation `provider_error_row`: the row and the refund queued behind the error, as in 1.1.3. The fake provider fails a request whose prompt carries `[fail:500]`, `[fail:reset]` or `[fail:timeout]`.
- Thirteen proofs and twenty-two planted violations. The **audit** proof counts these requests too: every request the proofs send has its row.

## [1.1.3] - 2026-12-02

A provider's error is an answer again. Three places handed `log_error_safe` a response body alone, and the function takes a logger, an event name and an exception, so the handler written to turn an error status into an answer raised a TypeError instead.

### Fixed

- Every error status from OpenAI (a refused key, an exhausted quota, a rate limit, a server error) reached the caller as `500 PROVIDER_UNKNOWN_ERROR` "Provider request failed" instead of its own status with `PROVIDER_HTTP_ERROR`, and so did the same statuses from any provider whose adapter lets `httpx.HTTPStatusError` through to the request path (Anthropic's does). The cause was `log_error_safe(body)` in `providers/openai_provider.py` (twice) and `routes/proxy.py`. `security_utils.safe_text(text, limit, scrub)` is what those calls wanted: a body fit for a log line, with the key the request was sent with removed from it (a server may echo a key of any shape), withheld whole when it still carries a secret, else cut to `limit` characters. The three calls pass their key as `scrub`.
- What counts as a secret is the same for an exception's message and for a body, and is a little wider than it was: markers are matched in any case, and `api-key`, `secret=` and Google's `AIza` prefix join `sk-`, `Bearer `, `Authorization:`, `password=`, `token=`, `apikey=` and `api_key=`. `log_error_safe` applies the rule through `safe_text`, so its 46 other callers get it too.
- An error in an OpenAI stream never reached the log: the handler read the error's body after the stream had closed. The body is read while the stream is open, and the status and the body, redacted, are logged before the error is raised.
- Every `log_error_safe` call in the engine was checked, 49 of them: 46 were right. `tests/test_provider_error_path.py` fails on a call without its logger, event and exception, and on the provider errors above (26 tests, all failing on 1.1.2).

## [1.1.2] - 2026-12-02

Gemini requests leave with their own organization's key. The adapter handed its key to Google's SDK through a setting of the whole process, so requests of two organizations in flight together could cross; it now sends each request's key in that request's header. Looking at it turned up two more faults on the same path, and the lookup of a provider's key got stricter.

### Fixed

- Concurrent Gemini requests of different organizations could leave with each other's key. The adapter called `genai.configure(api_key=...)`, a setting of the whole process, when the registry built it for a request, and the SDK read that setting later, when the call went out; any request built in between replaced it. Against a recording fake, 20 of 40 alternating requests of two organizations left with the other one's key. The adapter now speaks Gemini's REST API through the engine's shared HTTP client and puts the key in the `x-goog-api-key` header of the request it belongs to: no process-wide setting, no key in a URL or a log line, nothing kept between requests. `google-generativeai` is gone from the requirements (`tests/test_gemini_key_per_request.py`; a proof and a planted violation, below).
- Every non-streaming Gemini request answered 500 after Google had answered it: the adapter computed the answer's cost with `PricingEngine.calculate_google_cost`, which does not exist (the function lives in `providers/pricing.py`), so the answer was dropped and the request still counted at Google.
- A Gemini request with `temperature: 0` ran at 0.7 (`temperature or 0.7`). A temperature of 0 is kept now; only a missing one gets 0.7.
- Gemini streams: the SDK's iterator blocked the event loop between chunks; the finish reason was always `stop` and the token usage was never sent, so a stream was counted at an estimate; an error became `[ERROR: ...]` text inside a 200 stream. The stream is read asynchronously, its last chunk carries the finish reason (`length`, `content_filter`) and the usage, and an error status is an error, as with the other providers.
- The model name is a part of the URL path of a Gemini request and comes from the caller. It must be one path segment of letters, digits, dots, hyphens and underscores, else the request answers 400 and nothing is sent.

### Changed

- `get_provider_api_key` reads one thing as "this local provider has no key": the new `ProviderNotConfigured`, raised where the lookup finds neither an organization key nor `<NAME>_API_KEY`. Up to 1.1.1 it read any HTTP 400 that way. The 400 is raised in one place, so nothing changes today; a 400 a later change adds elsewhere in the lookup would have been taken for "no key" and a local model served without a key it needed.
- No part of a provider key in a log line: the lookup wrote the first 8 characters of a key it had decrypted on every request, and the first 10 of the environment's key in five places. A Gemini error body is cut to 500 characters and the key is removed from it should the server echo it.
- `GEMINI_API_BASE` (optional) names another server that speaks Gemini's API, as `OPENAI_API_BASE` does for OpenAI. The proofs point it at the recording fake.

### Proofs

- A new proof, **providerkeys**: two organizations, each with a Google key of its own in the vault, send 80 Gemini requests alternating, 40 at a time; the recording fake sees the `x-goog-api-key` of each, and none carries the other organization's. Planted violation `provider_key`: the adapter's key is a setting of the whole process again, read after other requests have run.
- Twelve proofs and twenty-one planted violations. `local_key` plants the new exception's catch instead of the 400's.

## [1.1.1] - 2026-12-02

Security fixes. Code scanning (CodeQL) pointed at four places; reading around them found two more of the same kind and a weak cipher in the vault shim. Each fix has a test that fails on 1.1.0, three have a proof with planted violations, and the security page now says what the code does.

### Security

- An MCP server's URL could point inside the stack. `POST /v1/mcp/servers` fetched `<server_url>/mcp/tools` for whatever URL it was sent: the engine's own Redis, PostgREST and GoTrue, a cloud's metadata service, any address of the stack's network, and the answer or the error came back to the caller. `POST /v1/mcp/invoke` posted to the stored URL with no check at all. Both now go through `core/outbound_url.py`: http or https only, no credentials in the URL, the name resolved once and every address it resolves to public (not loopback, private, link-local, CGNAT, multicast or reserved), the request sent to the address that was checked with the name in the Host header and in TLS, redirects not followed. A server inside the operator's own network is allowed by naming it in `MCP_ALLOWED_HOSTS` (host or host:port, comma-separated). The route's docstring said only owners and admins register servers and nothing checked it; registering, changing and deleting a server now need an owner or admin. The approval notice's Slack webhook goes only to Slack's own host, as the alert channels' do (`tests/test_outbound_url.py`, `tests/test_mcp_ssrf.py`).
- One request could hold the gateway for minutes. Two DLP patterns were quadratic: the email pattern of the email + `api_key=` combination on a long run of address characters (`'%' * n`), and the JWT pattern on `'eyJ' * n`. The scan runs on the event loop before the provider is called and a message may be a million characters, and the time grows with the square of the length: a prompt of 200,000 characters of either held every other request for about 45 s, so a million-character message would hold it for about 18 minutes. Both are linear now: a match is tried once per run of the characters it accepts, the email's parts are bounded by the RFC's lengths, and the JWT pattern looks for `eyJ` anywhere in its run, so a token glued to other characters is still found. Every DLP pattern is timed on a run of its own prefix (`tests/test_dlp_linear.py`).
- The vault shim encrypted provider keys with AES-CBC under one all-zero IV and no integrity check (`encrypt(..., 'aes')`): equal keys had equal ciphertexts, and a changed ciphertext decrypted to something else. It now uses pgcrypto's OpenPGP symmetric encryption, `pgp_sym_encrypt` with AES-256: a fresh salt and IV for every secret, and a modification-detection code, so a changed ciphertext fails to decrypt. pgcrypto has no AEAD mode; this is the strongest it offers. A fresh database gets it; an existing one re-encrypts its secrets once, then applies the vault part of `db/supabase-compat.sql` (`vault._passphrase`, `vault._key`, `vault.create_secret`, `vault.decrypted_secrets`). A second run fails and changes nothing:
  ```sql
  UPDATE vault.secrets SET updated_at = NOW(), secret = pgp_sym_encrypt(
    convert_from(decrypt(secret, vault._key(), 'aes'), 'utf8'),
    COALESCE(NULLIF(current_setting('app.vault_key', true), ''), 'oxy-local-vault-dev-key-please-override-in-prod'),
    'cipher-algo=aes256');
  ```
- The dunning e-mail templates rendered with jinja2's autoescape off, and the recipient's name is what they typed into their profile: markup in it went into the e-mail as markup. They escape now. The worker belongs to the optional billing code and is not wired in this release (`tests/test_dunning_autoescape.py`).
- No part of a secret in a log line: the engine logged the first 20 characters of the service key at startup, the Codespaces demo setup printed the first characters of the demo key, and two integration simulators printed a webhook secret's prefix and a whole malformed key.
- `/management/status` and the user-cache cleanup put the user id into the PostgREST URL by string formatting; it goes in encoded query parameters now. The id comes from GoTrue, so nothing could be injected, but the URL no longer depends on it.

### Proofs

- A new proof, **mcp**: four addresses inside the stack (the fake provider under its own name, the loopback, the metadata address, Redis) are refused at registration and nothing reaches them; a URL stored before the check is refused when its tool is called; the server the operator named (`mcp-allowed:9000`, the fake's alias in the proofs overlay) is registered and called. Two planted violations, `mcp_ssrf` (every address counts as public) and `mcp_call` (a call trusts the stored URL).
- **dlp** sends a 400,000-character prompt built for the old patterns' worst case and requires an answer within 10 s (0.1 s here; 43 to 45 s with either old pattern planted back: `dlp_email`, `dlp_jwt`).
- **keys** checks the vault: one secret stored twice gives two ciphertexts, the view gives it back, a changed byte is refused. Planted violation `vault_iv`: the 1.1.0 cipher.
- Eleven proofs and twenty planted violations.

### Changed

- The security page said API keys are stored as bcrypt hashes and cached responses encrypted with AES-GCM. They are SHA-256 hashes (a key carries at least 128 random bits, so a slow hash adds nothing) and Fernet. It also said request logs are deleted on the retention window (the window is stored; deletion on a schedule is not wired), that DLP flags emails (only with an `api_key=` token), that credit redemptions run in Lua (the budget's reservation, adjustment and refund do), and that the UI sends HSTS and a CSP (the bundled Caddyfile adds them). It says what the code does now, and names the outbound check.
- Development tools: pytest 9.0.3 or later and black 26.10.1 or later, past their advisories; cross-spawn 7.1.2 in the UI's build tooling (GHSA-ghv9-86vm-4v8m, Windows only); jinja2 for the template test. The README and CONTRIBUTING give one test count, 546.
- The README carries the OpenSSF Best Practices badge.

## [1.1.0] - 2026-11-29

Local models work through the gateway. Models named `vllm/`, `ollama/`, `docker/` or `local/` reach the adapters that were already in `providers/`, with the same budgets, DLP, kill switch and audit as any hosted model, and a CI proof measures it. One change is Tatiana Mikhaleva's, #42: the dashboard says a 402 means the budget is spent.

### Added

- Local models are reachable. A request for `vllm/<name>`, `ollama/<name>`, `docker/<name>` or `local/<name>` answered 400 "Provider not configured" for want of a provider key the model never needed, so the adapters in `providers/` could not be reached from the gateway. A local provider now takes the organization's key if there is one, else `<NAME>_API_KEY`, else none, and a server started with its own key is sent it as a bearer token. `local/<name>` goes to `LOCAL_HTTP_BASE_URL` (Ollama's address when unset). A local model bills nothing per token unless `LOCAL_PROMPT_PRICE_PER_MILLION` and `LOCAL_COMPLETION_PRICE_PER_MILLION` say what a million tokens cost the operator; with them set, a project's budget caps it like a hosted model (`tests/test_local_models_keyless.py`).
- A proof for it, **local**, and two planted violations (`local_key`, `local_price`): requests for `vllm/...` are served by the recording fake with no provider key anywhere, a $0.02 budget buys exactly three at the configured price, none of eleven secret types sent to a local model reaches the server, and a killed session's next requests do not either.

### Fixed

- Every organization's request left with the first organization's provider key. The provider registry built one instance per provider name, and an instance keeps the key it was built with, so once one organization had called a provider, the others' requests were sent with that key and their own were never used. The registry now builds the instance for each call: constructors only set attributes and the HTTP client is shared, so there is nothing to cache, and no key is held between requests. The Gemini adapter still hands its key to Google's SDK through a process-wide setting (`genai.configure`), so concurrent Gemini requests of different organizations can cross; this does not change that, and its constructor, now run for each request, no longer logs a key prefix.
- The dashboard says why a 402 came back. Every 402 opened a "Subscription Required" notice with an Update Billing button, but on the default stack a 402 means a project has spent its whole budget, and nothing resets a budget. A `BUDGET_EXCEEDED` answer now opens "Budget spent" and says to raise the budget in the project's settings; any other 402 keeps the billing notice (`paymentRequiredNotice`, with a Vitest test).

## [1.0.6] - 2026-11-22

Four defects that running the lab and reading the answers found, and three more of the same shape that fixing them turned up. Each has a test that fails on 1.0.5; the kill proof gained a check and a planted violation of its own.

### Fixed

- A secret that sits only in a tool definition is named. The request path kept the type of the first scan that found something with `or`, and a scan that finds nothing returns the string "none", which is truthy: a secret found only in `tools` or in the legacy `functions` was refused with 451 but described as "Sensitive data detected (none)", and the audit row and the log carried "none". It is now `tool_github_token` and the like, and the log counts every match, not only the messages' (`tests/test_dlp_tools_only.py`).
- Deleting an agent no longer touches another organization. `DELETE /v1/agents/{id}` marked the agent's running sessions killed by agent id alone, so the owner of one organization could end another's sessions by sending that agent's id; the delete itself was scoped and found nothing, but the sessions were already killed. It now answers 404 for an agent that is not the caller's organization's. The sessions it ends record who, when and why (`kill_requested_by`, `kill_requested_at`, `kill_reason` were empty on this path) and get the kill flag in Redis the gateway reads first. `DELETE /v1/mcp/servers/{id}` had the same shape: it deleted the server's tools by server id before looking at the organization (`tests/test_agent_delete.py`).
- Deleting an agent or an MCP server answered 500 after the rows were gone. The engine's database client did not ask PostgREST for the deleted rows and read the empty reply as JSON; it now does, so `.data` holds what was removed and a delete that removed nothing is a 404.
- `GET /cost-optimizer/recommendations` and `/usage-analysis` asked the `subscriptions` table for an `organization_id` column it has never had (a subscription belongs to a user), so PostgREST answered 400 and the routes answered 500 for everyone. The organization now comes from the caller's membership, as on every other dashboard route, and a caller in no organization gets 403. The plan-tier gate on these two routes is gone: 1.0.1 took plan tiers out of the request path, and `/v1/cost-optimizer` is not gated either (`tests/test_cost_optimizer_legacy_org.py`).
- The API description told an agent to "wait for reset" on a 402. A project's budget is its total spend and nothing resets it; the response's own hint, "do not retry until it changes", was right and the description now says the same (`tests/test_openapi_402.py`).

### Proofs

- The kill proof reads the killed session's row: `killed`, who, when, why (`manual_kill`) and the end time must all be there. A new planted violation, `kill_record`, makes the row forget who killed it and why, and the proof must fail. The lab's 1.0.1 run had found those fields empty after a kill; the routes have written them since, and this keeps them written.

## [1.0.5] - 2026-11-16

The dashboard says what the engine does. Four of these changes are Tatiana Mikhaleva's pull requests (#32 to #35): a page that promised a monthly limit, alerts at other thresholds or a cap no tier has now says what the gateway enforces, and the API Keys page shows when a key was last used.

### Added

- The API Keys page shows when each key was last used (#33). Nothing wrote `api_keys.last_used_at` up to 1.0.4. The gateway now writes it in a background task the request does not wait for, at most once a minute per key (a Redis `SET NX` with a 60-second expiry), so a busy key costs one database write a minute. Created and Last used show in the reader's time zone. The smoke test requires the time to reach the page.

### Changed

- Every long-running service in both compose files comes back after a reboot or a crash (`restart: unless-stopped`), and Redis, and Postgres in the development stack, get 30 seconds to write their data out before Docker kills them, instead of the default 10 (#34).
- The release workflow checks the exact signer: `release-assets.yml` on the ref the run ran on, not a prefix any workflow of the repository matches. Its changed-archive check requires each tool to refuse in its own words, so Sigstore out of reach or a missing tool no longer passes it, and a run started by hand runs from `main` only.
- `pnpm-workspace.yaml` lifts glob to 14, minimatch to 11 and webpack to 5.112.2, past GHSA-3g3m-2fjr-6pw4, GHSA-g3hv-75wg-m249, GHSA-8fgc-7cc6-rx7x and GHSA-38r7-794h-5758 (#37). All four sit in build-time tooling that `@sentry/nextjs` 10 and typescript-eslint pull in; none reaches the running services. minimatch 3.1.5, which the ESLint plugins need, is below its advisory's range and stays.

### Fixed

- Budget alerts reach the organization's Slack, Discord and Zapier webhooks. `check_budget_and_alert`, which the request path calls, did not hand the organization to the function that sends, so that branch never ran for a real request; its test called the inner function directly and missed it. The 24-hour "already sent" mark for a threshold is now set only when a channel took the alert: the Slack and Discord call set it whatever happened, so once the organization was passed, a failed email would have kept that threshold quiet for a day. `tests/test_budget_alerts_notifications.py` covers the request path, the mark, and the post to the stored Slack webhook. (#36)
- A project's budget is its total spend, and the dashboard says so (#32). Project Settings, the Budget Oracle and the budget tooltip spoke of a monthly limit that resets; nothing resets it, and once it is spent requests answer 402 until it is raised.
- The Budget Oracle promised alerts at 75, 90 and 100%; the engine sends them at 80, 95 and 100% of the budget (#35).
- No plan tier caps requests since 1.0.1, yet a 429 opened a "Monthly request cap reached" notice and a "Budget Exceeded" toast (#35). A 429 is a rate limit and a spent budget answers 402: the notice and its component are gone, and the toast says to wait and try again. The Plan limits page, the landing's budget card and the screenshot list no longer name a request cap.

## [1.0.4] - 2026-11-16

No secret on a command line. A gateway that sells DLP and an audit trail kept its own Redis password and vault key where any user of the host could read them with `ps`. Found by the fleet's conformance check.

### Security

- The Redis password stood on the command line of four health checks (`redis.from_url('redis://:<password>@…')` in two workers, in both compose files) and of the production Redis check (`redis-cli -a <password>`), each run every few seconds. The workers' checks read `REDIS_URL` from their environment; Redis's check passes the password through `REDISCLI_AUTH` and counts only `PONG` (`redis-cli ping` exits 0 on NOAUTH and on a wrong password too, so the old development check passed against a Redis it could not log in to).
- The vault key stood on the postmaster's command line (`postgres -c app.vault_key=…`) for as long as Postgres ran. It now reaches Postgres through `postgresql.auto.conf`: on the first boot `db/00-vault-key.sh` writes it from `SUPABASE_VAULT_KEY`, and on every later boot `db/postgres-entrypoint.sh` does the same, so a database made before 1.0.4 keeps its key. awk reads the key from its environment, so it is on no command line (`ALTER SYSTEM` refuses a custom parameter).
- The documentation's `curl` examples put the Oxy API key on curl's command line (`-H "Authorization: Bearer $OXY_API_KEY"`). They pass it on curl's standard input (`--config -`) now, through one shell function; the quickstart reads the key with `read -s`.
- The production Caddy, Prometheus and Grafana services have resource limits, like the others.

### Proofs

- `scripts/argv_secrets.py` renders every compose stack with a random value planted in each secret-named variable and fails when one lands in a command, an entrypoint or a health check; on 1.0.3's compose files it finds all twelve. Its self-test plants the 1.0.3 forms back and must catch each. On the running stack it freezes Redis, runs every health check by hand so each stays in flight, and samples the host's `ps` five times a second for every secret the stack was given; a canary in a container's command line must be seen first. CI also requires the vault key to be the configured one after the first boot and after a restart, set once.

## [1.0.3] - 2026-11-15

The audit trail keeps its promise: every request made with a valid key has a `request_logs` row, refusals included, and revoking a key no longer erases its rows. Found while writing the workshop lab.

### Fixed (audit)

- Revoking a key in the dashboard erased its audit trail. `DELETE /management/key/{id}` deleted the key, and `request_logs.api_key_id` referenced it with `ON DELETE CASCADE`, so every row the key had made, refusals included, went with it. The key is now revoked (`is_active` false, `deactivated_reason` "revoked"): it stops at once, stays listed as inactive, and keeps its rows. The foreign key is `ON DELETE SET NULL`, so a delete made by hand keeps the rows too. An existing database keeps the old rule until it runs: `ALTER TABLE request_logs DROP CONSTRAINT request_logs_api_key_id_fkey, ADD CONSTRAINT request_logs_api_key_id_fkey FOREIGN KEY (api_key_id) REFERENCES api_keys(id) ON DELETE SET NULL;`
- A served request's row did not name the key that made it (nor its agent and session): the served path wrote through a wrapper that took none of them, so only refusals were attributed to a key. Every row carries its key now.
- Requests refused by the burst limit (429), by a suspended organization (403) or for a body that is not JSON (400) left no audit row; each now has one, without the prompt (it was never read). The gateway's built-in health ping is audited too.
- The audit proof covers both: it revokes a key through the dashboard's route and requires the same number of rows for that key before and after, and checks that the foreign key does not cascade; it sends requests the real burst limiter refuses and counts their rows. Two new planted violations, the 1.0.2 revoke (a `DELETE` with the cascade) and a 429 without its row, must each make it fail: twelve in all.

### Fixed (dashboard)

- Threats Blocked counted every request: served requests are recorded as "safe", and anything but "none" counted as a threat. Only what DLP or the stream scanner finds counts now; refusals by the budget, the kill switch, the burst limit or a suspended organization are not threats.

## [1.0.2] - 2026-11-15

A fix release: the dashboard's budget and project buttons work, deleting a project keeps its audit trail, and Dependabot keeps the dependencies current on its own.

### Fixed (dashboard)

- The dashboard can set a project's budget, rename, create and delete a project again. All four answered 500 in v1.0.1, because `PUT`, `POST` and `DELETE /management/project` called `fn_update_project`, `fn_create_project` and `fn_delete_project`, which the schema never had (creating a project also read a field its request does not carry, and asked `subscriptions` for a `tier` column that is called `plan_tier`). They now write the `projects` table directly, after the same owner-or-admin check, and setting a budget drops the project's cached keys so the next request reads the new cap.
- Deleting a project deactivates it instead of erasing it. Its keys stop at once and it leaves every listing and the plan's project count; no route finds it again, so no new key can be made for it, and `fn_validate_api_key` refuses the keys of a deleted project (a fresh database; an existing one keeps the old function until `db/schema.sql` is applied again). Its request logs stay: `request_logs` references the project with `ON DELETE CASCADE`, so a real `DELETE` would have taken the audit trail with it.
- Disconnecting the provider keys in Settings works (`fn_disconnect_provider` did not exist either): the organization's keys are marked inactive, and the gateway reads only active ones. Adding or disconnecting a provider key now needs an owner or admin, as other organization settings do since 1.0.1.
- `GET /management/export-data` answers 501 instead of 500: its database function does not exist, and the README lists it as not wired.
- `tests/test_schema_functions.py` reads every database function the engine calls and fails when `db/` does not create it, outside an explicit list of not-wired features. The smoke test now sets a budget, deletes a project (and requires its key to stop) and creates one, all with the dashboard's session.
- `docs/security/dlp-checks.md` claimed emails were checked and suggested `sk-test-123` as a test secret; the code checks neither. It now lists the patterns `DLP_PATTERNS` holds, and the 451 hint no longer mentions SSNs or PII.

### Dependencies

- The UI's unit tests run on Vitest 4 (4.1.12, with `@vitest/coverage-v8` and `@vitest/ui` at the same version and Vite 7.3). Coverage names source files only (`src/lib/**/*.{ts,tsx}`, `src/hooks/**/*.{ts,tsx}`): Vitest 4 reports every file `coverage.include` matches, and `src/lib` holds a Markdown guide. Dependabot checks the pnpm workspace from its root alone; listing `packages/ui` as well opened a second pull request for each update, without the lockfile.
- Dependabot proposes patch and minor updates only, once a release is seven days old, grouped per ecosystem, and `dependabot-automerge.yml` merges them once CI (the proofs and the devcontainer included) and CodeQL pass for the commit and every dependency moved is stated as patch or minor. Majors are held back until 2027-02-15; the README's "Dependencies" section lists them.
- UI: `@supabase/ssr` 0.12, `lucide-react` 0.577, `eslint-config-next` 16.4.5, `critters` 0.0.25. Engine development tools: higher lower bounds for `pytest`, `pytest-asyncio`, `ruff` and `fakeredis`; Dependabot now moves a lower bound only when the new version falls outside it.
- `redis` stays on 5.2. Dependabot's grouped update to 5.3.1 failed the fail-closed proof: with Redis paused, the refused requests had no answer within 60 s instead of a 503 within a second. Measured outside the gateway, ten concurrent commands against a paused Redis take 1 s on 5.2.1 and 6 to 10 s on 5.3.1.

### Fixed

- Eight navigations to the app's own pages went through `window.location.href` (the error pages, the offline page, the playground, the SSO panel, sign-out); they use the Next router, which `eslint-config-next` 16.4 requires. The error card's Dashboard button clears the error before it navigates.
- The devcontainer's proxy could start before the dashboard's container existed and stop with `host not found in upstream "ui"`, failing the devcontainer job at random; it now waits for that container to start.

## [1.0.1] - 2026-11-15

### License

- `LICENSE` is the Apache License 2.0 text, unchanged. Before, it opened with a copyright header and two of its sections (6, Trademarks, and 9, Accepting Warranty) were reworded, so GitHub could not recognise the license. The copyright moves to `NOTICE`: Tatiana Mikhaleva and Vladimir Mikhalev.

### Behaviour

- No plan tier caps requests any more. Organizations on the `free` tier were refused after 100,000 requests in a calendar month (`403 free_plan_limit_reached`), a quota left from the hosted service; budgets are the spend control. Tiers still set project, agent and team-member caps. `tests/test_request_quota.py` sends a request for an organization far past that count and requires it to be served.
- The dashboard's API Keys page works: it lists, creates and revokes a project's keys with the signed-in session through `/management`, instead of sending the session to `/v1/api-keys`, which takes an Oxy API key and refused it.
- An agent session's detail no longer fails on its timeline: it filtered `request_logs` by a column that does not exist (`agent_session_id`; the column is `session_id`).

- The dashboard's pages work with the signed-in session. Fifteen `/v1` routes the dashboard reads (audit log, requests, attribution, billing overview, guardrails, notifications, webhooks, organization, privacy, providers, setup, intelligence, export, cost optimizer, prompts, team) took only an Oxy API key, so every one of those pages answered 401; they now also accept the session of an active member of the organization, and the gateway itself still takes keys only. The smoke test calls every route the dashboard reads with a session.
- Organization settings change only by an owner or admin of the organization: privacy, guardrails, providers, the organization's profile, notification settings, webhooks and team invitations. Before, any member's Oxy API key could change them (a key acts as the member who created it), and with the dashboard's session any signed-in member could have. A developer or viewer now gets 403, and so does everyone when the role cannot be read (503). `tests/test_org_settings_roles.py` sends a developer, a viewer and a non-member to each of the nine routes that change these settings; the smoke test saves guardrails as the owner.
- `/organizations` returned an empty list for everyone (it read a nested field that is merged in), `/v1/agents` failed with 500 (the PostgREST client had no `range`), and `/v1/guardrails`, `/v1/requests` and parts of `/v1/intelligence` failed (calls not awaited, request parameters not typed). Saving notification settings a second time no longer collides with the first row.
- The dashboard's CSV export uses `/v1/exports/requests.csv`; `/api/v1/reports/export` read a table that does not exist and is removed.
- Another organization can no longer stop a session through `DELETE /v1/agents/{agent_id}/sessions/{session_id}`: the kill flag was set before the organization was checked.
- Cached responses are kept per organization: the cache key left the organization out, so one organization could be answered from another's cache.
- `/auth/sso/callback` answers 501: it took the user id and email from the request body without verifying the identity provider (harmless only because the database function it needs is missing). Accepting a team invitation answers 501 as well (its database function is missing too), and the dashboard no longer offers invitations. The README lists what else is not wired in this release.
- `GET /public/features`, a marketing list that claimed per-agent budgets and local models, is removed; `GET /public/status` checks nothing and says so.

### Tests

- Every offline test runs in CI, 427 in all (one more skips itself without a live key), not a hand-picked list. The tests that failed on stale fakes are fixed; new tests cover the dashboard session, the cross-organization kill, the per-organization cache and the owner-or-admin check on organization settings, each also run against the old code to see it fail.

### Documentation

- The in-app docs say what the code does: claims without a code path behind them are corrected or removed.
- The README says which CI run its proof numbers and the walkthrough recording come from.
- Two co-authors and maintainers on equal terms: the README's Authors section and `MAINTAINERS.md`.

## [1.0.0] - 2026-11-15

Oxy is a self-hosted LLM gateway: a FastAPI engine with an OpenAI-compatible `/v1/chat/completions` endpoint, a Next.js dashboard, and Postgres with PostgREST and GoTrue for data and sign-in. It puts budgets, DLP, a kill switch, audit logs and cost attribution in front of OpenAI, Anthropic, Gemini and local models. It is an Apache 2.0 reference implementation.

### Getting started

- `docker compose up` starts the whole stack from a clean clone with no `.env` file, cloud account or provider key. `packages/engine/.env` and `packages/ui/.env.local` are optional overrides.
- Sign-in works on the local stack: magic-link mail lands in Mailpit at <http://localhost:8025>.
- Stripe is optional. Without `STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET` only the endpoints that call Stripe answer 503; plan limits and usage still come from Postgres.
- Development ports are published on 127.0.0.1 only, and third-party images are pinned by digest.

### Proofs

- The README's main claims are measured end to end against a recording fake provider: budgets are never overspent (also across the budget worker's sync cycles and after Redis loses the spend counter), DLP keeps secrets from reaching the provider, the kill switch stops a running agent, another tenant's agent and session ids are refused, a revoked key stops at once, requests the gateway cannot check without Redis are refused, the browser cannot reach the engine's database functions or an open table policy, no tenant API key is stored in Redis, and every request is audited, refusals included.
- CI runs the proofs, then plants the violation each proof exists to catch and requires that proof to fail.
- A `status` branch (`.github/workflows/status.yml`) records the last 30 days of CI runs on main and the latest proofs, in the same shape as the other fleet repositories.

### Try it

- `.devcontainer/` opens the whole stack in GitHub Codespaces (or any devcontainer host) with the recording fake provider from `proofs/` in place of a model provider. Each start makes a fresh demo organization, API key and agent session; nothing is stored in the repository. The dashboard, auth and the engine share one forwarded port. CI builds the devcontainer and runs the smoke test and the README's three requests inside it.

### Security and behaviour

- Database functions are executable by `postgres` and `service_role` only; the anon key and signed-in browser sessions can no longer call them. Row-level security is on for the admin audit log, notification settings, monthly usage and webhooks.
- DLP detects GitHub, Slack and Google API tokens in addition to the existing key, JWT, private-key and card-number patterns.
- The kill switch works: `POST /v1/agent-sessions/{id}/kill` now stops the session at the gateway, and only a member of the session's organization can kill it.
- Requests refused for budget, kill switch or suspension are recorded in `request_logs`, so the audit trail covers refusals as well as completions.
- A budget is now the project's total spend. The budget worker used to move the Redis spend counter into Postgres every 60 seconds (`GETDEL`), which handed every project its whole budget again once a minute; it now copies the counter, and a counter Redis has lost is reloaded from that copy instead of starting from zero. `projects.current_spend` keeps micro-dollars (`NUMERIC(18, 6)`), and Redis evicts only keys that expire (`volatile-lru`), never the spend counters.
- Clearing a project's cache (on a budget or project change) no longer deletes its spend counter, and it now reaches every cached key of the project, not only keys made by `/management/keys`.
- Revoking a key through `/v1/api-keys` drops its cached record at once; before, a revoked key kept working for up to 24 hours. Cached key records now live 5 minutes.
- Redis holds no tenant API key in plain text: the cache, its lock and the per-project key sets are named by the key's SHA-256.
- `X-Oxy-Agent-Id` and `X-Oxy-Session-Id` are checked against the API key's organization; before, any tenant could write another tenant's ids into its own request logs. A killed session is refused from its row in Postgres even when its Redis kill flag has expired or is gone.
- Fail closed: a budget that cannot be checked is refused with 503, an unreadable kill flag is never read as "not killed", the Redis client has timeouts, and the broken Postgres fallback for budget reservations is gone. The subscription lookup on every request is removed from the request path.
- PostgREST's database password (`authenticator`) is generated on each install's first boot instead of being a constant in `db/supabase-compat.sql`; `AUTHENTICATOR_PASSWORD` sets it explicitly.
- The browser roles can no longer insert into `sso_audit_log` or `user_achievements`.
- Public text says what the code does: budgets are per project (the agent budget fields are not enforced), the in-app budget page lists only the refusal the gateway gives (402, or 503 when the budget cannot be checked), and `GET /public/status` no longer reports services it did not check.

### Removed

- The `leads` table (anyone with the public anon key could insert into it) and the add-on purchase endpoints, which charged through Stripe without turning the add-on on. Add-ons are feature flags an operator sets in `organization_add_ons`; `GET /add-ons/catalog?organization_id=` shows them.

- Growth features left from the hosted service: prompts pushing a larger plan and the worker that sent them, the annual-billing and fast-checkout flows, lead scoring, the unauthenticated `/public/metrics` endpoint (organization and sign-up counts for a landing page), and UI experiments with their conversion tracking.
- Plan prices. Plan tiers (`free`, `starter`, `growth`, `business`, `enterprise`) are quota levels an operator assigns in the database; see `docs/getting-started/free-tier.md`.
