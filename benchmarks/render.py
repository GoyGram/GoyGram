import csv
import gzip
import json
from pathlib import Path
from statistics import median
from collections import defaultdict

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "results"
COLORS = ["#181818", "#535353", "#888888", "#aaaaaa", "#c7c7c7", "#e0e0e0", "#ffffff"]
MARKERS = ("o", "s", "^", "D", "v", "P", "X")
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "axes.spines.top": False,
    "axes.spines.right": False, "axes.titleweight": "bold", "figure.dpi": 158,
    "grid.color": "#dedede", "text.color": "#171717", "axes.labelcolor": "#272727",
})


def load(name):
    path = DATA / name
    with (gzip.open(path, "rt") if path.suffix == ".gz" else path.open()) as stream:
        return json.load(stream)


def save(fig, ax, name, title, subtitle):
    fig.suptitle(title, x=.06, y=.974, ha="left", fontsize=17, fontweight="bold")
    fig.text(.061, .917, subtitle, ha="left", fontsize=9, color="#505050")
    ax.set_axisbelow(True)
    fig.tight_layout(rect=(.035, .035, .985, .89))
    fig.savefig(ROOT / (name + ".png"), bbox_inches="tight", pad_inches=.22, pil_kwargs={"optimize": True})
    plt.close(fig)


def bars(name, title, subtitle, labels, vals, xlabel):
    fig, ax = plt.subplots(figsize=(9.4, max(3.7, 1.6 + .46 * len(labels))))
    ax.barh(labels, vals, color=[COLORS[i % len(COLORS)] for i in range(len(labels))], edgecolor="#252525", linewidth=.5)
    for i, value in enumerate(vals):
        ax.annotate(f"{value:,.2f}", (value, i), xytext=(5 if value >= 0 else -5, 0),
                    textcoords="offset points", va="center", ha="left" if value >= 0 else "right", fontsize=8)
    ax.invert_yaxis()
    ax.margins(x=.16)
    ax.grid(axis="x")
    ax.set_xlabel(xlabel)
    save(fig, ax, name, title, subtitle)


def lines(name, title, subtitle, series, xlabels, xlabel, ylabel, log=False):
    fig, ax = plt.subplots(figsize=(9.4, 4.9))
    for i, (label, vals) in enumerate(series.items()):
        ax.plot(range(len(xlabels)), vals, color=COLORS[i % 5], marker=MARKERS[i % len(MARKERS)],
                linestyle=("-", "--", "-.", ":")[i % 4], label=label, linewidth=1.7)
    ax.set_xticks(range(len(xlabels)), xlabels)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    if log:
        ax.set_yscale("log")
    ax.grid(axis="y")
    ax.legend(frameon=False, fontsize=8, ncols=2, loc="best")
    save(fig, ax, name, title, subtitle)


def choose(rows, metric):
    return [r for r in rows if r["metric"] == metric]


def quantile(arr, p):
    data = sorted(arr)
    return data[min(len(data) - 1, max(0, int(np.ceil(len(data) * p)) - 1))]


def aggregate(rows, fields, metric):
    out = defaultdict(list)
    for row in rows:
        out[tuple(row[k] for k in fields)].append(metric(row))
    return {k: median(v) for k, v in out.items()}


