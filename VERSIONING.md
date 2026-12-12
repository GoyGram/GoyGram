# GoyGram versioning

Since 1.0.0, GoyGram uses [Intended Effort Versioning (EffVer)](https://effver.org/). A version tells existing users how much work we expect an upgrade to take, not whether a release contains a feature or a fix.

| Part | Expected upgrade effort | Example |
| --- | --- | --- |
| **Macro** (`X.0.0`) | Plan a migration. | An old session format is retired and needs to be converted before upgrading. |
| **Meso** (`x.Y.0`) | Expect a small, localized change. | A custom adapter needs to implement one new method. |
| **Micro** (`x.y.Z`) | No changes are expected beyond updating the dependency and running your normal checks. | An optional feature or a fix that leaves existing usage unchanged. |

We choose the bump based on the most significant adoption work we expect in the release, including changes to public imports, configuration, stored data, and deployment requirements. When we are unsure, we round up rather than surprise users. Every Macro and Meso release records notable user-facing changes and any upgrade steps in [CHANGELOG.md](CHANGELOG.md). Micro releases record their fixes or additions there too. The annotated tag and GitHub release carry the same notes.

The 0.x versions were beta releases. Their numbers are not reinterpreted as EffVer. Version 1.0.0 is the first release under this policy.

The version is set in `ext_rust/Cargo.toml`. Update it there and refresh `Cargo.lock`; Maturin derives the Python package version from the same manifest. The publish workflow checks the tag and distribution versions before upload.
