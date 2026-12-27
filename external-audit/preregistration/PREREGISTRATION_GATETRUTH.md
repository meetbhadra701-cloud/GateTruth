# GateTruth pilot: fixed before any mutant was run (22 Dec 2026)

Question: does "72% of 46 auditable RTLLM v2.0 designs fall below a 95% mutant-kill floor" survive
(a) a separately written runner, (b) removal of mutants that do not compile, (c) removal of mutants that
no input can distinguish, and (d) a mutation engine GateTruth did not write?

Known before writing this: the paper's aggregate numbers, and from reading its code that a mutant that fails
to compile is returned as FAIL and counted as killed. I had seen one per-design result file (JC_counter, 3/3).

Inputs: RTLLM v2.0 = 41b26896 (the paper's), v2.1 = 51ed553d. GateTruth f3276247 for its mutant generator only.
Simulator: Icarus 12. Yosys 0.33 + ABC for proofs.

Verdict for a run: PASS iff vvp exits 0 and prints a line containing "design passed" (any case).
Classes for a survivor, decided by a tool that is not the benchmark testbench:
- OBSERVABLE: a random-stimulus side-by-side simulation finds an output bit where both designs are 0/1 and differ.
- X_ONLY: they differ only where one side is X.
- EQUIV: neither, and ABC pdr proves the miter output is constant 0 from the all-zero start state
  (Verilog initial values kept). FORMAL_CEX / UNRESOLVED otherwise.
Property: same outputs at every sampled time for every input sequence. Inputs are unconstrained, so OBSERVABLE
includes differences under stimulus the written specification may not allow. This over-counts real gaps.

Controls: unmodified reference passes its own testbench; reference vs itself gives no difference; the unmutated
Yosys netlist passes the testbench (designs that fail this are dropped from G3 and listed); two seeds in G3.

STRICT kill rate = killed / (killed + OBSERVABLE survivors), counting only mutants that compile. Everything not
proven observable is thrown out, which is the assumption least favourable to GateTruth.

G1 replay: per-mutant verdict agreement with the published files. PASS >= 99%, FAIL < 95%.
G2 headline: share of designs with STRICT rate < 95%, GateTruth's own mutants. PASS >= 60%, FAIL < 50%, else "revise".
G3 other engine: same share using Yosys `mutate`, 30 mutants x 2 seeds per design. PASS >= 50%, FAIL < 40%, else "revise".
Descriptive only: Spearman rank correlation of per-design rates G2 vs G3, seed-to-seed change, v2.1 rerun.

## Amendment 1 (made after 7 designs had run, before any rate was computed)
Two references declare a module name that is not `verified_<design>` (adder_pipe_64bit, multi_pipe_4bit). Their names
are now mapped explicitly. No threshold, class or stimulus changed.
Also learned after freezing: Huang (OpenReview Hbh2iIrUj6) already reproduced the 775 mutants and 440 kills, so G1 is
a third check, not a first. That paper left survivors its random oracle missed (165 of 320) unclassified.

## Amendment 2 (after seeing partial per-design counts for 18 designs; no threshold changed)
float_multi cannot be elaborated by Yosys (mixed event list), so its ports are given by hand and only the
simulation step can classify it; survivors it cannot distinguish stay out of the STRICT denominator.
Added a descriptive column `noeq` that removes only mutants proven equivalent, and a prover negative control
(classify mutants the testbench killed; EQUIV there is an alarm).

## Amendment 3 (after seeing the 45-design result: strict share 27/45 = 60.0%, exactly on the PASS line)
synchronizer had the same failure as float_multi (its reference tests brstn under `negedge arstn`; Yosys rejects it),
so its 5 survivors were never simulated. Ports now given by hand. Because this was done after seeing the result,
the headline is reported both with and without this fix.
