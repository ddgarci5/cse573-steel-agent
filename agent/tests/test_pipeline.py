"""Pipeline (LangGraph), independent verifier and deterministic report. The LLM is replaced by a fake `ask` wherever the model would be called."""
import json
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "steelagent"))

from steelagent import shapes  # noqa: E402
from steelagent.compression import compression_strength  # noqa: E402
from steelagent.flexure import flexure_strength, shear_strength  # noqa: E402

import agent.calc as calc_mod  # noqa: E402
from agent import verify as V  # noqa: E402
from agent.pipeline import apply_answers, run_pipeline, stream_pipeline  # noqa: E402

COLUMN = {"member_type": "compression", "task": "select_lightest", "demands": {"Pu_kip": 420},
          "geometry": {"Lx_ft": 14, "Ly_ft": 10, "Kx": 1.0, "Ky": 1.0}}


def fake_ask(obj, summary=None):
    calls = []

    def ask(messages):
        calls.append(messages)
        text = json.dumps(obj) if len(calls) == 1 or summary is None else summary
        if summary is not None and "verified steel design report" in messages[0]["content"]:
            text = summary
        return {"response": text, "finish_reason": "stop", "completion_tokens": 10, "seconds": 0.0}
    ask.calls = calls
    return ask


def test_answered_run_is_verified_and_report_is_complete():
    st = run_pipeline(case_input=COLUMN)
    assert st["status"] == "answered" and st["verification"]["status"] == "verified"
    ids = [c["id"] for c in st["verification"]["checks"]]
    assert {"V1", "V2", "V3a", "V3b", "V4", "V5", "V5b"} <= set(ids)
    md = st["report"]["markdown"]
    for h in ("## Interpreted inputs", "## Required checks", "## Candidate sections", "## Recommendation", "## Controlling limit state", "## Verification", "## Provisions cited"):
        assert h in md
    assert st["calc"]["recommended"] in md and "AISC 360-22 §E3" in md
    # K x L was computed in code and shown
    assert "computed in code" in md and "Kx x Lx = 1 x 14 = 14 ft" in md


def test_node_order_and_stream():
    nodes = [n for n, _ in stream_pipeline(case_input=COLUMN)]
    assert nodes == ["parse", "validate", "plan", "calculate", "verify", "report", "__final__"]


def test_missing_k_asks_a_specific_question_and_computes_nothing():
    bad = {**COLUMN, "geometry": {"Lx_ft": 14, "Ly_ft": 10}, "missing_fields": ["Kx", "Ky"]}
    st = run_pipeline(case_input=bad)
    assert st["status"] == "ask_user" and "calc" not in st
    assert [q["field"] for q in st["validation"]["questions"]] == ["Kx", "Ky"]
    assert st["validation"]["questions"][0]["confirmable_default"] == 1.0
    assert "never assumed" in st["report"]["markdown"] or "not assumed" in st["report"]["markdown"].lower()


def test_user_answer_resumes_and_default_k_is_recorded_as_an_assumption():
    bad = {**COLUMN, "geometry": {"Lx_ft": 14, "Ly_ft": 10}, "missing_fields": ["Kx", "Ky"]}
    case = apply_answers(bad, {"Kx": 1.0, "Ky": 1.0}, confirmed_defaults=("Kx", "Ky"))
    st = run_pipeline(case_input=case)
    assert st["status"] == "answered" and any("Kx" in a for a in st["case"].assumptions)
    same = run_pipeline(case_input=COLUMN)
    assert st["calc"]["recommended"] == same["calc"]["recommended"]


def test_answering_with_an_effective_length_resolves_both_parts():
    bad = {"member_type": "compression", "task": "select_lightest", "demands": {"Pu_kip": 420}, "missing_fields": ["Lcx_ft", "Lcy_ft"]}
    case = apply_answers(bad, {"Lcx_ft": 14, "Lcy_ft": 10})
    assert run_pipeline(case_input=case)["status"] == "answered"


def test_tension_without_an_and_u_asks():
    st = run_pipeline(case_input={"member_type": "tension", "task": "check_given_section", "section": "W8X21", "missing_fields": ["An_in2", "U"]})
    assert st["status"] == "ask_user" and [q["field"] for q in st["validation"]["questions"]] == ["An_in2", "U"]


def test_hss_is_flagged_not_computed():
    st = run_pipeline(case_input={"member_type": "compression", "task": "check_given_section", "section": "HSS8X8X1/4", "geometry": {"Lcx_ft": 12, "Lcy_ft": 12}})
    assert st["status"] == "flagged" and "calc" not in st and "W-shapes only" in st["report"]["markdown"]


def test_out_of_range_input_is_invalid_and_never_clipped():
    st = run_pipeline(case_input={**COLUMN, "geometry": {"Lx_ft": 14, "Ly_ft": 10, "Kx": 3.0, "Ky": 1.0}})
    assert st["status"] == "invalid_input" and "Kx" in st["parse_error"] and "calc" not in st


def test_llm_parse_path_with_a_fake_model():
    ask = fake_ask(COLUMN)
    st = run_pipeline("Select a column for Pu = 420 kips, Lx = 14 ft, Ly = 10 ft, K = 1.0", ask=ask)
    assert st["status"] == "answered" and st["parse"]["status"] == "valid_first_try" and len(ask.calls) == 1


