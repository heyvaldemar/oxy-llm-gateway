# API Keys (Dashboard + API)

- Manage organization/project API keys from the dashboard (create/revoke; secrets shown once).
- Backed by `POST/GET/DELETE /v1/api-keys` APIs.
- Only an owner or admin creates a key; any member lists them and revokes one.
- These APIs take a signed-in person's access token. An API key gets 403: a key does not issue or revoke keys ([what a key may do](../../SECURITY.md#how-oxy-handles-secrets-and-data)).
- Keys are controlled by the organization that owns them; rotate and scope them per your policy.

Limitations & disclaimers
- Best-effort tooling; not a security certification or SLA.
- Keys and secret storage are your responsibility; rotate regularly.

For general caveats and non-goals, see `docs/product/known-gaps-and-non-goals.md`.

