"""Experimental engine runtime gate (Task 4b, default-off).

Purpose: let the sandbox runtime consult the experimental signal
kernel *only* when explicitly enabled by inline launch env, and only as a
narrowing veto. It can never widen admission or weaken a production gate.

Gate contract:
  - ``EXP_ENGINE_ENABLED`` is read with ``os.getenv(..., "false")``; only
    the exact text ``true`` (case-insensitive, stripped) enables it.
  - Gate off => :func:`review_candidate` returns ``(True, None)`` for every
    input without loading params or reading any file. Callers therefore
    behave byte-identically to baseline, and the only cost is one function
    call.
  - Gate on => params are loaded and strictly validated once per call. A
    missing, malformed, out-of-bounds, or schema-mismatched params file
    disables the engine for that call (fail closed) and returns an incident
    string; the cycle continues with baseline admission.
  - The engine may only VETO a candidate that already passed every
    production gate. It never approves what the production gates rejected.

Safety contract:
  - No env writes, no network, no broker, no order authority.
  - Never edits ``.env``; the gate is inline launch env only.
  - Indicator adapter uses only values the analyst already computed. It does
    not fetch candles, does not call an LLM, and does not invent data.
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from pathlib import Path

# Path-injected like the tuner; the family layout under the home directory is
# the convention, not a hard dependency.
def _engine_home() -> Path:
    """Resolve the engine home lazily at call time, never at import time."""
    return Path(
        os.environ.get("ADAPTIVE_ENGINE_HOME", Path.cwd())).resolve()


def _default_params_path() -> Path:
    """Default parameter document for this home directory."""
    return _engine_home() / "params" / "params.json"


def _default_operator_inputs() -> Path:
    """Default operator fee/inventory file for this home directory."""
    return _engine_home() / "params" / "operator_inputs.json"

# Bollinger(20, 2 sigma): the band width spans 4 sigma.
BB_SIGMA_DIVISOR = 4.0
TREND_WEIGHT_DEFAULT = 1.0
MOMENTUM_WEIGHT_DEFAULT = 1.0
VOTE_THRESHOLD = 2
# Committed entry-policy reward:risk minimum (1.3:1). The ATR target
# multiplier may never imply less reward than this multiple of the stop.
RR_TARGET_RATIO = 1.3
FEE_FLOOR_MARGIN = 0.005
FALLBACK_FEE_PER_SIDE = 0.0040


def engine_enabled():
    """True only for the exact inline-env opt-in."""
    raw = os.getenv("EXP_ENGINE_ENABLED", "false")
    return str(raw).strip().lower() == "true"


def _finite(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, (int, float)):
        parsed = float(value)
    else:
        try:
            parsed = float(str(value).strip())
        except (TypeError, ValueError):
            return None
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        return None
    return parsed


def _to_fraction(value):
    """Analyst ``atr_pct`` is in PERCENT; the engine wants a fraction."""
    parsed = _finite(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed / 100.0


def indicator_votes(report, params):
    """Derive trend/momentum/meanrev votes from computed indicators only.

    Returns ``None`` when the report lacks the evidence a vote requires, so
    the caller treats it as "no engine opinion" rather than a rejection.
    """
    if not isinstance(report, dict):
        return None
    indicators = report.get("raw_indicators") or {}
    if not isinstance(indicators, dict) or "error" in indicators:
        return None

    price = _finite(indicators.get("current_price"))
    ema_fast = _finite(indicators.get("ema_fast"))
    ema_slow = _finite(indicators.get("ema_slow"))
    histogram = _finite(indicators.get("macd_histogram"))
    rsi = _finite(indicators.get("rsi"))
    bb_upper = _finite(indicators.get("bb_upper"))
    bb_middle = _finite(indicators.get("bb_middle"))
    bb_lower = _finite(indicators.get("bb_lower"))

    if price is None or price <= 0 or rsi is None:
        return None

    trend = bool(
        ema_fast is not None
        and ema_slow is not None
        and histogram is not None
        and ema_fast > ema_slow
        and histogram > 0.0
    )

    zscore = None
    if None not in (bb_upper, bb_middle, bb_lower):
        sigma = (bb_upper - bb_lower) / BB_SIGMA_DIVISOR
        if sigma > 0:
            zscore = (price - bb_middle) / sigma

    momentum = bool(
        zscore is not None
        and rsi < float(params["rsi_oversold"])
        and zscore < float(params["zscore_entry"])
    )
    meanrev = bool(
        zscore is not None and zscore <= -float(params["zscore_meanrev"])
    )
    return {
        "trend": trend,
        "momentum": momentum,
        "meanrev": meanrev,
        "zscore": zscore,
        "rsi": rsi,
        "atr_fraction": _to_fraction(indicators.get("atr_pct")),
    }


def _fee_floor_fraction(path=None):
    """Minimum target fraction that clears 2 x fee_per_side + margin.

    Uses the WORSE (larger) of the operator-declared maker/taker fees
    because execution may be either. Missing, malformed, or non-positive
    fee data returns ``None`` and the caller keeps baseline admission —
    the guard only ever subtracts, so its own failure is fail-open to
    the committed baseline, never to a wider engine.
    """
    try:
        doc = json.loads(
            (Path(path) if path else _default_operator_inputs()).read_text(
                encoding="utf-8"
            )
        )
        fees = [
            _finite(doc[key])
            for key in ("maker_fee_per_side", "taker_fee_per_side")
            if key in doc
        ]
    except (OSError, ValueError):
        return None
    fees = [f for f in fees if f is not None and f > 0.0]
    if not fees:
        fees = [FALLBACK_FEE_PER_SIDE]
    return 2.0 * max(fees) + FEE_FLOOR_MARGIN


def _load(params_path):
    try:
        from .params import load_params_file
    except ImportError:
        try:
            from experimental_params import load_params_file
        except ImportError:
            return None, "experimental_params module unavailable"
    loaded = load_params_file(params_path)
    if loaded.get("status") != "ok":
        problems = "; ".join(loaded.get("problems") or []) or "invalid"
        return None, "engine params invalid: " + problems
    return loaded["values"], None


def review_candidate(report, params_path=None, enabled=None, fee_path=None):
    """Return ``(allowed, incident)`` for one already-gated candidate.

    ``allowed`` is False only when the engine is enabled, its params load
    cleanly, and the candidate is positively vetoed by the kernel. Every
    other path returns True so baseline admission is preserved. ``enabled``
    overrides the inline-env opt-in when explicitly provided.
    """
    is_enabled = engine_enabled() if enabled is None else bool(enabled)
    if not is_enabled:
        return True, None

    path = Path(params_path) if params_path else _default_params_path()
    params, incident = _load(path)
    if params is None:
        return True, incident

    votes = indicator_votes(report, params)
    if votes is None:
        return True, None

    # Operator-authorized fee-floor guard (2026-11-28): in ATR exit
    # mode, a candidate whose ATR-implied profit target cannot clear
    # round-trip fees plus the operator margin is economically invalid
    # and is vetoed regardless of signal strength — a BUY slot is never
    # spent on a trade that pays to lose. Veto-only: a missing fee
    # file, a disabled guard, or an unknown ATR preserves baseline
    # admission.
    if _atr_fee_floor_veto(votes, params, fee_path=fee_path):
        return False, (
            "engine veto: ATR-implied target %.4f below fee floor %.4f "
            "(economically invalid)"
            % (
                _atr_target_fraction(votes, params),
                _fee_floor_fraction(fee_path),
            )
        )

    weights = {
        "trend": float(params["vote_trend_weight"]),
        "momentum": float(params["vote_momentum_weight"]),
        "meanrev": 1.0,
    }
    affirmative = (
        int(votes["trend"]) + int(votes["momentum"]) + int(votes["meanrev"])
    )
    if affirmative >= VOTE_THRESHOLD:
        return True, None

    weighted = sum(
        weights[name] for name in weights if votes.get(name)
    )
    total = sum(weights.values())
    score = weighted / total if total else 0.0

    # Momentum-only or meanrev-only setups are the engine's explicit veto:
    # a single lean is not sufficient evidence to spend a BUY slot.
    detail = (
        "engine veto: %d affirmative vote(s), score %.3f, "
        "z=%s rsi=%.2f"
        % (
            affirmative,
            score,
            "n/a" if votes["zscore"] is None else "%.3f" % votes["zscore"],
            votes["rsi"],
        )
    )
    return False, detail


def _atr_target_fraction(votes, params):
    """ATR-implied profit-target fraction with the 1.3:1 floor applied."""
    sl_mult = _finite(params.get("sl_atr_mult")) or 1.5
    tp_mult = _finite(params.get("tp_atr_mult")) or 2.0
    effective = max(tp_mult, RR_TARGET_RATIO * sl_mult)
    return effective * votes["atr_fraction"]


def _atr_fee_floor_veto(votes, params, fee_path=None):
    """True when the ATR-implied target cannot clear the operator fee floor.

    Active only when the engine is on, both ATR-mode and the guard are
    enabled in the validated params, and the candidate's entry ATR
    fraction is known and positive. Everything else keeps baseline
    admission.
    """
    if float(params.get("atr_exits_enabled", 0.0)) < 1.0:
        return False
    if float(params.get("fee_floor_guard_enabled", 0.0)) < 1.0:
        return False
    atr_fraction = votes.get("atr_fraction")
    if atr_fraction is None or atr_fraction <= 0.0:
        return False
    floor = _fee_floor_fraction(fee_path)
    if floor is None:
        return False
    return _atr_target_fraction(votes, params) < floor
