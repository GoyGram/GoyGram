from typing import Any


def validate_upload_part_size(part_size: int) -> None:
    if part_size < 1024 or part_size % 1024 or 524288 % part_size:
        raise ValueError("part_size must be a multiple of 1024 that divides 524288")


def read_upload_part(handle: Any, part_size: int) -> bytes:
    first = handle.read(part_size)
    if not isinstance(first, bytes):
        raise TypeError("upload source must return bytes")
    if not first or len(first) == part_size:
        return first
    chunk = bytearray(first)
    while len(chunk) < part_size:
        more = handle.read(part_size - len(chunk))
        if not isinstance(more, bytes):
            raise TypeError("upload source must return bytes")
        if not more:
            break
        chunk.extend(more)
    return bytes(chunk)
