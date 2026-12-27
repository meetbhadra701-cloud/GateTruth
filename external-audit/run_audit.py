"""Run a deterministic external mutation audit."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

AUDIT_ROOT = Path(__file__).resolve().parent
REPO_ROOT = AUDIT_ROOT.parent
for import_root in (REPO_ROOT, AUDIT_ROOT):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))

from auditor import (  # noqa: E402
    EquivalenceChecker,
    ObservabilityChecker,
    RTLLMIcarusRunner,
    audit_design,
    load_policy,
    reset_rule_summary,
)
from auditor.rtllm import IVERILOG, VVP  # noqa: E402
from fetch_vendor import tree_hash  # noqa: E402
from harness.git_provenance import harness_git  # noqa: E402

DEFAULT_CATALOG = AUDIT_ROOT / "results" / "rtllm" / "sweep_report.json"
DEFAULT_VENDOR = AUDIT_ROOT / "vendor" / "RTLLM"


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _load_catalog(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if raw.get("benchmark") != "rtllm" or not isinstance(raw.get("designs"), list):
        raise ValueError(f"{path}: not an RTLLM compatibility catalog")
    return raw


def _iverilog_version() -> str:
    result = subprocess.run(
        [IVERILOG, "-V"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return "unavailable"


def _yosys_version(yosys: str) -> str:
    try:
        result = subprocess.run(
            [yosys, "-V"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
    except OSError:
        return "unavailable"
    return result.stdout.strip() or "unavailable"


def _tool_versions() -> dict[str, str]:
    return {
        "harness_git": harness_git(repo_root=REPO_ROOT),
        "iverilog": _iverilog_version(),
        "python": platform.python_version(),
    }


def _select_designs(
    requested: str,
    catalog: dict[str, dict[str, Any]],
) -> list[str]:
    if requested == "all":
        return sorted(catalog)
    selected = sorted(set(part.strip() for part in requested.split(",") if part.strip()))
    if not selected:
        raise ValueError("--designs selected no design ids")
    missing = [design_id for design_id in selected if design_id not in catalog]
    if missing:
        raise ValueError(f"unknown RTLLM design ids: {', '.join(missing)}")
    return selected


def _golden_source(
    vendor_root: Path,
    entry: dict[str, Any],
) -> str:
    references = entry.get("reference_sources")
    if not isinstance(references, list) or not references:
        raise ValueError("catalog entry has no reference source")
    candidate = (vendor_root / str(references[0])).resolve()
    try:
        candidate.relative_to(vendor_root)
    except ValueError as exc:
        raise ValueError("reference source escapes vendor root") from exc
    return candidate.read_text(encoding="utf-8")


def run_rtllm_audit(
    *,
    catalog_path: Path,
    vendor_root: Path,
    designs: str,
    seed: int,
    out_dir: Path,
    timeout_s: float,
    retry_timeout_s: float,
    generation_flag: str = "-g2001",
    equivalence_checker: EquivalenceChecker | None = None,
    reset_policy_path: Path | None = None,
) -> dict[str, Any]:
    raw_catalog = _load_catalog(catalog_path)
    expected_vendor_hash = str(raw_catalog["vendor_content_sha256"])
    vendor_root = vendor_root.resolve()
    before_hash = tree_hash(vendor_root)
    if before_hash != expected_vendor_hash:
        raise ValueError(
            "RTLLM vendor hash mismatch: "
            f"expected {expected_vendor_hash}, found {before_hash}"
        )

    entries = {
        str(entry["design_id"]): dict(entry)
        for entry in raw_catalog["designs"]
    }
    selected = _select_designs(designs, entries)
    tool_versions = _tool_versions()
    reset_policy = None
    observability_checker = None
    if reset_policy_path is not None:
        reset_policy = load_policy(reset_policy_path)
        if reset_policy["vendor_commit"] != raw_catalog["vendor_commit"]:
            raise ValueError("reset policy was written for a different vendor commit")
        observability_checker = ObservabilityChecker(
            iverilog=IVERILOG, vvp=VVP, generation_flag=generation_flag
        )
        tool_versions["yosys"] = _yosys_version(observability_checker.yosys)
    if equivalence_checker is not None:
        tool_versions["yosys"] = _yosys_version(equivalence_checker.yosys)
    runner = RTLLMIcarusRunner(vendor_root, entries, generation_flag=generation_flag)
    results: list[dict[str, Any]] = []
    for design_id in selected:
        entry = entries[design_id]
        entry["_golden_source"] = _golden_source(vendor_root, entry)
        entry["_tool_versions"] = tool_versions
        entry["_vendor_commit"] = raw_catalog["vendor_commit"]
        result = audit_design(
            design_id,
            runner,
            seed,
            entry,
            timeout_s=timeout_s,
            retry_timeout_s=retry_timeout_s,
            generation_flag=generation_flag,
            equivalence_checker=equivalence_checker,
            observability_checker=observability_checker,
            reset_policy=reset_policy,
        )
        results.append(result)
        _write_json(out_dir / f"{design_id}.json", result)
        print(
            f"{design_id}: status={result['status']} "
            f"mutants={result['mutants_total']} kill_rate={result['kill_rate']:.4f}"
        )

    after_hash = tree_hash(vendor_root)
    if after_hash != before_hash:
        raise RuntimeError(
            f"RTLLM vendor tree changed during audit: {before_hash} -> {after_hash}"
        )
    status_counts = Counter(result["status"] for result in results)
    summary_designs = [
        {
            key: result[key]
            for key in (
                "task_id",
                "status",
                "mutants_total",
                "killed",
                "survived",
                "indeterminate",
                "kill_rate",
                "notes",
                "generation_flag",
            )
        }
        for result in results
    ]
    summary = {
        "schema_version": "1.0",
        "suite": "rtllm",
        "seed": seed,
        "vendor_commit": raw_catalog["vendor_commit"],
        "vendor_content_sha256": before_hash,
        "tool_versions": tool_versions,
        "designs_requested": len(selected),
        # GTFS-040: the flag this whole run actually passed to the runner -- not
        # inherited from any catalog note. Every per-design file's own generation_flag
        # must equal this (paper/data/generate_audit_appendix.py verifies both).
        "generation_flag": generation_flag,
        "status_counts": dict(sorted(status_counts.items())),
        "designs": summary_designs,
        "tasks": summary_designs,
    }
    if equivalence_checker is not None:
        audited = [result for result in results if "equivalence" in result]
        rates = [result["equivalence"]["kill_rate"] for result in audited]
        measurable = [rate for rate in rates if rate is not None]
        summary["equivalence"] = {
            "proof_timeout_s": equivalence_checker.proof_timeout_s,
            "status_counts": dict(
                sorted(Counter(r["equivalence"]["status"] for r in audited).items())
            ),
            **{
                key: sum(result["equivalence"][key] for result in audited)
                for key in ("equivalent", "counterexample", "unresolved")
            },
            "designs_measurable": len(measurable),
            "designs_below_95": sum(rate < 95.0 for rate in measurable),
            "kill_rates": {r["task_id"]: r["equivalence"]["kill_rate"] for r in audited},
        }
    if reset_policy is not None and reset_policy_path is not None:
        sections = {r["task_id"]: r["reset_rule"] for r in results if "reset_rule" in r}
        summary["reset_rule"] = {
            "policy_sha256": hashlib.sha256(reset_policy_path.read_bytes()).hexdigest(),
            **reset_rule_summary(sections, reset_policy),
        }
        for name, value in summary["reset_rule"].items():
            if isinstance(value, dict):
                print(
                    f"{name}: {value['below_floor']}/{value['designs']} = "
                    f"{value['percent']}% {value['verdict'] or '(partial run, no verdict)'}"
                )
    _write_json(out_dir / "summary.json", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("rtllm",), required=True)
    parser.add_argument("--designs", required=True)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--vendor", type=Path, default=DEFAULT_VENDOR)
    parser.add_argument("--timeout-s", type=float, default=20.0)
    parser.add_argument("--retry-timeout-s", type=float, default=60.0)
    parser.add_argument(
        "--generation-flag",
        default="-g2001",
        help="iverilog language-generation flag (e.g. -g2001, -g2012); the paper's "
        "reported primary condition is -g2012, see external-audit/results/rtllm/sweep-g2012.json",
    )
    parser.add_argument(
        "--check-equivalence",
        action="store_true",
        help="also prove which survivors are equivalent to the golden design (Yosys + ABC) "
        "and report a second kill rate without them; existing fields are unchanged",
    )
    parser.add_argument("--proof-timeout-s", type=int, default=40)
    parser.add_argument(
        "--reset-policy",
        type=Path,
        help="also classify survivors by simulation and score them under this frozen reset "
        "policy (policies/rtllm-reset.json); existing fields are unchanged",
    )
    args = parser.parse_args(argv)

    run_rtllm_audit(
        catalog_path=args.catalog,
        vendor_root=args.vendor,
        designs=args.designs,
        seed=args.seed,
        out_dir=args.out,
        timeout_s=args.timeout_s,
        retry_timeout_s=args.retry_timeout_s,
        generation_flag=args.generation_flag,
        equivalence_checker=(
            EquivalenceChecker(proof_timeout_s=args.proof_timeout_s)
            if args.check_equivalence
            else None
        ),
        reset_policy_path=args.reset_policy,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
