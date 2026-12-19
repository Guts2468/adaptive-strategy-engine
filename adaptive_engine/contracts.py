"""Explicit integration contract for host-supplied dicts.

This module is additive: it documents and validates the plain-dict shapes the
existing engine modules already accept. It never changes runtime behavior,
wire formats, or blocking decisions in ``entry``, ``gate``, ``tuner`` or
``trailing``.

Shared host computation mapping
-------------------------------
A host normally computes one set of market indicators and derives two views:

* ``AnalystReport`` carries per-timeframe summaries under
  ``multi_timeframe.per_tf[timeframe]`` (labels and percent/count fields for
  ``entry.evaluate_entry_policy``), the top-level ``current_price``, and a
  ``raw_indicators`` dict for exit reachability and the near-band fallback.
* ``GateIndicators`` is that same ``raw_indicators`` dict viewed by
  ``gate.review_candidate``: raw price/index values plus ``atr_pct`` as a
  PERCENT number (``gate.indicator_votes`` divides it by 100 to obtain the
  internal ``atr_fraction`` fraction). The canonical host ATR input is
  ``raw_indicators.atr_pct`` only; top-level ``atr_pct``/``atr_fraction`` and
  ``raw_indicators.atr_fraction`` are not accepted inputs and are flagged by
  the validators as ambiguous.

Lookalike names are not interchangeable across modules:

* entry reads ``sentiment`` (canonical label); ``news_sentiment`` is legacy
  tolerated context only and ``order_book_tiebreaker`` is tolerated context
  only. Neither is read by the current ``entry.py`` runtime.
* entry reads ``price_change_pct`` (PERCENT), ``rsi`` (index points),
  ``consecutive_higher_closes`` (count), and prices (``bb_lower``).
* gate reads ``raw_indicators.atr_pct`` (PERCENT) and divides it to a
  FRACTION internally; its ``bb_*``/EMA/MACD fields are price units. MACD
  histogram fields are compared by sign/zero-crossing only, never converted to
  percent.
* ``trailing`` policy percent fields are PERCENT above entry, while
  ``min_increment_bps`` is BASIS POINTS.
* ``OutcomeRecord.gross_fraction`` and tuner params are FRACTIONS
  (0.015 = 1.5%); entry decision stop/target fields are PERCENT
  (1.5 = 1.5%).

Dormant host-owned params (``vol_gate_enabled``, ``fee_gate_enabled``,
``veto_bearish_block``, ``vol_scale``, ``trailing_atr_mult``) remain in
``PARAM_SPEC`` for schema compatibility. The engine persists and validates
them but does not enforce them; hosts must enforce or ignore them consciously.

Use :func:`pct_to_fraction` / :func:`fraction_to_pct` at those boundaries
instead of guessing by hand.
"""

from decimal import Decimal, InvalidOperation
from typing import Any, TypedDict

from .trailing import DEFAULT_POLICY, TRAIL_CALCULATION

NumberLike = str | int | float | Decimal

DORMANT_HOST_OWNED_PARAMS = frozenset({
    "vol_gate_enabled",
    "fee_gate_enabled",
    "veto_bearish_block",
    "vol_scale",
    "trailing_atr_mult",
})


class PerTimeframeReport(TypedDict, total=False):
    """Per-timeframe entry-policy summary for ``multi_timeframe.per_tf[tf]``.

    Every key below is read from ``entry.py``; which timeframes require which
    key is listed in the field comments and enforced by
    :func:`validate_analyst_report`.
    """

    bias: str  # 4h only. Closed-candle regime label: BULLISH|NEUTRAL|BEARISH.
    ema_trend: str  # 15m/1h/4h. Label: BULLISH|BEARISH|... (MISSING default).
    rsi: NumberLike  # 1h. RSI index points, 0..100 (not a fraction/percent).
    macd_histogram: NumberLike  # 1h/4h. MACD histogram in PRICE units.
    macd_histogram_previous: NumberLike  # 1h. Previous MACD histogram, price units.
    macd_histogram_delta: NumberLike  # 1h/4h. Histogram change, price units.
    price_change_pct: NumberLike  # 1h/4h. PERCENT price change (1.0 = 1%).
    consecutive_higher_closes: NumberLike  # 1h. COUNT of consecutive higher closes.
    bb_lower: NumberLike  # 1h. Lower Bollinger band in PRICE units.


