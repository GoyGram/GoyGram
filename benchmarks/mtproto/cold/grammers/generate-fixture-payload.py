from hashlib import shake_256
from pathlib import Path

(Path(__file__).resolve().parent / "upload.bin").write_bytes(shake_256(b"\x00").digest(32768))
