# Add-ons

Add-ons are per-organization feature flags. Each active row in `organization_add_ons` (one per `add_on_id`, `canceled_at` empty) turns one capability on for that organization. `core/addons.py` reads the flags; the routes and workers below check them.

## Enabling an add-on

- Insert a row into `organization_add_ons` for the organization with the `add_on_id` below (columns in `db/schema.sql`). Set `canceled_at` to turn it off again. Nothing in Oxy sells or bills add-ons.
- `GET /add-ons/catalog?organization_id=<id>` lists the flags with `enabled` for that organization; the caller must be an active member of it.

## The flags

| `add_on_id` | What checks it | Effect |
|---|---|---|
| `sso` | `POST /auth/sso/configure` (`routes/sso.py`) | SSO configuration is refused with 403 until the flag is on |
| `white_label` | `POST /v1/org` (`routes/org_v1.py`) | Changing `logo_url` is refused with 403 until the flag is on |
| `audit_logs` | log retention worker (`workers/log_retention.py`) | The retention job would use `ADDON_AUDIT_LOG_RETENTION_DAYS` instead of the organization's own window, clamped to 7–2555 days; the job is not scheduled in this release |
| `extra_project` | project creation (`main.py`) | The plan's project cap grows by `EXTRA_PROJECT_ADDON_INCREMENT`, never above `PROJECT_HARD_MAX` |
| `dedicated_support` | nothing in code | A label only; it changes no behavior |

## SSO

SSO sign-in does not work in this release: `POST /auth/sso/callback` answers 501, and the database functions that `POST /auth/sso/configure` and `POST /auth/sso/lookup` call are not in the schema. Turning the `sso` flag on gives nobody a way to sign in.

## Limits

- Retention and project caps are bounded by the clamps above; nothing is unlimited.
- No job in the shipped stack deletes old `request_logs`, and nothing archives them elsewhere.
- White-label covers the organization logo in the dashboard; it does not rewrite emails or system notices.

For general caveats, see `docs/product/known-gaps-and-non-goals.md`.