def main():
    legacy = {k: load(f"legacy-{k}.json")["rows"] for k in ("import", "codec", "crypto")}
    for number, metric, title, xlabel in (
        ("01-cold-import", "latency", "Cold Python imports", "Milliseconds"),
        ("02-rss-memory", "rss_delta", "Memory added by imports", "MiB"),
    ):
        rows = [r for r in legacy["import"] if r["metric"] == metric]
        bars(number, title, "Fresh processes, median of seven runs; lower is better.",
             [r["implementation"] for r in rows], [r["value"] for r in rows], xlabel)

    crypto = legacy["crypto"]
    throughput = choose(crypto, "throughput")
    sizes = sorted({r["size_bytes"] for r in throughput})
    crypto_series = defaultdict(list)
    for row in throughput:
        crypto_series[row["implementation"] + " / " + row["backend"]].append(row["value"])
    lines("03-aes-ige-throughput", "AES-256-IGE encryption throughput", "Equal known output, allocated result; higher is better.",
          crypto_series, [str(x) for x in sizes], "Input bytes", "MB/s")
    latency = choose(crypto, "batch_mean_latency")
    bars("04-aes-ige-latency", "AES-256-IGE encryption latency", "256-byte input; median batch mean, lower is better.",
         [r["implementation"] + " / " + r["backend"] for r in latency], [r["value"] for r in latency], "Microseconds per call")
    codec = legacy["codec"]
    codec_pass = [r for r in codec if r["unit"] == "ops/s" and not r["case"].startswith(("ige_", "gcm_"))]
    bars("05-tl-codec", "TL encoding and decoding", "GoyGram 0.8.35, pinned layer 236; higher is better.",
         [r["case"].replace("_", " ").replace("messages.", "") for r in codec_pass], [r["value"] for r in codec_pass], "Operations per second")
    loads = [r for r in codec if r["unit"] == "us"]
    bars("06-loads-latency", "Realistic TL update: decode latency", "Same update: forwarded text and inline buttons. Lower is better.",
         [r["metric"] for r in loads], [r["value"] for r in loads], "Microseconds")
    vault = [r for r in codec if "gcm" in r["case"]]
    bars("07-aes-gcm-vault", "Vault AES-256-GCM throughput", "Authenticated encrypt and verified decrypt, 4 KiB; higher is better.",
         [r["case"].replace("_", " ") for r in vault], [r["value"] for r in vault], "Operations per second")

    old, new = [load(f"workloads-{version}.json") for version in ("0.8.34", "0.8.35")]
    entire = []
    html_values = {}
    for case, before in old.items():
        after = new[case]
        matched = before["status"] == after["status"] == "ok" and before["checksum"] == after["checksum"]
        speed = before["median_ns"] / after["median_ns"] if matched else None
        if matched and case.startswith("html"):
            html_values[case] = speed
        entire.append((case, before.get("median_ns"), after.get("median_ns"), speed))
    with (DATA / "workload-summary.csv").open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(("workload", "goygram_0.8.34_ns", "goygram_0.8.35_ns", "speedup_equal_output"))
        w.writerows(entire)

    fig, ax = plt.subplots(figsize=(9.6, 7.9))
    keys = list(html_values)
    vals = [html_values[k] for k in keys]
    for i, (k, v) in enumerate(zip(keys, vals)):
        ax.hlines(i, 1, v, color="#999999")
        ax.plot(v, i, marker="o" if "parse/" in k else "s", color="#1c1c1c", markersize=4)
    ax.set_yticks(range(len(keys)), [k.replace("html-", "").replace("-", " ") for k in keys], fontsize=8)
    ax.invert_yaxis()
    ax.axvline(1, color="#424242", linestyle="--")
    ax.set_xscale("log")
    ax.grid(axis="x")
    ax.set_xlabel("Speedup over 0.8.34 (log scale)")
    save(fig, ax, "08-html-workloads", "Telegram HTML workloads", "Every matched output retained, including slower cases. Right of 1× is faster.")

    cohorts = [sum(v > 1.05 for v in vals), sum(.95 <= v <= 1.05 for v in vals), sum(v < .95 for v in vals)]
    fig, ax = plt.subplots(figsize=(8.3, 4.7))
    visible = [(label, count, color) for label, count, color in zip(("Faster", "Within 5%", "Slower"), cohorts, (COLORS[1], COLORS[3], COLORS[5])) if count]
    pieces, _ = ax.pie([x[1] for x in visible], startangle=90, counterclock=False, colors=[x[2] for x in visible],
                       wedgeprops={"width": .29, "edgecolor": "white"})
    ax.text(0, 0, str(sum(cohorts)) + "\nmatched cases", ha="center", va="center", fontsize=15)
    ax.legend(pieces, [f"{x[0]}: {x[1]}" for x in visible], loc="center left", bbox_to_anchor=(.94, .51), frameon=False)
    save(fig, ax, "09-html-outcomes", "HTML case outcomes", "Share of fixed scenarios, not traffic share or overall client speed.")

    bot = load("botapi.json.gz")
    rates = aggregate(bot, ("case", "client"), lambda r: len(r["latencies_ns"]) * 1e9 / r["elapsed_ns"])
    p95 = aggregate(bot, ("case", "client"), lambda r: quantile(r["latencies_ns"], .95) / 1e6)
    first = aggregate(bot, ("case", "client"), lambda r: r.get("first_ns", r["latencies_ns"][0]) / 1e6)
    with (DATA / "botapi-summary.csv").open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(("workload", "client", "requests_per_second", "p95_ms", "first_call_ms"))
        w.writerows((case, client, rate, p95[case, client], first[case, client] if "/c1/" in case else "") for (case, client), rate in rates.items())
    bot_cases = ["updates-1/c1/0ms", "updates-10/c1/0ms", "updates-50/c1/0ms", "updates-100/c1/0ms"]
    bot_clients = sorted({r["client"] for r in bot})
    lines("10-botapi-updates", "Bot API: fetching batches of updates", "Fresh HTTP client per run, same payloads; includes SDK response decoding.",
          {client: [rates[case, client] for case in bot_cases] for client in bot_clients},
          ["1", "10", "50", "100"], "Updates per response", "Requests per second")
    fig, ax = plt.subplots(figsize=(9.5, 5))
    bot_sorted = [key for key in rates if key[1] == "GoyGram"]
    ratios = [[rates[case, client] / rates[case, "GoyGram"] for case, _ in bot_sorted] for client in bot_clients]
    img = ax.imshow(np.log2(ratios), cmap="Greys", aspect="auto", vmin=-2, vmax=2)
    ax.set_xticks(range(len(bot_sorted)), [x[0].replace("/0ms", "").replace("/", " ") for x in bot_sorted], rotation=76, fontsize=7)
    ax.set_yticks(range(len(bot_clients)), bot_clients)
    fig.colorbar(img, ax=ax, label="log₂ throughput ratio vs GoyGram")
    save(fig, ax, "11-botapi-heatmap", "Bot API workload matrix", "Equal request/response semantics; typed SDKs do more object conversion.")

    for file, title, chart in (("botapi-go.json.gz", "Go Bot API SDK: shared methods", "16-botapi-go"),
                               ("botapi-cpp.json.gz", "C++ Bot API SDK: shared methods", "17-botapi-cpp")):
        if not (DATA / file).exists():
            continue
        rows = load(file)
        groups = aggregate(rows, ("case", "client"), lambda r: len(r["latencies_ns"]) * 1e9 / r["elapsed_ns"])
        group_p95 = aggregate(rows, ("case", "client"), lambda r: quantile(r["latencies_ns"], .95) / 1e6)
        with (DATA / file.replace(".json.gz", "-summary.csv")).open("w", newline="") as csvfile:
            w = csv.writer(csvfile, lineterminator="\n")
            w.writerow(("workload", "client", "requests_per_second", "p95_ms"))
            w.writerows((*key, rate, group_p95[key]) for key, rate in groups.items())
        labels = sorted({case for case, _ in groups if case.endswith("/c1/0ms")})
        libs = sorted({lib for _, lib in groups})
        lines(chart, title, "Only operations supported and validated by both SDKs.", {
            lib: [groups[(case, lib)] for case in labels] for lib in libs
        }, [case.split("/")[0] for case in labels], "Operation", "Requests per second")

    mt = load("mtproto.json.gz")
    columns = ("profile", "delay_ms", "client")
    mt_ready = aggregate(mt, columns, lambda r: r["ready_ns"] / 1e6)
    mt_handshake = aggregate(mt, columns, lambda r: r["handshake_ns"] / 1e6)
    mt_rpc = aggregate(mt, columns, lambda r: (r["ready_ns"] - r["handshake_ns"]) / 1e6)
    with (DATA / "mtproto-summary.csv").open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow((*columns, "total_ready_ms", "fresh_handshake_ms", "operation_ms_after_handshake"))
        w.writerows((*key, value, mt_handshake[key], mt_rpc[key]) for key, value in mt_ready.items())
    names = sorted({key[2] for key in mt_ready})
    delays = sorted({key[1] for key in mt_ready if key[0] == "send"})
    lines("12-mtproto-first-send", "MTProto: first message on a fresh connection",
          "TCP + RSA/Diffie–Hellman + message reply. Local schema and process startup excluded.",
          {n: [mt_ready.get(("send", d, n), float("nan")) for d in delays] for n in names},
          [str(d) for d in delays], "Fixture delay per response (ms)", "Total time to reply (ms)")
    files = sorted(((k[2], v) for k, v in mt_ready.items() if k[:2] == ("file", 20)), key=lambda x: x[1])
    if files:
        labels, values = zip(*files)
        bars("13-mtproto-file", "Fresh MTProto: multipart file transfer",
             "Total from TCP connect to acknowledgement of every chunk; fixed 20 ms per reply.", labels, values, "Milliseconds")
    cold_names = [n for n in names if ("ping", 0, n) in mt_ready]
    bars("15-mtproto-cold", "MTProto: fresh authorization", "TCP + fresh key + first verified ping/pong. Lower is better.",
         cold_names, [mt_ready["ping", 0, n] for n in cold_names], "Milliseconds")
    fig, ax = plt.subplots(figsize=(9.2, 5.8))
    key_cases = list(dict.fromkeys(k[0] for k in mt_ready if k[1] == 0))
    for i, name in enumerate(names):
        xs = [mt_handshake.get((case, 0, name), float("nan")) for case in key_cases]
        ys = [mt_ready.get((case, 0, name), float("nan")) for case in key_cases]
        ax.scatter(xs, ys, color=COLORS[i % 5], marker=MARKERS[i % len(MARKERS)], label=name)
    ax.legend(frameon=False, fontsize=8, ncols=2)
    ax.grid(True)
    ax.set_xlabel("Handshake (ms)")
    ax.set_ylabel("Total time to final reply (ms)")
    save(fig, ax, "18-fresh-handshake-and-workload", "Handshake versus total workload",
         "Different operations, 0 ms fixture delay. Each point is a median, not a single request.")

    native = [entry for ext in ("cpp", "go", "js", "rust") if (DATA / f"gcm-{ext}.json").exists()
              for entry in load(f"gcm-{ext}.json")["results"]]
    labels = {"cpp_openssl": "C++ OpenSSL", "go_stdlib": "Go standard library", "node_crypto": "Node crypto", "rust_aes_gcm": "Rust aes-gcm"}
    native_rows = []
    for r in native:
        native_rows.append((labels.get(r["implementation"], r["implementation"]), r["mode"], r["operation"], r["bytes"], median(r["ns_per_op"])))
    for bits in (256, 4096, 65536):
        for op in ("encrypt", "decrypt"):
            native_rows.append(("GoyGram (Python/Rust)", "fresh public API", op, bits, new[f"aes-gcm/{op}/{bits}"]["median_ns"]))
    with (DATA / "gcm-summary.csv").open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(("implementation", "context", "operation", "input_bytes", "ns_per_call"))
        w.writerows(native_rows)
    series = defaultdict(dict)
    for lib, mode, op, size, ns in native_rows:
        if op == "encrypt":
            series[lib + " / " + mode][size] = 1e3 * size / ns
    lines("14-gcm-cross-language", "Cross-language AES-256-GCM", "Authenticated allocated output; setup variants shown separately. Not a Telegram SDK ranking.",
          {lib: [points[s] for s in (256, 4096, 65536)] for lib, points in series.items()},
          ["256", "4,096", "65,536"], "Plaintext bytes", "Encryption MB/s", log=True)


if __name__ == "__main__":
    main()
