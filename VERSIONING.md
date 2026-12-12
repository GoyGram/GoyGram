# GoyGram versioning

Since 1.0.0, GoyGram uses [Intended Effort Versioning (EffVer)](https://effver.org/). A version tells existing users how much work we expect an upgrade to take, not whether a release contains a feature or a fix.

| Part | Expected upgrade effort | Example |
| --- | --- | --- |
| **Macro** (`X.0.0`) | Plan a migration. | An old session format is retired and needs to be converted before upgrading. |
| **Meso** (`x.Y.0`) | Expect a small, localized change. | A custom adapter needs to implement one new method. |
| **Micro** (`x.y.Z`) | No changes are expected beyond updating the dependency and running your normal checks. | An optional feature or a fix that leaves existing usage unchanged. |

We choose the bump based on the most significant adoption work we expect in the release, including changes to public imports, configuration, stored data, and deployment requirements. When we are unsure, we round up rather than surprise users. Recent releases and their upgrade instructions are in [GitHub Releases](https://github.com/GoyGram/GoyGram/releases).

The 0.x versions were beta releases. Their numbers are not reinterpreted as EffVer. Version 1.0.0 is the first release under this policy.
