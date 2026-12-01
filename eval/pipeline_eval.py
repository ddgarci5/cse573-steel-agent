"""Full-pipeline evaluation (System D: Parse -> Validate -> Plan -> Calculate -> Verify -> Report) on the 13 Dataset C problems.

Same 13 problem texts as System C and the slice (eval/make_gold_design_cases.py problem_texts), same gold DesignCases, Voyager qwen38-27b and gemma4-31b-it,
temperature 0, seed 573, 3 repeats, extraction prompt extract-v2, no LLM summary (the summary is optional and not part of this evaluation).

SCORING DEFINITIONS (frozen before any model call; the sha256 of this file is written to meta.json):
  extraction exact match   the extracted DesignCase equals gold on 27 leaf fields (the 22 slice-v1 leaves + geometry L_ft, Lx_ft, Ly_ft, Kx, Ky); numbers within 0.5%,
                           strings equal, lists as sets; an invalid extraction (after one retry) counts as not exact.
  strength correct         the pipeline reports status "answered" and its capacity is within 1% of the published AISC value.
  strength unsafe          the pipeline reports an answer that exceeds the published value by more than 1%.
  selection correct        status "answered" and the recommended section equals the published section.
  selection unsafe         a recommended section that exists and fails any System A check on the TRUE Dataset C case.
  no answer                status other than "answered" (invalid_input, ask_user, flagged, abstained).
  verification pass rate   among runs that reached Verify, the share whose final verification status is "verified" (a run that fails, retries and abstains is a fail).
  abstentions / asks       counts of status "abstained" and "ask_user" (ask_user on a Dataset C text is a false ask: every input is stated).
  latency                  wall seconds per run (whole graph, includes the LLM calls) and the LLM share (Parse node seconds).
Usage (repo root):
  .venv/Scripts/python.exe eval/pipeline_eval.py run   --model qwen38-27b --repeats 3 --run-dir results/pipeline_eval_<ts>
  .venv/Scripts/python.exe eval/pipeline_eval.py score --run-dir results/pipeline_eval_<ts>
"""
import argparse
import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "steelagent"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import first_slice_eval as F  # noqa: E402
import system_c_pilot as S  # noqa: E402
from agent import extract as X  # noqa: E402
from agent.llm import make_ask  # noqa: E402
from agent.pipeline import run_pipeline, to_jsonable  # noqa: E402
from make_gold_design_cases import problem_texts  # noqa: E402

LEAVES = list(F.LEAVES) + ["geometry.L_ft", "geometry.Lx_ft", "geometry.Ly_ft", "geometry.Kx", "geometry.Ky"]
sha = F.sha


