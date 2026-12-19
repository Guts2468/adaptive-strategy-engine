# Integration guide

This repository is a pure decision library: every module takes caller-supplied
plain dicts and files. `adaptive_engine.contracts` makes those dict shapes
explicit with `TypedDict` schemas and non-raising validators. Nothing in the
contracts module changes runtime behavior; invalid reports are still handled
exactly as the existing modules handle them.

Public signatures, units, and failure behavior for every module are listed in
[API.md](API.md). Repository license, contribution, and security notes are in
[`LICENSE`](../LICENSE), [`CONTRIBUTING.md`](../CONTRIBUTING.md), and
[`SECURITY.md`](../SECURITY.md).

Run the runnable demo host from the repository root:

```bash
python3 examples/stub_host.py
```

It walks entry eligibility, the gate, trial trailing, outcome recording,
adaptation, and evaluation (keep and revert paths) in temporary directories.

## Host responsibilities checklist

The README's "Deliberately not included" list translates into these concrete
host capabilities:

- [ ] **Closed-candle indicator producer per timeframe.** Compute the
      per-timeframe summaries for `multi_timeframe.per_tf["15m"|"1h"|"4h"]`
      (trend/EMA labels, RSI, MACD histogram/previous/delta, price change
      percent, consecutive higher closes, lower Bollinger band) and the raw
      indicator dict used by entry reachability and gate votes.
- [ ] **News and order-book producers.** Supply the sentiment label read by
      entry (`sentiment`, string or `{"label": ...}`), plus any host-side
      news/order-book context. `news_sentiment` and
      `order_book_tiebreaker` are tolerated legacy context only;
      `entry.py` never reads either of them.
- [ ] **Broker adapter with position sizing and order lifecycle.** Entry only
      returns an admissibility verdict (`ELIGIBLE`/`BLOCKED`); it does not
      size or place orders. The host turns an allowed BUY into a sized order,
      owns account state, and handles fills/rejections.
- [ ] **Trailing watcher with persisted peak state and order
      replace/reconcile.** Persist `TrailingState` (`highest_trail`, `armed`)
      per position, call `trailing.plan_trail` with current/entry/peak prices,
      quantize the returned trail price to tick size, and replace or
      reconcile the resting SELL order on every status/reason (see table
      below).
- [ ] **Outcome recorder.** Append sorted per-trade outcome records to the
      outcomes stream (append-only, never reorder/regenerate), including
      post-adaptation outcomes after `tuner.do_adapt` records
      `outcomes_n_at_adapt`.
- [ ] **Strategy/signal kernel and offline evaluator.** Produce the analyst
      report and decision dict, and derive closed-candle per-timeframe raw
      indicators and outcomes from the host's candle database. This library
      does not call an LLM, read candles, or query a database.
- [ ] **Single writer for params/ledgers/outcomes.** Serialize mutations to
      `params.json`, the ledger directory, and the outcomes file. No file
      locking is provided by this library.

## Field-by-field schemas

Source of truth for the schemas and validators is
`adaptive_engine/contracts.py`. Units are deliberately called out because
lookalike names differ across modules.

### `PerTimeframeReport` — `multi_timeframe.per_tf[tf]`

Read by `entry.evaluate_entry_policy` / `entry.build_entry_policy_shadow`.

| Field | Type | Unit / meaning | Required in | Read at |
| --- | --- | --- | --- | --- |
| `bias` | string label | `BULLISH`, `NEUTRAL`, or `BEARISH`; closed 4h regime | 4h | `entry.py:89`, `entry.py:260` |
| `ema_trend` | string label | EMA alignment label (`BULLISH` etc.) | 15m, 1h, 4h | `entry.py:270`, `entry.py:344` |
| `rsi` | finite number | RSI index points 0–100 (not percent-change) | 1h | `entry.py:129`, `entry.py:143` |
| `macd_histogram` | finite number | MACD histogram in price units | 1h, 4h | `entry.py:130`, `entry.py:136` |
| `macd_histogram_previous` | finite number | Previous MACD histogram in price units | 1h | `entry.py:131`, `entry.py:153` |
| `macd_histogram_delta` | finite number | Histogram change in price units | 1h, 4h | `entry.py:132`, `entry.py:137` |
| `price_change_pct` | finite number | PERCENT price change (`1.0` = 1%) | 1h, 4h | `entry.py:133`, `entry.py:138` |
| `consecutive_higher_closes` | finite number | COUNT of consecutive higher closes | 1h | `entry.py:134`, `entry.py:175` |
| `bb_lower` | finite number | Lower Bollinger band in price units | 1h | `entry.py:113` (raw fallback `entry.py:115`) |

