const readline = require("node:readline");
const { pathToFileURL } = require("node:url");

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
  process.stdout.write(JSON.stringify({library: name + " " + version, language: "TypeScript", provenance: {version}}) + "\n");
  for await (const line of readline.createInterface({input:process.stdin, crlfDelay:Infinity})) {
    const entry = JSON.parse(line);
    let retained;
    const start = process.hrtime.bigint();
    for (let i = 0; i < entry.iterations; i++) retained = parse(entry.html);
    const elapsed = process.hrtime.bigint() - start;
    process.stdout.write(JSON.stringify({ns_per_call: Number(elapsed) / entry.iterations, observed: adapt(retained)}) + "\n");
  }
}
main().catch(e => { console.error(e); process.exit(1); });
