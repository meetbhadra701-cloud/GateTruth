from __future__ import annotations

import hashlib
import importlib
import json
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
from auditor.observability import (  # noqa: E402
    Interface,
    ObservabilityChecker,
    comparison_testbench,
    prefix_modules,
)
from auditor.protocol import TbResult, Verdict  # noqa: E402
from auditor.reset_rule import load_policy, reset_rule_summary  # noqa: E402
from auditor.rtllm import IVERILOG, VVP  # noqa: E402
from harness.mutators import Mutant  # noqa: E402

POLICY_PATH = AUDIT_ROOT / "policies" / "rtllm-reset.json"
CATALOG_PATH = AUDIT_ROOT / "results" / "rtllm" / "sweep-g2012.json"

needs_tools = pytest.mark.skipif(
    not Path(IVERILOG).exists() or shutil.which("yosys") is None,
    reason="the pinned Icarus and Yosys only exist inside the image",
)

COUNTER = """
module verified_count(input clk, rst_n, en, output reg [1:0] q);
  always @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 2'd0;
    else if (en) q <= q + 1'b1;
endmodule
"""

# Loads its data every cycle, so a dropped reset shows only if reset is asserted mid-run.
PIPE = """
module verified_pipe(input clk, rst_n, input [3:0] d, output reg [3:0] q);
  always @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 4'd0;
    else q <= d;
endmodule
"""


def _checker() -> ObservabilityChecker:
    return ObservabilityChecker(iverilog=IVERILOG, vvp=VVP)


def test_policy_matches_the_frozen_rule_and_covers_the_audited_designs():
    policy = load_policy(POLICY_PATH)
    rule = (AUDIT_ROOT / policy["rule"]).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(rule).hexdigest() == policy["rule_sha256"]
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    runnable = {e["design_id"] for e in catalog["designs"] if e["runnable"]}
    assert set(policy["designs"]) == runnable
    assert policy["vendor_commit"] == catalog["vendor_commit"]
    classes = [d["reset"] for d in policy["designs"].values()]
    assert {c: classes.count(c) for c in set(classes)} == {
        "ALLOWED": 22,
        "SILENT": 8,
        "NO_RESET": 16,
    }


def test_policy_without_deciding_text_is_rejected(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"designs": {"x": {"reset": "ALLOWED"}}}), encoding="utf-8")
    with pytest.raises(ValueError, match="no deciding text"):
        load_policy(path)


def test_clocks_and_resets_are_recognized_by_name():
    interface = Interface(
        "t", (("clk_a", 1), ("clk_div", 1), ("arstn", 1), ("Rst", 1), ("d", 4)), (("q", 1),)
    )
    assert interface.clocks == ["clk_a"]
    assert interface.resets == ["arstn", "Rst"]
    bench = comparison_testbench(interface, midrun_reset=True)
    assert "arstn = 0;" in bench and "Rst = 1;" in bench


def test_reset_mode_changes_nothing_but_the_reset_condition():
    interface = Interface("t", (("clk", 1), ("rst", 1), ("d", 4)), (("q", 1),))
    allowed = comparison_testbench(interface, midrun_reset=True).splitlines()
    startup = comparison_testbench(interface, midrun_reset=False).splitlines()
    changed = [pair for pair in zip(allowed, startup, strict=True) if pair[0] != pair[1]]
    assert len(changed) == 1
    assert "% 200) == 0)" in changed[0][0] and "% 200) == 999)" in changed[0][1]


def test_prefix_leaves_ports_and_literals_alone():
    source = "module add(input a); sub s(.add(a)); endmodule module sub; endmodule"
    renamed = prefix_modules(source, ["add", "sub"], "R__")
    assert renamed.count("R__add") == 1 and renamed.count("R__sub") == 2
    assert ".add(a)" in renamed


@needs_tools
@pytest.mark.parametrize("golden", [COUNTER, PIPE])
def test_golden_is_not_observable_against_itself(golden):
    checker = _checker()
    interface = checker.interface(golden)
    assert interface is not None
    assert checker.observable(golden, golden, interface, midrun_reset=True) is False


@needs_tools
def test_interface_uses_the_top_module():
    helper = "module inner(input a, output b); assign b = a; endmodule\n"
    top = "module outer(input [2:0] x, output y); inner i(x[0], y); endmodule\n"
    assert _checker().interface(helper + top) == Interface("outer", (("x", 3),), (("y", 1),))


@needs_tools
@pytest.mark.parametrize(
    ("golden", "old", "new", "midrun", "power_up"),
    [
        (COUNTER, "q + 1'b1", "q - 1'b1", True, True),
        (PIPE, "q <= 4'd0", "q <= q", True, False),
        (COUNTER, "q <= 2'd0", "q <= 2'b00", False, False),
    ],
)
def test_dropped_reset_is_observable_only_with_midrun_reset(golden, old, new, midrun, power_up):
    checker = _checker()
    interface = checker.interface(golden)
    mutant = golden.replace(old, new)
    assert mutant != golden
    assert checker.observable(golden, mutant, interface, midrun_reset=True) is midrun
    assert checker.observable(golden, mutant, interface, midrun_reset=False) is power_up


