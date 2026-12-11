const assert = require("node:assert/strict");
const fs = require("node:fs");
const { Api } = require("teleproto");
const { Reader } = require("teleproto/tl/binary/Reader");
const long = require("big-integer");

const suite = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const rows = [];
for (const [caseName, test] of Object.entries(suite)) {
    const source = Buffer.from(test.bytes, "hex");
    let fn;
    if (test.operation === "encode") {
        const q = test.constructor === "send"
            ? new Api.messages.SendMessage({peer: new Api.InputPeerSelf(), message: test.text, randomId: long(42)})
            : new Api.upload.SaveFilePart({fileId: long(123), filePart: 0, bytes: Buffer.from(test.payload, "hex")});
        fn = () => q.getBytes();
        assert.deepEqual(Buffer.from(fn()), source);
    } else {
        fn = () => new Reader(source).tgReadObject();
        const value = fn();
        assert.equal(value.pts, 17);
        assert.equal(test.constructor === "state" ? value.seq : value.id, 42);
        assert.deepEqual(Buffer.from(value.getBytes()), source);
    }
    const times = [];
    let sink;
    for (let i = 0; i < 7; i++) {
        const start = process.hrtime.bigint();
        for (let j = 0; j < test.iterations; j++) sink = fn();
        times.push(Number(process.hrtime.bigint() - start) / test.iterations);
    }
    assert.ok(sink);
    rows.push({case: caseName, library: "Teleproto 1.236.0", language: "TypeScript", samples_ns: times});
}
console.log(JSON.stringify(rows));
