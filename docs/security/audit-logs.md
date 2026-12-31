# Audit & Request Logs (configurable retention, privacy-aware)

What is stored
- `request_logs`: org-scoped request metadata (ids, timestamps, model/provider, token counts, cost, latency, cache hit, threat flags). Cost attribution tags are not written in this release. Content snapshots depend on privacy mode:
  - `zero_prompt_logging`: no prompt/response text; snapshots are null.
  - `metadata_only` (default): metadata only; snapshots null.
  - `debug_full`: prompt/response snapshots stored only if `OXY_DEBUG_FULL_LOGS=true`.
- `admin_audit_logs`: admin actions (e.g., settings changes), with the event type, the actor, the time and metadata.

Retention
- Per-org `request_log_retention_days` (min 7, default 365, max 2555). The window is stored; **nothing in the shipped stack deletes rows older than it**.
- The long-term retention add-on changes the window the retention job would use; the job is not scheduled.

Privacy modes
- `zero_prompt_logging`: no raw text persisted; token counts/metadata only.
- `metadata_only`: default; still drops prompt/response snapshots.
- `debug_full`: allows snapshots only when explicitly enabled via env; otherwise text is dropped.

Exports
- `GET /v1/exports/requests.csv` returns CSV of `request_logs` with metadata fields; it has no prompt or response text.

Example log record (metadata_only)
```
{
  "id": "log_123",
  "organization_id": "org_1",
  "project_id": "proj_1",
  "api_key_id": "key_1",
  "model": "gpt-4.1-mini",
  "provider": "openai",
  "status": "success",
  "latency_ms": 120,
  "prompt_tokens": 12,
  "completion_tokens": 6,
  "cost_usd": 0.0025,
  "privacy_mode": "metadata_only",
  "prompt_snapshot": null,
  "response_snapshot": null,
  "created_at": "2025-01-01T00:00:00Z"
}
```

Example CSV export snippet
```
id,created_at,provider,model,status,latency_ms,prompt_tokens,completion_tokens,total_tokens,cost_usd,project_id
log_123,2025-01-01T00:00:00Z,openai,gpt-4.1-mini,success,120,12,6,18,0.0025,proj_1
```

Limitations and cautions
- Best-effort technical/audit logging; not a compliance guarantee (SOC2/HIPAA/etc.).
- Old rows stay until you delete them: no job in the shipped stack does it.
- Snapshots obey privacy mode and debug flag; secret data should not be sent if it must never be stored.
