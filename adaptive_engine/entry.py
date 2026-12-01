"""Pure deterministic opening-BUY admissibility policy.

This module consumes only caller-supplied Strategy and Analyst data. It has no
environment, filesystem, clock, network, account-state, sizing, or order
authority. SELL and HOLD decisions are outside its scope.
"""

from __future__ import annotations

import copy
from decimal import Decimal, InvalidOperation


ENTRY_POLICY_SCHEMA_VERSION = 3
ENTRY_POLICY_NAME = "closed-4h-regime-entry-v3"
REQUIRED_TIMEFRAMES = ("15m", "1h", "4h")
OVERSOLD_RSI_EXCLUSIVE_MAX = Decimal("50")
NEAR_LOWER_BAND_MULT = Decimal("1.05")
CONTINUATION_MIN_HIGHER_CLOSES = 1
MIN_RISK_REWARD = Decimal("1.3")
SHADOW_DEFAULT_STOP_LOSS_PCT = Decimal("2.0")
SHADOW_DEFAULT_TAKE_PROFIT_PCT = Decimal("4.0")
SHADOW_AUTHORITY = "entry_policy_shadow_observe_only"
_REACHABILITY_CODES = (
    "VOLATILITY_EVIDENCE_MISSING",
    "EXIT_TARGET_INVALID",
    "STOP_LOSS_OUTSIDE_OBSERVED_REACH",
    "TAKE_PROFIT_OUTSIDE_OBSERVED_REACH",
    "RISK_REWARD_BELOW_1_3",
)


def _decimal(value) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def _text(value) -> str:
    return str(value or "").strip().upper()


def _decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _sentiment_label(report: dict) -> str:
    sentiment = report.get("sentiment")
    raw = sentiment.get("label") if isinstance(sentiment, dict) else sentiment
    label = _text(raw)
    if label in {"", "NO_DATA", "NONE", "UNKNOWN", "NEUTRAL"}:
        return "NEUTRAL"
    if "BEAR" in label:
        return "BEARISH"
    if "BULL" in label:
        return "BULLISH"
    return "NEUTRAL"


def _timeframe_map(report: dict) -> dict:
    mtf = report.get("multi_timeframe")
    per_tf = mtf.get("per_tf") if isinstance(mtf, dict) else None
    return per_tf if isinstance(per_tf, dict) else {}


def classify_closed_4h_regime(per_tf) -> dict:
    """Classify last-closed 4h bias for live A1 gating and C2 observation.

    Closed-candle provenance remains Analyst's build_closed_contiguous_4h_frame.
    This helper reads only per_tf['4h'] and must not import Analyst, pandas,
    or four_hour_bars. Do not use report-level bias (alignment overlay).
    """
    frame = per_tf if isinstance(per_tf, dict) else {}
    four_hour = frame.get("4h")
    if not isinstance(four_hour, dict):
        return {
            "regime": "UNAVAILABLE",
            "blocks_long": True,
            "reason_code": "CLOSED_4H_REGIME_UNAVAILABLE",
        }
    bias = _text(four_hour.get("bias"))
    if bias in {"BULLISH", "NEUTRAL"}:
        return {"regime": bias, "blocks_long": False, "reason_code": None}
    if bias == "BEARISH":
        return {
            "regime": "BEARISH",
            "blocks_long": True,
            "reason_code": "CLOSED_4H_BEARISH",
        }
    return {
        "regime": "UNAVAILABLE",
        "blocks_long": True,
        "reason_code": "CLOSED_4H_REGIME_UNAVAILABLE",
    }


def _tf_decimal(tf: dict, key: str) -> Decimal | None:
    return _decimal(tf.get(key)) if isinstance(tf, dict) else None


def _near_lower_band(report: dict, one_hour: dict) -> bool:
    raw = report.get("raw_indicators")
    raw = raw if isinstance(raw, dict) else {}
    price = _decimal(report.get("current_price"))
    lower = _tf_decimal(one_hour, "bb_lower")
    if lower is None:
        lower = _decimal(raw.get("bb_lower"))
    return (
        price is not None
        and lower is not None
        and price > 0
        and lower > 0
        and price <= lower * NEAR_LOWER_BAND_MULT
    )


