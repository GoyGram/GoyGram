from __future__ import annotations

import struct


def frame_payload_length(data: bytes | bytearray | memoryview, maximum: int, offset: int = 0) -> int:
    size = struct.unpack_from("<I", data, offset)[0]
    if size >= maximum:
        raise ConnectionError("MTProto frame length limit exceeded")
    return size


def cut_frames(buffer: bytearray, limit: int | None, maximum: int) -> list[bytes]:
    out: list[bytes] = []
    pos = 0
    with memoryview(buffer) as view:
        while pos + 4 <= len(view):
            size = frame_payload_length(view, maximum, pos)
            end = pos + 4 + size
            if end > len(view):
                break
            out.append(bytes(view[pos + 4 : end]))
            pos = end
            if limit is not None and len(out) >= limit:
                break
    if pos:
        del buffer[:pos]
    return out
