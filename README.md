# adaptive-strategy-engine

Bounded, falsifiable parameter adaptation for a trading strategy — extracted
from a live Coinbase Advanced spot research bot so it can be reused by a
project with a different market, broker and data layer.

Nothing here talks to an exchange, opens a database, reads a clock, or places an
order. Every module is pure Python plus the standard library, every decision is
a function of caller-supplied inputs, and every price computation is `Decimal`.

## What is here

| Module | What it decides | Depends on |
|---|---|---|
| `params` | the parameter document: bounds, clipping, canonical fingerprint, strict loading | nothing |
| `tuner` | loss-streak adaptation, bounded by an anchor, with a fee floor and an auto-reverting falsifier | `params`, an outcomes file, a fee file |
| `gate` | a default-off runtime veto over caller-supplied indicators; it can narrow admission, never widen it | `params` |
| `entry` | deterministic entry eligibility: last-closed 4h regime, news veto, reward:risk, momentum trigger | an analyst report dict |
| `trailing` | a client-side trailing take-profit decision (no native trailing order type) | prices and a policy dict |

## Why it is portable, and what it is not

Ported unchanged in behaviour, with tests:

* `params.py`, `entry.py`, `trailing.py` — no imports outside the standard library.
* `tuner.py`, `gate.py` — the only coupling was a repository path and a sibling
  import; both are now package-relative and path-injected
  (`ADAPTIVE_ENGINE_HOME`, or an explicit argument).

Deliberately **not** included, because they are not portable:

* the strategy kernel and its LLM decision cache (prompt, provider, cache keys),
* the offline evaluator that reads a candle database with a project-specific schema,
* execution, monitoring, position capacity and account state (broker-shaped),
* the trailing watcher's state/WAL/broker layer (one exchange's order lifecycle).

Those were the parts that only made sense against the originating bot. The
mechanism — how a parameter change earns the right to stay — is what travels.

## The invariants (all covered by tests)

1. **Bounds clip, they never widen.** `clip_values` clamps into the declared
   spec; `validate_values` reports anything out of bounds or unknown.
2. **Drift is bounded against a sequence anchor.** A loss streak may widen the
   stop, but never beyond `MAX_CUMULATIVE_SL_DRIFT` (1.5x) of the value the
   sequence started from. A KEEP does not reset the anchor; only an explicit
   revert does.
3. **The fee floor is not a tunable.** A target that cannot clear
   `2 x worst_declared_fee + 0.005` is refused, regardless of any parameter
   value that claims the guard is off.
4. **The judge of a change never contains the trigger.** The baseline excludes
   the streak that caused the adaptation, and evaluation measures only outcomes
   that arrived after the change. No independent baseline, no adaptation.
5. **A ledger the generator cannot reproduce is not evidence.** Every unit writes
   a document with the decision, its hypothesis, its falsifier and the evidence
   it used.

## Quick start

```python
from decimal import Decimal
from adaptive_engine import params, tuner

values = dict(params.DEFAULTS)               # or load them
params_path = "params/params.json"           # your file, your layout
ledger_dir = "ledgers/autoadapt"

# 1. adapt on a loss streak (ATR exit mode needs the entry ATR fraction)
report = tuner.do_adapt("tag", "outcomes.json", "2026-12-01T00:00:00Z",
                        params_path, ledger_dir, atr_pct=Decimal("0.012"))

# 2. judge the change on outcomes that arrived after it
verdict = tuner.do_evaluate("tag-eval", "outcomes.json",
                            "2026-12-01T06:00:00Z", params_path, ledger_dir)
```

`outcomes.json` is a list of `{"gross_fraction": "0.012"}` or
`{"gross_usdc": "0.60", "notional": "50"}` records, oldest first. The fee file
is `{"maker_fee_per_side": "0.0050", "taker_fee_per_side": "0.0090"}`.

## Installation

This package is not published on PyPI. Install from a local checkout or from
the public git repository.

Local / path install from a clone:

