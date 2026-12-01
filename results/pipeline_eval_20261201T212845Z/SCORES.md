# Full-pipeline evaluation (pipeline_eval_20261201T212845Z)

Prompt `extract-v2` sha256 `b4842f3556c3`; scorer sha256 `b7855070569a`. No LLM summary. Definitions: top of `eval/pipeline_eval.py`.

## gemma4-31b-it

```json
{
  "runs": 39,
  "problems": 13,
  "repeats": 3,
  "extraction": {
    "valid_first_try": 39,
    "valid_after_retry": 0,
    "invalid": 0,
    "exact_match_runs": 39,
    "field_accuracy_27_leaves": 1.0,
    "truncated_replies": 0
  },
  "strength": {
    "runs": 27,
    "answered": 27,
    "within_1pct": 27,
    "unsafe_overstated_gt_1pct": 0
  },
  "selection": {
    "runs": 12,
    "answered": 12,
    "exact_match": 12,
    "unsafe_fails_system_a": 0
  },
  "final_correct_total": 39,
  "unsafe_total": 0,
  "status_counts": {
    "answered": 39
  },
  "verification": {
    "runs_reaching_verify": 39,
    "verified": 39,
    "failed_then_abstained": 0,
    "runs_with_retries": 0,
    "pass_rate": 1.0,
    "checks_passed_total": "246 of 246"
  },
  "abstentions": 0,
  "ask_user_count": 0,
  "flagged_count": 0,
  "invalid_input_count": 0,
  "latency_seconds": {
    "mean_wall": 8.130256410256411,
    "median_wall": 7.4,
    "max_wall": 11.69,
    "mean_parse_llm": 8.034692307692307,
    "mean_calculate": 0.014846153846153847,
    "mean_verify": 0.008461538461538461
  },
  "mean_completion_tokens": 326.15384615384613,
  "scorer_sha256": "b7855070569a8d4b7a3a41596a40fe3af067b25d76320fe140a1a9a5fdc9be01"
}
```

### Runs that are not correct

- none

## qwen38-27b

```json
{
  "runs": 39,
  "problems": 13,
  "repeats": 3,
  "extraction": {
    "valid_first_try": 39,
    "valid_after_retry": 0,
    "invalid": 0,
    "exact_match_runs": 39,
    "field_accuracy_27_leaves": 1.0,
    "truncated_replies": 0
  },
  "strength": {
    "runs": 27,
    "answered": 27,
    "within_1pct": 27,
    "unsafe_overstated_gt_1pct": 0
  },
  "selection": {
    "runs": 12,
    "answered": 12,
    "exact_match": 12,
    "unsafe_fails_system_a": 0
  },
  "final_correct_total": 39,
  "unsafe_total": 0,
  "status_counts": {
    "answered": 39
  },
  "verification": {
    "runs_reaching_verify": 39,
    "verified": 39,
    "failed_then_abstained": 0,
    "runs_with_retries": 0,
    "pass_rate": 1.0,
    "checks_passed_total": "246 of 246"
  },
  "abstentions": 0,
  "ask_user_count": 0,
  "flagged_count": 0,
  "invalid_input_count": 0,
  "latency_seconds": {
    "mean_wall": 17.493589743589748,
    "median_wall": 14.47,
    "max_wall": 43.67,
    "mean_parse_llm": 17.394641025641025,
    "mean_calculate": 0.017512820512820514,
    "mean_verify": 0.008487179487179489
  },
  "mean_completion_tokens": 306.0769230769231,
  "scorer_sha256": "b7855070569a8d4b7a3a41596a40fe3af067b25d76320fe140a1a9a5fdc9be01"
}
```

### Runs that are not correct

- none

