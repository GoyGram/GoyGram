import subprocess
import sys
import unittest


SHALLOW_SCHEMA = '''\
from goygram import ext

ext.load_schema_tl("""
leaf#10203040 value:int = Value;
box#10203041 leaf:Value = Value;
bare#10203042 leaf:leaf = Value;
optional#10203043 flags:# leaf:flags.0?leaf = Value;
typed#10203044 data:Vector<Value> = Value;
typedBare#10203045 data:vector<leaf> = Value;
intVector#10203046 data:Vector<int> = Value;
matrix#10203047 data:Vector<Vector<int>> = Value;
---functions---
echo#10203048 value:Value = Value;
""", 240)
leaf = {"_": "leaf", "value": 7}
leaf_wire = bytes.fromhex("4030201007000000")
item_wire = leaf_wire[4:]
present = {"_": "optional", "leaf": leaf}
absent = {"_": "optional"}
header = bytes.fromhex("15c4b51c03000000")
'''


class TLEncodeDepthTests(unittest.TestCase):
    def run_in_fresh_process(self, assertions: str) -> None:
        subprocess.run([sys.executable, "-c", SHALLOW_SCHEMA + assertions], check=True, timeout=10)

    def test_named_boxed_bare_flagged_and_opaque_values(self) -> None:
        self.run_in_fresh_process("""
assert ext.serialize_method("echo", {"value": leaf}) == bytes.fromhex("48302010") + leaf_wire
assert ext.serialize_constructor("box", {"leaf": leaf}) == bytes.fromhex("41302010") + leaf_wire
assert ext.serialize_constructor("box", {"leaf": leaf_wire}) == bytes.fromhex("41302010") + leaf_wire
assert ext.serialize_constructor("bare", {"leaf": leaf}) == bytes.fromhex("42302010") + item_wire
assert ext.dumps(present) == bytes.fromhex("4330201001000000") + item_wire
assert ext.dumps(absent) == bytes.fromhex("4330201000000000")
""")

    def test_boxed_bare_and_nested_vectors_with_siblings(self) -> None:
        self.run_in_fresh_process("""
assert ext.dumps({"_": "typed", "data": [leaf] * 3}) == bytes.fromhex("44302010") + header + leaf_wire * 3
assert ext.dumps({"_": "typedBare", "data": (leaf,) * 3}) == bytes.fromhex("4530201003000000") + item_wire * 3
assert ext.dumps({"_": "intVector", "data": [7] * 3}) == bytes.fromhex("46302010") + header + item_wire * 3
assert ext.dumps({"_": "matrix", "data": [[7] * 3] * 2}) == bytes.fromhex("4730201015c4b51c02000000") + (header + item_wire * 3) * 2
""")
