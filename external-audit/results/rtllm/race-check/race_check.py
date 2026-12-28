"""Is radix2_div's baseline failure a defect in the reference, or a race in its testbench?

Runs RTLLM's unmodified radix2_div and clkgenerator files under Icarus and Verilator, and
radix2_div once more under Icarus with its input changes delayed by 1 ns. See README.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[3]
AUDIT_ROOT = REPO_ROOT / "external-audit"
sys.path[:0] = [str(REPO_ROOT), str(AUDIT_ROOT)]

from auditor.rtllm import IVERILOG, VVP  # noqa: E402
from sweep_rtllm import _rewrite_module_declaration  # noqa: E402

VERILATOR = "verilator"
TIMEOUT_S = 300
INPUT_CHANGE = "            dividend = a_test[i];\n"
DELAY = "            #1;\n"
# (name, design, simulator, delay the inputs, expected failures)
RUNS = (
    ("radix2_div, as shipped, Icarus", "radix2_div", "icarus", False, 3),
    ("radix2_div, inputs delayed 1 ns, Icarus", "radix2_div", "icarus", True, 0),
    ("radix2_div, as shipped, Verilator", "radix2_div", "verilator", False, 0),
    ("clkgenerator, as shipped, Icarus", "clkgenerator", "icarus", False, 20),
    ("clkgenerator, as shipped, Verilator", "clkgenerator", "verilator", False, 0),
)


def _call(command: list[str], cwd: Path) -> str:
    done = subprocess.run(
        command, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        check=False, timeout=TIMEOUT_S,
    )
    if done.returncode != 0:
        raise SystemExit(f"{command[0]} exited {done.returncode}:\n{done.stdout}")
    return done.stdout


def _prepare(vendor: Path, entry: dict, delayed: bool, work: Path) -> None:
    for key, digest, name in (
        (entry["reference_sources"][0], entry["reference_sha256"], "design.v"),
        (entry["testbench"], entry["testbench_sha256"], "testbench.v"),
    ):
        data = (vendor / key).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise SystemExit(f"{key}: vendor file does not match the audited one")
        (work / name).write_bytes(data)
    if entry["module_alias"]:
        alias = entry["module_alias"]
        renamed = _rewrite_module_declaration(
            work / "design.v", actual_module=alias["from"], expected_module=alias["to"]
        )
        (work / "design.v").write_text(renamed, encoding="utf-8")
    if delayed:
        text = (work / "testbench.v").read_text(encoding="utf-8")
        if text.count(INPUT_CHANGE) != 1:
            raise SystemExit("expected exactly one place where the loop sets the inputs")
        text = text.replace(INPUT_CHANGE, DELAY + INPUT_CHANGE)
        (work / "testbench.v").write_text(text, encoding="utf-8")


def _simulate(simulator: str, top: str, work: Path) -> list[str]:
    if simulator == "icarus":
        _call([IVERILOG, "-g2012", "-o", "sim.out", "design.v", "testbench.v"], work)
        output = _call([VVP, "sim.out"], work)
    else:
        # -Wno-fatal: lint warnings about the vendor files are printed but do not stop the build
        _call(
            [VERILATOR, "--binary", "--timing", "-Wno-fatal", "--top-module", top,
             "design.v", "testbench.v"],
            work,
        )
        output = _call([str(work / "obj_dir" / f"V{top}")], work)
    # Verilator's own "- " lines hold run times; "$finish" lines hold no result.
    return [
        line.strip() for line in output.splitlines()
        if line.strip() and not line.startswith("- ") and "$finish" not in line
    ]


def _failures(lines: list[str]) -> int:
    banner = lines[-1]
    if "Your Design Passed" in banner:
        return 0
    return int(next(word for word in banner.replace("=", " ").split() if word.isdigit()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vendor", type=Path, default=AUDIT_ROOT / "vendor" / "RTLLM")
    parser.add_argument("--out", type=Path, default=HERE / "results.json")
    args = parser.parse_args()

    catalog_path = AUDIT_ROOT / "results" / "rtllm" / "sweep-g2012.json"
    designs = json.loads(catalog_path.read_text(encoding="utf-8"))["designs"]
    catalog = {entry["design_id"]: entry for entry in designs}
    lock = json.loads((AUDIT_ROOT / "provenance.lock.json").read_text(encoding="utf-8"))

    results, as_expected = [], True
    for name, design, simulator, delayed, expected in RUNS:
        entry = catalog[design]
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            _prepare(args.vendor, entry, delayed, work)
            lines = _simulate(simulator, entry["testbench_top_module"], work)
        failures = _failures(lines)
        as_expected &= failures == expected
        results.append({"run": name, "failures": failures, "output": lines})
        print(f"{name}: {failures} failures")

    here = Path.cwd()
    report = {
        "rtllm_commit": lock["vendors"]["rtllm"]["revision"],
        "icarus": _call([IVERILOG, "-V"], here).splitlines()[0].strip(),
        "verilator": _call([VERILATOR, "--version"], here).strip(),
        "runs": results,
    }
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if not as_expected:
        print("a run did not give the expected count", file=sys.stderr)
    return 0 if as_expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
