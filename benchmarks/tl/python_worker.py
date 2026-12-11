import argparse
import json
from importlib.metadata import version
from pathlib import Path
import time

from goygram import ext
from goygram.schema_manager import _load_schema
from telethon.extensions import BinaryReader
from telethon.tl import functions, types


def python_rows(library, suite):
    rows = []
    for name, test in suite.items():
        blob = bytes.fromhex(test["bytes"])
        if test["operation"] == "encode":
            if test["constructor"] == "send":
                if library.startswith("GoyGram"):
                    args = {"peer": {"_": "inputPeerSelf"}, "message": test["text"], "random_id": 42}

                    def fn():
                        return ext.serialize_method("messages.sendMessage", args)
                else:
                    q = functions.messages.SendMessageRequest(types.InputPeerSelf(), test["text"], random_id=42)

                    def fn():
                        return bytes(q)
            else:
                payload = bytes.fromhex(test["payload"])
                if library.startswith("GoyGram"):
                    args = {"file_id": 123, "file_part": 0, "bytes": payload}

                    def fn():
                        return ext.serialize_method("upload.saveFilePart", args)
                else:
                    q = functions.upload.SaveFilePartRequest(123, 0, payload)

                    def fn():
                        return bytes(q)
            assert fn() == blob, (library, name)
        elif library.startswith("GoyGram"):
            def fn():
                return ext.loads(blob)
            value = fn()
            assert value["pts"] == 17 and value["seq" if test["constructor"] == "state" else "id"] == 42
            assert ext.dumps(value) == blob
        else:
            def fn():
                return BinaryReader(blob).tgread_object()
            value = fn()
            assert value.pts == 17 and getattr(value, "seq" if test["constructor"] == "state" else "id") == 42
            assert bytes(value) == blob
        samples = []
        for _ in range(7):
            started = time.perf_counter_ns()
            for _ in range(test["iterations"]):
                fn()
            samples.append((time.perf_counter_ns() - started) / test["iterations"])
        rows.append(dict(case=name, library=library, language="Python/Rust" if library.startswith("GoyGram") else "Python", samples_ns=samples))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", type=Path)
    parser.add_argument("--schema", type=Path, required=True)
    parser.add_argument("--library", choices=("GoyGram", "Telethon"), required=True)
    args = parser.parse_args()
    if args.library.startswith("GoyGram"):
        _load_schema(ext, (args.schema / "builtin_api.tl").read_text(), (args.schema / "builtin_mtproto.tl").read_text(), 236)
    actual = version("goygram" if args.library == "GoyGram" else "telethon")
    print(json.dumps(python_rows(f"{args.library} {actual}", json.loads(args.suite.read_text()))))
