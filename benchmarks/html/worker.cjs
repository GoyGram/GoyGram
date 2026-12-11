const fs = require("node:fs");
const { pathToFileURL } = require("node:url");
const { isDeepStrictEqual } = require("node:util");

function normalize(text, entities) {
  const rows = entities.map(e => {
    const kind = (e.className || e._).replace(/^messageentity/i, "").toLowerCase();
    const row = { kind, offset: e.offset, length: e.length };
    for (const key of ["url", "language", "document_id"])
      if (e[key] !== undefined) row[key] = e[key];
    return row;
  });
  rows.sort((a, b) => a.offset - b.offset || a.length - b.length || a.kind.localeCompare(b.kind)
    || (a.url || "").localeCompare(b.url || ""));
  return { text, entities: rows };
}

async function main() {
  const impl = process.argv[2];
  let parse, name, version, adapt;
  if (impl === "mtcute") {
    const entry = require.resolve("@mtcute/html-parser");
    const { thtml } = await import(pathToFileURL(entry.replace(/\.cjs$/, ".js")).href);
    parse = thtml;
    name = "mtcute HTML";
    version = require(require("node:path").join(require("node:path").dirname(entry), "package.json")).version;
    adapt = value => normalize(value.text, value.entities || []);
  } else if (impl === "teleproto") {
    const { HTMLParser } = require("teleproto/extensions/html");
    parse = HTMLParser.parse.bind(HTMLParser);
    name = "Teleproto";
    version = require("teleproto/package.json").version;
    adapt = value => normalize(...value);
  } else {
    throw new Error("unsupported implementation");
  }
  const rows = [];
  for (const entry of JSON.parse(fs.readFileSync(0,"utf8"))) {
    const observed = adapt(parse(entry.html));
    const result = [];
    let observedSink;
    for (let repeat = 0; repeat < (isDeepStrictEqual(observed, entry.expected) ? entry.repeats : 0); repeat++) {
      const start = process.hrtime.bigint();
      for (let i = 0; i < entry.iterations; i++) observedSink = parse(entry.html);
      result.push(Number(process.hrtime.bigint() - start) / entry.iterations);
    }
    if (result.length > 0 && !observedSink) throw new Error("missing parser result");
    rows.push({case: entry.case, library: name + " " + version, language: "TypeScript", samples_ns: result, observed});
  }
  process.stdout.write(JSON.stringify(rows));
}
main().catch(e => { console.error(e); process.exit(1); });
