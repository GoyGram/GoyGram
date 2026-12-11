import subprocess
import sys
import unittest


class TLSnapshotTest(unittest.TestCase):
    def test_vector_with_flags_uses_the_active_schema_after_replacement(self):
        subprocess.run([sys.executable, "-I", "-c", r"""
from goygram import ext

def install(name, layer):
    schema = (
        f"{name}#11111111 flags:# label:flags.0?string value:int = Leaf;\n"
        "sample#22222222 rows:Vector<Leaf> = Sample;\n"
        "payload#33333333 data:bytes title:string = Payload;"
    )
    ext.load_schema_tl(schema, layer, None)

def check(name):
    value = {"_": "sample", "rows": [
        {"_": name, "flags": 1, "label": "approved", "value": 31},
        {"_": name, "flags": 0, "value": 12},
    ] * 8}
    encoded = ext.serialize_constructor("sample", {"rows": value["rows"]})
    assert ext.deserialize_constructor(encoded) == value
    return encoded

install("leaf", 237)
wire = check("leaf")
blob = {"_": "payload", "data": bytes(range(256)) * 128, "title": "copy-once"}
assert ext.deserialize_constructor(ext.serialize_constructor("payload", blob)) == blob
install("renamed", 238)
assert check("renamed") == wire
assert ext.deserialize_constructor(wire)["rows"][0]["_"] == "renamed"
"""], check=True)
