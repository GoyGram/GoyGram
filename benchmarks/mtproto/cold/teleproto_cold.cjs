const assert = require("node:assert/strict");
const {createPublicKey, createHash, randomInt} = require("node:crypto");
const {Api, TelegramClient, Logger} = require("teleproto");
const {MemorySession} = require("teleproto/sessions");
const {addServerKey} = require("teleproto/crypto/RSA");
const {ConnectionTCPIntermediate} = require("teleproto/network/connection");
const {Session} = require("teleproto/network/session/Session");
const bigInt = require("big-integer");

const fixturePart = (i, outputLength) => createHash("shake256", {outputLength}).update(Buffer.from([i])).digest();
const part = fixturePart(0, 32768);
const message = "telegram loopback ".repeat(8);
const fileParts = Array.from({length:8}, (_, i) => fixturePart(i, 131072));

async function bench(endpointText, workload, n) {
    const endpoint = JSON.parse(endpointText);
    const ep = endpoint.address;
    const colon = ep.lastIndexOf(":"), host = ep.slice(0, colon), port = Number(ep.slice(colon + 1));
    assert.ok(["127.0.0.1", "::1"].includes(host));
    const pem = createPublicKey({format: "jwk", key: {
        kty: "RSA",
        n: Buffer.from(endpoint.modulus, "hex").toString("base64url"),
        e: Buffer.from(endpoint.exponent, "hex").toString("base64url")
    }}).export({type: "pkcs1", format: "pem"});
    const fp = await addServerKey(pem);
    const rawFP = endpointText.match(/"fingerprint"\s*:\s*(\d+)/);
    assert.ok(rawFP);
    assert.equal(BigInt.asUintN(64, BigInt(fp.toString())), BigInt(rawFP[1]));
    const results = [];
    for (let sample = 0; sample < n; ++sample) {
        const logger = new Logger(process.env.BENCH_LOG ?? "none");
        const store = new MemorySession();
        store.setDC(2, host, port);
        const client = new TelegramClient(store, 1, "fixture", {connection: ConnectionTCPIntermediate, autoReconnect: false, baseLogger: logger});
        const sender = new Session(undefined, {dcId: 2, logger, client, retries: 1, autoReconnect: false, isMainSender: false});
        async function state() {
            const r = await sender.send(new Api.updates.GetState());
            assert.ok(r instanceof Api.updates.State);
            assert.deepEqual([r.pts, r.qts, r.date, r.seq, r.unreadCount], [12, 4, 1797000000, 5, 0]);
        }
        async function send(i) {
            const r = await sender.send(new Api.messages.SendMessage({peer: new Api.InputPeerSelf(), message, randomId: bigInt(i)}));
            assert.ok(r instanceof Api.UpdateShortSentMessage);
            assert.equal(r.id, i);
        }
        try {
            assert.ok(!sender.authKey.getKey());
            const conn = client._createConnection({id: 2, ipAddress: host, port});
            const start = process.hrtime.bigint();
            await sender.connect(conn);
            const handshake_ns = Number(process.hrtime.bigint() - start);
            assert.equal(sender.authKey.getKey().length, 256);
            if (workload === "ping") {
                const r = await sender.send(new Api.Ping({pingId: bigInt(1)}));
                assert.ok(r instanceof Api.Pong);
                assert.equal(r.pingId.toString(), "1");
            } else if (workload === "state") await state();
            else if (workload === "send") await send(1);
            else if (workload === "dialog") { await state(); await send(1); }
            else if (workload === "file") {
                const fileId = bigInt(randomInt(124, 2**47));
                const upload = async i => assert.equal(await sender.send(new Api.upload.SaveFilePart({fileId, filePart: i, bytes: fileParts[i]})), true);
                for (const offset of [0,4]) await Promise.all([offset,offset+1,offset+2,offset+3].map(upload));
            }
            else if (workload === "upload") {
                const r = await sender.send(new Api.upload.SaveFilePart({fileId: bigInt(123), filePart: 0, bytes: part}));
                assert.equal(r, true);
            } else if (workload === "batch") await Promise.all([state(), ...[1, 2, 3, 4].map(send)]);
            else throw new Error("unsupported workload: " + workload);
            results.push({handshake_ns, ready_ns: Number(process.hrtime.bigint() - start), crypto: "native", calls: ({batch:5, dialog:2, file:8})[workload] ?? 1});
        } finally {
            await sender.disconnect();
            await client.destroy();
        }
    }
    console.log(JSON.stringify(results));
}

const watchdog = setTimeout(() => {console.error("benchmark fixture timeout"); process.exit(1);}, 120000);
bench(process.argv[2], process.argv[3], Number(process.argv[4])).catch(error => {console.error(error);process.exitCode = 1;}).finally(() => clearTimeout(watchdog));
