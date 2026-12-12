from __future__ import annotations


GZIP_PACKED = 0x3072CFA1
MSG_CONTAINER = 0x73F1F8DC
MAX_CONTAINER_ITEMS = 1024
MAX_ENVELOPE_DEPTH = 32
_MAX_GZIP_OUTPUT = 16 * 1024 * 1024
_MAX_GZIP_MEMBERS = 64
_GZIP_INPUT_CHUNK = 64 * 1024


class GzipBudget:
    __slots__ = ("remaining",)

    def __init__(self, limit: int | None = None) -> None:
        self.remaining = _MAX_GZIP_OUTPUT if limit is None else limit

    def unpack(self, packed: bytes) -> bytes:
        import zlib

        if not packed:
            raise ValueError("empty MTProto gzip envelope")
        if self.remaining <= 0:
            raise ValueError("MTProto gzip size limit exceeded")
        chunks: list[bytes] = []
        source = memoryview(packed)
        offset = 0
        for _ in range(_MAX_GZIP_MEMBERS):
            decoder = zlib.decompressobj(31)
            while offset < len(source):
                end = min(offset + _GZIP_INPUT_CHUNK, len(source))
                try:
                    chunk = decoder.decompress(source[offset:end], self.remaining + 1)
                except zlib.error as exc:
                    self.remaining = 0
                    raise ValueError("invalid MTProto gzip envelope") from exc
                if len(chunk) > self.remaining:
                    self.remaining = 0
                    raise ValueError("MTProto gzip size limit exceeded")
                self.remaining -= len(chunk)
                if chunk:
                    chunks.append(chunk)
                offset = end
                if decoder.eof:
                    offset -= len(decoder.unused_data)
                    break
            else:
                self.remaining = 0
                raise ValueError("incomplete MTProto gzip envelope")
            if offset == len(source) or (
                packed[offset] == 0 and packed.count(0, offset) == len(source) - offset
            ):
                return b"".join(chunks)
        raise ValueError("MTProto gzip member count limit exceeded")