### `AnalystReport` — top-level analyst report

| Field | Type | Unit / meaning | Required | Read at |
| --- | --- | --- | --- | --- |
| `current_price` | finite number | Price units, > 0 for near-band logic | yes | `entry.py:112` |
| `sentiment` | string or `{"label": ...}` | Canonical label text; `BEARISH` blocks, `BULLISH` tiebreaks | yes | `entry.py:55-65` |
| `news_sentiment` | string or object | Legacy tolerated context; **never read** by entry.py | no | — |
| `order_book_tiebreaker` | any | Tolerated context; **never read** by entry.py; no runtime effect | no | — |
| `multi_timeframe` | object | Must contain `per_tf` with `15m`, `1h`, `4h` | yes | `entry.py:68-71`, `entry.py:254-275` |
| `raw_indicators` | `GateIndicators` object | Shared raw computation; entry reads `atr_pct`, `recent_48_candle_range_pct`, and `bb_lower` fallback | yes | `entry.py:110-115`, `entry.py:193-196` |
| `product_id` | string | Instrument id fallback for shadow output | no | `entry.py:378-379` |
| `decision` | `EntryDecision` object | Example-fixture bundle only; the API takes `decision` separately | no | — |

### `EntryDecision` — decision dict passed to entry

| Field | Type | Unit / meaning | Read / written |
| --- | --- | --- | --- |
| `action` | string label | Only `BUY` is policed; other actions pass through | read `entry.py:371`, `entry.py:407` |
| `product_id` | string | Instrument id | read `entry.py:378` |
| `stop_loss_pct` | finite number | PERCENT of entry price (`1.5` = 1.5%) | read `entry.py:197`, validated/reach `entry.py:220-231` |
| `take_profit_pct` | finite number | PERCENT of entry price (`3.0` = 3.0%) | read `entry.py:198`, validated/reach `entry.py:220-231` |
| `reasoning` | string | Appended to block reasoning | read `entry.py:415` |
| `confidence` | string | Set to `LOW` on block | written `entry.py:419` |
| `setup_quality` | string | Set to `C` on block | written `entry.py:420` |
| `trade_size_usd` | number | Set to `0` on block | written `entry.py:421` |
| `entry_policy` | verdict object | Attached by `enforce_entry_policy` | written `entry.py:411` |
| `entry_policy_blocked_action` | string | Set to `BUY` on block | written `entry.py:422` |

### `GateIndicators` — `report["raw_indicators"]`

| Field | Type | Unit / meaning | Read by gate at |
| --- | --- | --- | --- |
| `current_price` | finite number | Price units; must be > 0 | `gate.py:107` |
| `ema_fast` | finite number | Price units | `gate.py:108` |
| `ema_slow` | finite number | Price units | `gate.py:109` |
| `macd_histogram` | finite number | Price units | `gate.py:110` |
| `rsi` | finite number | Index points 0–100 | `gate.py:111` |
| `bb_upper` | finite number | Price units | `gate.py:112` |
| `bb_middle` | finite number | Price units | `gate.py:113` |
| `bb_lower` | finite number | Price units | `gate.py:114` |
| `atr_pct` | finite number | PERCENT of price; canonical ATR input; gate derives `atr_fraction` internally | `gate.py:147` |
| `recent_48_candle_range_pct` | finite number | PERCENT; read by entry, not gate | `entry.py:196` |
| `error` | string sentinel | If present, gate treats raw indicators as unavailable | `gate.py:104` |

`atr_fraction` is an internal derived vote key in `gate.indicator_votes`
(`gate.py:147`, `gate.py:269`), not a host input. Provide
`raw_indicators.atr_pct` (PERCENT); validators reject
`raw_indicators.atr_fraction` and top-level `atr_pct`/`atr_fraction` as
ambiguous.

