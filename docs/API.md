# Public API reference

This document describes the public surface of `adaptive_engine` as implemented
in source. It does not invent fields or behavior. Host wiring, authority
semantics, and wire-format rules live in [INTEGRATION.md](INTEGRATION.md).
Runnable fixtures and the stub host live in [`examples/`](../examples/).

Units used below:

| Unit | Meaning | Example |
| --- | --- | --- |
| FRACTION | decimal fraction of notional or price | `0.015` = 1.5% |
| PERCENT | percent number | `1.5` = 1.5% |
| PRICE | quote-currency price | `100.25` |
| COUNT | integer-like count | `3` |
| BPS | basis points | `5` = 0.05% |
| INDEX | oscillator points | RSI `0..100` |

Validators in `contracts` never raise. Runtime modules keep their existing
failure modes (fail closed, fail open, refuse, or `RECONCILIATION_REQUIRED`).

## Package: `adaptive_engine`

`adaptive_engine.__version__` is the package version string. It must match
`version` in `pyproject.toml`.

The package exports the six modules below. Import them explicitly:

```py
from adaptive_engine import contracts, entry, gate, params, trailing, tuner
```

## `adaptive_engine.params`

Parameter document authority: hard bounds, clipping, fingerprints, and strict
`params.json` loading. Tunables are unitless float knobs. Money math elsewhere
uses `Decimal`.

### Constants

| Name | Value / shape | Meaning |
| --- | --- | --- |
| `SCHEMA_VERSION` | `1` | Params document schema version |
| `MIN_REWARD_RISK` | `Decimal("1.3")` | Committed reward:risk floor |
| `PARAM_SPEC` | `name -> (hard_min, hard_max, proposal_step)` | Hard bounds |
| `DEFAULTS` | `name -> float` | Default values inside those bounds |
| `ENTRY_KEYS` | `{"value", "min", "max", "step"}` | Required keys of one param entry |
| `TOP_KEYS` | schema/document keys | Required top-level `params.json` keys |
| `PARAMS_RELATIVE` | `params/params.json` | Conventional relative path |

`PARAM_SPEC` keys: `ema_fast`, `ema_slow`, `rsi_period`, `rsi_oversold`,
`zscore_entry`, `zscore_meanrev`, `vote_trend_weight`, `vote_momentum_weight`,
`vol_scale`, `target_return`, `trailing_atr_mult`, `veto_bearish_block`,
`sl_pct`, `atr_exits_enabled`, `sl_atr_mult`, `tp_atr_mult`,
`fee_floor_guard_enabled`, `fee_gate_enabled`, `vol_gate_enabled`,
`adaptive_tuner_enabled`, `adapt_loss_streak`, `adapt_sl_widen`,
`adapt_tp_tighten`, `adapt_min_eval_trades`, `adapt_min_baseline_trades`.

`target_return`, `sl_pct`, `adapt_sl_widen`, and `adapt_tp_tighten` are
FRACTIONS. See [INTEGRATION.md](INTEGRATION.md) for host-owned vs
engine-enforced keys.

### Functions

#### `to_decimal(value) -> Decimal`

Strict finite `Decimal` from a JSON-ish number or string. Raises `ValueError`
for bool, `None`, non-numeric, or non-finite input.

#### `canonical_text(value) -> str`

Deterministic canonical text for one parameter value.

#### `fingerprint(values) -> str`

Stable sha256 hex digest over the canonical values of every `PARAM_SPEC` key.

#### `validate_values(values) -> list[str]`

Return problem strings for a parameter mapping. Empty list means valid.
Unknown keys, missing keys, non-finite values, and out-of-bounds values are
reported. Does not raise on a non-object (`["params are not an object"]`).

#### `clip_values(values) -> tuple[dict, list[str]]`

Clip known numeric values into hard bounds. Returns `(clipped, clipped_names)`.
Never invents a value and never widens a bound. Non-numeric or unknown entries
are left untouched.

#### `as_floats(values) -> dict[str, float]`

Return every spec key as a float. Raises `ValueError` if `validate_values`
reports any problem.

#### `render_document(values, updated_at, best_known=None, history=None) -> dict`

Build a schema-versioned params document ready for `json.dump`. Raises
`ValueError` when `values` fail `as_floats`.

#### `load_params_file(path) -> dict`

Read and strictly validate `params.json`. Returns
`{"status", "values", "fingerprint", "problems"}`. Missing file, malformed
JSON, wrong schema, missing fields, non-finite or out-of-bounds values, or
bounds that disagree with this module all yield `status: "fail"` without
raising and without rewriting the file. Success is `status: "ok"`.

