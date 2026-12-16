"""Parameter document and adaptive tuner tests.

The invariants here are the ones an extraction must not lose: bounds clip,
fingerprints are canonical, the drift anchor bounds a loss-streak ratchet, the
fee floor cannot be switched off by a parameter value, and the baseline that
judges an adaptation never contains the streak that caused it.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from adaptive_engine import params as P
from adaptive_engine import tuner as T

NOW = "2026-12-01T00:00:00Z"


def params_doc(**overrides):
    values = dict(P.DEFAULTS)
    values.update(overrides)
    return P.render_document(values, NOW)


class ParamsTests(unittest.TestCase):
    def test_defaults_are_within_the_declared_bounds(self):
        self.assertEqual(P.validate_values(dict(P.DEFAULTS)), [])

    def test_clip_values_clamps_to_the_spec(self):
        clipped, changed = P.clip_values(
            {"sl_atr_mult": 99.0, "zscore_entry": 5.0})
        self.assertEqual(Decimal(str(clipped["sl_atr_mult"])), Decimal("5.0"))
        self.assertEqual(Decimal(str(clipped["zscore_entry"])), Decimal("-0.8"))
        self.assertEqual(sorted(changed), ["sl_atr_mult", "zscore_entry"])
        # clipping alone does not complete a partial document
        self.assertTrue(P.validate_values(clipped))

    def test_fingerprint_is_order_independent_and_value_sensitive(self):
        forward = dict(P.DEFAULTS)
        reverse = dict(reversed(list(P.DEFAULTS.items())))
        self.assertEqual(P.fingerprint(forward), P.fingerprint(reverse))
        changed = dict(P.DEFAULTS, sl_atr_mult=2.0)
        self.assertNotEqual(P.fingerprint(forward), P.fingerprint(changed))

    def test_malformed_document_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "params.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertNotEqual(P.load_params_file(path)["status"], "ok")
            path.write_text(json.dumps({"params": {}}), encoding="utf-8")
            self.assertNotEqual(P.load_params_file(path)["status"], "ok")

    def test_render_then_load_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "params.json"
            path.write_text(
                json.dumps(P.render_document(dict(P.DEFAULTS), NOW)),
                encoding="utf-8")
            loaded = P.load_params_file(path)
            self.assertEqual(loaded["status"], "ok", loaded)
            self.assertEqual(
                Decimal(str(loaded["values"]["sl_atr_mult"])), Decimal("1.5"))


class TunerTests(unittest.TestCase):
    LOSSES = [0.02] * 5 + [-0.010, -0.020, -0.015]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.params = self.root / "params.json"
        self.params.write_text(
            json.dumps(P.render_document(dict(P.DEFAULTS), NOW)),
            encoding="utf-8")
        self.ledgers = self.root / "ledgers"
        (self.root / "operator_inputs.json").write_text(
            json.dumps({"maker_fee_per_side": "0.0040",
                        "taker_fee_per_side": "0.0080"}), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def outcomes(self, values, name="outcomes.json"):
        path = self.root / name
        path.write_text(
            json.dumps([{"gross_fraction": str(value)} for value in values]),
            encoding="utf-8")
        return path

    def adapt(self, tag, values=None, **kwargs):
        return T.do_adapt(tag, self.outcomes(values or self.LOSSES), NOW,
                          self.params, self.ledgers, **kwargs)

    def evaluate(self, tag, values):
        return T.do_evaluate(tag, self.outcomes(values), NOW,
                             self.params, self.ledgers)

    def test_loss_streak_widens_the_stop_and_clamps_the_target(self):
        report = self.adapt("a1", atr_pct=Decimal("0.012"))
        self.assertEqual(report["status"], "adapted", report)
        self.assertEqual(report["change"]["sl_atr_mult"], "1.5->1.75")
        self.assertEqual(report["drift_anchor"]["sl_atr_mult"], "1.5")

    def test_baseline_excludes_the_trigger_streak(self):
        report = self.adapt("a2", atr_pct=Decimal("0.012"))
        self.assertEqual(report["baseline_stats"]["n"], 5)
        self.assertEqual(report["outcomes_n_at_adapt"], 8)
        self.assertEqual(
            report["baseline_window_n"],
            report["outcomes_n_at_adapt"] - 3,
        )

    def test_streak_only_evidence_cannot_be_adapted(self):
        report = self.adapt("a3", [0.001, 0.001, 0.001],
                            atr_pct=Decimal("0.012"))
        self.assertEqual(report["status"], "insufficient_baseline")

    def test_cumulative_drift_bound_refuses_the_fourth_step(self):
        for tag in ("d1", "d2", "d3"):
            self.assertEqual(self.adapt(tag, atr_pct=Decimal("0.012"))["status"],
                             "adapted")
            self.assertEqual(
                self.evaluate(tag + "x", self.LOSSES + [0.05] * 12)["status"],
                "kept",
            )
        before = self.params.read_bytes()
        refused = self.adapt("d4", atr_pct=Decimal("0.012"))
        self.assertEqual(refused["status"], "rejected_cumulative_drift")
        self.assertEqual(refused["anchor"], "1.5")
        self.assertEqual(self.params.read_bytes(), before)

    def test_fee_floor_rejects_a_target_below_round_trip_cost(self):
        before = self.params.read_bytes()
        report = T.do_adapt("f1", self.outcomes(self.LOSSES),
                            NOW, self.params, self.ledgers,
                            atr_pct=Decimal("0.002"))
        self.assertEqual(report["status"], "rejected_fee_floor")
        self.assertEqual(self.params.read_bytes(), before)

    def test_guard_knob_cannot_disable_the_floor(self):
        values = dict(P.DEFAULTS, atr_exits_enabled=0.0,
                      fee_floor_guard_enabled=0.0, sl_pct=0.005,
                      adapt_sl_widen=0.0, target_return=0.015,
                      adapt_tp_tighten=0.005)
        self.params.write_text(json.dumps(P.render_document(values, NOW)),
                               encoding="utf-8")
        report = self.adapt(
            "f2", guard_fee_path=self.root / "operator_inputs.json")
        self.assertEqual(report["status"], "rejected_fee_floor")

    def test_evaluate_measures_only_outcomes_the_change_saw(self):
        self.adapt("e1", atr_pct=Decimal("0.012"))
        report = self.evaluate("e1x", self.LOSSES + [0.05] * 3)
        self.assertEqual(report["status"], "pending_more_evidence")
        self.assertEqual(report["n"], 3)

    def test_evaluate_reverts_when_the_post_window_is_worse(self):
        self.adapt("e2", atr_pct=Decimal("0.012"))
        report = self.evaluate("e2x", self.LOSSES + [-0.05] * 20)
        self.assertEqual(report["status"], "reverted")
        self.assertEqual(
            Decimal(str(json.loads(self.params.read_text())["params"]
                          ["sl_atr_mult"]["value"])), Decimal("1.5"))

    def test_evaluate_keeps_when_the_post_window_beats_the_baseline(self):
        self.adapt("e3", atr_pct=Decimal("0.012"))
        report = self.evaluate("e3x", self.LOSSES + [0.05] * 20)
        self.assertEqual(report["status"], "kept")

    def test_pending_entry_without_the_window_contract_is_refused(self):
        self.adapt("e4", atr_pct=Decimal("0.012"))
        doc = json.loads(self.params.read_text())
        doc["history"][-1].pop("outcomes_n_at_adapt")
        self.params.write_text(json.dumps(doc), encoding="utf-8")
        report = self.evaluate("e4x", self.LOSSES + [0.05] * 20)
        self.assertEqual(report["status"], "stale_pending_entry")

    def test_percent_mode_adaptation_breaking_reward_risk_is_refused(self):
        values = dict(P.DEFAULTS, atr_exits_enabled=0.0)
        self.params.write_text(json.dumps(P.render_document(values, NOW)),
                               encoding="utf-8")
        before = self.params.read_bytes()
        report = self.adapt("rr1")
        self.assertEqual(report["status"], "rejected_reward_risk", report)
        self.assertEqual(self.params.read_bytes(), before)
        ledger = json.loads(Path(report["ledger"]).read_text())
        self.assertEqual(ledger["decision"], "REJECTED_REWARD_RISK")

    def test_defaults_satisfy_reward_risk_floor_in_both_modes(self):
        self.assertGreaterEqual(
            Decimal(str(P.DEFAULTS["target_return"])),
            P.MIN_REWARD_RISK * Decimal(str(P.DEFAULTS["sl_pct"])),
        )
        self.assertGreaterEqual(
            Decimal(str(P.DEFAULTS["tp_atr_mult"])),
            P.MIN_REWARD_RISK * Decimal(str(P.DEFAULTS["sl_atr_mult"])),
        )

    def test_adapt_refuses_while_falsifier_is_pending(self):
        self.assertEqual(self.adapt("p1", atr_pct=Decimal("0.012"))["status"],
                         "adapted")
        before = self.params.read_bytes()
        second = self.adapt("p2", atr_pct=Decimal("0.012"))
        self.assertEqual(second["status"], "rejected_pending_exists")
        self.assertEqual(second["pending_tag"], "p1")
        self.assertEqual(self.params.read_bytes(), before)

    def test_minimum_baseline_size_refuses_too_few_baseline_outcomes(self):
        before = self.params.read_bytes()
        report = self.adapt(
            "mb1", [0.02] * 4 + [-0.010, -0.020, -0.015],
            atr_pct=Decimal("0.012"))
        self.assertEqual(report["status"], "insufficient_baseline", report)
        self.assertEqual(report["required_baseline"], 5)
        self.assertEqual(self.params.read_bytes(), before)

    def test_fee_paths_are_injected_into_adapt_and_evaluate(self):
        high_fee = self.root / "high_fee.json"
        high_fee.write_text(json.dumps({
            "maker_fee_per_side": "0.1000",
            "taker_fee_per_side": "0.1000",
        }), encoding="utf-8")
        guard_report = self.adapt(
            "fee-guard", atr_pct=Decimal("0.012"),
            guard_fee_path=high_fee)
        self.assertEqual(guard_report["status"], "rejected_fee_floor")
        self.assertEqual(self.adapt("fee-adapt", atr_pct=Decimal("0.012"))
                         ["status"], "adapted")
        evaluate_report = T.do_evaluate(
            "fee-eval", self.outcomes(self.LOSSES + [0.05] * 20),
            NOW, self.params, self.ledgers, maker_fee_path=high_fee)
        self.assertEqual(evaluate_report["status"], "reverted")

    def test_cli_adapt_then_evaluate_round_trip(self):
        adapt_out = io.StringIO()
        with contextlib.redirect_stdout(adapt_out):
            code = T.main([
                "--adapt", "--outcomes", str(self.outcomes(self.LOSSES)),
                "--now", NOW, "--tag", "cli1", "--params", str(self.params),
                "--ledger-dir", str(self.ledgers), "--atr-pct", "0.012",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(adapt_out.getvalue())["status"], "adapted")
        evaluate_path = self.outcomes(
            self.LOSSES + [0.05] * 20, name="eval.json")
        eval_out = io.StringIO()
        with contextlib.redirect_stdout(eval_out):
            code = T.main([
                "--evaluate", "--outcomes", str(evaluate_path),
                "--now", NOW, "--tag", "cli1x", "--params", str(self.params),
                "--ledger-dir", str(self.ledgers),
            ])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(eval_out.getvalue())["status"], "kept")

    def test_engine_home_defaults_are_resolved_lazily(self):
        previous = os.environ.get("ADAPTIVE_ENGINE_HOME")
        try:
            os.environ["ADAPTIVE_ENGINE_HOME"] = str(self.root)
            self.assertEqual(
                T._default_params_path(),
                (self.root / "params" / "params.json").resolve(),
            )
            self.assertEqual(
                T._default_ledger_dir(),
                (self.root / "ledgers" / "autoadapt").resolve(),
            )
        finally:
            if previous is None:
                os.environ.pop("ADAPTIVE_ENGINE_HOME", None)
            else:
                os.environ["ADAPTIVE_ENGINE_HOME"] = previous


if __name__ == "__main__":
    unittest.main(verbosity=2)
