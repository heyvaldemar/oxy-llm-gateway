"""
Where the engine may send a request whose address someone typed in.

An MCP server's URL comes from an organization's owner or admin. Unchecked, the
engine fetches whatever it names, from inside the stack: its own Redis,
PostgREST, GoTrue, the fake provider in the proofs, a cloud's metadata service.
So before every such request:

- only http and https, no user:password@ in the URL;
- the name is resolved once and every address it resolves to must be public
  (not loopback, private, link-local, CGNAT, multicast, reserved or unspecified);
- the request then goes to the address that was checked, not to the name again,
  so a DNS answer that changes between the check and the connection (DNS
  rebinding) cannot point it inside. The Host header keeps the name, and for
  https TLS still verifies the certificate against the name (SNI);
- redirects are not followed (callers pass follow_redirects=False).

An MCP server inside the operator's own network is allowed by naming it in
MCP_ALLOWED_HOSTS: comma-separated host or host:port, e.g.
"mcp-tools:3001,tools.internal". Only the operator sets it; nothing an
organization sends can.
"""

import asyncio
import ipaddress
import os
import socket
from dataclasses import dataclass
from typing import Awaitable, Callable, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit


class OutboundURLRefused(ValueError):
    """The URL names a place the engine does not send requests to. The message is for the
    server's log; `told` is what may be said to whoever sent the URL."""

    def __init__(self, reason: str, told: Optional[str] = None):
        super().__init__(reason)
        self.told = told or reason


@dataclass(frozen=True)
class PinnedURL:
    """A checked URL: send to `url` with these headers and extensions."""

    url: str                     # the original URL with its host replaced by the checked address
    host_header: str             # the original host[:port]
    sni_hostname: Optional[str]  # https to a name: the name TLS verifies

    def request_kwargs(self) -> dict:
        kwargs = {"headers": {"Host": self.host_header}, "follow_redirects": False}
        if self.sni_hostname:
            kwargs["extensions"] = {"sni_hostname": self.sni_hostname}
        return kwargs


Resolver = Callable[[str, int], Awaitable[List[str]]]


async def _resolve(host: str, port: int) -> List[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    out: List[str] = []
    for info in infos:
        addr = info[4][0]
        if addr not in out:
            out.append(addr)
    return out


def allowed_hosts(raw: Optional[str] = None) -> set:
    raw = os.getenv("MCP_ALLOWED_HOSTS", "") if raw is None else raw
    return {h.strip().lower() for h in raw.split(",") if h.strip()}


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified
    )


async def check_outbound_url(
    url: str,
    allowed: Optional[Iterable[str]] = None,
    resolve: Optional[Resolver] = None,
) -> PinnedURL:
    """Check `url` and pin it to the address that was checked, or raise OutboundURLRefused."""
    resolve = resolve or _resolve
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise OutboundURLRefused("the URL cannot be parsed")
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise OutboundURLRefused("only http and https URLs are allowed")
    if parts.username is not None or parts.password is not None:
        raise OutboundURLRefused("a URL with credentials in it is not allowed")
    if parts.query:
        raise OutboundURLRefused("a server URL has no query string")
    host = (parts.hostname or "").lower()
    if not host:
        raise OutboundURLRefused("the URL has no host")
    port = port or (443 if scheme == "https" else 80)

    allow = allowed_hosts() if allowed is None else {h.lower() for h in allowed}
    listed = host in allow or "%s:%d" % (host, port) in allow

    try:
        addresses = await resolve(host, port)
    except (OSError, UnicodeError):
        raise OutboundURLRefused("the host %s does not resolve" % host)
    if not addresses:
        raise OutboundURLRefused("the host %s does not resolve" % host)
    if not listed:
        for address in addresses:
            if not _is_public(address):
                raise OutboundURLRefused(
                    "%s resolves to %s, an address inside a private network; "
                    "the operator allows such a server by naming it in MCP_ALLOWED_HOSTS" % (host, address),
                    told="the server's name leads to an address that is not allowed; "
                         "the operator allows such a server by naming it in MCP_ALLOWED_HOSTS",
                )

    pinned = addresses[0]
    netloc = "[%s]:%d" % (pinned, port) if ":" in pinned else "%s:%d" % (pinned, port)
    is_name = True
    try:
        ipaddress.ip_address(host)
        is_name = False
    except ValueError:
        pass
    return PinnedURL(
        url=urlunsplit((scheme, netloc, parts.path.rstrip("/"), "", "")),
        host_header=parts.netloc.rsplit("@", 1)[-1],
        sni_hostname=host if scheme == "https" and is_name else None,
    )


def joined(pinned: PinnedURL, path: str) -> Tuple[str, dict]:
    """(url, request kwargs) for `path` under a checked server URL."""
    return pinned.url + path, pinned.request_kwargs()
