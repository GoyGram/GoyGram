import hashlib
import importlib.util
import os
from pathlib import Path


def load_ext():
    path = os.environ.get("AES_GCM_EXTENSION")
    if path is None:
        from goygram import ext
        return ext
    spec = importlib.util.spec_from_file_location("ext", Path(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def must_raise(typ, func, *args):
    try:
        func(*args)
    except typ as exc:
        return str(exc)
    raise AssertionError(f"expected {typ.__name__}")


def verify(ext):
    zero = bytes(32)
    nonce, msg = bytes(12), bytes(16)
    vector = bytes.fromhex("cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919")
    with ext.AesGcmContext(zero) as ctx:
        assert ctx.encrypt(nonce, msg, b"") == vector
        assert ctx.decrypt(nonce, vector, b"") == msg
        assert ext.aes_gcm_encrypt(zero, nonce, msg, b"") == vector
        assert ext.aes_gcm_decrypt(zero, nonce, vector, b"") == msg
    assert must_raise(RuntimeError, ctx.decrypt, nonce, vector, b"") == "AES-GCM context is closed"
    assert must_raise(RuntimeError, ctx.encrypt, nonce, msg, b"") == "AES-GCM context is closed"
    assert must_raise(RuntimeError, ctx.__enter__) == "AES-GCM context is closed"
    ctx.close()

    key = hashlib.sha256(b"key").digest()
    other = hashlib.sha256(b"other key").digest()
    assert must_raise(RuntimeError, ext.AesGcmContext, key[:-1]).startswith("AES-GCM key error:")
    with ext.AesGcmContext(key) as a, ext.AesGcmContext(other) as b:
        for i, n in enumerate((0,1,31,32,33,256,4096,65536)):
            nonce = (i+1).to_bytes(12,"big")
            msg = hashlib.shake_256(b"payload").digest(n)
            aad = b"associated data"+bytes([i])
            ct = a.encrypt(nonce,msg,aad)
            assert type(ct) is bytes and len(ct) == n+16
            assert ct == ext.aes_gcm_encrypt(key, nonce, msg, aad)
            assert a.decrypt(nonce,ct,aad) == msg
            assert ext.aes_gcm_decrypt(key, nonce, ct, aad) == msg
            wrong = ct[:-1]+bytes([ct[-1]^1])
            for c,d in ((wrong,aad),(ct,aad+b"!"),(ct[:15],aad)):
                assert must_raise(RuntimeError,a.decrypt,nonce,c,d) == must_raise(RuntimeError,ext.aes_gcm_decrypt,key,nonce,c,d)
            assert must_raise(RuntimeError,b.decrypt,nonce,ct,aad) == "AES-GCM decrypt error: aead::Error"
        assert must_raise(ValueError,a.encrypt,nonce[:-1],msg,aad) == "AES-GCM nonce must be 12 bytes"
    try:
        with ext.AesGcmContext(key) as interrupted:
            raise LookupError("inner")
    except LookupError as error:
        assert str(error) == "inner"
    assert must_raise(RuntimeError, interrupted.encrypt, nonce, msg, aad) == "AES-GCM context is closed"
    print("AES-GCM vectors, owner isolation, close, exceptions, API compatibility, and tamper rejection passed")


if __name__ == "__main__":
    verify(load_ext())
