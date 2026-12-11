const crypto = require('node:crypto');
const key = Buffer.alloc(32);
const options = {authTagLength: 16};
function seal(nonce, plaintext) {
    const cipher = crypto.createCipheriv('aes-256-gcm', key, nonce, options);
    return Buffer.concat([cipher.update(plaintext), cipher.final(), cipher.getAuthTag()]);
}
function open(nonce, input) {
    const cipher = crypto.createDecipheriv('aes-256-gcm', key, nonce, options);
    cipher.setAuthTag(input.subarray(input.length - 16));
    return Buffer.concat([cipher.update(input.subarray(0, input.length - 16)), cipher.final()]);
}
const nonce = Buffer.alloc(12);
const empty = Buffer.alloc(16);
const known = seal(nonce, empty);
const expected = 'cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919';
if (known.toString('hex') !== expected || !open(nonce, known).equals(empty)) throw Error('AES-GCM known-answer check');
known[known.length-1] ^= 1;
let rejected = false;
try { open(nonce, known); } catch { rejected = true; }
if (!rejected) throw Error('AES-GCM accepted invalid tag');
const env = (key, fallback) => process.env[key] === undefined ? fallback : Number(process.env[key]);
const sizes = (process.env.BENCH_BYTES ?? '256,4096,65536').split(',').map(Number);
const samples = env('BENCH_SAMPLES', 5);
const results = [];
let sink = 0;
let sequence = 1;
for (const bytes of sizes) {
    const input = Buffer.alloc(bytes, 0x42);
    nonce.writeUInt32BE(0, 8);
    const encrypted = seal(nonce, input);
    const iterations = env('BENCH_ITERS', Math.max(32, Math.floor(1048576 / bytes)));
    for (const operation of ['encrypt', 'decrypt']) {
        const encrypt = operation === 'encrypt';
        function run(n) {
            for (let i = 0; i < n; i++) {
                nonce.writeUInt32BE(encrypt ? sequence++ : 0, 8);
                const out = encrypt ? seal(nonce, input) : open(nonce, encrypted);
                sink ^= out[0];
            }
        }
        run(Math.min(iterations, 100));
        const ns_per_op = [];
        for (let s = 0; s < samples; s++) {
            const start = process.hrtime.bigint();
            run(iterations);
            ns_per_op.push(Number(process.hrtime.bigint() - start) / iterations);
        }
        results.push({implementation:'node_crypto', mode:'fresh', operation, bytes, iterations, ns_per_op});
    }
}
console.log(JSON.stringify({results, sink}));
