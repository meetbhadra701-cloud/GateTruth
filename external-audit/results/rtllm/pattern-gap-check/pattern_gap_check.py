"""Sensitivity check: how much do sites the generator's text patterns skip move the weak count?

This is NOT the reported result. It adds mutants at chosen kinds of skipped sites, runs them on
the shipped RTLLM testbenches with the audit's own runner, counts every new simulation kill and
ignores every new survivor. See README.md in this directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[3]
AUDIT_ROOT = REPO_ROOT / "external-audit"
RESULTS = AUDIT_ROOT / "results" / "rtllm"
sys.path[:0] = [str(REPO_ROOT), str(AUDIT_ROOT)]

from auditor.audit import _mutant_verdict  # noqa: E402
from auditor.protocol import Verdict  # noqa: E402
from auditor.rtllm import RTLLMIcarusRunner  # noqa: E402
from harness.mutators import generate_mutants  # noqa: E402
from harness.sv_mask import mask_code  # noqa: E402

GENERATION_FLAG = "-g2012"
TIMEOUT_S, RETRY_TIMEOUT_S = 20.0, 60.0  # same policy as auditor.audit.audit_design
REPORTED_WEAK = 26

IDENT = r"[A-Za-z_]\w*"
ONE = r"(?:\d+\s*'\s*[bdh]\s*0*1|1)"
ZERO = r"(?:\d+\s*'\s*[bdh]\s*0+|0)"
RESET_IF = re.compile(
    r"\bif\s*\(\s*([!~]?\s*\w*(?:rst|reset)\w*(?:\s*==\s*[^()\s]+)?)\s*\)", re.IGNORECASE
)
ENABLE_IF = re.compile(
    r"\bif\s*\(\s*([!~]?\s*(?:\w*_)?(?:en|ena|enable)(?:_\w*)?)\s*\)", re.IGNORECASE
)
SWAPS = {
    "comparison": (("==", "!="), ("!=", "==")),
    "logic": (("&&", "||"), ("||", "&&")),
    "shift": (("<<", ">>"), (">>", "<<")),
}


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _reset_conditions(mask: str) -> tuple[int, int]:
    """Return (all simple reset conditions, those the generator's pattern matches)."""
    found = [match[1].strip() for match in RESET_IF.finditer(mask)]
    return len(found), sum(re.fullmatch(r"!?rst", item) is not None for item in found)


def _skipped_sites(source: str) -> Iterator[tuple[str, str]]:
    """Yield (kind, mutated source) at sites the generator's literal patterns do not match."""
    mask = mask_code(source)

    def put(match: re.Match[str], new: str, group: int = 0) -> str:
        return source[: match.start(group)] + new + source[match.end(group) :]

    def text(match: re.Match[str], group: int) -> str:
        return source[match.start(group) : match.end(group)].strip()

    for kind, pattern, covered in (("reset", RESET_IF, "rst"), ("enable", ENABLE_IF, "en")):
        for match in pattern.finditer(mask):
            if not re.fullmatch(f"!?{covered}", match[1].strip()):
                yield kind, put(match, f"!({text(match, 1)})", 1)

    for kind, pairs in SWAPS.items():
        for old, new in pairs:
            for match in re.finditer(r"(?<![=!<>|&])" + re.escape(old) + r"(?![=<>|&])", mask):
                if not (mask[match.start() - 1] == " " and mask[match.end()] == " "):
                    yield kind, put(match, new)

    for old, new in (("^", "|"), ("|", "^")):
        pattern = r"(?<=[\w\])}])(\s*)" + re.escape(old) + r"(?![|=^~])(\s*)(?=[\w({~!])"
        for match in re.finditer(pattern, mask):
            if not (match[1].endswith(" ") and match[2].startswith(" ")):
                yield "bitwise", put(match, f" {new} ")

    for old, new in (("+", "-"), ("-", "+")):
        pattern = r"(?<=[\w\])}])\s*" + re.escape(old) + r"\s*(" + ONE + r")(?![\w'])"
        for match in re.finditer(pattern, mask):
            line = mask[mask.rfind("\n", 0, match.start()) + 1 : match.start()]
            in_index = line.count("[") > line.count("]")
            in_header = re.search(r"\bfor\s*\(", line) or "parameter" in line
            if not (mask.startswith(f" {old} 1'b1", match.start()) or in_index or in_header):
                yield "increment", put(match, f" {new} {match[1]}")

    pattern = r"\bassign\s+(\{[^}]*\}|" + IDENT + r"\s*\[[^=;]*\])\s*=\s*([^;]+);"
    for match in re.finditer(pattern, mask):
        yield "assignment", put(match, f"~({text(match, 2)})", 2)
    for match in re.finditer(r"(\{[^{}]*\})\s*<=\s*([^;]+);", mask):
        yield "assignment", put(match, text(match, 1), 2)
    for match in re.finditer(r"(\{[^{}]*\})\s*=(?!=)\s*([^=;]+);", mask):
        if not mask[: match.start()].rstrip().endswith("assign"):
            yield "assignment", put(match, f"~({text(match, 2)})", 2)
    pattern = IDENT + r"(?:\s*\[[^\]]+\])?\s*<=\s*(" + ZERO + r")\s*;"
    for match in re.finditer(pattern, mask):
        yield "assignment", put(match, f"~({match[1]})", 1)


def _load_reports() -> dict[str, dict]:
    reports = {}
    for path in sorted((RESULTS / "reset-rule-g2012").glob("*.json")):
        report = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(report, dict) and report.get("status") == "audited":
            reports[report["task_id"]] = report
    return reports


def _run(runner: RTLLMIcarusRunner, design: str, source: str) -> str:
    with tempfile.TemporaryDirectory(prefix="gatetruth-pattern-gap-") as temp:
        result = runner.run(design, source, Path(temp) / "run", timeout_s=TIMEOUT_S)
        retry = None
        if result.verdict == Verdict.TIMEOUT:
            retry = runner.run(design, source, Path(temp) / "retry", timeout_s=RETRY_TIMEOUT_S)
    verdict, killed_by = _mutant_verdict(result, retry)
    if verdict != "killed":
        return verdict
    return "killed_by_simulation" if killed_by == "tb" else "failed_to_compile"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vendor", type=Path, default=AUDIT_ROOT / "vendor" / "RTLLM")
    parser.add_argument("--out", type=Path, default=HERE / "results.json")
    parser.add_argument("--jobs", type=int, default=6)
    args = parser.parse_args()

    catalog_data = json.loads((RESULTS / "sweep-g2012.json").read_text(encoding="utf-8"))
    catalog = {entry["design_id"]: entry for entry in catalog_data["designs"]}
    policy = json.loads((AUDIT_ROOT / "policies" / "rtllm-reset.json").read_text(encoding="utf-8"))
    floor, limits = policy["floor_percent"], policy["thresholds"]
    reports = _load_reports()
    runner = RTLLMIcarusRunner(args.vendor, catalog, generation_flag=GENERATION_FLAG)

    jobs: list[tuple[str, str, str]] = []
    reset_total = reset_matched = 0
    for design in sorted(reports):
        entry = catalog[design]
        for relative, expected in (
            (entry["reference_sources"][0], entry["reference_sha256"]),
            (entry["testbench"], entry["testbench_sha256"]),
        ):
            if hashlib.sha256((args.vendor / relative).read_bytes()).hexdigest() != expected:
                raise SystemExit(f"{design}: vendor file does not match the audited one")
        source = (args.vendor / entry["reference_sources"][0]).read_text(encoding="utf-8")
        total, matched = _reset_conditions(mask_code(source))
        reset_total, reset_matched = reset_total + total, reset_matched + matched
        jobs.append((design, "baseline", source))
        existing = generate_mutants(f"rtllm_{design}", source, include_task_specs=False)
        seen = {_squash(mutant.source) for mutant in existing}
        for kind, mutated in _skipped_sites(source):
            if _squash(mutated) not in seen:
                seen.add(_squash(mutated))
                jobs.append((design, kind, mutated))

    with ThreadPoolExecutor(args.jobs) as pool:
        verdicts = list(pool.map(lambda job: _run(runner, job[0], job[2]), jobs))
    counts: Counter[tuple[str, str, str]] = Counter()
    for (design, kind, _), verdict in zip(jobs, verdicts, strict=True):
        if kind == "baseline":
            if verdict != "survived":
                raise SystemExit(f"{design}: unmodified design did not pass ({verdict})")
        else:
            counts[design, kind, verdict] += 1

    per_design = {}
    for design, report in reports.items():
        rule = report["reset_rule"]
        level = "with_midrun_reset" if rule["class"] == "ALLOWED" else "power_up_reset_only"
        killed, observable = rule["killed_by_simulation"], rule["observable_survivors"][level]
        added: Counter[str] = Counter()
        for (name, _, verdict), number in counts.items():
            if name == design:
                added[verdict] += number
        new_killed = killed + added["killed_by_simulation"]
        per_design[design] = {
            "reported": {"killed": killed, "observable_survivors": observable},
            "reported_rate": round(100 * killed / (killed + observable), 4),
            "added_mutants": dict(sorted(added.items())),
            "rate_with_added_kills": round(100 * new_killed / (new_killed + observable), 4),
        }

    def summary(key: str) -> dict[str, object]:
        weak = sum(item[key] < floor for item in per_design.values())
        share = weak / len(per_design)
        passed, failed = share >= limits["pass_at_least"], share < limits["fail_below"]
        return {
            "weak": weak,
            "designs": len(per_design),
            "weak_percent": round(100 * share, 1),
            "verdict": "PASS" if passed else "FAIL" if failed else "REVISE",
        }

    by_kind: dict[str, Counter[str]] = {}
    for (_, kind, verdict), number in counts.items():
        by_kind.setdefault(kind, Counter())[verdict] += number
    reported = summary("reported_rate")
    output = {
        "note": "Sensitivity check only. This is not the reported result. See README.md.",
        "reported": reported,
        "with_added_kills": summary("rate_with_added_kills"),
        "designs_that_cross_the_floor": {
            design: [item["reported_rate"], item["rate_with_added_kills"]]
            for design, item in per_design.items()
            if item["reported_rate"] < floor <= item["rate_with_added_kills"]
        },
        "reset_conditions": {"total": reset_total, "matched_by_generator": reset_matched},
        "added_mutants_by_kind": {k: dict(sorted(v.items())) for k, v in sorted(by_kind.items())},
        "per_design": per_design,
    }
    args.out.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({k: v for k, v in output.items() if k != "per_design"}, indent=2))
    if reported["weak"] != REPORTED_WEAK:
        raise SystemExit(f"reported count did not reproduce: {reported['weak']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
