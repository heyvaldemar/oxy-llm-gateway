# DLP Checks (Deterministic, Best-Effort)

DLP checks run before provider calls to catch obvious secrets. They are regex-based and best-effort (not exhaustive, not AI-driven).

## What we check
The patterns in `DLP_PATTERNS` (`packages/engine/core.py`), and nothing else:
- OpenAI keys (`sk-` or `sk-proj-` followed by 48 letters and digits, and the longer `sk-proj-`, `sk-svcacct-` and `sk-admin-` keys) and Anthropic keys (`sk-ant-api03-` and 95 more characters)
- AWS access key ids (`AKIA` and 16 more)
- Stripe live secret keys (`sk_live_` and at least 24 more)
- JWTs (three dot-separated base64url parts)
- PEM and PGP private keys, from the `-----BEGIN ... PRIVATE KEY-----` line to its `END` line; an `END` line on its own is found too
- GitHub tokens (`ghp_`, `gho_`, `ghu_`, `ghs_`, `ghr_` and 36 more, or `github_pat_`)
- Slack tokens (`xox` followed by a type letter and a dash)
- Google API keys (`AIza` and 35 more)
- Card-like numbers (Visa, Mastercard, American Express, Diners, Discover and JCB layouts, with or without spaces or dashes)

Email addresses are not checked, and neither is a short placeholder such as `sk-test-123`: a key-like string must have the full length of the real format to match.

## Where checks run
- Pre-provider in `/v1/chat/completions` request path.
- In a non-streaming answer, the arguments of the model's tool calls, in every choice, are scanned; a secret found there is redacted in the answer.
- The name of each tool a model's answer calls is scanned too, streamed or not; a finding there is recorded, and the name in the answer is left as it is. The tool call log and the engine log keep the name redacted, or a fixed label for one with control characters, a very long one, or one where a finding is left after redaction.
- A streamed answer is not checked before it reaches the caller. Its text and the arguments of its tool calls are scanned after it has been sent, and a finding is only recorded: on the request's row and, for a tool call in an agent session, in `tool_call_logs`, without the call's arguments.
- MCP calls (`/v1/mcp/invoke`): parameters are scanned, and a secret in them blocks a high-risk or critical tool; a secret in a tool's output is redacted before it is returned, whatever JSON the output is. An answer that cannot be cleaned value by value (a key split over several values, for example), or cannot be sent back, is not returned at all: the caller gets `{"redacted": true}`, and the call is logged like any other.
- In a tool's output and in the arguments of a model's tool call, secrets are replaced value by value, so the JSON stays JSON. A value that holds a private key is replaced as a whole. Arguments are searched with their JSON escapes read; arguments that are not JSON are cleaned as text, and withheld whole if a secret shows only once the escapes are read.

What the audit log keeps of arguments and results follows the privacy mode, not these checks: see `docs/security/privacy-modes.md`.

## Modes
- `off`: skip DLP scanning.
- `log`: detect and log; request proceeds.
- `block`: detect, log, and block with a structured error.

## How to configure
- Org-level `dlp_mode` (off/log/block). Default is `block`.
- Ensure headers include session/agent IDs so blocks are attributed.
- Combine with privacy modes and audit logging for traceability.

## How to verify quickly
- Set `dlp_mode=block` for the org and send a prompt containing a fake secret of a real format, generated on the spot so no token-shaped string sits in a file: `python3 -c "import secrets, string; print('ghp_' + ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36)))"`. The README's Codespace requests do the same.
- Expect HTTP 451 with error code `DLP_BLOCKED` and the pattern's name in the message; the request does not reach the provider.
- Switch to `log` and confirm the request proceeds but a DLP event is logged.

## What this does NOT guarantee (best-effort, not an SLA)
- No completeness guarantee; patterns are deterministic and limited; best-effort only.
- No compliance certification; use as one layer of defense.
- Effectiveness depends on routing traffic through Oxy; external logs/apps are not covered.

For broader non-goals and best-effort caveats, see `docs/product/known-gaps-and-non-goals.md`.
