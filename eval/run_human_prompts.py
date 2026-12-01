"""Run the full pipeline on the human-written prompts in datasets/D_instructions/human_test/dylan_prompts.csv and score them.

The CSV is filled by a person (never by an LLM, never copied text; see WRITER_GUIDE.md). Columns:
  id                 unique id, e.g. D01
  prompt_text        the problem, in the writer's own words
  expected_behavior  extract | ask_user | out_of_scope
  notes              free text (what makes the prompt hard, source type, ...)
  gold_case_json     (extract rows) the DesignCase JSON the writer expects, e.g. {"member_type":"compression","task":"select_lightest","demands":{"Pu_kip":420},
                     "geometry":{"Lx_ft":14,"Ly_ft":10,"Kx":1.0,"Ky":1.0}}  -- the solver is run on THIS case to get the reference answer.
Scoring (per row):
  behavior_correct   the pipeline's behavior equals expected_behavior: status answered -> extract, ask_user -> ask_user, flagged -> out_of_scope.
                     invalid_input, abstained or an error count as wrong (reported separately).
  answer_matches     (extract rows with a gold case) capacity within 1% of the solver run on the gold inputs, or the same recommended section.
  unsafe             the pipeline's capacity exceeds the gold-solver capacity by more than 1%, or its recommended section fails a check on the gold case.
  extraction_exact   all 27 DesignCase leaf fields equal the gold case (numbers within 0.5%).
Everything is saved under results/human_test_runs/<timestamp>/ with the CSV's sha256, git hash and prompt hash. Voyager only; temperature 0.

Usage (repo root):
  .venv/Scripts/python.exe eval/run_human_prompts.py --model qwen38-27b [--repeats 1] [--csv path]
"""
import argparse
import csv
import datetime
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "steelagent"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent import extract as X  # noqa: E402
from agent.design_case import DesignCase  # noqa: E402
from agent.llm import LLMUnavailable, make_ask  # noqa: E402
from agent.pipeline import run_pipeline, to_jsonable  # noqa: E402
import first_slice_eval as F  # noqa: E402

CSV_PATH = ROOT / "datasets" / "D_instructions" / "human_test" / "dylan_prompts.csv"
LEAVES = list(F.LEAVES) + ["geometry.L_ft", "geometry.Lx_ft", "geometry.Ly_ft", "geometry.Kx", "geometry.Ky"]
BEHAVIOR_OF_STATUS = {"answered": "extract", "ask_user": "ask_user", "flagged": "out_of_scope"}


def read_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = [r for r in csv.DictReader(fh) if (r.get("prompt_text") or "").strip()]
    errs, seen = [], set()
    for r in rows:
        i = (r.get("id") or "").strip()
        if not i or i in seen:
            errs.append(f"row id {i!r} is empty or duplicated")
        seen.add(i)
        if (r.get("expected_behavior") or "").strip() not in ("extract", "ask_user", "out_of_scope"):
            errs.append(f"{i}: expected_behavior must be extract, ask_user or out_of_scope")
        g = (r.get("gold_case_json") or "").strip()
        if g:
            try:
                DesignCase.model_validate(json.loads(g))
            except Exception as e:
                errs.append(f"{i}: gold_case_json is not a valid DesignCase ({str(e)[:120]})")
    return rows, errs


def final_value(st):
    a = (st.get("calc") or {}).get("answer") or {}
    return a.get("value")


