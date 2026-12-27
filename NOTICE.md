# Copyright and materials

Copyright © 2026 Bin Wu. VERA-DATA is developed by the **VERA AI** team. Nexus is the name of the governance engine. We thank **goya4140** for contributions to the runtime and integration work.

The [MIT + NO CLAUDE License 1.0](LICENSE) applies to the original VERA-DATA software and associated documentation. It contains restrictions, including an excluded-party clause. Read the full terms before use or redistribution. The SPDX expression used by this distribution is `LicenseRef-MITNC-1.0`. No rights in third-party material are granted by this notice.

## Included material

- **Apache ECharts 6.0.0**, © The Apache Software Foundation, is distributed unmodified in the web client under the Apache License 2.0. The original [license](src/nexus/web/vendor/LICENSE.echarts), [notice](src/nexus/web/vendor/NOTICE.echarts) and [package provenance and file hashes](src/nexus/web/vendor/echarts-origin.json) accompany it.
- The numerical trees in `nexus/algorithms/discovery_trees.json` are VERA AI's learned column rankers for discovery. The study used the LakeBench OpenData Join training split. The runtime substitutes local features when benchmark embeddings are absent. The file contains numerical model parameters, not the corpus or third-party embeddings.
- The desk inventory, visit records, table examples used for tests and generated workspaces are synthetic. They have no clinical or operational authority. The cover is a generated illustration. The diagrams document computations and aggregate measurements.
- The technical report and evaluation files present our analysis and cite the underlying studies and benchmark owners. They do not grant rights to upstream papers, datasets, prompts, model weights, scoring software or services. Obtain those items separately under their respective terms. The New York taxi example reports aggregates from NYC TLC public data. Download the input files directly from TLC. No trip records are bundled.
- The BIRD team’s [Dev 20251106 release](https://huggingface.co/datasets/birdsql/bird_sql_dev_20251106/tree/3c11fb193e5439b338e23677fa0aae11e8b85db9) is licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). The derived file [fixture-roles.json](docs/fixture-roles.json) aggregates counts from the football Match and Team tables and adds calculations under reversed roles. That data file retains CC BY-SA 4.0 and is excluded from the project software license. No match records, questions, or answers are distributed in it.

- [eICU-CRD Demo v2.0.1](https://doi.org/10.13026/4mxk-na84), A. Johnson, T. Pollard, O. Badawi and J. Raffa, PhysioNet, 2021, is available under the [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/). [The hospital study](docs/icu-stays.md), Figure 7 and [the accompanying counts](docs/icu-stays.json) contain information from this database. We joined unit stays to lab records, restricted the observation time and compared aggregation rules. The database and its individual records are not distributed here. The project software terms do not apply to the source database.

## Dependencies

The source and Python wheel declare dependencies, which are distributed by their respective maintainers. The Windows package also carries a Python runtime, packages and their own notices. Those components retain their original terms. The project license does not add restrictions to them. Consult the dependency inventory in the Windows archive for their versions, origins and license locations.

Names and marks belong to their respective owners. Comparisons describe specific experiments and imply no endorsement.
