# Rook integration prototype

An isolated, optional Rook plugin that asks Hearthcore Oracle read-only questions. Nothing in Hearthcore imports it; Hearthcore does not need Rook.

- `hearthcore-oracle/` is the plugin folder (copy to `~/.config/rook/plugins/hearthcore-oracle/`).
- `demo.py` runs the six sample questions (`--stub` for offline canned answers).
- Tests: `python3 -m unittest tests.test_oracle_rook_plugin`.
- Design, safety review and Mac handoff: `docs/oracle/ROOK_INTEGRATION.md`. Research: `docs/oracle/RESEARCH_DOSSIER.md`.

Synthetic data only. Do not point it at live databases or child records.