def _momentum_triggers(report: dict, per_tf: dict) -> list[str]:
    one_hour = per_tf.get("1h") if isinstance(per_tf.get("1h"), dict) else {}
    four_hour = per_tf.get("4h") if isinstance(per_tf.get("4h"), dict) else {}

    rsi = _tf_decimal(one_hour, "rsi")
    macd_1h = _tf_decimal(one_hour, "macd_histogram")
    previous_1h = _tf_decimal(one_hour, "macd_histogram_previous")
    delta_1h = _tf_decimal(one_hour, "macd_histogram_delta")
    change_1h = _tf_decimal(one_hour, "price_change_pct")
    higher_1h = _tf_decimal(one_hour, "consecutive_higher_closes")

    macd_4h = _tf_decimal(four_hour, "macd_histogram")
    delta_4h = _tf_decimal(four_hour, "macd_histogram_delta")
    change_4h = _tf_decimal(four_hour, "price_change_pct")

    triggers = []
    if (
        rsi is not None
        and rsi < OVERSOLD_RSI_EXCLUSIVE_MAX
        and _near_lower_band(report, one_hour)
        and delta_1h is not None
        and delta_1h > 0
        and change_1h is not None
        and change_1h > 0
    ):
        triggers.append("OVERSOLD_BOUNCE")

    if (
        previous_1h is not None
        and macd_1h is not None
        and previous_1h <= 0 < macd_1h
        and macd_4h is not None
        and macd_4h > 0
    ):
        triggers.append("BULLISH_MACD_CROSS")

    if (
        macd_1h is not None
        and macd_4h is not None
        and macd_1h > 0
        and macd_4h > 0
        and delta_1h is not None
        and delta_4h is not None
        and delta_1h >= 0
        and delta_4h >= 0
        and change_1h is not None
        and change_4h is not None
        and change_1h > 0
        and change_4h > 0
        and higher_1h is not None
        and higher_1h >= CONTINUATION_MIN_HIGHER_CLOSES
    ):
        triggers.append("TREND_CONTINUATION")

    if (
        macd_1h is not None
        and macd_1h > 0
        and delta_1h is not None
        and delta_1h >= 0
        and change_1h is not None
        and change_1h > 0
    ):
        triggers.append("MACD_1H_RISING")

    return triggers


def _exit_reachability(report: dict, decision: dict | None) -> tuple[dict, list[str]]:
    raw = report.get("raw_indicators")
    raw = raw if isinstance(raw, dict) else {}
    atr_pct = _decimal(raw.get("atr_pct"))
    recent_range = _decimal(raw.get("recent_48_candle_range_pct"))
    stop = _decimal((decision or {}).get("stop_loss_pct"))
    take = _decimal((decision or {}).get("take_profit_pct"))

    result = {
        "status": "UNAVAILABLE",
        "atr_pct": _decimal_text(atr_pct),
        "recent_48h_range_pct": _decimal_text(recent_range),
        "reachability_pct": None,
        "stop_loss_pct": _decimal_text(stop),
        "take_profit_pct": _decimal_text(take),
    }
    reasons = []
    if (
        atr_pct is None
        or recent_range is None
        or atr_pct <= 0
        or recent_range <= 0
    ):
        reasons.append("VOLATILITY_EVIDENCE_MISSING")
        return result, reasons

    reach = max(recent_range, atr_pct * Decimal("2"))
    result["reachability_pct"] = _decimal_text(reach)
    if stop is None or stop <= 0 or take is None or take <= 0:
        result["status"] = "INVALID_TARGETS"
        reasons.append("EXIT_TARGET_INVALID")
        return result, reasons

    outside_reach = []
    if stop > reach:
        outside_reach.append("STOP_LOSS_OUTSIDE_OBSERVED_REACH")
    if take > reach:
        outside_reach.append("TAKE_PROFIT_OUTSIDE_OBSERVED_REACH")
    reasons.extend(outside_reach)
    risk_reward_invalid = take / stop < MIN_RISK_REWARD
    if risk_reward_invalid:
        reasons.append("RISK_REWARD_BELOW_1_3")

    if outside_reach:
        result["status"] = "OUTSIDE_OBSERVED_REACH"
    elif risk_reward_invalid:
        result["status"] = "INVALID_RISK_REWARD"
    else:
        result["status"] = "REACHABLE"
    return result, reasons


