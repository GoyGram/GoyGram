import json
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from goygram import ext
from goygram.protocol.tl_schema import parse_api_tl
from goygram.schema_manager import _load_schema


API="""obj.simple#10000001 value:int = Obj;
obj.flags#10000002 flags:# zipped:flags.0?string active:flags.1?True numbers:Vector<int> = Obj;
---functions---
rpc.echo#10000003 body:Obj label:string = Obj;
rpc.nested#10000004 flags2:# maybe:flags2.0?vector<int> nested:Vector<Vector<int>> = Obj;
"""
MTP="""obj.simple#20000001 value:int = Obj;
obj.transport#20000002 state:long = Obj;
---functions---
rpc.probe#20000003 value:int = Obj;
"""
UNICODE="""obj.unicode#30000001 ñ:int = Obj;
---functions---
rpc.unicode#30000002 flags:# v:flags.١?int = Obj;
"""


def expected(path, api, mt, layer):
    path.write_text(mt+"\n---types---\n"+api if mt else api,encoding="utf-8")
    schema=parse_api_tl(path)
    schema["layer"]=layer
    return ext.load_schema(json.dumps(schema,separators=(",", ":")))


def fake_old_module():
    class OldExtension:
        def load_schema(self, payload):
            return ext.load_schema(payload)
    return OldExtension()


def typed_objects():
    simple=ext.serialize_constructor("obj.simple",{"value":-17})
    flags=ext.serialize_constructor("obj.flags",{"zipped":"value","active":True,"numbers":[1,-2,3]})
    echo=ext.serialize_method("rpc.echo",{"body":{"_":"obj.simple","value":-17},"label":"text"})
    nested=ext.serialize_method("rpc.nested",{"maybe":[1,2],"nested":[[1],[-2,5]]})
    probe=ext.serialize_method("rpc.probe",{"value":4})
    return [simple,flags,echo,nested,probe,ext.deserialize_constructor(simple),ext.deserialize_constructor(flags)]


def fixture_wires():
    req=ext.serialize_method("updates.getState",{})
    assert req==bytes.fromhex("2a88d4ed")
    state=ext.serialize_constructor("updates.state",{"pts":42,"qts":0,"date":3,"seq":5,"unread_count":0})
    res=ext.deserialize_constructor(state)
    assert res["_"]=="updates.state" and res["pts"]==42
    return req,state,res


def run():
    with TemporaryDirectory() as td:
        path=Path(td)/"source.tl"
        info=expected(path,API,MTP,237)
        wires=typed_objects()
        with patch("tempfile.NamedTemporaryFile",side_effect=AssertionError("schema loading tried temp I/O")):
            _load_schema(ext,API,MTP,237)
            assert ext.schema_info()==info and typed_objects()==wires
            assert ext.serialize_constructor("obj.simple",{"value":-17})[:4]==bytes.fromhex("01000010")
            _load_schema(fake_old_module(),API,MTP,237)
            assert ext.schema_info()==info and typed_objects()==wires
        unicode_info=expected(path,UNICODE,None,239)
        unicode_wire=ext.serialize_method("rpc.unicode",{"v":77})
        _load_schema(ext,API,MTP,237)
        try:
            ext.load_schema_tl(UNICODE,239)
        except ValueError:
            assert ext.schema_info()==info
        else:
            raise AssertionError("Unicode case should delegate to Python grammar")
        with patch("tempfile.NamedTemporaryFile",side_effect=AssertionError("fallback tried temp I/O")):
            _load_schema(ext,UNICODE,None,239)
            assert ext.schema_info()==unicode_info
            assert ext.serialize_method("rpc.unicode",{"v":77})==unicode_wire
        for root in map(Path,sys.argv[1:]):
            api=(root/"builtin_api.tl").read_text(encoding="utf-8")
            mt=(root/"builtin_mtproto.tl").read_text(encoding="utf-8")
            layer=int(re.findall(r"(?m)^// LAYER (\d+)$",api)[-1])
            info=expected(path,api,mt,layer)
            wires=fixture_wires()
            with patch("tempfile.NamedTemporaryFile",side_effect=AssertionError("full schema tried temp I/O")):
                assert ext.load_schema_tl(api,layer,mt)==info
                assert fixture_wires()==wires
            print(layer,info)
    print("Actual extension schema loading, TL/JSON wire parity, public parser, fallback, and atomic rejection passed")


if __name__ == "__main__":
    run()
