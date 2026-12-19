"""Integration contract tests: examples, validators, and stub-host cycles."""

import contextlib
import copy
import io
import importlib.util
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from adaptive_engine import contracts, entry, params, tuner

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"


def _load_example(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def _load_stub_host():
    spec = importlib.util.spec_from_file_location(
        "stub_host", EXAMPLES / "stub_host.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class IntegrationContractTests(unittest.TestCase):
    def test_example_report_passes_validators_and_is_eligible(self):
        report = _load_example("analyst_report.json")
        self.assertEqual(contracts.validate_analyst_report(report), [])
        self.assertEqual(contracts.validate_gate_report(report), [])
        decision = dict(report["decision"])
        verdict = entry.evaluate_entry_policy(report, decision)
        self.assertEqual(verdict["status"], "ELIGIBLE", verdict)
        self.assertTrue(verdict["eligible"])
        self.assertEqual(verdict["reason_codes"], ["POLICY_REQUIREMENTS_MET"])

    def test_example_params_and_outcomes_load_through_public_apis(self):
        with tempfile.TemporaryDirectory() as tmp:
            params_path = Path(tmp) / "params.json"
            params_path.write_text(
                (EXAMPLES / "params.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            loaded = params.load_params_file(params_path)
            self.assertEqual(loaded["status"], "ok", loaded)
            fractions = tuner.load_outcomes(EXAMPLES / "outcomes.json")
            self.assertEqual(len(fractions), 9)
            self.assertGreaterEqual(
                len(fractions) - 3,
                int(loaded["values"]["adapt_min_baseline_trades"]),
            )

    def test_validators_flag_deleted_keys_and_nonfinite_values(self):
        report = _load_example("analyst_report.json")
        deleted = copy.deepcopy(report)
        del deleted["multi_timeframe"]["per_tf"]["1h"]["rsi"]
        self.assertTrue(contracts.validate_analyst_report(deleted))

        gate_deleted = copy.deepcopy(report)
        del gate_deleted["raw_indicators"]["current_price"]
        self.assertTrue(contracts.validate_gate_report(gate_deleted))

        nonfinite = copy.deepcopy(report)
        nonfinite["raw_indicators"]["rsi"] = "NaN"
        nonfinite["raw_indicators"]["atr_pct"] = "inf"
        gate_errors = contracts.validate_gate_report(nonfinite)
        self.assertEqual(
            gate_errors,
            [
                "raw_indicators.rsi must be a finite number (got 'NaN')",
                "raw_indicators.atr_pct must be a finite number (got 'inf')",
            ],
        )
        self.assertTrue(contracts.validate_analyst_report(nonfinite))

        nonfinite_tf = copy.deepcopy(report)
        nonfinite_tf["multi_timeframe"]["per_tf"]["1h"]["macd_histogram"] = "NaN"
        self.assertTrue(contracts.validate_analyst_report(nonfinite_tf))

        decision_deleted = copy.deepcopy(report)
        del decision_deleted["decision"]["stop_loss_pct"]
        self.assertTrue(contracts.validate_analyst_report(decision_deleted))

    def test_contract_decisions_for_sentiment_atr_and_dormant_params(self):
        report = _load_example("analyst_report.json")
        legacy = copy.deepcopy(report)
        legacy.pop("sentiment")
        legacy["news_sentiment"] = {"label": "BEARISH"}
        self.assertTrue(
            any(
                "sentiment is required" in error
                for error in contracts.validate_analyst_report(legacy)
            )
        )
        context = copy.deepcopy(report)
        context["order_book_tiebreaker"] = {"imbalance": "0.42"}
        self.assertEqual(contracts.validate_analyst_report(context), [])
        self.assertTrue(
            entry.evaluate_entry_policy(context, context["decision"])["eligible"]
        )

        top_atr = copy.deepcopy(report)
        top_atr["atr_pct"] = "1.5"
        top_atr["atr_fraction"] = "0.015"
        self.assertEqual(
            contracts.validate_gate_report(top_atr),
            [
                "atr_pct is not a top-level input; "
                "provide raw_indicators.atr_pct (PERCENT)",
                "atr_fraction is not a top-level input; "
                "provide raw_indicators.atr_pct (PERCENT)",
            ],
        )
        raw_fraction = copy.deepcopy(report)
        raw_fraction["raw_indicators"]["atr_fraction"] = "0.015"
        self.assertEqual(
            contracts.validate_gate_report(raw_fraction),
            [
                "raw_indicators.atr_fraction is not an input; "
                "provide raw_indicators.atr_pct (PERCENT)"
            ],
        )
        self.assertTrue(contracts.validate_analyst_report(raw_fraction))

        self.assertNotIn("atr_fraction", contracts.GateIndicators.__annotations__)
        self.assertEqual(
            contracts.DORMANT_HOST_OWNED_PARAMS,
            {
                "vol_gate_enabled",
                "fee_gate_enabled",
                "veto_bearish_block",
                "vol_scale",
                "trailing_atr_mult",
            },
        )
        self.assertTrue(
            contracts.DORMANT_HOST_OWNED_PARAMS <= set(params.PARAM_SPEC)
        )

    def test_validators_never_raise_on_malformed_inputs(self):
        for value in (None, [], "not a dict", 3):
            self.assertTrue(contracts.validate_analyst_report(value))
            self.assertTrue(contracts.validate_gate_report(value))
            self.assertTrue(contracts.validate_outcome_record(value))
            if value == []:
                self.assertEqual(contracts.validate_outcomes(value), [])
            else:
                self.assertTrue(contracts.validate_outcomes(value))
            if value is None:
                self.assertEqual(contracts.validate_trailing_policy(value), [])
            else:
                self.assertTrue(contracts.validate_trailing_policy(value))
            self.assertTrue(contracts.validate_trailing_state(value))

    def test_new_validators_are_exported(self):
        for name in (
            "validate_outcome_record",
            "validate_outcomes",
            "validate_trailing_policy",
            "validate_trailing_state",
        ):
            self.assertIn(name, contracts.__all__)
            self.assertTrue(callable(getattr(contracts, name)))

    def test_example_outcomes_pass_new_validators(self):
        records = _load_example("outcomes.json")
        self.assertEqual(contracts.validate_outcomes(records), [])
        for record in records:
            self.assertEqual(contracts.validate_outcome_record(record), [])

    def test_validate_outcome_record_accepts_fraction_or_usdc_notional(self):
        self.assertEqual(
            contracts.validate_outcome_record({"gross_fraction": "0.012"}),
            [],
        )
        self.assertEqual(
            contracts.validate_outcome_record(
                {"gross_usdc": "0.60", "notional": "50"}
            ),
            [],
        )
        self.assertEqual(
            contracts.validate_outcome_record(
                {
                    "gross_fraction": "0.012",
                    "id": "o-001",
                    "timestamp": "2026-12-01T00:00:00Z",
                    "symbol": "BTC-USD",
                    "regime": "BULLISH",
                }
            ),
            [],
        )

    def test_validate_outcome_record_flags_missing_wrong_and_nonfinite(self):
        self.assertTrue(contracts.validate_outcome_record({}))
        self.assertTrue(
            contracts.validate_outcome_record({"gross_fraction": "NaN"})
        )
        self.assertTrue(
            contracts.validate_outcome_record(
                {"gross_usdc": "0.60", "notional": "0"}
            )
        )
        self.assertTrue(
            contracts.validate_outcome_record(
                {"gross_usdc": "inf", "notional": "50"}
            )
        )
        self.assertTrue(
            contracts.validate_outcome_record({"gross_usdc": "0.60"})
        )
        self.assertTrue(contracts.validate_outcome_record("not a dict"))

    def test_validate_outcomes_requires_a_list_and_checks_each_element(self):
        self.assertTrue(contracts.validate_outcomes({"gross_fraction": "0.1"}))
        errors = contracts.validate_outcomes(
            [{"gross_fraction": "0.012"}, {"gross_fraction": "NaN"}, "bad"]
        )
        self.assertTrue(any("1" in error for error in errors), errors)
        self.assertTrue(any("2" in error for error in errors), errors)

    def test_validate_trailing_policy_accepts_defaults_and_partial_dicts(self):
        self.assertEqual(contracts.validate_trailing_policy(None), [])
        self.assertEqual(contracts.validate_trailing_policy({}), [])
        self.assertEqual(
            contracts.validate_trailing_policy({"activation_pct": "3.0"}),
            [],
        )
        self.assertEqual(
            contracts.validate_trailing_policy(
                {
                    "calculation": "peak_price_percent_v1",
                    "activation_pct": "3.0",
                    "pullback_pct": "0.6",
                    "fee_floor_pct": "2.3",
                    "min_increment_bps": "5",
                }
            ),
            [],
        )
        self.assertEqual(
            contracts.validate_trailing_policy(
                {"fee_floor_pct": "0", "activation_pct": "0.1"}
            ),
            [],
        )

    def test_validate_trailing_policy_flags_invalid_fields(self):
        self.assertTrue(
            contracts.validate_trailing_policy(
                {"calculation": "other_calc"}
            )
        )
        self.assertTrue(
            contracts.validate_trailing_policy({"activation_pct": "0"})
        )
        self.assertTrue(
            contracts.validate_trailing_policy({"pullback_pct": "-1"})
        )
        self.assertTrue(
            contracts.validate_trailing_policy({"fee_floor_pct": "-0.1"})
        )
        self.assertTrue(
            contracts.validate_trailing_policy({"min_increment_bps": "-1"})
        )
        self.assertTrue(
            contracts.validate_trailing_policy({"activation_pct": "NaN"})
        )
        self.assertTrue(
            contracts.validate_trailing_policy(
                {"activation_pct": "2.0", "fee_floor_pct": "2.3"}
            )
        )
        self.assertTrue(contracts.validate_trailing_policy("not a dict"))

    def test_validate_trailing_state_accepts_blank_and_positive_highest(self):
        self.assertEqual(contracts.validate_trailing_state({}), [])
        self.assertEqual(
            contracts.validate_trailing_state({"highest_trail": None}),
            [],
        )
        self.assertEqual(
            contracts.validate_trailing_state({"highest_trail": ""}),
            [],
        )
        self.assertEqual(
            contracts.validate_trailing_state({"highest_trail": "  "}),
            [],
        )
        self.assertEqual(
            contracts.validate_trailing_state({"highest_trail": "101.5"}),
            [],
        )
        self.assertEqual(
            contracts.validate_trailing_state(
                {"highest_trail": 101.5, "armed": True}
            ),
            [],
        )

    def test_validate_trailing_state_flags_invalid_fields(self):
        self.assertTrue(
            contracts.validate_trailing_state({"highest_trail": "0"})
        )
        self.assertTrue(
            contracts.validate_trailing_state({"highest_trail": "-1"})
        )
        self.assertTrue(
            contracts.validate_trailing_state({"highest_trail": "NaN"})
        )
        self.assertTrue(
            contracts.validate_trailing_state({"armed": "yes"})
        )
        self.assertTrue(contracts.validate_trailing_state(["not", "a", "dict"]))
        self.assertTrue(contracts.validate_trailing_state(None))

    def test_unit_helpers_return_decimals(self):
        self.assertEqual(
            contracts.pct_to_fraction("1.5"), Decimal("0.015")
        )
        self.assertEqual(
            contracts.fraction_to_pct("0.039"), Decimal("3.9")
        )
        self.assertIsInstance(contracts.pct_to_fraction(2), Decimal)
        self.assertIsInstance(contracts.fraction_to_pct("0.2"), Decimal)

    def test_stub_host_cycle_keeps_good_window_and_reverts_bad_window(self):
        stub_host = _load_stub_host()
        with contextlib.redirect_stdout(io.StringIO()):
            kept = stub_host.run_cycle("keep")
            reverted = stub_host.run_cycle("revert")
        self.assertEqual(kept["adapt"], "adapted")
        self.assertEqual(kept["evaluate"], "kept")
        self.assertEqual(Decimal(str(kept["sl_atr_mult"])), Decimal("1.75"))
        self.assertEqual(reverted["adapt"], "adapted")
        self.assertEqual(reverted["evaluate"], "reverted")
        self.assertEqual(Decimal(str(reverted["sl_atr_mult"])), Decimal("1.5"))
        self.assertTrue(kept["gate_allowed"])
        self.assertEqual(kept["trailing"], "RATCHET")


if __name__ == "__main__":
    unittest.main(verbosity=2)