@needs_tools
def test_uncompilable_mutant_is_undecided():
    checker = _checker()
    interface = checker.interface(COUNTER)
    assert checker.observable(COUNTER, "module (", interface, midrun_reset=True) is None


class StubRunner:
    suite = "rtllm"

    def run(self, design_id, rtl_source, work_dir, *, timeout_s):
        del design_id, work_dir, timeout_s
        return {
            "kill": TbResult(Verdict.FAIL, "tb"),
            "stillborn": TbResult(Verdict.FAIL, "compile"),
        }.get(rtl_source, TbResult(Verdict.PASS, None))


class StubChecker:
    """Mutant sources name the stimulus that separates them from the golden design."""

    def interface(self, golden):
        del golden
        return Interface("t", (("clk", 1), ("rst", 1)), (("q", 1),))

    def observable(self, golden, mutant, interface, *, midrun_reset):
        del golden, interface
        return mutant == "always" or (mutant == "midrun" and midrun_reset)


def _policy(reset_class: str) -> dict:
    return {
        "floor_percent": 95.0,
        "thresholds": {"pass_at_least": 0.6, "fail_below": 0.5},
        "designs": {"foo": {"reset": reset_class, "spec_text": "words"}},
        "interfaces": {},
    }


def _audit(monkeypatch, policy):
    sources = ["kill", "stillborn", "always", "midrun", "never"]
    mutants = [Mutant(f"m{i}", "op", "d", source) for i, source in enumerate(sources)]
    monkeypatch.setattr(audit_module, "generate_mutants", lambda *_a, **_k: mutants)
    entry = {"_golden_source": "golden", "_tool_versions": {}, "_vendor_commit": "0"}
    checker = None if policy is None else StubChecker()
    return audit_design(
        "foo", StubRunner(), 1, entry, observability_checker=checker, reset_policy=policy
    )


@pytest.mark.parametrize(
    ("reset_class", "rate"), [("ALLOWED", 33.3333), ("SILENT", 50.0), ("STARTUP_ONLY", 50.0)]
)
def test_class_decides_whether_midrun_only_gaps_count(monkeypatch, reset_class, rate):
    section = _audit(monkeypatch, _policy(reset_class))["reset_rule"]
    assert section["observable_survivors"] == {"with_midrun_reset": 2, "power_up_reset_only": 1}
    assert section["killed_by_simulation"] == 1
    assert section["kill_rate"] == rate


def test_class_that_contradicts_the_ports_is_an_error(monkeypatch):
    with pytest.raises(ValueError, match="contradicts reset inputs"):
        _audit(monkeypatch, _policy("NO_RESET"))


def test_rule_is_opt_in_and_leaves_existing_fields_alone(monkeypatch):
    plain = _audit(monkeypatch, None)
    checked = _audit(monkeypatch, _policy("ALLOWED"))
    del checked["reset_rule"]
    for item in checked["per_mutant"]:
        item.pop("observable", None)
    assert plain == checked


def _section(reset_class, killed, midrun, power_up, origin="yosys"):
    return {
        "class": reset_class,
        "interface_origin": origin,
        "killed_by_simulation": killed,
        "observable_survivors": {
            "with_midrun_reset": midrun,
            "power_up_reset_only": power_up,
        },
        "golden_self_check": "ok",
        "undecided": 0,
    }


def test_summary_counts_each_variant_and_gives_no_verdict_on_a_partial_run():
    sections = {
        "allowed": _section("ALLOWED", 1, 1, 0),
        "silent": _section("SILENT", 1, 1, 0),
        "late": _section("ALLOWED", 1, 1, 0, origin="after-headline"),
        "empty": _section("NO_RESET", 0, 0, 0),
        "weak": _section("NO_RESET", 1, 1, 1),
    }
    policy = {
        "floor_percent": 95.0,
        "thresholds": {"pass_at_least": 0.6, "fail_below": 0.5},
        "designs": dict.fromkeys(sections, {}),
    }
    summary = reset_rule_summary(sections, policy)
    result = {k: (v["below_floor"], v["verdict"]) for k, v in summary.items() if type(v) is dict}
    assert result == {
        "headline": (3, "PASS"),
        "headline_without_after_headline_fix": (2, "FAIL"),
        "headline_without_hand_given_interfaces": (2, "FAIL"),
        "silent_also_allowed": (4, "PASS"),
        "silent_also_allowed_without_after_headline_fix": (3, "PASS"),
        "no_midrun_reset": (1, "FAIL"),
    }
    del sections["weak"]
    assert reset_rule_summary(sections, policy)["headline"]["verdict"] is None
