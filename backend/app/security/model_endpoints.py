"""Validate user-supplied model endpoints and select only safe socket destinations."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import HTTPException

from app.config import Settings, get_settings

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LOCAL = {"localhost", "127.0.0.1", "::1"}
_SPECIAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home", ".arpa",
                     ".localdomain", ".invalid", ".onion", ".test")
_BAD_URL = "请填写公网 HTTPS 接口地址，不含账号、密码、查询参数或片段"
_BLOCKED = "模型接口须指向公网地址，禁止访问本机、内网和保留地址"
_PROXY_RANGE = ipaddress.ip_network("198.18.0.0/15")
_PROXY_ERROR = "检测到代理 Fake-IP，无法确认公网地址。请将该域名加入代理的真实 IP 解析列表后重试"


def _origins(value: str) -> set[str]:
    return {item.strip().lower().rstrip("/") for item in value.split(",") if item.strip()}


def _public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.is_loopback:
        return False
    if ip.version == 4:
        # Shared platform services and special-use ranges vary across Python releases.
        return ip != ipaddress.ip_address("168.63.129.16") and ip not in ipaddress.ip_network("192.0.0.0/24")
    # Exclude mapped, translation and transition addresses, including 6to4 and Teredo.
    return (ip in ipaddress.ip_network("2000::/3") and ip.sixtofour is None
            and ip.teredo is None and ip not in ipaddress.ip_network("3fff::/20"))


def _literal(host: str):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def validate_endpoint(url: str, settings: Settings | None = None) -> str:
    """Pure URL checks, including for stored profiles. DNS is checked at connection time."""
    settings = settings or get_settings()
    address = url.strip()
    try:
        parts = urlsplit(address)
        host = parts.hostname or ""
        port = parts.port
        if (not address.isascii() or not address.isprintable() or " " in address
                or any(c in address for c in "\\?#") or not host or parts.username is not None
                or port == 0 or parts.netloc.endswith(":") or "%" in parts.netloc
                or not re.fullmatch(r"[/a-zA-Z0-9._~+@:-]*", parts.path)
                or any(segment in {".", ".."} for segment in parts.path.split("/"))):
            raise ValueError
        literal = _literal(host)
        authority = f"[{host}]" if ":" in host else host
        if port is not None:
            authority += f":{port}"
        if parts.netloc.lower() != authority:
            raise ValueError
        origin = f"{parts.scheme}://{authority}"
        if host in _LOCAL:
            if parts.scheme not in {"https", "http"} or origin not in _origins(settings.model_extra_origins):
                raise HTTPException(422, _BLOCKED)
        elif parts.scheme != "https":
            raise ValueError
        elif literal is not None:
            if not _public(literal):
                raise HTTPException(422, _BLOCKED)
        else:
            # A public DNS name must be fully qualified. Reject alternate numeric host forms.
            labels = host.split(".")
            if (len(host) > 253 or len(labels) < 2 or not all(map(_LABEL.fullmatch, labels))
                    or not re.search("[a-z]", labels[-1]) or re.fullmatch("0x[0-9a-f]+", labels[-1])
                    or host.endswith(_SPECIAL_SUFFIXES)):
                raise ValueError
        return urlunsplit((parts.scheme, authority, parts.path.rstrip("/"), "", ""))
    except ValueError:
        raise HTTPException(422, _BAD_URL) from None


def _public_dns(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve a proxy placeholder independently. Only the hostname leaves this function."""
    ips = []
    try:
        # A fixed numeric resolver avoids recursively consulting the same local DNS.
        # No model client, credentials, URL path, cookies or proxy environment are shared.
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=2.5) as client:
            for kind, record_type in (("A", 1), ("AAAA", 28)):
                with client.stream(
                    "GET", "https://1.1.1.1/dns-query", params={"name": host, "type": kind},
                    headers={"Host": "cloudflare-dns.com", "Accept": "application/dns-json",
                             "Accept-Encoding": "identity"},
                    extensions={"sni_hostname": "cloudflare-dns.com"},
                ) as response:
                    if response.status_code != 200:
                        raise ValueError
                    buf = bytearray()
                    for chunk in response.iter_bytes():
                        buf.extend(chunk)
                        if len(buf) > 65536:
                            raise ValueError
                data = json.loads(buf)
                question, = data["Question"]
                if (data["Status"] != 0 or data.get("TC") or question["type"] != record_type
                        or question["name"].rstrip(".").lower() != host):
                    raise ValueError
                for answer in data.get("Answer", []):
                    if answer["type"] in (1, 28):
                        ip = ipaddress.ip_address(answer["data"])
                        if answer["type"] != record_type or ip.version != (4 if kind == "A" else 6):
                            raise ValueError
                        ips.append(ip)
        if not ips:
            raise ValueError
    except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
        raise HTTPException(502, _PROXY_ERROR) from None
    return list(dict.fromkeys(ips))


def destinations(url: str, settings: Settings) -> list[str]:
    """Return validated numeric addresses. Never pass the original name to a second resolver."""
    parts = urlsplit(validate_endpoint(url, settings))
    host = parts.hostname
    if host == "localhost":
        return ["127.0.0.1", "::1"]
    if _literal(host) is not None:
        return [host]
    try:
        # An absolute name avoids the server's internal DNS search suffixes.
        records = socket.getaddrinfo(host + ".", parts.port or 443, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(ipaddress.ip_address(record[4][0]) for record in records))
        if not ips:
            raise ValueError
    except (OSError, ValueError):
        raise HTTPException(502, "无法解析模型接口域名，请检查地址与 DNS") from None
    # An IP literal, a private answer, or a mixed result must never trigger fallback.
    # Replace only a complete set of proxy placeholders. Apply the normal checks below
    # to both address families before allowing a socket to be opened.
    if all(ip in _PROXY_RANGE for ip in ips):
        if not settings.model_fake_ip_dns:
            raise HTTPException(422, _PROXY_ERROR)
        ips = _public_dns(host)
    if not all(_public(ip) for ip in ips):
        raise HTTPException(422, _BLOCKED)
    return [str(ip) for ip in sorted(ips, key=lambda ip: ip.version)]


def check_new_endpoint(url: str) -> None:
    """Catch unsafe DNS answers on save. Built-in presets can still be saved offline."""
    settings = get_settings()
    parts = urlsplit(url)
    if f"{parts.scheme}://{parts.netloc}" not in _origins(settings.model_allowed_origins):
        destinations(url, settings)
