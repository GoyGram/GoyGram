# Bot API loopback benchmark

The standalone Rust runner hosts the HTTP fixture, runs adapters, verifies the request and reply for each sample, and writes the shared result format. Only SDK calls and timing live in the adapters, in their SDK’s own language.

Build with `cargo build --release --locked`. Run `target/release/goygram-bench-bot-api CONFIG.json`, with command paths relative to the working directory or absolute. For example, with the pinned Python and npm packages installed and the optional Go/Rust adapters built:

```json
{
  "output": "benchmarks/results/botapi.json",
  "repeats": 5,
  "requests": 30,
  "adapters": [
    {"name": "GoyGram", "command": ["/path/to/venv/bin/python", "benchmarks/botapi/worker.py", "GoyGram"]},
    {"name": "aiogram", "command": ["/path/to/venv/bin/python", "benchmarks/botapi/worker.py", "aiogram"]},
    {"name": "python-telegram-bot", "command": ["/path/to/venv/bin/python", "benchmarks/botapi/worker.py", "python-telegram-bot"]},
    {"name": "Telegraf", "command": ["node", "benchmarks/mtproto/botapi_node.cjs", "Telegraf"]},
    {"name": "grammY", "command": ["node", "benchmarks/mtproto/botapi_node.cjs", "grammY"]},
    {
      "name": "go-telegram/bot",
      "command": ["/path/to/go-botapi"],
      "cases": ["get-me", "send-ascii", "send-unicode", "send-long", "send-html-keyboard", "edit-keyboard", "answer-callback", "delete"]
    }
  ]
}
```

Use `cases` (at the top level) to run a smaller selection; `limit` takes the first N entries from the standard 29-scenario matrix. Optional `resume` reuses complete matching scenarios from the configured output checkpoint. The runner appends its ephemeral loopback URL to each adapter command and writes exactly one JSON request to its stdin. An adapter may enumerate eligible `cases` or configure an explicit `omit_response_paths` entry such as `get-me:supports_guest_queries` when its SDK doesn't expose that field. In every case the wire fixture and expected request are unchanged. Never omit relevant response fields simply to make a comparison pass.

The adapter process and the SDK connection are new for every sample. There are no preliminary HTTP requests; the fixture requires exactly the measured number of accepted requests. Timing starts before the first SDK call and does not include process startup, IPC, or teardown. The fixture checks specified wire inputs for every call, including UTF-16 entity lengths in the returned object; each adapter returns the decoded first response for verification. The optional fixed delay is per reply and is not a model of internet RTT or Telegram service time.


For the updates-50 cross-language cohort, set `"standard_token": true`, `"repeats": 15`, `"requests": 40`, and `"cases": ["updates-50"]`. Build the Rust adapter in `tgbot/` with `cargo build --release --locked` and the Go SDK adapter in `telego/` with `go build -trimpath -o telego-worker .`. Register their binaries alongside the GoyGram and aiogram Python workers. Set `PYTHONPATH` separately per GoyGram adapter when testing source variants; for installed packages select separate virtual environment interpreters instead. `standard_token` makes every adapter use the same synthetic Bot API token; use Python, tgbot, and Telego workers for that mode. For a clean equal network environment, run the fixture with all proxy variables unset and an isolated empty home directory. On Linux, `taskset -c CPU_NUMBER` pins the runner and its children together. No live API keys or requests are used.
