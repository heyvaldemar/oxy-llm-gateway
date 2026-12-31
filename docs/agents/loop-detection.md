# Loop Detection and Anomalies

**Not wired in this release:** the `worker-anomaly` container starts without a database client and skips every cycle, so no loop or stuck session is detected, alerted on or paused. The `worker-cost-anomaly` container cannot complete its database queries either. The rest of this page describes what the code is written to do, not what happens.

Oxy includes workers that monitor for loops, stuck sessions, and unusual spend/activity patterns.

## What this feature does
- Agent anomaly detector looks for infinite loops/stuck sessions and can alert or pause.
- Cost anomaly detector can alert and optionally auto-suspend on extreme spend spikes.
- Notifications can be sent via configured channels (email; Slack planned).

## What this does NOT guarantee
- No perfect detection of all loops or anomalies; heuristics are best-effort.
- No guarantee of instant response; worker cadence and control-path latency apply.

## Configuration
- Enable and tune anomaly thresholds (e.g., multiples of baseline spend) in worker settings.
- Configure notification channels (email required; Slack planned/optional if integrated).
- Pair with budgets and kill switch for stronger enforcement.

## Limitations / known gaps
- Heuristics may produce false positives/negatives.
- Auto-suspend requires agents to respect Oxy control paths; external workloads may keep running.***
