# Configure benchmark workers

Build each Rust crate listed in the [benchmark README](../README.md). Copy these example JSON files and change executable and schema paths to match your environment. The Rust coordinator resolves `{fixture}`, `{endpoint}` and `{profile}` just before launching each worker. These placeholders are passed as single arguments, not evaluated by a shell.

Use the installed GoyGram release in an isolated Python environment, the pinned npm packages for JavaScript/TypeScript, and compiled Go or Rust SDK workers. The fixtures generate a local public identity and use loopback. Only the adapters invoke their libraries and time in-process calls. Do not replace real SDKs with stub adapters; a successful benchmark must check the requested operations, wire data and decoded results.

The Bot API runner excludes Go from the cases its public API cannot perform directly. The MTProto coordinator records failed attempts separately. A failed handshake is not replaced with a faster successful trial or assigned an artificial duration.
