from __future__ import annotations

import asyncio
import os
import re as _re
from collections.abc import Awaitable, Callable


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


async def close_failed_socket(writer: asyncio.StreamWriter, timeout: float) -> None:
    writer.close()
    try:
        async with asyncio.timeout(timeout):
            await writer.wait_closed()
    except asyncio.CancelledError:
        writer.transport.abort()
        raise
    except Exception:
        writer.transport.abort()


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
    from urllib.parse import unquote, urlparse

    p = urlparse(raw)
    scheme = p.scheme.lower()
    if scheme not in {"socks5", "socks5h", "http"}:
        return None
    if not p.hostname or not p.port:
        return None
    user = unquote(p.username) if p.username else None
    pwd = unquote(p.password) if p.password else None
    return ProxyCfg(scheme, p.hostname, p.port, user, pwd)


async def read_http_headers(reader: asyncio.StreamReader, limit: int = 65536) -> bytes:
    try:
        headers = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError:
        raise ConnectionError("HTTP proxy response headers are too large") from None
    except asyncio.IncompleteReadError:
        raise ConnectionError("HTTP proxy closed connection during CONNECT") from None
    if len(headers) > limit:
        raise ConnectionError("HTTP proxy response headers are too large")
    return headers


async def http_connect_handshake(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    proxy: ProxyCfg,
    destination_host: str,
    destination_port: int,
    read_headers: Callable[[asyncio.StreamReader], Awaitable[bytes]],
) -> None:
    host, _, _ = proxy_destination(destination_host, destination_port)
    authority = f"{host}:{destination_port}"
    auth = ""
    if proxy.user is not None or proxy.pwd is not None:
        import base64

        token = f"{proxy.user or ''}:{proxy.pwd or ''}".encode("utf-8")
        auth = f"Proxy-Authorization: Basic {base64.b64encode(token).decode('ascii')}\r\n"
    request = (
        f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n{auth}Proxy-Connection: Keep-Alive\r\n\r\n"
    ).encode("ascii")
    writer.write(request)
    await writer.drain()
    response = await read_headers(reader)
    head = response.split(b"\r\n", 1)[0]
    match = _re.fullmatch(rb"HTTP/1\.[01] ([0-9]{3})(?: [^\r\n]*)?", head)
    if match is None:
        raise ConnectionError("malformed HTTP proxy status line")
    status = int(match[1])
    if not 200 <= status < 300:
        raise ConnectionError(f"HTTP proxy CONNECT failed with status {status}")


async def socks5_handshake(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    proxy: ProxyCfg,
    destination_host: str,
    destination_port: int,
) -> None:
    _, atyp, address = proxy_destination(destination_host, destination_port)
    methods = [0]
    if proxy.user is not None or proxy.pwd is not None:
        methods.append(2)
    writer.write(bytes([5, len(methods), *methods]))
    await writer.drain()
    response = await reader.readexactly(2)
    if response[0] != 5 or response[1] not in methods:
        raise ConnectionError(f"SOCKS5 auth method negotiation failed: {response.hex()}")
    if response[1] == 2:
        username = (proxy.user or "").encode()
        password = (proxy.pwd or "").encode()
        if not 1 <= len(username) <= 255 or not 1 <= len(password) <= 255:
            raise ValueError("SOCKS5 username/password must be 1 to 255 bytes")
        writer.write(bytes([1, len(username)]) + username + bytes([len(password)]) + password)
        await writer.drain()
        auth_reply = await reader.readexactly(2)
        if auth_reply[0] != 1 or auth_reply[1] != 0:
            raise ConnectionError(f"SOCKS5 auth failed: {auth_reply.hex()}")
    request = bytes([5, 1, 0, atyp]) + address + destination_port.to_bytes(2, "big")
    writer.write(request)
    await writer.drain()
    head = await reader.readexactly(4)
    if head[:3] != b"\x05\x00\x00":
        raise ConnectionError(f"SOCKS5 connect failed: {head.hex()}")
    atyp = head[3]
    if atyp == 1:
        await reader.readexactly(4 + 2)
    elif atyp == 3:
        length = await reader.readexactly(1)
        if not length[0]:
            raise ConnectionError("SOCKS5 reply has an empty domain")
        await reader.readexactly(length[0] + 2)
    elif atyp == 4:
        await reader.readexactly(16 + 2)
    else:
        raise ConnectionError(f"SOCKS5 reply has unknown ATYP={atyp}")
