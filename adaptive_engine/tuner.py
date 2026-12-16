#!/usr/bin/env python3
"""Autonomous parameter tuner (iteration 011, operator authorization).

The operator removed per-change human approval and asked for strategy
adaptation. This module implements it WITHOUT removing the validity
check: the human is replaced by an automatic falsifier, not by nothing.

Protocol (every action is bounded, ledgered, and reversible):

  adapt    If the last ``adapt_loss_streak`` outcomes are all losses at
           the assumed fee tier, widen the hard stop by
           ``adapt_sl_widen`` and tighten the target by
           ``adapt_tp_tighten`` (both clipped to hard bounds, clipping
           reported). Writes one history entry carrying ``revert_to``
           values and a pre-registered falsifier, plus an autoadapt
           ledger file.

  evaluate If a pending adaptation exists, compare the post-adaptation
           outcome window against the baseline recorded at adapt time
           (mean net fraction at the assumed tier). Fewer than
           ``adapt_min_eval_trades`` outcomes => PENDING_MORE_EVIDENCE
           (keep, wait). Worse than baseline => REVERT automatically.
           Otherwise => KEEP automatically.

Nothing here touches the runtime, the account state, .env, or any
production policy. Money math uses Decimal. All writes go through
``agents.experimental_params`` so the schema contract cannot drift.

Two bounds keep the automatic adaptation safe (2026-11-30):

  drift    The hard stop may never move further than
           ``MAX_CUMULATIVE_SL_DRIFT`` away from the drift anchor its
           adaptation sequence started at, in BOTH exit modes. The
           anchor is recorded in every accepted history entry and
           ledger; a revert ends the sequence, so the next adaptation
           re-anchors on the reverted value.

  fee floor The economic fee floor (2 x fee_per_side + margin) also
           guards ATR-mode adaptations, where the target is a multiple
           of the entry ATR. The target fraction is only measurable when
           the operator supplies ``--atr-pct``; without it (and without
           the explicit ``--assume-fee-floor-pass`` override) the
           adaptation is refused instead of written unguarded.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

# The engine is path-injected: nothing here assumes the caller's repository
# layout. ADAPTIVE_ENGINE_HOME (or the working directory) is the default root;
# every entry point also takes an explicit path.
def _engine_home() -> Path:
    """Resolve the engine home lazily at call time, never at import time."""
    return Path(
        os.environ.get("ADAPTIVE_ENGINE_HOME", Path.cwd())).resolve()


from .params import (
    MIN_REWARD_RISK,
    PARAM_SPEC,
    clip_values,
    load_params_file,
    render_document,
)

def _default_params_path() -> Path:
    """Default parameter document for this home directory."""
    return _engine_home() / "params" / "params.json"


def _default_operator_inputs() -> Path:
    """Default operator fee/inventory file for this home directory."""
    return _engine_home() / "params" / "operator_inputs.json"


def _default_ledger_dir() -> Path:
    """Default adaptation ledger directory for this home directory."""
    return _engine_home() / "ledgers" / "autoadapt"
FALLBACK_MAKER_FEE = Decimal("0.0040")
# Operator-authorized guards (2026-11-28): the smallest target fraction
# that can still clear round-trip fees plus the operator margin, and the
# committed 1.3:1 reward:risk floor. Neither constant is ever relaxed.
FEE_FLOOR_MARGIN = Decimal("0.005")
RR_TARGET_RATIO = MIN_REWARD_RISK
# Cumulative-drift bound (2026-11-30): the widest hard stop, as a
# multiple of the drift anchor, that the tuner may ever write. This is a
# policy constant the operator may change; it is never relaxed silently
# and it is enforced in both exit modes.
MAX_CUMULATIVE_SL_DRIFT = Decimal("1.5")
DESCRIPTION = "Autonomous parameter tuner (iteration 011, operator auth)."


def _dec(value):
    return Decimal(str(value))


def load_maker_fee(path=None):
    """Assumed maker fee per side; declared fallback, never a guess."""
    path = Path(path) if path is not None else _default_operator_inputs()
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        return _dec(doc["maker_fee_per_side"])
    except (OSError, KeyError, ValueError):
        return FALLBACK_MAKER_FEE


def load_guard_fee(path=None):
    """Fee per side for the economic guards: the WORSE declared side.

    Execution may be maker or taker, so the guard assumes the larger of
    the two operator-declared fees. Missing or malformed data falls back
    to the declared fallback — never a guess, never zero.
    """
    path = Path(path) if path is not None else _default_operator_inputs()
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        fees = [
            _dec(doc[key])
            for key in ("maker_fee_per_side", "taker_fee_per_side")
            if key in doc
        ]
    except (OSError, ValueError, InvalidOperation):
        fees = []
    fees.append(FALLBACK_MAKER_FEE)
    return max(fees)


def load_outcomes(path):
    """Normalize an outcomes file to a list of gross fractions.

    Accepted record shapes: {"gross_fraction": x} or
    {"gross_usdc": x, "notional": y}. Anything else is a hard error.
    """
    records = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise ValueError("outcomes file is not a list")
    fractions = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError(f"outcome {index} is not an object")
        if "gross_fraction" in record:
            fractions.append(_dec(record["gross_fraction"]))
        elif "gross_usdc" in record and "notional" in record:
            notional = _dec(record["notional"])
            if notional <= 0:
                raise ValueError(f"outcome {index} notional <= 0")
            fractions.append(_dec(record["gross_usdc"]) / notional)
        else:
            raise ValueError(f"outcome {index} has no known gross field")
    return fractions


def net_fractions(fractions, maker_fee):
    round_trip = Decimal(2) * maker_fee
    return [fraction - round_trip for fraction in fractions]


def window_stats(fractions, maker_fee):
    nets = net_fractions(fractions, maker_fee)
    count = len(nets)
    mean_gross = sum(fractions, Decimal(0)) / Decimal(count)
    mean_net = sum(nets, Decimal(0)) / Decimal(count)
    losses = sum(1 for net in nets if net < 0)
    return {
        "n": count,
        "mean_gross_fraction": str(mean_gross),
        "mean_net_fraction": str(mean_net),
        "losses": losses,
    }


def _write_params(path, values, now, best_known, history):
    path = Path(path)
    document = render_document(values, now, best_known, history)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(document, indent=2, sort_keys=True), encoding="utf-8"
    )
    os.replace(tmp, path)


def _write_ledger(name, payload, ledger_dir=None):
    ledger_dir = (Path(ledger_dir) if ledger_dir is not None
                  else _default_ledger_dir())
    ledger_dir.mkdir(parents=True, exist_ok=True)
    path = ledger_dir / f"{name}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
    )
    os.replace(tmp, path)
    return path


def _read_doc(params_path):
    return json.loads(Path(params_path).read_text(encoding="utf-8"))


def _resolve_drift_anchor(history, sl_key, values):
    """Resolve the cumulative-drift anchor for the stop key.

    The anchor is the stop value the current adaptation sequence started
    from: the ``drift_anchor`` mapping recorded by the most recent
    history entry that carries one, whatever its falsifier state, so a
    KEEP evaluation does not reset the bound. A revert ends the sequence
    (its entry is marked ``reverted``), so the next adaptation re-anchors
    on the reverted value. Without a recorded anchor the current value is
    the anchor.
    """
    tail = None
    if isinstance(history, list):
        # The anchor survives KEEP evaluations: every entry of one
        # adaptation sequence carries the same anchor, so the most
        # recent entry that has one still describes this sequence.
        # Only an explicit revert ends it (the entry is then marked
        # "reverted" and the next sequence anchors on the reverted
        # value); legacy entries without an anchor reset it too.
        for candidate in reversed(history):
            if not isinstance(candidate, dict):
                break
            anchor_map = candidate.get("drift_anchor")
            if isinstance(anchor_map, dict) and sl_key in anchor_map:
                tail = candidate
                break
    if (
        tail is not None
        and tail.get("falsifier_state") != "reverted"
        and isinstance(tail.get("drift_anchor"), dict)
        and sl_key in tail["drift_anchor"]
    ):
        try:
            anchored = _dec(tail["drift_anchor"][sl_key])
        except (InvalidOperation, ValueError, TypeError):
            anchored = None
        if anchored is not None:
            return {sl_key: str(anchored)}
    return {sl_key: str(_dec(values[sl_key]))}


def do_adapt(tag, outcomes_path, now, params_path=None,
             ledger_dir=None, atr_pct=None,
             assume_fee_floor_pass=False,
             maker_fee_path=None, guard_fee_path=None):
    params_path = (Path(params_path) if params_path is not None
                   else _default_params_path())
    ledger_dir = (Path(ledger_dir) if ledger_dir is not None
                  else _default_ledger_dir())
    loaded = load_params_file(params_path)
    if loaded["status"] != "ok":
        return {"status": "error", "problems": loaded["problems"]}
    values = loaded["values"]
    if values.get("adaptive_tuner_enabled", 0.0) < 1.0:
        return {"status": "disabled", "tag": tag}
    raw = _read_doc(params_path)
    pending = [
        entry for entry in raw.get("history", [])
        if isinstance(entry, dict)
        and entry.get("falsifier_state") == "pending"
    ]
    if pending:
        ledger = _write_ledger(f"{tag}-adapt", {
            "iteration": "011-autoadapt",
            "tag": tag,
            "kind": "adapt",
            "at": now,
            "decision": "REJECTED_PENDING_EXISTS",
            "pending_tag": pending[-1].get("tag"),
            "reason": (
                "a pending falsifier exists; evaluate or resolve it "
                "before another adaptation"
            ),
        }, ledger_dir)
        return {"status": "rejected_pending_exists", "tag": tag,
                "pending_tag": pending[-1].get("tag"),
                "ledger": str(ledger)}
    maker_fee = load_maker_fee(maker_fee_path)
    fractions = load_outcomes(outcomes_path)
    streak_length = int(values["adapt_loss_streak"])
    if len(fractions) < streak_length:
        return {"status": "insufficient_outcomes",
                "n": len(fractions),
                "required_streak": streak_length}
    streak = fractions[-streak_length:]
    round_trip = Decimal(2) * maker_fee
    losses = [f for f in streak if f - round_trip < 0]
    if len(losses) != len(streak):
        return {"status": "no_adaptation",
                "reason": "loss-streak condition not met",
                "streak_nets": [str(f - round_trip) for f in streak]}
    guard_fee = load_guard_fee(guard_fee_path)
    fee_floor = Decimal(2) * guard_fee + FEE_FLOOR_MARGIN
    # The fee floor is not a tunable. A parameter value that can silently
    # switch off the floor the runbook calls hard is the hole the 2026-12-01
    # audit found; the runtime veto (agents/experimental_engine_gate.py) keeps
    # its own operator knob, but an automated adaptation never skips the guard.
    guards_on = True
    if _dec(values.get("atr_exits_enabled", 0.0)) >= 1.0:
        sl_key, tp_key = "sl_atr_mult", "tp_atr_mult"
        exit_mode = "atr"
        new_sl = _dec(values[sl_key]) + Decimal(str(PARAM_SPEC[sl_key][2]))
        new_tp = _dec(values[tp_key]) - Decimal(str(PARAM_SPEC[tp_key][2]))
        rr_floor = MIN_REWARD_RISK * new_sl
        rr_clamped = new_tp < rr_floor
        if rr_clamped:
            # A widened stop may never imply less than 1.3:1 reward —
            # the target clamps UP to the committed floor instead.
            new_tp = rr_floor
        proposed = {sl_key: new_sl, tp_key: new_tp}
    else:
        sl_key, tp_key = "sl_pct", "target_return"
        exit_mode = "percent"
        rr_clamped = False
        proposed = {
            sl_key: _dec(values[sl_key]) + _dec(values["adapt_sl_widen"]),
            tp_key: (
                _dec(values[tp_key]) - _dec(values["adapt_tp_tighten"])
            ),
        }
        if proposed[tp_key] < MIN_REWARD_RISK * proposed[sl_key]:
            ledger = _write_ledger(f"{tag}-adapt", {
                "iteration": "011-autoadapt",
                "tag": tag,
                "kind": "adapt",
                "at": now,
                "decision": "REJECTED_REWARD_RISK",
                "exit_mode": "percent",
                "proposed_sl_pct": str(proposed[sl_key]),
                "proposed_target_return": str(proposed[tp_key]),
                "min_reward_risk": str(MIN_REWARD_RISK),
                "reason": (
                    "proposed percent-mode target cannot clear the "
                    "reward:risk floor; adaptation discarded"
                ),
            }, ledger_dir)
            return {"status": "rejected_reward_risk", "tag": tag,
                    "proposed_sl_pct": str(proposed[sl_key]),
                    "proposed_target_return": str(proposed[tp_key]),
                    "min_reward_risk": str(MIN_REWARD_RISK),
                    "ledger": str(ledger)}
        if guards_on and proposed[tp_key] < fee_floor:
            ledger = _write_ledger(f"{tag}-adapt", {
                "iteration": "011-autoadapt",
                "tag": tag,
                "kind": "adapt",
                "at": now,
                "decision": "REJECTED_FEE_FLOOR",
                "proposed_target_return": str(proposed[tp_key]),
                "fee_floor": str(fee_floor),
                "guard_fee_per_side": str(guard_fee),
                "reason": (
                    "proposed target cannot clear round-trip fees plus "
                    "the operator margin; adaptation discarded"
                ),
            }, ledger_dir)
            return {"status": "rejected_fee_floor", "tag": tag,
                    "proposed_target_return": str(proposed[tp_key]),
                    "fee_floor": str(fee_floor),
                    "fee_floor_status": "breached",
                    "ledger": str(ledger)}
    # Cumulative-drift bound (both modes). The hard stop may never move
    # further than MAX_CUMULATIVE_SL_DRIFT away from its anchor, so a
    # run of loss-streak adaptations cannot walk the stop away without
    # bound. The bound is checked BEFORE clipping: a clipped proposal
    # is never the reason a write is refused.
    anchor = _resolve_drift_anchor(raw.get("history"), sl_key, values)
    max_stop = _dec(anchor[sl_key]) * MAX_CUMULATIVE_SL_DRIFT
    if proposed[sl_key] > max_stop:
        ledger = _write_ledger(f"{tag}-adapt", {
            "iteration": "011-autoadapt",
            "tag": tag,
            "kind": "adapt",
            "at": now,
            "decision": "REJECTED_CUMULATIVE_DRIFT",
            "exit_mode": exit_mode,
            "drift_anchor": dict(anchor),
            "anchor": str(_dec(anchor[sl_key])),
            "proposed": str(proposed[sl_key]),
            "max_ratio": str(MAX_CUMULATIVE_SL_DRIFT),
            "max_stop": str(max_stop),
            "reason": (
                "proposed stop exceeds the cumulative drift bound "
                "(MAX_CUMULATIVE_SL_DRIFT x the drift anchor); "
                "adaptation discarded"
            ),
        }, ledger_dir)
        return {"status": "rejected_cumulative_drift",
                "anchor": str(_dec(anchor[sl_key])),
                "proposed": str(proposed[sl_key]),
                "max_ratio": str(MAX_CUMULATIVE_SL_DRIFT),
                "ledger": str(ledger)}

    clipped, clipped_names = clip_values(proposed)
    if not clipped_names and all(
        _dec(values[name]) == clipped[name] for name in clipped
    ):
        return {"status": "saturated",
                "reason": "adaptation clipped to existing values"}

    # Fee-floor guard for ATR mode. The percent-mode guard above is
    # unchanged. In ATR mode the target fraction is only measurable when
    # the operator supplies the entry ATR fraction; without it the
    # adaptation is refused rather than written unguarded.
    fee_floor_status = "met" if guards_on else "guard_off"
    fee_floor_override = False
    if exit_mode == "atr" and guards_on:
        if assume_fee_floor_pass:
            fee_floor_status = "unmeasured"
            fee_floor_override = True
        elif atr_pct is None:
            reason = (
                "ATR-mode fee-floor guard cannot measure the entry ATR "
                "fraction; supply --atr-pct or --assume-fee-floor-pass"
            )
            ledger = _write_ledger(f"{tag}-adapt", {
                "iteration": "011-autoadapt",
                "tag": tag,
                "kind": "adapt",
                "at": now,
                "decision": "REJECTED_FEE_FLOOR_UNMEASURED",
                "exit_mode": "atr",
                "entry_atr_pct": None,
                "proposed_target_fraction": None,
                "fee_floor": str(fee_floor),
                "guard_fee_per_side": str(guard_fee),
                "reason": reason,
            }, ledger_dir)
            return {"status": "rejected_fee_floor_unmeasured", "tag": tag,
                    "exit_mode": "atr",
                    "entry_atr_pct": None,
                    "proposed_target_fraction": None,
                    "fee_floor": str(fee_floor),
                    "guard_fee_per_side": str(guard_fee),
                    "fee_floor_status": "unmeasured",
                    "reason": reason,
                    "ledger": str(ledger)}
        else:
            target_fraction = _dec(clipped[tp_key]) * _dec(atr_pct)
            if target_fraction < fee_floor:
                ledger = _write_ledger(f"{tag}-adapt", {
                    "iteration": "011-autoadapt",
                    "tag": tag,
                    "kind": "adapt",
                    "at": now,
                    "decision": "REJECTED_FEE_FLOOR",
                    "exit_mode": "atr",
                    "entry_atr_pct": str(_dec(atr_pct)),
                    "proposed_target_fraction": str(target_fraction),
                    "fee_floor": str(fee_floor),
                    "guard_fee_per_side": str(guard_fee),
                    "reason": (
                        "proposed ATR target cannot clear round-trip fees "
                        "plus the operator margin; adaptation discarded"
                    ),
                }, ledger_dir)
                return {"status": "rejected_fee_floor", "tag": tag,
                        "exit_mode": "atr",
                        "entry_atr_pct": str(_dec(atr_pct)),
                        "proposed_target_fraction": str(target_fraction),
                        "fee_floor": str(fee_floor),
                        "guard_fee_per_side": str(guard_fee),
                        "fee_floor_status": "breached",
                        "ledger": str(ledger)}
            fee_floor_status = "met"

    # The baseline must be independent of the trigger. A mean taken from the
    # same losing streak that caused the adaptation can be beaten by any less
    # bad window, so "kept" would only prove "less bad". Outcomes that predate
    # the streak are the only admissible baseline; with none, the adaptation is
    # refused rather than written against a self-referential reference.
    baseline_slice = fractions[:-streak_length]
    minimum_baseline = int(values["adapt_min_baseline_trades"])
    if len(baseline_slice) < minimum_baseline:
        return {"status": "insufficient_baseline",
                "reason": ("fewer baseline outcomes predate the trigger "
                           "streak than adapt_min_baseline_trades; an "
                           "adaptation cannot be evaluated against itself"),
                "baseline_window_n": len(baseline_slice),
                "required_baseline": minimum_baseline,
                "trigger_streak_n": streak_length}
    baseline = window_stats(baseline_slice, maker_fee)
    revert_to = {sl_key: values[sl_key], tp_key: values[tp_key]}
    entry = {
        "tag": tag,
        "kind": "adapt",
        "at": now,
        "change": {
            sl_key: f"{values[sl_key]}->{clipped[sl_key]}",
            tp_key: f"{values[tp_key]}->{clipped[tp_key]}",
        },
        "revert_to": revert_to,
        "exit_mode": exit_mode,
        "rr_floor_clamped": rr_clamped,
        "reason": (
            "loss-streak auto-adaptation (operator authorization 011; "
            "human approval replaced by automatic falsifier)"
        ),
        "falsifier": (
            "post-adaptation window mean net fraction below the "
            "recorded baseline mean net fraction with at least "
            "adapt_min_eval_trades outcomes => auto-revert"
        ),
        "falsifier_state": "pending",
        "baseline_stats": baseline,
        "baseline_window_n": len(baseline_slice),
        "outcomes_n_at_adapt": len(fractions),
        "evidence_ref": str(outcomes_path),
        "clipped": clipped_names,
        "drift_anchor": dict(anchor),
        "fee_floor_status": fee_floor_status,
        "fee_floor_override": fee_floor_override,
    }
    history = list(raw.get("history", [])) + [entry]
    merged = dict(values)
    merged.update({name: float(clipped[name]) for name in clipped})
    _write_params(params_path, merged, now, raw.get("best_known"),
                  history)
    ledger = _write_ledger(f"{tag}-adapt", {
        "iteration": "011-autoadapt",
        "tag": tag,
        "kind": "adapt",
        "at": now,
        "change": entry["change"],
        "revert_to": revert_to,
        "exit_mode": exit_mode,
        "rr_floor_clamped": rr_clamped,
        "baseline_stats": baseline,
        "baseline_window_n": len(baseline_slice),
        "outcomes_n_at_adapt": len(fractions),
        "falsifier": entry["falsifier"],
        "falsifier_state": "pending",
        "decision": "PENDING_EVALUATION",
        "fee_tier": str(maker_fee),
        "drift_anchor": dict(anchor),
        "fee_floor_status": fee_floor_status,
        "fee_floor_override": fee_floor_override,
    }, ledger_dir)
    return {"status": "adapted", "tag": tag, "change": entry["change"],
            "exit_mode": exit_mode, "rr_floor_clamped": rr_clamped,
            "baseline_stats": baseline, "ledger": str(ledger),
            "clipped": clipped_names,
            "drift_anchor": dict(anchor),
            "baseline_window_n": len(baseline_slice),
            "outcomes_n_at_adapt": len(fractions),
            "fee_floor_status": fee_floor_status,
            "fee_floor_override": fee_floor_override}


def do_evaluate(tag, outcomes_path, now, params_path=None,
                ledger_dir=None, maker_fee_path=None):
    params_path = (Path(params_path) if params_path is not None
                   else _default_params_path())
    ledger_dir = (Path(ledger_dir) if ledger_dir is not None
                  else _default_ledger_dir())
    loaded = load_params_file(params_path)
    if loaded["status"] != "ok":
        return {"status": "error", "problems": loaded["problems"]}
    values = loaded["values"]
    raw = _read_doc(params_path)
    history = raw.get("history", [])
    pending = [e for e in history
               if isinstance(e, dict)
               and e.get("falsifier_state") == "pending"]
    if not pending:
        return {"status": "nothing_pending", "tag": tag}
    entry = pending[-1]
    maker_fee = load_maker_fee(maker_fee_path)
    fractions = load_outcomes(outcomes_path)
    minimum = int(values["adapt_min_eval_trades"])
    start = entry.get("outcomes_n_at_adapt")
    if not isinstance(start, int) or isinstance(start, bool) or start < 0:
        return {"status": "stale_pending_entry",
                "reason": ("pending entry predates the disjoint-baseline "
                           "contract; re-run --adapt so the post window is "
                           "measured on outcomes the change actually saw")}
    post_slice = fractions[start:]
    if len(post_slice) < minimum:
        return {"status": "pending_more_evidence",
                "n": len(post_slice), "required": minimum,
                "outcomes_at_adapt": start}
    post = window_stats(post_slice, maker_fee)
    baseline_net = _dec(entry["baseline_stats"]["mean_net_fraction"])
    post_net = _dec(post["mean_net_fraction"])
    if post_net < baseline_net:
        reverted = dict(values)
        for name, value in entry["revert_to"].items():
            reverted[name] = value
        entry["falsifier_state"] = "reverted"
        entry["evaluated_at"] = now
        entry["post_stats"] = post
        _write_params(params_path, reverted, now,
                      raw.get("best_known"), history)
        ledger = _write_ledger(f"{tag}-evaluate", {
            "iteration": "011-autoadapt", "tag": tag,
            "kind": "evaluate", "at": now,
            "baseline_net": str(baseline_net),
            "post_net": str(post_net),
            "post_stats": post,
            "decision": "REVERTED(auto)",
        }, ledger_dir)
        return {"status": "reverted", "tag": tag,
                "baseline_net": str(baseline_net),
                "post_net": str(post_net), "ledger": str(ledger)}
    entry["falsifier_state"] = "kept"
    entry["evaluated_at"] = now
    entry["post_stats"] = post
    _write_params(params_path, values, now, raw.get("best_known"),
                  history)
    ledger = _write_ledger(f"{tag}-evaluate", {
        "iteration": "011-autoadapt", "tag": tag,
        "kind": "evaluate", "at": now,
        "baseline_net": str(baseline_net),
        "post_net": str(post_net),
        "post_stats": post,
        "decision": "KEPT(auto)",
    }, ledger_dir)
    return {"status": "kept", "tag": tag,
            "baseline_net": str(baseline_net),
            "post_net": str(post_net), "ledger": str(ledger)}


def _utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv=None):
    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument("--adapt", action="store_true")
    parser.add_argument("--evaluate", action="store_true")
    parser.add_argument("--outcomes", required=True)
    parser.add_argument("--tag", default="auto")
    parser.add_argument("--now", default=None)
    parser.add_argument("--params", default=str(_default_params_path()))
    parser.add_argument("--ledger-dir", default=str(_default_ledger_dir()))
    parser.add_argument(
        "--atr-pct", default=None,
        help="entry ATR as a fraction of price (ATR exit mode only). "
             "Lets the fee-floor guard measure the proposed ATR target.",
    )
    parser.add_argument(
        "--assume-fee-floor-pass", action="store_true",
        help="explicit operator override: assume the ATR-mode fee floor "
             "is met without measuring it.",
    )
    args = parser.parse_args(argv)
    now = args.now or _utcnow()
    atr_pct = None
    if args.atr_pct is not None:
        try:
            atr_pct = Decimal(str(args.atr_pct).strip())
        except (InvalidOperation, ValueError):
            atr_pct = None
        if atr_pct is None or not atr_pct.is_finite() or atr_pct <= 0:
            report = {
                "status": "error",
                "problems": [
                    "--atr-pct must be a finite positive decimal number"
                ],
            }
            print(json.dumps(report, indent=2, sort_keys=True))
            return 2
    if args.adapt:
        report = do_adapt(args.tag, args.outcomes, now, args.params,
                          args.ledger_dir, atr_pct=atr_pct,
                          assume_fee_floor_pass=args.assume_fee_floor_pass)
    elif args.evaluate:
        report = do_evaluate(args.tag, args.outcomes, now, args.params,
                             args.ledger_dir)
    else:
        parser.error("choose --adapt or --evaluate")
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get("status") != "error" else 2


if __name__ == "__main__":
    sys.exit(main())
