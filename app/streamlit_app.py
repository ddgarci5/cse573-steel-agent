"""Streamlit demo of the steel member design agent (System D).

    .venv/Scripts/python.exe -m streamlit run app/streamlit_app.py

Live mode calls ASU Voyager for the Parse step only (the key stays in the gitignored .env and is never shown). Every structural number comes from the
deterministic steelagent solver; the Verify panel re-derives them independently. Replay mode loads a saved run from results/demo_runs/ and makes no network call.
Decision support only: a licensed engineer must review every result.
"""
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "steelagent"))

from agent.consistency import confirm_lrfd_factored  # noqa: E402
from agent.llm import MODELS, LLMUnavailable, make_ask  # noqa: E402
from agent.pipeline import NODES, apply_answers, stream_pipeline, to_jsonable  # noqa: E402

RUNS_DIR = ROOT / "results" / "demo_runs"
PRESETS = {
    "Column (W-shape selection)": "Select an ASTM A992 W-shape column for Pu = 420 kips, Lx = 14 ft, Ly = 10 ft, Kx = Ky = 1.0.",
    "Beam (AISC Example F.4)": "Lightest beam, Mu = 468 kip-ft, continuously braced, Ix of at least 1260 in^4 for deflection. Select the lightest W-shape that satisfies every required strength check.",
    "Tension member, An and U missing": "A W8x21 rolled W-shape is used as a tension member. What is the LRFD design tensile strength for rupture on the effective net area, in kips?",
    "Out of scope: HSS column": "Check an HSS8x8x1/4 column, 12 ft long, pinned at both ends. What is its LRFD axial compressive strength?",
}
LABEL = {"parse": "1. Parse (LLM -> DesignCase JSON)", "validate": "2. Validate (schema, ranges, missing inputs)", "plan": "3. Plan (required checks)",
         "calculate": "4. Calculate (steelagent solver)", "verify": "5. Verify (independent recompute)", "abstain": "Abstain", "report": "6. Report"}

st.set_page_config(page_title="Steel member design agent", layout="wide")


def git_hash():
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5).stdout.strip() or None
    except Exception:
        return None


# ---------------------------------------------------------------------------------------------------------------- renderers (one per node)
def render_parse(s):
    p = s["parse"]
    st.caption(f"Parse status: **{p['status']}**" + (f", prompt {p.get('prompt_version')}" if p.get("prompt_version") else "") +
               (f", LLM calls: {len(p['attempts'])}" if p["attempts"] else ", no LLM call (DesignCase supplied)"))
    if s.get("case_json"):
        st.json(s["case_json"], expanded=False)
    if s.get("parse_error"):
        st.error("Could not build a valid DesignCase:\n\n" + s["parse_error"])
    for a in p["attempts"]:
        with st.expander(f"LLM reply, attempt {a['attempt']} ({'valid' if a['valid'] else 'invalid'}, {a.get('seconds')} s)", expanded=False):
            st.code(a["response"], language="json")
            if a["error"]:
                st.write("Validation error shown to the model for the retry:" if a["attempt"] == 1 else "Validation error:")
                st.code(a["error"])


def render_validate(s):
    v = s["validation"]
    if v["ok"]:
        st.success("Valid: schema and plausible ranges pass, no required input is missing, in scope (W-shape, A992, LRFD).")
    elif s["status"] == "invalid_input":
        st.error("Validation error (nothing is clipped or corrected):\n\n" + (v["errors"] or ""))
    elif s["status"] == "flagged":
        for f in v["flags"]:
            st.warning(f"Out of scope [{f['code']}]: {f['message']}")
    else:
        st.info("Missing required inputs. They are never assumed; the agent asks:")
        for q in v["questions"]:
            st.write(f"- **{q['field']}**: {q['question']}")


def render_plan(s):
    rows = [{"Limit state": p["name"] + (" (if the section has them)" if p["conditional"] else ""), "AISC 360-22": p["aisc"], "Inputs": ", ".join(p["inputs"]),
             "Inputs available": "yes" if p["inputs_available"] else "NO", "Note": p["note"]} for p in s["plan"]]
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def candidate_df(calc):
    rows = []
    for e in calc["candidates"]:
        ch = e["checks"].get(e["controls"]) if e["controls"] else None
        rows.append({"Section": e["section"] + ("  <- recommended" if e["section"] == calc.get("recommended") else ""), "Weight (lb/ft)": e["W"],
                     "Governing check": e["controls"] or e["main"]["quantity"], "Capacity": round(ch["capacity"] if ch else e["main"]["value"], 1),
                     "Demand": ch["demand"] if ch else None, "Utilization": round(e["utilization"], 3) if e["utilization"] is not None else None,
                     "Result": ("PASS" if e["passes"] else "FAIL") if e["passes"] is not None else "strength only"})
    return pd.DataFrame(rows)


