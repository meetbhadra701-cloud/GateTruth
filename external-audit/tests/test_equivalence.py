from __future__ import annotations

import importlib
import shutil
import sys
from pathlib import Path

import pytest

AUDIT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = AUDIT_ROOT.parent
for import_root in (REPO_ROOT, AUDIT_ROOT):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))

audit_module = importlib.import_module("auditor.audit")

from auditor.audit import audit_design  # noqa: E402
from auditor.equivalence import (  # noqa: E402
    Equivalence,
    EquivalenceChecker,
    EquivalenceResult,
    constant_output,
    parse_abc_status,
)
from auditor.protocol import TbResult, Verdict  # noqa: E402
from harness.mutators import Mutant  # noqa: E402

needs_tools = pytest.mark.skipif(
    shutil.which("yosys") is None or shutil.which("yosys-abc") is None,
    reason="Yosys and yosys-abc are only guaranteed inside the pinned image",
)

FULL_ADDER = """
module fa(input a, b, c, output s, co);
  assign s = a ^ b ^ c;
  assign co = (a & b) | (c & (a ^ b));
endmodule
module verified_add2(input [1:0] x, y, input ci, output [2:0] z);
  wire k;
  fa f0(x[0], y[0], ci, z[0], k);
  fa f1(x[1], y[1], k, z[1], z[2]);
endmodule
"""

COUNTER = """
module verified_count(input clk, rst_n, en, output reg [1:0] q);
  always @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 2'd0;
    else if (en) q <= q + 1'b1;
endmodule
"""

ONLY_RESET = """
module held(input clk, rst, output reg q);
  always @(posedge clk) if (rst) q <= 1'b0;
endmodule
"""


OUT_OF_RANGE_SELECT = """
module pick(input clk, input [4:0] i, input [15:0] a, output reg q);
  always @(posedge clk) q <= a[i-1];
endmodule
"""

@pytest.mark.parametrize(
    ("log", "expected"),
    [
        ("Property proved.\nStatus = 1  Frames = 1   Cex is not defined.", "equivalent"),
        ("Status = 0  Frames = -1   CEX: Po = 0", "counterexample"),
        ("Property UNDECIDED.\nStatus = -1  Frames = 683", "unresolved"),
        ("Property proved.", "unresolved"),
        ("", "unresolved"),
    ],
)
def test_only_an_explicit_status_counts_as_proof(log, expected):
    assert parse_abc_status(log).value == expected


@pytest.mark.parametrize(
    ("aiger", "expected"),
    [
        (b"aig 2 2 0 1 0\n0\n", False),
        (b"aig 2 2 0 1 0\n1\n", True),
        (b"aig 3 2 1 1 0\n0\n6\n", None),
        (b"aig 3 2 1 1 0\n2\n0\nc\n", False),
        (b"aig 2 2 0 2 0\n0\n0\n", None),
        (b"", None),
    ],
)
def test_constant_output_reads_the_output_line_not_a_latch(aiger, expected):
    assert constant_output(aiger) is expected


def test_missing_tool_is_unresolved():
    checker = EquivalenceChecker(yosys="no-such-yosys-binary")
    result = checker.check(FULL_ADDER, FULL_ADDER)
    assert result.verdict is Equivalence.UNRESOLVED
    assert "no-such-yosys-binary" in result.detail


@needs_tools
def test_or_to_xor_in_a_full_adder_carry_is_equivalent():
    mutant = FULL_ADDER.replace("(a & b) | (c", "(a & b) ^ (c")
    assert mutant != FULL_ADDER
    result = EquivalenceChecker().check(FULL_ADDER, mutant)
    assert result.verdict is Equivalence.EQUIVALENT


@needs_tools
@pytest.mark.parametrize("golden", [FULL_ADDER, COUNTER, ONLY_RESET, OUT_OF_RANGE_SELECT])
def test_every_design_is_equivalent_to_itself(golden):
    result = EquivalenceChecker().check(golden, golden)
    assert result.verdict is Equivalence.EQUIVALENT


