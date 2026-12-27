"""Sequential, benchmark-neutral mutation-audit policy."""

from __future__ import annotations

import hashlib
import random
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from harness.mutators import generate_mutants

from .equivalence import Equivalence, EquivalenceChecker
from .observability import ObservabilityChecker
from .protocol import TbResult, TestbenchRunner, Verdict
from .reset_rule import reset_rule_section

SCHEMA_VERSION = "1.0"
KILLED_CONTROL_SIZE = 3


def _source_hash(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _base_report(
    design_id: str,
    runner: TestbenchRunner,
    seed: int,
    catalog_entry: dict[str, Any],
    golden_source: str,
    generation_flag: str | None,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "suite": runner.suite,
        "task_id": design_id,
        "seed": seed,
        "vendor_commit": catalog_entry["_vendor_commit"],
        "source_sha256": catalog_entry.get("reference_sha256")
        or _source_hash(golden_source),
        "testbench_sha256": catalog_entry.get("testbench_sha256"),
        "tool_versions": catalog_entry["_tool_versions"],
        # GTFS-040: the *actual* flag this run passed to the runner, independently
        # recorded here rather than inherited from a catalog entry's free-text notes --
        # notes describe whatever condition was true when the catalog was built, not
        # necessarily what a later run of this function actually used. None (the
        # default for runners with no such concept) is a real, honest value, not an
        # omission -- see paper/data/generate_audit_appendix.py for how it's verified.
        "generation_flag": generation_flag,
    }


def _unsupported_report(
    base: dict[str, Any],
    baseline: TbResult,
    catalog_entry: dict[str, Any],
) -> dict[str, Any]:
    return {
        **base,
        "status": "unsupported",
        "notes": catalog_entry.get("notes") or "unmodified golden did not pass",
        "baseline": {
            "verdict": baseline.verdict.value,
            "killed_by": baseline.killed_by,
        },
        "mutants_total": 0,
        "operator_counts": {},
        "killed": 0,
        "survived": 0,
        "indeterminate": 0,
        "kill_rate": 0.0,
        "per_mutant": [],
    }


def _mutant_verdict(
    result: TbResult,
    retry: TbResult | None,
) -> tuple[str, str | None]:
    effective = retry or result
    if effective.verdict == Verdict.PASS:
        return "survived", None
    if effective.verdict == Verdict.FAIL:
        return "killed", effective.killed_by or "tb"
    if effective.verdict == Verdict.TIMEOUT:
        return "indeterminate", "tb-timeout"
    return "indeterminate", None


def _equivalence_section(
    checker: EquivalenceChecker,
    golden_source: str,
    sources: dict[str, str],
    per_mutant: list[dict[str, Any]],
) -> dict[str, Any]:
    """Classify survivors and recompute the kill rate without proven-equivalent mutants.

    Two controls guard the exclusions. The golden design must be provably equivalent to
    itself, and mutants this testbench killed by simulation must not be: such a mutant is
    observable, so a proof of equivalence would mean the check is vacuous. If either control
    fails, nothing is excluded.
    """
    by_simulation = [item for item in per_mutant if item["killed_by"] == "tb"]
    survivors = [item for item in per_mutant if item["verdict"] == "survived"]
    self_check = checker.check(golden_source, golden_source)
    control = sorted(item["id"] for item in by_simulation)[:KILLED_CONTROL_SIZE]
    false_proofs: list[str] = []
    if self_check.verdict is Equivalence.EQUIVALENT:
        false_proofs = [
            mutant_id
            for mutant_id in control
            if checker.check(golden_source, sources[mutant_id]).verdict is Equivalence.EQUIVALENT
        ]
        status = "control-failed" if false_proofs else "ok"
    else:
        control = []
        status = "unavailable"

    counts: Counter[str] = Counter()
    for item in survivors:
        if status == "ok":
            result = checker.check(golden_source, sources[item["id"]])
            verdict, detail = result.verdict, result.detail
        else:
            verdict, detail = Equivalence.UNRESOLVED, f"check {status}"
        counts[verdict.value] += 1
        item["equivalence"] = {"verdict": verdict.value, "detail": detail}

    denominator = len(by_simulation) + len(survivors) - counts["equivalent"]
    return {
        "status": status,
        "golden_self_check": self_check.verdict.value,
        "golden_self_check_detail": self_check.detail,
        "killed_control": {"checked": control, "false_proofs": false_proofs},
        "equivalent": counts["equivalent"],
        "counterexample": counts["counterexample"],
        "unresolved": counts["unresolved"],
        # Simulation kills over simulation kills plus survivors not proven equivalent.
        # Mutants that failed to compile and indeterminate mutants are in neither.
        "killed_by_simulation": len(by_simulation),
        "denominator": denominator,
        "kill_rate": round(100.0 * len(by_simulation) / denominator, 4) if denominator else None,
    }


def audit_design(
    design_id: str,
    runner: TestbenchRunner,
    seed: int,
    catalog_entry: dict[str, Any],
    *,
    timeout_s: float = 20.0,
    retry_timeout_s: float = 60.0,
    generation_flag: str | None = None,
    equivalence_checker: EquivalenceChecker | None = None,
    observability_checker: ObservabilityChecker | None = None,
    reset_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Audit one design, baseline first, with deterministic sequential execution.

    ``equivalence_checker`` and ``observability_checker`` with ``reset_policy`` are opt-in
    and only add fields: ``kill_rate`` and every existing count keep their published meaning.
    """
    golden_source = catalog_entry.get("_golden_source")
    if not isinstance(golden_source, str):
        raise ValueError(f"{design_id}: catalog entry has no loaded golden source")
    base = _base_report(design_id, runner, seed, catalog_entry, golden_source, generation_flag)

    with tempfile.TemporaryDirectory(
        prefix=f"gatetruth-audit-{runner.suite}-{design_id}-"
    ) as temp:
        audit_root = Path(temp)
        baseline = runner.run(
            design_id,
            golden_source,
            audit_root / "baseline",
            timeout_s=timeout_s,
        )
        if baseline.verdict != Verdict.PASS:
            return _unsupported_report(base, baseline, catalog_entry)

        mutants = generate_mutants(
            f"{runner.suite}_{design_id}",
            golden_source,
            include_task_specs=False,
        )
        rng = random.Random(seed)
        rng.shuffle(mutants)

        per_mutant: list[dict[str, Any]] = []
        for mutant in mutants:
            result = runner.run(
                design_id,
                mutant.source,
                audit_root / mutant.id,
                timeout_s=timeout_s,
            )
            retry = None
            if result.verdict == Verdict.TIMEOUT:
                retry = runner.run(
                    design_id,
                    mutant.source,
                    audit_root / f"{mutant.id}-retry",
                    timeout_s=retry_timeout_s,
                )
            verdict, killed_by = _mutant_verdict(result, retry)
            per_mutant.append(
                {
                    "id": mutant.id,
                    "operator": mutant.operator,
                    "description": mutant.description,
                    "verdict": verdict,
                    "killed_by": killed_by,
                }
            )

    verdict_counts = Counter(item["verdict"] for item in per_mutant)
    operator_counts = Counter(item["operator"] for item in per_mutant)
    total = len(per_mutant)
    killed = verdict_counts["killed"]
    kill_rate = 0.0 if total == 0 else 100.0 * killed / total
    report = {
        **base,
        "status": "audited",
        "notes": catalog_entry.get("notes") or "",
        "baseline": {
            "verdict": baseline.verdict.value,
            "killed_by": baseline.killed_by,
        },
        "mutants_total": total,
        "operator_counts": dict(sorted(operator_counts.items())),
        "killed": killed,
        "survived": verdict_counts["survived"],
        "indeterminate": verdict_counts["indeterminate"],
        "kill_rate": round(kill_rate, 4),
        "per_mutant": per_mutant,
    }
    if equivalence_checker is not None:
        report["equivalence"] = _equivalence_section(
            equivalence_checker,
            golden_source,
            {mutant.id: mutant.source for mutant in mutants},
            per_mutant,
        )
    if observability_checker is not None and reset_policy is not None:
        report["reset_rule"] = reset_rule_section(
            observability_checker,
            reset_policy,
            design_id,
            golden_source,
            {mutant.id: mutant.source for mutant in mutants},
            per_mutant,
        )
    return report