### `OutcomeRecord` — element of the outcomes JSON list

Read by `tuner.load_outcomes` (`adaptive_engine/tuner.py:135`).
Validate one record with `contracts.validate_outcome_record` and a full
outcomes list with `contracts.validate_outcomes`. Both helpers are
non-raising and do not change tuner runtime behavior.

| Field | Type | Unit / meaning | Requirement |
| --- | --- | --- | --- |
| `gross_fraction` | finite number | FRACTION of notional (`0.012` = 1.2% gross) | one of this or `gross_usdc`+`notional` |
| `gross_usdc` | finite number | Quote-currency P&L amount | with `notional` |
| `notional` | finite number | Quote-currency notional; must be > 0 | with `gross_usdc` |
| `id`, `timestamp`, `symbol`, `regime` | scalar strings/values | Tolerated extras; accepted and ignored by tuner today | optional |

### `TrailingPolicy` — policy dict merged over `DEFAULT_POLICY`

Source: `adaptive_engine/trailing.py:48-57`, read at `trailing.py:122-128`.
Validate with `contracts.validate_trailing_policy`. Partial dicts and `None`
merge over `DEFAULT_POLICY`. The helper is non-raising and does not change
`plan_trail` runtime behavior; it also flags `pullback_pct >= 100` when
`fee_floor_pct > 0`, the same case `plan_trail` now refuses as
`invalid_policy`.

| Field | Type | Unit / meaning | Default |
| --- | --- | --- | --- |
| `calculation` | string | Must equal `peak_price_percent_v1` | `peak_price_percent_v1` |
| `activation_pct` | finite number | PERCENT above entry required to arm | `3.0` |
| `pullback_pct` | finite number | PERCENT below candidate peak for the trail | `0.6` |
| `fee_floor_pct` | finite number | PERCENT above entry; trail never goes below it | `2.3` |
| `min_increment_bps` | finite number | BASIS POINTS minimum improvement to reprice | `5` |

### `TrailingState` — persisted state for one position

Read by `trailing.plan_trail` at `trailing.py:231`.
Validate with `contracts.validate_trailing_state`. `highest_trail` may be
absent, blank, or `None`, or a finite positive decimal string/number.
`armed`, if present, must be a bool. The helper is non-raising.

| Field | Type | Unit / meaning | Behavior |
| --- | --- | --- | --- |
| `highest_trail` | decimal string | Previous ratchet floor in price units | Blank/None means no prior ratchet; invalid value returns `RECONCILIATION_REQUIRED` |
| `armed` | bool | Informational persisted flag | Not read by `plan_trail`; arming is derived from prices |

`plan_trail` returns `TrailingResult` with exactly `status`, `trail_price`,
`peak_price`, `reason`, `activation_pct`, `pullback_pct`
(`trailing.py:154-164`).

## Authority semantics

| Module | Failure mode | Authority | Practical consequence |
| --- | --- | --- | --- |
| `entry.evaluate_entry_policy` | Fail closed | Deterministic admissibility only; never sizes/places | Missing/malformed evidence or invalid exit reachability blocks a BUY (`enforce_entry_policy` rewrites it to HOLD). It never promotes a blocked decision. |
| `gate.review_candidate` | Fail open to baseline admission; veto-only | Default-off narrowing veto | Gate off or missing indicator evidence returns `(True, None)`; invalid/missing params returns `(True, incident_string)`; both preserve baseline admission. When on and evidence is valid, it can only return `False` to veto an already-gated candidate; it never approves. |
| `tuner.do_adapt` / `do_evaluate` | Refuse without evidence | Bounded adaptation + auto-revert | No disjoint baseline ≥ `adapt_min_baseline_trades`, pending falsifier, fee-floor breach, drift breach, or percent-mode RR breach refuses without changing params. Evaluation reverts when post-change mean net is below the recorded baseline. |
| `trailing.plan_trail` | Returns `RECONCILIATION_REQUIRED` on bad data | Decision only; no broker/state I/O | Host must reconcile prices/state/orders and must never invent a price or skip quantization. |

## Preconditions

- **`params.json` is single-writer.** No locking is provided. One process/owner
  must own reads-modifies-writes of the parameter document; concurrent tuner
  writes can lose updates or produce mixed history.
