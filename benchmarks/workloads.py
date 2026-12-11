import argparse
import hashlib
import importlib.metadata
import json
import random
import statistics
import time
from pathlib import Path

from goygram import ext, sugar
from goygram.schema_manager import _load_schema

CHAT = {"_": "peerUser", "user_id": 42}
PLAIN = "Status: all jobs finished. Next refresh is in five minutes. "
UNICODE = "Rapport du jour: terminé à 18 h. Привет, café и чай. "
RICH = '<b>Deploy</b> <i>finished</i> <a href="https://example.org/?x=1&amp;y=2">details</a>. '
KEYBOARD = {"_": "replyInlineMarkup", "rows": [{"_": "keyboardInlineButtonRow", "buttons": [{"_": "keyboardInlineButton", "text": "Retry", "type": {"_": "inlineButtonTypeCallback", "data": b"retry"}}, {"_": "keyboardInlineButton", "text": "Logs", "type": {"_": "inlineButtonTypeUrl", "url": "https://example.org"}}]}]}
MARKUP = [
    ("notification", PLAIN),
    ("digest", PLAIN * 30),
    ("long-report", PLAIN * 180),
    ("localized-digest", UNICODE * 28),
    ("localized-report", UNICODE * 160),
    ("emoji-alert", "Build completed 🔔✅. Details follow. " * 20),
    ("rich-notification", RICH),
    ("rich-digest", RICH * 28),
    ("rich-report", RICH * 135),
    ("quoted-reply", "<blockquote>Earlier: the task was pending.</blockquote><b>Done</b>"),
    ("code-snippet", '<pre><code class="language-python">if a &lt; b:\n    print(a)</code></pre>'),
    ("unicode-link", '<a href="https://example.org/?ok=1&amp;sort=2">Résumé 🔔</a>'),
]
CASES = {}


def add(case, fn, check=lambda out: None):
    CASES[case] = fn, check


def same(expected):
    def check(actual):
        assert actual == expected, (str(actual)[:140], str(expected)[:140])
    return check


def validate_parts(value, expected):
    plain = "".join(sugar.html_to_entities(part)[0] for part in value)
    assert plain == expected
    assert all(len(sugar.html_to_entities(part)[0].encode("utf-16-le")) <= 2 * 4096 for part in value)


for label, content in MARKUP:
    rendered = sugar.html_to_entities(content)[0]
    add("html-parse/" + label, lambda s=content: sugar.html_to_entities(s))
    add("html-split/" + label, lambda s=content: sugar.split_html_text(s), lambda out, expected=rendered: validate_parts(out, expected))

def load_schema(schema):
    api = (schema / "builtin_api.tl").read_text()
    mtp = (schema / "builtin_mtproto.tl").read_text()
    layer = int(next(line.split()[-1] for line in reversed(api.splitlines()) if line.startswith("// LAYER ")))
    _load_schema(ext, api, mtp, layer)

def register_codec():
    for label, message in (("notification", PLAIN), ("unicode", UNICODE), ("large-digest", PLAIN * 60)):
        update = {"_": "updateNewMessage", "message": {"_": "message", "id": 45, "peer_id": CHAT, "date": 1700000000, "message": message, "reply_markup": KEYBOARD}, "pts": 5, "pts_count": 1}
        packet = ext.dumps(update)
        add("tl-encode/" + label, lambda s=update: ext.dumps(s), same(packet))
        add("tl-decode/" + label, lambda s=packet: ext.loads(s))
        add("tl-round-trip/" + label, lambda s=packet: ext.dumps(ext.loads(s)), same(packet))

KEY = bytes(32)
IV = bytes(12)
assert ext.aes_gcm_encrypt(KEY, IV, bytes(16), b"").hex() == "cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919"
for size in (256, 4096, 65536):
    payload = bytes(size)
    cipher = ext.aes_gcm_encrypt(KEY, IV, payload, b"")
    add(f"aes-gcm/encrypt/{size}", lambda p=payload: ext.aes_gcm_encrypt(KEY, IV, p, b""), same(cipher))
    add(f"aes-gcm/decrypt/{size}", lambda c=cipher: ext.aes_gcm_decrypt(KEY, IV, c, b""), same(payload))


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=lambda o: bytes(o).hex()).encode()


def run(repeats, budget):
    rng = random.Random(528)
    rows = {}
    version = importlib.metadata.version("goygram")
    for case, (fn, check) in CASES.items():
        out = fn()
        try:
            check(out)
        except AssertionError:
            rows[case] = dict(version=version, status="incorrect", reason="Result failed the workload contract")
            continue
        start = time.perf_counter_ns()
        for _ in range(16):
            fn()
        unit = max(1, (time.perf_counter_ns() - start) / 16)
        count = max(10, min(100000, int(budget * 1e9 / unit)))
        rows[case] = dict(version=version, status="ok", iterations=count, checksum=hashlib.sha256(encode(out)).hexdigest(), samples_ns=[])
    for _ in range(repeats):
        jobs = [case for case in rows if rows[case]["status"] == "ok"]
        rng.shuffle(jobs)
        for case in jobs:
            fn, _ = CASES[case]
            row = rows[case]
            iterations = row["iterations"]
            start = time.perf_counter_ns()
            for _ in range(iterations):
                fn()
            row["samples_ns"].append((time.perf_counter_ns() - start) / iterations)
    for row in rows.values():
        if row["status"] == "ok":
            row["median_ns"] = statistics.median(row["samples_ns"])
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--budget", type=float, default=.035)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--schema", type=Path, required=True)
    args = parser.parse_args()
    load_schema(args.schema)
    register_codec()
    if args.repeats < 1 or args.budget <= 0:
        parser.error("repeats and budget must be positive")
    args.output.write_text(json.dumps(run(args.repeats, args.budget), indent=2) + "\n")