```sh
pip install .
```

Git URL install:

```sh
pip install "git+https://github.com/Guts2468/adaptive-strategy-engine.git"
```

Run the source tests without installing:

```sh
python -B -m unittest discover -s tests
```

Public API reference: [docs/API.md](docs/API.md). Host wiring:
[docs/INTEGRATION.md](docs/INTEGRATION.md). Contribution and security notes:
[CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md),
[LICENSE](LICENSE).

## Integrating

- Host integration guide, authority semantics, preconditions and parameter ownership:
  [docs/INTEGRATION.md](docs/INTEGRATION.md)
- Public API reference (signatures, units, failure behavior):
  [docs/API.md](docs/API.md)
- Dict schemas, non-raising validators and percent/fraction helpers:
  [adaptive_engine/contracts.py](adaptive_engine/contracts.py)
- Example params, operator inputs, analyst report, outcomes, and the runnable
  stdlib-only demo host: [examples/](examples/) — run
  `python3 examples/stub_host.py`

## Readiness and known limitations

**Status:** `v0.2.0` is engineering-ready as a bounded library component for
host integration and shadow/paper validation. It is not a standalone trading
system and is not production-proven for live trading without host wiring and
staged verification.

Verified:

- 43 tests pass locally; GitHub Actions CI is green on Python 3.10–3.14.
- Tuner CLI help, stub-host cycle (keep and revert paths), and contract
  validation tests pass.
- Stdlib only, `Decimal` money math, no network/broker/database side effects.

The host must still supply:

- Closed-candle indicators per timeframe, the analyst report/decision, and the
  `raw_indicators` dict matching [adaptive_engine/contracts.py](adaptive_engine/contracts.py).
- Broker adapter, position sizing, order placement/cancellation/replacement,
  and account state.
- Trailing watcher that persists `TrailingState`, quantizes trail prices, and
  reconciles/replaces orders for every `plan_trail` status.
- Append-only, ordered outcome recorder feeding `OutcomeRecord` entries.
- Single-writer serialization for `params.json`, ledger files, and outcomes
  (no file locking is provided).
- Explicit enforcement of contract validators, gate activation/`fee_path`, and
  accurate operator fee inputs.

Known limitations:

- Entry policy is opening-BUY admissibility only; SELL/HOLD logic and broader
  portfolio/risk controls stay in the host.
- Some parameters are host-owned or dormant (`ema_fast`, `ema_slow`,
  `rsi_period`, `vol_gate_enabled`, `fee_gate_enabled`,
  `veto_bearish_block`, `vol_scale`, `trailing_atr_mult`); setting them does
  not cause engine enforcement.
- Tuner net verdicts are only as good as the declared fee file and ordered
  outcome stream: net windows use the assumed maker fee while the fee-floor
  guard uses the worse declared side.
- The library has no network layer, daemon, persistence service, file locking,
  or bundled distribution artifact; integration is by source/path or host
  packaging. It is pre-1.0; wire-format compatibility rules are documented in
  [docs/INTEGRATION.md](docs/INTEGRATION.md) rather than enforced by a
  `schema_version` field.
- Validators are non-blocking helpers unless the host chooses to enforce them.

## Tests

```sh
python -B -X utf8 -m unittest discover -s tests
```

53 tests, no network, no fixtures on disk beyond a temporary directory.

## Provenance

**Generated, never hand-edited.** The five modules are produced by
`tools/export_engine.py --write` in `trade_system_exp_design`; that tool's
`--check` mode fails on any drift, and it refuses the export when a source
anchor it depends on has moved. Edit the source repository, then re-export.

Extracted 2026-12-01 from `trade_system_exp_design` after an audit found the
originating loop closing an investigation line on a hand-authored ledger whose
arithmetic did not measure its own falsifier. The extraction keeps the fixes:
the disjoint baseline, the non-tunable fee floor, the per-trade fee unit and the
schema-strict ledger all come from that correction, not from the original code.