- **Outcomes file is append-only.** Never reorder, rewrite, or regenerate
  historical records. The tuner slices positionally (`outcomes_n_at_adapt`
  and the trigger streak); any reordering invalidates the recorded baseline
  and post-change window.
- **Net outcomes are judged at the assumed maker fee.** `tuner` subtracts
  `2 * maker_fee_per_side` for net window statistics, so taker-executing hosts
  get conservative-biased verdicts; declare fees honestly. The fee-floor guard
  separately uses the WORSE declared maker/taker fee plus margin. Document the
  assumption; do not treat maker-net statistics as taker-net execution
  accounting.
- **Fee file format** (`operator_inputs.json`):
  `{"maker_fee_per_side": "0.0050", "taker_fee_per_side": "0.0090"}`.
  Values are per-side FRACTIONS of notional. Missing/malformed files fall
  back to the declared fallback fee, never zero.
- **Ledger/params/outcomes paths** are injectable. Pass explicit paths or set
  `ADAPTIVE_ENGINE_HOME` before calls; the engine resolves the default home
  lazily at call time.

## Trailing status handling

Host action is required for every returned status; `plan_trail` performs no
I/O. Quantize `trail_price` to product tick size before placing/replacing a
resting SELL.

| Status | Reason(s) | Host action |
| --- | --- | --- |
| `IDLE` | `activation_not_reached` | Keep position; no trailing SELL yet. Persist state as needed. |
| `ARMED` | `armed_no_reprice_<source>` | Hold existing resting SELL / trail; no re-price needed (improvement below `min_increment_bps`). |
| `RATCHET` | `ratchet_pullback`, `ratchet_fee_floor`, `ratchet_state_highest_trail` | Quantize new `trail_price`, replace resting SELL (cancel/replace or reconcile to broker), persist new `highest_trail` and armed state. |
| `EXIT` | `exit_current_at_or_below_trail_<source>` | Trail has been reached: execute host exit/sell policy, cancel/reconcile resting order, mark position/state. |
| `RECONCILIATION_REQUIRED` | `invalid_policy`, `unsupported_calculation`, `activation_below_fee_floor`, `invalid_entry_price`, `invalid_peak_price`, `invalid_current_price`, `peak_below_entry`, `invalid_state_highest_trail` | Do not place an order or invent a price. Halt trailing mutations and reconcile inputs/state with broker/position records before retrying. |

## Parameter ownership

Every `PARAM_SPEC` key in `adaptive_engine/params.py:28-74` is classified
below. The engine persists and validates all keys; **host-owned** means no
engine runtime enforces it today (including the five dormant host-owned
params explicitly called out) and the host must enforce it or ignore it
consciously.

