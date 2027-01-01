# Privacy Modes

Oxy supports configurable logging modes to control what is stored. Defaults are metadata-focused; text logging is opt-in for debugging.

## Modes
- **zero_prompt_logging**: Only metadata (timestamps, counts, latency, tags). Request logs hold no prompt or response text, and the response cache is off. What is kept in every mode is listed below.
- **metadata_only** (the default): Extended metadata; still no prompt or response text in the logs. The response cache is on and holds whole answers (below).
- **debug_full**: May log prompts/responses for troubleshooting. Requires `OXY_DEBUG_FULL_LOGS` enabled and explicit privacy_mode=debug_full; use only in non-sensitive contexts.

## Tool calls in the audit log
A tool call's arguments and result are the caller's content, as a prompt is. `tool_call_logs` records the tool's name, the status, the threat found, the timing and the gateway's own note on a refusal or a failure in every mode, and the arguments and result only in `debug_full` with `OXY_DEBUG_FULL_LOGS` enabled, with detected secrets redacted. This holds for the gateway and for the MCP routes, which write the table through one function; a streamed answer writes a row only for a flagged call in a session, without its arguments. `tests/test_tool_call_log_privacy.py` plants a canary in an argument and in a result and reads every row written, and the `toollog` proof (`proofs/run_proofs.py`) does the same on a running stack.

### What is kept in every mode
Two places keep content of a run whatever the mode, because they are there to be read back:
- An approval request (`tool_approvals`) keeps the call's arguments as they were sent: the person who decides has to read them. A call that the secret scan flags is refused and not queued. It stays after the decision and after the request expires. A rejection keeps the reviewer's reason beside it (`rejection_reason`).
- An agent session keeps what your own code writes on it: `name`, `initial_context` and `metadata` when the session is opened, `final_output` when it is completed. They are your record of the run; the gateway copies no traffic into them.

Put nothing into them that the mode is meant to keep out of your database.

### The response cache
A third place holds content, in every mode but `zero_prompt_logging`. A request that is not streamed and has `temperature` 0 has its whole answer kept in Redis for 7 days, compressed, not encrypted, under a `response_cache:` key, and the same request from the same organization is answered from it. The request itself is kept only as a hash, in that key. In `zero_prompt_logging` nothing is written to the cache and nothing is served from it, entries made before the switch included; they expire on their own.

## Provider and database errors in the engine's log
When a provider answers a request with an error, the engine's log line carries the HTTP status and a redacted message. The body of the answer is the provider's own free text and can echo part of the request, so it is logged only in `debug_full` with `OXY_DEBUG_FULL_LOGS` enabled, and then without the provider's key. In `zero_prompt_logging` and `metadata_only` the body is not logged. This holds for the Anthropic, OpenAI and Google adapters and for the request path that catches their errors; `tests/test_provider_error_bodies_privacy.py` plants a canary in the body of each and fails if it reaches a log line.

The same holds for the answers of the database the engine calls (PostgREST, the vault, the auth service). A failed write is answered with the values of the row in the body ("Key (email)=(someone@example.com) already exists."), so a log line about it carries the HTTP status, PostgREST's error code and the request id, and the body only in `debug_full` with `OXY_DEBUG_FULL_LOGS` enabled, for a call made for an organization. A call that is not for an organization, such as a sign-up, never logs its body. `tests/test_db_error_bodies_privacy.py` plants a canary in the body of each of these answers, and a test fails on any log line in the engine that reads an answer's body by hand.

A recipient's e-mail address is masked in the log ("p***@example.com": the first letter and the domain) and a mail service's refusal (SendGrid, Resend) is logged by its status, unless the operator turned on `OXY_DEBUG_FULL_LOGS`, which logs both whole. The dashboard's status check and the onboarding call tell the caller what failed, the HTTP status, PostgREST's error code and the request id ("Database error (HTTP 400, code 22P02, request id ...)"), not the database's own message, which carries the values of the row; the same tokens are in the log line, so one finds the other. `tests/test_email_and_client_errors_privacy.py` plants a canary in the address and in the database's answer, and a test fails on any log line in the engine that carries an address unmasked.

## What this does NOT guarantee (best-effort, not an SLA)
- No universal “never logs anything” guarantee; behavior depends on the selected mode and your deployment; best-effort only.
- Retention is policy-driven; no fixed retention term or SLA is promised (best-effort).

## Configuration
- Set `privacy_mode` via privacy endpoints (`/v1/privacy`) or UI settings, signed in as an owner or admin. An API key cannot change it.
- `debug_full` text capture is gated by env `OXY_DEBUG_FULL_LOGS`; leave it off in production.
- Choose the mode per organization according to data sensitivity.
- Combine with DLP checks and access controls for sensitive environments.

## How to verify quickly
- Set `privacy_mode` to `zero_prompt_logging` and send a prompt via `/v1/chat/completions`; check `request_logs`/exports to confirm prompt/response snapshots are null.
- Switch to `metadata_only` and verify only metadata is present in logs/exports.
- In `debug_full` (non-prod), confirm snapshots appear only when the env flag is enabled.
- Send a request the provider refuses (a revoked provider key, a malformed message) and read the engine's log: it names the status and no `error_body`; with `debug_full` and `OXY_DEBUG_FULL_LOGS` enabled the `error_body` appears.

## Cookies and the banner
- Only essential cookies (auth/security) are used by default.
- No third-party advertising or marketing trackers are used.
- The cookie banner is informational and non-blocking; it discloses essential cookies and lets users acknowledge the notice.
- Dismissing the banner stores an acknowledgment flag; it does not change privacy modes or logging scope.

## Limitations / known gaps
- If applications log data outside Oxy, modes cannot control that.
- Debug modes can capture sensitive text; restrict access and use only when necessary.***

For broader non-goals and best-effort caveats, see `docs/product/known-gaps-and-non-goals.md`.
