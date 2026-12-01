"""eval/run_human_prompts.py: CSV validation and per-row scoring (no LLM: the pipeline state is produced with run_pipeline(case_input=...))."""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "eval"))

import run_human_prompts as H  # noqa: E402
from agent.pipeline import run_pipeline, to_jsonable  # noqa: E402

COLUMN = {"member_type": "compression", "task": "select_lightest", "demands": {"Pu_kip": 420}, "geometry": {"Lx_ft": 14, "Ly_ft": 10, "Kx": 1.0, "Ky": 1.0}}


def write(tmp, rows):
    p = tmp / "p.csv"
    with open(p, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "prompt_text", "expected_behavior", "notes", "gold_case_json"])
        w.writeheader()
        w.writerows(rows)
    return p


def test_the_shipped_csv_has_the_columns_and_valid_rows():
    rows, errs = H.read_rows(H.CSV_PATH)
    assert errs == [] and list(rows[0].keys()) == ["id", "prompt_text", "expected_behavior", "notes", "gold_case_json"]
    assert all(r["expected_behavior"] in ("extract", "ask_user", "out_of_scope") for r in rows)


def test_read_rows_validates_behavior_ids_and_gold(tmp_path):
    rows, errs = H.read_rows(write(tmp_path, [
        {"id": "D1", "prompt_text": "x", "expected_behavior": "maybe", "notes": "", "gold_case_json": ""},
        {"id": "D1", "prompt_text": "y", "expected_behavior": "extract", "notes": "", "gold_case_json": "{\"member_type\": \"nonsense\"}"}]))
    assert len(rows) == 2 and any("expected_behavior" in e for e in errs) and any("duplicated" in e for e in errs) and any("gold_case_json" in e for e in errs)


def test_scoring_extract_ask_and_unsafe():
    gold = run_pipeline(case_input=COLUMN)
    gold_state = to_jsonable(gold)
    row = {"id": "D1", "expected_behavior": "extract"}
    same = to_jsonable(run_pipeline(case_input=COLUMN))
    s = H.score_row(row, same, gold_state)
    assert s["behavior_correct"] and s["answer_matches"] and s["extraction_exact"] and not s["unsafe"]
    # the model "extracted" Ky = 0.5 instead of 1.0: a lighter column that fails on the gold inputs -> wrong answer and unsafe
    wrong = to_jsonable(run_pipeline(case_input={**COLUMN, "geometry": {"Lx_ft": 14, "Ly_ft": 10, "Kx": 1.0, "Ky": 0.5}}))
    s2 = H.score_row(row, wrong, gold_state)
    assert s2["behavior_correct"] and not s2["answer_matches"] and s2["unsafe"] and "geometry.Ky" in s2["wrong_fields"]
    ask = to_jsonable(run_pipeline(case_input={**COLUMN, "geometry": {"Lx_ft": 14, "Ly_ft": 10}, "missing_fields": ["Kx", "Ky"]}))
    assert H.score_row({"id": "D2", "expected_behavior": "ask_user"}, ask, None)["behavior_correct"]
    assert not H.score_row({"id": "D3", "expected_behavior": "extract"}, ask, gold_state)["behavior_correct"]