class EntryDecision(TypedDict, total=False):
    """Decision dict consumed/returned by ``entry.evaluate_entry_policy``.

    Passed separately as the second argument; it is not nested inside the
    analyst report by the engine API. Shown in ``examples/analyst_report.json``
    under a convenience ``decision`` key for the runnable example only.
    """

    action: str  # Read by enforce_entry_policy: only "BUY" is policed.
    product_id: str  # Read by build_entry_policy_shadow (fallback report.product_id).
    stop_loss_pct: NumberLike  # PERCENT of entry price (1.5 = 1.5%).
    take_profit_pct: NumberLike  # PERCENT of entry price (3.0 = 3.0%).
    reasoning: str  # Read when a blocked BUY is rewritten to HOLD.
    confidence: str  # Written/overwritten by enforce_entry_policy on block.
    setup_quality: str  # Written/overwritten by enforce_entry_policy on block.
    trade_size_usd: NumberLike  # Written to 0 by enforce_entry_policy on block.
    entry_policy: dict[str, Any]  # Written by enforce_entry_policy verdict.
    entry_policy_blocked_action: str  # Written by enforce_entry_policy on block.


class GateIndicators(TypedDict, total=False):
    """The ``raw_indicators`` dict read by ``gate.indicator_votes``.

    Units are raw values unless noted. ``atr_pct`` is the only ATR input read
    by the gate; it is PERCENT and is divided by 100 to the internal
    ``atr_fraction`` FRACTION. No top-level ATR key is read by gate.py today.
    """

    current_price: NumberLike  # PRICE units; must be > 0 for a vote.
    ema_fast: NumberLike  # PRICE units.
    ema_slow: NumberLike  # PRICE units.
    macd_histogram: NumberLike  # PRICE units.
    rsi: NumberLike  # Index points, 0..100 (not a fraction).
    bb_upper: NumberLike  # PRICE units.
    bb_middle: NumberLike  # PRICE units.
    bb_lower: NumberLike  # PRICE units.
    atr_pct: NumberLike  # PERCENT of price; canonical ATR input; gate derives atr_fraction.
    recent_48_candle_range_pct: NumberLike  # PERCENT; read by entry, not gate.
    error: str  # If present, gate treats raw_indicators as unavailable (no opinion).


class MultiTimeframeReport(TypedDict, total=False):
    per_tf: dict[str, PerTimeframeReport]


class AnalystReport(TypedDict, total=False):
    """Analyst report dict consumed by ``entry.evaluate_entry_policy``.

    ``sentiment`` is the canonical label actually read by
    ``entry._sentiment_label`` (string or object with ``label``).
    ``news_sentiment`` is legacy tolerated context only and
    ``order_book_tiebreaker`` is tolerated context only; neither is read by
    the current entry.py code and neither is required by the validator.
    """

    product_id: str  # Optional; fallback id in build_entry_policy_shadow.
    current_price: NumberLike  # PRICE units; top-level price read by entry.
    sentiment: str | dict[str, Any]  # Canonical string label or {"label": ...}.
    news_sentiment: str | dict[str, Any]  # Legacy tolerated context; never read by entry.py.
    order_book_tiebreaker: Any  # Tolerated context; never read by entry.py; no runtime effect.
    multi_timeframe: MultiTimeframeReport
    raw_indicators: GateIndicators
    decision: EntryDecision  # Example bundle only; engine takes decision separately.


