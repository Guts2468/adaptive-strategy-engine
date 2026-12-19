# Changelog

Notable changes to `adaptive-strategy-engine`. Versions follow SemVer-style
numbers; the project is pre-1.0 and wire formats change only with an explicit
migration note.

## [Unreleased]

### Added

- Public repository files: `LICENSE` (MIT), `CONTRIBUTING.md`, and
  `SECURITY.md`.
- `pyproject.toml` URLs, keywords, and classifiers for public consumption.
- Version-integrity test that `adaptive_engine.__version__` matches
  `pyproject.toml`, plus a CI packaging smoke check on Python 3.12.
- Public API reference [`docs/API.md`](docs/API.md) and README installation
  instructions (local/path and git URL; not a PyPI claim).
- Non-raising validators `validate_outcome_record`, `validate_outcomes`,
  `validate_trailing_policy`, and `validate_trailing_state`.
- README "Readiness and known limitations" section documenting verified scope,
  host-side prerequisites, and known pre-1.0 limitations.

### Fixed

- `adaptive_engine.__version__` synced to `0.2.0` (matching `pyproject.toml`).
- `trailing.plan_trail` now refuses `pullback_pct >= 100` when
  `fee_floor_pct > 0` as `RECONCILIATION_REQUIRED`/`invalid_policy` instead of
  letting `Decimal` raise on the fee-floor inequality.
- CI packaging smoke imports the extracted wheel from its own directory so a
  source checkout cannot shadow it.
- Modern SPDX license metadata (`license = "MIT"`, `license-files`) replaces
  the deprecated license table/classifier.

## [0.2.0] - 2026-12-16

### Added

- `adaptive_engine.contracts` with typed schemas for host-supplied dicts:
  `PerTimeframeReport`, `EntryDecision`, `GateIndicators`,
  `MultiTimeframeReport`, `AnalystReport`, `OutcomeRecord`, `TrailingPolicy`,
  `TrailingState`, and `TrailingResult`.
- Non-raising validators `validate_analyst_report` and
  `validate_gate_report`, plus `pct_to_fraction` / `fraction_to_pct` Decimal
  helpers and `DORMANT_HOST_OWNED_PARAMS`.
- Runnable `examples/stub_host.py` and starter fixtures (`params.json`,
  `operator_inputs.json`, `analyst_report.json`, `outcomes.json`).
- Integration guide `docs/INTEGRATION.md` (responsibilities, schemas,
  authority semantics, preconditions, trailing status handling, parameter
  ownership, versioning plan, contract decisions) and repository policy
  `docs/GOAL.md`.
- GitHub Actions CI workflow testing Python 3.10–3.14, tuner CLI help, and the
  stub-host smoke cycle.
- Tuner safety and injection repairs: injectable `maker_fee_path` /
  `guard_fee_path` / gate `fee_path`, gate `enabled=` override, lazy
  `ADAPTIVE_ENGINE_HOME` resolution (`_engine_home()`), fixed CLI defaults,
  percent-mode reward:risk refusal (`rejected_reward_risk`), pending-falsifier
  refusal (`rejected_pending_exists`), and `adapt_min_baseline_trades`.

### Changed

- `DEFAULTS["target_return"]` changed from `0.015` to `0.039` so shipped
  defaults satisfy the 1.3:1 reward:risk floor against default `sl_pct=0.03`.
- `adapt_min_baseline_trades` added with bounds `1–50` and default `5`;
  adaptations with fewer than 5 disjoint baseline outcomes now return
  `insufficient_baseline` instead of using a smaller baseline as evidence.
- Validation-only contract decisions: `sentiment` and
  `raw_indicators.atr_pct` (PERCENT) are canonical inputs; legacy
  `news_sentiment` and `order_book_tiebreaker` are tolerated context only;
  top-level/raw `atr_fraction` ambiguity is flagged; MACD fields are
  documented as price units; dormant host-owned params are documented and
  exported as `DORMANT_HOST_OWNED_PARAMS`. Existing runtime wire formats and
  parameter bounds/defaults are otherwise unchanged.

### Fixed

- `python3 -m adaptive_engine.tuner` no longer crashes with `NameError` from
  undefined CLI path globals; `--help` exits 0 and adapt→evaluate works with
  lazy defaults.
- Tuner and gate no longer freeze `ADAPTIVE_ENGINE_HOME` at import time.
- Fee files can be injected per call instead of always falling back to the
  default operator file.

### Tests

- 43 tests, stdlib only, fast and network-free
  (`python3 -B -m unittest discover -s tests`).

## [0.1.0] - 2026-12-01

- Initial extraction from `trade_system_exp_design`: `params`, `tuner`,
  `gate`, `entry`, and `trailing` modules with tests, no broker/data/signal
  layer.
