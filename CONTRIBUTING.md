# Contributing

This repository is only the `adaptive_engine` library: typed contracts,
parameter bounds, tuner/gate/entry/trailing decision functions, tests,
examples, and docs. It is not a trading system. Do not add exchange clients,
API keys, order placement, market-data fetchers, candle stores, signal
kernels, backtesters, watchers, recorders, or dashboards here.

## Tests

From the repository root:

```sh
python -B -m unittest discover -s tests
python -m adaptive_engine.tuner --help
python examples/stub_host.py
```

The suite is stdlib-only, fast, and network-free. Keep Python ≥ 3.10
compatibility and `Decimal` money math.

## Secrets

This library does not handle secrets or API keys. Do not add credentials,
`.env` files, broker tokens, or live account data to issues, pull requests,
tests, or fixtures.

## Scope

Read [docs/GOAL.md](docs/GOAL.md) before proposing a change. Host-side
trading work belongs in the host repository.