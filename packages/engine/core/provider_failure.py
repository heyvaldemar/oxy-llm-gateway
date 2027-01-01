"""
Whether a provider may bill for a request that ended without an answer.

A provider that has a request goes on generating after the gateway stops waiting. Up to 1.1.12
the reservation of such a request was given back, so requests that always ran longer than the
gateway waited spent past a project's budget with no limit. Whether a provider charges for an
answer nobody read is not said in the documentation (docs/security/budgets.md), so it counts.

The reservation goes back only where it is certain that nothing is owed: the request was never
sent, or the provider answered with an error.
"""

from __future__ import annotations

import json

import httpx

from providers.base import ProviderHTTPError

# No connection was made, or the request could not be written at all.
NEVER_SENT = (
    httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError,
    httpx.UnsupportedProtocol, httpx.LocalProtocolError,
)
# Not the provider's answer about the request: something in between gave up waiting for it.
GAVE_UP_WAITING = (408, 504, 524)


def may_have_been_charged(error: BaseException | None) -> bool:
    """False only where nothing can be owed for the request that ended in `error`."""
    if error is None:  # refused before any provider was asked
        return False
    if isinstance(error, ProviderHTTPError):
        return error.status_code in GAVE_UP_WAITING
    if isinstance(error, httpx.HTTPStatusError):
        if error.response is not None:
            return error.response.status_code in GAVE_UP_WAITING
        # An adapter's own report of a failure it caught (the local one): the failure decides.
        return not isinstance(error.__cause__ or error.__context__, NEVER_SENT)
    if isinstance(error, ValueError):
        # A setting the adapter refused before sending. An answer that cannot be read is another
        # matter: the provider had the request.
        return isinstance(error, (json.JSONDecodeError, UnicodeDecodeError))
    return not isinstance(error, NEVER_SENT)
