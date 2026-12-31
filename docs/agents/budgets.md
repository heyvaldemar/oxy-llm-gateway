# Budgets and Alerts

Oxy caps each project's total spend and sends alerts. It does not suspend anything when spend spikes.

## What this feature does
- Reserves a request's cost against the project's budget before forwarding it, and refuses with 402 once the budget is spent.
- Sends alerts at 80, 95 and 100 percent of the budget.
- Cost attribution tags are not written in this release.

## What this does NOT guarantee (best-effort, not an SLA)
- No guarantee of exact spend ceilings if requests bypass Oxy or providers change pricing; best-effort only.
- Thresholds are policy/config driven; defaults are not contractual.

## Configuration
- Budgets are set and enforced per project; organization and agent budgets are not enforced.
- The alert thresholds are fixed at 80, 95 and 100 percent.
- Ensure Redis/DB connections are reliable; budget checks depend on them.

## API (representative)
- Data-plane checks happen on `POST /v1/chat/completions`.
- A project's budget is set with `PUT /management/project/{project_id}`.

## Limitations / known gaps
- Provider pricing changes are not auto-detected; update configs to keep budgets accurate.
