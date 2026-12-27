"""Prove that a surviving mutant is behaviorally equivalent to its golden reference.

A mutant no input can distinguish from the golden design cannot be killed by any
testbench, so counting it as a survivor understates the testbench. This module only ever
answers "equivalent" on an explicit unbounded proof (ABC ``pdr``); a tool error, a timeout,
or unrecognized output is "unresolved", and the mutant stays in the denominator.

Property: for every input sequence, including arbitrary clock and reset activity, all
outputs agree at every step. It must be proved separately with every register that has no
Verilog initial value starting at 0 and starting at 1, the same value in both designs. One
start state is not enough: a mutant that drops a reset assignment looks equivalent if the
register already starts at its reset value.

Not covered: mixed power-up states, and X. ``x`` literals and undriven nets are read as 0 in
both designs, so a difference visible only as X in simulation is not a counterexample here.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

START_STATES = ("zero", "one")

# Out-of-range part selects ($shiftx) read x; they are lowered and tied to 0 here, separately
# in each design and before any joint optimization, so x cannot be resolved differently later.
_PREPARE = """\
read_verilog -sv {source}
prep -flatten -auto-top
memory_map
techmap t:$shiftx
setundef -undriven -zero
rename -top {name}
design -stash {name}
"""

_MITER = """\
design -reset
design -copy-from gold -as gold gold
design -copy-from gate -as gate gate
setundef -init -{start}
clk2fflogic
miter -equiv -flatten gold gate miter
hierarchy -top miter
setundef -undriven -zero
setundef -init -zero
opt
techmap
opt
dffunmap
aigmap
opt_clean
write_aiger -zinit {start}.aig
"""

# ABC's own machine-readable summary: 1 = proved, 0 = counterexample, -1 = undecided.
_STATUS = re.compile(r"^Status\s*=\s*(-?\d+)\b", re.MULTILINE)


class Equivalence(str, Enum):
    EQUIVALENT = "equivalent"
    COUNTEREXAMPLE = "counterexample"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class EquivalenceResult:
    verdict: Equivalence
    detail: str


def parse_abc_status(log: str) -> Equivalence:
    """Read the last ``print_status`` line; anything else is unresolved."""
    matches = _STATUS.findall(log)
    if not matches:
        return Equivalence.UNRESOLVED
    return {
        "1": Equivalence.EQUIVALENT,
        "0": Equivalence.COUNTEREXAMPLE,
    }.get(matches[-1], Equivalence.UNRESOLVED)


def constant_output(aiger: bytes) -> bool | None:
    """Value of a one-output AIGER file whose output is a constant, else None."""
    lines = aiger.split(b"\n")
    header = lines[0].split()
    if len(header) != 6 or header[0] != b"aig" or header[4] != b"1":
        return None
    latches = int(header[3])
    # Binary AIGER lists one text line per latch, then one per output.
    output = lines[1 + latches].split() if len(lines) > 1 + latches else []
    return {b"0": False, b"1": True}.get(output[0]) if output else None


class EquivalenceChecker:
    """Yosys builds a sequential miter; ABC proves its output constant 0."""

    def __init__(
        self,
        *,
        yosys: str = "yosys",
        abc: str = "yosys-abc",
        elaborate_timeout_s: float = 60.0,
        proof_timeout_s: int = 40,
    ) -> None:
        self.yosys = yosys
        self.abc = abc
        self.elaborate_timeout_s = elaborate_timeout_s
        self.proof_timeout_s = proof_timeout_s

    def _run(self, command: list[str], work_dir: Path, timeout_s: float) -> tuple[int | None, str]:
        try:
            done = subprocess.run(
                command,
                cwd=work_dir,
                text=True,
                errors="replace",
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            return None, "timeout"
        except OSError as exc:
            return None, f"cannot run {command[0]}: {exc.strerror}"
        return done.returncode, done.stdout

    def _prove(self, start: str, work_dir: Path) -> Equivalence:
        code, log = self._run(
            [
                self.abc,
                "-c",
                f"read_aiger {start}.aig; strash; scorr; write_aiger {start}-reduced.aig; "
                f"pdr -T {self.proof_timeout_s}; print_status",
            ],
            work_dir,
            self.proof_timeout_s + 30.0,
        )
        if code != 0:
            return Equivalence.UNRESOLVED
        # When strash or scorr already reduces the miter to a constant, pdr has nothing to
        # do and reports "undecided"; the reduced netlist itself is then the proof.
        reduced = work_dir / f"{start}-reduced.aig"
        value = constant_output(reduced.read_bytes()) if reduced.is_file() else None
        if value is not None:
            return Equivalence.COUNTEREXAMPLE if value else Equivalence.EQUIVALENT
        return parse_abc_status(log)

    def check(self, golden: str, mutant: str) -> EquivalenceResult:
        with tempfile.TemporaryDirectory(prefix="gatetruth-equiv-") as temp:
            work_dir = Path(temp)
            (work_dir / "gold.sv").write_text(golden, encoding="utf-8")
            (work_dir / "gate.sv").write_text(mutant, encoding="utf-8")
            script = _PREPARE.format(source="gold.sv", name="gold") + "design -reset\n"
            script += _PREPARE.format(source="gate.sv", name="gate")
            script += "".join(_MITER.format(start=start) for start in START_STATES)
            (work_dir / "miter.ys").write_text(script, encoding="utf-8")
            code, log = self._run(
                [self.yosys, "-q", "-s", "miter.ys"], work_dir, self.elaborate_timeout_s
            )
            if code != 0:
                errors = [line for line in log.splitlines() if "ERROR" in line]
                reason = (errors or log.splitlines() or ["no output"])[-1].strip()
                return EquivalenceResult(Equivalence.UNRESOLVED, f"elaboration: {reason[:200]}")

            unresolved: list[str] = []
            for start in START_STATES:
                verdict = self._prove(start, work_dir)
                if verdict is Equivalence.COUNTEREXAMPLE:
                    return EquivalenceResult(verdict, f"start state {start}")
                if verdict is Equivalence.UNRESOLVED:
                    unresolved.append(start)
        if unresolved:
            return EquivalenceResult(
                Equivalence.UNRESOLVED, f"no proof from start state {', '.join(unresolved)}"
            )
        return EquivalenceResult(Equivalence.EQUIVALENT, "proved from start states zero, one")
