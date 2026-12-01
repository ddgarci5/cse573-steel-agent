"""Record the four demo presets (full pipeline runs through the live model) into results/demo_runs/ so the app's Replay mode works without a network.

    .venv/Scripts/python.exe app/record_presets.py [--model qwen38-27b] [--summary]

Each file holds the problem text, model, git hash and the complete pipeline state (parse attempts, validation, plan, calculation, verification, report).
"""
import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "steelagent"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent.llm import make_ask  # noqa: E402
from agent.pipeline import run_pipeline, to_jsonable  # noqa: E402

PRESETS = {
    "preset_1_column": "Select an ASTM A992 W-shape column for Pu = 420 kips, Lx = 14 ft, Ly = 10 ft, Kx = Ky = 1.0.",
    "preset_2_beam_F4": "Lightest beam, Mu = 468 kip-ft, continuously braced, Ix of at least 1260 in^4 for deflection. Select the lightest W-shape that satisfies every required strength check.",
    "preset_3_tension_missing_An_U": "A W8x21 rolled W-shape is used as a tension member. What is the LRFD design tensile strength for rupture on the effective net area, in kips?",
    "preset_4_out_of_scope_HSS": "Check an HSS8x8x1/4 column, 12 ft long, pinned at both ends. What is its LRFD axial compressive strength?",
}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gemma4-31b-it")
    ap.add_argument("--summary", action="store_true")
    a = ap.parse_args()
    out = ROOT / "results" / "demo_runs"
    out.mkdir(parents=True, exist_ok=True)
    git = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip() or None
    ask = make_ask(a.model, retries=3, timeout=120)
    for name, text in PRESETS.items():
        st = run_pipeline(text, ask=ask, prompt_version="v2", use_summary=a.summary)
        st["input_text"], st["model"] = text, a.model
        rec = {"saved_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(), "git_hash": git, "model": a.model, "problem_text": text, "label": name, "state": to_jsonable(st)}
        (out / f"{name}.json").write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
        print(f"{name}: status={st['status']} verification={(st.get('verification') or {}).get('status')} total {st['total_seconds']} s")
