const fs = require("node:fs");

function resident() {
    return Number(fs.readFileSync("/proc/self/statm", "utf8").split(" ")[1]);
}

const before = resident();
const start = process.hrtime.bigint();
require(process.argv[2]);
const elapsed = Number(process.hrtime.bigint() - start);
console.log(JSON.stringify([elapsed, before, resident()]));
