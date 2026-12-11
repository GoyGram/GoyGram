const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { IGE } = require("teleproto/crypto/IGE");

const key = Buffer.from(Array.from({length: 32}, (_, i) => i));
const iv = Buffer.from(Array.from({length: 32}, (_, i) => 32 + i));
const cipher = new IGE(key, iv);
const rows = [];
let sink;

for (const size of [256, 4096, 65536]) {
    const p = Buffer.alloc(size);
    for (let i = 0; i < size; i++) p[i] = i % 256;
    const encoded = Buffer.from(cipher.encryptIge(p));
    assert.deepEqual(Buffer.from(cipher.decryptIge(encoded)), p);
    const hash = createHash("sha256").update(encoded).digest("hex");
    for (const [operation, fn] of [["encrypt", () => cipher.encryptIge(p)], ["decrypt", () => cipher.decryptIge(encoded)]]) {
        const iterations = 2000, samples = [];
        for (let r = 0; r < 7; r++) {
            const start = process.hrtime.bigint();
            for (let i = 0; i < iterations; i++) sink = fn();
            samples.push(Number(process.hrtime.bigint() - start) / iterations);
        }
        assert.ok(sink);
        rows.push({implementation: `Teleproto / ${IGE.backend()} reused key`, language: "TypeScript", version: "1.236.0",
            operation, bytes: size, iterations, ciphertext_sha256: hash,
            ns_per_op: samples, median_ns: [...samples].sort((a,b) => a-b)[3]});
    }
}
cipher.dispose();
console.log(JSON.stringify(rows));
