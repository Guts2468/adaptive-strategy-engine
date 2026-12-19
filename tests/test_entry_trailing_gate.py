"""Entry eligibility, trailing decision and runtime-veto tests."""

import json
import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from adaptive_engine import entry, gate, params, trailing


class EntryPolicyTests(unittest.TestCase):
    def test_empty_report_is_blocked_for_missing_evidence(self):
        verdict = entry.evaluate_entry_policy({})
        self.assertFalse(verdict["eligible"])
        self.assertEqual(verdict["status"], "BLOCKED")
        self.assertIn("TIMEFRAME_EVIDENCE_MISSING", verdict["reason_codes"])

    def test_verdict_is_json_serialisable_and_deterministic(self):
        first = entry.evaluate_entry_policy({})
        second = entry.evaluate_entry_policy({})
        self.assertEqual(json.dumps(first, sort_keys=True),
                         json.dumps(second, sort_keys=True))

    def test_enforce_entry_policy_never_promotes_a_blocked_decision(self):
        verdict = entry.evaluate_entry_policy({})
        decision = {"action": "BUY", "trade_size_usd": 50}
        enforced = entry.enforce_entry_policy(decision, {})
        self.assertEqual(enforced.get("action"), "HOLD")
        self.assertIs(verdict["eligible"], False)


class TrailingTests(unittest.TestCase):
    def test_missing_prices_require_reconciliation(self):
        result = trailing.plan_trail()
        self.assertEqual(result["status"], "RECONCILIATION_REQUIRED")
        self.assertEqual(result["reason"], "invalid_entry_price")
        self.assertIsNone(result["trail_price"])

    def test_pullback_at_100_percent_with_fee_floor_requires_reconciliation(self):
        result = trailing.plan_trail(
            entry_price="100", peak_price="110", current_price="105",
            policy={"fee_floor_pct": "2.3", "pullback_pct": "100"},
        )
        self.assertEqual(result["status"], "RECONCILIATION_REQUIRED", result)
        self.assertEqual(result["reason"], "invalid_policy", result)

    def test_peak_below_entry_requires_reconciliation(self):
        result = trailing.plan_trail(
            entry_price="100", peak_price="90", current_price="95")
        self.assertEqual(result["reason"], "peak_below_entry")

    def test_trail_never_sits_below_the_entry_plus_fee_floor(self):
        result = trailing.plan_trail(
            entry_price="100", peak_price="110", current_price="105")
        self.assertIsNotNone(result["trail_price"], result)
        self.assertGreaterEqual(Decimal(result["trail_price"]), Decimal("100"))

    def test_ratchet_is_monotonic_across_a_pullback(self):
        first = trailing.plan_trail(
            entry_price="100", peak_price="110", current_price="109")
        state = {"highest_trail": first["trail_price"]}
        second = trailing.plan_trail(
            entry_price="100", peak_price="108", current_price="106",
            state=state)
        self.assertGreaterEqual(Decimal(second["trail_price"]),
                                Decimal(first["trail_price"]))


class GateTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("EXP_ENGINE_ENABLED", None)

    def test_gate_off_never_vetoes(self):
        os.environ.pop("EXP_ENGINE_ENABLED", None)
        allowed, incident = gate.review_candidate({})
        self.assertTrue(allowed)
        self.assertIsNone(incident)

    def test_malformed_params_preserve_baseline_admission(self):
        os.environ["EXP_ENGINE_ENABLED"] = "true"
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "params.json"
            broken.write_text("{not json", encoding="utf-8")
            allowed, incident = gate.review_candidate({}, params_path=broken)
        self.assertTrue(allowed)
        self.assertIsNotNone(incident)

    def test_enabled_gate_loads_params_without_import_errors(self):
        # The extraction once left a deferred `from agents...` import inside
        # this path: the disabled-path test passed and the enabled path raised.
        os.environ["EXP_ENGINE_ENABLED"] = "true"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "params.json"
            path.write_text(json.dumps(
                params.render_document(dict(params.DEFAULTS),
                                       "2026-12-01T00:00:00Z")),
                encoding="utf-8")
            allowed, incident = gate.review_candidate({}, params_path=path)
        self.assertIsInstance(allowed, bool)
        self.assertIsNone(incident)

    def test_only_the_exact_word_true_enables_the_gate(self):
        for value in ("1", "yes", "TRUE-ish", ""):
            os.environ["EXP_ENGINE_ENABLED"] = value
            self.assertFalse(gate.engine_enabled(), value)
        os.environ["EXP_ENGINE_ENABLED"] = "true"
        self.assertTrue(gate.engine_enabled())

    def test_enabled_keyword_overrides_the_env_var(self):
        os.environ.pop("EXP_ENGINE_ENABLED", None)
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "params.json"
            broken.write_text("{not json", encoding="utf-8")
            allowed, incident = gate.review_candidate(
                {}, params_path=broken, enabled=False)
            self.assertTrue(allowed)
            self.assertIsNone(incident)
            allowed, incident = gate.review_candidate(
                {}, params_path=broken, enabled=True)
            self.assertTrue(allowed)
            self.assertIsNotNone(incident)
        os.environ["EXP_ENGINE_ENABLED"] = "true"
        allowed, incident = gate.review_candidate(
            {}, params_path=broken, enabled=False)
        self.assertTrue(allowed)
        self.assertIsNone(incident)

    def test_fee_path_is_wired_into_the_atr_fee_floor_veto(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            params_path = root / "params.json"
            params_path.write_text(json.dumps(params.render_document(
                dict(params.DEFAULTS), "2026-12-01T00:00:00Z")),
                encoding="utf-8")
            low = root / "low.json"
            low.write_text(json.dumps({
                "maker_fee_per_side": "0.0001",
                "taker_fee_per_side": "0.0001",
            }), encoding="utf-8")
            high = root / "high.json"
            high.write_text(json.dumps({
                "maker_fee_per_side": "0.05",
                "taker_fee_per_side": "0.09",
            }), encoding="utf-8")
            report = {"raw_indicators": {
                "current_price": 85, "ema_fast": 90, "ema_slow": 80,
                "macd_histogram": 1, "rsi": 25, "bb_upper": 110,
                "bb_middle": 100, "bb_lower": 90, "atr_pct": 0.5,
            }}
            allowed, incident = gate.review_candidate(
                report, params_path=params_path, enabled=True, fee_path=low)
            self.assertTrue(allowed, incident)
            self.assertIsNone(incident)
            allowed, incident = gate.review_candidate(
                report, params_path=params_path, enabled=True, fee_path=high)
            self.assertFalse(allowed)
            self.assertIn("fee floor", incident)

    def test_gate_defaults_resolve_engine_home_lazily(self):
        previous = os.environ.get("ADAPTIVE_ENGINE_HOME")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                os.environ["ADAPTIVE_ENGINE_HOME"] = tmp
                self.assertEqual(
                    gate._default_params_path(),
                    (Path(tmp) / "params" / "params.json").resolve(),
                )
                self.assertEqual(
                    gate._default_operator_inputs(),
                    (Path(tmp) / "params" / "operator_inputs.json").resolve(),
                )
        finally:
            if previous is None:
                os.environ.pop("ADAPTIVE_ENGINE_HOME", None)
            else:
                os.environ["ADAPTIVE_ENGINE_HOME"] = previous


if __name__ == "__main__":
    unittest.main(verbosity=2)
