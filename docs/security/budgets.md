# What a budget counts

A project's budget is the most it may spend. Before the gateway calls a provider it reserves an
estimate of the request's cost, and after the answer it settles the real cost.

## A request that fails

| What happened | The reservation | The request's row |
|---|---|---|
| Never sent: no connection, no free connection, a setting refused before sending | returned | `error`, cost 0 |
| The provider answered with an error status | returned | `error`, cost 0 |
| Sent, and no answer: a timeout, a reset or dropped connection, an answer that is not JSON | stays spent | `error`, `threat_type` `no_answer`, cost = the reservation |
| 408, 504 or 524: something on the way gave up waiting | stays spent | the same |

A stream follows the same rule until its first piece of output. After that it is settled at the
usage the provider reported, and at no less than the reservation when it ends early without one.

The cost on a `no_answer` row is an estimate, not a bill. The provider's own invoice is the
authority.

## Why an unanswered request counts

A provider that has a request may go on working after the gateway stops waiting. Whether it then
charges is not something the documentation settles. As read on 31 December 2026:

| Provider | A request the client stopped waiting for, without streaming | A request answered with an error |
|---|---|---|
| OpenAI | not stated; a timeout "doesn't tell you whether the server finished processing the request" ([error codes](https://developers.openai.com/api/docs/guides/error-codes)) | not stated |
| Anthropic | not stated ([errors](https://platform.claude.com/docs/en/api/errors), [pricing](https://platform.claude.com/docs/en/about-claude/pricing)) | not stated |
| Google | not stated; for streams, one cancelled before its first chunk is not billed ([billing](https://ai.google.dev/gemini-api/docs/billing)) | HTTP 4xx and 5xx are not billed (same page) |

Unknown, so it counts. Before 1.1.13 such a reservation was returned, and requests that always
took longer than the gateway waited could spend at the provider without limit while the project's
budget showed nothing.

## How long the gateway waits

`PROVIDER_TIMEOUT_SECONDS` (default 60) is the wait for a whole answer from OpenAI, Anthropic and
Google; local models have `LOCAL_MODEL_TIMEOUT` (default 120). Long answers are safer streamed.
The shipped `Caddyfile` stops waiting for the engine after 60 seconds on `/v1`
(`response_header_timeout`): raise it together with the setting.
