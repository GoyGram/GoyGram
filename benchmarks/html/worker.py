import hashlib
import json
import os
from pathlib import Path
import sys
import time
from importlib.metadata import version


def normalize(value):
    text, entities = value
    rows = []
    for entity in entities:
        if not isinstance(entity, dict):
            entity = entity.to_dict()
        kind = entity["_"]
        for prefix in ("MessageEntity", "messageEntity"):
            if kind.startswith(prefix):
                kind = kind[len(prefix):]
                break
        row = {"kind": kind.lower(), "offset": entity["offset"], "length": entity["length"]}
        for key in ("url", "language", "document_id"):
            if key in entity:
                row[key] = entity[key]
        rows.append(row)
    rows.sort(key=lambda e: (e["offset"], e["length"], e["kind"], e.get("url", "")))
    return {"text": text, "entities": rows}


def main():
    impl = sys.argv[1]
    metadata = {"version": version(impl)}
    if impl == "goygram":
        from goygram import ext, sugar

        parse = sugar.html_to_entities
        name, lang = f"GoyGram {metadata['version']}", "Python/Rust"
        if os.environ.get("GOYGRAM_BUILD_REF"):
            metadata["build_ref"] = os.environ["GOYGRAM_BUILD_REF"]
        if os.environ.get("GOYGRAM_WHEEL_SHA256"):
            metadata["wheel_sha256"] = os.environ["GOYGRAM_WHEEL_SHA256"]
        metadata.update(source=str(Path(sugar.__file__).resolve()), extension=str(Path(ext.__file__).resolve()),
                        source_sha256=hashlib.sha256(Path(sugar.__file__).read_bytes()).hexdigest(),
                        extension_sha256=hashlib.sha256(Path(ext.__file__).read_bytes()).hexdigest())
    elif impl == "telethon":
        from telethon.extensions.html import parse

        name, lang = f"Telethon {metadata['version']}", "Python"
    else:
        raise ValueError(f"unsupported implementation {impl}")
    print(json.dumps({"library":name,"language":lang,"provenance":metadata}),flush=True)
    for line in sys.stdin:
        entry = json.loads(line)
        html, loops = entry["html"], entry["iterations"]
        start = time.perf_counter_ns()
        for _ in range(loops):
            retained = parse(html)
        elapsed = time.perf_counter_ns() - start
        print(json.dumps({"ns_per_call":elapsed / loops,"observed":normalize(retained)}),flush=True)


if __name__ == "__main__":
    main()