## `adaptive_engine.tuner`

Loss-streak adaptation bounded by an anchor, with a fee floor and an
auto-reverting falsifier. Writes params and ledger files. Does not place
orders.

### Constants

| Name | Value | Meaning |
| --- | --- | --- |
| `FALLBACK_MAKER_FEE` | `Decimal("0.0040")` | Declared fallback fee per side (FRACTION) |
| `FEE_FLOOR_MARGIN` | `Decimal("0.005")` | Extra FRACTION above round-trip fees |
| `RR_TARGET_RATIO` | `MIN_REWARD_RISK` | Reward:risk floor |
| `MAX_CUMULATIVE_SL_DRIFT` | `Decimal("1.5")` | Max stop / drift-anchor ratio |
| `DESCRIPTION` | CLI description string | Used by `main` |

Default paths resolve lazily from `ADAPTIVE_ENGINE_HOME` or the working
directory: `params/params.json`, `params/operator_inputs.json`,
`ledgers/autoadapt`.

### Functions

#### `load_maker_fee(path=None) -> Decimal`

Assumed maker fee per side (FRACTION). Missing or malformed files return
`FALLBACK_MAKER_FEE`, never zero.

#### `load_guard_fee(path=None) -> Decimal`

Worse (larger) of declared maker/taker fees per side. Missing or malformed
data falls back to `FALLBACK_MAKER_FEE`.

#### `load_outcomes(path) -> list[Decimal]`

Normalize an outcomes file to gross FRACTIONS, oldest first. Accepted record
shapes: `{"gross_fraction": x}` or `{"gross_usdc": x, "notional": y}` with
`notional > 0`. Raises `ValueError` if the file is not a list, a record is not
an object, a required number is unusable, or `notional <= 0`.

#### `net_fractions(fractions, maker_fee) -> list[Decimal]`

Subtract `2 * maker_fee` from each gross FRACTION.

#### `window_stats(fractions, maker_fee) -> dict`

Return `n` (COUNT), `mean_gross_fraction`, `mean_net_fraction` (FRACTION
strings), and `losses` (COUNT of net fractions `< 0`). Empty windows divide
by zero; callers must not pass an empty list.

#### `do_adapt(tag, outcomes_path, now, params_path=None, ledger_dir=None, atr_pct=None, assume_fee_floor_pass=False, maker_fee_path=None, guard_fee_path=None) -> dict`

Adapt on a loss streak. `now` is an injected timestamp string. `atr_pct` is
the entry ATR as a FRACTION of price (ATR exit mode). Returns a status dict.
Notable statuses: `adapted`, `disabled`, `error`, `rejected_pending_exists`,
`insufficient_outcomes`, `no_adaptation`, `rejected_reward_risk`,
`rejected_fee_floor`, `rejected_fee_floor_unmeasured`,
`rejected_cumulative_drift`, `saturated`, `insufficient_baseline`.

The fee-floor guard is always on for adaptations. ATR mode refuses when
`atr_pct` is missing unless `assume_fee_floor_pass=True`.

#### `do_evaluate(tag, outcomes_path, now, params_path=None, ledger_dir=None, maker_fee_path=None) -> dict`

Judge a pending adaptation on outcomes that arrived after it. Statuses:
`kept`, `reverted`, `pending_more_evidence`, `nothing_pending`,
`stale_pending_entry`, `error`. Worse post-change mean net than the recorded
baseline auto-reverts.

#### `main(argv=None) -> int`

CLI entry point. Requires `--outcomes` and either `--adapt` or `--evaluate`.
Optional: `--tag`, `--now`, `--params`, `--ledger-dir`, `--atr-pct`,
`--assume-fee-floor-pass`. Prints a JSON report. Returns `0` unless status is
`error` or `--atr-pct` is invalid (`2`).

```sh
python -m adaptive_engine.tuner --help
```

## `adaptive_engine.gate`

Default-off runtime veto over caller-supplied indicators. It can narrow
admission and never widen it.

### Constants

| Name | Value | Meaning |
| --- | --- | --- |
| `BB_SIGMA_DIVISOR` | `4.0` | Bollinger width spans 4 sigma |
| `TREND_WEIGHT_DEFAULT` | `1.0` | Unused default; live weights come from params |
| `MOMENTUM_WEIGHT_DEFAULT` | `1.0` | Unused default; live weights come from params |
| `VOTE_THRESHOLD` | `2` | Affirmative votes required to keep admission |
| `RR_TARGET_RATIO` | `1.3` | ATR target floor vs stop multiple |
| `FEE_FLOOR_MARGIN` | `0.005` | FRACTION margin above round-trip fees |
| `FALLBACK_FEE_PER_SIDE` | `0.0040` | Fallback fee FRACTION |

