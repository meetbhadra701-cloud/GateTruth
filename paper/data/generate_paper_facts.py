"""Generate paper_facts.tex: numeric facts cited in main.tex prose, derived from raw evidence.

Several prose paragraphs in main.tex (the RTLLM operator-mix discussion, the mutant-count
tercile split, the at-100%/below-95% design counts) cite specific numbers that previously drifted
out of sync with the underlying data -- most of the discrepancies this generator exists to prevent
were found and fixed in this same pass. Rather than re-typing numbers by hand again, this script
computes them from the same source generate_audit_appendix.py already validates
(external-audit/results/rtllm/final-g2012/*.json) and emits \newcommand macros main.tex can cite
by name, so a future raw-data change breaks the paper compile instead of silently going stale.

Deliberately narrow: this covers only the specific derived quantities this pass needed to check
prose against. It is not a general-purpose fact database.

The \\Strict* macros and strict_per_design.tex come from a second set of reports,
external-audit/results/rtllm/reset-rule-g2012/*.json (run_audit.py --reset-policy), scored with
the same auditor/reset_rule.py code the run itself used. Generation is refused if those reports
do not carry the same mutant verdicts as the committed audit, or disagree with the reset policy.

The \\StrictEquivalent* macros come from a third set, equivalence-g2012/<design>/ (run_audit.py
--check-equivalence, one run per design), checked the same way and against the strict reports:
no mutant may be both proven equivalent and shown observable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
for _root in (REPO_ROOT, REPO_ROOT / "external-audit"):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))

from auditor.reset_rule import load_policy, reset_rule_summary  # noqa: E402

from paper.data.generate_audit_appendix import (  # noqa: E402
    AUDIT_DIR,
    AuditAppendixDataError as TableDataError,
    load_designs,
)

OUT_PATH = REPO_ROOT / "paper" / "data" / "build" / "paper_facts.tex"
TABLE_PATH = REPO_ROOT / "paper" / "data" / "build" / "strict_per_design.tex"
STRICT_DIR = REPO_ROOT / "external-audit" / "results" / "rtllm" / "reset-rule-g2012"
EQUIVALENCE_DIR = REPO_ROOT / "external-audit" / "results" / "rtllm" / "equivalence-g2012"
POLICY_PATH = REPO_ROOT / "external-audit" / "policies" / "rtllm-reset.json"


def _tercile_medians(audited: list[dict]) -> tuple[float, float, float]:
    """Split into 15/15/16 by mutant count, ties broken by task_id. Caller guarantees len==46."""
    by_count = sorted(audited, key=lambda r: (r["mutants_total"], r["task_id"]))
    t1, t2, t3 = by_count[:15], by_count[15:30], by_count[30:]
    return (
        statistics.median(r["kill_rate"] for r in t1),
        statistics.median(r["kill_rate"] for r in t2),
        statistics.median(r["kill_rate"] for r in t3),
    )


def collect(audit_dir: Path = AUDIT_DIR) -> dict:
    audited, unsupported = load_designs(audit_dir)

    total_mutants = sum(r["mutants_total"] for r in audited)
    total_killed = sum(r["killed"] for r in audited)
    total_survived = sum(r["survived"] for r in audited)
    total_indeterminate = sum(r["indeterminate"] for r in audited)
    if total_killed + total_survived + total_indeterminate != total_mutants:
        raise TableDataError("killed + survived + indeterminate != mutants_total")

    at_100 = sum(1 for r in audited if r["kill_rate"] == 100.0)
    below_95 = sum(1 for r in audited if r["kill_rate"] < 95.0)
    if at_100 + below_95 != len(audited):
        raise TableDataError("at_100 + below_95 must cover every audited design (none in [95,100))")

    op_total: dict[str, int] = {}
    op_survived: dict[str, int] = {}
    for r in audited:
        for m in r["per_mutant"]:
            op = m["operator"]
            op_total[op] = op_total.get(op, 0) + 1
            if m["verdict"] == "survived":
                op_survived[op] = op_survived.get(op, 0) + 1
    if sum(op_total.values()) != total_mutants:
        raise TableDataError("operator_counts do not sum to total_mutants")

    if len(audited) != 46:
        raise TableDataError(f"tercile split assumes 46 audited designs, found {len(audited)}")
    t1_med, t2_med, t3_med = _tercile_medians(audited)

    return {
        "audited": len(audited),
        "unsupported": len(unsupported),
        "total_mutants": total_mutants,
        "total_killed": total_killed,
        "total_survived": total_survived,
        "total_indeterminate": total_indeterminate,
        "at_100": at_100,
        "below_95": below_95,
        "below_95_pct": 100 * below_95 / len(audited),
        "op_total": op_total,
        "op_survived": op_survived,
        "tercile_medians": (t1_med, t2_med, t3_med),
    }


def _verdicts(report: dict) -> list[tuple]:
    return [(m["id"], m["verdict"], m["killed_by"]) for m in report["per_mutant"]]


def collect_strict(
    strict_dir: Path = STRICT_DIR,
    audit_dir: Path = AUDIT_DIR,
    policy_path: Path = POLICY_PATH,
) -> dict:
    policy = load_policy(policy_path)
    rule = (policy_path.parents[1] / policy["rule"]).read_bytes()
    if hashlib.sha256(rule).hexdigest() != policy["rule_sha256"]:
        raise TableDataError("the reset rule file does not match the hash in the policy")

    raw = {r["task_id"]: r for r in load_designs(audit_dir)[0]}
    reports = {}
    for path in sorted(strict_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if path.name != "summary.json" and data["status"] == "audited":
            reports[data["task_id"]] = data
    if not set(reports) == set(raw) == set(policy["designs"]):
        raise TableDataError("strict reports, committed audit and policy cover different designs")

    sections = {}
    for design, report in reports.items():
        section = report["reset_rule"]
        if _verdicts(report) != _verdicts(raw[design]):
            raise TableDataError(f"{design}: mutant verdicts differ from the committed audit")
        if section["class"] != policy["designs"][design]["reset"]:
            raise TableDataError(f"{design}: report class differs from the policy; re-run the audit")
        if section["golden_self_check"] != "ok" or section["undecided"]:
            raise TableDataError(f"{design}: self-check failed or survivors left undecided")
        sections[design] = section

    summary = reset_rule_summary(sections, policy)
    recorded = json.loads((strict_dir / "summary.json").read_text(encoding="utf-8"))
    recorded_rule = dict(recorded["reset_rule"])
    if recorded_rule.pop("policy_sha256") != hashlib.sha256(policy_path.read_bytes()).hexdigest():
        raise TableDataError("the reports were scored with a different policy file; re-run the audit")
    if recorded_rule != summary:
        raise TableDataError("summary.json disagrees with a recount of the per-design reports")

    def counted(section: dict) -> int:
        allowed = section["class"] == "ALLOWED"
        key = "with_midrun_reset" if allowed else "power_up_reset_only"
        return section["observable_survivors"][key]

    rates = {d: s["kill_rate"] for d, s in sections.items()}
    measured = [v for v in rates.values() if v is not None]
    weak = summary["headline"]["design_ids"]
    floor = policy["floor_percent"]
    raw_only = sorted(d for d, r in raw.items() if r["kill_rate"] < floor and d not in weak)
    classes = [s["class"] for s in sections.values()]
    # The prose says no design is classed startup-only.
    if sum(classes.count(c) for c in ("ALLOWED", "SILENT", "NO_RESET")) != len(sections):
        raise TableDataError("a design has a reset class the paper does not describe")
    # The prose says every design that is not weak reaches 100%.
    if sum(v == 100.0 for v in measured) + len(weak) != len(sections):
        raise TableDataError("a design is neither below the floor nor at 100%")

    return {
        "summary": summary,
        "designs": len(sections),
        "floor": floor,
        "pass_at_pct": 100 * policy["thresholds"]["pass_at_least"],
        "fail_below_pct": 100 * policy["thresholds"]["fail_below"],
        "class_counts": {c: classes.count(c) for c in ("ALLOWED", "SILENT", "NO_RESET")},
        "median": statistics.median(measured),
        "at_100": sum(v == 100.0 for v in measured),
        "one_fault_short": sum(counted(sections[d]) == 1 for d in weak),
        "below_90": sum(v < 90.0 for v in measured),
        "below_80": sum(v < 80.0 for v in measured),
        "zero_kill": sorted(d for d in weak if sections[d]["killed_by_simulation"] == 0),
        "sim_kills": sum(s["killed_by_simulation"] for s in sections.values()),
        "observable_survivors": sum(counted(s) for s in sections.values()),
        "left_no_survivor": [
            d for d in raw_only if not sections[d]["observable_survivors"]["with_midrun_reset"]
        ],
        "left_reset_rule": [
            d for d in raw_only if sections[d]["observable_survivors"]["with_midrun_reset"]
        ],
        "adder_16bit": (raw["adder_16bit"]["kill_rate"], rates["adder_16bit"]),
        "stillborn": sum(m["killed_by"] == "compile" for r in reports.values() for m in r["per_mutant"]),
        "timeouts": sum(m["verdict"] == "indeterminate" for r in reports.values() for m in r["per_mutant"]),
        "rows": [
            (d, s["class"], s["killed_by_simulation"], counted(s), s["kill_rate"], raw[d]["kill_rate"])
            for d, s in sections.items()
        ],
    }


_EQUIVALENCE_VERDICTS = ("equivalent", "counterexample", "unresolved")


def collect_equivalence(
    equivalence_dir: Path = EQUIVALENCE_DIR,
    audit_dir: Path = AUDIT_DIR,
    strict_dir: Path = STRICT_DIR,
) -> dict:
    raw = {r["task_id"]: r for r in load_designs(audit_dir)[0]}
    vendor_content = json.loads((strict_dir / "summary.json").read_text(encoding="utf-8"))[
        "vendor_content_sha256"
    ]
    totals = dict.fromkeys(_EQUIVALENCE_VERDICTS, 0)
    designs: dict[str, dict] = {}
    timeouts = set()
    for folder in sorted(p for p in equivalence_dir.iterdir() if p.is_dir()):
        design = folder.name
        report = json.loads((folder / f"{design}.json").read_text(encoding="utf-8"))
        if report["status"] != "audited":
            continue
        if design not in raw or _verdicts(report) != _verdicts(raw[design]):
            raise TableDataError(f"{design}: mutant verdicts differ from the committed audit")
        section = report["equivalence"]
        summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
        for field in ("vendor_commit", "seed"):
            if not report[field] == summary[field] == raw[design][field]:
                raise TableDataError(f"{design}: {field} differs from the committed audit")
        if summary["vendor_content_sha256"] != vendor_content:
            raise TableDataError(f"{design}: benchmark contents differ from the strict run")

        survivors = [m for m in report["per_mutant"] if m["verdict"] == "survived"]
        verdicts = [m["equivalence"]["verdict"] for m in survivors]
        counts = {v: verdicts.count(v) for v in _EQUIVALENCE_VERDICTS}
        kills = sum(m["killed_by"] == "tb" for m in report["per_mutant"])
        denominator = kills + len(survivors) - counts["equivalent"]
        if (
            sum(counts.values()) != len(survivors)
            or any(section[v] != counts[v] for v in _EQUIVALENCE_VERDICTS)
            or section["killed_by_simulation"] != kills
            or section["denominator"] != denominator
            or section["kill_rate"] != (round(100.0 * kills / denominator, 4) if denominator else None)
        ):
            raise TableDataError(f"{design}: equivalence counts disagree with the per-mutant verdicts")

        # Controls: the reference equals itself, and no testbench-killed mutant is "proved" equal.
        status = section["status"]
        if status == "ok":
            if (
                section["golden_self_check"] != "equivalent"
                or section["killed_control"]["false_proofs"]
            ):
                raise TableDataError(f"{design}: equivalence controls did not pass")
        elif status != "unavailable" or counts["equivalent"]:
            raise TableDataError(f"{design}: unusable equivalence status {status!r}")

        recorded = summary["equivalence"]
        if (
            recorded["status_counts"] != {status: 1}
            or any(recorded[v] != counts[v] for v in _EQUIVALENCE_VERDICTS)
            or recorded["kill_rates"] != {design: section["kill_rate"]}
        ):
            raise TableDataError(f"{design}: summary.json disagrees with the per-design report")

        strict = json.loads((strict_dir / f"{design}.json").read_text(encoding="utf-8"))
        observable = {
            m["id"] for m in strict["per_mutant"] if any(m.get("observable", {}).values())
        }
        proven = {m["id"] for m in survivors if m["equivalence"]["verdict"] == "equivalent"}
        if proven & observable:
            raise TableDataError(f"{design}: mutant both proven equivalent and shown observable")

        timeouts.add(recorded["proof_timeout_s"])
        for verdict in _EQUIVALENCE_VERDICTS:
            totals[verdict] += counts[verdict]
        designs[design] = {"status": status, "survivors": len(survivors), **counts}

    if set(designs) != set(raw):
        raise TableDataError("equivalence reports and committed audit cover different designs")
    if len(timeouts) != 1:
        raise TableDataError("equivalence runs used different proof timeouts")
    unavailable = sorted(d for d, e in designs.items() if e["status"] != "ok")
    return {
        **totals,
        "checked_designs": len(designs) - len(unavailable),
        "unavailable": unavailable,
        "proof_timeout_s": timeouts.pop(),
        "designs": designs,
    }


def render_equivalence_macros(equivalence: dict, macro) -> None:
    macro("StrictEquivalent", equivalence["equivalent"])
    macro("StrictEquivalentCounterexample", equivalence["counterexample"])
    macro("StrictEquivalentUnresolved", equivalence["unresolved"])
    macro("StrictEquivalentDesigns", equivalence["checked_designs"])
    macro("StrictEquivalentUnavailable", len(equivalence["unavailable"]))
    macro("StrictEquivalentTimeoutSeconds", equivalence["proof_timeout_s"])


_STRICT_SCENARIOS = (
    ("StrictWeak", "headline"),
    ("StrictWeakNoLateFix", "headline_without_after_headline_fix"),
    ("StrictWeakNoHandPorts", "headline_without_hand_given_interfaces"),
    ("StrictSilent", "silent_also_allowed"),
    ("StrictSilentNoLateFix", "silent_also_allowed_without_after_headline_fix"),
    ("StrictNoMidrun", "no_midrun_reset"),
)


def render_strict_macros(strict: dict, macro) -> None:
    total = strict["designs"]
    for name, key in _STRICT_SCENARIOS:
        entry = strict["summary"][key]
        macro(name, entry["below_floor"])
        macro(f"{name}Pct", f"{entry['percent']:.1f}")
        macro(f"{name}Verdict", entry["verdict"])
    macro("StrictDesigns", total)
    macro("StrictFloorPct", f"{strict['floor']:.0f}")
    macro("StrictPassPct", f"{strict['pass_at_pct']:.0f}")
    macro("StrictFailPct", f"{strict['fail_below_pct']:.0f}")
    macro("StrictPassNeeds", math.ceil(strict["pass_at_pct"] * total / 100 - 1e-9))
    macro("StrictClassAllowed", strict["class_counts"]["ALLOWED"])
    macro("StrictClassSilent", strict["class_counts"]["SILENT"])
    macro("StrictClassNoReset", strict["class_counts"]["NO_RESET"])
    macro("StrictMedian", f"{strict['median']:.1f}")
    macro("StrictAtHundred", strict["at_100"])
    macro("StrictOneFaultShort", strict["one_fault_short"])
    for name, count in (("Ninety", strict["below_90"]), ("Eighty", strict["below_80"])):
        macro(f"StrictBelow{name}", count)
        macro(f"StrictBelow{name}Pct", f"{100 * count / total:.1f}")
    macro("StrictZeroKill", len(strict["zero_kill"]))
    macro("StrictSimKills", strict["sim_kills"])
    macro("StrictStillborn", strict["stillborn"])
    macro("StrictTimeouts", strict["timeouts"])
    macro("StrictObservableSurvivors", strict["observable_survivors"])
    macro("StrictLeftNoSurvivor", len(strict["left_no_survivor"]))
    macro("StrictLeftResetRule", len(strict["left_reset_rule"]))
    raw_rate, strict_rate = strict["adder_16bit"]
    macro("StrictAdderSixteenRawPct", f"{raw_rate:.0f}")
    macro("StrictAdderSixteenPct", f"{strict_rate:.0f}")


def render_strict_table(strict: dict) -> str:
    labels = {"ALLOWED": "allowed", "SILENT": "silent", "NO_RESET": "no reset"}
    lines = [
        "% generated by paper/data/generate_paper_facts.py -- do not hand-edit",
        r"\begin{tabular}{llrrrr}",
        r"\toprule",
        r"Design & Reset class & Sim. kills & Survivors counted & Strict (\%) & Raw (\%) \\",
        r"\midrule",
    ]
    for design, cls, kills, gaps, rate, raw_rate in sorted(
        strict["rows"], key=lambda r: (101.0 if r[4] is None else r[4], r[0])
    ):
        name = design.replace("_", r"\_")
        shown = "--" if rate is None else f"{rate:.1f}"
        lines.append(
            rf"\texttt{{{name}}} & {labels.get(cls, cls)} & {kills} & {gaps} & {shown} & {raw_rate:.1f} \\"
        )
    lines += [r"\bottomrule", r"\end{tabular}"]
    return "\n".join(lines) + "\n"


def render(facts: dict, strict: dict | None = None, equivalence: dict | None = None) -> str:
    lines = ["% generated by paper/data/generate_paper_facts.py -- do not hand-edit"]

    def macro(name: str, value: object) -> None:
        lines.append(f"\\newcommand{{\\{name}}}{{{value}}}")

    macro("FactsAudited", facts["audited"])
    macro("FactsUnsupported", facts["unsupported"])
    macro("FactsTotalMutants", facts["total_mutants"])
    macro("FactsTotalKilled", facts["total_killed"])
    macro("FactsTotalSurvived", facts["total_survived"])
    macro("FactsTotalIndeterminate", facts["total_indeterminate"])
    macro("FactsAtHundred", facts["at_100"])
    macro("FactsBelowNinetyFive", facts["below_95"])
    macro("FactsBelowNinetyFivePct", f"{facts['below_95_pct']:.0f}")
    for op, count in sorted(facts["op_total"].items()):
        safe = "".join(w.capitalize() for w in op.split("_"))
        macro(f"FactsOp{safe}", count)
        survived = facts["op_survived"].get(op, 0)
        pct = 100 * survived / count if count else 0.0
        macro(f"FactsOp{safe}SurvivedPct", f"{pct:.0f}")
    t1, t2, t3 = facts["tercile_medians"]
    macro("FactsTercileOneMedian", f"{t1:.1f}")
    macro("FactsTercileTwoMedian", f"{t2:.1f}")
    macro("FactsTercileThreeMedian", f"{t3:.1f}")
    if strict is not None:
        render_strict_macros(strict, macro)
    if equivalence is not None:
        render_equivalence_macros(equivalence, macro)
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit-dir", type=Path, default=AUDIT_DIR)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    parser.add_argument("--strict-dir", type=Path, default=STRICT_DIR)
    parser.add_argument("--table-out", type=Path, default=TABLE_PATH)
    parser.add_argument("--equivalence-dir", type=Path, default=EQUIVALENCE_DIR)
    args = parser.parse_args(argv)

    try:
        facts = collect(args.audit_dir)
        strict = collect_strict(args.strict_dir, args.audit_dir)
        equivalence = collect_equivalence(args.equivalence_dir, args.audit_dir, args.strict_dir)
    except TableDataError as exc:
        parser.exit(2, f"paper_facts generation refused: {exc}\n")

    rendered = render(facts, strict, equivalence)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(rendered, encoding="utf-8", newline="\n")
    args.table_out.write_text(render_strict_table(strict), encoding="utf-8", newline="\n")
    print(f"wrote {args.out}")
    print(f"wrote {args.table_out}")
    for _, key in _STRICT_SCENARIOS:
        entry = strict["summary"][key]
        print(f"  {key}: {entry['below_floor']}/{entry['designs']} {entry['verdict']}")
    print(f"  audited={facts['audited']} unsupported={facts['unsupported']}")
    print(f"  at_100={facts['at_100']} below_95={facts['below_95']} ({facts['below_95_pct']:.0f}%)")
    print(f"  terciles: {facts['tercile_medians']}")
    print(
        f"  equivalent={equivalence['equivalent']} over {equivalence['checked_designs']} designs;"
        f" unavailable={equivalence['unavailable']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
