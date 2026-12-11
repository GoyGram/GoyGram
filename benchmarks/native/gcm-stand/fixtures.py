import hashlib
import json
import sys
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

for line in sys.stdin:
    req=json.loads(line)
    key=hashlib.sha256(req["seed"].to_bytes(8,"big")).digest()
    aad=b"fixture:AES-256-GCM"
    p=b"B"*req["size"]
    cipher=AESGCM(key)
    req["key"]=key.hex()
    if req["op"]=="encrypt":
        expected=cipher.encrypt(req["iterations"].to_bytes(12,"big"),p,aad)
    else:
        expected=p
        req["ciphertext"]=cipher.encrypt(bytes(12),p,aad).hex()
    req["expected"]=hashlib.sha256(expected).hexdigest()
    print(json.dumps(req,separators=(",",":")),flush=True)