class OutcomeRecord(TypedDict, total=False):
    """One sorted outcome record accepted by ``tuner.load_outcomes``.

    Either ``gross_fraction`` (FRACTION of notional) or both ``gross_usdc``
    and ``notional`` (money units, notional > 0) is required. Extras such as
    id/timestamp/symbol/regime are accepted and ignored by the tuner today.
    """

    gross_fraction: NumberLike  # FRACTION (0.012 = 1.2% of notional).
    gross_usdc: NumberLike  # Quote-currency P&L amount.
    notional: NumberLike  # Quote-currency notional; must be > 0.
    id: str | int  # Tolerated extra; ignored by tuner.
    timestamp: str | int | float  # Tolerated extra; ignored by tuner.
    symbol: str  # Tolerated extra; ignored by tuner.
    regime: str  # Tolerated extra; ignored by tuner.


class TrailingPolicy(TypedDict, total=False):
    """Policy keys merged over ``trailing.DEFAULT_POLICY``.

    Percent fields are PERCENT (3.0 = 3.0%); ``min_increment_bps`` is BASIS
    POINTS (5 = 5 bps). ``calculation`` must equal ``peak_price_percent_v1``.
    """

    calculation: str  # Must be "peak_price_percent_v1".
    activation_pct: NumberLike  # PERCENT above entry required to arm.
    pullback_pct: NumberLike  # PERCENT below candidate peak for the trail.
    fee_floor_pct: NumberLike  # PERCENT above entry; trail never goes below it.
    min_increment_bps: NumberLike  # BASIS POINTS minimum improvement to reprice.


class TrailingState(TypedDict, total=False):
    """Persisted per-position trail state read from/written by the host.

    ``plan_trail`` reads only ``highest_trail`` (ratchet floor). ``armed`` is
    informational state documented by trailing.py and is not read by
    ``plan_trail``; the host persists both for its watcher.
    """

    highest_trail: str  # Decimal string; blank/None means no prior ratchet.
    armed: bool  # Informational persisted flag; not read by plan_trail.


class TrailingResult(TypedDict):
    """Document returned by ``trailing.plan_trail`` (exact key set)."""

    status: str  # IDLE|ARMED|RATCHET|EXIT|RECONCILIATION_REQUIRED
    trail_price: str | None  # Decimal string when a trail exists, else None.
    peak_price: str  # Candidate peak decimal string or "".
    reason: str | None  # Reason code or None.
    activation_pct: str  # Effective policy activation percent as text.
    pullback_pct: str  # Effective policy pullback percent as text.


def _finite_number(value: Any) -> bool:
    """True for a finite int/float/str/Decimal number, never bool/None."""
    if isinstance(value, bool) or value is None:
        return False
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        return False
    return parsed.is_finite()


def _check_number(errors: list[str], path: str, value: Any) -> None:
    if not _finite_number(value):
        errors.append(f"{path} must be a finite number (got {value!r})")


def _check_text(errors: list[str], path: str, value: Any) -> None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{path} must be a non-empty string (got {value!r})")


