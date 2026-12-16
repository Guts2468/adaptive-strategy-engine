#!/usr/bin/env python3
"""Runnable stdlib-only demo host for the adaptive-strategy-engine contract.

This is a demonstration host, not a trading system. Sizing, broker order
placement, persisted trailing watcher state, and the outcome recorder are
printed stubs clearly marked as HOST RESPONSIBILITY.

examples/params.json was generated from params.DEFAULTS, not hand-edited:
  python3 -c 'import json, pathlib; from adaptive_engine import params; pathlib.Path("examples/params.json").write_text(json.dumps(params.render_document(dict(params.DEFAULTS), "2026-12-01T00:00:00Z"), indent=2, sort_keys=True), encoding="utf-8")'
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adaptive_engine import contracts, entry, gate, params, trailing, tuner

EXAMPLES = Path(__file__).resolve().parent


def _load_example(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def _write_records(path, records):
    path.write_text(
        json.dumps(records, indent=2, sort_keys=True), encoding="utf-8"
    )


def run_cycle(path="keep"):
    """Run one full host cycle in a fresh temp directory.

    ``path`` is "keep" or "revert": it only chooses the post-change outcome
    window the stub recorder appends before ``tuner.do_evaluate``.
    """
    report_doc = _load_example("analyst_report.json")
    report_errors = contracts.validate_analyst_report(report_doc)
    gate_errors = contracts.validate_gate_report(report_doc)
    if report_errors or gate_errors:
        raise SystemExit(
            "example fixtures failed validation: "
            + "; ".join(report_errors + gate_errors)
        )
    decision = dict(report_doc.get("decision", {}))
    report = dict(report_doc)
    report.pop("decision", None)  # the example bundles it; the API takes it separately

    enforced = entry.enforce_entry_policy(decision, report)
    verdict = enforced["entry_policy"]
    print(
        "entry:",
        verdict["status"],
        "eligible=", verdict["eligible"],
        "triggers=", verdict["momentum_triggers"],
    )
    if not verdict["eligible"]:
        raise SystemExit("example report is not an eligible BUY")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        params_dir = root / "params"
        params_dir.mkdir(parents=True)
        shutil.copyfile(EXAMPLES / "params.json", params_dir / "params.json")
        shutil.copyfile(
            EXAMPLES / "operator_inputs.json",
            params_dir / "operator_inputs.json",
        )
        params_path = params_dir / "params.json"
        fees_path = params_dir / "operator_inputs.json"
        ledger_dir = root / "ledgers"
        outcomes_path = root / "outcomes.json"
        records = _load_example("outcomes.json")
        _write_records(outcomes_path, records)

        allowed, incident = gate.review_candidate(
            report,
            params_path=params_path,
            enabled=True,
            fee_path=fees_path,
        )
        print("gate: allowed=", allowed, "incident=", incident)
        if not allowed:
            raise SystemExit("example candidate was vetoed by the gate")

        # HOST RESPONSIBILITY (stub): position sizing and broker order placement.
        print(
            "[HOST STUB] sizing/order placement: would submit BUY",
            enforced.get("product_id") or report.get("product_id"),
            "notional=", enforced.get("trade_size_usd"),
        )

        trail = trailing.plan_trail(
            entry_price="100", peak_price="104", current_price="106"
        )
        print(
            "trailing:", trail["status"],
            "trail_price=", trail["trail_price"],
            "reason=", trail["reason"],
        )
        # HOST RESPONSIBILITY (stub): persist TrailingState and reconcile/replace
        # the resting SELL order for each plan_trail status.
        print(
            "[HOST STUB] trailing watcher: would persist state and reconcile "
            "broker order for status", trail["status"],
        )

        atr_pct = report["raw_indicators"]["atr_pct"]
        adapt_report = tuner.do_adapt(
            "example-adapt",
            str(outcomes_path),
            "2026-12-01T12:00:00Z",
            str(params_path),
            str(ledger_dir),
            atr_pct=contracts.pct_to_fraction(atr_pct),
            maker_fee_path=str(fees_path),
            guard_fee_path=str(fees_path),
        )
        print("adapt:", adapt_report["status"])
        if adapt_report["status"] != "adapted":
            raise SystemExit(f"adaptation did not happen: {adapt_report}")

        # HOST RESPONSIBILITY (stub): append the post-change outcome window to
        # the append-only outcomes stream after the adaptation.
        loaded = params.load_params_file(params_path)
        required = int(loaded["values"]["adapt_min_eval_trades"])
        post_value = "0.050" if path == "keep" else "-0.050"
        post_records = [
            {
                "id": f"post-{index:03d}",
                "timestamp": f"2026-12-02T00:{index // 60 % 60:02d}:"
                             f"{index % 60:02d}Z",
                "symbol": "BTC-USD",
                "regime": "BULLISH" if path == "keep" else "BEARISH",
                "gross_fraction": post_value,
            }
            for index in range(required)
        ]
        records.extend(post_records)
        _write_records(outcomes_path, records)
        print(
            "[HOST STUB] outcome recorder: appended",
            len(post_records), "post-change records",
        )

        evaluate_report = tuner.do_evaluate(
            "example-evaluate",
            str(outcomes_path),
            "2026-12-01T18:00:00Z",
            str(params_path),
            str(ledger_dir),
            maker_fee_path=str(fees_path),
        )
        print("evaluate:", evaluate_report["status"])
        final_sl = params.load_params_file(params_path)["values"]["sl_atr_mult"]
        print("sl_atr_mult after evaluate:", final_sl)
        return {
            "path": path,
            "entry": verdict["status"],
            "gate_allowed": allowed,
            "trailing": trail["status"],
            "adapt": adapt_report["status"],
            "evaluate": evaluate_report["status"],
            "sl_atr_mult": final_sl,
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--path", choices=("keep", "revert", "both"), default="both",
        help="post-change outcome window to exercise (default: both)",
    )
    args = parser.parse_args(argv)
    modes = ("keep", "revert") if args.path == "both" else (args.path,)
    results = []
    for mode in modes:
        print(f"--- {mode} path ---")
        results.append(run_cycle(mode))
    for result in results:
        print(
            "VERDICT:", result["path"],
            "adapt=", result["adapt"],
            "evaluate=", result["evaluate"],
            "sl_atr_mult=", result["sl_atr_mult"],
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
