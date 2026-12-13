const assert = require("node:assert/strict");
const readline = require("node:readline");
const {Api} = require("grammy");
const {Telegram} = require("telegraf");
const {readFileSync} = require("node:fs");
const {join, dirname} = require("node:path");

const token = process.env.BOT_BENCH_TOKEN ?? "12345:local-test-only";
assert.ok(["12345:local-test-only", "12345:00000000000000000000000000000000000"].includes(token));
const [name, base] = process.argv.slice(2);
const addr = new URL(base);
assert.ok(addr.protocol === "http:" && addr.hostname === "127.0.0.1");
let call, pkg;
if (name === "grammY") {
    const api = new Api(token, {apiRoot: base});
    call = (method, params) => method === "getMe" ? api.raw.getMe() : api.raw[method](params);
    pkg = "grammy";
} else if (name === "Telegraf") {
    const api = new Telegram(token, {apiRoot: base});
    call = api.callApi.bind(api);
    pkg = "telegraf";
} else {
    throw new Error("unsupported client: " + name);
}
const version = JSON.parse(readFileSync(join(__dirname, "node_modules", pkg, "package.json"))).version;

async function batch({method, params, requests, concurrency}) {
    assert.ok(Number.isInteger(requests) && requests > 0 && Number.isInteger(concurrency) && concurrency > 0);
    let result;
    const latencies_ns = new Array(requests);
    let index = 0;
    async function worker() {
        while (index < requests) {
            const i = index++;
            const t = process.hrtime.bigint();
            const reply = await call(method, params);
            latencies_ns[i] = Number(process.hrtime.bigint() - t);
            if (i === 0) result = reply;
        }
    }
    const t = process.hrtime.bigint();
    await Promise.all(Array.from({length: concurrency}, worker));
    return {result, version, elapsed_ns: Number(process.hrtime.bigint() - t), latencies_ns};
}

(async () => {
    const input = readline.createInterface({input: process.stdin, terminal: false});
    for await (const line of input) {
        try {
            process.stdout.write(JSON.stringify(await batch(JSON.parse(line))) + "\n");
        } catch (error) {
            process.stdout.write(JSON.stringify({error: String(error.stack ?? error)}) + "\n");
        }
    }
})();
