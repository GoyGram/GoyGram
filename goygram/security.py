# CopyLeft 2026 github.com/sepiol026-wq | telegram:@goymods. Licensed under AGPLv3.
from __future__ import annotations

import asyncio
import getpass
import base64
import json
import os
import re
import stat
import sys
import time
import sqlite3
import tempfile
from contextlib import suppress
from functools import lru_cache, partial
from pathlib import Path
from threading import Lock
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol, TextIO, TypeVar, cast

import hashlib
import secrets as _secrets

from goygram.dc_fetcher import get_dynamic_dc_config, pick_dc_endpoint, pick_reachable_dc_async
from goygram.errors import GoyGramError
from goygram.logging import get_logger

class _VaultCipher(Protocol):
    def encrypt(self, nonce: bytes, plaintext: bytes, aad: bytes) -> bytes: ...
    def decrypt(self, nonce: bytes, ciphertext: bytes, aad: bytes) -> bytes: ...


class _Extension(Protocol):
    def AesGcmContext(self, key: bytes) -> _VaultCipher: ...
    def aes_gcm_encrypt(self, key: bytes, nonce: bytes, plaintext: bytes, aad: bytes) -> bytes: ...
    def aes_gcm_decrypt(self, key: bytes, nonce: bytes, ciphertext: bytes, aad: bytes) -> bytes: ...
    def serialize_constructor(self, name: str, args: Mapping[str, Any]) -> bytes: ...


try:
    from goygram import ext as _native_extension
except Exception:
    _rx: _Extension | None = None
else:
    _rx = cast(_Extension, _native_extension)

log = get_logger("goygram.security")

__all__ = ["vault_master", "bootstrap_session", "_decrypt_vault_data", "_encrypt_vault_data", "_extract_auth_blob", "_read_vault", "_write_vault"]

VAULT_MAGIC = b"GGV2"
VAULT_MAGIC_V3 = b"GGV3"
T = TypeVar("T")


async def _to_thread(function: Callable[..., T], *args: Any) -> T:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, partial(function, *args))


def _extension() -> _Extension:
    if _rx is None:
        raise RuntimeError("goygram Rust extension is unavailable")
    return _rx


def _session_auth_error(exc: BaseException) -> bool:
    text = str(exc).upper()
    return any(value in text for value in ("AUTH_KEY_UNREGISTERED", "AUTH_KEY_INVALID", "AUTH_KEY_PERM_EMPTY", "AUTH_KEY_DUPLICATED", "SESSION_REVOKED", "SESSION_EXPIRED"))


def _get_machine_id() -> str:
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


_vault_env_key_warned = False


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
        log.warning("GOYGRAM_VAULT_KEY is not a base64-encoded 32-byte key; falling back to the machine-derived vault key.")
    return None


def _vault_master_with_source() -> tuple[bytes, bool]:
    env_key = _vault_env_key()
    if env_key is not None:
        return env_key, False
    return hashlib.sha256(_get_machine_id().encode()).digest(), True


def vault_master() -> bytes:
    return _vault_master_with_source()[0]


@lru_cache(maxsize=64)
def _pbkdf2_key(master: bytes, salt: bytes) -> _VaultCipher:
    key = hashlib.pbkdf2_hmac("sha256", master, salt, 600000, dklen=32)
    return _extension().AesGcmContext(key)


def _derive_vault_key_v3(salt: bytes | None = None) -> tuple[_VaultCipher, bytes, bool]:
    if salt is None:
        salt = _secrets.token_bytes(16)
    master, machine_derived = _vault_master_with_source()
    return _pbkdf2_key(master, salt), salt, machine_derived


def _legacy_vault_keys(session_name: str, salt: bytes, version: int) -> list[bytes | _VaultCipher]:
    keys: list[bytes | _VaultCipher] = []
    env_key = _vault_env_key()
    if env_key is not None:
        keys.append(env_key)
    if version == 2:
        material = _get_machine_id().encode()
    else:
        material = f"{_get_machine_id()}:{session_name}".encode()
    keys.append(_pbkdf2_key(material, salt))
    return keys


def _encrypt_vault_data(data: bytes, session_name: str, salt: bytes | None = None, *, warn_machine: bool = False) -> bytes:
    cipher, salt, machine_derived = _derive_vault_key_v3(salt)
    if warn_machine and machine_derived:
        log.warning("Session string is encrypted with a machine-derived key and is not portable. Anyone with the string and this host's machine ID can decrypt it. Set GOYGRAM_VAULT_KEY to export with an explicit key.")
    nonce = _secrets.token_bytes(12)
    ciphertext = cipher.encrypt(nonce, data, b"")
    return VAULT_MAGIC_V3 + salt + nonce + ciphertext


def _open_vault_data(raw: bytes, session_name: str) -> tuple[bytes, bool]:
    candidates: list[tuple[bytes | _VaultCipher, bool]]
    if raw.startswith(VAULT_MAGIC_V3):
        salt, nonce, ciphertext = raw[4:20], raw[20:32], raw[32:]
        cipher, _, machine_derived = _derive_vault_key_v3(salt)
        candidates = [(cipher, machine_derived)]
    else:
        if raw.startswith(VAULT_MAGIC):
            salt, nonce, ciphertext = raw[4:20], raw[20:32], raw[32:]
            version = 2
        else:
            salt, nonce, ciphertext = raw[:16], raw[16:28], raw[28:]
            version = 1
        candidates = [(key, not isinstance(key, bytes)) for key in _legacy_vault_keys(session_name, salt, version)]
    for key, machine_derived in candidates:
        try:
            if isinstance(key, bytes):
                return _extension().aes_gcm_decrypt(key, nonce, ciphertext, b""), machine_derived
            return key.decrypt(nonce, ciphertext, b""), machine_derived
        except Exception:
            continue
    raise ValueError("vault does not open with any known key derivation")


