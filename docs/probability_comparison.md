# Probability Comparison — 30 s, 1 dummy, HP=1e9

Runs: 10,000 · seed: 20261129 · enemy: DEF 500 / RES 30 · both operators at E2 90 / P6 / trust 100% / no module / M3.

| Operator | Theoretical max (all procs) | Mean | Sample max | Sample min | Guaranteed min (no procs / pity) | 0.1% upper tail | 1% upper tail | P50 | 99% upper tail | Elemental burst |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Eyjafjalla S3 | 44,933.616 | 44,933.616 | 44,933.616 | 44,933.616 | 44,933.616 | 44,933.616 | 44,933.616 | 44,933.616 | 44,933.616 | 0 |
| Goldenglow S3 | 195,409.843 | 59,031.861 | 70,869.427 | 50,112.691 | 45,961.344 | 68,793.754 | 66,718.080 | 58,415.386 | 52,188.365 | 0 |

## Logos S3 (secondary reference)

Runs: 10,000 · 30 s · same enemy.

| Metric | Value |
|---|---:|
| Theoretical max (all extra hits) | 84,068.160 |
| Mean | 63,987.400 |
| Sample max | 76,984.000 |
| Sample min | 52,189.440 |
| Guaranteed min (no extra hits) | 50,418.400 |
| 0.1% upper tail | 76,984.000 |
| 1% upper tail | 73,441.920 |
| P50 | 64,586.720 |
| 99% upper tail | 55,731.520 |
| Average talent-1 procs | 7.66 |

## Logos S3 with Δ3 — elemental burst reference

Single-seed 30 s run, E2 90 / P6 / trust 100% / module Δ3 / warm start, DEF 500 / RES 30 / HP 1e9:

| Metric | Value |
|---|---:|
| Total damage | 100,992.000 |
| Arts damage | 72,228.000 |
| Elemental damage (all) | 28,764.000 |
| Elemental burst DoT | 14,400.000 |
| Talent-1 procs | 10 |
| `talent_element` hits | 7 |

`elemental burst DoT` is the 800/s × 15s necrosis burst damage only; `talent_element` is the Δ-module bonus hit during a burst.

## Tail convention

`x% upper tail` means “only x% of runs are above this value”:
- 0.1% upper tail = P99.9
- 1% upper tail = P99
- 99% upper tail = P1

The UI slider maps `p` to `quantile(1 - p/100)`; default 50% is the median.

## Key probability findings

- **Logos talent 1**: independent 40% check per attacked target, no pity. S3 multi-target checks each target. Y module repeats the talent twice independently; Δ module raises the chance to 50%/60%.
- **Logos talent 2**: deterministic on hit, not probabilistic. 5 s refresh, applies to the current hit; -10 RES and +165 flat arts damage.
- **Goldenglow talent 1**: real pity, not flat 10%. `p(n)=min(1, 0.015n)`, n=1..39; n=40 is guaranteed. Per-drone independent. Expected cycle = 9.912289 attacks; macro rate = 10.0885%.
- **Goldenglow self-destruct**: additional damage after the normal drone hit; does not reset the 20%→110% trait ramp; resets only the self-destruct pity stack to 1.

## Files

- `formulas.md` — full mechanics and Monte Carlo methodology.
- `calculator.py` — `--monte-carlo`, `--compare`, `--runs`, `--threshold`.
- `app.py` — dependency-free UI; sidebar slider is the target probability threshold.
