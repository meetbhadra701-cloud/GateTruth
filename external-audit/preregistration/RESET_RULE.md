# Mid-run reset rule: frozen before reading any RTLLM design description for this purpose

Disclosure: I already know from out/gt/norst*.jsonl that seven designs count as weak only when reset is applied
mid-run (RAM, adder_pipe_64bit, freq_divbyfrac, multi_pipe_4bit, parallel2serial, sequence_detector, synchronizer),
so this is a frozen rule, not a blind one. With 46 designs: 29 weak if all allowed, 22 if none.
G2 thresholds are unchanged: PASS >= 60% (28 or more of 46), FAIL < 50% (22 or fewer), otherwise "revise".

Text used: design_description.txt at RTLLM 41b26896 (the audited v2.0). Not the reference RTL, not the testbench,
not v2.1. Every design is classified with the sentence that decides it.

- ALLOWED: the description states what reset does as a condition on the signal (for example "when rst_n is low, X is
  cleared", "on the negative edge of rst_n", "if reset is active ..."), or calls the reset asynchronous, and does not
  limit it to start-up.
- STARTUP_ONLY: the description limits reset to initialisation or power-up, or forbids it during operation.
- SILENT: there is a reset port but the description only names it or its polarity and gives no behaviour.
- NO_RESET: no reset port. Mid-run reset cannot matter.

Headline: mid-run resets count for ALLOWED only. SILENT is treated as not allowed (least favourable to GateTruth).
Sensitivity, reported but not the headline: SILENT treated as allowed.
Strict rate as in PREREGISTRATION_GATETRUTH.md: killed / (killed + survivors shown OBSERVABLE under allowed stimulus).
The synchronizer harness fix came after a result was seen, so the headline is given with and without it.