def render_calculate(s):
    c = s["calc"]
    if c["status"] != "computed":
        st.warning("Not computed: " + "; ".join(c.get("notes", [])))
        return
    st.caption("Tools called: " + "; ".join(c["tool_calls"]))
    if c.get("n_lighter_evaluated") is not None:
        st.caption(f"Sections lighter than the recommendation evaluated: {c['n_lighter_evaluated']}; rejected: {c['n_lighter_rejected']}.")
    st.dataframe(candidate_df(c), hide_index=True, width="stretch")
    for n in c.get("notes", []):
        st.warning(n)


def render_verify(s):
    v = s["verification"]
    if not v["checks"]:
        st.info("Nothing to verify.")
        return
    (st.success if v["status"] == "verified" else st.error)(f"Verification status: {v['status'].upper()}" + (f" after {s.get('retries', 0)} retries" if s.get("retries") else ""))
    for c in v["checks"]:
        st.write(f"{'✅' if c['passed'] else '❌'} **{c['id']}** {c['description']}  \n<small>{c['detail']}</small>", unsafe_allow_html=True)


def render_report(s):
    st.markdown(s["report"]["markdown"])
    st.download_button("Download report (Markdown)", s["report"]["markdown"], file_name="steel_design_report.md", key=f"dl_{id(s)}")
    if s.get("summary_note"):
        st.caption(s["summary_note"])


RENDER = {"parse": render_parse, "validate": render_validate, "plan": render_plan, "calculate": render_calculate, "verify": render_verify, "report": render_report}


def show_node(node, s, container=None, timings=None):
    if node not in RENDER:
        return
    need = {"parse": "parse", "validate": "validation", "plan": "plan", "calculate": "calc", "verify": "verification", "report": "report"}[node]
    if need not in s:
        return
    t = (timings or s.get("timings") or {}).get(node)
    box = container or st
    with box.expander(f"{LABEL[node]}" + (f"  ({t:.2f} s)" if t is not None else ""), expanded=node in ("report", "validate")):
        RENDER[node](s)


def render_all(s):
    status = s.get("outcome") or s.get("status")
    colors = {"answered": "green", "ask_user": "orange", "flagged": "orange", "abstained": "red", "invalid_input": "red", "no_section_passes": "orange"}
    st.markdown(f"### Outcome: :{colors.get(status, 'gray')}[{status}]")
    for node in NODES:
        show_node(node, s)
    if s.get("abstain_reason"):
        st.error("Abstained: " + s["abstain_reason"])
    with st.expander("Trace and timings", expanded=False):
        st.write(s.get("trace", []))
        st.write(s.get("timings", {}))


def ask_form(s):
    """If the run asked for missing inputs or a design-method confirmation, let the user answer; the pipeline then re-runs from the corrected
    DesignCase (no LLM call)."""
    if s.get("status") != "ask_user" or not s.get("case_json"):
        return
    qs = s["validation"]["questions"]
    cons = [q for q in qs if q.get("kind") == "consistency"]
    miss = [q for q in qs if q.get("kind") != "consistency"]
    st.markdown("#### Answer the agent's questions")
    submitted, stop_msg = None, None
    with st.form("answers"):
        choice = None
        if cons:
            st.warning(cons[0]["question"].split(" Which design method")[0])
            choice = st.radio("Design method and load level", ["LRFD, and the stated loads are factored (confirm)", "ASD", "The loads are service-level / unfactored"], index=None, key="ans_method")
        vals, confirm = {}, []
        for q in miss:
            name = q["field"]
            st.write(f"**{name}**: {q['question']}")
            if name == "section":
                vals[name] = st.text_input(name, key=f"ans_{name}")
            else:
                vals[name] = st.number_input(name, value=None, min_value=0.0, key=f"ans_{name}", format="%g")
            if q.get("confirmable_default") is not None:
                if st.checkbox(f"I confirm {name} = {q['confirmable_default']:g} (pinned-pinned ends)", key=f"conf_{name}"):
                    confirm.append(name)
        if st.form_submit_button("Continue with these answers"):
            answers = {k: v for k, v in vals.items() if v not in (None, "")}
            for n in confirm:
                answers.setdefault(n, next(q["confirmable_default"] for q in miss if q["field"] == n))
            case = apply_answers(s["case_json"], answers, confirmed_defaults=tuple(confirm))
            if cons and choice is None:
                stop_msg = "Please choose the design method and load level."
            elif cons and choice.startswith("LRFD"):
                submitted = confirm_lrfd_factored(case)
            elif cons and choice == "ASD":
                submitted = {**case, "design_method": "ASD"}          # reported as out of scope by the Validate node
            elif cons:
                stop_msg = ("Service-level or unfactored loads must be combined and factored (LRFD load combinations) before they can be used here; load combinations are "
                            "outside the MVP. Enter the factored demands and run again.")
            else:
                submitted = case
    if stop_msg:
        st.error(stop_msg)
    if submitted is not None:          # run outside the form (the report has a download button, which a form does not allow)
        run_live_from_case(submitted, s.get("input_text"))


