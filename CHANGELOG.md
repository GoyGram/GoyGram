# Changelog

## [1.0.0](https://github.com/GoyGram/GoyGram/releases/tag/v1.0.0) · Macro

GoyGram is out of beta! Bot API and MTProto still share one Python application, one set of handlers, and one Rust core. This release clears out the beta-era shims and makes the code you depend on easier to navigate.

We now use [EffVer](https://effver.org/). The version number tells you how much work we expect the upgrade to take. See the [versioning policy](https://github.com/GoyGram/GoyGram/blob/v1.0.0/VERSIONING.md) and [changelog](https://github.com/GoyGram/GoyGram/blob/v1.0.0/CHANGELOG.md).

### What's new since 0.8.42

- Editor hints show typed responses and documentation for both snake_case and camelCase. The low-level request methods stay dynamic. Run `python -m goygram.stubgen` to refresh the stubs, or use `--offline` with local schema inputs.
- The client, filters, login, and message formatting are split into smaller modules. In the Rust core, loading the TL schema, encoding requests, and decoding replies now have separate homes.
- Bot API update normalization and MTProto cursor persistence are easier to follow. SQLite state merges remain atomic. The Python and Rust builds use one version source. Ruff and mypy now run in CI alongside strict basedpyright.
- Bot API and MTProto still run together. Stars, stories, `chunk_text`, `parse_entities_html`, and importing third-party SQLite `.session` files are still supported.

### Before upgrading

- **Vaults:** This release reads GGV3 only. If you use an older GoyGram Vault, keep a backup, open it with 0.8.42 using the original key or host, and save it to a **new** Vault before upgrading. Do not overwrite the only copy.
- **Custom FSM storage:** Implement `merge_state` on custom async backends. The built-in SQLite backend already implements it. Flows no longer auto-migrate records from the old, unnamespaced layout; current namespaced data still works.
- **Removed beta APIs:** Use the generated types in `goygram.telegram` instead of the old `goygram.api.types` classes. Remove imports from `goygram.tl`. For MTProto member iteration use `iter_participants` instead of `iter_members`. Use Telegram's direct API for dice if needed. The general-purpose helpers `human_size`, `human_duration`, `progress_bar`, `code_block`, `plural_ru`, and `json_dumps` are no longer part of GoyGram.
- **Python:** 3.13 or newer, unchanged.

```sh
python -m pip install --upgrade goygram==1.0.0
```
