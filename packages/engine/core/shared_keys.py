"""
Who may use the operator's own provider keys, the ones in the engine's environment.

An organization that added its own key on the provider page uses that one. Up to 1.1.12 every
other organization used the operator's, and anyone who can sign up can make an organization.
OXY_SHARED_PROVIDER_KEYS names the organizations that may: their ids, comma-separated, or
`all`. Unset, or anything else, shares with nobody.
"""

from __future__ import annotations

import os

SWITCH = "OXY_SHARED_PROVIDER_KEYS"


def may_use_shared_keys(organization_id: object) -> bool:
    named = {entry.strip().lower() for entry in os.getenv(SWITCH, "").split(",")} - {""}
    return "all" in named or str(organization_id).lower() in named
