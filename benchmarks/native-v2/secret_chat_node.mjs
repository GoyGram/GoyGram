import assert from "node:assert/strict";
import { randomBytes, createHash } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { createRequire } from "node:module";
import { dirname, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

const npm = createRequire(join(resolve(process.env.TG_SECRET_NPM_ROOT), "package.json"));
const distribution = dirname(npm.resolve("tg-secret-core"));
const importDist = name => import(pathToFileURL(join(distribution, name)).href);
const { SecretChatManager } = await importDist("index.js");
const { SecretStore } = await importDist("secret/store.js");
const { Vault } = await importDist("security/vault.js");
const { TempFiles } = await importDist("security/tempFiles.js");
const { Api } = await import(pathToFileURL(npm.resolve("teleproto")).href);
const big = npm("big-integer");

const DATE = 1700000001;
const CHAT_ID = 1001;
const CHAT_HASH = big(555000 + CHAT_ID);
const FILE_CASES = { "secret-file-disk-716813b": 716813, "secret-file-disk-11534349b": 11534349 };
const CASES = ["secret-order-gap-recovery", "secret-persisted-reopen", ...Object.keys(FILE_CASES)];
const TELEGRAM_P = Buffer.from([
    "c71caeb9c6b1c9048e6c522f70f13f73980d40238e3e21c14934d037563d930f",
    "48198a0aa7c14058229493d22530f4dbfa336f6e0ac925139543aed44cce7c37",
    "20fd51f69458705ac68cd4fe6b6b13abdc9746512969328454f18faf8c595f64",
    "2477fe96bb2a941d5bcd1d4ac8cc49880708fa9b378e3c4f3a9060bee67cf9a4",
    "a4a695811051907e162753b56b0f6b410dba74d8a84b2a14b3144e0ef1284754",
    "fd17ed950d5965b4b9dd46582db1178d169c6bc465b0d6ff9ca3928fef5b9ae4",
    "e418fc15e83ebea0f87fa9ff5eed70050ded2849f47bf959d956850ce929851f",
    "0d8115f635b105ee2e4e15d04b2454bf6f4fadf034b10403119cd8e3b92fcc5b",
].join(""), "hex");

class LocalPeer {
    constructor(id, files) {
        this.id = id;
        this.files = files;
        this.qts = 0;
        this.incoming = [];
        this.callbacks = [];
    }
    addEventHandler(callback) {
        this.callbacks.push(callback);
    }
    async getMe() {
        return this.getEntity(this.id);
    }
    async getEntity(id) {
        const user = big(String(id));
        assert.ok(user.equals(101) || user.equals(202));
        return new Api.User({ id: user, accessHash: big(777), firstName: user.equals(101) ? "Alice" : "Bob" });
    }
    async uploadFile({ file }) {
        const data = file.buffer;
        assert.ok(Buffer.isBuffer(data) && file.size === data.length);
        const id = big(this.files.size + 3000);
        const parts = Math.ceil(data.length / (512 * 1024));
        this.files.set(id.toString(), data);
        return data.length > 10 * 1024 * 1024
            ? new Api.InputFileBig({ id, parts, name: file.name })
            : new Api.InputFile({ id, parts, name: file.name, md5Checksum: "" });
    }
    async downloadFile(location) {
        const data = this.files.get(location.id.toString());
        if (!data) throw new Error("Unknown encrypted file");
        return data;
    }
    async invoke(request) {
        const id = CHAT_ID;
        const common = { id, accessHash: CHAT_HASH, date: DATE };
        if (request instanceof Api.updates.GetState) {
            return new Api.updates.State({ pts: 1, qts: this.qts, date: DATE, seq: 0, unreadCount: 0 });
        }
        if (request instanceof Api.updates.GetDifference) {
            return new Api.updates.DifferenceEmpty({ date: DATE, seq: 0 });
        }
        if (request instanceof Api.messages.ReceivedQueue) return [];
        if (request instanceof Api.messages.GetDhConfig) {
            const random = randomBytes(256);
            return request.version === 13 ? new Api.messages.DhConfigNotModified({ random })
                : new Api.messages.DhConfig({ version: 13, p: TELEGRAM_P, g: 3, random });
        }
        if (request instanceof Api.messages.RequestEncryption) {
            const base = { ...common, adminId: big(this.id), participantId: big(this.other.id) };
            this.other.requestPublic = request.gA;
            const chat = new Api.EncryptedChatRequested({ ...base, gA: request.gA });
            this.other.incoming.push(new Api.UpdateEncryption({ chat, date: DATE }));
            return new Api.EncryptedChatWaiting(base);
        }
        if (request instanceof Api.messages.AcceptEncryption) {
            const base = { ...common, adminId: big(this.other.id), participantId: big(this.id),
                keyFingerprint: request.keyFingerprint };
            const chat = new Api.EncryptedChat({ ...base, gAOrB: request.gB });
            this.other.incoming.push(new Api.UpdateEncryption({ chat, date: DATE }));
            return new Api.EncryptedChat({ ...base, gAOrB: this.requestPublic });
        }
        if (request instanceof Api.messages.SendEncryptedService) {
            const em = new Api.EncryptedMessageService({
                randomId: request.randomId, chatId: id, date: DATE, bytes: request.data,
            });
            this.other.incoming.push(new Api.UpdateNewEncryptedMessage({ message: em, qts: 0 }));
            return new Api.messages.SentEncryptedMessage({ date: DATE });
        }
        if (request instanceof Api.messages.SendEncrypted || request instanceof Api.messages.SendEncryptedFile) {
            let file = new Api.EncryptedFileEmpty();
            if (request instanceof Api.messages.SendEncryptedFile) {
                const storage = this.files.get(request.file.id.toString());
                assert.ok(storage);
                file = new Api.EncryptedFile({ id: request.file.id, accessHash: big(999), size: big(storage.length),
                    dcId: 2, keyFingerprint: request.file.keyFingerprint });
            }
            const em = new Api.EncryptedMessage({
                randomId: request.randomId, chatId: id, date: DATE, bytes: request.data, file,
            });
            this.other.incoming.push(new Api.UpdateNewEncryptedMessage({ message: em, qts: 0 }));
            return file instanceof Api.EncryptedFile ? new Api.messages.SentEncryptedFile({ date: DATE, file })
                : new Api.messages.SentEncryptedMessage({ date: DATE });
        }
        throw new Error("Unknown fixture request " + request.className);
    }

    async deliver(manager) {
        while (this.incoming.length) {
            const update = this.incoming.shift();
            if (update instanceof Api.UpdateNewEncryptedMessage) update.qts = ++this.qts;
            this.callbacks[1](update);
            await manager.updateChain;
        }
    }
}

class Exchange {
    constructor() {
        this.root = mkdtempSync(join(tmpdir(), "goygram-secret-node-"));
        this.files = new Map();
        this.local = [new LocalPeer(101, this.files), new LocalPeer(202, this.files)];
        this.local[0].other = this.local[1];
        this.local[1].other = this.local[0];
        this.vaults = this.local.map(peer =>
            Vault.create(join(this.root, "vault-" + peer.id + ".json"), "benchmark-only vault password"));
        this.temps = [new TempFiles(), new TempFiles()];
    }
    async open() {
        this.received = [[], []];
        this.managers = this.local.map((peer, i) => {
            peer.callbacks.length = 0;
            const vault = this.vaults[i];
            const store = new SecretStore(join(this.root, "store-" + peer.id), vault);
            const manager = new SecretChatManager(peer, store, {
                vault, temp: this.temps[i], downloadsDir: join(this.root, "downloads-" + peer.id),
            });
            manager.on("message", (chat, message) => {
                assert.equal(chat.id, CHAT_ID);
                this.received[i].push(message);
            });
            manager.on("error", error => { throw error; });
            return manager;
        });
        await Promise.all(this.managers.map(manager => manager.start()));
    }
    stop() {
        this.managers?.forEach(manager => manager.close());
        this.managers = [];
    }
    cleanup() {
        this.stop();
        this.temps.forEach(temp => temp.wipe());
        this.vaults.forEach(vault => vault.lock());
        rmSync(this.root, { recursive: true, force: true });
    }
    async drain() {
        for (let turn = 0; turn < 12; turn++) {
            if (this.local.every(peer => !peer.incoming.length)) return;
            await this.local[1].deliver(this.managers[1]);
            await this.local[0].deliver(this.managers[0]);
        }
        throw new Error("Secret chat updates did not quiesce");
    }
    verifyReady() {
        const [alice, bob] = this.managers.map(manager => manager.get(CHAT_ID));
        assert.equal(alice.state, "ready");
        assert.equal(bob.state, "ready");
        assert.deepEqual(alice.key, bob.key);
    }
    async setup() {
        await this.open();
        const [alice, bob] = this.managers;
        const pending = await alice.requestChat("202");
        assert.equal(pending.id, CHAT_ID);
        assert.equal(pending.state, "waiting");
        await this.drain();
        assert.equal(bob.get(CHAT_ID).state, "requested");
        await bob.acceptChat(CHAT_ID);
        await this.drain();
        this.verifyReady();
    }
    async verifyText(text) {
        const sent = await this.managers[0].sendText(CHAT_ID, text);
        await this.drain();
        const [message] = this.received[1].splice(0);
        assert.equal(message.text, text);
        assert.equal(message.randomId, sent.randomId);
    }
}

async function exercise(caseName, iterations) {
    let elapsed = 0n;
    const length = FILE_CASES[caseName];
    const source = length ? randomBytes(length) : null;
    const expected = source && createHash("sha256").update(source).digest();
    for (let i = 0; i < iterations; i++) {
        const exchange = new Exchange();
        try {
            await exchange.setup();
            if (caseName === "secret-persisted-reopen") {
                const started = process.hrtime.bigint();
                exchange.stop();
                await exchange.open();
                exchange.verifyReady();
                await exchange.verifyText("message after restart");
                elapsed += process.hrtime.bigint() - started;
            } else if (caseName === "secret-order-gap-recovery") {
                const started = process.hrtime.bigint();
                const text = ["gap first", "gap second", "gap third"];
                const ids = [];
                for (const message of text) ids.push((await exchange.managers[0].sendText(CHAT_ID, message)).randomId);
                assert.equal(exchange.local[1].incoming.length, 3);
                exchange.local[1].incoming.splice(0, 2);
                await exchange.local[1].deliver(exchange.managers[1]);
                assert.deepEqual(exchange.received[1], []);
                await exchange.drain();
                assert.deepEqual(exchange.received[1].map(m => [m.text, m.randomId]),
                    text.map((msg, n) => [msg, ids[n]]));
                elapsed += process.hrtime.bigint() - started;
            } else {
                const path = join(exchange.root, "upload.bin");
                writeFileSync(path, source);
                const started = process.hrtime.bigint();
                const sent = await exchange.managers[0].sendFile(CHAT_ID, path, "local file", false);
                await exchange.drain();
                assert.equal(exchange.received[1].length, 1);
                const message = exchange.received[1][0];
                assert.equal(message.text, "local file");
                assert.equal(message.randomId, sent.randomId);
                assert.equal(message.media.size, length);
                assert.equal(message.media.kind, "document");
                const ciphertext = exchange.files.values().next().value;
                assert.equal(ciphertext.length, (length + 15) & ~15);
                assert.notDeepEqual(ciphertext.subarray(0, 64), source.subarray(0, 64));
                const destination = await exchange.managers[1].openablePath(message.mediaId);
                const contents = readFileSync(destination);
                assert.equal(contents.length, length);
                assert.deepEqual(createHash("sha256").update(contents).digest(), expected);
                elapsed += process.hrtime.bigint() - started;
            }
        } finally {
            exchange.cleanup();
        }
    }
    return { elapsed_ns: Number(elapsed), operations: iterations, metrics: length ? { verified_bytes: length * iterations } : {} };
}

const [caseName, rawIterations] = process.argv.slice(2);
if (caseName === "LIST") {
    console.log(JSON.stringify(CASES));
} else {
    const iterations = Number(rawIterations);
    assert.ok(CASES.includes(caseName) && Number.isInteger(iterations) && iterations > 0);
    console.log(JSON.stringify(await exercise(caseName, iterations)));
}
