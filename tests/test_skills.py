"""Stdlib-only tests for openharness-ml skills. Run: pytest (no deps)."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "skills"
sys.path.insert(0, str(SKILLS))

import oracle          # noqa: E402
import run_experiment  # noqa: E402
import track           # noqa: E402
import compare         # noqa: E402
import data_audit      # noqa: E402
import env_capture     # noqa: E402
import dataset         # noqa: E402
import evaluate        # noqa: E402
import selection       # noqa: E402
import reproduce       # noqa: E402
import budget          # noqa: E402


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def make_exp(root, name="exp1", budget="10 runs", gates=True):
    expd = Path(root) / "experiments" / name
    expd.mkdir(parents=True, exist_ok=True)
    write(expd / "EXP.md", f"""# EXP — {name}
## Hypothesis
x
## Compute budget
- Budget: {budget}
""")
    if gates:
        write(expd / "GATES.md", """# GATES
## G1 — data frozen
- Before: configure
- Type: data
- Blocking: yes
- Check: manual
## G2 — advisory
- Before: train
- Blocking: no
- Check: manual
""")
    write(expd / "LOOP.md", "# LOOP\n")
    return expd


class TestOracleParsing(unittest.TestCase):
    def test_parse_gates(self):
        gates = oracle.parse_gates("""# G