### Functions

#### `engine_enabled() -> bool`

True only when `EXP_ENGINE_ENABLED` is the exact text `true`
(case-insensitive, stripped).

#### `indicator_votes(report, params) -> dict | None`

Derive `trend` / `momentum` / `meanrev` votes from `report["raw_indicators"]`.
Returns `None` when evidence is missing, so the caller treats it as no engine
opinion. `atr_pct` is PERCENT; the returned `atr_fraction` is a FRACTION.
Prices and MACD are PRICE units. RSI is INDEX points.

#### `review_candidate(report, params_path=None, enabled=None, fee_path=None) -> tuple[bool, str | None]`

Return `(allowed, incident)` for one already-gated candidate. Gate off, or
`enabled=False`, returns `(True, None)` without loading params. Invalid params
return `(True, incident_string)` and preserve baseline admission. A positive
veto returns `(False, detail)`. The gate never approves a candidate the host
already rejected.

## `adaptive_engine.entry`

Deterministic opening-BUY admissibility. SELL/HOLD are out of scope. Missing
or malformed required evidence blocks a BUY.

### Constants

| Name | Value | Meaning |
| --- | --- | --- |
| `ENTRY_POLICY_SCHEMA_VERSION` | `3` | Verdict schema version |
| `ENTRY_POLICY_NAME` | `"closed-4h-regime-entry-v3"` | Policy identity |
| `REQUIRED_TIMEFRAMES` | `("15m", "1h", "4h")` | Required `per_tf` keys |
| `OVERSOLD_RSI_EXCLUSIVE_MAX` | `Decimal("50")` | RSI INDEX exclusive max for oversold bounce |
| `NEAR_LOWER_BAND_MULT` | `Decimal("1.05")` | Price vs lower band multiple |
| `CONTINUATION_MIN_HIGHER_CLOSES` | `1` | COUNT |
| `MIN_RISK_REWARD` | `Decimal("1.3")` | take/stop floor |
| `SHADOW_DEFAULT_STOP_LOSS_PCT` | `Decimal("2.0")` | Shadow PERCENT default |
| `SHADOW_DEFAULT_TAKE_PROFIT_PCT` | `Decimal("4.0")` | Shadow PERCENT default |
| `SHADOW_AUTHORITY` | `"entry_policy_shadow_observe_only"` | Shadow authority tag |

### Functions

#### `classify_closed_4h_regime(per_tf) -> dict`

Classify last-closed 4h `bias`. Returns `regime`, `blocks_long`, and
`reason_code`. `BULLISH`/`NEUTRAL` do not block; `BEARISH` and unavailable
evidence block.

#### `evaluate_entry_policy(analyst_report, decision=None) -> dict`

Return the deterministic verdict for one proposed opening BUY. `decision`
supplies `stop_loss_pct` and `take_profit_pct` as PERCENT of entry.
`raw_indicators.atr_pct` and `recent_48_candle_range_pct` are PERCENT.
`status` is `ELIGIBLE` or `BLOCKED`. JSON-serializable.

#### `build_entry_policy_shadow(analyst_report, decision=None) -> dict`

Observational keep-list shadow. Missing stop/take default to the shadow
PERCENT constants. Does not rewrite the live decision.

#### `enforce_entry_policy(decision, analyst_report) -> dict`

If `action` is not `BUY`, return a copy unchanged. Otherwise attach
`entry_policy` and, when ineligible, rewrite the BUY to `HOLD` with
`confidence="LOW"`, `setup_quality="C"`, `trade_size_usd=0`. Never promotes a
blocked decision.

## `adaptive_engine.trailing`

Pure trailing take-profit decision. No I/O, no quantization, no broker calls.

### Constants

| Name | Value | Meaning |
| --- | --- | --- |
| `TRAIL_CALCULATION` | `"peak_price_percent_v1"` | Only supported calculation |
| `DEFAULT_POLICY` | see below | Merged under caller policy |
| `STATUS_IDLE` / `ARMED` / `RATCHET` / `EXIT` / `RECONCILIATION_REQUIRED` | status strings | Returned `status` |
| `SOURCE_PULLBACK` / `SOURCE_FEE_FLOOR` / `SOURCE_STATE_HIGHEST_TRAIL` | source tags | Appended to reason codes |

