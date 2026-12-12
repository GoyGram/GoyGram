from __future__ import annotations

import json
import logging
import os
from contextlib import suppress
from pathlib import Path

log = logging.getLogger("goygram.mtproto")


def save_cursor(path: Path, cursor: dict[str, int | dict[int, int]]) -> bool:
    from tempfile import NamedTemporaryFile

    temp_path: Path | None = None
    saved = False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
            temp_path = Path(handle.name)
            json.dump(cursor, handle, separators=(",", ":"))
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, path)
        saved = True
    except OSError:
        log.warning("Could not save the MTProto update cursor", exc_info=True)
    finally:
        if temp_path is not None and not saved:
            with suppress(OSError):
                temp_path.unlink()
    return saved
