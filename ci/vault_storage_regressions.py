import base64
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from goygram import ext, security
from goygram.session import Session


def wanted_failure(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("expected the wrong vault key to fail")


def verify():
    env = "GOYGRAM_VAULT_KEY"
    raw_a, raw_b = bytes([1])*32, bytes([2])*32
    a, b = (base64.b64encode(value).decode() for value in (raw_a, raw_b))
    security._pbkdf2_key.cache_clear()
    with TemporaryDirectory() as tmp, patch.dict(os.environ,{env:a}):
        p = Path(tmp) / "a.vault"
        q = Path(tmp) / "b.vault"
        stored = Session(data={"proof":1}, path=p)
        stored.save()
        first = p.read_bytes()
        stored.data["proof"] = 2
        cached_before = security._pbkdf2_key.cache_info()
        stored.save()
        second = p.read_bytes()
        assert security._pbkdf2_key.cache_info().hits > cached_before.hits
        assert first[:20] == second[:20] and first[:4] == b"GGV3"
        assert first[20:32] != second[20:32]
        assert Session.load(p).data == {"proof":2}
        assert Session.from_string(stored.export_string()).data == {"proof":2}
        fake = Path(tmp) / "header-only.vault"
        fake.write_bytes(first[:20]+bytes(65536))
        assert security._reuse_salt(fake) == first[4:20]
        fake.write_bytes(first[:19])
        assert security._reuse_salt(fake) is None
        fake.write_bytes(b"GGV2"+first[4:20])
        assert security._reuse_salt(fake) is None
        assert security._reuse_salt(Path(tmp) / "absent") is None

        salt, nonce, data = bytes([9])*16, bytes([3])*12, b'{"legacy":0}'
        assert security._decrypt_vault_data(b"GGV2"+salt+nonce+ext.aes_gcm_encrypt(raw_a,nonce,data,b""), "legacy") == data
        os.environ[env] = b
        wanted_failure(Session.load,p)
        stored.save(q)
        assert Session.load(q).data == {"proof":2}
        assert q.read_bytes()[4:20] != second[4:20]
        with patch.object(security,"_get_machine_id",return_value="fixture-machine"):
            for version, prefix, material in ((1,b"",b"fixture-machine:legacy"),(2,b"GGV2",b"fixture-machine")):
                salt = bytes([version])*16
                key = hashlib.pbkdf2_hmac("sha256",material,salt,600000,dklen=32)
                blob = prefix+salt+nonce+ext.aes_gcm_encrypt(key,nonce,data,b"")
                assert security._decrypt_vault_data(blob,"legacy") == data
        os.environ[env] = a
        wanted_failure(Session.load,q)
        assert Session.load(p).data == {"proof":2}
    security._pbkdf2_key.cache_clear()
    print("Vault cache reuse, unique nonce, key rotation, path switch, header parsing, and legacy compatibility passed")


def verify_machine_warning():
    env = "GOYGRAM_VAULT_KEY"
    raw = bytes([4])*32
    explicit = base64.b64encode(raw).decode()
    with TemporaryDirectory() as tmp, patch.dict(os.environ), patch.object(security,"_get_machine_id",return_value="fixture-hidden-machine"), patch.object(security.log,"warning") as warning:
        os.environ.pop(env,None)
        p = Path(tmp)/"machine.vault"
        stored = Session(data={"proof":1},path=p)
        stored.save()
        assert warning.call_count == 1
        assert security._read_vault(p,p.name,warn_machine=False) == {"proof":1}
        assert warning.call_count == 1
        warning.reset_mock()
        assert Session.load(p).data == {"proof":1}
        warning.assert_called_once()
        assert Session.load(p).data == {"proof":1}
        warning.assert_called_once()
        text, name = warning.call_args.args
        assert name == p.name and "machine-derived key" in text and "fixture-hidden-machine" not in text

        warning.reset_mock()
        os.environ[env] = explicit
        wanted_failure(Session.load,p)
        q = Path(tmp)/"explicit.vault"
        stored.save(q)
        assert Session.load(q).data == {"proof":1}
        warning.assert_not_called()

        salt, nonce, plaintext = bytes([8])*16, bytes([2])*12, b'{"legacy":true}'
        legacy = Path(tmp)/"legacy.vault"
        prefix = b"GGV2"+salt+nonce
        legacy.write_bytes(prefix + ext.aes_gcm_encrypt(raw,nonce,plaintext,b""))
        assert Session.load(legacy).data == {"legacy":True}
        warning.assert_not_called()

        derived = hashlib.pbkdf2_hmac("sha256",b"fixture-hidden-machine",salt,600000,dklen=32)
        legacy.write_bytes(prefix + ext.aes_gcm_encrypt(derived,nonce,plaintext,b""))
        assert Session.load(legacy).data == {"legacy":True}
        warning.assert_called_once()
    security._pbkdf2_key.cache_clear()
    print("Startup machine fallback warnings, authenticated legacy classification, and no duplicate new-vault warnings passed")


if __name__ == "__main__":
    verify()
    verify_machine_warning()