@needs_tools
@pytest.mark.parametrize(
    ("golden", "old", "new"),
    [
        (FULL_ADDER, "(a & b) | (c", "(a & b) & (c"),
        (COUNTER, "q + 1'b1", "q - 1'b1"),
        (COUNTER, "q <= 2'd0", "q <= q"),
        (OUT_OF_RANGE_SELECT, "a[i-1]", "a[i]"),
    ],
)
def test_observable_mutants_get_a_counterexample(golden, old, new):
    mutant = golden.replace(old, new)
    assert mutant != golden
    result = EquivalenceChecker().check(golden, mutant)
    assert result.verdict is Equivalence.COUNTEREXAMPLE


@needs_tools
def test_dropped_reset_is_caught_only_by_the_all_ones_start_state():
    """From an all-zero start this register never leaves its reset value."""
    mutant = ONLY_RESET.replace("q <= 1'b0", "q <= q")
    result = EquivalenceChecker().check(ONLY_RESET, mutant)
    assert result == EquivalenceResult(Equivalence.COUNTEREXAMPLE, "start state one")


@needs_tools
def test_unsynthesizable_source_is_unresolved():
    broken = COUNTER.replace("negedge rst_n", "negedge en")
    result = EquivalenceChecker().check(broken, broken)
    assert result.verdict is Equivalence.UNRESOLVED
    assert result.detail.startswith("elaboration:")


class StubRunner:
    suite = "rtllm"

    def run(self, design_id, rtl_source, work_dir, *, timeout_s):
        del design_id, work_dir, timeout_s
        return {
            "kill": TbResult(Verdict.FAIL, "tb"),
            "stillborn": TbResult(Verdict.FAIL, "compile"),
            "slow": TbResult(Verdict.TIMEOUT, None),
        }.get(rtl_source, TbResult(Verdict.PASS, None))


class StubChecker:
    def __init__(self, verdicts):
        self.verdicts = verdicts

    def check(self, golden, mutant):
        del golden
        return EquivalenceResult(self.verdicts.get(mutant, Equivalence.UNRESOLVED), "stub")


def _audit(monkeypatch, checker):
    sources = ["kill", "stillborn", "slow", "same", "gap", "unknown"]
    mutants = [Mutant(f"m{i}", "op", "d", source) for i, source in enumerate(sources)]
    monkeypatch.setattr(audit_module, "generate_mutants", lambda *_a, **_k: mutants)
    entry = {"_golden_source": "golden", "_tool_versions": {}, "_vendor_commit": "0"}
    return audit_design("foo", StubRunner(), 1, entry, equivalence_checker=checker)


VERDICTS = {
    "golden": Equivalence.EQUIVALENT,
    "kill": Equivalence.COUNTEREXAMPLE,
    "same": Equivalence.EQUIVALENT,
    "gap": Equivalence.COUNTEREXAMPLE,
}


def test_only_proven_equivalents_leave_the_denominator(monkeypatch):
    report = _audit(monkeypatch, StubChecker(VERDICTS))
    section = report["equivalence"]
    assert section["status"] == "ok"
    assert section["killed_control"] == {"checked": ["m0"], "false_proofs": []}
    assert (section["equivalent"], section["counterexample"], section["unresolved"]) == (1, 1, 1)
    assert (section["denominator"], section["kill_rate"]) == (3, 33.3333)
    assert (report["killed"], report["survived"], report["mutants_total"]) == (2, 3, 6)


@pytest.mark.parametrize(
    ("override", "status"),
    [
        ({"kill": Equivalence.EQUIVALENT}, "control-failed"),
        ({"golden": Equivalence.UNRESOLVED}, "unavailable"),
        ({"golden": Equivalence.COUNTEREXAMPLE}, "unavailable"),
    ],
)
def test_failed_control_excludes_nothing(monkeypatch, override, status):
    section = _audit(monkeypatch, StubChecker({**VERDICTS, **override}))["equivalence"]
    assert section["status"] == status
    assert section["equivalent"] == 0
    assert (section["denominator"], section["kill_rate"]) == (4, 25.0)


def test_check_is_opt_in_and_leaves_existing_fields_alone(monkeypatch):
    plain = _audit(monkeypatch, None)
    checked = _audit(monkeypatch, StubChecker(VERDICTS))
    del checked["equivalence"]
    for item in checked["per_mutant"]:
        item.pop("equivalence", None)
    assert plain == checked
    assert "equivalence" not in plain
