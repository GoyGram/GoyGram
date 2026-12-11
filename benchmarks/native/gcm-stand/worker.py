import hashlib
import importlib.util
import json
import sys
import time
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

def module(path):
    spec=importlib.util.spec_from_file_location("ext",path)
    ext=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ext)
    return ext

native=module(sys.argv[1])

def run(req):
    key=bytes.fromhex(req["key"])
    aad=b"fixture:AES-256-GCM"
    size,n,op,mode,impl=(req[k] for k in ("size","iterations","op","mode","impl"))
    encrypt=op=="encrypt"
    src=b"B"*size if encrypt else bytes.fromhex(req["ciphertext"])
    selector=[i.to_bytes(12,"big") for i in range(1,n+1)] if encrypt else [bytes(12)]*n
    owner=None
    if impl=="goy" and mode=="fresh":
        fn=getattr(native,"aes_gcm_"+op)
    elif impl=="goy":
        owner=native.AesGcmContext(key)
        fn=getattr(owner,op)
    elif mode=="reused":
        fn=getattr(AESGCM(key),op)
    t=time.perf_counter_ns()
    if impl=="goy" and mode=="fresh":
        for nonce in selector:
            out=fn(key,nonce,src,aad)
    elif impl=="openssl" and mode=="fresh":
        if encrypt:
            for nonce in selector:
                out=AESGCM(key).encrypt(nonce,src,aad)
        else:
            for nonce in selector:
                out=AESGCM(key).decrypt(nonce,src,aad)
    else:
        for nonce in selector:
            out=fn(nonce,src,aad)
    dt=time.perf_counter_ns()-t
    if owner is not None:
        owner.close()
    if hashlib.sha256(out).hexdigest()!=req["expected"]:
        raise ValueError("AES-GCM output does not match reference")
    return dt/n

for line in sys.stdin:
    print(json.dumps(run(json.loads(line))),flush=True)
