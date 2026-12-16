"""Experimental adaptive-engine parameter authority (Task 8.1).

Single source of truth for the engine's own tunables: hard bounds, strict
validation, proposal-time clipping, canonical fingerprints, and the
schema-versioned ``.a0proj/engine/params.json`` reader/writer.

Safety contract:
  - No order, account, broker, or runtime-policy authority.
  - Never reads or writes ``.env``; the engine gate is inline launch env.
  - Bounds are hard. Unknown keys, malformed schema, non-finite values,
    out-of-bounds values, or declared bounds that disagree with this module
    all fail closed.
  - Proposal-time clipping is returned explicitly, never silent.
  - Tunables are unitless float knobs; money math elsewhere uses Decimal.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal, InvalidOperation
from pathlib import Path

SCHEMA_VERSION = 1
MIN_REWARD_RISK = Decimal("1.3")

# name -> (hard_min, hard_max, proposal_step)
PARAM_SPEC = {
    "ema_fast": (8.0, 40.0, 2.0),
    "ema_slow": (30.0, 120.0, 5.0),
    "rsi_period": (8.0, 21.0, 1.0),
    "rsi_oversold": (20.0, 45.0, 1.0),
    "zscore_entry": (-2.5, -0.8, 0.1),
    "zscore_meanrev": (1.5, 3.5, 0.1),
    "vote_trend_weight": (0.5, 2.0, 0.1),
    "vote_momentum_weight": (0.5, 2.0, 0.1),
    "vol_scale": (0.5, 3.0, 0.1),
    "target_return": (0.005, 0.10, 0.005),
    "trailing_atr_mult": (1.0, 6.0, 0.25),
    # Veto family (iteration 010b). 0.0 = veto inactive; 1.0 = veto
    # entries whose last completed 4h block is bearish. Defaults to
    # inactive because the positive cohort cell was not statistically
    # distinguishable from noise (z_net = +0.16 out of 162 cells).
    "veto_bearish_block": (0.0, 1.0, 1.0),
    # Autonomy package (iteration 011, operator-authorized): the hard
    # stop becomes a tunable (was the FIXED_STOP_LOSS_PCT module
    # constant), plus the gate switches and the bounded auto-adaptation
    # knobs. The tuner replaces per-change human approval with an
    # automatic falsifier: every adaptation is evaluated on the next
    # outcome window and auto-reverts when it measures worse.
    "sl_pct": (0.005, 0.10, 0.005),
    # Operator-authorized ATR exit mode (2026-11-28): when enabled, the
    # hard stop and profit target are derived per trade from the entry
    # ATR(14) fraction instead of the static percent knobs. The reward:
    # risk floor (target >= 1.3 x stop) is the committed entry-policy
    # minimum and is enforced by the consumers, never moved.
    "atr_exits_enabled": (0.0, 1.0, 1.0),
    "sl_atr_mult": (0.5, 5.0, 0.25),
    "tp_atr_mult": (0.5, 8.0, 0.25),
    # Fee-floor guard (2026-11-28): when enabled, an ATR-implied profit
    # target that cannot clear 2 x fee_per_side + 0.005 is economically
    # invalid — the tuner refuses such adaptations and the runtime gate
    # vetoes such candidates. The fee comes from the operator's
    # operator_inputs.json, never a guess.
    "fee_floor_guard_enabled": (0.0, 1.0, 1.0),
    "fee_gate_enabled": (0.0, 1.0, 1.0),
    "vol_gate_enabled": (0.0, 1.0, 1.0),
    "adaptive_tuner_enabled": (0.0, 1.0, 1.0),
    "adapt_loss_streak": (2.0, 10.0, 1.0),
    "adapt_sl_widen": (0.0, 0.02, 0.005),
    "adapt_tp_tighten": (0.0, 0.02, 0.001),
    "adapt_min_eval_trades": (3.0, 100.0, 1.0),
    "adapt_min_baseline_trades": (1.0, 50.0, 1.0),
}

DEFAULTS = {
    "ema_fast": 20.0,
    "ema_slow": 50.0,
    "rsi_period": 14.0,
    "rsi_oversold": 30.0,
    "zscore_entry": -1.5,
    "zscore_meanrev": 2.0,
    "vote_trend_weight": 1.0,
    "vote_momentum_weight": 1.0,
    "vol_scale": 1.5,
    "target_return": 0.039,
    "trailing_atr_mult": 2.0,
    "veto_bearish_block": 0.0,
    "sl_pct": 0.03,
    "atr_exits_enabled": 1.0,
    "sl_atr_mult": 1.5,
    "tp_atr_mult": 2.0,
    "fee_floor_guard_enabled": 1.0,
    "fee_gate_enabled": 0.0,
    "vol_gate_enabled": 0.0,
    "adaptive_tuner_enabled": 1.0,
    "adapt_loss_streak": 3.0,
    "adapt_sl_widen": 0.005,
    "adapt_tp_tighten": 0.002,
    "adapt_min_eval_trades": 12.0,
    "adapt_min_baseline_trades": 5.0,
}

ENTRY_KEYS = frozenset({"value", "min", "max", "step"})
TOP_KEYS = frozenset(
    {"schema_version", "updated_at", "best_known", "params", "history"}
)
PARAMS_RELATIVE = Path("params") / "params.json"


def to_decimal(value):
    """Strict finite Decimal from a JSON-ish number or string."""
    if isinstance(value, bool) or value is None:
        raise ValueError("not a number")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, float)):
        dec = Decimal(str(value))
    elif isinstance(value, str):
        dec = Decimal(value.strip())
    else:
        raise ValueError("not a number")
    if not dec.is_finite():
        raise ValueError("not finite")
    return dec


def canonical_text(value):
    """Deterministic canonical text for one parameter value."""
    text = format(to_decimal(value).normalize(), "f")
    if text in ("-0", "0"):
        return "0"
    return text


def fingerprint(values):
    """Stable sha256 over the canonical parameter values."""
    payload = {
        name: canonical_text(values[name]) for name in sorted(PARAM_SPEC)
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def validate_values(values):
    """Return problem strings for a parameter mapping; empty means valid."""
    if not isinstance(values, dict):
        return ["params are not an object"]
    problems = []
    for name in PARAM_SPEC:
        if name not in values:
            problems.append("missing " + name)
    for name in values:
        if name not in PARAM_SPEC:
            problems.append("unknown " + str(name))
    for name, spec in PARAM_SPEC.items():
        if name not in values:
            continue
        try:
            value = to_decimal(values[name])
        except (ValueError, InvalidOperation):
            problems.append("not a finite number: " + name)
            continue
        low, high, _step = spec
        if value < Decimal(str(low)) or value > Decimal(str(high)):
            problems.append("out of bounds: " + name)
    return problems


def clip_values(values):
    """Clip known numeric values into hard bounds.

    Returns ``(clipped, clipped_names)``. Non-numeric or unknown entries are
    left untouched for :func:`validate_values`; this helper never invents a
    value and never widens a bound.
    """
    clipped = dict(values or {})
    changed = []
    for name, spec in PARAM_SPEC.items():
        if name not in clipped:
            continue
        try:
            value = to_decimal(clipped[name])
        except (ValueError, InvalidOperation):
            continue
        low, high, _step = spec
        bounded = min(max(value, Decimal(str(low))), Decimal(str(high)))
        if bounded != value:
            changed.append(name)
            clipped[name] = float(bounded)
    return clipped, changed


def as_floats(values):
    """Return every spec key as a float; raise ValueError on any problem."""
    problems = validate_values(values)
    if problems:
        raise ValueError("; ".join(problems))
    return {name: float(to_decimal(values[name])) for name in PARAM_SPEC}


def render_document(values, updated_at, best_known=None, history=None):
    """Build a schema-versioned params document ready for ``json.dump``."""
    floats = as_floats(values)
    params = {}
    for name, spec in PARAM_SPEC.items():
        low, high, step = spec
        params[name] = {
            "value": floats[name],
            "min": low,
            "max": high,
            "step": step,
        }
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": str(updated_at),
        "best_known": best_known,
        "params": params,
        "history": list(history or []),
    }


def _fail(result, problem):
    result["problems"].append(problem)
    return result


def load_params_file(path):
    """Read and strictly validate ``params.json``.

    Returns ``{"status", "values", "fingerprint", "problems"}``. A missing
    file, malformed JSON, wrong schema, missing fields, non-finite or
    out-of-bounds values, or bounds that disagree with this module are all
    ``status: fail`` without raising and without rewriting the file.
    """
    result = {
        "status": "fail",
        "values": None,
        "fingerprint": None,
        "problems": [],
    }
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError:
        return _fail(result, "params file unreadable")
    try:
        doc = json.loads(raw)
    except ValueError:
        return _fail(result, "params file is not valid JSON")
    if not isinstance(doc, dict):
        return _fail(result, "params document is not an object")
    for key in TOP_KEYS:
        if key not in doc:
            return _fail(result, "missing top-level " + key)
    for key in doc:
        if key not in TOP_KEYS:
            return _fail(result, "unknown top-level " + str(key))
    version = doc.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        return _fail(result, "schema_version is not an integer")
    if version != SCHEMA_VERSION:
        return _fail(result, "unsupported schema_version")
    if not isinstance(doc.get("updated_at"), str):
        return _fail(result, "updated_at is not text")
    if not isinstance(doc.get("params"), dict):
        return _fail(result, "params is not an object")
    if not isinstance(doc.get("history"), list):
        return _fail(result, "history is not a list")
    if doc.get("best_known") is not None and not isinstance(
        doc.get("best_known"), dict
    ):
        return _fail(result, "best_known is not an object or null")
    entries = doc["params"]
    values = {}
    for name, spec in PARAM_SPEC.items():
        entry = entries.get(name)
        if not isinstance(entry, dict):
            return _fail(result, "missing param entry " + name)
        if set(entry) != ENTRY_KEYS:
            return _fail(result, "param entry fields differ: " + name)
        low, high, step = spec
        declared = []
        for key in ("min", "max", "step"):
            try:
                declared.append(canonical_text(entry[key]))
            except (ValueError, InvalidOperation):
                return _fail(result, "declared bound not numeric: " + name)
        expected = [canonical_text(low), canonical_text(high),
                    canonical_text(step)]
        if declared != expected:
            return _fail(result, "declared bounds disagree: " + name)
        try:
            values[name] = float(to_decimal(entry["value"]))
        except (ValueError, InvalidOperation):
            return _fail(result, "param value not numeric: " + name)
    for name in entries:
        if name not in PARAM_SPEC:
            return _fail(result, "unknown param " + str(name))
    problems = validate_values(values)
    if problems:
        result["problems"].extend(problems)
        return result
    result["status"] = "ok"
    result["values"] = values
    result["fingerprint"] = fingerprint(values)
    return result
