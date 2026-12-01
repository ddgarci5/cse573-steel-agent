# First agent slice v2: scores (first_slice_v2_20261201T211350Z)

Prompt `extract-v2` sha256 `b4842f3556c3`; scorer `33aaa284f9a7` on top of the frozen v1 scorer `cc06b06bdda4`.
Two summaries per model: **v1 leaves** (22, exactly the v1 definition) and **v2 leaves** (27 = 22 + L_ft, Lx_ft, Ly_ft, Kx, Ky; gold null for the five new ones).

## gemma4-31b-it

| Metric (39 runs) | v1 (saved, 22 leaves) | v2 prompt, 22 v1 leaves | v2 prompt, 27 leaves |
|---|---|---|---|
| Valid first try / after retry / invalid | 39 / 0 / 0 | 39 / 0 / 0 | 39 / 0 / 0 |
| Exact-match DesignCases | 36 of 39 | 39 of 39 | 39 of 39 |
| Field accuracy, all runs | 0.9965 | 1.0000 | 1.0000 |
| Field micro F1 (all runs) | 0.9922 | 1.0000 | 1.0000 |
| Strength within 1% of AISC | 27 of 27 | 27 of 27 | 27 of 27 |
| Selection exact match | 9 of 12 | 12 of 12 | 12 of 12 |
| Selection no answer | 3 of 12 | 0 of 12 | 0 of 12 |
| Unsafe outputs | 0 | 0 | 0 |
| Error trace of non-correct runs | {"extraction error": 3} | {} | {} |
| Mean wall seconds per run | 9.7 | 8.5 | 8.5 |

### gemma4-31b-it: every run with a wrong or missing field (27 leaves)

- none

### gemma4-31b-it: runs that are not correct

- none

## qwen38-27b

| Metric (39 runs) | v1 (saved, 22 leaves) | v2 prompt, 22 v1 leaves | v2 prompt, 27 leaves |
|---|---|---|---|
| Valid first try / after retry / invalid | 39 / 0 / 0 | 39 / 0 / 0 | 39 / 0 / 0 |
| Exact-match DesignCases | 39 of 39 | 39 of 39 | 39 of 39 |
| Field accuracy, all runs | 1.0000 | 1.0000 | 1.0000 |
| Field micro F1 (all runs) | 1.0000 | 1.0000 | 1.0000 |
| Strength within 1% of AISC | 27 of 27 | 27 of 27 | 27 of 27 |
| Selection exact match | 12 of 12 | 12 of 12 | 12 of 12 |
| Selection no answer | 0 of 12 | 0 of 12 | 0 of 12 |
| Unsafe outputs | 0 | 0 | 0 |
| Error trace of non-correct runs | {} | {} | {} |
| Mean wall seconds per run | 7.1 | 22.0 | 22.0 |

### qwen38-27b: every run with a wrong or missing field (27 leaves)

- none

### qwen38-27b: runs that are not correct

- none

