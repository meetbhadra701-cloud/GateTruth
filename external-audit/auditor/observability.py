"""Show that a surviving mutant differs from its golden reference, by simulation.

Both designs run side by side on the same random stimulus. A mutant is observable when some
output bit is a definite 0 in one design and a definite 1 in the other; a difference that
involves X or Z does not count. "Not observed" is not a proof of equivalence.

Stimulus is unconstrained apart from reset: every reset is held active for the first 6 cycles
and, only when mid-run reset is allowed, for about 1 in 200 cycles after that. Clocks and
resets are recognized by port name, so each report lists what was recognized.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

CYCLES = 6000
RESET_CYCLES = 6
SEEDS = (1, 2, 3)

_CLOCK = re.compile(r"clk|clock", re.IGNORECASE)
_NOT_CLOCK = re.compile(r"div|out", re.IGNORECASE)
_RESET = re.compile(r"rst|reset", re.IGNORECASE)
_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
_MODULE = re.compile(r"^\s*module\s+(\w+)", re.MULTILINE)

Port = tuple[str, int]


@dataclass(frozen=True)
class Interface:
    top: str
    inputs: tuple[Port, ...]
    outputs: tuple[Port, ...]

    @property
    def clocks(self) -> list[str]:
        return [
            name
            for name, width in self.inputs
            if width == 1 and _CLOCK.search(name) and not _NOT_CLOCK.search(name)
        ]

    @property
    def resets(self) -> list[str]:
        clocks = self.clocks
        return [
            name
            for name, width in self.inputs
            if width == 1 and _RESET.search(name) and name not in clocks
        ]


def _active_level(reset: str) -> str:
    return "0" if reset.lower().endswith("n") else "1"


def comparison_testbench(interface: Interface, *, midrun_reset: bool) -> str:
    """Drive ``R__<top>`` and ``M__<top>`` with identical stimulus and compare outputs."""
    clocks, resets = interface.clocks, interface.resets
    data = [port for port in interface.inputs if port[0] not in clocks + resets]
    lines = ["`timescale 1ns/1ps", "module compare;", "  integer k, seed; reg seen;"]
    lines += [f"  reg [{width - 1}:0] {name};" for name, width in interface.inputs]
    lines += [f"  wire [{width - 1}:0] r_{name}, m_{name};" for name, width in interface.outputs]
    for prefix, wires in (("R__", "r_"), ("M__", "m_")):
        pins = [f".{name}({name})" for name, _ in interface.inputs]
        pins += [f".{name}({wires}{name})" for name, _ in interface.outputs]
        lines.append(f"  {prefix}{interface.top} u_{wires}dut({', '.join(pins)});")
    # A reduction OR of the XOR is 1 exactly when some bit is 0 on one side and 1 on the other.
    lines.append("  task check; begin")
    lines += [
        f"    if ((|(r_{name} ^ m_{name})) === 1'b1) seen = 1;" for name, _ in interface.outputs
    ]
    lines += ["  end endtask", "  initial begin", "    seen = 0;"]
    lines.append('    if (!$value$plusargs("seed=%d", seed)) seed = 1;')
    lines += [f"    {name} = 0;" for name in clocks]
    lines += [f"    {name} = {_active_level(name)};" for name in resets]
    lines += [f"    {name} = 0;" for name, _ in data]
    lines.append(f"    for (k = 0; k < {CYCLES} && !seen; k = k + 1) begin")
    # The draw is made in both modes so that data stimulus is the same with and without it.
    hit = "0" if midrun_reset else "999"
    for name in resets:
        active = _active_level(name)
        idle = "1" if active == "0" else "0"
        lines.append(
            f"      {name} = (k < {RESET_CYCLES} || ($urandom(seed) % 200) == {hit})"
            f" ? {active} : {idle};"
        )
    for name, width in data:
        words = ", ".join(["$urandom(seed)"] * ((width + 31) // 32))
        lines += [
            "      case ($urandom(seed) % 8)",
            f"        0, 1, 2, 3: {name} = {{{words}}};",
            f"        4: {name} = ~{width}'d0;",
            f"        5: {name} = {width}'d0;",
            "        default: ;",
            "      endcase",
        ]
    lines.append("      #2 check;")
    if len(clocks) == 1:
        clock = clocks[0]
        lines.append(f"      #3 {clock} = 1; #2 check; #3 {clock} = 0; #1 check;")
    elif clocks:
        lines.append("      #3 case ($urandom(seed) % 3)")
        lines += [f"        {i}: {name} = ~{name};" for i, name in enumerate(clocks)]
        toggles = " ".join(f"{name} = ~{name};" for name in clocks)
        lines += [f"        default: begin {toggles} end", "      endcase", "      #2 check;"]
    lines += [
        "    end",
        '    if (seen) $display("OBSERVABLE"); else $display("NOT_OBSERVED");',
        "    $finish;",
        "  end",
        "endmodule",
    ]
    return "\n".join(lines) + "\n"


def prefix_modules(source: str, modules: list[str], prefix: str) -> str:
    """Rename every module so the golden and the mutant can be compiled together."""
    for name in sorted(set(modules), key=len, reverse=True):
        source = re.sub(rf"(?<![\w.`$]){name}\b(?!\s*')", prefix + name, source)
    return source


class ObservabilityChecker:
    def __init__(
        self,
        *,
        iverilog: str,
        vvp: str,
        yosys: str = "yosys",
        generation_flag: str = "-g2012",
        timeout_s: float = 60.0,
    ) -> None:
        self.iverilog = iverilog
        self.vvp = vvp
        self.yosys = yosys
        self.generation_flag = generation_flag
        self.timeout_s = timeout_s

    def _run(self, command: list[str], work_dir: Path) -> str | None:
        try:
            done = subprocess.run(
                command,
                cwd=work_dir,
                text=True,
                errors="replace",
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=self.timeout_s,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        return done.stdout if done.returncode == 0 else None

    def interface(self, golden: str) -> Interface | None:
        """Read the top module's ports with Yosys, or None if it cannot elaborate the source."""
        with tempfile.TemporaryDirectory(prefix="gatetruth-ports-") as temp:
            work_dir = Path(temp)
            (work_dir / "gold.sv").write_text(golden, encoding="utf-8")
            script = "read_verilog -sv gold.sv; hierarchy -auto-top; proc; write_json ports.json"
            if self._run([self.yosys, "-q", "-p", script], work_dir) is None:
                return None
            netlist = json.loads((work_dir / "ports.json").read_text(encoding="utf-8"))
        tops = [name for name, body in netlist["modules"].items() if "top" in body["attributes"]]
        if len(tops) != 1:
            return None
        ports = {
            direction: tuple(
                (name, len(port["bits"]))
                for name, port in netlist["modules"][tops[0]]["ports"].items()
                if port["direction"] == direction
            )
            for direction in ("input", "output")
        }
        return Interface(tops[0], ports["input"], ports["output"])

    def observable(
        self, golden: str, mutant: str, interface: Interface, *, midrun_reset: bool
    ) -> bool | None:
        """True if some seed separates the designs, None if the comparison could not run."""
        modules = _MODULE.findall(_COMMENT.sub(" ", golden))
        with tempfile.TemporaryDirectory(prefix="gatetruth-observe-") as temp:
            work_dir = Path(temp)
            for name, source, prefix in (("r.v", golden, "R__"), ("m.v", mutant, "M__")):
                text = prefix_modules(source, modules, prefix)
                (work_dir / name).write_text(text, encoding="utf-8")
            bench = comparison_testbench(interface, midrun_reset=midrun_reset)
            (work_dir / "compare.v").write_text(bench, encoding="utf-8")
            build = [self.iverilog, self.generation_flag, "-o", "sim", "r.v", "m.v", "compare.v"]
            if self._run(build, work_dir) is None:
                return None
            finished = True
            for seed in SEEDS:
                log = self._run([self.vvp, "-n", "sim", f"+seed={seed}"], work_dir) or ""
                lines = log.splitlines()
                if "OBSERVABLE" in lines:
                    return True
                finished = finished and "NOT_OBSERVED" in lines
        return False if finished else None
