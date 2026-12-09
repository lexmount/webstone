# Data production ownership

Internal benchmark production is maintained separately. Webstone remains usable
without access to internal production tooling: it owns public evaluation,
input loading, source verification needed during execution, exact dataset
pinning, reports and community dataset proposals.

The standalone offline Web Fetch dataset assembly script and expert replay
repair command are no longer part of this repository. Internal users should use
the maintained production tooling and its private documentation. Public replay,
qualification and frozen-input execution remain in Webstone.

Public benchmark definitions and redistributable references continue to live
in reviewed Hugging Face datasets. `webstone datasets propose` submits community
contributions through the shared PR-only publisher. A subsequent Webstone PR
adopts an exact reviewed commit. No publisher may merge a dataset PR.

This change does not erase public Git history or revoke existing licenses.
Compiler sources named by `src/harness/benchmarks/code-migration.json` remain
available for verification. Runtime reference capture/freeze, dataset preparation,
seed extraction, promotion and public trace ingestion retain their public
contracts because current evaluation and reproduction call them. Webstone has
no import or installation dependency on internal production tooling.
