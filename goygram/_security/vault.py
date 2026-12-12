from __future__ import annotations

import base64
import json
import os
import sqlite3
import stat
import tempfile
from contextlib import suppress
from functools import lru_cache
from pathlib import Path
from threading import Lock
from collections.abc import Mapping
from typing import Any, Protocol, cast
import hashlib
import secrets as _secrets
from goygram._security.payload import field
from goygram.logging import get_logger

log = get_logger("goygram.security")
VAULT_MAGIC_V3 = b"GGV3"
_vault_env_key_warned = False
_warned_vaults: set[Path] = set()
_vault_warning_lock = Lock()


class _VaultCipher(Protocol):
    def encrypt(self, nonce: bytes, plaintext: bytes, aad: bytes) -> bytes: ...
    def decrypt(self, nonce: bytes, ciphertext: bytes, aad: bytes) -> bytes: ...


class _Extension(Protocol):
    def AesGcmContext(self, key: bytes) -> _VaultCipher: ...
    def serialize_constructor(self, name: str, args: Mapping[str, Any]) -> bytes: ...


try:
    from goygram import ext as _native_extension
except Exception:
    _rx: _Extension | None = None
else:
    _rx = cast(_Extension, _native_extension)


def extension() -> _Extension:
    if _rx is None:
        raise RuntimeError("goygram Rust extension is unavailable")
    return _rx


def get_machine_id() -> str:
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            return Path(p).read_text().strip()
        except Exception:
            continue
    try:
        import platform

        return platform.node() or "unknown"
    except Exception:
        return "unknown"


def _vault_env_key() -> bytes | None:
    global _vault_env_key_warned
    env_key = os.getenv("GOYGRAM_VAULT_KEY", "").strip()
    if not env_key:
        return None
    try:
        key = base64.b64decode(env_key, validate=True)
    except Exception:
        key = b""
    if len(key) == 32:
        return key
    if not _vault_env_key_warned:
        _vault_env_key_warned = True
        log.warning(
            "GOYGRAM_VAULT_KEY is not a base64-encoded 32-byte key; falling back to the machine-derived vault key."
        )
    return None


def _vault_master_with_source() -> tuple[bytes, bool]:
    env_key = _vault_env_key()
    if env_key is not None:
        return env_key, False
    return hashlib.sha256(get_machine_id().encode()).digest(), True


def vault_master() -> bytes:
    """Return the configured or machine-derived Vault master key."""
    return _vault_master_with_source()[0]


@lru_cache(maxsize=64)
def pbkdf2_key(master: bytes, salt: bytes) -> _VaultCipher:
    key = hashlib.pbkdf2_hmac("sha256", master, salt, 600000, dklen=32)
    return extension().AesGcmContext(key)


def _derive_vault_key_v3(salt: bytes | None = None) -> tuple[_VaultCipher, bytes, bool]:
    if salt is None:
        salt = _secrets.token_bytes(16)
    master, machine_derived = _vault_master_with_source()
    return pbkdf2_key(master, salt), salt, machine_derived


def encrypt_vault_data(
    data: bytes, session_name: str, salt: bytes | None = None, *, warn_machine: bool = False
) -> bytes:
    cipher, salt, machine_derived = _derive_vault_key_v3(salt)
    if warn_machine and machine_derived:
        log.warning(
            "Session string is encrypted with a machine-derived key and is not portable. Anyone with the string and this host's machine ID can decrypt it. Set GOYGRAM_VAULT_KEY to export with an explicit key."
        )
    nonce = _secrets.token_bytes(12)
    ciphertext = cipher.encrypt(nonce, data, b"")
    return VAULT_MAGIC_V3 + salt + nonce + ciphertext


class UnsupportedVaultFormat(ValueError):
    """An existing vault does not use GGV3 and must not be overwritten."""


def _require_current_format(header: bytes) -> None:
    if not header.startswith(VAULT_MAGIC_V3):
        raise UnsupportedVaultFormat(
            "Unsupported vault format; this version reads only GGV3. "
            "Open an older vault with GoyGram 0.8.42 and save it to a new file."
        )


def _open_vault_data(raw: bytes) -> tuple[bytes, bool]:
    _require_current_format(raw)
    if len(raw) < 48:
        raise ValueError("Truncated GGV3 vault")
    salt, nonce, ciphertext = raw[4:20], raw[20:32], raw[32:]
    cipher, _, machine_derived = _derive_vault_key_v3(salt)
    try:
        return cipher.decrypt(nonce, ciphertext, b""), machine_derived
    except Exception as error:
        raise ValueError("Vault could not be decrypted with the configured key") from error


def decrypt_vault_data(raw: bytes, session_name: str) -> bytes:
    return _open_vault_data(raw)[0]


def check_existing_vault(path: Path) -> None:
    try:
        with path.open("rb") as handle:
            header = handle.read(4)
    except FileNotFoundError:
        return
    if header:
        _require_current_format(header)


