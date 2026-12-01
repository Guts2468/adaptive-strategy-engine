"""Adaptive strategy engine: bounded, falsifiable parameter adaptation.

Extracted from a Coinbase-spot research bot so the mechanism can be reused by a
project with a different market, broker and data layer. Everything here is pure
Python plus the standard library: no network, no broker, no database, no clock
beyond an injected ``now``.

Public surface:

* ``params``   -- the parameter document: bounds, clipping, canonical
                  fingerprints, strict loading.
* ``tuner``    -- loss-streak adaptation bounded by an anchor, with a fee floor
                  and a disjoint-window falsifier that auto-reverts.
* ``gate``     -- a default-off runtime veto over caller-supplied indicators. It
                  can narrow admission and never widen it.
* ``entry``    -- deterministic entry eligibility (regime, news, reward:risk).
* ``trailing`` -- a pure trailing-take-profit decision, Decimal only.
"""

__version__ = "0.1.0"
