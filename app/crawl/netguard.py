"""SSRF protection, enforced where sockets are opened.

Every TCP connection resolves the hostname itself and refuses unless every resolved address
is publicly routable. Checking at connect time (not before the request) closes DNS
rebinding: the address dialled is the address checked. TLS still verifies the certificate
against the original hostname, because httpcore passes it as the SNI/server_hostname.
"""

import ipaddress
import socket
from collections.abc import Callable, Iterable
from typing import Any

import httpcore

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IpPolicy = Callable[[IPAddress], bool]

_BLOCKED_NETWORKS = [
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",  # carrier-grade NAT
        "127.0.0.0/8",
        "169.254.0.0/16",  # link-local, cloud metadata (169.254.169.254)
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
        "64:ff9b:1::/48",  # local-use NAT64
    )
]
# Well-known NAT64 prefix: DNS64 networks synthesize these for every IPv4 host, so the
# embedded IPv4 address is what must be judged (it may be private).
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class BlockedAddressError(httpcore.ConnectError):
    """The destination resolves to an address the crawler must not reach."""


def is_public_address(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        elif address in _NAT64:
            address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    if any(address in network for network in _BLOCKED_NETWORKS):
        return False
    return address.is_global


Resolver = Callable[[str, int], list[str]]


def system_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


class GuardedBackend(httpcore.NetworkBackend):
    """httpcore network backend that only dials addresses allowed by `policy`.

    Production code uses the default policy (public addresses only). Tests may pass a
    policy that also admits 127.0.0.1 so a local test server can be crawled.
    """

    def __init__(
        self,
        policy: IpPolicy = is_public_address,
        resolver: Resolver = system_resolver,
        inner: httpcore.NetworkBackend | None = None,
    ) -> None:
        self._policy = policy
        self._resolver = resolver
        self._inner = inner or httpcore.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        try:
            addresses = [ipaddress.ip_address(host)]
        except ValueError:
            try:
                addresses = [ipaddress.ip_address(a) for a in self._resolver(host, port)]
            except OSError as exc:
                raise httpcore.ConnectError(f"DNS lookup failed for {host}") from exc
        if not addresses:
            raise httpcore.ConnectError(f"No addresses for {host}")
        # Refuse if any address is blocked: a hostname mixing public and private records
        # is a rebinding or misconfiguration signal either way.
        if not all(self._policy(a) for a in addresses):
            raise BlockedAddressError(f"{host} resolves to a non-public address")
        last_error: Exception | None = None
        for address in addresses:  # every one already checked; try them in resolver order
            try:
                return self._inner.connect_tcp(
                    str(address),
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except httpcore.ConnectError as exc:
                last_error = exc
        raise httpcore.ConnectError(f"Could not connect to {host}") from last_error

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[Any] | None = None
    ) -> httpcore.NetworkStream:
        raise BlockedAddressError("Unix sockets are not allowed")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)
