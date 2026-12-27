"""SSRF protection for outbound connector traffic.

Policy is *server-side* configuration (``EgressPolicy``); a connector definition can never loosen
it. Every request goes through :func:`resolve_target`, which

* accepts only ``https`` (``http`` only when the operator opts in), without credentials in the URL,
* resolves the host itself and requires **every** returned address to be allowed (so numeric
  tricks like ``2130706433`` / ``0x7f000001`` / ``127.1``, IPv4-mapped/NAT64/6to4 IPv6 and
  mixed public+private DNS answers are all judged on the real address),
* blocks loopback / private / link-local / carrier-grade NAT / multicast / reserved / unspecified
  and cloud metadata addresses (metadata and link-local stay blocked even when private networks
  are allowed),
* optionally enforces a host allow-list and port allow-list.

The caller then connects to the *validated IP* (DNS-rebinding safe) - see ``connectors.http``.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

Resolver = Callable[[str, int], list[str]]

MAX_URL_LENGTH = 2048
ALWAYS_BLOCKED_HOSTS = frozenset({
    "metadata", "metadata.google.internal", "instance-data", "instance-data.ec2.internal",
    "metadata.tencentyun.com", "metadata.platformequinix.com",
})
METADATA_IPS = frozenset(ipaddress.ip_address(a) for a in (
    "169.254.169.254", "169.254.170.2", "169.254.169.123", "100.100.100.200", "192.0.0.192",
    "fd00:ec2::254", "fd00:ec2::23",
))
_PRIVATE_CLASS = frozenset({"loopback", "private", "carrier_grade_nat"})
_CGNAT = ipaddress.ip_network("100.64.0.0/10")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class SSRFError(ValueError):
    """Target rejected by the egress policy."""

    def __init__(self, message: str, code: str = "blocked_target") -> None:
        super().__init__(message)
        self.code = code


class EgressPolicy(BaseModel):
    allow_private_networks: bool = False
    allow_insecure_http: bool = False
    allowed_hosts: list[str] = Field(default_factory=list)
    trusted_internal_hosts: list[str] = Field(default_factory=list)
    allowed_ports: list[int] | None = None


@dataclass(frozen=True)
class ResolvedTarget:
    scheme: str
    host: str
    port: int
    path_and_query: str
    addresses: list[str]

    @property
    def host_header(self) -> str:
        default = 443 if self.scheme == "https" else 80
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == default else f"{host}:{self.port}"


def system_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(i[4][0]) for i in infos))


def _embedded(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    if not isinstance(ip, ipaddress.IPv6Address):
        return []
    out: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped is not None:
        out.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        out.append(ip.sixtofour)
    if ip.teredo is not None:
        out.extend(ip.teredo)
    if ip in _NAT64:
        out.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return out


def classify_ip(address: str) -> str | None:
    """Return why ``address`` is not a public unicast address, or ``None`` if it is public."""
    ip = ipaddress.ip_address(address)
    for inner in _embedded(ip):
        reason = classify_ip(str(inner))
        if reason:
            return reason
    if ip in METADATA_IPS:
        return "metadata"
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_multicast:
        return "multicast"
    if ip.is_link_local:
        return "link_local"
    if ip.is_loopback:
        return "loopback"
    if ip.is_reserved:
        return "reserved"
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT:
        return "carrier_grade_nat"
    if ip.is_private:
        return "private"
    if not ip.is_global:
        return "non_global"
    return None


def _host_matches(host: str, patterns: list[str]) -> bool:
    for pat in patterns:
        p = pat.strip().lower().rstrip(".")
        if p.startswith("*."):
            if host.endswith(p[1:]) and host != p[2:]:
                return True
        elif host == p:
            return True
    return False


def parse_url(url: str) -> tuple[str, str, int, str]:
    """Syntactic validation only (no DNS): returns ``(scheme, host, port, path_and_query)``."""
    if not isinstance(url, str) or not url:
        raise SSRFError("URL is empty", "invalid_url")
    if len(url) > MAX_URL_LENGTH:
        raise SSRFError("URL is too long", "invalid_url")
    if any(ord(c) <= 0x20 or ord(c) == 0x7F or c == "\\" for c in url):
        raise SSRFError("URL contains whitespace, control or backslash characters", "invalid_url")
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError as e:
        raise SSRFError(f"invalid URL: {e}", "invalid_url") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise SSRFError(f"scheme {scheme!r} is not allowed; use https", "scheme_not_allowed")
    if "@" in parts.netloc:
        raise SSRFError("credentials in the URL are not allowed (use the auth configuration)",
                        "invalid_url")
    if not host:
        raise SSRFError("URL has no host", "invalid_url")
    if "%" in host:
        raise SSRFError("IPv6 zone identifiers are not allowed", "invalid_url")
    if port is None:
        port = 443 if scheme == "https" else 80
    elif port == 0:
        raise SSRFError("port 0 is not allowed", "invalid_url")
    host = host.lower().rstrip(".")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise SSRFError("host name is not valid", "invalid_url") from None
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return scheme, host, port, path


def resolve_target(url: str, policy: EgressPolicy, resolver: Resolver | None = None) -> ResolvedTarget:
    scheme, host, port, path = parse_url(url)
    if scheme == "http" and not policy.allow_insecure_http:
        raise SSRFError("plain http is not allowed by the egress policy; use https",
                        "scheme_not_allowed")
    if host in ALWAYS_BLOCKED_HOSTS:
        raise SSRFError(f"host {host!r} is blocked (cloud metadata name)", "blocked_target")
    if (host == "localhost" or host.endswith(".localhost")) and not policy.allow_private_networks:
        raise SSRFError(f"host {host!r} is blocked (local name)", "blocked_target")
    if policy.allowed_ports is not None and port not in policy.allowed_ports:
        raise SSRFError(f"port {port} is not in the allowed port list", "port_not_allowed")
    if policy.allowed_hosts and not _host_matches(host, policy.allowed_hosts):
        raise SSRFError(f"host {host!r} is not in the egress allow-list", "host_not_allowed")

    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        addresses = [str(literal)]
    else:
        try:
            addresses = (resolver or system_resolver)(host, port)
        except OSError as e:
            raise SSRFError(f"could not resolve host {host!r}: {e}", "dns_failure") from None
        if not addresses:
            raise SSRFError(f"could not resolve host {host!r}: no addresses", "dns_failure")
    trusted = _host_matches(host, policy.trusted_internal_hosts)
    safe: list[str] = []
    for addr in addresses:
        try:
            reason = classify_ip(addr)
        except ValueError:
            raise SSRFError(f"resolver returned an invalid address {addr!r}", "dns_failure") from None
        if reason is not None:
            private_ok = reason in _PRIVATE_CLASS and (policy.allow_private_networks or trusted)
            if not private_ok:
                raise SSRFError(
                    f"host {host!r} resolves to a {reason.replace('_', ' ')} address ({addr}); "
                    "outbound requests to non-public addresses are blocked", "blocked_target")
        safe.append(addr)
    return ResolvedTarget(scheme=scheme, host=host, port=port, path_and_query=path,
                          addresses=list(dict.fromkeys(safe)))


def precheck_target(url: str, policy: EgressPolicy) -> list[str]:
    """Network-free screening used when a connector is *saved*: scheme, allow-lists, blocked names
    and IP literals. Returns problems (empty = passes). Real DNS resolution happens at connect
    time and on every request - a host name passing here can still be blocked there."""
    try:
        scheme, host, port, _ = parse_url(url)
    except SSRFError as e:
        return [str(e)]
    if scheme == "http" and not policy.allow_insecure_http:
        return ["plain http is not allowed by the egress policy; use https"]
    if host in ALWAYS_BLOCKED_HOSTS:
        return [f"host {host!r} is blocked (cloud metadata name)"]
    if (host == "localhost" or host.endswith(".localhost")) and not policy.allow_private_networks:
        return [f"host {host!r} is blocked (local name)"]
    if policy.allowed_ports is not None and port not in policy.allowed_ports:
        return [f"port {port} is not in the allowed port list"]
    if policy.allowed_hosts and not _host_matches(host, policy.allowed_hosts):
        return [f"host {host!r} is not in the egress allow-list"]
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return []
    try:
        resolve_target(url, policy, resolver=lambda h, p: [])  # literal: no DNS involved
    except SSRFError as e:
        return [str(e)]
    return []
