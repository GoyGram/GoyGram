# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DcEndpoint:
    dc_id: int
    host: str
    port: int


def get_dynamic_dc_config(timeout: int = 6) -> dict[int, list[DcEndpoint]]:
    _ = timeout
    by_dc: dict[int, list[DcEndpoint]] = {
        1: [DcEndpoint(dc_id=1, host="149.154.175.53", port=443)],
        2: [DcEndpoint(dc_id=2, host="149.154.167.50", port=443), DcEndpoint(dc_id=2, host="149.154.167.51", port=443)],
        3: [DcEndpoint(dc_id=3, host="149.154.175.100", port=443)],
        4: [
            DcEndpoint(dc_id=4, host="149.154.167.90", port=443),
            DcEndpoint(dc_id=4, host="149.154.167.91", port=443),
            DcEndpoint(dc_id=4, host="149.154.167.92", port=443),
        ],
        5: [DcEndpoint(dc_id=5, host="91.108.56.130", port=443)],
    }
    by_dc[0] = by_dc[2]
    return by_dc


def pick_dc_endpoint(dc_map: dict[int, list[DcEndpoint]], preferred_dc: int | None = None) -> DcEndpoint:
    order = (0, 4, 2, 1, 5, 3, *dc_map)
    if preferred_dc is not None:
        order = (preferred_dc, *order)
    for dc_id in dict.fromkeys(order):
        if endpoints := dc_map.get(dc_id):
            return endpoints[0]
    raise RuntimeError("No available endpoint in DC map")


def probe_dc_endpoint(endpoint: DcEndpoint, timeout: float = 2.0) -> bool:
    import socket

    try:
        with socket.create_connection((endpoint.host, endpoint.port), timeout=timeout):
            return True
    except OSError:
        return False


def pick_reachable_dc(dc_map: dict[int, list[DcEndpoint]], preferred_dc: int | None = None) -> DcEndpoint:
    order = (4, 2, 1, 5, 3, 0, *dc_map)
    if preferred_dc is not None:
        order = (preferred_dc, *order)
    seen: set[DcEndpoint] = set()
    fallback: DcEndpoint | None = None
    for dc_id in dict.fromkeys(order):
        for endpoint in dc_map.get(dc_id, ()):
            if endpoint in seen:
                continue
            seen.add(endpoint)
            if fallback is None:
                fallback = endpoint
            if probe_dc_endpoint(endpoint):
                return endpoint
    if fallback is None:
        raise RuntimeError("No available endpoint in DC map")
    return fallback


async def pick_reachable_dc_async(
    dc_map: dict[int, list[DcEndpoint]],
    preferred_dc: int | None = None,
) -> DcEndpoint:
    import asyncio

    return await asyncio.to_thread(pick_reachable_dc, dc_map, preferred_dc=preferred_dc)
