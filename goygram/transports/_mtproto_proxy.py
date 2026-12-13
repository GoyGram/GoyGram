from __future__ import annotations

import os
import re as _re


class ProxyCfg:
    def __init__(self, scheme: str, host: str, port: int, user: str | None = None, pwd: str | None = None) -> None:
        self.scheme, self.host, self.port, self.user, self.pwd = scheme, host, port, user, pwd


def proxy_destination(host: str, port: int) -> tuple[str, int, bytes]:
    from ipaddress import ip_address

    if not 1 <= port <= 65535:
        raise ValueError("invalid proxy destination port")
    bracketed = host.startswith("[") and host.endswith("]")
    bare = host[1:-1] if bracketed else host
    if "%" in bare:
        raise ValueError("invalid proxy destination host")
    try:
        address = ip_address(bare)
    except ValueError:
        if bracketed:
            raise ValueError("invalid proxy destination host") from None
        try:
            domain = bare.encode("idna")
        except UnicodeError:
            raise ValueError("invalid proxy destination host") from None
        if len(domain) > 253 + domain.endswith(b".") or not _re.fullmatch(
            rb"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?",
            domain,
        ):
            raise ValueError("invalid proxy destination host")
        return domain.decode("ascii"), 3, bytes([len(domain)]) + domain
    if address.version == 6:
        return f"[{address}]", 4, address.packed
    if bracketed:
        raise ValueError("invalid proxy destination host")
    return str(address), 1, address.packed


def read_proxy_config(proxy_url: str | None) -> ProxyCfg | None:
    if proxy_url:
        raw = proxy_url
    else:
        raw = (
            os.getenv("ALL_PROXY")
            or os.getenv("all_proxy")
            or os.getenv("HTTPS_PROXY")
            or os.getenv("https_proxy")
            or os.getenv("HTTP_PROXY")
            or os.getenv("http_proxy")
        )
    if not raw:
        return None
    from urllib.parse import parse_qs, unquote, urlparse

    p = urlparse(raw)
    scheme = p.scheme.lower()
    if (scheme == "tg" and p.hostname == "proxy") or (
        scheme == "https" and p.hostname in {"t.me", "telegram.me"} and p.path == "/proxy"
    ):
        params = parse_qs(p.query)
        try:
            address = params["server"][0]
            port = int(params["port"][0])
            secret = params["secret"][0]
        except (KeyError, ValueError):
            raise ValueError("invalid MTProxy link") from None
        if not 1 <= port <= 65535 or not address:
            raise ValueError("invalid MTProxy endpoint")
        return ProxyCfg("mtproxy", address, port, secret)
    if scheme in {"ws", "wss"} and proxy_url:
        if not p.hostname or p.username is not None or p.fragment or p.port == 0:
            raise ValueError("invalid WebSocket endpoint")
        return ProxyCfg(scheme, p.hostname, p.port or (443 if scheme == "wss" else 80), raw)
    if scheme == "mtproxy" and p.hostname and p.port:
        secret = p.username or parse_qs(p.query).get("secret", [""])[0]
        return ProxyCfg("mtproxy", p.hostname, p.port, secret)
    if scheme not in {"socks5", "socks5h", "http"}:
        if proxy_url:
            raise ValueError("unsupported MTProto proxy scheme")
        return None
    if not p.hostname or not p.port:
        if proxy_url:
            raise ValueError("invalid MTProto proxy endpoint")
        return None
    user = unquote(p.username) if p.username else None
    pwd = unquote(p.password) if p.password else None
    return ProxyCfg(scheme, p.hostname, p.port, user, pwd)
