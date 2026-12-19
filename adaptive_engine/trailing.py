"""Pure trailing take-profit ratchet decision function.

Coinbase Advanced Trade spot has no trailing order type, so a trailing
take-profit has to be ratcheted client side: raise a resting SELL as
price makes new highs, then sell on the pullback. This module is that
decision function and nothing else.

It performs no I/O, no network access, no filesystem access, no clock
reads, and no broker calls. The watcher that owns the trail state file,
the account lock, and the order placement is a separate caller. This
module also does not quantize: the caller quantizes the returned trail
price to the product tick size.

Decision vocabulary (the returned "status"):

  IDLE                     the activation threshold is not reached yet
  ARMED                    armed; the trail is held, no re-price needed
  RATCHET                  armed; the trail was re-priced upward
  EXIT                     the current price reached the trail
  RECONCILIATION_REQUIRED  the inputs are unusable or inconsistent

Policy keys (strings, merged over DEFAULT_POLICY):

  calculation        the calculation identity; only TRAIL_CALCULATION
  activation_pct     percent above entry that arms the trail
  pullback_pct       percent below the candidate peak that sets the trail
  fee_floor_pct      percent above entry the trail may never go below
  min_increment_bps  smallest trail improvement worth a re-price

The fee floor exists because a trail below entry plus round-trip fees
would exit at a guaranteed loss. A floor of zero lowers the bound to
entry itself: the trail never sells below entry.

Caller state (or None) is the persisted trail state for one position:

  {"highest_trail": "<decimal string>", "armed": true|false}

The "armed" flag is informational; arming is always derived from the
prices so a persisted peak cannot disarm a trail that is still armed.
The "highest_trail" value is the ratchet floor: the returned trail never
drops below it.
"""

from decimal import Decimal, InvalidOperation

TRAIL_CALCULATION = "peak_price_percent_v1"

DEFAULT_POLICY = {
    "calculation": TRAIL_CALCULATION,
    # Activation must clear the fee floor with room for the pullback: a trail
    # below entry+fees that arms is an instant fee-negative exit.
    "activation_pct": "3.0",
    # percent below peak: exit level
    "pullback_pct": "0.6",
    "fee_floor_pct": "2.3",
    "min_increment_bps": "5",
}

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")
TEN_THOUSAND = Decimal("10000")

STATUS_IDLE = "IDLE"
STATUS_ARMED = "ARMED"
STATUS_RATCHET = "RATCHET"
STATUS_EXIT = "EXIT"
STATUS_RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"

SOURCE_PULLBACK = "pullback"
SOURCE_FEE_FLOOR = "fee_floor"
SOURCE_STATE_HIGHEST_TRAIL = "state_highest_trail"