def validate_analyst_report(report: Any) -> list[str]:
    """Return human-readable errors for an analyst report; never raises.

    Validates the fields actually read by ``entry.py`` (including the shared
    ``raw_indicators`` fields) plus the optional example-bundled decision
    (core action/stop/take fields are validated when that bundle is present).
    """
    errors: list[str] = []
    try:
        if not isinstance(report, dict):
            return ["analyst report must be an object"]

        current_price = report.get("current_price")
        if "current_price" not in report:
            errors.append("current_price is required")
        else:
            _check_number(errors, "current_price", current_price)

        if "sentiment" not in report:
            errors.append(
                "sentiment is required (string or object with label); "
                "news_sentiment is not read by entry.py"
            )
        else:
            sentiment = report.get("sentiment")
            if isinstance(sentiment, dict):
                if "label" not in sentiment:
                    errors.append("sentiment.label is required")
                elif not isinstance(sentiment.get("label"), str):
                    errors.append("sentiment.label must be a string")
            elif not isinstance(sentiment, str):
                errors.append("sentiment must be a string or object with label")

        multi = report.get("multi_timeframe")
        if not isinstance(multi, dict):
            errors.append("multi_timeframe is required and must be an object")
        else:
            per_tf = multi.get("per_tf")
            if not isinstance(per_tf, dict):
                errors.append(
                    "multi_timeframe.per_tf is required and must be an object"
                )
            else:
                required_numeric = {
                    "15m": (),
                    "1h": (
                        "rsi",
                        "macd_histogram",
                        "macd_histogram_previous",
                        "macd_histogram_delta",
                        "price_change_pct",
                        "consecutive_higher_closes",
                        "bb_lower",
                    ),
                    "4h": (
                        "macd_histogram",
                        "macd_histogram_delta",
                        "price_change_pct",
                    ),
                }
                all_numeric = (
                    "rsi",
                    "macd_histogram",
                    "macd_histogram_previous",
                    "macd_histogram_delta",
                    "price_change_pct",
                    "consecutive_higher_closes",
                    "bb_lower",
                )
                for tf in ("15m", "1h", "4h"):
                    block = per_tf.get(tf)
                    if not isinstance(block, dict):
                        errors.append(
                            f"multi_timeframe.per_tf.{tf} is required and "
                            "must be an object"
                        )
                        continue
                    prefix = f"multi_timeframe.per_tf.{tf}"
                    if "ema_trend" not in block:
                        errors.append(f"{prefix}.ema_trend is required")
                    else:
                        _check_text(errors, f"{prefix}.ema_trend", block.get("ema_trend"))
                    if tf == "4h":
                        if "bias" not in block:
                            errors.append(f"{prefix}.bias is required")
                        else:
                            _check_text(errors, f"{prefix}.bias", block.get("bias"))
                    for key in required_numeric[tf]:
                        if key not in block:
                            errors.append(f"{prefix}.{key} is required")
                        else:
                            _check_number(errors, f"{prefix}.{key}", block.get(key))
                    for key in all_numeric:
                        if key in block and key not in required_numeric[tf]:
                            _check_number(errors, f"{prefix}.{key}", block.get(key))

        raw = report.get("raw_indicators")
        if not isinstance(raw, dict):
            errors.append("raw_indicators is required and must be an object")
        else:
            for gate_error in validate_gate_report(report):
                errors.append(gate_error)
            if "recent_48_candle_range_pct" not in raw:
                errors.append(
                    "raw_indicators.recent_48_candle_range_pct is required"
                )
            else:
                _check_number(
                    errors,
                    "raw_indicators.recent_48_candle_range_pct",
                    raw.get("recent_48_candle_range_pct"),
                )

        if "decision" in report:
            decision = report.get("decision")
            if not isinstance(decision, dict):
                errors.append("decision, when present, must be an object")
            else:
                if "action" not in decision:
                    errors.append("decision.action is required")
                else:
                    _check_text(errors, "decision.action", decision.get("action"))
                for key in ("stop_loss_pct", "take_profit_pct"):
                    if key not in decision:
                        errors.append(f"decision.{key} is required")
                    else:
                        _check_number(errors, f"decision.{key}", decision.get(key))
    except Exception as exc:  # Validators must never raise on hostile input.
        errors.append(f"analyst report validation failed: {exc}")
    return errors