def _decrypt_vault_data(raw: bytes, session_name: str) -> bytes:
    return _open_vault_data(raw, session_name)[0]


def _reuse_salt(path: Path) -> bytes | None:
    try:
        with path.open("rb", buffering=0) as handle:
            head = handle.read(20)
    except OSError:
        return None
    if len(head) == 20 and head.startswith(VAULT_MAGIC_V3):
        return head[4:20]
    return None


def _write_vault(path: Path, payload: dict[str, Any], session_name: str) -> None:
    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    encrypted = _encrypt_vault_data(raw_json, session_name, _reuse_salt(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() and _vault_env_key() is None:
        log.warning("Vault %s is created with the machine-derived key (machine-id + salt stored in the file): anyone with this file and this host's machine-id can decrypt it. Set GOYGRAM_VAULT_KEY for a key that does not live on the host.", path.name)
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


_warned_vaults: set[Path] = set()
_vault_warning_lock = Lock()


def _first_machine_warning(path: Path) -> bool:
    key = path.resolve()
    with _vault_warning_lock:
        if key in _warned_vaults:
            return False
        _warned_vaults.add(key)
        return True


def _read_vault(path: Path, session_name: str, *, warn_machine: bool = True) -> dict[str, Any] | None:
    raw = path.read_bytes()
    if not raw:
        return None
    if raw[0] == 0x7B:
        raise ValueError(f"Plaintext vault {path.name} is not accepted")
    try:
        plain, machine_derived = _open_vault_data(raw, session_name)
        data = json.loads(plain.decode())
    except Exception as e:
        raise ValueError(f"Cannot decrypt vault {path.name}") from e
    if warn_machine and machine_derived and isinstance(data, dict) and _first_machine_warning(path):
        log.warning("Vault %s opened with a machine-derived key. Anyone with the vault and this host's machine ID can decrypt it. Re-encrypt it with an explicitly configured GOYGRAM_VAULT_KEY.", path.name)
    return cast(dict[str, Any] | None, data)


def _zeroize_and_remove(path: Path) -> None:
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
                written = handle.write(zeros[:min(remaining, len(zeros))])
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


def _wipe_migrated_session(path: Path) -> None:
    first_error: OSError | None = None
    for entry in (path, *(path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        try:
            _zeroize_and_remove(entry)
        except FileNotFoundError:
            pass
        except OSError as error:
            if first_error is None:
                first_error = error
    if first_error is not None:
        raise first_error


class _TerminalConsole(Protocol):
    def input(self, prompt: str) -> str: ...
    def print(self, *objects: object) -> None: ...


class _LoginQR(Protocol):
    def add_data(self, data: str) -> None: ...
    def print_ascii(self, *, out: TextIO) -> None: ...


def _console() -> _TerminalConsole:
    return cast(_TerminalConsole, __import__("rich.console", fromlist=["Console"]).Console())


def _is_interactive() -> bool:
    if not (sys.stdout.isatty() and sys.stdin.isatty()):
        return False
    try:
        __import__("termios")
        __import__("tty")
        __import__("rich.console")
        return True
    except ImportError:
        return False

def _rich_menu_sync(title: str, options: list[str]) -> int:
    sys.stdout.write(f"\n\033[1m\033[36m? {title}\033[0m\n")
    sys.stdout.flush()

    selected = 0
    import termios, tty
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(sys.stdin.fileno())
        while True:
            sys.stdout.write("\r\033[2K")
            for i, opt in enumerate(options):
                if i == selected:
                    sys.stdout.write(f"\033[32m\033[1m> {opt}\033[0m  ")
                else:
                    sys.stdout.write(f"  {opt}  ")
            sys.stdout.flush()

            ch = sys.stdin.read(1)
            if ch == '\r' or ch == '\n':
                sys.stdout.write("\n\r")
                break
            elif ch == '\x03':
                sys.stdout.write("\n\r")
                raise KeyboardInterrupt
            elif ch == '\x1b':
                next_ch = sys.stdin.read(2)
                if next_ch == '[C' or next_ch == '[B':
                    selected = (selected + 1) % len(options)
                elif next_ch == '[D' or next_ch == '[A':
                    selected = (selected - 1) % len(options)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return selected

def _rich_password_input_sync(prompt_text: str) -> str:
    sys.stdout.write(f"\r\033[1m\033[36m? \033[0m{prompt_text}")
    sys.stdout.flush()
    
    pwd: list[str] = []
    import termios, tty
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(sys.stdin.fileno())
        while True:
            ch = sys.stdin.read(1)
            if ch == '\r' or ch == '\n':
                sys.stdout.write("\n\r")
                break
            elif ch == '\x03':
                sys.stdout.write("\n\r")
                raise KeyboardInterrupt
            elif ch in ('\x08', '\x7f'):
                if pwd:
                    pwd.pop()
                    sys.stdout.write(f"\r\033[K\033[1m\033[36m? \033[0m{prompt_text}")
                    sys.stdout.write("*" * len(pwd))
                    sys.stdout.flush()
            elif ch.isprintable():
                pwd.append(ch)
                sys.stdout.write(ch)
                sys.stdout.flush()
                time.sleep(0.1)
                sys.stdout.write("\b*")
                sys.stdout.flush()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return "".join(pwd)

async def _ask_non_empty(prompt: str, is_password: bool = False) -> str:
    while True:
        try:
            if _is_interactive():
                if is_password:
                    val = await _to_thread(_rich_password_input_sync, prompt)
                else:
                    val = await _to_thread(_console().input, f"[bold cyan]? [/bold cyan]{prompt}")
            else:
                if is_password:
                    val = await _to_thread(getpass.getpass, prompt)
                else:
                    val = await _to_thread(input, prompt)
        except EOFError:
            raise RuntimeError("Interactive input is not available (stdin closed/EOF). Cannot proceed with login.")
        val = val.strip()
        if val:
            return val
        if _is_interactive():
            _console().print("[bold red]Input cannot be empty[/bold red]")
        else:
            print("Input cannot be empty")


def _normalize_phone(raw: str) -> str:
    val = raw.strip()
    compact = re.sub(r"[^\d+]", "", val)
    if compact.count("+") > 1:
        raise ValueError("phone must contain only one '+' prefix")
    if "+" in compact and not compact.startswith("+"):
        raise ValueError("phone '+' is only allowed at the beginning")
    digits = "".join(ch for ch in compact if ch.isdigit())
    if not digits:
        raise ValueError("phone number must contain digits")
    if compact.startswith("+"):
        if len(digits) < 8 or len(digits) > 15:
            raise ValueError("international phone length must be 8-15 digits")
        return f"+{digits}"
    if len(digits) == 11 and digits.startswith("8"):
        return f"+7{digits[1:]}"
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    if len(digits) < 8 or len(digits) > 15:
        raise ValueError("phone length must be 8-15 digits")
    return f"+{digits}"


def _field(obj: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in obj and obj[key] is not None:
            return obj[key]
    return None


def _current_dc_id(app: Any) -> int | None:
    mt = getattr(app, "mt", None)
    if mt is None:
        return None
    try:
        dc_map = get_dynamic_dc_config()
        for dc_id, endpoints in dc_map.items():
            if dc_id == 0:
                continue
            if any(endpoint.host == mt.host and endpoint.port == mt.port for endpoint in endpoints):
                return int(dc_id)
    except Exception:
        pass
    preferred = getattr(mt, "_preferred_dc", None)
    return int(preferred) if preferred in {1, 2, 3, 4, 5} else None


def _extract_error(obj: dict[str, Any]) -> str | None:
    val = _field(obj, "error", "error_message", "error_code", "status", "state", "kind")
    if val is None:
        return None
    text = str(val).upper()
    if any(x in text for x in ("INVALID", "ERROR", "NEEDED", "FAIL")):
        return text
    return None


def _extract_phone_code_hash(obj: dict[str, Any]) -> str | None:
    return _field(obj, "phone_code_hash", "code_hash")


def _extract_user(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, (list, tuple)):
        for item in cast(Sequence[object], obj):
            user = _extract_user(item)
            if user is not None:
                return user
        return None
    if not isinstance(obj, dict):
        return None
    obj = cast(dict[str, Any], obj)
    for key in ("result", "users"):
        nested = obj.get(key)
        if isinstance(nested, (dict, list, tuple)):
            user = _extract_user(nested)
            if user is not None:
                return user
    user: dict[str, Any] | None = _field(obj, "user", "me")
    if isinstance(user, dict):
        uid = user.get("id") or user.get("user_id", 0)
        if uid and uid != 0:
            return user
        if user.get("first_name") and user.get("first_name") not in ("Parse Error", "Unknown"):
            return user
    if str(_field(obj, "kind", "type", "_", "constructor") or "").lower() == "user":
        return obj
    return None


def _extract_auth_blob(obj: dict[str, Any]) -> bytes | None:
    auth_key = _field(obj, "auth_key", "session_key")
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


def _read_legacy_session_db(path: Path) -> dict[str, Any] | None:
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
    auth_blob = _extract_auth_blob({"auth_key": values.get("auth_key")})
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




def _extract_migrate_dc(err_text: str) -> int | None:
    m = re.search(r"(?:PHONE|NETWORK|USER)_MIGRATE_(\d+)", err_text.upper())
    if not m:
        return None
    return int(m.group(1))


async def _mt_req_with_migrate(app: Any, act: str, **kw: Any) -> dict[str, Any]:
    while True:
        try:
            res: dict[str, Any] | list[Any] | None = await app.mt_req(act, **kw)
        except GoyGramError as exc:
            dc_id = _extract_migrate_dc(str(exc))
            if dc_id is None:
                raise
            log.info("MT request %s triggered migration to dc%s", act, dc_id)
        else:
            if isinstance(res, list):
                return {"result": res}
            if not isinstance(res, dict):
                return {"error": "UNEXPECTED_RESPONSE", "raw": res}
            err = (_extract_error(res) or "")
            dc_id = _extract_migrate_dc(err)
            if dc_id is None:
                return res
        dc_map = get_dynamic_dc_config()
        try:
            endpoint = await pick_reachable_dc_async(dc_map, preferred_dc=dc_id)
        except Exception:
            endpoint = pick_dc_endpoint(dc_map, preferred_dc=dc_id)
        await app.mt.close()
        app.mt.stop_ev.clear()
        app.mt.host = endpoint.host
        app.mt.port = endpoint.port
        app.mt._preferred_dc = dc_id
        app.mt.auth_key = None
        app.mt.seq = 0
        app.mt._init_done = False
        import secrets as _sec
        app.mt.session_id = _sec.token_bytes(8)
        await app.mt.boot()
        await app.mt.ensure_auth_key()
        ensure_reader = getattr(app.mt, "ensure_reader", None)
        if ensure_reader is not None:
            await ensure_reader()
        log.warning("Migrated MT auth request to dc%s %s:%s", dc_id, endpoint.host, endpoint.port)

async def _store_session_payload(app: Any, vault: Path | None, payload: dict[str, Any], name: str) -> str:
    if vault is not None:
        await asyncio.to_thread(_write_vault, vault, payload, name)
    session = getattr(app, "session", None)
    if session is not None:
        session.data = payload
    return f"saved to {vault.name}" if vault is not None else "kept in memory"


async def _mt_qr_auth_flow(app: Any, vault: Path | None, session_name: str, api_id: int, api_hash: str) -> dict[str, str] | None:
    if _is_interactive():
        _console().print("[bold green]Starting QR code login flow...[/bold green]")
    else:
        print("Starting QR code login flow...")
    qr_lines_printed = 0
    while True:
        try:
            res = await _mt_req_with_migrate(app, "auth_export_login_token", api_id=api_id, api_hash=api_hash, except_ids=[])
        except Exception as e:
            if _is_interactive():
                _console().print(f"[bold red]Failed to export login token: {e}[/bold red]")
            else:
                print(f"Failed to export login token: {e}")
            return None
            
        if not res.get("ok"):
            if _is_interactive():
                _console().print(f"[bold red]Error: {res}[/bold red]")
            else:
                print(f"Error: {res}")
            return None
            
        res_type = res.get("type")
        if res_type == "loginToken":
            token = res["token"]
            b64_token = base64.urlsafe_b64encode(token).decode().rstrip("=")
            url = f"tg://login?token={b64_token}"
            
            try:
                import io
                qr = cast(_LoginQR, __import__("qrcode").QRCode())
                qr.add_data(url)
                
                f = io.StringIO()
                qr.print_ascii(out=f)
                qr_output = f.getvalue()
                qr_height = qr_output.count('\n')
                
                if _is_interactive() and qr_lines_printed > 0:
                    sys.stdout.write(f"\033[{qr_lines_printed}A\033[J")
                    sys.stdout.flush()
                
                sys.stdout.write(qr_output)
                sys.stdout.flush()
                qr_lines_printed = qr_height
            except Exception as exc:
                if isinstance(exc, ImportError):
                    print("Install goygram[login] to display a QR code in the terminal.")
                if _is_interactive():
                    _console().print(f"[bold yellow]Open this link in Telegram to log in: {url}[/bold yellow]")
                else:
                    print(f"Open this link in Telegram to log in: {url}")
                
            if _is_interactive():
                sys.stdout.write("\033[36mWaiting for scan... (or expiration)\033[0m\r")
                sys.stdout.flush()
            else:
                print("Waiting for scan... (or expiration)")
            import time
            expires = res.get("expires", int(time.time()) + 30)
            
            app.mt.qr_update_ev.clear()
            
            while time.time() < expires:
                try:
                    await asyncio.wait_for(app.mt.qr_update_ev.wait(), timeout=expires - time.time())
                except asyncio.TimeoutError:
                    break
                
                app.mt.qr_update_ev.clear()
                try:
                    poll_res = await _mt_req_with_migrate(app, "auth_export_login_token", api_id=api_id, api_hash=api_hash, except_ids=[])
                except GoyGramError as e:
                    poll_err = str(e)
                    if "SESSION_PASSWORD_NEEDED" in poll_err:
                        if _is_interactive() and qr_lines_printed > 0:
                            sys.stdout.write("\n")
                        while True:
                            pwd = await _ask_non_empty("2FA password: ", is_password=True)
                            try:
                                check = await _mt_req_with_migrate(app, "auth_check_password", password=pwd, api_id=api_id, api_hash=api_hash)
                            except GoyGramError as e2:
                                if _is_interactive():
                                    _console().print(f"[bold red]2FA error: {e2}[/bold red]")
                                else:
                                    print(f"2FA error: {e2}")
                                continue
                            except Exception as e2:
                                if _is_interactive():
                                    _console().print(f"[bold red]auth.checkPassword failed: {e2}[/bold red]")
                                else:
                                    print(f"auth.checkPassword failed: {e2}")
                                continue
                            check_err = _extract_error(check) or ""
                            if check_err:
                                if _is_interactive():
                                    _console().print(f"[bold red]2FA error: {check_err}[/bold red]")
                                else:
                                    print(f"2FA error: {check_err}")
                                continue
                            poll_res = check
                            poll_res["type"] = "loginTokenSuccess"
                            break
                    else:
                        if _is_interactive():
                            _console().print(f"[bold red]QR poll error: {poll_err}[/bold red]")
                        continue
                
                if poll_res.get("type") == "loginTokenSuccess":
                    final = poll_res
                    user = _extract_user(final)
                    auth_blob = _extract_auth_blob(final)
                    if auth_blob is None and getattr(app, "mt", None) is not None:
                        auth_blob = getattr(app.mt, "auth_key", None)
                    if user and auth_blob:
                        if _is_interactive() and qr_lines_printed > 0:
                            sys.stdout.write("\n")
                        payload = {
                            "phone": user.get("phone", ""),
                            "user": user,
                            "auth_key": auth_blob.hex(),
                            "server_salt": app.mt.server_salt.hex(),
                            "dc": _field(final, "dc_id", "dc") or _current_dc_id(app),
                            "api_id": api_id,
                            "api_hash": api_hash,
                        }
                        destination = await _store_session_payload(app, vault, payload, session_name)
                        uid = user.get("id", 0)
                        if uid and uid != 0:
                            app.self_id = uid
                            app.mt.self_id = uid
                        if _is_interactive():
                            _console().print(f"[bold green]Success! Session {destination}[/bold green]")
                        else:
                            print(f"Success! Session {destination}")
                        return {"source": "qr"}
                    else:
                        if _is_interactive() and qr_lines_printed > 0:
                            sys.stdout.write("\n")
                        if _is_interactive():
                            _console().print(f"[bold red]Failed to extract session details from final: {final}[/bold red]")
                        else:
                            print(f"Failed to extract session details from final: {final}")
                        return None
                elif poll_res.get("type") == "loginTokenMigrateTo":
                    dc_id = poll_res["dc_id"]
                    token_m = poll_res["token"]
                    dc_map = get_dynamic_dc_config()
                    endpoint = await pick_reachable_dc_async(dc_map, preferred_dc=dc_id)
                    await app.mt.close()
                    app.mt.stop_ev.clear()
                    app.mt.host = endpoint.host
                    app.mt.port = endpoint.port
                    app.mt._preferred_dc = dc_id
                    app.mt.auth_key = None
                    app.mt.seq = 0
                    app.mt._init_done = False
                    import secrets as _sec
                    app.mt.session_id = _sec.token_bytes(8)
                    await app.mt.boot()
                    await app.mt.ensure_auth_key()
                    
                    mig_res: dict[str, Any] = {}
                    try:
                        mig_res = await _mt_req_with_migrate(app, "auth_import_login_token", token=token_m, api_id=api_id)
                    except GoyGramError as e:
                        mig_err = str(e)
                    else:
                        mig_err = _extract_error(mig_res) or ""
                    if "SESSION_PASSWORD_NEEDED" in mig_err:
                        if _is_interactive() and qr_lines_printed > 0:
                            sys.stdout.write("\n")
                        while True:
                            pwd = await _ask_non_empty("2FA password: ", is_password=True)
                            try:
                                check = await _mt_req_with_migrate(app, "auth_check_password", password=pwd, api_id=api_id, api_hash=api_hash)
                            except Exception as e:
                                if _is_interactive():
                                    _console().print(f"[bold red]auth.checkPassword failed: {e}[/bold red]")
                                else:
                                    print(f"auth.checkPassword failed: {e}")
                                continue
                            check_err = _extract_error(check) or ""
                            if check_err:
                                if _is_interactive():
                                    _console().print(f"[bold red]2FA error: {check_err}[/bold red]")
                                else:
                                    print(f"2FA error: {check_err}")
                                continue
                            mig_res = check
                            mig_res["type"] = "loginTokenSuccess"
                            break

                    final = mig_res
                    user = _extract_user(final)
                    if user is None:
                        continue
                    auth_blob = _extract_auth_blob(final)
                    if auth_blob is None and getattr(app, "mt", None) is not None:
                        auth_blob = getattr(app.mt, "auth_key", None)
                    if auth_blob is None:
                        continue
                    if _is_interactive() and qr_lines_printed > 0:
                        sys.stdout.write("\n")
                    payload = {
                        "phone": user.get("phone", ""),
                        "user": user,
                        "auth_key": auth_blob.hex(),
                        "server_salt": app.mt.server_salt.hex(),
                        "dc": dc_id,
                        "api_id": api_id,
                        "api_hash": api_hash,
                    }
                    destination = await _store_session_payload(app, vault, payload, session_name)
                    uid = user.get("id", 0)
                    if uid and uid != 0:
                        app.self_id = uid
                        app.mt.self_id = uid
                    if _is_interactive():
                        _console().print(f"[bold green]Success! Session {destination}[/bold green]")
                    else:
                        print(f"Success! Session {destination}")
                    return {"source": "qr"}
            
            if _is_interactive():

                pass
            else:
                print("Token expired. Regenerating...")
            continue
        elif res_type == "loginTokenSuccess":
            pass
        
        break


async def _mt_auth_flow(app: Any, vault: Path | None, session_name: str, api_id: int | str | None = None, api_hash: str | None = None) -> dict[str, str] | None:
    if _is_interactive():
        _console().print(f"\n[bold magenta]GoyGram Interactive Login[/bold magenta]")
    else:
        print("GoyGram interactive login")
    
    if api_id is None:
        api_id = await _ask_non_empty("Telegram API ID: ")
    if api_hash is None:
        api_hash = await _ask_non_empty("Telegram API Hash: ")
    api_id = int(str(api_id).strip())
    api_hash = str(api_hash).strip()
    
    use_qr = False
    if _is_interactive():
        selected = await _to_thread(_rich_menu_sync, "Choose login method:", ["QR Code Login", "Phone Number Login"])
        use_qr = (selected == 0)
    else:
        ans = (await _to_thread(input, "Use QR code login? [Y/n]: ")).strip().lower()
        use_qr = ans in ("", "y", "yes")

    if use_qr:
        res = await _mt_qr_auth_flow(app, vault, session_name, api_id, api_hash)
        if res:
            return res
    phone_retries = 0
    max_phone_retries = 5
    while phone_retries < max_phone_retries:
        raw_phone = await _ask_non_empty("Phone number (e.g. +1234567890): ")
        try:
            phone = _normalize_phone(raw_phone)
        except ValueError as e:
            if _is_interactive():
                _console().print(f"[bold red]Invalid phone format: {e}[/bold red]")
            else:
                print(f"Invalid phone format: {e}")
            continue
        
        if _is_interactive():
            _console().print(f"[cyan]Requesting Telegram code for {phone}...[/cyan]")
        else:
            print(f"Requesting Telegram code for {phone}...")
            
        try:
            settings = _extension().serialize_constructor("codeSettings", {"flags": 0})
            sent = await _mt_req_with_migrate(app, "auth_send_code", phone_number=phone, api_id=api_id, api_hash=api_hash, settings=settings)
        except Exception as e:
            if _is_interactive():
                _console().print(f"[bold red]Failed to send code: {e}[/bold red]")
            else:
                print(f"Failed to send code: {e}")
            continue
            
            
        err = _extract_error(sent)
        if err and "SESSION_PASSWORD_NEEDED" not in err:
            if _is_interactive():
                _console().print(f"[bold red]auth.sendCode error: {err}[/bold red]")
            else:
                print(f"auth.sendCode error: {err}")
            phone_retries += 1
            continue
            
        phone_code_hash = _extract_phone_code_hash(sent)
        if not phone_code_hash:
            if _is_interactive():
                _console().print("[bold red]auth.sendCode did not return phone_code_hash[/bold red]")
            else:
                print("auth.sendCode did not return phone_code_hash")
            continue
            
        if _is_interactive():
            _console().print("[cyan]Code sent. Enter the code from Telegram/SMS.[/cyan]")
        else:
            print("Code sent. Enter the code from Telegram/SMS.")

        while True:
            code = await _ask_non_empty("Code: ")
            final: dict[str, Any] = {}
            try:
                sign = await _mt_req_with_migrate(
                    app,
                    "auth_sign_in",
                    phone_number=phone,
                    phone_code=code,
                    phone_code_hash=phone_code_hash,
                    api_id=api_id,
                    api_hash=api_hash,
                )
            except GoyGramError as e:
                sign_err = str(e)
            except Exception as e:
                sign_err = str(e)
            else:
                sign_err = _extract_error(sign) or ""
                if not sign_err:
                    final = sign
            if "PHONE_CODE_INVALID" in sign_err or "CODE_INVALID" in sign_err:
                if _is_interactive():
                    _console().print("[bold red]Invalid code, try again.[/bold red]")
                else:
                    print("Invalid code, try again.")
                continue
            if sign_err and "SESSION_PASSWORD_NEEDED" not in sign_err:
                if _is_interactive():
                    _console().print(f"[bold red]auth.signIn failed: {sign_err}[/bold red]")
                else:
                    print(f"auth.signIn failed: {sign_err}")
                continue
            if "SESSION_PASSWORD_NEEDED" in sign_err:
                while True:
                    pwd = await _ask_non_empty("2FA password: ", is_password=True)
                    try:
                        check = await _mt_req_with_migrate(app, "auth_check_password", password=pwd, api_id=api_id, api_hash=api_hash)
                    except Exception as e:
                        if _is_interactive():
                            _console().print(f"[bold red]auth.checkPassword failed: {e}[/bold red]")
                        else:
                            print(f"auth.checkPassword failed: {e}")
                        continue
                    check_err = _extract_error(check) or ""
                    if check_err:
                        if _is_interactive():
                            _console().print(f"[bold red]2FA error: {check_err}[/bold red]")
                        else:
                            print(f"2FA error: {check_err}")
                        continue
                    final = check
                    break

            user = _extract_user(final)
            auth_blob = _extract_auth_blob(final)
            if auth_blob is None and getattr(app, "mt", None) is not None:
                auth_blob = getattr(app.mt, "auth_key", None)
            if user is None or auth_blob is None:
                if _is_interactive():
                    _console().print("[bold red]Authorization did not return finalized user/session data[/bold red]")
                else:
                    print("Authorization did not return finalized user/session data")
                continue

            payload = {
                "phone": phone,
                "user": user,
                "auth_key": auth_blob.hex(),
                "server_salt": app.mt.server_salt.hex(),
                "dc": _field(final, "dc_id", "dc") or _current_dc_id(app),
                "api_id": api_id,
                "api_hash": api_hash,
            }
            destination = await _store_session_payload(app, vault, payload, session_name)
            uid = user.get("id", 0)
            if uid and uid != 0:
                app.self_id = uid
                app.mt.self_id = uid
            if _is_interactive():
                _console().print(f"[bold green]Success! Session {destination}[/bold green]")
            else:
                print(f"Success! Session {destination}")
            log.info("Interactive login completed and session %s.", destination)
            return {"source": "interactive"}


async def _mt_bot_auth_flow(app: Any, vault: Path | None, session_name: str, api_id: int, api_hash: str, bot_token: str) -> dict[str, str] | None:
    if _is_interactive():
        _console().print("[bold magenta]GoyGram Bot Authorization (MTProto)[/bold magenta]")
    else:
        print("GoyGram bot authorization via MTProto (auth.importBotAuthorization)")
    try:
        res = await _mt_req_with_migrate(
            app,
            "auth.importBotAuthorization",
            flags=0,
            api_id=api_id,
            api_hash=api_hash,
            bot_auth_token=bot_token,
        )
    except Exception as exc:
        if _is_interactive():
            _console().print(f"[bold red]auth.importBotAuthorization failed: {exc}[/bold red]")
        else:
            print(f"auth.importBotAuthorization failed: {exc}")
        return None
    err = _extract_error(res) or ""
    if err:
        if _is_interactive():
            _console().print(f"[bold red]auth.importBotAuthorization error: {err}[/bold red]")
        else:
            print(f"auth.importBotAuthorization error: {err}")
        return None
    user = _extract_user(res)
    auth_blob = _extract_auth_blob(res)
    if auth_blob is None and getattr(app, "mt", None) is not None:
        auth_blob = getattr(app.mt, "auth_key", None)
    if user is None or auth_blob is None:
        if _is_interactive():
            _console().print("[bold red]Bot authorization did not return user/session data[/bold red]")
        else:
            print("Bot authorization did not return user/session data")
        return None
    uid = user.get("id", 0)
    payload = {
        "user": user,
        "self_id": uid,
        "auth_key": auth_blob.hex(),
        "server_salt": app.mt.server_salt.hex(),
        "dc": _current_dc_id(app),
        "api_id": api_id,
        "api_hash": api_hash,
        "bot_token": bot_token,
        "is_bot": True,
    }
    destination = await _store_session_payload(app, vault, payload, session_name)
    target_session = getattr(app, "session", None)
    if getattr(app, "mt", None) is not None:
        if target_session is not None:
            app.mt.session = target_session
        app.mt.api_id = api_id
        app.mt.api_hash = api_hash
        app.mt.bot_token = bot_token
    if uid and uid != 0:
        app.self_id = uid
        app.mt.self_id = uid
    if _is_interactive():
        _console().print(f"[bold green]Bot session {destination}[/bold green]")
    else:
        print(f"Bot session {destination}")
    log.info("Bot MTProto authorization completed and session %s.", destination)
    return {"source": "bot_mtproto"}


async def bootstrap_session(app: Any | None = None, api_id: int | str | None = None, api_hash: str | None = None, session_name: str = "default", bot_token: str | None = None, session: Any | None = None) -> dict[str, str] | None:
    if session is None:
        from goygram.session import Session
        session = Session(name=session_name)
    name = session.name
    vault = session.path if getattr(session, "persist", True) else None
    cached = vault is not None and vault.exists() and vault.stat().st_size > 0
    raw_supplied: object = session.data
    supplied = cast(dict[str, Any], raw_supplied) if isinstance(raw_supplied, dict) else None
    if supplied is not None and _extract_auth_blob(supplied) is None:
        supplied = None
    if cached or supplied is not None:
        source = "vault" if cached else "session"
        if app is None or getattr(app, "mt", None) is None:
            return {"source": source}
        try:
            data = await asyncio.to_thread(_read_vault, vault, Path(name).name) if cached and vault is not None else supplied
            if not isinstance(data, dict):
                raise ValueError("session payload is not a dict")
            auth_key = _extract_auth_blob(data)
            if auth_key:
                app.mt.auth_key = auth_key
            server_salt = data.get("server_salt")
            if server_salt:
                app.mt.server_salt = _extract_auth_blob({"auth_key": server_salt}) or app.mt.server_salt
            dc = data.get("dc")
            if dc is not None:
                if isinstance(dc, str) and "." in str(dc):
                    app.mt.host = str(dc)
                else:
                    dc_map = get_dynamic_dc_config()
                    preferred = int(dc)
                    try:
                        endpoint = await pick_reachable_dc_async(dc_map, preferred_dc=preferred)
                    except Exception:
                        endpoint = pick_dc_endpoint(dc_map, preferred_dc=preferred)
                    if app.mt.auth_key is not None and endpoint.dc_id != preferred and data.get("auth_key"):
                        app.mt.auth_key = None
                    app.mt._preferred_dc = endpoint.dc_id
                    app.mt.host = endpoint.host
                    app.mt.port = endpoint.port
                    if endpoint.dc_id != preferred:
                        log.info("DC %s unreachable, re-homing session to reachable dc%s %s:%s", preferred, endpoint.dc_id, endpoint.host, endpoint.port)
            await app.mt.ensure_auth_key()
            user_data: dict[str, int] | None = data.get("user")
            uid = user_data.get("id", 0) if isinstance(user_data, dict) else 0
            if uid and uid != 0:
                app.self_id = uid
                app.mt.self_id = uid
                log.info("Self ID resolved: %s", uid)
            app.mt.restore_entity_cache(data.get("entities") or {})
            dc_keys: dict[str, dict[str, str] | None] | None = data.get("dc_auth_keys")
            if isinstance(dc_keys, dict):
                for dc_id, entry in dc_keys.items():
                    try:
                        key = bytes.fromhex(entry["key"]) if isinstance(entry, dict) else None
                        salt = bytes.fromhex(entry.get("salt", "")) if isinstance(entry, dict) and entry.get("salt") else None
                        if key:
                            app.mt.dc_auth_keys[int(dc_id)] = {"key": key, "salt": salt or b"\x00" * 8}
                    except Exception:
                        continue
            if bot_token is not None:
                bot_api_id = api_id if api_id is not None else data.get("api_id")
                bot_api_hash = api_hash if api_hash is not None else data.get("api_hash")
                if bot_api_id is None or not bot_api_hash:
                    raise RuntimeError("bot_token over MTProto requires api_id and api_hash")
                reauthorize = False
                try:
                    current = await _mt_req_with_migrate(app, "users.getUsers", id=[{"_": "inputUserSelf"}])
                except Exception as exc:
                    if not _session_auth_error(exc):
                        raise
                    reauthorize = True
                    user = None
                else:
                    user = _extract_user(current)
                    token_id = str(bot_token).split(":", 1)[0]
                    expected_id = int(token_id) if token_id.isdigit() else 0
                    current_id = int(user.get("id", 0)) if user is not None else 0
                    probe_error = _extract_error(current) or ""
                    if probe_error and not _session_auth_error(Exception(probe_error)):
                        log.warning("Bot session probe answered %s; keeping the stored session", probe_error)
                        reauthorize = False
                    else:
                        reauthorize = not current_id or bool(expected_id and current_id != expected_id)
                    if reauthorize:
                        app.mt.auth_key = None
                        await app.mt.ensure_auth_key()
                if reauthorize:
                    result = await _mt_bot_auth_flow(app, vault, session_name=name, api_id=int(str(bot_api_id).strip()), api_hash=str(bot_api_hash).strip(), bot_token=str(bot_token).strip())
                    if not result:
                        raise RuntimeError("bot authorization did not complete")
                    if vault is not None:
                        fresh = await asyncio.to_thread(_read_vault, vault, Path(name).name, warn_machine=False)
                        if isinstance(fresh, dict):
                            session.data = fresh
                    elif app.session is not session:
                        session.data = app.session.data
                    return result
                if user is not None:
                    data["user"] = user
                    data["self_id"] = user.get("id", 0)
                auth_key = app.mt.auth_key
                if auth_key is None:
                    raise RuntimeError("bot authorization has no auth key")
                data.update({
                    "auth_key": auth_key.hex(),
                    "server_salt": app.mt.server_salt.hex(),
                    "dc": _current_dc_id(app),
                    "api_id": int(str(bot_api_id).strip()),
                    "api_hash": str(bot_api_hash).strip(),
                    "bot_token": str(bot_token).strip(),
                    "is_bot": True,
                })
            if vault is not None and (not cached or bot_token is not None):
                await asyncio.to_thread(_write_vault, vault, data, name)
            session.data = data
            if getattr(app, "mt", None) is not None:
                app.mt.session = session
                if not getattr(app.mt, "api_id", None) and data.get("api_id"):
                    app.mt.api_id = int(data["api_id"])
                if not getattr(app.mt, "api_hash", None) and data.get("api_hash"):
                    app.mt.api_hash = str(data["api_hash"])
                if not getattr(app.mt, "bot_token", None) and data.get("bot_token"):
                    app.mt.bot_token = str(data["bot_token"])
            log.info("Session restored into MT runtime from %s.", source)
            return {"source": source}
        except Exception as e:
            if app is not None and getattr(app, "mt", None) is not None:
                app.mt.auth_key = None
            if not cached or vault is None:
                raise
            log.warning("Vault %s restore failed (%r), fallback to interactive auth.", vault.name, e)
    sess = Path(f"{name}.session")
    if vault is not None and sess.exists():
        log.info("Third-party session detected: %s", sess.name)
        try:
            payload = await asyncio.to_thread(_read_legacy_session_db, sess)
            if payload is None:
                raise ValueError("no usable auth_key in the sessions table")

            await asyncio.to_thread(_write_vault, vault, payload, name)
            session.data = payload
            try:
                await asyncio.to_thread(_wipe_migrated_session, sess)
            except OSError as exc:
                log.warning("Vault %s was written, but legacy cleanup was incomplete (%s).", vault.name, type(exc).__name__)
            else:
                log.info("Session migrated into %s; legacy files overwritten and removed.", vault.name)
            return {"source": "session_migrated"}
        except Exception as e:
            log.warning("Session migration failed for %s (%r).", sess.name, e)
    if app is None:
        raise RuntimeError("MT app context is required for interactive authorization")
    if bot_token is not None:
        if api_id is None or api_hash is None:
            raise RuntimeError("bot_token over MTProto requires api_id and api_hash")
        result = await _mt_bot_auth_flow(app, vault, session_name=name, api_id=int(str(api_id).strip()), api_hash=str(api_hash).strip(), bot_token=str(bot_token).strip())
    else:
        result = await _mt_auth_flow(app, vault, session_name=name, api_id=api_id, api_hash=api_hash)
    if vault is not None and vault.exists() and vault.stat().st_size > 0:
        try:
            session.data = await asyncio.to_thread(_read_vault, vault, Path(name).name, warn_machine=False) or session.data
        except Exception:
            pass
    if getattr(app, "mt", None) is not None:
        app.mt.session = session
        raw_data: object = session.data
        stored_data: Mapping[str, object] = cast(Mapping[str, object], raw_data) if isinstance(raw_data, dict) else {}
        if api_id is not None:
            app.mt.api_id = int(str(api_id).strip())
        elif stored_data.get("api_id"):
            app.mt.api_id = int(str(stored_data["api_id"]).strip())
        if api_hash is not None:
            app.mt.api_hash = str(api_hash).strip()
        elif stored_data.get("api_hash"):
            app.mt.api_hash = str(stored_data["api_hash"]).strip()
        if bot_token is not None:
            app.mt.bot_token = str(bot_token).strip()
        elif stored_data.get("bot_token"):
            app.mt.bot_token = str(stored_data["bot_token"]).strip()
    return result
