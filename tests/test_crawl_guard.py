import ipaddress
import socket
import threading

import pytest

from app.crawl.fetcher import FetchError, validate_url
from app.crawl.netguard import BlockedAddressError, GuardedBackend, is_public_address


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.1.2.3", "172.16.5.4", "192.168.1.1", "169.254.169.254", "100.64.0.1",
        "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "fe80::1", "fc00::1", "fd12::1",
        "::ffff:127.0.0.1", "::ffff:10.0.0.1", "64:ff9b::a00:1", "64:ff9b::a9fe:a9fe",
        "64:ff9b:1::1",
    ],
)  # fmt: skip
def test_non_public_addresses_blocked(address: str) -> None:
    assert not is_public_address(ipaddress.ip_address(address))


# 64:ff9b::689a:5969 is NAT64 for 104.154.89.105, as seen on DNS64 networks.
@pytest.mark.parametrize(
    "address", ["93.184.216.34", "8.8.8.8", "2606:2800:220:1::1", "64:ff9b::689a:5969"]
)
def test_public_addresses_allowed(address: str) -> None:
    assert is_public_address(ipaddress.ip_address(address))


def test_backend_refuses_loopback_before_connecting() -> None:
    # A real listening socket on loopback: the default policy must never connect to it.
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(1.0)
    accepted: list[bool] = []

    def accept() -> None:
        try:
            server.accept()
            accepted.append(True)
        except OSError:
            pass  # timeout or closed: nobody connected

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        with pytest.raises(BlockedAddressError):
            GuardedBackend().connect_tcp("127.0.0.1", server.getsockname()[1], timeout=1)
        with pytest.raises(BlockedAddressError):
            GuardedBackend(resolver=lambda h, p: ["127.0.0.1"]).connect_tcp("internal.test", 80)
        thread.join(timeout=2)
    finally:
        server.close()
    assert accepted == []


def test_mixed_public_and_private_records_blocked() -> None:
    backend = GuardedBackend(resolver=lambda h, p: ["93.184.216.34", "10.0.0.7"])

    with pytest.raises(BlockedAddressError):
        backend.connect_tcp("rebind.test", 443)


def test_unix_sockets_refused() -> None:
    with pytest.raises(BlockedAddressError):
        GuardedBackend().connect_unix_socket("/var/run/docker.sock")


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("file:///etc/passwd", "unsupported scheme"),
        ("gopher://example.com/", "unsupported scheme"),
        ("http://user:pw@example.com/", "credentials in URL"),
        ("http://example.com:8080/", "non-standard port"),
        ("https://example.com:22/", "non-standard port"),
        ("http:///nohost", "no host"),
    ],
)
def test_validate_url_rejects(url: str, reason: str) -> None:
    with pytest.raises(FetchError) as info:
        validate_url(url)
    assert info.value.reason == reason


def test_validate_url_accepts_default_ports() -> None:
    assert validate_url("https://example.com:443/a") == "https://example.com:443/a"
    assert validate_url("http://example.com/") == "http://example.com/"
