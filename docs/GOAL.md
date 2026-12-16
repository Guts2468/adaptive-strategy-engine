# Repository goal and scope

## Goal

`adaptive-strategy-engine` is only the adaptive kernel library: the
`adaptive_engine` package (`params`, `tuner`, `gate`, `entry`, `trailing`,
`contracts`) plus its tests, examples, and docs. It is a
decision/parameter-adaptation library that a host trading system imports. It
is not a trading system, and it must never grow into one.

The host trading system (a different repository) owns everything outside this
package. The boundary is by artifact, not by convention or "just a quick"
exception.

## In scope

- The six `adaptive_engine` modules: pure, deterministic, stdlib-only
  `Decimal` decision functions over caller-supplied inputs.
- Typed contracts/schemas/validators for what the host hands in
  (`contracts.py`), parameter bounds/fingerprints, tuner
  adapt/evaluate/falsifier logic, gate veto logic, entry eligibility logic, and
  trailing decision logic.
- Tests, `examples/` (fixtures plus a stub host that only demonstrates the
  contract), `docs/` (integration guide and goal/scope docs), and
  packaging/CI/release hygiene for the library itself.

## Out of scope — never implement here

- Exchange/broker clients, API keys, order placement/cancel/replace, any
  network I/O.
- Market-data fetching, candle stores/databases, indicator production
  pipelines (computing indicators from candles is the host's job; this library
  only consumes computed values per `contracts.py`).
- Signal generation / strategy kernel logic / LLM calls (the host's
  analyst/kernel produces the report dict; this library only adjudicates it).
- Backtester or offline evaluator runtimes (this library defines the falsifier
  math; running it over historical candles in bulk is host/evaluator work).
- Trailing-stop watcher daemon, persisted order state, broker reconciliation
  (this library decides `RATCHET`/`EXIT`; a host watcher acts on it).
- Position sizing execution, portfolio management, outcome-recorder
  implementations, schedulers/daemons, dashboards/UIs, deployment/infra code.

## Grey-area rule

If a task seems to need an out-of-scope item, do only the library-side slice
here (contract type, validator, decision function, doc) and write the
host-side remainder as a short spec/proposal in `docs/` or the report.
Implement host-side code only in the host's repository, only when the user
explicitly directs that session there. When unsure whether something is in
scope, ask — do not build it and explain later.

## Standing rules for this repository

- Stdlib only; no new dependencies without flagging it. Use `Decimal` for
  money math, keep Python ≥3.10 compatibility, and keep the suite fast and
  network-free (`python3 -B -m unittest discover -s tests`).
- Pure functions over injected inputs: no network, no database, no hidden
  clock/env globals (config is passed in or resolved lazily per call), no
  order placement — ever.
- Backward-compatible public APIs: new parameters are keyword-with-default;
  wire formats (params document, outcomes records, report dicts) change only
  with an explicit migration note.
- Small, bounded commits on a named branch; never push or merge — the user
  merges.
- Examples may demonstrate the host cycle only with host duties as clearly
  marked printed stubs (`[HOST STUB]`), never as working
  broker/sizing/watcher code.
- Verify before claiming: run the tests (and any CLI/example you touch) and
  quote the actual output; repo state beats pasted reports when they disagree.
- Do not edit the README "Provenance" section.

## Red-flag phrases — stop and scope-check

`just add a quick exchange client`, `wire it to live data`, `run the
backtest`, `place the order`, `start a daemon/watcher loop`, `fetch candles`,
`call the LLM/analyst`, `persist positions` — each is host work. Convert it to
its library-side contract slice or decline it into a proposal per the
grey-area rule.
