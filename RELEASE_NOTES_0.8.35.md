## Changes since 0.8.32

- Faster MTProto requests on existing connections. Rust now handles more packet work, and RPC replies can resume without waiting behind update dispatch.
- Fixed cleanup after timeouts and failed writes, and stopped repeated data-center redirects from hanging requests.
- Fixed HTML formatting and splitting around custom emoji, expandable quotes, code blocks, line breaks, and Unicode offsets. Numeric mentions keep their text if the user cannot be resolved.
- Fixed uploads of large files and unknown-length streams. Progress counts bytes the server has accepted. Invalid chunk sizes and empty files are rejected early.
- Fixed album captions and a race that could miss fast replies in `ask()`. A polling conflict no longer deletes an existing webhook.
- Expanded the benchmark suite and added repeatable runs with raw timings, English charts, and clear notes about what each comparison measures.
