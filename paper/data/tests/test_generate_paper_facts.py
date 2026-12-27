"""Regression tests for the paper_facts generator.

Locks in the specific numbers this pass hand-verified against the real committed g2012 audit
data (external-audit/results/rtllm/final-g2012/*.json) after finding and fixing five places where
main.tex's prose had drifted from them (44 vs 46 audited, 73% vs 72% below-floor, an operator-count
table that summed to 769 instead of 775, and others). If the raw evidence changes, these exact
values should change too -- that is the point of generating them instead of hand-typing them again.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from paper.data.generate_paper_facts import (
    POLICY_PATH,
    TableDataError,
    EQUIVALENCE_DIR,
    collect,
    collect_equivalence,
    collect_strict,
)


def test_facts_match_the_verified_g2012_totals() -> None:
    facts = collect()

    assert facts["audited"] == 46
    assert facts["unsupported"] == 4
    assert facts["total_mutants"] == 775
    assert facts["total_killed"] == 440
    assert facts["total_survived"] == 320
    assert facts["total_indeterminate"] == 15
    assert facts["at_100"] == 13
    assert facts["below_95"] == 33
    assert round(facts["below_95_pct"]) == 72


def test_operator_counts_match_the_verified_totals() -> None:
    facts = collect()
    op = facts["op_total"]

    assert op["assignment_hold"] == 367
    assert op["blocking_output_inversion"] == 154
    assert op["comparator_boundary_flip"] == 92
    assert op["output_inversion"] == 60
    assert op["bitwise_inversion"] == 49
    assert op["logic_inversion"] == 29
    assert op["shift_inversion"] == 14
    assert op["operator_inversion"] == 6
    assert op["reset_polarity_flip"] == 4
    assert sum(op.values()) == 775


def test_tercile_medians_match_the_verified_split() -> None:
    facts = collect()
    t1, t2, t3 = facts["tercile_medians"]

    assert t1 == 100.0
    assert t2 == 75.0
    assert round(t3, 1) == 61.4


def test_strict_rate_facts_match_the_recorded_reset_rule_run() -> None:
    strict = collect_strict()
    summary = strict["summary"]

    assert (summary["headline"]["below_floor"], summary["headline"]["verdict"]) == (26, "REVISE")
    assert summary["headline_without_after_headline_fix"]["below_floor"] == 25
    assert summary["headline_without_hand_given_interfaces"]["below_floor"] == 24
    assert summary["silent_also_allowed"]["below_floor"] == 29
    assert summary["silent_also_allowed_without_after_headline_fix"]["below_floor"] == 28
    assert summary["no_midrun_reset"]["below_floor"] == 22
    assert strict["class_counts"] == {"ALLOWED": 22, "SILENT": 8, "NO_RESET": 16}
    assert (strict["sim_kills"], strict["observable_survivors"]) == (427, 162)
    assert (strict["at_100"], strict["one_fault_short"]) == (20, 10)
    assert (strict["below_90"], strict["below_80"]) == (23, 19)
    assert round(strict["median"], 1) == 91.1


def test_designs_named_in_the_paper_prose_match_the_reports() -> None:
    strict = collect_strict()

    assert strict["zero_kill"] == [
        "adder_8bit",
        "edge_detect",
        "fixed_point_adder",
        "fixed_point_substractor",
        "square_wave",
    ]
    assert strict["left_no_survivor"] == [
        "adder_16bit",
        "calendar",
        "freq_divbyodd",
        "multi_booth_8bit",
    ]
    assert strict["left_reset_rule"] == [
        "adder_pipe_64bit",
        "freq_divbyfrac",
        "parallel2serial",
    ]


def test_strict_facts_refuse_a_policy_changed_without_a_rerun(tmp_path: Path) -> None:
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    policy["designs"]["accu"]["reset"] = "ALLOWED"
    (tmp_path / "policies").mkdir()
    (tmp_path / "preregistration").mkdir()
    changed = tmp_path / "policies" / POLICY_PATH.name
    changed.write_text(json.dumps(policy), encoding="utf-8")
    rule = POLICY_PATH.parents[1] / policy["rule"]
    (tmp_path / policy["rule"]).write_bytes(rule.read_bytes())

    with pytest.raises(TableDataError, match="accu"):
        collect_strict(policy_path=changed)


def test_equivalence_facts_match_the_recorded_run() -> None:
    equivalence = collect_equivalence()

    assert equivalence["equivalent"] == 90
    assert equivalence["counterexample"] == 142
    assert equivalence["unresolved"] == 88
    assert equivalence["checked_designs"] == 44
    assert equivalence["unavailable"] == ["float_multi", "synchronizer"]
    # The paper's prose names these designs.
    for design in ("adder_16bit", "freq_divbyodd"):
        entry = equivalence["designs"][design]
        assert entry["equivalent"] == entry["survivors"] > 0
    calendar = equivalence["designs"]["calendar"]
    assert (calendar["survivors"], calendar["unresolved"]) == (1, 1)


def test_equivalence_facts_refuse_an_edited_count(tmp_path: Path) -> None:
    copy = tmp_path / "equivalence"
    shutil.copytree(EQUIVALENCE_DIR, copy)
    path = copy / "adder_16bit" / "adder_16bit.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    report["equivalence"]["equivalent"] += 1
    path.write_text(json.dumps(report), encoding="utf-8")

    with pytest.raises(TableDataError, match="adder_16bit"):
        collect_equivalence(equivalence_dir=copy)
