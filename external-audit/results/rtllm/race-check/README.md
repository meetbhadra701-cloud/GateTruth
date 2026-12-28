# Race check

RTLLM v2.0's `radix2_div` and `clkgenerator` do not pass baseline validation under Icarus 12.0, the
reported condition. This check asks whether that points to a defect in their reference designs.
It does not change any reported result: both designs stay `unsupported`.

## Result

| Files | Simulator | Failures |
|---|---|---|
| `radix2_div`, as shipped | Icarus 12.0 | 3 of 8 |
| `radix2_div`, inputs delayed by 1 ns | Icarus 12.0 | 0 of 8 |
| `radix2_div`, as shipped | Verilator 5.051 devel | 0 of 8 |
| `clkgenerator`, as shipped | Icarus 12.0 | 20 of 20 |
| `clkgenerator`, as shipped | Verilator 5.051 devel | 0 of 20 |

Both testbenches have a race. After its first vector, `radix2_div`'s testbench changes the inputs at the
same instant as the rising clock edge. `clkgenerator`'s testbench samples the clock at the instant the
design toggles it. Verilog leaves the order of such events undefined, so simulators may disagree.
The failures are not evidence against the reference designs.

"As shipped" means the vendor files at commit `41b2689`, with only the audit's usual module alias
(`verified_radix2_div` to `radix2_div`; `clkgenerator` needs none). The delayed run also adds one `#1;`
just before the loop sets the inputs. Icarus runs with `-g2012`; Verilator runs with
`--binary --timing -Wno-fatal`, so lint warnings do not stop the build. Exact versions and the
testbench output are in `results.json`.

## Run it

Fetch the pinned RTLLM revision first (see `external-audit/README.md`), then run from the repository
root:

```bash
mkdir -p build/race-check && chmod 0777 build/race-check
docker run --rm --network none \
  --mount "type=bind,src=$PWD,dst=/work,readonly" \
  --mount "type=bind,src=$PWD/build/race-check,dst=/output" \
  --workdir /work gatetruth:v1 \
  python external-audit/results/rtllm/race-check/race_check.py --out /output/results.json
```

The script stops if a vendor file differs from the audited one, and exits with an error if any count
differs from the table.