## G1 — Title One
- Before: configure
- Blocking: yes
- Check: file:x.md
## G2 — Two
- Before: train
- Blocking: no
""")
        self.assertEqual(set(gates), {"G1", "G2"})
        self.assertEqual(gates["G1"]["fields"]["before"], "configure")
        self.assertEqual(gates["G1"]["fields"]["blocking"], "yes")
        self.assertEqual(gates["G2"]["fields"]["blocking"], "no")

    def test_parse_gates_hyphen(self):
        # a hyphen instead of an em dash must not silently drop the gate
        gates = oracle.parse_gates("## G1 - Title\n- Before: train\n")
        self.assertEqual(set(gates), {"G1"})

    def test_parse_budget(self):
        md = "## Compute budget\n- Budget: 8 gpu-hours and 20 runs\n"
        b = oracle.parse_budget(md)
        self.assertEqual(b["gpu-hours"], 8.0)
        self.assertEqual(b["runs"], 20.0)
        self.assertIsNone(oracle.parse_budget("no budget here"))

    def test_frame_ready(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            ok, why = oracle.frame_ready(str(expd))
            self.assertTrue(ok, why)
            write(expd / "EXP.md", "# EXP\n<<fill me>>\n## Compute budget\n- Budget: 1 run\n")
            ok, why = oracle.frame_ready(str(expd))
            self.assertFalse(ok)
            self.assertIn("placeholder", why)


class TestOracleLoop(unittest.TestCase):
    def _args(self, root, action_args):
        import argparse
        return argparse.Namespace(exp="exp1", repo_root=str(root), **action_args)

    def test_full_cycle_and_budget_stop(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            expd = make_exp(root, budget="1 run")
            # FRAME -> GATES
            _, nxt = oracle.derive(str(expd), oracle.load_state(str(expd)),
                                   oracle.parse_gates((expd / "GATES.md").read_text()), {})
            self.assertEqual(nxt, "GATES")
            # met gate G1
            st = oracle.load_state(str(expd))
            st["gates"]["G1"] = {"status": "met", "evidence": "manual", "updated": "t"}
            oracle.save_state(str(expd), st)
            # write a configured run and a completed run
            rd = expd / "runs" / "r1"
            rd.mkdir(parents=True)
            write(rd / "config.yaml", "a: 1\n")
            write(rd / "manifest.json", '{"status":"COMPLETE"}')
            st = oracle.load_state(str(expd))
            st["state"] = "TRAIN"
            st["budget"] = {"runs": 1.0}
            oracle.save_state(str(expd), st)
            directive, nxt = oracle.derive(str(expd), oracle.load_state(str(expd)),
                                           oracle.parse_gates((expd / "GATES.md").read_text()),
                                           oracle.scan_runs(str(expd)))
            self.assertEqual(nxt, "EVALUATE")
            # record run -> consumes budget
            st = oracle.load_state(str(expd))
            st["state"] = "CONFIGURE"
            st["compute_used"]["runs"] = 1
            oracle.save_state(str(expd), st)
            directive, nxt = oracle.derive(str(expd), oracle.load_state(str(expd)),
                                           {}, oracle.scan_runs(str(expd)))
            self.assertIn("STOP", directive)

    def test_invalid_before_blocks_every_phase(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            expd = make_exp(root, gates=False)
            write(expd / "GATES.md", "## G1 — bad\n- Before: gates\n- Blocking: yes\n")
            st = oracle.load_state(str(expd))
            st["state"] = "GATES"
            oracle.save_state(str(expd), st)
            directive, nxt = oracle.derive(
                str(expd), oracle.load_state(str(expd)),
                oracle.parse_gates((expd / "GATES.md").read_text()), {})
            self.assertIn("invalid Before", directive)
            self.assertIsNone(nxt)

    def test_configure_recovers_completed_run(self):
        # Regression: a run that completes while oracle sits in CONFIGURE
        # (recorded out-of-band) must route back through TRAIN→EVALUATE.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            expd = make_exp(root)
            rd = expd / "runs" / "r1"
            rd.mkdir(parents=True)
            write(rd / "config.yaml", "a: 1\n")
            write(rd / "manifest.json", '{"status":"COMPLETE"}')
            st = oracle.load_state(str(expd))
            st["state"] = "CONFIGURE"
            st["gates"]["G1"] = {"status": "met", "evidence": "manual", "updated": "t"}
            oracle.save_state(str(expd), st)
            directive, nxt = oracle.derive(
                str(expd), oracle.load_state(str(expd)),
                oracle.parse_gates((expd / "GATES.md").read_text()),
                oracle.scan_runs(str(expd)))
            self.assertEqual(nxt, "TRAIN")
            self.assertIn("r1", directive)


class TestCostRecord(unittest.TestCase):
    """Per-run cost.json + validated --cost + derived ledger (ADR 0006 P6.1)."""

    def _ctx(self, expd):
        return (str(Path(expd).parent.parent), str(expd), Path(expd).name)

    def _run(self, expd, rid="r1", wall=None):
        rd = Path(expd) / "runs" / rid
        rd.mkdir(parents=True, exist_ok=True)
        write(rd / "config.yaml", "a: 1\n")
        write(rd / "manifest.json", '{"status":"COMPLETE"}')
        if wall is not None:
            write(rd / "metrics.json",
                  json.dumps({"accuracy": 0.9, "_wall_seconds": wall}))
        return rd

    def _record(self, expd, cost=None, rid="r1"):
        args = argparse.Namespace(run=rid, note="n", cost=cost)
        return oracle.cmd_record(args, self._ctx(expd))

    def test_validate_cost_accepts_known_units(self):
        units, err = oracle.validate_cost({"gpu-hours": 1.5, "cpu-hours": 2})
        self.assertIsNone(err)
        self.assertEqual(units, {"gpu-hours": 1.5, "cpu-hours": 2.0})

    def test_validate_cost_none_is_empty(self):
        units, err = oracle.validate_cost(None)
        self.assertIsNone(err)
        self.assertEqual(units, {})

    def test_validate_cost_rejects_negative(self):
        units, err = oracle.validate_cost({"gpu-hours": -1})
        self.assertIsNone(units)
        self.assertIn(">= 0", err)

    def test_validate_cost_rejects_unknown_unit(self):
        units, err = oracle.validate_cost({"tpu-hours": 1})
        self.assertIsNone(units)
        self.assertIn("unknown", err)

    def test_validate_cost_rejects_implicit_runs(self):
        units, err = oracle.validate_cost({"runs": 1})
        self.assertIsNone(units)
        self.assertIn("implicit", err)

    def test_record_writes_cost_and_derives_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._run(expd, "r1", wall=12.5)
            self._run(expd, "r2")
            self.assertEqual(self._record(expd, {"gpu-hours": 2.0}, "r1"), 0)
            self.assertEqual(self._record(expd, {"gpu-hours": 3.0, "cpu-hours": 1.0}, "r2"), 0)
            doc = json.loads((Path(expd) / "runs" / "r1" / "cost.json").read_text())
            self.assertEqual(doc["schema"], "openharness.cost/1")
            self.assertEqual(doc["units"], {"gpu-hours": 2.0, "runs": 1})
            self.assertEqual(doc["wall_seconds"], 12.5)
            self.assertEqual(doc["report"], "reported")
            st = oracle.load_state(str(expd))
            self.assertEqual(st["compute_used"]["runs"], 2.0)
            self.assertEqual(st["compute_used"]["gpu-hours"], 5.0)
            self.assertEqual(st["compute_used"]["cpu-hours"], 1.0)

    def test_record_unreported_cost_is_explicit(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._run(expd, "r1")
            self.assertEqual(self._record(expd, None, "r1"), 0)
            doc = json.loads((Path(expd) / "runs" / "r1" / "cost.json").read_text())
            self.assertEqual(doc["report"], "unreported")
            self.assertEqual(doc["units"], {"runs": 1})
            st = oracle.load_state(str(expd))
            self.assertEqual(st["compute_used"]["runs"], 1.0)
            self.assertEqual(st["compute_used"]["gpu-hours"], 0.0)

    def test_record_rejects_bad_cost(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._run(expd, "r1")
            self.assertEqual(self._record(expd, {"gpu-hours": -1}, "r1"), 2)
            self.assertFalse((Path(expd) / "runs" / "r1" / "cost.json").exists())
            self.assertEqual(oracle.load_state(str(expd)).get("runs", []), [])


class TestBudgetReconcile(unittest.TestCase):
    """budget.py reconciliation + --check (ADR 0006 P6.2)."""

    def _ctx(self, expd):
        return (str(Path(expd).parent.parent), str(expd), Path(expd).name)

    def _exp(self, td, budget_line, extra=""):
        expd = Path(td) / "experiments" / "exp1"
        expd.mkdir(parents=True)
        write(expd / "EXP.md",
              f"# EXP\nexp1\n## Compute budget\n- Budget: {budget_line}\n{extra}")
        return expd

    def _cost(self, expd, rid, units):
        rd = Path(expd) / "runs" / rid
        rd.mkdir(parents=True, exist_ok=True)
        write(rd / "cost.json", json.dumps({
            "schema": "openharness.cost/1", "run_id": rid,
            "units": dict(units, runs=1), "report": "reported"}))

    def test_within_cap_is_ok(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td, "10 runs")
            self._cost(expd, "r1", {})
            self._cost(expd, "r2", {})
            doc = budget.reconcile(str(expd), "exp1")
            self.assertEqual(doc["schema"], "openharness.budget/1")
            self.assertEqual(doc["spent"]["runs"], 2.0)
            self.assertEqual(doc["remaining"]["runs"], 8.0)
            self.assertEqual(doc["over"], [])
            self.assertEqual(doc["verdict"], "ok")

    def test_over_cap_reconciles_and_check_exits_7(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td, "2 gpu-hours")
            self._cost(expd, "r1", {"gpu-hours": 3.0})
            self.assertEqual(budget.cmd_reconcile(None, self._ctx(expd)), 0)
            doc = json.loads((expd / "budget.json").read_text())
            self.assertEqual(doc["over"], ["gpu-hours"])
            self.assertEqual(doc["verdict"], "over")
            self.assertLess(doc["remaining"]["gpu-hours"], 0)
            self.assertEqual(budget.cmd_check(None, self._ctx(expd)), 7)

    def test_projected_adds_estimated_cost_per_run(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td, "10 gpu-hours",
                             extra="- Estimated cost per run: 2 gpu-hours\n")
            self._cost(expd, "r1", {"gpu-hours": 3.0})
            doc = budget.reconcile(str(expd), "exp1")
            self.assertEqual(doc["projected"]["gpu-hours"], 5.0)

    def test_waiver_is_surfaced_and_clears_the_violation(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td, "1 gpu-hours",
                             extra="- Waiver: grant extension approved\n")
            self._cost(expd, "r1", {"gpu-hours": 2.0})
            doc = budget.reconcile(str(expd), "exp1")
            self.assertEqual(doc["waiver"], "grant extension approved")
            self.assertEqual(doc["over"], ["gpu-hours"])
            self.assertEqual(budget.cmd_reconcile(None, self._ctx(expd)), 0)
            self.assertEqual(budget.cmd_check(None, self._ctx(expd)), 0)

    def test_check_passes_after_reconcile(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td, "10 runs")
            self._cost(expd, "r1", {})
            self.assertEqual(budget.cmd_reconcile(None, self._ctx(expd)), 0)
            self.assertEqual(budget.cmd_check(None, self._ctx(expd)), 0)

    def test_check_flags_missing_budget_json(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td, "10 runs")
            self._cost(expd, "r1", {})
            self.assertEqual(budget.cmd_check(None, self._ctx(expd)), 7)

    def test_check_flags_stale_budget_json(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td, "10 runs")
            self._cost(expd, "r1", {})
            self.assertEqual(budget.cmd_reconcile(None, self._ctx(expd)), 0)
            # a run recorded after the reconciliation makes it stale
            self._cost(expd, "r2", {})
            self.assertEqual(budget.cmd_check(None, self._ctx(expd)), 7)

    def test_unreadable_experiment_is_exit_2(self):
        with tempfile.TemporaryDirectory() as td:
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "budget.py"),
                 "--exp", "missing", "--repo-root", td, "--check"],
                capture_output=True)
            self.assertEqual(rc.returncode, 2)


class TestBudgetGuard(unittest.TestCase):
    """An over-budget ledger must be waived before DECIDE advances (ADR 0006 P6.3)."""

    def _ctx(self, expd):
        return (str(Path(expd).parent.parent), str(expd), Path(expd).name)

    def _cost(self, expd, rid, units):
        rd = Path(expd) / "runs" / rid
        rd.mkdir(parents=True, exist_ok=True)
        write(rd / "cost.json", json.dumps({
            "schema": oracle.COST_SCHEMA, "run_id": rid,
            "units": dict(units, runs=1), "report": "reported"}))

    def _record(self, expd, rid):
        st = oracle.load_state(str(expd))
        st["runs"].append({"run_id": rid, "state": "COMPLETE"})
        st["compute_used"] = oracle.derive_ledger(str(expd), st)
        oracle.save_state(str(expd), st)

    def _exp_with_budget(self, td, budget, extra=""):
        expd = make_exp(td)
        write(expd / "EXP.md", "# EXP — exp1\n## Hypothesis\nx\n"
              f"## Compute budget\n- Budget: {budget}\n{extra}")
        return expd

    def test_budget_ready_noop_without_declared_budget(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "EXP.md", "# EXP — exp1\n## Hypothesis\nx\n")
            ok, _ = oracle.budget_ready(str(expd), oracle.load_state(str(expd)))
            self.assertTrue(ok)

    def test_budget_ready_refuses_over_unwaived(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_budget(td, "2 gpu-hours")
            self._cost(expd, "r1", {"gpu-hours": 3.0})
            self._record(expd, "r1")
            ok, why = oracle.budget_ready(str(expd), oracle.load_state(str(expd)))
            self.assertFalse(ok)
            self.assertIn("waiver", why)

    def test_budget_ready_accepts_recorded_waiver(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_budget(td, "2 gpu-hours",
                                         extra="- Waiver: grant extension approved\n")
            self._cost(expd, "r1", {"gpu-hours": 3.0})
            self._record(expd, "r1")
            ok, why = oracle.budget_ready(str(expd), oracle.load_state(str(expd)))
            self.assertTrue(ok, why)

    def test_decide_advance_refused_when_over_budget_unwaived(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_budget(td, "2 gpu-hours")
            self._cost(expd, "r1", {"gpu-hours": 3.0})
            self._record(expd, "r1")
            args = argparse.Namespace(outcome="advance", note="x")
            self.assertEqual(oracle.cmd_decide(args, self._ctx(expd)), 2)

    def test_decide_advance_ok_with_recorded_waiver(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_budget(td, "2 gpu-hours",
                                         extra="- Waiver: grant extension approved\n")
            self._cost(expd, "r1", {"gpu-hours": 3.0})
            self._record(expd, "r1")
            args = argparse.Namespace(outcome="advance", note="x")
            self.assertEqual(oracle.cmd_decide(args, self._ctx(expd)), 0)

    def test_within_budget_loop_is_unaffected(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_budget(td, "10 runs")
            self._cost(expd, "r1", {})
            self._record(expd, "r1")
            ok, why = oracle.budget_ready(str(expd), oracle.load_state(str(expd)))
            self.assertTrue(ok, why)
            args = argparse.Namespace(outcome="advance", note="x")
            self.assertEqual(oracle.cmd_decide(args, self._ctx(expd)), 0)

    def test_projected_overrun_blocks_train(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_budget(td, "10 gpu-hours",
                                         extra="- Estimated cost per run: 2 gpu-hours\n")
            st = oracle.load_state(str(expd))
            st["state"] = "CONFIGURE"
            st["budget"] = {"gpu-hours": 10.0}
            st["compute_used"] = {"runs": 1.0, "gpu-hours": 9.0, "cpu-hours": 0.0}
            oracle.save_state(str(expd), st)
            directive, nxt = oracle.derive(
                str(expd), oracle.load_state(str(expd)),
                oracle.parse_gates((expd / "GATES.md").read_text()),
                oracle.scan_runs(str(expd)))
            self.assertIn("STOP", directive)
            self.assertIn("exceeded", directive)
            self.assertIsNone(nxt)

    def test_g10_blocks_decide(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "GATES.md", "# GATES\n"
                  "## G10 — Budget within cap\n"
                  "- Before: decide\n- Type: artifact\n- Blocking: yes\n"
                  "- Check: file:experiments/exp1/budget.json\n")
            st = oracle.load_state(str(expd))
            st["state"] = "RECORD"
            oracle.save_state(str(expd), st)
            gates = oracle.parse_gates((expd / "GATES.md").read_text())
            directive, nxt = oracle.derive(str(expd), oracle.load_state(str(expd)),
                                           gates, oracle.scan_runs(str(expd)))
            self.assertIsNone(nxt)
            self.assertIn("G10", directive)
            st = oracle.load_state(str(expd))
            st["gates"]["G10"] = {"status": "met", "evidence": "x", "updated": "t"}
            directive, nxt = oracle.derive(str(expd), st, gates,
                                           oracle.scan_runs(str(expd)))
            self.assertEqual(nxt, "DECIDE")


class TestFinishGates(unittest.TestCase):
    """finish must not accept an unfilled audit template or a claimless advance."""

    def _finish(self, expd, outcome):
        import contextlib
        import io
        args = argparse.Namespace(outcome=outcome)
        ctx = (str(Path(expd).parent.parent), str(expd), Path(expd).name)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = oracle.cmd_finish(args, ctx)
        return rc, err.getvalue()

    def test_template_audit_is_not_a_verdict(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "EVALUATION.md", "# E\nrun-1\n")
            write(expd / "AUDIT.md", "## Findings\n- none\nAUDIT: PASS | CONCERNS | BLOCK\n")
            st = oracle.load_state(str(expd))
            st["decision"] = {"outcome": "advance"}
            st["runs"] = [{"run_id": "run-1", "state": "COMPLETE"}]
            oracle.save_state(str(expd), st)
            rc, err = self._finish(expd, "advance")
            self.assertEqual(rc, 2)
            self.assertIn("verdict", err)

    def test_advance_requires_verified_run(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "EVALUATION.md", "# E\nrun-1\n")
            write(expd / "AUDIT.md", "## Findings\n- ok\nAUDIT: PASS\n")
            st = oracle.load_state(str(expd))
            st["decision"] = {"outcome": "advance"}
            oracle.save_state(str(expd), st)
            rc, err = self._finish(expd, "advance")
            self.assertEqual(rc, 2)
            self.assertIn("VERIFIED", err)

    def test_advance_requires_evaluation_json(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "EVALUATION.md", "# E\nrun-1\n")
            write(expd / "AUDIT.md", "## Findings\n- ok\nAUDIT: PASS\n")
            st = oracle.load_state(str(expd))
            st["decision"] = {"outcome": "advance"}
            st["runs"] = [{"run_id": "run-1", "state": "COMPLETE"}]
            oracle.save_state(str(expd), st)
            rc, err = self._finish(expd, "advance")
            self.assertEqual(rc, 2)
            self.assertIn("evaluation.json", err)

    def test_finish_advance_ok(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "EVALUATION.md", "# E\nrun-1\n")
            write(expd / "AUDIT.md", "## Findings\n- ok\nAUDIT: PASS\n")
            write(expd / "evaluation.json", json.dumps({
                "schema": oracle.EVAL_SCHEMA, "experiment": "exp1",
                "baseline": ["b1"], "candidates": ["run-1"],
                "comparisons": [{"metric": "accuracy", "verdict": "improved"}]}))
            st = oracle.load_state(str(expd))
            st["decision"] = {"outcome": "advance"}
            st["runs"] = [{"run_id": "run-1", "state": "COMPLETE"}]
            oracle.save_state(str(expd), st)
            rc, err = self._finish(expd, "advance")
            self.assertEqual(rc, 0, err)


class TestEvaluationContract(unittest.TestCase):
    """EVALUATE→RECORD requires a valid, non-stub evaluation.json (ADR 0002)."""

    def _derive(self, expd):
        return oracle.derive(
            str(expd), oracle.load_state(str(expd)),
            oracle.parse_gates((expd / "GATES.md").read_text()),
            oracle.scan_runs(str(expd)))

    def _evaluate_state(self, root):
        expd = make_exp(root)
        rd = expd / "runs" / "r1"
        rd.mkdir(parents=True)
        write(rd / "config.yaml", "a: 1\n")
        write(rd / "manifest.json", '{"status":"COMPLETE"}')
        write(expd / "EVALUATION.md", "# E\nr1\n")
        st = oracle.load_state(str(expd))
        st["state"] = "EVALUATE"
        st["gates"]["G1"] = {"status": "met", "evidence": "manual", "updated": "t"}
        oracle.save_state(str(expd), st)
        return expd

    def _valid_eval(self):
        return {
            "schema": oracle.EVAL_SCHEMA,
            "experiment": "exp1",
            "baseline": ["b1"],
            "candidates": ["r1"],
            "comparisons": [
                {"metric": "accuracy", "split": "test", "verdict": "improved"},
            ],
        }

    def test_evaluate_blocks_without_evaluation_json(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._evaluate_state(td)
            directive, nxt = self._derive(expd)
            self.assertIsNone(nxt)
            self.assertIn("evaluation.json", directive)

    def test_evaluate_advances_with_valid_evaluation_json(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._evaluate_state(td)
            write(expd / "evaluation.json", json.dumps(self._valid_eval()))
            directive, nxt = self._derive(expd)
            self.assertEqual(nxt, "RECORD")

    def test_evaluation_ready_rejects_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            expd = Path(td) / "experiments" / "exp1"
            expd.mkdir(parents=True)
            ok, why = oracle.evaluation_ready(str(expd))
            self.assertFalse(ok)
            self.assertIn("missing", why)
            bad = self._valid_eval()
            bad["schema"] = "nope"
            write(expd / "evaluation.json", json.dumps(bad))
            self.assertIn("schema", oracle.evaluation_ready(str(expd))[1])
            bad = self._valid_eval()
            bad["comparisons"] = []
            write(expd / "evaluation.json", json.dumps(bad))
            self.assertFalse(oracle.evaluation_ready(str(expd))[0])
            bad = self._valid_eval()
            bad["comparisons"][0]["verdict"] = "great"
            write(expd / "evaluation.json", json.dumps(bad))
            self.assertFalse(oracle.evaluation_ready(str(expd))[0])
            write(expd / "evaluation.json", json.dumps(self._valid_eval()))
            self.assertTrue(oracle.evaluation_ready(str(expd))[0])


class TestRobustnessContract(unittest.TestCase):
    """A declared robustness plan must be recorded before DECIDE advances (ADR 0004)."""

    def _ctx(self, expd):
        return (str(Path(expd).parent.parent), str(expd), Path(expd).name)

    def _exp_with_plan(self, td):
        expd = make_exp(td)
        write(expd / "EXP.md", "# EXP — exp1\n## Hypothesis\nx\n"
              "## Robustness\n- Worst-group floor: -0.02 delta on test\n"
              "- Shift features: region\n- Shift reference: c-ref\n"
              "- Shift threshold: 0.25\n## Compute budget\n- Budget: 10 runs\n")
        return expd

    def _valid_eval(self, extra=None):
        ev = {"schema": oracle.EVAL_SCHEMA, "experiment": "exp1",
              "baseline": ["b1"], "candidates": ["c0"],
              "comparisons": [{"metric": "accuracy", "split": "test",
                               "verdict": "improved"}]}
        ev.update(extra or {})
        return ev

    def test_robustness_ready_noop_without_plan(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)  # no '## Robustness' section
            write(expd / "evaluation.json", json.dumps(self._valid_eval()))
            ok, _ = oracle.robustness_ready(str(expd))
            self.assertTrue(ok)

    def test_robustness_ready_refuses_unrecorded_plan(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            write(expd / "evaluation.json", json.dumps(self._valid_eval()))
            ok, why = oracle.robustness_ready(str(expd))
            self.assertFalse(ok)
            self.assertIn("worst_group", why)

    def test_robustness_ready_accepts_recorded_plan(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            write(expd / "evaluation.json", json.dumps(self._valid_eval({
                "robustness": {"worst_group": {"verdict": "ok"}},
                "shift": {"reference": "c-ref", "verdict": "stable"}})))
            ok, why = oracle.robustness_ready(str(expd))
            self.assertTrue(ok, why)

    def test_robustness_ready_accepts_not_applicable(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            write(expd / "evaluation.json", json.dumps(self._valid_eval({
                "robustness": {"not_applicable": "no predictions artifact"},
                "shift": {"not_applicable": "no shift reference declared"}})))
            ok, why = oracle.robustness_ready(str(expd))
            self.assertTrue(ok, why)

    def test_decide_advance_refused_without_recorded_robustness(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            write(expd / "evaluation.json", json.dumps(self._valid_eval()))
            args = argparse.Namespace(outcome="advance", note="x")
            self.assertEqual(oracle.cmd_decide(args, self._ctx(expd)), 2)

    def test_decide_advance_ok_with_recorded_robustness(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            write(expd / "evaluation.json", json.dumps(self._valid_eval({
                "robustness": {"worst_group": {"verdict": "below-floor"}},
                "shift": {"reference": "c-ref", "verdict": "shifted"}})))
            args = argparse.Namespace(outcome="advance", note="x")
            self.assertEqual(oracle.cmd_decide(args, self._ctx(expd)), 0)

    def test_check_flags_missing_robustness_line(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            body = ["# EVAL", "## Comparison", "accuracy b1 c0",
                    "## Significance", "## Criteria", "## Per-slice",
                    "## Calibration", "## Error analysis", "## Verdict"]
            write(expd / "EVALUATION.md", "\n".join(body) + "\n")
            problems = evaluate.check(str(expd))
            self.assertTrue(any("worst-group" in p for p in problems))
            self.assertTrue(any("shift" in p for p in problems))
            # surfacing both lines clears the check
            body.insert(6, "Worst group: b Δ=-0.06 · Shift: stable")
            write(expd / "EVALUATION.md", "\n".join(body) + "\n")
            problems = evaluate.check(str(expd))
            self.assertFalse(any("worst-group" in p for p in problems))
            self.assertFalse(any("shift result" in p for p in problems))

    def test_g8_blocks_decide(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "GATES.md", "# GATES\n"
                  "## G8 — Robustness & shift recorded\n"
                  "- Before: decide\n- Type: artifact\n- Blocking: yes\n"
                  "- Check: file:experiments/exp1/evaluation.json\n")
            st = oracle.load_state(str(expd))
            st["state"] = "RECORD"
            oracle.save_state(str(expd), st)
            gates = oracle.parse_gates((expd / "GATES.md").read_text())
            directive, nxt = oracle.derive(str(expd), oracle.load_state(str(expd)),
                                           gates, oracle.scan_runs(str(expd)))
            self.assertIsNone(nxt)
            self.assertIn("G8", directive)
            st = oracle.load_state(str(expd))
            st["gates"]["G8"] = {"status": "met", "evidence": "x", "updated": "t"}
            directive, nxt = oracle.derive(str(expd), st, gates,
                                           oracle.scan_runs(str(expd)))
            self.assertEqual(nxt, "DECIDE")


class TestReproduction(unittest.TestCase):
    """A reproduction run is judged by identity + metrics (ADR 0005 P5.2)."""

    def _prov(self, **over):
        p = {
            "code": {"git_sha": "abc", "git_diff_hash": None},
            "determinism": {"seeds": {"python": 1}, "deterministic_flags": {}},
            "environment": {"python_version": "3.13", "environment_hash": "e1"},
            "data": {"dataset_refs": [{"name": "d", "sha256": "c1",
                                       "split_sha256": "s1"}],
                     "preprocessing_hash": "p1"},
            "config": {"sha256": "cfg1"},
        }
        p.update(over)
        return p

    def _run(self, expd, rid, prov=None, metrics=None):
        rd = Path(expd) / "runs" / rid
        rd.mkdir(parents=True, exist_ok=True)
        write(rd / "provenance.json",
              json.dumps(prov if prov is not None else self._prov()))
        write(rd / "metrics.json",
              json.dumps(metrics if metrics is not None else {"accuracy": 0.85}))
        return rd

    def _prov_plan(self, expd, tolerance="0.05"):
        write(expd / "EXP.md", "# EXP — exp1\n## Hypothesis\nx\n"
              "## Reproducibility\n- Reproduce: yes\n"
              f"- Reproduction tolerance: {tolerance}\n"
              "- Reproduction of: candidate\n## Compute budget\n- Budget: 10 runs\n")

    def test_identical_runs_reproduced(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._run(expd, "orig", metrics={"accuracy": 0.85, "f1": 0.7})
            self._run(expd, "repro", metrics={"accuracy": 0.85, "f1": 0.7})
            doc, code = reproduce.build(str(td), "exp1", "repro", "orig", None)
            self.assertIsNone(code)
            self.assertTrue(doc["identity_match"])
            self.assertEqual(doc["verdict"], "reproduced")
            self.assertTrue(all(m["verdict"] == "within" for m in doc["metrics"]))

    def test_deviation_beyond_tolerance_deviated(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._run(expd, "orig", metrics={"accuracy": 0.85})
            self._run(expd, "repro", metrics={"accuracy": 0.80})
            doc, code = reproduce.build(str(td), "exp1", "repro", "orig", None)
            self.assertIsNone(code)
            self.assertEqual(doc["tolerance"], 0.0)
            self.assertEqual(doc["verdict"], "deviated")
            self.assertEqual(doc["metrics"][0]["verdict"], "deviated")

    def test_declared_tolerance_accommodates_drift(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._prov_plan(expd, tolerance="0.05")
            self._run(expd, "orig", metrics={"accuracy": 0.85})
            self._run(expd, "repro", metrics={"accuracy": 0.82})
            doc, code = reproduce.build(str(td), "exp1", "repro", "orig", None)
            self.assertIsNone(code)
            self.assertEqual(doc["tolerance"], 0.05)
            self.assertEqual(doc["verdict"], "reproduced")

    def test_cli_tolerance_overrides_exp(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._prov_plan(expd, tolerance="0.05")
            self._run(expd, "orig", metrics={"accuracy": 0.85})
            self._run(expd, "repro", metrics={"accuracy": 0.82})
            doc, code = reproduce.build(str(td), "exp1", "repro", "orig", 0.0)
            self.assertIsNone(code)
            self.assertEqual(doc["tolerance"], 0.0)
            self.assertEqual(doc["verdict"], "deviated")

    def test_identity_mismatch_incomparable(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._run(expd, "orig", metrics={"accuracy": 0.85})
            # a different seed -> not the same experiment
            self._run(expd, "repro",
                      prov=self._prov(determinism={"seeds": {"python": 2},
                                                   "deterministic_flags": {}}),
                      metrics={"accuracy": 0.85})
            doc, code = reproduce.build(str(td), "exp1", "repro", "orig", None)
            self.assertIsNone(code)
            self.assertFalse(doc["identity_match"])
            self.assertIn("seeds", doc["identity_diff"])
            self.assertEqual(doc["verdict"], "incomparable")
            self.assertEqual(doc["metrics"], [])

    def test_data_identity_mismatch_incomparable(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._run(expd, "orig", metrics={"accuracy": 0.85})
            self._run(expd, "repro",
                      prov=self._prov(data={"dataset_refs": [
                          {"name": "d", "sha256": "c2", "split_sha256": "s1"}],
                          "preprocessing_hash": "p1"}),
                      metrics={"accuracy": 0.85})
            doc, code = reproduce.build(str(td), "exp1", "repro", "orig", None)
            self.assertIsNone(code)
            self.assertEqual(doc["verdict"], "incomparable")
            self.assertIn("data", doc["identity_diff"])

    def test_environment_hash_mismatch_incomparable(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            self._run(expd, "orig", metrics={"accuracy": 0.85})
            self._run(expd, "repro",
                      prov=self._prov(environment={"python_version": "3.13",
                                                   "environment_hash": "e2"}),
                      metrics={"accuracy": 0.85})
            doc, code = reproduce.build(str(td), "exp1", "repro", "orig", None)
            self.assertIsNone(code)
            self.assertEqual(doc["verdict"], "incomparable")
            self.assertIn("environment_hash", doc["identity_diff"])

    def test_cli_writes_artifact_and_exit_code(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            expd = make_exp(root)
            self._run(expd, "orig", metrics={"accuracy": 0.85})
            self._run(expd, "repro", metrics={"accuracy": 0.80})
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "reproduce.py"),
                 "--exp", "exp1", "--run", "repro", "--of", "orig",
                 "--repo-root", str(root)],
                capture_output=True, text=True)
            self.assertEqual(rc.returncode, 1, rc.stderr)  # deviated
            artifact = expd / "runs" / "repro" / "reproduction.json"
            self.assertTrue(artifact.exists())
            doc = json.loads(artifact.read_text())
            self.assertEqual(doc["schema"], "openharness.reproduction/1")
            self.assertEqual(doc["verdict"], "deviated")

    def test_missing_run_is_data_error(self):
        with tempfile.TemporaryDirectory() as td:
            make_exp(td)
            doc, code = reproduce.build(str(td), "exp1", "repro", "orig", None)
            self.assertIsNone(doc)
            self.assertEqual(code, 2)


class TestReproducibilityGuard(unittest.TestCase):
    """A declared `Reproduce: yes` plan must be recorded before DECIDE advances (ADR 0005 P5.3)."""

    def _ctx(self, expd):
        return (str(Path(expd).parent.parent), str(expd), Path(expd).name)

    def _exp_with_plan(self, td, reproduce="yes"):
        expd = make_exp(td)
        write(expd / "EXP.md", "# EXP — exp1\n## Hypothesis\nx\n"
              "## Reproducibility\n"
              f"- Reproduce: {reproduce}\n"
              "- Reproduction tolerance: 0.0\n"
              "- Reproduction of: candidate\n## Compute budget\n- Budget: 10 runs\n")
        return expd

    def _reproduction(self, expd, verdict, rid="repro"):
        rd = Path(expd) / "runs" / rid
        rd.mkdir(parents=True, exist_ok=True)
        write(rd / "reproduction.json", json.dumps({
            "schema": oracle.REPRODUCTION_SCHEMA, "experiment": "exp1",
            "original": "orig", "reproduction": rid, "identity_match": True,
            "identity_diff": [], "tolerance": 0.0, "metrics": [],
            "verdict": verdict}))
        return rd

    def _valid_eval(self):
        return {"schema": oracle.EVAL_SCHEMA, "experiment": "exp1",
                "baseline": ["b1"], "candidates": ["c0"],
                "comparisons": [{"metric": "accuracy", "split": "test",
                                 "verdict": "improved"}]}

    def test_reproducibility_ready_noop_without_plan(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)  # no '## Reproducibility' section
            ok, _ = oracle.reproducibility_ready(str(expd))
            self.assertTrue(ok)

    def test_reproducibility_ready_noop_with_reproduce_no(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td, reproduce="no")
            ok, why = oracle.reproducibility_ready(str(expd))
            self.assertTrue(ok, why)

    def test_reproducibility_ready_refuses_missing_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            ok, why = oracle.reproducibility_ready(str(expd))
            self.assertFalse(ok)
            self.assertIn("reproduction.json", why)

    def test_reproducibility_ready_accepts_reproduced(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            self._reproduction(expd, "reproduced")
            ok, why = oracle.reproducibility_ready(str(expd))
            self.assertTrue(ok, why)

    def test_reproducibility_ready_refuses_deviated(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            self._reproduction(expd, "deviated")
            ok, why = oracle.reproducibility_ready(str(expd))
            self.assertFalse(ok)
            self.assertIn("reproduced", why)

    def test_reproducibility_ready_accepts_not_applicable(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            rd = Path(expd) / "runs" / "repro"
            rd.mkdir(parents=True, exist_ok=True)
            write(rd / "reproduction.json",
                  json.dumps({"not_applicable": "multi-GPU nondeterministic"}))
            ok, why = oracle.reproducibility_ready(str(expd))
            self.assertTrue(ok, why)

    def test_decide_advance_refused_without_reproduction(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            write(expd / "evaluation.json", json.dumps(self._valid_eval()))
            args = argparse.Namespace(outcome="advance", note="x")
            self.assertEqual(oracle.cmd_decide(args, self._ctx(expd)), 2)

    def test_decide_advance_ok_with_reproduced(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            write(expd / "evaluation.json", json.dumps(self._valid_eval()))
            self._reproduction(expd, "reproduced")
            args = argparse.Namespace(outcome="advance", note="x")
            self.assertEqual(oracle.cmd_decide(args, self._ctx(expd)), 0)

    def test_check_flags_missing_reproduction_line(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td)
            body = ["# EVAL", "## Comparison", "accuracy b1 c0",
                    "## Significance", "## Criteria", "## Per-slice",
                    "## Calibration", "## Error analysis", "## Verdict"]
            write(expd / "EVALUATION.md", "\n".join(body) + "\n")
            problems = evaluate.check(str(expd))
            self.assertTrue(any("reproduction" in p for p in problems))
            # surfacing the reproduction line clears the check
            body.insert(6, "Reproduction: reproduced repro→orig Δ=0")
            write(expd / "EVALUATION.md", "\n".join(body) + "\n")
            problems = evaluate.check(str(expd))
            self.assertFalse(any("reproduction" in p for p in problems))

    def test_check_noop_with_reproduce_no(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp_with_plan(td, reproduce="no")
            body = ["# EVAL", "## Comparison", "accuracy b1 c0",
                    "## Significance", "## Criteria", "## Per-slice",
                    "## Calibration", "## Error analysis", "## Verdict"]
            write(expd / "EVALUATION.md", "\n".join(body) + "\n")
            problems = evaluate.check(str(expd))
            self.assertFalse(any("reproduction" in p for p in problems))

    def test_g9_blocks_decide(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "GATES.md", "# GATES\n"
                  "## G9 — Reproduction verified\n"
                  "- Before: decide\n- Type: artifact\n- Blocking: yes\n"
                  "- Check: file:experiments/exp1/runs/repro/reproduction.json\n")
            st = oracle.load_state(str(expd))
            st["state"] = "RECORD"
            oracle.save_state(str(expd), st)
            gates = oracle.parse_gates((expd / "GATES.md").read_text())
            directive, nxt = oracle.derive(str(expd), oracle.load_state(str(expd)),
                                           gates, oracle.scan_runs(str(expd)))
            self.assertIsNone(nxt)
            self.assertIn("G9", directive)
            st = oracle.load_state(str(expd))
            st["gates"]["G9"] = {"status": "met", "evidence": "x", "updated": "t"}
            directive, nxt = oracle.derive(str(expd), st, gates,
                                           oracle.scan_runs(str(expd)))
            self.assertEqual(nxt, "DECIDE")


class TestSelectionContract(unittest.TestCase):
    """selection.py + oracle: a search must be recorded before DECIDE advances (ADR 0003)."""

    def _ctx(self, expd):
        return (str(Path(expd).parent.parent), str(expd), Path(expd).name)

    def _exp(self, td):
        expd = make_exp(td)
        write(expd / "EXP.md", "# EXP — exp1\n## Hypothesis\nx\n"
              "## Compute budget\n- Budget: 10 runs\n"
              "## Search plan\n- Planned trials: 2\n- Selection metric: accuracy\n"
              "- Select split: val\n- Report split: test\n")
        return expd

    def _record(self, expd, rid, value=0.8):
        rd = expd / "runs" / rid
        rd.mkdir(parents=True, exist_ok=True)
        write(rd / "metrics.json", json.dumps({"accuracy": value}))
        args = argparse.Namespace(run=rid, source="tune", iteration=0, metric="accuracy")
        return selection.cmd_record(args, self._ctx(expd))

    def _finalize(self, expd, selected, confirmation=None):
        args = argparse.Namespace(selected=selected, metric="accuracy",
                                  select_split=None, report_split=None,
                                  p=None, correction="sidak",
                                  confirmation=confirmation)
        return selection.cmd_finalize(args, self._ctx(expd))

    def test_record_finalize_check_ok(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self.assertEqual(self._record(expd, "r1", 0.7), 0)
            self.assertEqual(self._record(expd, "r2", 0.9), 0)
            ledger = json.loads((expd / "trials.json").read_text())
            self.assertEqual(len(ledger["trials"]), 2)
            self.assertEqual(ledger["planned"], 2)
            self.assertEqual(ledger["trials"][1]["value"], 0.9)
            self.assertEqual(self._finalize(expd, "r2", "rconf"), 0)
            sel = json.loads((expd / "selection.json").read_text())
            self.assertEqual(sel["trials"], 2)
            self.assertEqual(sel["selected"], "r2")
            self.assertEqual(sel["select_split"], "val")
            self.assertEqual(selection.validate_selection(str(expd)), [])

    def test_record_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self._record(expd, "r1")
            ledger = json.loads((expd / "trials.json").read_text())
            self.assertEqual(len(ledger["trials"]), 1)

    def test_check_flags_missing_selection_after_search(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self._record(expd, "r2")
            problems = selection.validate_selection(str(expd))
            self.assertTrue(any("selection.json missing" in p for p in problems))

    def test_finalize_rejects_non_trial_selected(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self.assertEqual(self._finalize(expd, "r9"), 2)

    def test_selection_disagreeing_with_ledger_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self._record(expd, "r2")
            self._finalize(expd, "r2", "rconf")
            sel = json.loads((expd / "selection.json").read_text())
            sel["trial_ids"] = ["r1"]
            sel["trials"] = 1
            write(expd / "selection.json", json.dumps(sel))
            problems = selection.validate_selection(str(expd))
            self.assertTrue(any("disagree with the ledger" in p for p in problems))

    def test_correction_closed_form(self):
        self.assertAlmostEqual(selection.sidak(0.004, 20), 1 - (1 - 0.004) ** 20)
        self.assertEqual(selection.bonferroni(0.004, 20), min(1.0, 0.08))
        self.assertIsNone(selection.apply_correction("sidak", None, 5))
        self.assertIsNone(selection.apply_correction("sidak", 0.01, 1))

    def test_adjusted_p_rises_with_k(self):
        ps = [selection.sidak(0.01, k) for k in range(2, 11)]
        self.assertEqual(ps, sorted(ps))

    def test_finalize_records_correction_over_k(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1", 0.7)
            self._record(expd, "r2", 0.9)
            args = argparse.Namespace(selected="r2", metric="accuracy",
                                      select_split=None, report_split=None,
                                      p=0.01, correction="bonferroni",
                                      confirmation="rconf")
            self.assertEqual(selection.cmd_finalize(args, self._ctx(expd)), 0)
            sel = json.loads((expd / "selection.json").read_text())
            self.assertEqual(sel["correction"], "bonferroni")
            self.assertEqual(sel["p_selection"], 0.01)
            self.assertAlmostEqual(sel["p_selection_adjusted"], 0.02)
            self.assertEqual(selection.validate_selection(str(expd)), [])

    def test_finalize_single_trial_is_not_applicable(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1", 0.8)
            self.assertEqual(self._finalize(expd, "r1"), 0)
            sel = json.loads((expd / "selection.json").read_text())
            self.assertEqual(sel["correction"], "not_applicable")
            self.assertIsNone(sel["p_selection_adjusted"])
            self.assertEqual(selection.validate_selection(str(expd)), [])

    def test_check_flags_tampered_correction(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self._record(expd, "r2")
            args = argparse.Namespace(selected="r2", metric="accuracy",
                                      select_split=None, report_split=None,
                                      p=0.01, correction="sidak",
                                      confirmation="rconf")
            selection.cmd_finalize(args, self._ctx(expd))
            sel = json.loads((expd / "selection.json").read_text())
            sel["p_selection_adjusted"] = 0.5
            write(expd / "selection.json", json.dumps(sel))
            problems = selection.validate_selection(str(expd))
            self.assertTrue(any("does not match the stated correction" in p
                                for p in problems))

    def test_finalize_requires_confirmation_when_searched(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self._record(expd, "r2")
            self.assertEqual(self._finalize(expd, "r2"), 2)
            self.assertFalse((expd / "selection.json").exists())

    def test_finalize_rejects_confirmation_reusing_a_trial(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self._record(expd, "r2")
            self.assertEqual(self._finalize(expd, "r2", "r1"), 2)

    def test_finalize_records_confirmation(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self._record(expd, "r2")
            self.assertEqual(self._finalize(expd, "r2", "rc1,rc2"), 0)
            sel = json.loads((expd / "selection.json").read_text())
            self.assertEqual(sel["confirmation"], ["rc1", "rc2"])
            self.assertTrue(sel["confirmed"])
            self.assertEqual(selection.validate_selection(str(expd)), [])

    def test_tune_plan_recorded_and_reconciled(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)  # plan pre-registers 2 trials
            for rid, v in (("r1", 0.7), ("r2", 0.8), ("r3", 0.9)):
                self.assertEqual(self._record(expd, rid, v), 0)
            ledger = json.loads((expd / "trials.json").read_text())
            self.assertEqual(ledger["planned"], 2)
            self.assertEqual(len(ledger["trials"]), 3)
            self.assertEqual(self._finalize(expd, "r3", "rconf"), 0)
            # overrunning the plan is visible but never blocks the loop
            self.assertEqual(selection.validate_selection(str(expd)), [])
            self.assertTrue(any("forking path" in w
                                for w in selection.plan_warnings(str(expd))))

    def test_oracle_confirmation_must_resolve_on_disk(self):
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self._record(expd, "r2")
            self._finalize(expd, "r2", "rc1")
            ok, why = oracle.selection_ready(str(expd))
            self.assertFalse(ok)
            self.assertIn("COMPLETE", why)
            write(expd / "runs" / "rc1" / "manifest.json",
                  json.dumps({"status": "COMPLETE"}))
            ok, why = oracle.selection_ready(str(expd))
            self.assertTrue(ok, why)

    def test_oracle_selection_not_applicable_without_search(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            ok, why = oracle.selection_ready(str(expd))
            self.assertTrue(ok, why)

    def test_oracle_advance_requires_selection_when_searched(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as td:
            expd = self._exp(td)
            self._record(expd, "r1")
            self._record(expd, "r2")
            ok, why = oracle.selection_ready(str(expd))
            self.assertFalse(ok)
            self.assertIn("selection.json", why)
            args = argparse.Namespace(outcome="advance", note="x")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = oracle.cmd_decide(args, self._ctx(expd))
            self.assertEqual(rc, 2)
            self.assertIn("selection.json", err.getvalue())

    def test_finish_advance_requires_selection(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "EVALUATION.md", "# E\nrun-1\n")
            write(expd / "AUDIT.md", "## Findings\n- ok\nAUDIT: PASS\n")
            write(expd / "evaluation.json", json.dumps({
                "schema": oracle.EVAL_SCHEMA, "experiment": "exp1",
                "baseline": ["b1"], "candidates": ["run-1"],
                "comparisons": [{"metric": "accuracy", "verdict": "improved"}]}))
            write(expd / "trials.json", json.dumps({
                "schema": "openharness.trials/1", "experiment": "exp1",
                "trials": [{"run_id": "r1"}, {"run_id": "r2"}]}))
            st = oracle.load_state(str(expd))
            st["decision"] = {"outcome": "advance"}
            st["runs"] = [{"run_id": "run-1", "state": "COMPLETE"}]
            oracle.save_state(str(expd), st)
            args = argparse.Namespace(outcome="advance")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = oracle.cmd_finish(args, self._ctx(expd))
            self.assertEqual(rc, 2)
            self.assertIn("selection.json", err.getvalue())


class TestEvaluate(unittest.TestCase):
    """evaluate.py: CI, effect size, Holm-corrected significance (ADR 0002)."""

    def _run(self, root, rid, metrics, ref=None):
        rd = Path(root) / "experiments" / "exp1" / "runs" / rid
        rd.mkdir(parents=True, exist_ok=True)
        write(rd / "metrics.json", json.dumps(metrics))
        prov = {"data": {"dataset_refs": [ref] if ref else []}}
        write(rd / "provenance.json", json.dumps(prov))
        return rd

    def _args(self, root, baseline, candidate, metric=None, slices=None,
              bootstrap=1000, bootstrap_min_samples=20, shift_reference=None,
              shift_features=None, shift_threshold=None):
        return argparse.Namespace(
            exp="exp1", repo_root=str(root), export=None, baseline=baseline,
            candidate=candidate, metric=metric, split="test", alpha=0.05,
            slices=slices, slice_tolerance=0.0,
            bootstrap=bootstrap, bootstrap_min_samples=bootstrap_min_samples,
            shift_reference=shift_reference, shift_features=shift_features,
            shift_threshold=shift_threshold)

    def _run_pred(self, root, rid, metrics, records, ref=None):
        rd = self._run(root, rid, metrics, ref=ref)
        art = Path(root) / "artifacts" / "predictions" / rid
        art.mkdir(parents=True, exist_ok=True)
        write(art / "preds.json", json.dumps(records))
        write(rd / "manifest.json", json.dumps({"artifacts": [
            {"path": f"artifacts/predictions/{rid}/preds.json", "kind": "predictions"}]}))
        return rd

    def test_t_crit_known_values(self):
        self.assertAlmostEqual(evaluate.t_crit(1, 0.05), 12.706, places=2)
        self.assertAlmostEqual(evaluate.t_crit(10, 0.05), 2.228, places=2)

    def test_group_stats_single_run_has_no_interval(self):
        self.assertIsNone(evaluate.group_stats([0.5], 0.05)["ci"])
        s = evaluate.group_stats([0.4, 0.5, 0.6], 0.05)
        self.assertAlmostEqual(s["mean"], 0.5)
        self.assertLess(s["ci"][0], 0.5)
        self.assertGreater(s["ci"][1], 0.5)

    def test_holm_monotone_and_bounded(self):
        adj = evaluate.holm([0.001, 0.02, 0.04])
        self.assertTrue(all(0.0 <= a <= 1.0 for a in adj))
        self.assertTrue(adj[0] <= adj[1] <= adj[2])

    def test_build_flags_improved(self):
        with tempfile.TemporaryDirectory() as td:
            for i, v in enumerate((0.80, 0.81, 0.79)):
                self._run(td, f"b{i}", {"accuracy": v})
            for i, v in enumerate((0.90, 0.91, 0.89)):
                self._run(td, f"c{i}", {"accuracy": v})
            doc = evaluate.build(self._args(td, "b0,b1,b2", "c0,c1,c2"))
            c = doc["comparisons"][0]
            self.assertEqual(c["verdict"], "improved")
            self.assertTrue(c["significant"])
            self.assertGreater(c["effect_size"], 1.0)
            self.assertIsNotNone(c["baseline"]["ci"])

    def test_build_single_run_is_undetermined(self):
        with tempfile.TemporaryDirectory() as td:
            self._run(td, "b0", {"accuracy": 0.80})
            self._run(td, "c0", {"accuracy": 0.90})
            doc = evaluate.build(self._args(td, "b0", "c0"))
            c = doc["comparisons"][0]
            self.assertEqual(c["verdict"], "undetermined")
            self.assertIsNone(c["baseline"]["ci"])
            self.assertIsNone(c["p_value"])

    def test_build_demotes_unconfirmed_selected_candidate(self):
        with tempfile.TemporaryDirectory() as td:
            for i, v in enumerate((0.80, 0.81, 0.79)):
                self._run(td, f"b{i}", {"accuracy": v})
            for i, v in enumerate((0.90, 0.91, 0.89)):
                self._run(td, f"c{i}", {"accuracy": v})
            sel = {"schema": "openharness.selection/1", "experiment": "exp1",
                   "metric": "accuracy", "selected": "c0", "trials": 2,
                   "confirmed": False, "confirmation": [],
                   "correction": "sidak", "p_selection": 0.01,
                   "p_selection_adjusted": 0.02}
            write(Path(td) / "experiments" / "exp1" / "selection.json",
                  json.dumps(sel))
            doc = evaluate.build(self._args(td, "b0,b1,b2", "c0,c1,c2"))
            self.assertEqual(doc["comparisons"][0]["verdict"], "within-noise")
            self.assertFalse(doc["selection"]["confirmed"])

    def test_build_confirmed_selection_reports_confirmation(self):
        with tempfile.TemporaryDirectory() as td:
            for i, v in enumerate((0.80, 0.81, 0.79)):
                self._run(td, f"b{i}", {"accuracy": v})
            for i, v in enumerate((0.90, 0.91, 0.89)):
                self._run(td, f"c{i}", {"accuracy": v})
            for i, v in enumerate((0.88, 0.89, 0.87)):
                self._run(td, f"k{i}", {"accuracy": v})
            sel = {"schema": "openharness.selection/1", "experiment": "exp1",
                   "metric": "accuracy", "selected": "c0", "trials": 2,
                   "confirmed": True, "confirmation": ["k0", "k1", "k2"],
                   "correction": "sidak", "p_selection": 0.01,
                   "p_selection_adjusted": 0.02}
            write(Path(td) / "experiments" / "exp1" / "selection.json",
                  json.dumps(sel))
            doc = evaluate.build(self._args(td, "b0,b1,b2", "c0,c1,c2"))
            c = doc["comparisons"][0]
            self.assertEqual(c["reported_from"], "confirmation")
            self.assertAlmostEqual(c["candidate"]["mean"], 0.88, places=6)
            self.assertEqual(c["verdict"], "improved")
            self.assertTrue(doc["selection"]["confirmed"])

    def test_build_confirmed_but_non_surviving_is_within_noise(self):
        with tempfile.TemporaryDirectory() as td:
            for i, v in enumerate((0.80, 0.81, 0.79)):
                self._run(td, f"b{i}", {"accuracy": v})
            for i, v in enumerate((0.90, 0.91, 0.89)):
                self._run(td, f"c{i}", {"accuracy": v})
            for i, v in enumerate((0.801, 0.802, 0.799)):
                self._run(td, f"k{i}", {"accuracy": v})
            sel = {"schema": "openharness.selection/1", "experiment": "exp1",
                   "metric": "accuracy", "selected": "c0", "trials": 2,
                   "confirmed": True, "confirmation": ["k0", "k1", "k2"],
                   "correction": "sidak", "p_selection": 0.01,
                   "p_selection_adjusted": 0.02}
            write(Path(td) / "experiments" / "exp1" / "selection.json",
                  json.dumps(sel))
            doc = evaluate.build(self._args(td, "b0,b1,b2", "c0,c1,c2"))
            self.assertEqual(doc["comparisons"][0]["verdict"], "within-noise")

    def test_build_within_noise(self):
        with tempfile.TemporaryDirectory() as td:
            for i, v in enumerate((0.80, 0.81, 0.79)):
                self._run(td, f"b{i}", {"accuracy": v})
            for i, v in enumerate((0.801, 0.811, 0.789)):
                self._run(td, f"c{i}", {"accuracy": v})
            doc = evaluate.build(self._args(td, "b0,b1,b2", "c0,c1,c2"))
            self.assertEqual(doc["comparisons"][0]["verdict"], "within-noise")

    def test_build_incomparable_on_split_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            r1 = {"sha256": "same", "split_sha256": "s1"}
            r2 = {"sha256": "same", "split_sha256": "s2"}
            for i in range(2):
                self._run(td, f"b{i}", {"accuracy": 0.8 + i * 0.01}, ref=r1)
            for i in range(2):
                self._run(td, f"c{i}", {"accuracy": 0.9 + i * 0.01}, ref=r2)
            doc = evaluate.build(self._args(td, "b0,b1", "c0,c1"))
            self.assertEqual(doc["comparisons"][0]["verdict"], "incomparable")

    def test_written_json_satisfies_oracle(self):
        with tempfile.TemporaryDirectory() as td:
            for i, v in enumerate((0.80, 0.81, 0.79)):
                self._run(td, f"b{i}", {"accuracy": v})
            for i, v in enumerate((0.90, 0.91, 0.89)):
                self._run(td, f"c{i}", {"accuracy": v})
            doc = evaluate.build(self._args(td, "b0,b1,b2", "c0,c1,c2"))
            out = Path(td) / "experiments" / "exp1" / "evaluation.json"
            evaluate.write_json(str(out), doc)
            self.assertTrue(oracle.evaluation_ready(str(out.parent))[0])

    def _group_recs(self, group, n, correct):
        return [{"y_true": 1, "y_pred": 1 if correct else 0, "group": group}
                for _ in range(n)]

    def test_slices_bootstrap_ci_and_worst_group(self):
        with tempfile.TemporaryDirectory() as td:
            b_recs = self._group_recs("a", 30, True) + self._group_recs("b", 30, True)
            c_recs = self._group_recs("a", 30, True) + self._group_recs("b", 30, False)
            self._run_pred(td, "b0", {"accuracy": 1.0}, b_recs)
            self._run_pred(td, "c0", {"accuracy": 0.5}, c_recs)
            doc = evaluate.build(
                self._args(td, "b0", "c0", metric="accuracy", slices="group"))
            rows = {s["value"]: s for s in doc["slices"]}
            self.assertEqual(rows["a"]["verdict"], "within-tolerance")
            self.assertEqual(rows["b"]["verdict"], "regressed")
            self.assertIsNotNone(rows["b"]["ci"])
            self.assertLess(rows["b"]["ci"][1], 0.0)  # interval clears the tolerance
            r = doc["robustness"]
            self.assertIn("b", r["regressed_slices"])
            self.assertEqual(r["worst_group"]["value"], "b")
            self.assertIsNone(r["worst_group"]["floor"])
            self.assertEqual(r["verdict"], "ok")  # no floor -> recorded, not gated

    def test_worst_group_below_floor(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "EXP.md", "# EXP — exp1\n## Hypothesis\nx\n"
                  "## Robustness\n- Worst-group floor: -0.02 delta on test\n"
                  "## Compute budget\n- Budget: 10 runs\n")
            b_recs = self._group_recs("a", 30, True) + self._group_recs("b", 30, True)
            c_recs = self._group_recs("a", 30, True) + self._group_recs("b", 30, False)
            self._run_pred(td, "b0", {"accuracy": 1.0}, b_recs)
            self._run_pred(td, "c0", {"accuracy": 0.5}, c_recs)
            doc = evaluate.build(
                self._args(td, "b0", "c0", metric="accuracy", slices="group"))
            wg = doc["robustness"]["worst_group"]
            self.assertEqual(wg["value"], "b")
            self.assertEqual(wg["floor"], -0.02)
            self.assertEqual(wg["verdict"], "below-floor")
            self.assertEqual(doc["robustness"]["verdict"], "below-floor")

    def test_slices_small_group_undetermined(self):
        with tempfile.TemporaryDirectory() as td:
            self._run_pred(td, "b0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "group": "a"}])
            self._run_pred(td, "c0", {"accuracy": 0.0},
                           [{"y_true": 1, "y_pred": 0, "group": "a"}])
            doc = evaluate.build(
                self._args(td, "b0", "c0", metric="accuracy", slices="group"))
            self.assertEqual(doc["slices"][0]["verdict"], "undetermined")
            self.assertIsNone(doc["slices"][0]["ci"])
            self.assertEqual(doc["robustness"]["worst_group"]["verdict"], "undetermined")
            self.assertEqual(doc["robustness"]["verdict"], "undetermined")

    def _cohort(self, root, cid, records, dataset=None):
        p = Path(root) / "artifacts" / "cohorts" / cid / "cohort.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        write(p, json.dumps({"schema": "openharness.cohort/1", "cohort": cid,
                             "dataset": dataset, "records": records}))
        return p

    def test_shift_stable_identical_cohorts(self):
        with tempfile.TemporaryDirectory() as td:
            ref = ([{"key": f"r{i}", "features": {"region": "a"}} for i in range(25)]
                   + [{"key": f"s{i}", "features": {"region": "b"}} for i in range(25)])
            self._cohort(td, "c-ref", ref)
            self._run_pred(td, "b0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "region": "a"}])
            eval_recs = ([{"y_true": 1, "y_pred": 1, "region": "a"} for _ in range(25)]
                         + [{"y_true": 1, "y_pred": 1, "region": "b"} for _ in range(25)])
            self._run_pred(td, "c0", {"accuracy": 1.0}, eval_recs)
            doc = evaluate.build(self._args(td, "b0", "c0", metric="accuracy",
                                            shift_reference="c-ref",
                                            shift_features="region"))
            sh = doc["shift"]
            self.assertEqual(sh["verdict"], "stable")
            self.assertEqual(sh["features"][0]["kind"], "categorical")
            self.assertLess(sh["features"][0]["psi"], 0.01)

    def test_shift_shifted_cohort(self):
        with tempfile.TemporaryDirectory() as td:
            ref = [{"key": f"r{i}", "features": {"region": "a"}} for i in range(50)]
            self._cohort(td, "c-ref", ref)
            self._run_pred(td, "b0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "region": "b"}])
            self._run_pred(td, "c0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "region": "b"}] * 50)
            doc = evaluate.build(self._args(td, "b0", "c0", metric="accuracy",
                                            shift_reference="c-ref",
                                            shift_features="region"))
            sh = doc["shift"]
            self.assertEqual(sh["features"][0]["verdict"], "shifted")
            self.assertEqual(sh["verdict"], "shifted")
            self.assertGreater(sh["features"][0]["psi"], 0.25)

    def test_shift_continuous_feature_stable(self):
        with tempfile.TemporaryDirectory() as td:
            vals = [round(i * 0.1, 3) for i in range(1, 51)]
            ref = [{"key": f"r{i}", "features": {"tenure": v}} for i, v in enumerate(vals)]
            self._cohort(td, "c-ref", ref)
            self._run_pred(td, "b0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "tenure": vals[0]}])
            self._run_pred(td, "c0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "tenure": v} for v in vals])
            doc = evaluate.build(self._args(td, "b0", "c0", metric="accuracy",
                                            shift_reference="c-ref",
                                            shift_features="tenure"))
            f = doc["shift"]["features"][0]
            self.assertEqual(f["kind"], "continuous")
            self.assertEqual(f["verdict"], "stable")
            self.assertLess(f["psi"], 0.01)

    def test_shift_absent_reference_not_applicable(self):
        with tempfile.TemporaryDirectory() as td:
            self._run(td, "b0", {"accuracy": 0.8})
            self._run(td, "c0", {"accuracy": 0.9})
            doc = evaluate.build(self._args(td, "b0", "c0", metric="accuracy"))
            self.assertIn("not_applicable", doc["shift"])

    def test_shift_signature_mismatch_incomparable(self):
        with tempfile.TemporaryDirectory() as td:
            ref = [{"key": "r", "features": {"region": "a"}}]
            self._cohort(td, "c-ref", ref, dataset="other:signature")
            sig = {"sha256": "same", "split_sha256": "s1"}
            self._run_pred(td, "b0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "region": "a"}], ref=sig)
            self._run_pred(td, "c0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "region": "a"}], ref=sig)
            doc = evaluate.build(self._args(td, "b0", "c0", metric="accuracy",
                                            shift_reference="c-ref",
                                            shift_features="region"))
            self.assertIn("not_applicable", doc["shift"])
            self.assertIn("INCOMPARABLE", doc["shift"]["not_applicable"])

    def test_shift_reads_exp_plan(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(td)
            write(expd / "EXP.md", "# EXP — exp1\n## Hypothesis\nx\n"
                  "## Robustness\n- Shift features: region\n- Shift reference: c-ref\n"
                  "- Shift threshold: 0.25\n## Compute budget\n- Budget: 10 runs\n")
            self._cohort(td, "c-ref",
                         [{"key": f"r{i}", "features": {"region": "a"}} for i in range(50)])
            self._run_pred(td, "b0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "region": "b"}])
            self._run_pred(td, "c0", {"accuracy": 1.0},
                           [{"y_true": 1, "y_pred": 1, "region": "b"}] * 50)
            doc = evaluate.build(self._args(td, "b0", "c0", metric="accuracy"))
            self.assertEqual(doc["shift"]["verdict"], "shifted")

    def test_slices_absent_predictions_not_applicable(self):
        with tempfile.TemporaryDirectory() as td:
            self._run(td, "b0", {"accuracy": 0.8})
            self._run(td, "c0", {"accuracy": 0.9})
            doc = evaluate.build(
                self._args(td, "b0", "c0", metric="accuracy", slices="group"))
            self.assertIn("not_applicable", doc["slices"])
            self.assertIn("not_applicable", doc["robustness"])
            self.assertIn("not_applicable", doc["calibration"])

    def test_calibration_ece_from_synthetic(self):
        with tempfile.TemporaryDirectory() as td:
            recs = [{"y_true": 1, "y_pred": 1, "prob": 0.9},
                    {"y_true": 1, "y_pred": 1, "prob": 0.8},
                    {"y_true": 0, "y_pred": 0, "prob": 0.2},
                    {"y_true": 0, "y_pred": 0, "prob": 0.1}]
            self._run_pred(td, "c0", {"accuracy": 1.0}, recs)
            self._run(td, "b0", {"accuracy": 1.0})
            doc = evaluate.build(self._args(td, "b0", "c0", metric="accuracy"))
            cal = doc["calibration"]
            exp_ece = (abs(1 - 0.9) + abs(1 - 0.8)
                       + abs(0 - 0.2) + abs(0 - 0.1)) / 4
            self.assertAlmostEqual(cal["ece"], exp_ece, places=6)
            self.assertAlmostEqual(cal["brier"], 0.025, places=6)
            self.assertEqual(cal["n"], 4)

    def test_error_analysis_confusion(self):
        recs = [{"y_true": 0, "y_pred": 0}, {"y_true": 0, "y_pred": 1},
                {"y_true": 1, "y_pred": 0}, {"y_true": 1, "y_pred": 0},
                {"y_true": 1, "y_pred": 1}]
        ea = evaluate.error_analysis(recs)
        self.assertEqual(ea["n"], 5)
        self.assertEqual(ea["total_errors"], 3)
        self.assertEqual(ea["top_confusions"][0], {"true": "1", "pred": "0", "count": 2})
        pc = {r["label"]: r for r in ea["per_class"]}
        self.assertEqual(pc["0"]["errors"], 1)
        self.assertEqual(pc["1"]["errors"], 2)

    def test_error_analysis_absent_is_none(self):
        self.assertIsNone(evaluate.error_analysis([{"key": "x"}]))

    def test_build_includes_error_analysis(self):
        with tempfile.TemporaryDirectory() as td:
            recs = [{"y_true": 0, "y_pred": 0}, {"y_true": 1, "y_pred": 0}]
            self._run_pred(td, "c0", {"accuracy": 0.5}, recs)
            self._run(td, "b0", {"accuracy": 0.5})
            doc = evaluate.build(self._args(td, "b0", "c0", metric="accuracy"))
            self.assertEqual(doc["error_analysis"]["total_errors"], 1)

    def _contract_doc(self, expd, eval_md):
        write(expd / "EXP.md", "# EXP\n## Success criteria\n"
              "| Metric | Baseline | Threshold | Split |\n|---|---|---|---|\n"
              "| accuracy | b1 | >= 0.85 | test |\n")
        write(expd / "EVALUATION.md", eval_md)
        write(expd / "evaluation.json", json.dumps({
            "schema": "openharness.evaluation/1", "experiment": "exp1",
            "baseline": ["b0"], "candidates": ["c0"],
            "comparisons": [{"metric": "accuracy", "verdict": "improved"}]}))

    def test_check_flags_missing_section(self):
        with tempfile.TemporaryDirectory() as td:
            expd = Path(td) / "experiments" / "exp1"
            expd.mkdir(parents=True)
            self._contract_doc(expd, "# EVAL\n## Comparison\naccuracy b0/c0\n")
            problems = evaluate.check(str(expd))
            self.assertTrue(any("Significance" in p for p in problems))
            self.assertTrue(any("Calibration" in p for p in problems))

    def test_check_passes_on_complete_doc(self):
        with tempfile.TemporaryDirectory() as td:
            expd = Path(td) / "experiments" / "exp1"
            expd.mkdir(parents=True)
            body = ["# EVAL", "## Comparison", "accuracy b0 c0",
                    "## Significance", "## Criteria", "## Per-slice",
                    "## Calibration", "## Error analysis", "## Verdict"]
            self._contract_doc(expd, "\n".join(body) + "\n")
            self.assertEqual(evaluate.check(str(expd)), [])

    def test_check_flags_uncited_selected_run(self):
        with tempfile.TemporaryDirectory() as td:
            expd = Path(td) / "experiments" / "exp1"
            expd.mkdir(parents=True)
            body = ["# EVAL", "## Comparison", "accuracy b0 c0",
                    "## Significance", "## Criteria", "## Per-slice",
                    "## Calibration", "## Error analysis", "## Verdict"]
            self._contract_doc(expd, "\n".join(body) + "\n")
            write(expd / "evaluation.json", json.dumps({
                "schema": "openharness.evaluation/1", "experiment": "exp1",
                "baseline": ["b0"], "candidates": ["c0"],
                "comparisons": [{"metric": "accuracy", "verdict": "improved"}],
                "selection": {"trials": 2, "selected": "rSEL",
                              "confirmation": ["rCONF"], "confirmed": True}}))
            problems = evaluate.check(str(expd))
            self.assertTrue(any("rSEL" in p and "absent" in p for p in problems))
            self.assertTrue(any("rCONF" in p and "absent" in p for p in problems))

    def test_check_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as td:
            expd = Path(td) / "experiments" / "exp1"
            expd.mkdir(parents=True)
            self._contract_doc(expd, "# EVAL\n## Comparison\n")
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "evaluate.py"), "--check",
                 "--exp", "exp1", "--repo-root", td], capture_output=True)
            self.assertEqual(rc.returncode, 1)

    def test_cli_help_exits_zero(self):
        rc = subprocess.run([sys.executable, str(SKILLS / "evaluate.py"), "--help"],
                            capture_output=True)
        self.assertEqual(rc.returncode, 0)


class TestRunExperiment(unittest.TestCase):
    def test_run_produces_bundle(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write(root / "exp.sh", "")  # placeholder
            expd = make_exp(root)
            rd = expd / "runs" / "r1"
            rd.mkdir(parents=True)
            write(rd / "config.yaml", "x: 1\n")
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "run_experiment.py"),
                 "--exp", "exp1", "--run-id", "r1", "--repo-root", str(root),
                 "--seeds", '{"python":1}',
                 "--entrypoint", sys.executable, "-c",
                 "print('METRIC accuracy=0.9'); print('METRIC f1=0.8')"],
                capture_output=True, text=True, cwd=root)
            self.assertEqual(rc.returncode, 0, rc.stderr)
            for fn in ("config.yaml", "metrics.json", "provenance.json", "manifest.json"):
                self.assertTrue((rd / fn).exists(), fn)
            metrics = json.loads((rd / "metrics.json").read_text())
            self.assertEqual(metrics["accuracy"], 0.9)
            manifest = json.loads((rd / "manifest.json").read_text())
            # provenance may be incomplete outside a git repo -> UNVERIFIED allowed
            self.assertIn(manifest["status"], ("COMPLETE", "UNVERIFIED"))

    def test_artifact_kind_inferred(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            expd = make_exp(root)
            rd = expd / "runs" / "r1"
            rd.mkdir(parents=True)
            write(rd / "config.yaml", "x: 1\n")
            art = root / "artifacts" / "checkpoints" / "r1"
            write(art / "model.safetensors", "weights")
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "run_experiment.py"),
                 "--exp", "exp1", "--run-id", "r1", "--repo-root", str(root),
                 "--artifact", str(art),
                 "--entrypoint", sys.executable, "-c", "print('METRIC accuracy=0.9')"],
                capture_output=True, text=True, cwd=root)
            self.assertEqual(rc.returncode, 0, rc.stderr)
            manifest = json.loads((rd / "manifest.json").read_text())
            self.assertEqual(manifest["artifacts"][0]["kind"], "checkpoint")
            self.assertTrue(manifest["artifacts"][0]["resumable"])

    def test_missing_exp_fails(self):
        with tempfile.TemporaryDirectory() as td:
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "run_experiment.py"),
                 "--exp", "nope", "--repo-root", td,
                 "--entrypoint", sys.executable, "-c", "pass"],
                capture_output=True, text=True)
            self.assertEqual(rc.returncode, 2)

    def test_exp_no_data_marker(self):
        with tempfile.TemporaryDirectory() as td:
            expd = make_exp(Path(td))
            self.assertFalse(run_experiment.exp_declares_no_data(str(expd)))
            with open(expd / "EXP.md", "a") as f:
                f.write("\n## Data — none\n")
            self.assertTrue(run_experiment.exp_declares_no_data(str(expd)))


class TestTrackCompareAudit(unittest.TestCase):
    def test_track_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            db = str(Path(td) / "t.db")
            root = Path(td)
            expd = make_exp(root)
            rd = expd / "runs" / "r1"
            rd.mkdir(parents=True)
            write(rd / "manifest.json", '{"run_id":"r1","experiment":"exp1","status":"COMPLETE"}')
            write(rd / "metrics.json", '{"accuracy":0.9,"f1":0.8}')
            write(rd / "provenance.json", '{"code":{"git_sha":"abc"}}')
            env = dict(os.environ, OPENHARNESS_ML_DB=db)
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "track.py"), "register",
                 "--exp", "exp1", "--run-dir", str(rd)],
                capture_output=True, text=True, env=env, cwd=td)
            self.assertEqual(rc.returncode, 0, rc.stderr)
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "track.py"), "status", "--exp", "exp1"],
                capture_output=True, text=True, env=env, cwd=td)
            self.assertIn("COMPLETE", rc.stdout)

    def test_compare_regression(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            expd = make_exp(root)
            for rid, acc in (("base", 0.9), ("cand", 0.8)):
                rd = expd / "runs" / rid
                rd.mkdir(parents=True)
                write(rd / "metrics.json", json.dumps({"accuracy": acc}))
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "compare.py"),
                 "--exp", "exp1", "--repo-root", str(root),
                 "--baseline", "base", "--candidate", "cand"],
                capture_output=True, text=True)
            self.assertEqual(rc.returncode, 1)  # regression flagged
            self.assertIn("REGRESSION", rc.stdout)

    def test_compare_grouped_significance(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            expd = make_exp(root)
            # 3 baseline runs ~0.5, 3 candidate runs ~0.9 -> significant
            for i, v in enumerate((0.50, 0.52, 0.48)):
                rd = expd / "runs" / f"b{i}"
                rd.mkdir(parents=True)
                write(rd / "metrics.json", json.dumps({"accuracy": v}))
            for i, v in enumerate((0.90, 0.91, 0.89)):
                rd = expd / "runs" / f"c{i}"
                rd.mkdir(parents=True)
                write(rd / "metrics.json", json.dumps({"accuracy": v}))
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "compare.py"),
                 "--exp", "exp1", "--repo-root", str(root),
                 "--baseline", "b0,b1,b2", "--candidate", "c0,c1,c2"],
                capture_output=True, text=True)
            self.assertEqual(rc.returncode, 0)
            self.assertIn("significance", rc.stdout)
            self.assertNotIn("UNDETERMINED", rc.stdout)
            self.assertRegex(rc.stdout, r"p=\d")

    def test_compare_flags_incomparable_datasets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            expd = make_exp(root)
            for rid, acc, dh in (("base", 0.90, "aaa"), ("cand", 0.95, "bbb")):
                rd = expd / "runs" / rid
                rd.mkdir(parents=True)
                write(rd / "metrics.json", json.dumps({"accuracy": acc}))
                write(rd / "provenance.json", json.dumps(
                    {"data": {"dataset_refs": [{"name": "d", "sha256": dh}]}}))
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "compare.py"),
                 "--exp", "exp1", "--repo-root", str(root),
                 "--baseline", "base", "--candidate", "cand"],
                capture_output=True, text=True)
            self.assertIn("INCOMPARABLE", rc.stdout)

    def test_compare_flags_incomparable_split_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            expd = make_exp(root)
            # Same content hash, different split hash -> not comparable.
            for rid, acc, ss in (("base", 0.90, "s1"), ("cand", 0.95, "s2")):
                rd = expd / "runs" / rid
                rd.mkdir(parents=True)
                write(rd / "metrics.json", json.dumps({"accuracy": acc}))
                write(rd / "provenance.json", json.dumps(
                    {"data": {"dataset_refs": [
                        {"name": "d", "sha256": "same", "split": ["train"],
                         "split_sha256": ss}]}}))
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "compare.py"),
                 "--exp", "exp1", "--repo-root", str(root),
                 "--baseline", "base", "--candidate", "cand"],
                capture_output=True, text=True)
            self.assertIn("INCOMPARABLE", rc.stdout)

    def test_data_audit_leakage(self):
        with tempfile.TemporaryDirectory() as td:
            train = write(Path(td) / "train.csv",
                          "text,label\nhello good,pos\nbye bad,neg\n")
            test = write(Path(td) / "test.csv",
                         "text,label\nhello good,pos\nnew row,neu\n")
            rc = subprocess.run(
                [sys.executable, str(SKILLS / "data_audit.py"),
                 "--data", str(test), "--reference", str(train),
                 "--label-col", "label"],
                capture_output=True, text=True)
            self.assertEqual(rc.returncode, 1)  # leakage = blocking
            self.assertIn("leakage", rc.stdout)


class TestContractSync(unittest.TestCase):
    def test_manifest_and_headers(self):
        manifest = json.loads((ROOT / "SELF" / "sync.json").read_text())
        self.assertIn("pinned_sha", manifest["upstream"])
        for contract in manifest["contracts"]:
            text = (ROOT / contract).read_text()
            self.assertIn("Shared contract", text,
                          f"{contract} missing do-not-diverge header")

    def test_help(self):
        rc = subprocess.run([sys.executable, str(SKILLS / "contract_sync.py"),
                             "--help"], capture_output=True, text=True)
        self.assertEqual(rc.returncode, 0)


class TestEnvCapture(unittest.TestCase):
    def test_file_dir_hash(self):
        with tempfile.TemporaryDirectory() as td:
            f = write(Path(td) / "a.txt", "hello")
            self.assertEqual(len(env_capture.file_hash(str(f))), 64)
            self.assertEqual(len(env_capture.dir_hash(str(td))), 64)

    def test_provenance_complete(self):
        def prov(data):
            return {"code": {"git_sha": "x", "entrypoint": "e"},
                    "determinism": {"seeds": {"python": 1}},
                    "environment": {"python_version": "3.13"},
                    "data": data,
                    "config": {"sha256": "y"}}

        ref = {"name": "d", "sha256": "abc", "split": ["train"],
               "split_sha256": "s1"}
        self.assertTrue(env_capture.provenance_complete(
            prov({"dataset_refs": [ref], "preprocessing_hash": "p"})))
        # explicit no-data opt-out
        self.assertTrue(env_capture.provenance_complete(
            prov({"dataset_refs": [], "none": True})))
        # empty refs, no opt-out -> data clause fails
        self.assertFalse(env_capture.provenance_complete(
            prov({"dataset_refs": []})))
        # unhashed dataset -> UNVERIFIED
        self.assertFalse(env_capture.provenance_complete(prov(
            {"dataset_refs": [{"name": "d", "sha256": None}],
             "preprocessing_hash": "p"})))
        # ref without a split hash -> fails
        self.assertFalse(env_capture.provenance_complete(prov(
            {"dataset_refs": [{"name": "d", "sha256": "abc", "split": ["train"]}],
             "preprocessing_hash": "p"})))
        # missing preprocessing hash -> fails
        self.assertFalse(env_capture.provenance_complete(prov({"dataset_refs": [ref]})))

    def test_build_provenance_records_content_and_split_hash(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "artifacts" / "datasets" / "sha1"
            write(d / "CONTRACT.json", json.dumps({"content_sha256": "c1"}))
            write(d / "split.json", json.dumps({"split_sha256": "s9"}))
            args = argparse.Namespace(
                repo_root=td, entrypoint="e", config=None, seeds="{}", flags="{}",
                nondeterminism_note=None, dataset=[f"d={d}"],
                preprocessing_hash="p", no_data=False)
            prov = env_capture.build_provenance(args)
            ref = prov["data"]["dataset_refs"][0]
            self.assertEqual(ref["sha256"], "c1")
            self.assertEqual(ref["split_sha256"], "s9")
            self.assertEqual(ref["split"], ["train"])
            self.assertTrue(env_capture.data_complete(prov))

    def test_environment_hash_stable_and_sensitive(self):
        base = {"python_version": "3.13.0",
                "packages": {"torch": "2.4.0", "numpy": "1.26.4"},
                "gpu": {"cuda_version": "12.4", "driver_version": "550.54",
                        "gpus": [{"name": "NVIDIA A100"}]}}
        h = env_capture.environment_hash(base)
        self.assertEqual(len(h), 64)
        # identical environment -> identical digest (key order irrelevant)
        same = {"gpu": {"gpus": [{"name": "NVIDIA A100"}],
                        "driver_version": "550.54", "cuda_version": "12.4"},
                "packages": {"numpy": "1.26.4", "torch": "2.4.0"},
                "python_version": "3.13.0"}
        self.assertEqual(h, env_capture.environment_hash(same))
        # a bumped package, a changed python version, or a different GPU all move it
        for mutated in (
            {**base, "packages": {"torch": "2.5.0", "numpy": "1.26.4"}},
            {**base, "python_version": "3.12.0"},
            {**base, "gpu": {"cuda_version": "12.4", "driver_version": "550.54",
                             "gpus": [{"name": "NVIDIA H100"}]}},
        ):
            self.assertNotEqual(h, env_capture.environment_hash(mutated))
        # a sparse environment still yields a stable hash
        self.assertIsNotNone(env_capture.environment_hash({}))

    def test_build_provenance_records_environment_hash(self):
        with tempfile.TemporaryDirectory() as td:
            args = argparse.Namespace(
                repo_root=td, entrypoint="e", config=None, seeds="{}", flags="{}",
                nondeterminism_note=None, dataset=None, preprocessing_hash=None,
                no_data=True)
            prov = env_capture.build_provenance(args)
            self.assertEqual(prov["environment"]["environment_hash"],
                             env_capture.environment_hash(prov["environment"]))
            # the digest is additional detail: it does not change completeness
            with_hash = env_capture.provenance_complete(prov)
            prov["environment"].pop("environment_hash")
            self.assertEqual(with_hash, env_capture.provenance_complete(prov))


class TestDatasetFreeze(unittest.TestCase):
    def _freeze(self, root, source, **kw):
        args = argparse.Namespace(
            source=str(source), name=kw.get("name", "d1"),
            schema=kw.get("schema"), report=kw.get("report"),
            pii=kw.get("pii", False), repo_root=str(root))
        return dataset.freeze(args)

    def _contract(self, root):
        cdirs = list((Path(root) / "artifacts" / "datasets").iterdir())
        return cdirs[0], json.loads((cdirs[0] / "CONTRACT.json").read_text())

    def test_freeze_hash_stable_and_metadata_excluded(self):
        with tempfile.TemporaryDirectory() as td:
            src = write(Path(td) / "data.csv", "a,b\n1,2\n3,4\n")
            self.assertEqual(self._freeze(td, src), 0)
            _, c1 = self._contract(td)
            # re-freeze identical content -> same version, one dir
            self.assertEqual(self._freeze(td, src), 0)
            self.assertEqual(len(list((Path(td) / "artifacts" / "datasets").iterdir())), 1)
            _, c2 = self._contract(td)
            self.assertEqual(c1["content_sha256"], c2["content_sha256"])
            self.assertEqual(c2["files"][0]["path"], "data/data.csv")

    def test_content_hash_subject_and_tamper(self):
        h1 = dataset.content_hash([("data/a.csv", "aaa")])
        self.assertEqual(len(h1), 64)
        # deterministic, order-independent
        self.assertEqual(h1, dataset.content_hash([("data/a.csv", "aaa")]))
        # any content change -> new identity
        self.assertNotEqual(h1, dataset.content_hash([("data/a.csv", "bbb")]))

    def test_freeze_refuses_blocking_report(self):
        with tempfile.TemporaryDirectory() as td:
            src = write(Path(td) / "d.csv", "a\n1\n")
            rep = write(Path(td) / "report.json", json.dumps({"summary": {"block": 1}}))
            self.assertEqual(self._freeze(td, src, report=rep), 2)
            self.assertFalse((Path(td) / "artifacts").exists())

    def test_freeze_contract_shape(self):
        with tempfile.TemporaryDirectory() as td:
            src = write(Path(td) / "d.csv", "a\n1\n")
            rep = write(Path(td) / "report.json",
                        json.dumps({"summary": {"block": 0}, "rows": 1}))
            self.assertEqual(self._freeze(td, src, report=rep), 0)
            cdir, c = self._contract(td)
            self.assertEqual(c["schema"], "openharness.dataset/1")
            self.assertEqual(c["rows"], 1)
            self.assertEqual(c["files"][0]["path"], "data/d.csv")
            self.assertEqual(len(c["content_sha256"]), 64)
            self.assertTrue((cdir / "audits" / "report.json").is_file())

    def test_help(self):
        rc = subprocess.run([sys.executable, str(SKILLS / "dataset.py"),
                             "--help"], capture_output=True, text=True)
        self.assertEqual(rc.returncode, 0)


class TestDatasetSplit(unittest.TestCase):
    @staticmethod
    def _data(n=40):
        lines = ["text,label,subject,ts"]
        for i in range(n):
            lines.append(f"row{i},{'pos' if i % 2 == 0 else 'neg'},s{i % 10},{1000 + i}")
        return "\n".join(lines) + "\n"

    def _freeze(self, root, text, name="d1"):
        src = write(Path(root) / "src.csv", text)
        args = argparse.Namespace(source=str(src), name=name, schema=None,
                                  report=None, pii=False, repo_root=str(root))
        self.assertEqual(dataset.freeze(args), 0)
        return list((Path(root) / "artifacts" / "datasets").iterdir())[0].name

    def _split(self, root, sha, **kw):
        args = argparse.Namespace(
            dataset=sha, strategy=kw.get("strategy", "random"),
            label_col=kw.get("label_col"), group_col=kw.get("group_col"),
            time_col=kw.get("time_col"), seed=kw.get("seed", 1),
            ratios=kw.get("ratios", "0.8/0.1/0.1"), repo_root=str(root))
        return dataset.split(args)

    def _manifest(self, root, sha):
        return json.loads((Path(root) / "artifacts" / "datasets" / sha
                           / "split.json").read_text())

    def _rows_by_key(self, root, sha):
        rows, cols = dataset.load_frozen_rows(
            str(Path(root) / "artifacts" / "datasets" / sha))
        return {dataset.row_key(r, cols): r for r in rows}

    def test_random_deterministic_and_partitions(self):
        with tempfile.TemporaryDirectory() as td:
            sha = self._freeze(td, self._data())
            self.assertEqual(self._split(td, sha, strategy="random", seed=7), 0)
            m1 = self._manifest(td, sha)
            self.assertEqual(self._split(td, sha, strategy="random", seed=7), 0)
            m2 = self._manifest(td, sha)
            self.assertEqual(m1["split_sha256"], m2["split_sha256"])
            self.assertEqual(sum(m1["counts"].values()), 40)
            allkeys = [k for s in ("train", "val", "test") for k in m1["members"][s]]
            self.assertEqual(len(allkeys), len(set(allkeys)))

    def test_stratified_preserves_ratios(self):
        with tempfile.TemporaryDirectory() as td:
            sha = self._freeze(td, self._data())
            self.assertEqual(self._split(td, sha, strategy="stratified",
                                         label_col="label", seed=3), 0)
            m = self._manifest(td, sha)
            self.assertEqual(m["counts"], {"train": 32, "val": 4, "test": 4})

    def test_group_is_exclusive(self):
        with tempfile.TemporaryDirectory() as td:
            sha = self._freeze(td, self._data())
            self.assertEqual(self._split(td, sha, strategy="group",
                                         group_col="subject", seed=5), 0)
            m = self._manifest(td, sha)
            key2split = {k: s for s in ("train", "val", "test")
                         for k in m["members"][s]}
            rows = self._rows_by_key(td, sha)
            subj = {}
            for k, r in rows.items():
                subj.setdefault(r["subject"], set()).add(key2split[k])
            for s, splits in subj.items():
                self.assertEqual(len(splits), 1, f"subject {s} leaked: {splits}")

    def test_temporal_is_ordered(self):
        with tempfile.TemporaryDirectory() as td:
            sha = self._freeze(td, self._data())
            self.assertEqual(self._split(td, sha, strategy="temporal",
                                         time_col="ts", seed=1), 0)
            m = self._manifest(td, sha)
            rows = self._rows_by_key(td, sha)
            ts = lambda s: [int(rows[k]["ts"]) for k in m["members"][s]]
            self.assertLessEqual(max(ts("train")), min(ts("val")))
            self.assertLessEqual(max(ts("val")), min(ts("test")))

    def test_split_updates_contract(self):
        with tempfile.TemporaryDirectory() as td:
            sha = self._freeze(td, self._data())
            self.assertEqual(self._split(td, sha, strategy="random", seed=2), 0)
            c = json.loads((Path(td) / "artifacts" / "datasets" / sha
                            / "CONTRACT.json").read_text())
            self.assertEqual(c["splits"][0]["split_sha256"],
                             self._manifest(td, sha)["split_sha256"])

    def test_refuses_duplicate_rows(self):
        with tempfile.TemporaryDirectory() as td:
            dup = "text,label\nx,a\nx,a\n"
            sha = self._freeze(td, dup)
            self.assertNotEqual(self._split(td, sha, strategy="random", seed=1), 0)

    def test_refuses_missing_seed_and_columns(self):
        with tempfile.TemporaryDirectory() as td:
            sha = self._freeze(td, self._data())
            self.assertEqual(self._split(td, sha, strategy="random", seed=None), 2)
            self.assertEqual(self._split(td, sha, strategy="stratified", seed=1), 2)


class TestDataAudit(unittest.TestCase):
    """data_audit hardening: typed schema, near-dup, PII, integrity (P1.3)."""

    def _audit(self, *argv):
        return subprocess.run(
            [sys.executable, str(SKILLS / "data_audit.py"), *argv],
            capture_output=True, text=True)

    def test_typed_schema_type_range_null_block(self):
        with tempfile.TemporaryDirectory() as td:
            cases = [
                ("age\n30\nnotint\n",
                 {"columns": {"age": {"type": "int"}}}, "not type int"),
                ("age\n30\n200\n",
                 {"columns": {"age": {"type": "int", "max": 120}}}, "out of range"),
                ("age,name\n30,a\n,b\n",
                 {"columns": {"age": {"type": "int", "max_null_rate": 0.25},
                              "name": {"type": "str"}}}, "null rate"),
            ]
            for i, (text, schema, needle) in enumerate(cases):
                d = write(Path(td) / f"d{i}.csv", text)
                s = write(Path(td) / f"s{i}.json", json.dumps(schema))
                rc = self._audit("--data", str(d), "--schema", str(s))
                self.assertEqual(rc.returncode, 1, text)
                self.assertIn(needle, rc.stdout)

    def test_legacy_schema_string_still_accepted(self):
        with tempfile.TemporaryDirectory() as td:
            schema = write(Path(td) / "s.json",
                           json.dumps({"columns": {"age": "int"}}))
            d = write(Path(td) / "d.csv", "age\n30\n40\n")
            rc = self._audit("--data", str(d), "--schema", str(schema))
            self.assertEqual(rc.returncode, 0, rc.stdout)

    def test_near_dup_within_warns(self):
        with tempfile.TemporaryDirectory() as td:
            d = write(Path(td) / "d.csv",
                      "text\nthe quick brown fox jumps over the lazy dog\n"
                      "the quick brown fox jumps over the lazy dog!\n")
            rc = self._audit("--data", str(d))
            self.assertEqual(rc.returncode, 0)  # warning only
            self.assertIn("within the file", rc.stdout)

    def test_near_dup_across_boundary_blocks(self):
        with tempfile.TemporaryDirectory() as td:
            train = write(Path(td) / "train.csv",
                          "text\nthe quick brown fox jumps over the lazy dog\n")
            test = write(Path(td) / "test.csv",
                         "text\nthe quick brown fox jumps over the lazy dog!\n")
            rc = self._audit("--data", str(test), "--reference", str(train))
            self.assertEqual(rc.returncode, 1)
            self.assertIn("across the boundary", rc.stdout)

    def test_pii_warns_then_blocks_when_declared(self):
        with tempfile.TemporaryDirectory() as td:
            d = write(Path(td) / "d.csv", "contact\na@b.com\nc@d.org\n")
            rc = self._audit("--data", str(d))
            self.assertEqual(rc.returncode, 0)
            self.assertIn("PII detected", rc.stdout)
            rc = self._audit("--data", str(d), "--pii")
            self.assertEqual(rc.returncode, 1)
            self.assertIn("pii", rc.stdout)

    def _freeze(self, root, text):
        src = write(Path(root) / "src.csv", text)
        dataset.freeze(argparse.Namespace(source=str(src), name="d1", schema=None,
                                          report=None, pii=False, repo_root=str(root)))
        return list((Path(root) / "artifacts" / "datasets").iterdir())[0].name

    def test_frozen_integrity_tamper_blocks(self):
        with tempfile.TemporaryDirectory() as td:
            sha = self._freeze(td, "a,b\n1,2\n3,4\n")
            self.assertEqual(self._audit("--dataset", sha, "--repo-root", td).returncode, 0)
            write(Path(td) / "artifacts" / "datasets" / sha / "data" / "src.csv",
                  "a,b\n9,9\n8,8\n")
            rc = self._audit("--dataset", sha, "--repo-root", td)
            self.assertEqual(rc.returncode, 1)
            self.assertIn("integrity", rc.stdout)

    def test_split_guarantee_recheck_catches_hand_edit(self):
        # A split manifest edited to break group exclusivity is caught even
        # when its own hash is recomputed to stay self-consistent.
        with tempfile.TemporaryDirectory() as td:
            text = "text,label,subject\n"
            for i in range(20):
                text += f"row{i},{'pos' if i % 2 == 0 else 'neg'},s{i % 10}\n"
            sha = self._freeze(td, text)
            dataset.split(argparse.Namespace(
                dataset=sha, strategy="group", label_col=None, group_col="subject",
                time_col=None, seed=1, ratios="0.8/0.1/0.1", repo_root=str(td)))
            self.assertEqual(self._audit("--dataset", sha, "--repo-root", td).returncode, 0)
            sp = Path(td) / "artifacts" / "datasets" / sha / "split.json"
            m = json.loads(sp.read_text())
            m["members"]["test"].append(m["members"]["train"].pop())
            m["counts"] = {s: len(m["members"][s]) for s in ("train", "val", "test")}
            m["split_sha256"] = dataset.split_hash(m["members"])
            sp.write_text(json.dumps(m))
            rc = self._audit("--dataset", sha, "--repo-root", td)
            self.assertEqual(rc.returncode, 1)
            self.assertIn("group leakage", rc.stdout)


if __name__ == "__main__":
    unittest.main()
