"""Score an audit under the frozen mid-run reset rule.

A survivor counts against a testbench only if simulation shows it is observable under stimulus
the design's own description allows. ``preregistration/RESET_RULE.md`` fixes when a reset in
the middle of a run is allowed, and the policy file records the decision and the deciding text
for every design.

Strict kill rate = simulation kills / (simulation kills + observable survivors). Everything
else (compile failures, timeouts, survivors not shown observable) is in neither count, which is
the choice least favorable to a claim that testbenches are weak.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .observability import Interface, ObservabilityChecker

ALLOWED = "ALLOWED"
SILENT = "SILENT"
STARTUP_ONLY = "STARTUP_ONLY"
NO_RESET = "NO_RESET"
CLASSES = (ALLOWED, SILENT, STARTUP_ONLY, NO_RESET)
AFTER_HEADLINE = "after-headline"


def load_policy(path: Path) -> dict[str, Any]:
    policy = json.loads(path.read_text(encoding="utf-8"))
    for design_id, decision in policy["designs"].items():
        if decision["reset"] not in CLASSES:
            raise ValueError(f"{design_id}: unknown reset class {decision['reset']!r}")
        if decision["reset"] != NO_RESET and not decision.get("spec_text"):
            raise ValueError(f"{design_id}: reset decision has no deciding text")
    return policy


def _resolve_interface(
    checker: ObservabilityChecker, golden: str, given: dict[str, Any] | None
) -> tuple[Interface | None, str]:
    if given is None:
        return checker.interface(golden), "yosys"
    ports = {
        key: tuple((str(name), int(width)) for name, width in given[key])
        for key in ("inputs", "outputs")
    }
    return Interface(given["top"], ports["inputs"], ports["outputs"]), given["added"]


def reset_rule_section(
    checker: ObservabilityChecker,
    policy: dict[str, Any],
    design_id: str,
    golden: str,
    sources: dict[str, str],
    per_mutant: list[dict[str, Any]],
) -> dict[str, Any]:
    """Classify each survivor with and without mid-run reset, then apply the design's class."""
    if design_id not in policy["designs"]:
        raise ValueError(f"{design_id}: no decision in the reset policy")
    reset_class = policy["designs"][design_id]["reset"]
    interface, origin = _resolve_interface(
        checker, golden, policy["interfaces"].get(design_id)
    )
    if interface is not None and (reset_class == NO_RESET) != (not interface.resets):
        raise ValueError(
            f"{design_id}: class {reset_class} contradicts reset inputs {interface.resets}"
        )
    # The golden design must not differ from itself, or every "observable" verdict is suspect.
    self_check = interface is not None and (
        checker.observable(golden, golden, interface, midrun_reset=True) is False
    )

    gaps = {"with_midrun_reset": 0, "power_up_reset_only": 0}
    undecided = 0
    for item in per_mutant:
        if item["verdict"] != "survived":
            continue
        midrun: bool | None = None
        power_up: bool | None = None
        if self_check:
            source = sources[item["id"]]
            midrun = checker.observable(golden, source, interface, midrun_reset=True)
            # Power-up-only stimulus is tried only on mutants the wider stimulus separates.
            power_up = midrun and checker.observable(
                golden, source, interface, midrun_reset=False
            )
        item["observable"] = {"with_midrun_reset": midrun, "power_up_reset_only": power_up}
        gaps["with_midrun_reset"] += midrun is True
        gaps["power_up_reset_only"] += power_up is True
        undecided += midrun is None or power_up is None

    killed = sum(item["killed_by"] == "tb" for item in per_mutant)
    allowed = "with_midrun_reset" if reset_class == ALLOWED else "power_up_reset_only"
    return {
        "class": reset_class,
        "interface_origin": origin,
        "clocks": interface.clocks if interface else [],
        "resets": interface.resets if interface else [],
        "golden_self_check": "ok" if self_check else "failed",
        "killed_by_simulation": killed,
        "observable_survivors": gaps,
        "undecided": undecided,
        "kill_rate": _rate(killed, gaps[allowed]),
    }


def _rate(killed: int, gaps: int) -> float | None:
    return round(100.0 * killed / (killed + gaps), 4) if killed + gaps else None


def reset_rule_summary(sections: dict[str, dict[str, Any]], policy: dict[str, Any]) -> dict:
    """Count designs below the floor under the rule and under its reported alternatives.

    A design with nothing measurable (no kills, no observable survivors) is not below the
    floor. The verdict is given only when every design in the policy was audited, because the
    thresholds were fixed for that set.
    """
    complete = set(sections) == set(policy["designs"])

    def count(
        midrun_classes: tuple[str, ...],
        ignore: Callable[[dict[str, Any]], bool] = lambda section: False,
    ) -> dict[str, Any]:
        below = []
        for design_id, section in sorted(sections.items()):
            midrun = section["class"] in midrun_classes
            gaps = section["observable_survivors"][
                "with_midrun_reset" if midrun else "power_up_reset_only"
            ]
            rate = _rate(section["killed_by_simulation"], 0 if ignore(section) else gaps)
            if rate is not None and rate < policy["floor_percent"]:
                below.append(design_id)
        share = len(below) / len(sections) if sections else 0.0
        verdict = None
        if complete:
            thresholds = policy["thresholds"]
            verdict = "REVISE"
            if share >= thresholds["pass_at_least"]:
                verdict = "PASS"
            elif share < thresholds["fail_below"]:
                verdict = "FAIL"
        return {
            "below_floor": len(below),
            "designs": len(sections),
            "percent": round(100.0 * share, 1),
            "verdict": verdict,
            "design_ids": below,
        }

    def late(section: dict[str, Any]) -> bool:
        return section["interface_origin"] == AFTER_HEADLINE

    def by_hand(section: dict[str, Any]) -> bool:
        return section["interface_origin"] != "yosys"

    return {
        "complete": complete,
        "headline": count((ALLOWED,)),
        "headline_without_after_headline_fix": count((ALLOWED,), late),
        "headline_without_hand_given_interfaces": count((ALLOWED,), by_hand),
        "silent_also_allowed": count((ALLOWED, SILENT)),
        "silent_also_allowed_without_after_headline_fix": count((ALLOWED, SILENT), late),
        "no_midrun_reset": count(()),
        "self_check_failed": sorted(
            design_id
            for design_id, section in sections.items()
            if section["golden_self_check"] != "ok"
        ),
        "undecided_survivors": sum(section["undecided"] for section in sections.values()),
    }
