<img src="hgkda/harness-plugin/assets/logo.svg" alt="HG-KDA" width="64" height="64">

# HG-KDA · 通用算子优化平台

HG-KDA is a general operator optimization platform, skill, and plugin. It connects
paired hardware profiling, white-box simulator analysis, source/IR inspection, and
full operator evaluation across supported backends. This repository
(`Ascend-Optimization`) also ships the Ascend operator deliveries and their
bound evidence; the platform supports optimization runs on Ascend NPU, NVIDIA GPU,
and Hygon DCU, including native device execution on a remote SSH server.

| Directory | Purpose | Start here |
| --- | --- | --- |
| `hgkda/` | Installable diagnostics, runtime adapters, and agent skill | [Package guide](hgkda/README.md) |
| `operators/` | Delivered versions, contracts, checks, and bound evidence | [Delivery guide](operators/README.md) |
| `development/` | Software tests, engineering tools, research, and historical records | [Developer guide](development/README.md) |

```sh
python -m pip install ./hgkda
python -m hgkda doctor
python -m hgkda.runtime --help
```

The public package and selected deliveries work without `development/`.
Keep credentials, environments, caches, logs, and active runs outside the repository.

The main delivery index records **26 accepted operators out of 30**, plus nine
earlier historical operators. Engineering cleanup does not change scores, contracts,
or candidate identities. Research reports and frozen experiments are intentionally
absent from this branch; their bytes remain in repository history.

See [architecture](development/docs/architecture.md),
[language policy](development/docs/language-policy.md), and [maintenance rules](AGENTS.md).
Hardware-statistics spreadsheets are indexed under [development/data](development/data/README.md).