def _finite_decimal(value):
    """Convert with the repo convention; refuse bool, None, and junk."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() else None


def _plain(value):
    """Render a Decimal in plain notation without rounding it.

    The exact value is preserved; only trailing fractional zeros are
    dropped so the caller and the operator read one canonical string.
    """
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _text(value, fallback):
    """Report a policy value as a string without inventing a number."""
    if isinstance(value, str):
        return value
    if value is None:
        return fallback
    return str(value)


def _resolve_policy(policy):
    """Return (merged, values, error).

    merged is the effective policy mapping used for reporting, values is
    the parsed (activation, pullback, fee floor, increment) tuple, and
    error is the refusal reason or None.
    """
    if policy is None:
        merged = dict(DEFAULT_POLICY)
    elif isinstance(policy, dict):
        merged = dict(DEFAULT_POLICY)
        merged.update(policy)
    else:
        return None, None, "invalid_policy"

    if merged.get("calculation") != TRAIL_CALCULATION:
        return merged, None, "unsupported_calculation"

    activation = _finite_decimal(merged.get("activation_pct"))
    pullback = _finite_decimal(merged.get("pullback_pct"))
    fee_floor = _finite_decimal(merged.get("fee_floor_pct"))
    increment = _finite_decimal(merged.get("min_increment_bps"))

    if activation is None or activation <= ZERO:
        return merged, None, "invalid_policy"
    if pullback is None or pullback <= ZERO:
        return merged, None, "invalid_policy"
    if fee_floor is None or fee_floor < ZERO:
        return merged, None, "invalid_policy"
    if increment is None or increment < ZERO:
        return merged, None, "invalid_policy"
    # Activation must be far enough above the fee floor that, at the exact
    # arming price, the pullback trail still clears entry + round-trip fees.
    # Otherwise the fee floor would lift the trail above market and the next
    # evaluation would sell at a fee-negative price. A pullback of 100% or
    # more makes that arming-price inequality undefined, so refuse it instead
    # of letting Decimal raise.
    if fee_floor > ZERO:
        denom = ONE - pullback / HUNDRED
        if denom <= ZERO:
            return merged, None, "invalid_policy"
        required = (
            (ONE + fee_floor / HUNDRED) / denom - ONE
        ) * HUNDRED
        if activation < required:
            return merged, None, "activation_below_fee_floor"

    values = (activation, pullback, fee_floor, increment)
    return merged, values, None


def _result(status, trail_price, peak_price, reason,
            activation_text, pullback_text):
    """Build the returned document. The key set never changes."""
    return {
        "status": status,
        "trail_price": trail_price,
        "peak_price": peak_price,
        "reason": reason,
        "activation_pct": activation_text,
        "pullback_pct": pullback_text,
    }


def plan_trail(*, entry_price=None, peak_price=None, current_price=None,
               policy=None, state=None):
    """Decide the trailing take-profit state for one position.

    Returns a document with exactly the keys status, trail_price,
    peak_price, reason, activation_pct, and pullback_pct. The returned
    peak_price is the candidate peak, that is max(peak_price,
    current_price), so a ratchet follows price up. It is the empty string
    when no candidate peak could be derived. The returned trail_price is
    a decimal string when a trail exists and None otherwise.

    Bad data never raises and never invents a price: it returns
    RECONCILIATION_REQUIRED with a specific reason.
    """
    merged, values, error = _resolve_policy(policy)
    activation_text = _text(
        merged.get("activation_pct") if merged else None,
        DEFAULT_POLICY["activation_pct"],
    )
    pullback_text = _text(
        merged.get("pullback_pct") if merged else None,
        DEFAULT_POLICY["pullback_pct"],
    )

    if error is not None:
        return _result(
            STATUS_RECONCILIATION_REQUIRED, None, "", error,
            activation_text, pullback_text,
        )

    activation, pullback, fee_floor, increment = values

    entry = _finite_decimal(entry_price)
    peak = _finite_decimal(peak_price)
    current = _finite_decimal(current_price)

    candidate = None
    if peak is not None and current is not None:
        candidate = max(peak, current)
    peak_text = _plain(candidate) if candidate is not None else ""

    if entry is None or entry <= ZERO:
        return _result(
            STATUS_RECONCILIATION_REQUIRED, None, peak_text,
            "invalid_entry_price", activation_text, pullback_text,
        )
    if peak is None or peak <= ZERO:
        return _result(
            STATUS_RECONCILIATION_REQUIRED, None, peak_text,
            "invalid_peak_price", activation_text, pullback_text,
        )
    if current is None or current <= ZERO:
        return _result(
            STATUS_RECONCILIATION_REQUIRED, None, peak_text,
            "invalid_current_price", activation_text, pullback_text,
        )
    if peak < entry:
        return _result(
            STATUS_RECONCILIATION_REQUIRED, None, peak_text,
            "peak_below_entry", activation_text, pullback_text,
        )

    highest = None
    if isinstance(state, dict):
        raw_highest = state.get("highest_trail")
        if isinstance(raw_highest, str) and not raw_highest.strip():
            raw_highest = None
        if raw_highest is not None:
            highest = _finite_decimal(raw_highest)
            if highest is None or highest <= ZERO:
                return _result(
                    STATUS_RECONCILIATION_REQUIRED, None, peak_text,
                    "invalid_state_highest_trail",
                    activation_text, pullback_text,
                )

    gain_pct = (candidate - entry) / entry * HUNDRED
    if gain_pct < activation:
        return _result(
            STATUS_IDLE, None, peak_text, "activation_not_reached",
            activation_text, pullback_text,
        )

    trail = candidate * (ONE - pullback / HUNDRED)
    source = SOURCE_PULLBACK
    floor_trail = entry * (ONE + fee_floor / HUNDRED)
    if floor_trail > trail:
        trail = floor_trail
        source = SOURCE_FEE_FLOOR
    if highest is not None and highest > trail:
        trail = highest
        source = SOURCE_STATE_HIGHEST_TRAIL

    trail_text = _plain(trail)

    if current <= trail:
        return _result(
            STATUS_EXIT, trail_text, peak_text,
            "exit_current_at_or_below_trail_" + source,
            activation_text, pullback_text,
        )

    if highest is None:
        return _result(
            STATUS_RATCHET, trail_text, peak_text, "ratchet_" + source,
            activation_text, pullback_text,
        )

    improvement_bps = (trail / highest - ONE) * TEN_THOUSAND
    if improvement_bps >= increment:
        return _result(
            STATUS_RATCHET, trail_text, peak_text, "ratchet_" + source,
            activation_text, pullback_text,
        )
    return _result(
        STATUS_ARMED, trail_text, peak_text,
        "armed_no_reprice_" + source,
        activation_text, pullback_text,
    )