`DEFAULT_POLICY`: `calculation=peak_price_percent_v1`, `activation_pct=3.0`
(PERCENT), `pullback_pct=0.6` (PERCENT), `fee_floor_pct=2.3` (PERCENT),
`min_increment_bps=5` (BPS).

### `plan_trail(*, entry_price=None, peak_price=None, current_price=None, policy=None, state=None) -> dict`

Keyword-only. Prices are PRICE units and must be finite and `> 0`. `policy`
may be `None` or a partial dict merged over `DEFAULT_POLICY`. `state` may
carry `highest_trail` (PRICE decimal string/number) and informational
`armed`.

Returns exactly: `status`, `trail_price`, `peak_price`, `reason`,
`activation_pct`, `pullback_pct`. `trail_price` is a decimal string or
`None`. `peak_price` is the candidate peak string, or `""` when no peak could
be derived.

Bad data never raises and never invents a price: it returns
`RECONCILIATION_REQUIRED` with a specific reason (`invalid_policy`,
`unsupported_calculation`, `activation_below_fee_floor`,
`invalid_entry_price`, `invalid_peak_price`, `invalid_current_price`,
`peak_below_entry`, `invalid_state_highest_trail`).

When `fee_floor_pct > 0`, activation must satisfy the same inequality as
`trailing._resolve_policy`: at the arming price, the pullback trail still
clears entry plus the fee floor.

## `adaptive_engine.contracts`

Additive schemas and non-raising validators for host-supplied dicts. Nothing
here changes runtime decisions in `entry`, `gate`, `tuner`, or `trailing`.

### Types and constants

`NumberLike` is `str | int | float | Decimal`.

TypedDicts: `PerTimeframeReport`, `EntryDecision`, `GateIndicators`,
`MultiTimeframeReport`, `AnalystReport`, `OutcomeRecord`, `TrailingPolicy`,
`TrailingState`, `TrailingResult`. Field units are documented on the classes
and in [INTEGRATION.md](INTEGRATION.md).

`DORMANT_HOST_OWNED_PARAMS`: `vol_gate_enabled`, `fee_gate_enabled`,
`veto_bearish_block`, `vol_scale`, `trailing_atr_mult`.

### Unit helpers

#### `pct_to_fraction(value) -> Decimal`

PERCENT (`1.5`) to FRACTION (`0.015`).

#### `fraction_to_pct(value) -> Decimal`

FRACTION (`0.015`) to PERCENT (`1.5`).

### Validators

All validators return `list[str]`. Empty means valid. They never raise.

#### `validate_analyst_report(report) -> list[str]`

Validate fields read by `entry.py`, including shared `raw_indicators`. Optional
example-bundled `decision` is checked when present.

#### `validate_gate_report(report) -> list[str]`

Require `raw_indicators` numeric fields read by `gate.indicator_votes`.
`atr_pct` is PERCENT and must be `> 0`. `current_price` must be `> 0`.
Flags ambiguous `atr_fraction` / top-level ATR keys.

#### `validate_outcome_record(record) -> list[str]`

Require a finite `gross_fraction` (FRACTION), or finite `gross_usdc` plus
finite `notional` with `notional > 0`. Extra keys are accepted and ignored.
If `gross_fraction` is present, that path is used (same preference as
`tuner.load_outcomes`).

#### `validate_outcomes(records) -> list[str]`

Require a list and validate each element. Errors are prefixed with
`outcome {index}:`. An empty list is valid.

#### `validate_trailing_policy(policy) -> list[str]`

`None` or a partial dict merges over `DEFAULT_POLICY`. Checks
`calculation == peak_price_percent_v1`, `activation_pct > 0`,
`pullback_pct > 0`, `fee_floor_pct >= 0`, `min_increment_bps >= 0`, and the
activation-vs-fee-floor rule when `fee_floor_pct > 0` (including
`pullback_pct < 100`, which makes that inequality well-defined).

#### `validate_trailing_state(state) -> list[str]`

Require an object. `highest_trail` may be absent, blank, or `None`, or a
finite positive decimal string/number. `armed`, if present, must be `bool`.

## See also

- Host integration: [INTEGRATION.md](INTEGRATION.md)
- Repository scope: [GOAL.md](GOAL.md)
- Examples and stub host: [`examples/`](../examples/)
- Install and test commands: [README.md](../README.md)
