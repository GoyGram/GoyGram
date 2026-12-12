import subprocess
import sys
import unittest


SHALLOW_SCHEMA = '''\
from goygram import ext

ext.load_schema_tl("""
depthLeaf#10203040 value:int = DepthValue;
depthBox#10203041 leaf:DepthValue = DepthValue;
depthBare#10203042 leaf:depthLeaf = DepthValue;
depthOptional#10203043 flags:# leaf:flags.0?depthLeaf = DepthValue;
depthVector#10203044 data:Vector<DepthValue> = DepthValue;
depthBareVector#10203045 data:vector<depthLeaf> = DepthValue;
depthIntVector#10203046 data:Vector<int> = DepthValue;
depthMatrix#10203047 data:Vector<Vector<int>> = DepthValue;
""", 240)

leaf = bytes.fromhex("4030201007000000")
bare_leaf = leaf[4:]
value = {"_": "depthLeaf", "value": 7}
header = bytes.fromhex("15c4b51c03000000")
boxed = bytes.fromhex("41302010") + leaf
bare = bytes.fromhex("42302010") + bare_leaf
present = bytes.fromhex("4330201001000000") + bare_leaf
absent = bytes.fromhex("4330201000000000")
typed = bytes.fromhex("44302010") + header + leaf * 3
typed_bare = bytes.fromhex("4530201003000000") + bare_leaf * 3
scalar_vector = bytes.fromhex("46302010") + header + bare_leaf * 3
matrix = bytes.fromhex("4730201015c4b51c02000000") + (header + bare_leaf * 3) * 2
'''


class TLDecodeDepthTests(unittest.TestCase):
    def run_in_fresh_process(self, assertions: str) -> None:
        subprocess.run([sys.executable, "-c", SHALLOW_SCHEMA + assertions], check=True, timeout=10)

    def test_decodes_boxed_bare_and_flagged_values(self) -> None:
        self.run_in_fresh_process("""
assert ext.deserialize_constructor(boxed) == {"_": "depthBox", "leaf": value}
assert ext.deserialize_constructor(bare) == {"_": "depthBare", "leaf": value}
assert ext.loads(present) == {"_": "depthOptional", "flags": 1, "leaf": value}
assert ext.loads(absent) == {"_": "depthOptional", "flags": 0}
""")

    def test_decodes_boxed_and_bare_vectors_with_siblings(self) -> None:
        self.run_in_fresh_process("""
assert ext.loads(header + leaf * 3) == [value] * 3
assert ext.loads(typed) == {"_": "depthVector", "data": [value] * 3}
assert ext.loads(typed_bare) == {"_": "depthBareVector", "data": [value] * 3}
assert ext.loads(scalar_vector) == {"_": "depthIntVector", "data": [7] * 3}
assert ext.loads(matrix) == {"_": "depthMatrix", "data": [[7] * 3] * 2}
""")