def reuse_salt(path: Path) -> bytes | None:
    try:
        with path.open("rb", buffering=0) as handle:
            head = handle.read(20)
    except OSError:
        return None
    if len(head) == 20 and head.startswith(VAULT_MAGIC_V3):
        return head[4:20]
    return None


def write_vault(path: Path, payload: dict[str, Any], session_name: str) -> None:
    check_existing_vault(path)
    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    encrypted = encrypt_vault_data(raw_json, session_name, reuse_salt(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() and _vault_env_key() is None:
        log.warning(
            "Vault %s is created with the machine-derived key (machine-id + salt stored in the file): anyone with this file and this host's machine-id can decrypt it. Set GOYGRAM_VAULT_KEY for a key that does not live on the host.",
            path.name,
        )
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        try:
            with os.fdopen(fd, "wb", closefd=False) as handle:
                handle.write(encrypted)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            with suppress(OSError):
                os.close(fd)
        tmp_path.chmod(0o600)
        os.replace(tmp_path, path)
        log.debug("Vault %s written (AES-256-GCM encrypted).", path.name)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            log.warning("Could not remove temporary vault %s.", tmp_path.name)
        raise


def _first_machine_warning(path: Path) -> bool:
    key = path.resolve()
    with _vault_warning_lock:
        if key in _warned_vaults:
            return False
        _warned_vaults.add(key)
        return True


def read_vault(path: Path, session_name: str, *, warn_machine: bool = True) -> dict[str, Any] | None:
    raw = path.read_bytes()
    if not raw:
        return None
    _require_current_format(raw)
    try:
        plain, machine_derived = _open_vault_data(raw)
        data = json.loads(plain.decode())
    except Exception as e:
        raise ValueError(f"Cannot decrypt vault {path.name}") from e
    if warn_machine and machine_derived and isinstance(data, dict) and _first_machine_warning(path):
        log.warning(
            "Vault %s opened with a machine-derived key. Anyone with the vault and this host's machine ID can decrypt it. Re-encrypt it with an explicitly configured GOYGRAM_VAULT_KEY.",
            path.name,
        )
    return cast(dict[str, Any] | None, data)


def extract_auth_blob(obj: dict[str, Any]) -> bytes | None:
    auth_key = field(obj, "auth_key", "session_key")
    if isinstance(auth_key, (bytes, bytearray)):
        return bytes(auth_key)
    if isinstance(auth_key, str) and auth_key:
        try:
            return bytes.fromhex(auth_key)
        except ValueError:
            try:
                return base64.b64decode(auth_key.encode(), validate=True)
            except Exception:
                return auth_key.encode()
    return None


def zeroize_and_remove(path: Path) -> None:
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise PermissionError(f"Legacy session cleanup requires a regular file without links: {path.name}")
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not os.path.samestat(before, opened) or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise PermissionError(f"Legacy session file changed during cleanup: {path.name}")
        with os.fdopen(fd, "r+b", closefd=False) as handle:
            remaining = opened.st_size
            zeros = memoryview(bytes(min(remaining, 64 * 1024)))
            while remaining:
                written = handle.write(zeros[: min(remaining, len(zeros))])
                if not written:
                    raise OSError(f"Could not overwrite legacy session file: {path.name}")
                remaining -= written
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        os.close(fd)
    current = path.lstat()
    if not os.path.samestat(opened, current) or not stat.S_ISREG(current.st_mode) or current.st_nlink != 1:
        raise PermissionError(f"Legacy session file changed during cleanup: {path.name}")
    path.unlink()


def wipe_migrated_session(path: Path) -> None:
    first_error: OSError | None = None
    for entry in (path, *(path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        try:
            zeroize_and_remove(entry)
        except FileNotFoundError:
            pass
        except OSError as error:
            if first_error is None:
                first_error = error
    if first_error is not None:
        raise first_error


def read_legacy_session_db(path: Path) -> dict[str, Any] | None:
    conn = sqlite3.connect(str(path))
    try:
        cur = conn.cursor()
        columns = {str(row[1]) for row in cur.execute("PRAGMA table_info(sessions)").fetchall()}
        wanted = [name for name in ("dc_id", "auth_key", "user_id", "api_id", "test_mode") if name in columns]
        if "auth_key" not in wanted:
            return None
        row = cur.execute(f"SELECT {', '.join(wanted)} FROM sessions LIMIT 1").fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    values = dict(zip(wanted, row))
    auth_blob = extract_auth_blob({"auth_key": values.get("auth_key")})
    if auth_blob is None:
        return None
    dc_id = values.get("dc_id")
    return {
        "auth_key": auth_blob.hex(),
        "dc": int(dc_id) if dc_id is not None else None,
        "user_id": values.get("user_id"),
        "api_id": values.get("api_id"),
        "test_mode": values.get("test_mode"),
        "source_session": path.name,
    }
