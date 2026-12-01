"""Source-text consistency check (agent/consistency.py + the Validate node)."""
import csv
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "eval"))

from agent import consistency as C  # noqa: E402
from agent.pipeline import run_pipeline  # noqa: E402

# the wording pattern of the H02 failure (paraphrased: an explicit ASD request, Ma/Va symbols, "under service loads")
ASD_TEXT = "Use ASD for this one. A992 W21x44 beam, Ma = 150 kip-ft and Va = 20 kips under service loads. Lb = 6 ft, Cb = 1.0. Can you check the beam?"
LRFD_CASE = {"member_type": "flexure", "task": "check_given_section", "design_method": "LRFD", "section": "W21X44", "demands": {"Mu_kipft": 150, "Vu_kip": 20},
             "geometry": {"Lb_ft": 6, "Cb": 1.0}}


def fake_ask(case):
    return lambda messages: {"response": json.dumps(case), "finish_reason": "stop", "completion_tokens": 1, "seconds": 0.0}


def kinds(text):
    return {c["kind"] for c in C.scan_text(text)}


def test_h02_wording_pattern_is_detected_on_all_three_cues():
    assert kinds(ASD_TEXT) == {"asd", "service_level"}
    matches = {c["match"] for c in C.scan_text(ASD_TEXT)}
    assert {"ASD", "Ma", "Va"} <= matches and any("service" in m.lower() for m in matches)


@pytest.mark.parametrize("text,kind", [
    ("Check the beam using allowable strength design, Ma = 90 kip-ft.", "asd"),
    ("Safety factor Ω = 1.67 applies to the flexural strength.", "asd"),
    ("Axial load Pa = 200 kips on a W12x53 column.", "asd"),
    ("The dead and live loads are unfactored: M = 120 kip-ft.", "unfactored"),
    ("These are not factored yet, Pu = 300 kips.", "unfactored"),
    ("Moment of 120 kip-ft from the working loads.", "service_level"),
    ("Select a beam for the service moments of 200 kip-ft.", "service_level"),
])
def test_other_phrasings(text, kind):
    assert kind in kinds(text)


@pytest.mark.parametrize("text", [
    "Select an ASTM A992 W-shape column for Pu = 420 kips, Lx = 14 ft, Ly = 10 ft, Kx = Ky = 1.0.",
    "A W14x90 column, factored Pu = 400 kip, LRFD. Use A992.",
    "Ix of at least 746 in^4 for deflection under live load.",            # a deflection limit is not a service-load cue
    "The partial safety of the Pascal-rated gauge is irrelevant, 25 Pa of wind.",   # Pa not followed by an assignment
    "Mu = 300 kip-ft and Vu = 45 kips, both factored. LRFD.",
])
def test_clean_texts_have_no_cue(text):
    assert C.scan_text(text) == []


def test_no_dataset_c_problem_text_and_no_other_human_prompt_triggers_the_check():
    from make_gold_design_cases import problem_texts
    assert all(C.scan_text(t) == [] for t in problem_texts().values())
    with open(ROOT / "datasets" / "D_instructions" / "human_test" / "dylan_prompts.csv", newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert rows and all(C.scan_text(r["prompt_text"]) == [] for r in rows if r["id"] != "H02")
    assert any(r["id"] == "H02" and C.scan_text(r["prompt_text"]) for r in rows)


def test_needs_confirmation_only_when_the_case_says_lrfd_and_the_user_has_not_confirmed():
    assert C.needs_confirmation(ASD_TEXT, "LRFD")[0] is True
    assert C.needs_confirmation(ASD_TEXT, "ASD")[0] is False                       # already an ASD case: the scope flag handles it
    assert C.needs_confirmation(ASD_TEXT, "LRFD", [C.CONFIRMED])[0] is False      # the user confirmed LRFD with factored demands
    assert C.needs_confirmation("W21x44, Mu = 150 kip-ft factored.", "LRFD")[0] is False


def test_validate_node_asks_instead_of_computing_for_the_h02_pattern():
    st = run_pipeline(ASD_TEXT, ask=fake_ask(LRFD_CASE))
    assert st["status"] == "ask_user" and "calc" not in st and "plan" not in st
    assert [q["field"] for q in st["validation"]["questions"]] == ["design_method", "loads_factored"]
    assert st["validation"]["consistency"]["conflict"] and st["validation"]["missing"] == []
    md = st["report"]["markdown"]
    assert "disagree about the design method" in md and "LRFD or ASD" in md and "No W" not in md
    assert any("CONSISTENCY" in t for t in st["trace"])


def test_an_asd_extraction_is_flagged_not_asked():
    st = run_pipeline(ASD_TEXT, ask=fake_ask({**LRFD_CASE, "design_method": "ASD"}))
    assert st["status"] == "flagged" and [f["code"] for f in st["validation"]["flags"]] == ["unsupported_design_method"]


def test_scope_flag_wins_over_the_consistency_question():
    st = run_pipeline("Use ASD. HSS8x8x1/4 column, Pa = 100 kips, 12 ft.", ask=fake_ask(
        {"member_type": "compression", "task": "check_given_section", "section": "HSS8X8X1/4", "geometry": {"Lcx_ft": 12, "Lcy_ft": 12}}))
    assert st["status"] == "flagged"


def test_clean_text_with_a_consistent_case_is_computed():
    st = run_pipeline("W21x44 beam, Mu = 150 kip-ft and Vu = 20 kips, both factored, LRFD. Lb = 6 ft, Cb = 1.0.", ask=fake_ask(LRFD_CASE))
    assert st["status"] == "answered" and not st["validation"]["consistency"]["conflict"]


def test_confirmation_is_recorded_and_the_rerun_computes():
    case = C.confirm_lrfd_factored(LRFD_CASE)
    assert C.CONFIRMED in case["assumptions"]
    st = run_pipeline(case_input=case)
    assert st["status"] == "answered" and C.CONFIRMED in st["case"].assumptions
    assert C.needs_confirmation(ASD_TEXT, "LRFD", st["case"].assumptions)[0] is False