def test_tampered_calculation_is_caught_retried_twice_then_abstains(monkeypatch):
    real = calc_mod.calculate
    n = {"calls": 0}

    def tampered(case, plan):
        n["calls"] += 1
        out = real(case, plan)
        out["evaluated"][0]["checks"]["compression"]["capacity"] *= 1.10       # an unsafe 10% over-estimate
        return out
    monkeypatch.setattr("agent.pipeline.calculate", tampered)
    st = run_pipeline(case_input=COLUMN)
    assert n["calls"] == 3 and st["retries"] == 2                                 # first attempt + 2 retries
    assert st["status"] == "abstained" and st["outcome"] == "abstained" and "V2" in st["abstain_reason"]
    assert "No recommendation is given" in st["report"]["markdown"]


def test_wrong_recommendation_is_caught(monkeypatch):
    real = calc_mod.calculate

    def lighter(case, plan):
        out = real(case, plan)
        out["answer_section"] = "W14X22"                                          # a section that fails Pu = 420
        out["recommended"] = "W14X22"
        out["evaluated"] = [calc_mod.evaluate_section(case, "W14X22")]
        return out
    monkeypatch.setattr("agent.pipeline.calculate", lighter)
    st = run_pipeline(case_input=COLUMN)
    assert st["status"] == "abstained" and {"V3b", "V4"} & set(st["verification"]["failed"])


def test_nonexistent_section_is_caught():
    ver = V.verify_calculation(__import__("agent.design_case", fromlist=["DesignCase"]).DesignCase.model_validate(COLUMN), [], {"status": "computed", "answer_section": "W14X133", "task": "select_lightest", "evaluated": []})
    assert ver["status"] == "failed" and "V3a" in ver["failed"]


def test_report_numbers_trace_and_a_fabricated_number_is_caught():
    st = run_pipeline(case_input=COLUMN)
    md = st["report"]["markdown"]
    sources = [st["case"].model_dump(mode="json"), st["case"].effective_lengths(), st["calc"]]
    assert V.check_report_numbers(md, sources)[0] == []
    tampered = md.replace("## Controlling limit state", "Capacity is 987654.3 kip.\n\n## Controlling limit state")
    assert V.check_report_numbers(tampered, sources)[0] == ["987654.3"]


def test_summary_kept_only_when_its_numbers_are_in_the_report():
    pre = run_pipeline(case_input=COLUMN)
    sec = pre["calc"]["recommended"]
    util = pre["calc"]["evaluated"][0]["utilization"]
    good = f"{sec} is the lightest passing column with utilization {util:.3f}. All required checks were verified."
    st = run_pipeline("x", ask=fake_ask(COLUMN, summary=good), use_summary=True)
    assert st["summary"] == good and "## Plain-language summary" in st["report"]["markdown"]
    bad = f"{sec} has utilization 0.123 and a capacity of 99999 kip. Verified."
    st2 = run_pipeline("x", ask=fake_ask(COLUMN, summary=bad), use_summary=True)
    assert st2["summary"] is None and "dropped" in st2["summary_note"] and "## Plain-language summary" not in st2["report"]["markdown"]


# ---- the verifier's equations are independent of steelagent: they must still agree with it (and with AISC) across the whole database
def test_independent_equations_agree_with_steelagent_for_every_w_shape():
    worst = {"P": 0.0, "M": 0.0, "V": 0.0}
    for lab in shapes.w_shapes().index:
        s = shapes.get(lab)
        for lc in (4.0, 12.0, 26.0, 40.0):
            a = compression_strength(s, lc, lc * 0.6)["phiPn"]
            b = V.indep_phi_Pn(s, lc, lc * 0.6)[0]
            worst["P"] = max(worst["P"], abs(a - b) / a)
        for lb, cb in ((0.0, 1.0), (6.0, 1.0), (15.0, 1.14), (30.0, 1.0), (50.0, 1.67)):
            a = flexure_strength(s, lb, cb)["phiMn"]
            b = V.indep_phi_Mn(s, lb, cb)[0]
            worst["M"] = max(worst["M"], abs(a - b) / a)
        a, b = shear_strength(s)["phiVn"], V.indep_phi_Vn(s)
        worst["V"] = max(worst["V"], abs(a - b) / a)
    assert max(worst.values()) < 1e-9, worst


def test_answering_length_and_k_for_a_declared_effective_length():
    bad = {"member_type": "compression", "task": "select_lightest", "demands": {"Pu_kip": 420}, "missing_fields": ["Lcx_ft", "Lcy_ft"]}
    half = apply_answers(bad, {"Lx_ft": 14, "Kx": 1.0, "Ly_ft": 10})                   # Ky still unknown
    assert run_pipeline(case_input=half)["validation"]["missing"] == ["Ky"]
    full = apply_answers(half, {"Ky": 1.0})
    assert run_pipeline(case_input=full)["status"] == "answered"


def test_slenderness_warning_traces_and_does_not_abstain():
    st = run_pipeline(case_input={"member_type": "compression", "task": "check_given_section", "section": "W8X21", "geometry": {"L_ft": 30, "Kx": 2, "Ky": 2}})
    assert st["status"] == "answered" and "exceeds 200" in st["report"]["markdown"]


def test_no_section_passes_is_a_verified_outcome_with_no_recommendation():
    st = run_pipeline(case_input={"member_type": "compression", "task": "select_lightest", "demands": {"Pu_kip": 9000},
                                  "geometry": {"Lx_ft": 30, "Ly_ft": 30, "Kx": 1, "Ky": 1}, "constraints": {"nominal_depth_in": 8}})
    assert st["outcome"] == "no_section_passes" and st["calc"]["recommended"] is None and st["verification"]["status"] == "verified"
    assert "No W-shape in the allowed set passes" in st["report"]["markdown"]
