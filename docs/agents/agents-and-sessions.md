# Agents and Sessions

Oxy tracks agent activity and sessions to give you control over running workloads.

## What this feature does
- Provides agent/session endpoints to list, inspect, and manage active runs.
- Records the agent and session a request names, for auditing; budgets apply per project.
- Stops a single session (see kill-switch).

## What this does NOT guarantee (best-effort, not an SLA)
- No guarantee of instant termination; a stop is best-effort via control paths.
- No automatic recovery of user code; you must handle retries and cleanup.

## API (core endpoints)
- `GET /v1/agent-sessions` — list sessions (filter by `status`; `limit` up to 200).
- `GET /v1/agent-sessions/{id}` — session detail.
- `POST /v1/agent-sessions/{id}/kill` — stop a session.

## Configuration
- Set a budget for each project and a privacy mode for the organization.

## Limitations / known gaps
- A stop refuses the session's later requests through Oxy; it does not reach what an agent does outside it.
- No autoscaling or orchestration of agents; Oxy provides control and observability, not scheduling.