def evaluate_entry_policy(analyst_report: dict, decision: dict | None = None) -> dict:
    """Return the deterministic verdict for one proposed opening BUY.

    Missing or malformed required evidence blocks the BUY. The result is JSON
    serializable and intentionally compact enough to persist as entry context.
    """
    report = analyst_report if isinstance(analyst_report, dict) else {}
    per_tf = _timeframe_map(report)
    reasons = []

    missing = [label for label in REQUIRED_TIMEFRAMES
               if not isinstance(per_tf.get(label), dict)]
    if missing:
        reasons.append("TIMEFRAME_EVIDENCE_MISSING")

    four_hour = per_tf.get("4h") if isinstance(per_tf.get("4h"), dict) else {}
    dominant_bias = _text(four_hour.get("bias")) or "MISSING"
    classified = classify_closed_4h_regime(per_tf)
    if classified["blocks_long"]:
        reasons.append(classified["reason_code"])

    dissenting = []
    missing_ema = []
    ema_by_timeframe = {}
    for label in REQUIRED_TIMEFRAMES:
        tf = per_tf.get(label) if isinstance(per_tf.get(label), dict) else {}
        ema = _text(tf.get("ema_trend")) or "MISSING"
        ema_by_timeframe[label] = ema
        if ema == "MISSING":
            missing_ema.append(label)
        elif ema != "BULLISH":
            dissenting.append(label)
    # A1: EMA lists stay observational. Do not append DISSENTING_EMA or
    # EMA_EVIDENCE_MISSING to reasons.
    advisory_15m_ema = ema_by_timeframe.get("15m") or "MISSING"

    triggers = _momentum_triggers(report, per_tf)
    if not triggers:
        reasons.append("MOMENTUM_TRIGGER_ABSENT")

    sentiment = _sentiment_label(report)
    if sentiment == "BEARISH":
        reasons.append("BEARISH_NEWS_RISK")
        news_role = "BEARISH_RISK_BLOCKER"
    elif sentiment == "BULLISH":
        news_role = "BULLISH_TIEBREAKER_ONLY"
    else:
        news_role = "NEUTRAL_NO_POSITIVE_WEIGHT"

    reachability, reachability_reasons = _exit_reachability(report, decision)
    reasons.extend(reachability_reasons)

    # Preserve first occurrence order while keeping deterministic reason codes.
    reasons = list(dict.fromkeys(reasons))
    eligible = not reasons
    return {
        "schema_version": ENTRY_POLICY_SCHEMA_VERSION,
        "policy": ENTRY_POLICY_NAME,
        "status": "ELIGIBLE" if eligible else "BLOCKED",
        "eligible": eligible,
        "reason_codes": ["POLICY_REQUIREMENTS_MET"] if eligible else reasons,
        "dominant_4h_bias": dominant_bias,
        "ema_by_timeframe": ema_by_timeframe,
        "dissenting_ema_timeframes": dissenting,
        "missing_ema_timeframes": missing_ema,
        "momentum_triggers": triggers,
        "oversold_rsi_exclusive_max": _decimal_text(
            OVERSOLD_RSI_EXCLUSIVE_MAX),
        "order_book_role": "TIEBREAKER_CONTEXT_ONLY",
        "news_label": sentiment,
        "news_role": news_role,
        "exit_reachability": reachability,
        "advisory_15m_ema": advisory_15m_ema,
    }


def _policy_scoring_decision(decision: dict | None) -> dict:
    scored = dict(decision) if isinstance(decision, dict) else {}
    if _decimal(scored.get("stop_loss_pct")) is None:
        scored["stop_loss_pct"] = SHADOW_DEFAULT_STOP_LOSS_PCT
    if _decimal(scored.get("take_profit_pct")) is None:
        scored["take_profit_pct"] = SHADOW_DEFAULT_TAKE_PROFIT_PCT
    return scored