# ---------------------------------------------------------------------------------------------------------------- running
def save_run(final, text, model, label):
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "_", (label or text or "run").lower())[:40].strip("_")
    path = RUNS_DIR / f"{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{slug}.json"
    rec = {"saved_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(), "git_hash": git_hash(), "model": model, "problem_text": text, "label": label, "state": to_jsonable(final)}
    path.write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    return path


def stream_into_ui(gen):
    acc = {"timings": {}, "trace": []}
    final = None
    holder = st.container()
    with st.status("Running: Parse (one LLM call, about 10 to 40 s) ...", expanded=True) as status:
        for node, upd in gen:
            if node == "__final__":
                final = upd
                continue
            status.update(label=f"Completed: {LABEL.get(node, node)}")
            for k, v in upd.items():
                acc[k] = {**acc.get(k, {}), **v} if k == "timings" else (acc.get(k, []) + v if k == "trace" else v)
            show_node(node, acc, holder, acc["timings"])
        status.update(label="Done", state="complete", expanded=False)
    return final


def run_live(text, model, use_summary, label=None):
    try:
        ask = make_ask(model, retries=3, timeout=120)
        final = stream_into_ui(stream_pipeline(text, ask=ask, prompt_version="v2", use_summary=use_summary))
    except LLMUnavailable as e:
        st.error(f"The language model is unreachable ({e}). Switch to Replay mode in the sidebar to show a saved run.")
        return
    final["input_text"] = text
    final["model"] = model
    st.session_state["run"] = final
    st.session_state["model"] = model
    st.session_state["fresh"] = True
    st.caption(f"Saved to {save_run(final, text, model, label).relative_to(ROOT)}")


def run_live_from_case(case_json, text):
    final = stream_into_ui(stream_pipeline(case_input=case_json, prompt_version="v2"))
    final["input_text"] = text
    st.session_state["run"] = final
    st.session_state["fresh"] = True
    st.caption(f"Saved to {save_run(final, text, 'user answers (no LLM)', 'answered').relative_to(ROOT)}")


# ---------------------------------------------------------------------------------------------------------------- page
st.title("Steel member design agent")
st.caption("ANSI/AISC 360-22, LRFD, ASTM A992 W-shapes. The language model only reads the problem; every number comes from a deterministic solver and is re-derived by an independent verifier. Decision support only: a licensed engineer must review every result.")

with st.sidebar:
    mode = st.radio("Mode", ["Live (calls ASU Voyager)", "Replay saved run (no network)"])
    model = st.selectbox("Model", MODELS, index=MODELS.index("gemma4-31b-it"))   # default: gemma4-31b-it (faster for the live demo)
    use_summary = st.checkbox("Add a 2-sentence LLM summary (numbers verified)", value=False)
    st.caption(f"git {git_hash() or 'n/a'}")

if "text" not in st.session_state:
    st.session_state["text"] = PRESETS["Column (W-shape selection)"]

if mode.startswith("Live"):
    st.write("**Examples**")
    cols = st.columns(len(PRESETS))
    for col, (name, txt) in zip(cols, PRESETS.items()):
        if col.button(name, width="stretch"):
            st.session_state["text"] = txt
            st.session_state.pop("run", None)
    text = st.text_area("Describe the design problem", key="text", height=110)
    if st.button("Run", type="primary"):
        st.session_state.pop("run", None)
        run_live(text, model, use_summary)
    elif "run" in st.session_state and not st.session_state.pop("fresh", False):
        render_all(st.session_state["run"])
    if "run" in st.session_state:
        ask_form(st.session_state["run"])
else:
    files = sorted(RUNS_DIR.glob("*.json")) if RUNS_DIR.exists() else []
    if not files:
        st.warning("No saved runs in results/demo_runs/ yet.")
    else:
        pick = st.selectbox("Saved run", files, format_func=lambda p: p.name)
        rec = json.loads(Path(pick).read_text(encoding="utf-8"))
        st.write(f"**Problem:** {rec.get('problem_text')}")
        st.caption(f"Model {rec.get('model')}, saved {rec.get('saved_utc')}, git {rec.get('git_hash')}. Replayed from disk: no model call.")
        render_all(rec["state"])
