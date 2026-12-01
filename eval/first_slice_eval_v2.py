"""First agent slice, v2: same 13 problems, same scorer, DesignCase v2 (L, Lx, Ly, Kx, Ky) and prompt extract-v2.

Reuses eval/first_slice_eval.py (the frozen v1 scorer; not modified) and changes only what v2 changes:
  * the extraction prompt is extract-v2 (agent/extract.py PROMPT_V2);
  * the scored leaf list is the 22 v1 leaves + 5 new geometry leaves (L_ft, Lx_ft, Ly_ft, Kx, Ky); gold is null for all five in the 13 problems,
    because every Dataset C text states an effective length directly. A model that invents L or K therefore loses a leaf (a 'spurious' field);
  * every summary is reported twice: with the 22 v1 leaves (exactly the v1 definition, for the side-by-side) and with all 27 v2 leaves.
v1 results (results/first_slice_20261113T045951Z) are not touched. Voyager only (qwen38-27b, gemma4-31b-it), temperature 0, seed 573.

Usage (repo root):
  .venv/Scripts/python.exe eval/first_slice_eval_v2.py run   --model qwen38-27b --repeats 3 --run-dir results/first_slice_v2_<ts>
  .venv/Scripts/python.exe eval/first_slice_eval_v2.py score --run-dir results/first_slice_v2_<ts>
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import first_slice_eval as F  # noqa: E402
from agent import extract as X  # noqa: E402
from agent.route import route  # noqa: E402
from make_gold_design_cases import problem_texts  # noqa: E402

V1_LEAVES = list(F.LEAVES)
NEW_LEAVES = ["geometry.L_ft", "geometry.Lx_ft", "geometry.Ly_ft", "geometry.Kx", "geometry.Ky"]
V1_DIR = ROOT / "results" / "first_slice_20261113T045951Z"
sha = F.sha


def run(args):
    run_dir = Path(args.run_dir)
    ctrl = F.gold_control()
    bad = {k: v for k, v in ctrl.items() if not (v["direct_ok"] and v["route_ok"] and v["route_equals_direct"])}
    if bad:
        sys.exit(f"gold control failed; not calling any model: {json.dumps(bad, indent=1, default=str)}")
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "gold_control.json").write_text(json.dumps(ctrl, indent=2, default=str), encoding="utf-8")
    texts = problem_texts()
    ask, meta_extra = F.make_ask(args.model)
    mdir = run_dir / args.model
    (mdir / "raw").mkdir(parents=True, exist_ok=True)
    git = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip() or None
    dirty = bool(subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True).stdout.strip())
    meta = {"timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"), "git_hash": git, "git_tree_dirty": dirty,
            "model": args.model, "repeats": args.repeats, "n_problems": len(texts), "prompt_version": X.PROMPT_VERSION_V2, "prompt_sha256": X.PROMPT_SHA256_V2,
            "scorer_sha256": sha(__file__), "base_scorer_sha256": sha(F.__file__), "design_case_sha256": sha(ROOT / "agent" / "design_case.py"),
            "extract_sha256": sha(ROOT / "agent" / "extract.py"), "route_sha256": sha(ROOT / "agent" / "route.py"),
            "gold_sha256": sha(F.C_DIR / "gold_design_cases.json"), "max_retries": 1, "tools": None, "retrieval": None, **meta_extra}
    (mdir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    t_all = time.time()
    for r in range(1, args.repeats + 1):
        for pid, text in texts.items():
            f = mdir / "raw" / f"{pid}_r{r}.json"
            if f.exists():
                continue
            t = time.time()
            res = X.extract(text, pid, ask, version="v2")
            case = res["case"]
            rt = route(case) if case is not None else None
            rec = {"id": pid, "repeat": r, "model": args.model, "problem_text": text, "status": res["status"],
                   "case": case.model_dump(mode="json") if case else None, "route": rt, "attempts": res["attempts"],
                   "wall_seconds": round(time.time() - t, 1), "finished_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}
            f.write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
            print(f"[{args.model} r{r}] {pid:12} {res['status']:18} route={(rt or {}).get('status')} {rec['wall_seconds']:5.1f}s", flush=True)
    print(f"{args.model}: finished in {(time.time() - t_all) / 60:.1f} min -> {mdir}")


def score(args):
    import pandas as pd
    run_dir = Path(args.run_dir)
    gold = F.load_gold()
    strength, selection = F.dataset_c()
    ctrl = json.loads((run_dir / "gold_control.json").read_text(encoding="utf-8"))
    md = [f"# First agent slice v2: scores ({run_dir.name})", "",
          f"Prompt `{X.PROMPT_VERSION_V2}` sha256 `{X.PROMPT_SHA256_V2[:12]}`; scorer `{sha(__file__)[:12]}` on top of the frozen v1 scorer `{sha(F.__file__)[:12]}`.",
          "Two summaries per model: **v1 leaves** (22, exactly the v1 definition) and **v2 leaves** (27 = 22 + L_ft, Lx_ft, Ly_ft, Kx, Ky; gold null for the five new ones).", ""]
    out = {}
    for mdir in sorted(p for p in run_dir.iterdir() if p.is_dir() and (p / "raw").exists()):
        model = mdir.name
        recs = [json.loads(f.read_text(encoding="utf-8")) for f in sorted((mdir / "raw").glob("*.json"))]
        res = {}
        for tag, leaves in (("v1_leaves", V1_LEAVES), ("v2_leaves", V1_LEAVES + NEW_LEAVES)):
            F.LEAVES = leaves
            df = pd.DataFrame([F.score_run(r, gold, strength, selection, ctrl) for r in recs])
            summ = F.summarize_model(df, mdir, ctrl)
            summ["mean_wall_seconds"] = float(sum(r["wall_seconds"] for r in recs) / len(recs))
            res[tag] = (df, summ)
            df.to_csv(mdir / f"scores_{tag}.csv", index=False)
            (mdir / f"summary_{tag}.json").write_text(json.dumps(summ, indent=2), encoding="utf-8")
            df[df.n_wrong_fields > 0][["id", "repeat", "extraction_status", "n_wrong_fields", "wrong_fields", "first_attempt_error"]].to_csv(mdir / f"field_errors_{tag}.csv", index=False)
            df[~df.correct].reindex(columns=["id", "repeat", "kind", "outcome", "published", "final", "err_pct", "error_class", "route_status", "missing", "flag_codes", "wrong_fields"]).to_csv(mdir / f"error_trace_{tag}.csv", index=False)
        F.LEAVES = V1_LEAVES
        out[model] = res
        v1 = json.loads((V1_DIR / model / "summary.json").read_text(encoding="utf-8"))
        s1, s2 = res["v1_leaves"][1], res["v2_leaves"][1]

        def row(name, f):
            return f"| {name} | {f(v1)} | {f(s1)} | {f(s2)} |"
        md += [f"## {model}", "", "| Metric (39 runs) | v1 (saved, 22 leaves) | v2 prompt, 22 v1 leaves | v2 prompt, 27 leaves |", "|---|---|---|---|",
               row("Valid first try / after retry / invalid", lambda s: f"{s['validity']['valid_first_try']} / {s['validity']['valid_after_retry']} / {s['validity']['invalid']}"),
               row("Exact-match DesignCases", lambda s: f"{s['extraction']['exact_match_runs']} of {s['runs']}"),
               row("Field accuracy, all runs", lambda s: f"{s['extraction']['field_accuracy_all_runs']:.4f}"),
               row("Field micro F1 (all runs)", lambda s: f"{s['extraction']['field_micro_f1_all']:.4f}"),
               row("Strength within 1% of AISC", lambda s: f"{s['strength']['within_1pct']} of {s['strength']['runs']}"),
               row("Selection exact match", lambda s: f"{s['selection']['exact_match']} of {s['selection']['runs']}"),
               row("Selection no answer", lambda s: f"{s['selection']['no_answer']} of {s['selection']['runs']}"),
               row("Unsafe outputs", lambda s: f"{s['unsafe_total']}"),
               row("Error trace of non-correct runs", lambda s: json.dumps(s["error_trace_of_runs_not_correct"])),
               row("Mean wall seconds per run", lambda s: f"{s['mean_wall_seconds']:.1f}"), ""]
        for tag in ("v2_leaves",):
            df = res[tag][0]
            ferr = df[df.n_wrong_fields > 0]
            md += [f"### {model}: every run with a wrong or missing field (27 leaves)", ""]
            md += [f"- **{r.id} r{r.repeat}** ({r.extraction_status}): {r.wrong_fields or r.first_attempt_error}" for r in ferr.itertuples()] or ["- none"]
            md += ["", f"### {model}: runs that are not correct", ""]
            md += [f"- **{r.id} r{r.repeat}**: {r.outcome}, {r.error_class}; final={getattr(r, 'final', None)!r} published={r.published!r}" for r in df[~df.correct].itertuples()] or ["- none"]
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
