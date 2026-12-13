const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const readline = require("node:readline");

const [name, endpoint] = process.argv.slice(2);
const token = process.env.BOT_BENCH_TOKEN;
const base = new URL(endpoint);
assert.equal(base.protocol, "http:");
assert.equal(base.hostname, "127.0.0.1");
assert.match(token ?? "", /^12345:(?:0{35}|local-test-only)$/);

function packageVersion(name) {
    let directory = path.dirname(require.resolve(name));
    while (directory !== path.dirname(directory)) {
        const manifest = path.join(directory, "package.json");
        if (fs.existsSync(manifest)) {
            const metadata = JSON.parse(fs.readFileSync(manifest, "utf8"));
            if (metadata.name === name) return metadata.version;
        }
        directory = path.dirname(directory);
    }
    throw new Error("Unable to locate package metadata: " + name);
}

function createCall() {
    if (name === "node-telegram-bot-api") {
        const { Api } = require("node-telegram-bot-api");
        const api = new Api(token, { apiRoot: base.origin });
        return (method, params) => method === "getMe" ? api.getMe() : api[method](params);
    }
    if (name === "puregram") {
        const { Telegram } = require("puregram");
        const { api } = Telegram.fromToken(token, { apiBaseUrl: base.origin + "/bot" });
        return (method, params) => method === "getMe" ? api.getMe() : api[method](params);
    }
    if (name === "telebot") {
        const TeleBot = require("telebot");
        const log = console.log;
        let api;
        try {
            console.log = console.error;
            api = new TeleBot(token);
        } finally {
            console.log = log;
        }
        api.api = base.origin + "/bot" + token;
        const methods = {
            getMe: () => api.getMe(),
            sendMessage: ({ chat_id, text, parse_mode, reply_markup }) =>
                api.sendMessage(chat_id, text, { parseMode: parse_mode, replyMarkup: reply_markup }),
            editMessageReplyMarkup: ({ chat_id, message_id, reply_markup }) =>
                api.editMessageReplyMarkup({ chatId: chat_id, messageId: message_id }, JSON.stringify(reply_markup)),
            answerCallbackQuery: ({ callback_query_id, text }) =>
                api.answerCallbackQuery(callback_query_id, { text }),
            getChat: ({ chat_id }) => api.getChat(chat_id),
            deleteMessage: ({ chat_id, message_id }) => api.deleteMessage(chat_id, message_id),
        };
        return (method, params) => methods[method](params);
    }
    throw new Error("Unsupported benchmark client: " + name);
}

const call = createCall();
const version = packageVersion(name);

async function batch({ method, params, requests, concurrency }) {
    assert.ok(Number.isInteger(requests) && requests > 0);
    assert.ok(Number.isInteger(concurrency) && concurrency > 0);
    const latencies_ns = new Array(requests);
    let index = 0;
    let result;

    async function runWorker() {
        while (index < requests) {
            const i = index++;
            const started = process.hrtime.bigint();
            const reply = await call(method, params);
            latencies_ns[i] = Number(process.hrtime.bigint() - started);
            if (i === 0) result = reply;
        }
    }

    const started = process.hrtime.bigint();
    await Promise.all(Array.from({ length: concurrency }, runWorker));
    return { result, version, elapsed_ns: Number(process.hrtime.bigint() - started), latencies_ns };
}

async function main() {
    const input = readline.createInterface({ input: process.stdin, terminal: false });
    for await (const line of input) {
        try {
            process.stdout.write(JSON.stringify(await batch(JSON.parse(line))) + "\n");
        } catch (error) {
            process.stdout.write(JSON.stringify({ error: String(error.stack ?? error) }) + "\n");
        }
    }
}
main();