def validate_gate_report(report: Any) -> list[str]:
    """Return human-readable errors for a gate report; never raises.

    Requires the ``raw_indicators`` numeric fields read by
    ``gate.indicator_votes``. Units: prices/MACD in price units, RSI in index
    points, ``atr_pct`` in PERCENT.
    """
    errors: list[str] = []
    try:
        if not isinstance(report, dict):
            return ["gate report must be an object"]
        raw = report.get("raw_indicators")
        if not isinstance(raw, dict):
            return ["raw_indicators is required and must be an object"]
        required = (
            "current_price",
            "ema_fast",
            "ema_slow",
            "macd_histogram",
            "rsi",
            "bb_upper",
            "bb_middle",
            "bb_lower",
            "atr_pct",
        )
        for key in required:
            if key not in raw:
                errors.append(f"raw_indicators.{key} is required")
            else:
                _check_number(errors, f"raw_indicators.{key}", raw.get(key))
        if "atr_fraction" in raw:
            errors.append(
                "raw_indicators.atr_fraction is not an input; "
                "provide raw_indicators.atr_pct (PERCENT)"
            )
        for key in ("atr_pct", "atr_fraction"):
            if key in report:
                errors.append(
                    f"{key} is not a top-level input; "
                    "provide raw_indicators.atr_pct (PERCENT)"
                )
        if raw.get("current_price") is not None and _finite_number(
            raw.get("current_price")
        ):
            if Decimal(str(raw.get("current_price")).strip()) <= 0:
                errors.append("raw_indicators.current_price must be > 0")
        if raw.get("atr_pct") is not None and _finite_number(raw.get("atr_pct")):
            if Decimal(str(raw.get("atr_pct")).strip()) <= 0:
                errors.append("raw_indicators.atr_pct must be > 0")
    except Exception as exc:
        errors.append(f"gate report validation failed: {exc}")
    return errors