| Key | Category | Enforcement / owner |
| --- | --- | --- |
| `ema_fast` | host-owned | Host indicator input; not read by engine runtime. |
| `ema_slow` | host-owned | Host indicator input; not read by engine runtime. |
| `rsi_period` | host-owned | Host indicator input; not read by engine runtime. |
| `rsi_oversold` | engine-enforced | `gate.py:135` uses it in momentum vote. |
| `zscore_entry` | engine-enforced | `gate.py:136` uses it in momentum vote. |
| `zscore_meanrev` | engine-enforced | `gate.py:139` uses it in mean-reversion vote. |
| `vote_trend_weight` | engine-enforced | `gate.py:233` uses it in vote scoring. |
| `vote_momentum_weight` | engine-enforced | `gate.py:234` uses it in vote scoring. |
| `vol_scale` | host-owned (dormant) | Retained for schema compatibility; not read by runtime; host must enforce or ignore. |
| `target_return` | engine-enforced | `tuner.py:317-345` uses percent-mode adaptation and RR floor; host exits also consume it. |
| `trailing_atr_mult` | host-owned (dormant) | Retained for schema compatibility; trailing policy uses its own keys, not this param. |
| `veto_bearish_block` | host-owned (dormant) | Retained for schema compatibility; entry's bearish news check is independent; host must enforce or ignore. |
| `sl_pct` | engine-enforced | `tuner.py:317-345` uses percent-mode adaptation and RR floor; host exits also consume it. |
| `atr_exits_enabled` | engine-enforced | `tuner.py:304` chooses ATR vs percent mode; `gate.py:280` gates ATR fee-floor veto. |
| `sl_atr_mult` | engine-enforced | `tuner.py:305-314` adapts/clamps; `gate.py:266` computes ATR target. |
| `tp_atr_mult` | engine-enforced | `tuner.py:305-314` adapts/clamps; `gate.py:267` computes ATR target. |
| `fee_floor_guard_enabled` | engine-enforced | `gate.py:282` toggles gate fee-floor veto. Note: tuner deliberately always enforces its fee-floor guard (`tuner.py:303`). |
| `fee_gate_enabled` | host-owned (dormant) | Retained for schema compatibility; not read by runtime; host must enforce or ignore. |
| `vol_gate_enabled` | host-owned (dormant) | Retained for schema compatibility; not read by runtime; host must enforce or ignore. |
| `adaptive_tuner_enabled` | engine-enforced | `tuner.py:259` disables adaptation when < 1.0. |
| `adapt_loss_streak` | engine-enforced | `tuner.py:285` selects trigger streak length. |
| `adapt_sl_widen` | engine-enforced | `tuner.py:321` widens percent-mode stop. |
| `adapt_tp_tighten` | engine-enforced | `tuner.py:323` tightens percent-mode target. |
| `adapt_min_eval_trades` | engine-enforced | `tuner.py:575` minimum post-change window. |
| `adapt_min_baseline_trades` | engine-enforced | `tuner.py:478` minimum disjoint baseline size. |

## Versioning plan

Wire formats do not carry a `schema_version` field today; do not add one
silently. The compatibility plan is:

1. Keep `contracts.py` additive: new `TypedDict` fields are optional and
   validators report missing required fields without raising or altering
   runtime decisions.
2. Keep validators permissive about unknown extra keys (host context such as
   `id`, `timestamp`, `symbol`, `regime`, `news_sentiment`,
   `order_book_tiebreaker`) so hosts can evolve ahead of the library, except
   explicitly ambiguous ATR keys (`raw_indicators.atr_fraction` and top-level
   `atr_pct`/`atr_fraction`), which are flagged validation-only.
3. If a breaking wire-format change is ever required, introduce it as a new
   versioned module/entry point (for example `entry_policy_v4`) or a separate
   migration gate, with a documented adapter; do not redefine an existing
   module's accepted keys in place.
4. Document every contract change in this guide and add an integration test
   fixture update in the same commit as the validator or schema change.

## Contract decisions

These decisions are validation/documentation only; existing runtime wire
formats and blocking behavior are unchanged.

- **Sentiment:** `sentiment` (`entry.py:56`) is the canonical label field.
  `news_sentiment` is legacy tolerated context and is never read by
  `entry.py`; `order_book_tiebreaker` is tolerated context only and has no
  runtime effect. Hosts must send `sentiment`; a report with only
  `news_sentiment` fails `validate_analyst_report`.
- **ATR:** the canonical host input is `raw_indicators.atr_pct` (PERCENT), as
  read by `entry.py:195` and `gate.py:147`. `gate.py` derives `atr_fraction`
  internally; top-level `atr_pct`/`atr_fraction` and
  `raw_indicators.atr_fraction` are rejected by the validators as ambiguous.
- **MACD:** `macd_histogram`, `macd_histogram_previous`, and
  `macd_histogram_delta` are raw price-unit numbers. `entry.py` compares only
  their signs/zero-crossings; hosts must not convert them to percent.
- **Dormant params:** `vol_gate_enabled`, `fee_gate_enabled`,
  `veto_bearish_block`, `vol_scale`, and `trailing_atr_mult` remain in
  `PARAM_SPEC` for schema compatibility and are exported as
  `contracts.DORMANT_HOST_OWNED_PARAMS`. The engine persists and validates
  them but never enforces them; hosts must enforce or ignore them consciously.
  Bounds/defaults are unchanged. `trailing.py` consumes `TrailingPolicy` keys
  (`activation_pct`, `pullback_pct`, `fee_floor_pct`, `min_increment_bps`);
  `trailing_atr_mult` is not mapped automatically.