def score_row(row, st, gold_state):
    exp = row["expected_behavior"].strip()
    actual = BEHAVIOR_OF_STATUS.get(st["status"], st["status"])
    out = {"id": row["id"], "expected_behavior": exp, "actual_behavior": actual, "status": st["status"], "behavior_correct": actual == exp,
           "verification_status": (st.get("verification") or {}).get("status"), "ask_fields": ",".join(q["field"] for q in st.get("validation", {}).get("questions", [])),
           "flags": ",".join(f["code"] for f in st.get("validation", {}).get("flags", [])), "answer": final_value(st), "gold_answer": None, "answer_matches": None,
           "unsafe": False, "extraction_exact": None, "wrong_fields": ""}
    if exp == "extract" and gold_state is not None:
        gv = final_value(gold_state)
        out["gold_answer"] = gv
        out["gold_status"] = gold_state["status"]
        v = out["answer"]
        if v is not None and gv is not None:
            if isinstance(gv, str):
                out["answer_matches"] = v == gv
                if v != gv and v:     # a different section is unsafe only if it fails a check on the gold case
                    from agent.verify import indep_checks
                    gcase = DesignCase.model_validate(gold_state["case_json"])
                    c = indep_checks(gcase, v)
                    out["unsafe"] = bool(c) and max(x[2] for x in c.values()) > 1.0
            else:
                out["answer_matches"] = abs(v - gv) <= 0.01 * abs(gv)
                out["unsafe"] = v > gv * 1.01
        else:
            out["answer_matches"] = False
        got = st.get("case_json") if st["parse"]["status"] != "invalid" else None
        if got is not None:
            gold_json = gold_state["case_json"]
            wrong = [f"{p}: got {F.leaf(got, p)!r} expected {F.leaf(gold_json, p)!r}" for p in LEAVES if not F.leaf_match(p, F.leaf(got, p), F.leaf(gold_json, p))]
            out["extraction_exact"], out["wrong_fields"] = not wrong, "; ".join(wrong)
        else:
            out["extraction_exact"] = False
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen38-27b")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--csv", default=str(CSV_PATH))
    ap.add_argument("--out-dir", default=None)
    a = ap.parse_args()
    rows, errs = read_rows(a.csv)
    if errs:
        sys.exit("CSV problems:\n- " + "\n- ".join(errs))
    if not rows:
        sys.exit(f"{a.csv} has no prompt rows yet (it is filled by hand); nothing to run.")
    ask = make_ask(a.model, retries=3, timeout=300)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(a.out_dir or ROOT / "results" / "human_test_runs" / stamp)
    (out_dir / "raw").mkdir(parents=True, exist_ok=True)
    git = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip() or None
    meta = {"timestamp_utc": stamp, "git_hash": git, "model": a.model, "repeats": a.repeats, "n_rows": len(rows), "csv": Path(a.csv).name,
            "csv_sha256": hashlib.sha256(Path(a.csv).read_bytes()).hexdigest(), "prompt_version": X.PROMPT_VERSION_V2, "prompt_sha256": X.PROMPT_SHA256_V2,
            "scorer_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), "temperature": 0, "seed": 573}
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    scores = []
    for row in rows:
        g = (row.get("gold_case_json") or "").strip()
        gold_state = run_pipeline(case_input=json.loads(g)) if g and row["expected_behavior"].strip() == "extract" else None
        for r in range(1, a.repeats + 1):
            t = time.time()
            try:
                st = run_pipeline(row["prompt_text"], ask=ask, prompt_version="v2")
                err = None
            except LLMUnavailable as e:
                st, err = None, str(e)
            if st is None:
                scores.append({"id": row["id"], "repeat": r, "expected_behavior": row["expected_behavior"], "actual_behavior": "error", "status": "llm_unavailable",
                               "behavior_correct": False, "error": err})
                continue
            sc = score_row(row, st, gold_state)
            sc.update(repeat=r, seconds=round(time.time() - t, 2))
            scores.append(sc)
            (out_dir / "raw" / f"{row['id']}_r{r}.json").write_text(json.dumps({"row": row, "state": to_jsonable(st), "score": sc}, indent=2, default=str), encoding="utf-8")
            print(f"{row['id']} r{r}: expected {sc['expected_behavior']}, got {sc['actual_behavior']} ({'OK' if sc['behavior_correct'] else 'WRONG'})"
                  + (f"; answer matches gold: {sc['answer_matches']}" if sc["answer_matches"] is not None else ""), flush=True)
    import pandas as pd
    df = pd.DataFrame(scores)
    df.to_csv(out_dir / "scores.csv", index=False)
    ex = df[(df.expected_behavior == "extract") & df["answer_matches"].notna()] if "answer_matches" in df else df.iloc[0:0]
    summ = {"runs": int(len(df)), "rows": int(df.id.nunique()), "behavior_correct": int(df.behavior_correct.sum()),
            "by_expected": {k: {"runs": int(len(g)), "correct": int(g.behavior_correct.sum())} for k, g in df.groupby("expected_behavior")},
            "actual_behavior_counts": {k: int(v) for k, v in df.actual_behavior.value_counts().items()},
            "extract_rows_with_gold": int(len(ex)), "answer_matches_gold_solver": int((ex.answer_matches == True).sum()) if len(ex) else 0,  # noqa: E712
            "extraction_exact": int((ex.extraction_exact == True).sum()) if len(ex) else 0,  # noqa: E712
            "unsafe": int(df["unsafe"].fillna(False).sum()) if "unsafe" in df else 0}
    (out_dir / "summary.json").write_text(json.dumps(summ, indent=2), encoding="utf-8")
    (out_dir / "SCORES.md").write_text("# Human-written prompts\n\n```json\n" + json.dumps(summ, indent=2) + "\n```\n\nPer-row results: scores.csv\n", encoding="utf-8")
    print(json.dumps(summ, indent=2))


if __name__ == "__main__":
    main()
