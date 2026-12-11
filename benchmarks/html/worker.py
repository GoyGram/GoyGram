import json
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
    if impl == "goygram":
        from goygram.sugar import html_to_entities as parse

        name, lang = "GoyGram", "Python"
    elif impl == "telethon":
        from telethon.extensions.html import parse

        name, lang = "Telethon", "Python"
    else:
        raise ValueError(f"unsupported implementation {impl}")
    rows = []
    for entry in json.load(sys.stdin):
        html, loops, reps = entry["html"], entry["iterations"], entry["repeats"]
        probe = normalize(parse(html))
        result = []
        for _ in range(reps if probe == entry["expected"] else 0):
            start = time.perf_counter_ns()
            for _ in range(loops):
                parse(html)
            result.append((time.perf_counter_ns() - start) / loops)
        rows.append({"case": entry["case"], "library": f"{name} {version(impl)}", "language": lang,
                     "samples_ns": result, "observed": probe})
    json.dump(rows, sys.stdout)


if __name__ == "__main__":
    main()