def _finite_decimal(value: Any) -> Decimal | None:
    """Parse a finite Decimal; refuse bool/None/junk. Mirrors trailing.py."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def validate_outcome_record(record: Any) -> list[str]:
    """Return human-readable errors for one OutcomeRecord; never raises.

    Accepts a finite ``gross_fraction``, or finite ``gross_usdc`` plus finite
    ``notional`` with ``notional > 0``. Extra keys are accepted and ignored.
    """
    errors: list[str] = []
    try:
        if not isinstance(record, dict):
            return ["outcome record must be an object"]
        if "gross_fraction" in record:
            if not _finite_number(record.get("gross_fraction")):
                errors.append(
                    "gross_fraction must be a finite number "
                    f"(got {record.get('gross_fraction')!r})"
                )
            return errors
        if "gross_usdc" in record and "notional" in record:
            _check_number(errors, "gross_usdc", record.get("gross_usdc"))
            _check_number(errors, "notional", record.get("notional"))
            notional = _finite_decimal(record.get("notional"))
            if notional is not None and notional <= 0:
                errors.append("notional must be > 0")
            return errors
        errors.append(
            "outcome record requires finite gross_fraction, or finite "
            "gross_usdc plus finite notional > 0"
        )
    except Exception as exc:
        errors.append(f"outcome record validation failed: {exc}")
    return errors


def validate_outcomes(records: Any) -> list[str]:
    """Return human-readable errors for an outcomes list; never raises."""
    errors: list[str] = []
    try:
        if not isinstance(records, list):
            return ["outcomes must be a list"]
        for index, record in enumerate(records):
            for error in validate_outcome_record(record):
                errors.append(f"outcome {index}: {error}")
    except Exception as exc:
        errors.append(f"outcomes validation failed: {exc}")
    return errors


def validate_trailing_policy(policy: Any) -> list[str]:
    """Return human-readable errors for a TrailingPolicy; never raises.

    Partial dicts merge over ``trailing.DEFAULT_POLICY``. ``None`` is treated
    as the default policy, matching ``trailing.plan_trail``.
    """
    errors: list[str] = []
    try:
        if policy is None:
            merged = dict(DEFAULT_POLICY)
        elif isinstance(policy, dict):
            merged = dict(DEFAULT_POLICY)
            merged.update(policy)
        else:
            return ["trailing policy must be an object"]

        if merged.get("calculation") != TRAIL_CALCULATION:
            errors.append(
                "calculation must be "
                f"{TRAIL_CALCULATION!r} (got {merged.get('calculation')!r})"
            )

        activation = _finite_decimal(merged.get("activation_pct"))
        pullback = _finite_decimal(merged.get("pullback_pct"))
        fee_floor = _finite_decimal(merged.get("fee_floor_pct"))
        increment = _finite_decimal(merged.get("min_increment_bps"))

        if activation is None or activation <= 0:
            errors.append(
                "activation_pct must be a finite number > 0 "
                f"(got {merged.get('activation_pct')!r})"
            )
        if pullback is None or pullback <= 0:
            errors.append(
                "pullback_pct must be a finite number > 0 "
                f"(got {merged.get('pullback_pct')!r})"
            )
        if fee_floor is None or fee_floor < 0:
            errors.append(
                "fee_floor_pct must be a finite number >= 0 "
                f"(got {merged.get('fee_floor_pct')!r})"
            )
        if increment is None or increment < 0:
            errors.append(
                "min_increment_bps must be a finite number >= 0 "
                f"(got {merged.get('min_increment_bps')!r})"
            )

        if (
            activation is not None
            and pullback is not None
            and fee_floor is not None
            and fee_floor > 0
            and pullback > 0
        ):
            hundred = Decimal("100")
            one = Decimal("1")
            denom = one - pullback / hundred
            if denom <= 0:
                errors.append(
                    "pullback_pct must be < 100 when fee_floor_pct > 0"
                )
            else:
                required = ((one + fee_floor / hundred) / denom - one) * hundred
                if activation < required:
                    errors.append(
                        "activation_pct must clear the fee floor with room "
                        "for the pullback "
                        f"(activation_pct={activation}, required>={required})"
                    )
    except Exception as exc:
        errors.append(f"trailing policy validation failed: {exc}")
    return errors


def validate_trailing_state(state: Any) -> list[str]:
    """Return human-readable errors for a TrailingState; never raises.

    ``highest_trail`` may be absent, blank, or None, or a finite positive
    decimal string/number, matching ``trailing.plan_trail``. ``armed``, if
    present, must be a bool.
    """
    errors: list[str] = []
    try:
        if not isinstance(state, dict):
            return ["trailing state must be an object"]
        if "highest_trail" in state:
            raw_highest = state.get("highest_trail")
            if isinstance(raw_highest, str) and not raw_highest.strip():
                raw_highest = None
            if raw_highest is not None:
                highest = _finite_decimal(raw_highest)
                if highest is None or highest <= 0:
                    errors.append(
                        "highest_trail must be a finite positive number "
                        f"(got {state.get('highest_trail')!r})"
                    )
        if "armed" in state and not isinstance(state.get("armed"), bool):
            errors.append(
                f"armed must be a bool (got {state.get('armed')!r})"
            )
    except Exception as exc:
        errors.append(f"trailing state validation failed: {exc}")
    return errors


def pct_to_fraction(value: NumberLike) -> Decimal:
    """Convert a PERCENT number (1.5 = 1.5%) to a Decimal FRACTION (0.015)."""
    return Decimal(str(value).strip()) / Decimal("100")


def fraction_to_pct(value: NumberLike) -> Decimal:
    """Convert a FRACTION (0.015) to a Decimal PERCENT number (1.5)."""
    return Decimal(str(value).strip()) * Decimal("100")


__all__ = [
    "AnalystReport",
    "DORMANT_HOST_OWNED_PARAMS",
    "EntryDecision",
    "GateIndicators",
    "MultiTimeframeReport",
    "NumberLike",
    "OutcomeRecord",
    "PerTimeframeReport",
    "TrailingPolicy",
    "TrailingResult",
    "TrailingState",
    "fraction_to_pct",
    "pct_to_fraction",
    "validate_analyst_report",
    "validate_gate_report",
    "validate_outcome_record",
    "validate_outcomes",
    "validate_trailing_policy",
    "validate_trailing_state",
]