def build_entry_policy_shadow(
    analyst_report: dict,
    decision: dict | None = None,
) -> dict:
    """Build the observational keep-list shadow. Live gating is A2 v3."""
    report = analyst_report if isinstance(analyst_report, dict) else {}
    scored = _policy_scoring_decision(decision)
    live = evaluate_entry_policy(report, scored)
    reasons = [
        code for code in live.get("reason_codes") or []
        if code != "POLICY_REQUIREMENTS_MET"
    ]
    per_tf = _timeframe_map(report)
    classified = classify_closed_4h_regime(per_tf)
    fifteen_minute = per_tf.get("15m") if isinstance(per_tf.get("15m"), dict) else {}
    ema_15m = _text(fifteen_minute.get("ema_trend"))
    timeframes_present = "TIMEFRAME_EVIDENCE_MISSING" not in reasons
    closed_4h_not_bearish = classified["blocks_long"] is False
    closed_4h_bullish_v1 = classified["regime"] == "BULLISH"
    ema_and = (
        not live.get("dissenting_ema_timeframes")
        and not live.get("missing_ema_timeframes")
    )
    momentum_trigger = bool(live.get("momentum_triggers"))
    news_not_bearish = "BEARISH_NEWS_RISK" not in reasons
    reachable = not any(code in reasons for code in _REACHABILITY_CODES)
    would_have_proposed = all((
        timeframes_present,
        closed_4h_not_bearish,
        momentum_trigger,
        news_not_bearish,
        reachable,
    ))
    ema_lists = list(live.get("dissenting_ema_timeframes") or []) + list(
        live.get("missing_ema_timeframes") or [])
    only_15m_ema_block = (
        live.get("eligible") is False
        and would_have_proposed
        and bool(reasons)
        and set(reasons) <= {"DISSENTING_EMA", "EMA_EVIDENCE_MISSING"}
        and ema_lists == ["15m"]
    )
    action = _text((decision or {}).get("action"))
    model_hold = (
        action == "HOLD"
        and live.get("eligible") is True
        and would_have_proposed
    )
    product_id = str(
        (decision or {}).get("product_id")
        or report.get("product_id")
        or ""
    )
    return {
        "authority": SHADOW_AUTHORITY,
        "mode": "observational",
        "action": "none",
        "product_id": product_id,
        "regime_4h": classified["regime"],
        "timeframes_present": timeframes_present,
        "closed_4h_not_bearish": closed_4h_not_bearish,
        "closed_4h_bullish_v1": closed_4h_bullish_v1,
        "ema_and_15m_1h_4h": ema_and,
        "ema_15m_advisory": ema_15m == "BULLISH",
        "momentum_trigger": momentum_trigger,
        "news_not_bearish": news_not_bearish,
        "reachable_1_3r": reachable,
        "would_have_proposed": would_have_proposed,
        "ema_and_15m_1h_4h_was_the_only_live_block": only_15m_ema_block,
        "model_hold_despite_shadow_propose": model_hold,
        "live_eligible": live.get("eligible") is True,
        "reason_codes": list(live.get("reason_codes") or []),
    }


def enforce_entry_policy(decision: dict, analyst_report: dict) -> dict:
    """Attach the policy verdict and turn an ineligible BUY into a safe HOLD."""
    candidate = copy.deepcopy(decision) if isinstance(decision, dict) else {}
    if _text(candidate.get("action")) != "BUY":
        return candidate

    verdict = evaluate_entry_policy(analyst_report, candidate)
    candidate["entry_policy"] = verdict
    if verdict["eligible"]:
        return candidate

    original_reasoning = str(candidate.get("reasoning") or "").strip()
    codes = ", ".join(verdict["reason_codes"])
    candidate.update({
        "action": "HOLD",
        "confidence": "LOW",
        "setup_quality": "C",
        "trade_size_usd": 0,
        "entry_policy_blocked_action": "BUY",
        "reasoning": (
            f"Deterministic entry policy blocked BUY ({codes})."
            + (f" Model rationale: {original_reasoning}" if original_reasoning else "")
        ),
    })
    return candidate


__all__ = [
    "CONTINUATION_MIN_HIGHER_CLOSES",
    "ENTRY_POLICY_NAME",
    "ENTRY_POLICY_SCHEMA_VERSION",
    "NEAR_LOWER_BAND_MULT",
    "OVERSOLD_RSI_EXCLUSIVE_MAX",
    "build_entry_policy_shadow",
    "classify_closed_4h_regime",
    "enforce_entry_policy",
    "evaluate_entry_policy",
]
