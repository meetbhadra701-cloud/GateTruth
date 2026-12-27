# Author check of eight reset classes: 26 December 2026

An AI assistant first classified all 46 descriptions in one pass. On this date the author checked eight
of the 30 designs that have a reset input: the seven that could change the count, and `freq_divbyodd`
for consistency. The author did this already knowing the results, and how some of these designs would
move the count. The other 22 designs with a reset input were not re-checked.

`RESET_RULE.md` and the thresholds in `PREREGISTRATION_GATETRUTH.md` were not changed.

| Design | Class before | Author's class | Author's note |
|---|---|---|---|
| `RAM` | ALLOWED | ALLOWED | |
| `adder_pipe_64bit` | SILENT | SILENT | |
| `synchronizer` | ALLOWED | ALLOWED | |
| `freq_divbyfrac` | SILENT | SILENT | The line is port-list wording that never says what the clock or counters are set to, and it doesn't limit reset to power-up. |
| `multi_pipe_4bit` | ALLOWED | ALLOWED | |
| `sequence_detector` | ALLOWED | ALLOWED | The port is named `reset_n`, but the spec says "when reset is high". |
| `parallel2serial` | SILENT | SILENT | |
| `freq_divbyodd` | ALLOWED | **SILENT** | Changed. |

## Counts before and after

All 50 designs were run again with the documented `--reset-policy` command after the change.

| Count | Before | After |
|---|---|---|
| Classes: ALLOWED / SILENT / NO_RESET | 23 / 7 / 16 | 22 / 8 / 16 |
| Weak, mid-run reset counted for ALLOWED (headline) | 26/46, 56.5%, REVISE | 26/46, 56.5%, REVISE |
| Same, without the `synchronizer` port list | 25/46, 54.3%, REVISE | 25/46, 54.3%, REVISE |
| Same, without both hand-written port lists | 24/46, 52.2%, REVISE | 24/46, 52.2%, REVISE |
| Weak, SILENT also counted | 29/46, 63.0%, PASS | 29/46, 63.0%, PASS |
| Weak, no mid-run reset | 22/46, 47.8%, FAIL | 22/46, 47.8%, FAIL |
| Mutants killed in simulation | 427 | 427 |
| Survivors observable under the rule | 162 | 162 |
| Survivors proven equivalent (separate check, not re-run) | 90 | 90 |

In the per-design reports, the only difference is the class recorded for `freq_divbyodd`. It has no
observable survivor with or without mid-run reset, so its strict rate is 100% under either class.
