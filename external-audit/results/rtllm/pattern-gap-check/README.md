# Pattern-gap check

**This is not the reported result.** The reported result is 26 of 46 designs below the 95% floor
(56.5%, REVISE), from `../reset-rule-g2012/`. This is a separate sensitivity check, made after that
result was known.

## Why it exists

The mutant generator (`harness/mutators/rtl.py`) matches literal text patterns. For example, its reset
operator matches only a signal named `rst`, so in the 46 audited RTLLM designs it reached 4 of 72
simple reset conditions. This check asks how much such skipped sites could move the count.

## What it does

`pattern_gap_check.py` adds one mutant at each skipped site of the kinds below and runs it on the
shipped testbench with the audit's own runner, `-g2012`, and timeout policy. It counts every new
simulation kill and ignores every new survivor. Mutants that fail to compile or time out count
neither way. Ignoring survivors can only raise a design's rate, so the check leans toward fewer weak
designs. The kills, observable survivors and reset classes of the reported result are not changed.

## Kinds of sites added

An AI assistant (Claude) chose these kinds while writing the script, after the reported result was known.
They are not every site the generator could miss.

| Kind | Sites added |
|---|---|
| reset | `if` on one reset signal not named exactly `rst`, such as `!rst_n` |
| enable | `if` on one enable signal not named exactly `en` |
| comparison | `==` and `!=` without a space on both sides |
| logic | `&&` and `\|\|` without a space on both sides |
| bitwise | binary `^` and `\|` without a space on both sides |
| increment | adding or subtracting one, written other than ` + 1'b1` or ` - 1'b1` |
| assignment | assignments to a concatenation, `assign` to a bit or part select, and registers set to a zero literal |

Shifts without spaces were also searched for; none were found.

## Result

| Count | Weak designs | Verdict |
|---|---|---|
| Reported | 26 of 46 (56.5%) | REVISE |
| With the added kills | 24 of 46 (52.2%) | REVISE |

Two designs cross the floor: `accu` (93.8% to 95.8%) and `multi_pipe_8bit` (94.1% to 95.2%).
Per-kind and per-design numbers are in `results.json`.

## Run it

Fetch the pinned RTLLM revision first (see `external-audit/README.md`), then run from the repository
root:

```bash
mkdir -p build/pattern-gap && chmod 0777 build/pattern-gap
docker run --rm --network none \
  --mount "type=bind,src=$PWD,dst=/work,readonly" \
  --mount "type=bind,src=$PWD/build/pattern-gap,dst=/output" \
  --workdir /work gatetruth:v1 \
  python external-audit/results/rtllm/pattern-gap-check/pattern_gap_check.py --out /output/results.json
```

The script stops if a vendor file differs from the audited one, if an unmodified design fails, or if
the reported 26 does not reproduce.