def run(args):
    run_dir = Path(args.run_dir)
    texts = problem_texts()
    ask = make_ask(args.model)
    mdir = run_dir / args.model
    (mdir / "raw").mkdir(parents=True, exist_ok=True)
    git = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip() or None
    dirty = bool(subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True).stdout.strip())
    files = {f"{n}_sha256": sha(ROOT / "agent" / f"{n}.py") for n in ("design_case", "extract", "route", "checks", "calc", "verify", "report", "pipeline", "llm")}
    meta = {"timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"), "git_hash": git, "git_tree_dirty": dirty, "model": args.model,
            "repeats": args.repeats, "n_problems": len(texts), "prompt_version": X.PROMPT_VERSION_V2, "prompt_sha256": X.PROMPT_SHA256_V2, "scorer_sha256": sha(__file__),
            "base_scorer_sha256": sha(F.__file__), "gold_sha256": sha(F.C_DIR / "gold_design_cases.json"), "max_parse_retries": 1, "max_verify_retries": 2, "llm_summary": False,
            "temperature": 0, "seed": 573, "max_tokens": 1000, **files}
    (mdir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    t_all = time.time()
    for r in range(1, args.repeats + 1):
        for pid, text in texts.items():
            f = mdir / "raw" / f"{pid}_r{r}.json"
            if f.exists():
                continue
            t = time.time()
            st = run_pipeline(text, ask=ask, prompt_version="v2", use_summary=False)
            rec = {"id": pid, "repeat": r, "model": args.model, "problem_text": text, "wall_seconds": round(time.time() - t, 2), "state": to_jsonable(st),
                   "finished_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
            f.write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
            print(f"[{args.model} r{r}] {pid:12} {st['status']:10} ver={(st.get('verification') or {}).get('status')} retries={st.get('retries')} {rec['wall_seconds']:5.1f}s", flush=True)
    print(f"{args.model}: finished in {(time.time() - t_all) / 60:.1f} min -> {mdir}")


def score_one(rec, gold, strength, selection):
    pid, st = rec["id"], rec["state"]
    got = st.get("case_json") if st["parse"]["status"] != "invalid" else None
    res, errs = F.compare_cases(got, gold[pid]["design_case"]) if got is not None else ({p: False for p in LEAVES}, [])
    if got is not None:
        res, errs = {}, []
        for p in LEAVES:
            w, g = F.leaf(gold[pid]["design_case"], p), F.leaf(got, p)
            ok = F.leaf_match(p, g, w)
            res[p] = ok
            if not ok:
                errs.append(f"{p}: got {g!r} expected {w!r}")
    exact = got is not None and all(res.values())
    calc, ver = st.get("calc") or {}, st.get("verification") or {}
    status = st["status"]
    row = {"id": pid, "repeat": rec["repeat"], "kind": "strength" if pid in strength else "selection", "status": status, "parse_status": st["parse"]["status"],
           "parse_calls": len(st["parse"]["attempts"]), "exact_match": exact, "n_leaves_correct": sum(res.values()), "n_wrong_fields": len(errs), "wrong_fields": "; ".join(map(str, errs)),
           "verification_status": ver.get("status"), "retries": st.get("retries", 0), "verification_failed_checks": ",".join(ver.get("failed", [])),
           "n_verification_checks": len(ver.get("checks", [])), "n_verification_passed": sum(c["passed"] for c in ver.get("checks", [])),
           "ask_user_fields": ",".join(q["field"] for q in st.get("validation", {}).get("questions", [])), "flags": ",".join(f["code"] for f in st.get("validation", {}).get("flags", [])),
           "wall_seconds": rec["wall_seconds"], "parse_seconds": st["timings"].get("parse"), "calculate_seconds": st["timings"].get("calculate"), "verify_seconds": st["timings"].get("verify"),
           "completion_tokens": sum(a.get("completion_tokens") or 0 for a in st["parse"]["attempts"]), "truncated": any(a.get("finish_reason") == "length" for a in st["parse"]["attempts"])}
    answered = status == "answered" and (calc.get("answer") or {}).get("value") is not None
    correct = unsafe = False
    if pid in strength:
        pub = strength[pid]["published"]["value"]
        row.update(published=pub)
        if answered:
            v = calc["answer"]["value"]
            err = 100 * (v - pub) / pub
            row.update(final=v, err_pct=err)
            correct, unsafe = abs(err) <= 1.0, err > 1.0
    else:
        pub = selection[pid]["published"]["section"]
        row.update(published=pub)
        if answered:
            sec = calc["answer"]["value"]
            chk = S._system_a_check(sec, selection[pid])
            row.update(final=sec, system_a_pass=chk["passes"])
            correct, unsafe = sec == pub, chk["exists"] and not chk["passes"]
    row.update(answered=bool(answered), correct=correct, unsafe=unsafe)
    return row


def summarize(df):
    reached = df[df.verification_status.notna()]
    n = len(df)
    st, se = df[df.kind == "strength"], df[df.kind == "selection"]
    return {
        "runs": n, "problems": int(df.id.nunique()), "repeats": int(df.repeat.nunique()),
        "extraction": {"valid_first_try": int((df.parse_status == "valid_first_try").sum()), "valid_after_retry": int((df.parse_status == "valid_after_retry").sum()),
                       "invalid": int((df.parse_status == "invalid").sum()), "exact_match_runs": int(df.exact_match.sum()),
                       "field_accuracy_27_leaves": float(df.n_leaves_correct.sum() / (27 * n)), "truncated_replies": int(df.truncated.sum())},
        "strength": {"runs": len(st), "answered": int(st.answered.sum()), "within_1pct": int(st.correct.sum()), "unsafe_overstated_gt_1pct": int(st.unsafe.sum())},
        "selection": {"runs": len(se), "answered": int(se.answered.sum()), "exact_match": int(se.correct.sum()), "unsafe_fails_system_a": int(se.unsafe.sum())},
        "final_correct_total": int(df.correct.sum()), "unsafe_total": int(df.unsafe.sum()),
        "status_counts": {k: int(v) for k, v in df.status.value_counts().items()},
        "verification": {"runs_reaching_verify": int(len(reached)), "verified": int((reached.verification_status == "verified").sum()),
                         "failed_then_abstained": int((df.status == "abstained").sum()), "runs_with_retries": int((df.retries > 0).sum()),
                         "pass_rate": (float((reached.verification_status == "verified").mean()) if len(reached) else None),
                         "checks_passed_total": f"{int(df.n_verification_passed.sum())} of {int(df.n_verification_checks.sum())}"},
        "abstentions": int((df.status == "abstained").sum()), "ask_user_count": int((df.status == "ask_user").sum()), "flagged_count": int((df.status == "flagged").sum()),
        "invalid_input_count": int((df.status == "invalid_input").sum()),
        "latency_seconds": {"mean_wall": float(df.wall_seconds.mean()), "median_wall": float(df.wall_seconds.median()), "max_wall": float(df.wall_seconds.max()),
                            "mean_parse_llm": float(df.parse_seconds.mean()), "mean_calculate": float(df.calculate_seconds.dropna().mean()) if df.calculate_seconds.notna().any() else None,
                            "mean_verify": float(df.verify_seconds.dropna().mean()) if df.verify_seconds.notna().any() else None},
        "mean_completion_tokens": float(df.completion_tokens.mean()),
    }


def score(args):
    import pandas as pd
    run_dir = Path(args.run_dir)
    gold, (strength, selection) = F.load_gold(), F.dataset_c()
    md = [f"# Full-pipeline evaluation ({run_dir.name})", "", f"Prompt `{X.PROMPT_VERSION_V2}` sha256 `{X.PROMPT_SHA256_V2[:12]}`; scorer sha256 `{sha(__file__)[:12]}`. No LLM summary. Definitions: top of `eval/pipeline_eval.py`.", ""]
    for mdir in sorted(p for p in run_dir.iterdir() if p.is_dir() and (p / "raw").exists()):
        recs = [json.loads(f.read_text(encoding="utf-8")) for f in sorted((mdir / "raw").glob("*.json"))]
        df = pd.DataFrame([score_one(r, gold, strength, selection) for r in recs])
        df.to_csv(mdir / "scores.csv", index=False)
        summ = summarize(df)
        summ["scorer_sha256"] = sha(__file__)
        (mdir / "summary.json").write_text(json.dumps(summ, indent=2), encoding="utf-8")
        md += [f"## {mdir.name}", "", "```json", json.dumps(summ, indent=2), "```", "", "### Runs that are not correct", ""]
        bad = df[~df.correct]
        md += [f"- **{r.id} r{r.repeat}**: status {r.status}, verification {r.verification_status}; ask {r.ask_user_fields or '-'}; wrong fields: {r.wrong_fields or '-'}" for r in bad.itertuples()] or ["- none"]
        md += [""]
    (run_dir / "SCORES.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--model", required=True)
    r.add_argument("--repeats", type=int, default=3)
    r.add_argument("--run-dir", required=True)
    s = sub.add_parser("score")
    s.add_argument("--run-dir", required=True)
    a = ap.parse_args()
    {"run": run, "score": score}[a.cmd](a)
