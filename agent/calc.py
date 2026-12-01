"""Calculate node: every structural number comes from the steelagent solver (System A). No formulas live here, no LLM.

`calculate(case, plan)` calls agent.route.route (-> steelagent.search.lightest / the strength functions) for the answer, then evaluates the
sections to show in the candidate table with the same steelagent strength functions (`evaluate_section`). The Verify node (agent/verify.py)
does NOT import this module's results as truth: it recomputes from the AISC equations independently.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "steelagent") not in sys.path:
    sys.path.insert(0, str(ROOT / "steelagent"))

from steelagent import shapes  # noqa: E402
from steelagent.compression import compression_strength  # noqa: E402
from steelagent.flexure import flexure_strength, shear_strength  # noqa: E402
from steelagent.tension import tension_strength  # noqa: E402

from agent.route import route, _nominal_depths_up_to  # noqa: E402


def candidate_labels(case):
    """W-shapes admitted by the depth constraints (the same filter agent.route uses), lightest first."""
    c = case.constraints
    df = shapes.w_shapes()
    if c.nominal_depth_in is not None:
        keep = [lab for lab in df.index if lab.startswith(f"W{c.nominal_depth_in}X")]
    elif c.max_depth_in is not None:
        allowed = set(_nominal_depths_up_to(c.max_depth_in))
        keep = [lab for lab in df.index if int(re.match(r"W(\d+)X", lab).group(1)) in allowed]
    else:
        keep = list(df.index)
    return sorted(keep, key=lambda lab: (float(df.loc[lab, "W"]), lab))


def evaluate_section(case, label):
    """Strengths of one section for the case, from steelagent. Returns
    {section, W, limit_states{id: {capacity, unit, evaluated, governs, ...}}, checks{name: {demand, capacity, utilization}}, utilization, controls, passes, warnings}."""
    s = shapes.get(label)
    d, g = case.demands, case.geometry
    ls, checks, warnings = {}, {}, []
    mt = case.member_type
    if mt == "tension":
        n = case.net_section
        r = tension_strength(s, An=n.An_in2, U=n.U)
        want = case.requested_limit_states or ["tension_yield", "tension_rupture"]
        vals = {"tension_yield": r["phiPn_yield"], **({"tension_rupture": r["phiPn_rupture"]} if "phiPn_rupture" in r else {})}
        for k in want:
            if k in vals:
                ls[k] = {"capacity": vals[k], "unit": "kip", "evaluated": True}
        gov = min((k for k in want if k in vals), key=vals.get)
        ls[gov]["governs"] = True
        cap = vals[gov]
        if d.Pu_kip is not None:
            checks["tension"] = {"demand": d.Pu_kip, "capacity": cap, "utilization": d.Pu_kip / cap}
        main = {"quantity": f"phiPn ({gov})", "value": cap, "unit": "kip"}
    elif mt == "compression":
        lc = case.effective_lengths()
        full = compression_strength(s, lc["Lcx_ft"], lc["Lcy_ft"])
        px = compression_strength(s, lc["Lcx_ft"], 0.0)
        py = compression_strength(s, 0.0, lc["Lcy_ft"])
        ls["E3_x"] = {"capacity": px["phiPn"], "unit": "kip", "evaluated": True, "governs": full["governing_axis"] == "x", "KL_r": px["KL_r"]}
        ls["E3_y"] = {"capacity": py["phiPn"], "unit": "kip", "evaluated": True, "governs": full["governing_axis"] == "y", "KL_r": py["KL_r"]}
        slender = bool(full["slender_flange"] or full["slender_web"])
        ls["E7"] = {"capacity": None, "unit": "kip", "evaluated": True, "applies": slender, "Ae_in2": full["Ae"], "Ag_in2": float(s["A"]),
                    "note": "slender elements: effective area used in the governing strength" if slender else "no slender elements: Ae = Ag"}
        if full["KL_r_exceeds_200"]:
            warnings.append(f"KL/r = {full['KL_r']:.1f} exceeds 200 (AISC recommends KL/r not more than 200)")
        if d.Pu_kip is not None:
            checks["compression"] = {"demand": d.Pu_kip, "capacity": full["phiPn"], "utilization": d.Pu_kip / full["phiPn"]}
        main = {"quantity": "phiPn (compression, E3/E7)", "value": full["phiPn"], "unit": "kip"}
    elif mt == "flexure":
        Cb = g.Cb if g.Cb is not None else 1.0       # null only when Lb = 0 (LTB cannot reduce Mn)
        f = flexure_strength(s, g.Lb_ft, Cb)
        ls["F2_yield"] = {"capacity": f["phiMp"], "unit": "kip-ft", "evaluated": True, "governs": f["governing"] == "yielding"}
        ls["F2_ltb"] = {"capacity": f["phiMn"] if f["governing"] == "LTB" else None, "unit": "kip-ft", "evaluated": True, "governs": f["governing"] == "LTB",
                        "Lp_ft": f["Lp_ft"], "Lr_ft": f["Lr_ft"], "note": "evaluated in F2.2; strength not less than the governing value" if f["governing"] != "LTB" else ""}
        ls["F3_flb"] = {"capacity": f["phiMn_flb"], "unit": "kip-ft", "evaluated": True, "governs": f["governing"] == "FLB", "applies": f["flange"] != "compact", "flange": f["flange"]}
        if d.Mu_kipft is not None:
            checks["flexure"] = {"demand": d.Mu_kipft, "capacity": f["phiMn"], "utilization": d.Mu_kipft / f["phiMn"]}
        main = {"quantity": "phiMn (major-axis flexure, F2/F3)", "value": f["phiMn"], "unit": "kip-ft", "governing": f["governing"]}
        if d.Vu_kip is not None:
            v = shear_strength(s)
            ls["G2_shear"] = {"capacity": v["phiVn"], "unit": "kip", "evaluated": True, "governs": False}
            checks["shear"] = {"demand": d.Vu_kip, "capacity": v["phiVn"], "utilization": d.Vu_kip / v["phiVn"]}
        if case.constraints.Ix_min_in4 is not None:
            ls["deflection"] = {"capacity": float(s["Ix"]), "unit": "in^4", "evaluated": True, "governs": False}
            checks["deflection"] = {"demand": case.constraints.Ix_min_in4, "capacity": float(s["Ix"]), "utilization": case.constraints.Ix_min_in4 / float(s["Ix"])}
    else:  # shear
        v = shear_strength(s)
        ls["G2_shear"] = {"capacity": v["phiVn"], "unit": "kip", "evaluated": True, "governs": True}
        if d.Vu_kip is not None:
            checks["shear"] = {"demand": d.Vu_kip, "capacity": v["phiVn"], "utilization": d.Vu_kip / v["phiVn"]}
        main = {"quantity": "phiVn (web shear, G2.1)", "value": v["phiVn"], "unit": "kip"}
    util = max((c["utilization"] for c in checks.values()), default=None)
    controls = max(checks, key=lambda k: checks[k]["utilization"]) if checks else None
    return {"section": label, "W": float(s["W"]), "limit_states": ls, "checks": checks, "main": main, "utilization": util, "controls": controls,
            "passes": (util <= 1.0) if util is not None else None, "warnings": warnings, "KL_r_recommended_max": 200}   # numeric so the warning text traces


def calculate(case, plan):
    """Run System A for the case. Returns the Calculate output (all numbers from steelagent)."""
    r = route(case)
    out = {"status": r["status"], "route": r, "task": case.task, "recommended": None, "evaluated": [], "candidates": [], "n_lighter_rejected": None,
           "answer_section": None, "tool_calls": [], "notes": list(r.get("notes", []))}
    if r["status"] != "computed":
        return out
    if case.task == "check_given_section":
        out["answer_section"] = case.section
        ev = evaluate_section(case, case.section)
        out["evaluated"] = [ev]
        out["candidates"] = [ev]
        out["tool_calls"] = [f"route -> steelagent {case.member_type} strength for {case.section}", "evaluate_section (limit-state breakdown)"]
        out["answer"] = {"quantity": r["quantity"], "value": r["answer"], "unit": r["unit"]}
        return out
    # select_lightest: the answer is route()'s pick (steelagent.search.lightest); the table re-evaluates the nearby sections with the same solver
    pick = r["section"]
    out["tool_calls"] = ["route -> steelagent.search.lightest (exhaustive, lightest first)", "evaluate_section for the candidate table"]
    out["recommended"] = pick
    out["answer_section"] = pick
    labels = candidate_labels(case)
    if pick:
        pw = float(shapes.get(pick)["W"])
        lighter = [lab for lab in labels if float(shapes.get(lab)["W"]) < pw]
        evs = [evaluate_section(case, lab) for lab in lighter]
        rejected = [e for e in evs if not e["passes"]]
        out["n_lighter_rejected"] = len(rejected)
        out["n_lighter_evaluated"] = len(lighter)
        pick_ev = evaluate_section(case, pick)
        heavier = [lab for lab in labels if float(shapes.get(lab)["W"]) >= pw and lab != pick]
        nxt = []
        for lab in heavier:
            e = evaluate_section(case, lab)
            if e["passes"]:
                nxt.append(e)
            if len(nxt) == 2:
                break
        rejected_tail = sorted(rejected, key=lambda e: -e["W"])[:6][::-1]
        out["candidates"] = rejected_tail + [pick_ev] + nxt
        out["evaluated"] = [pick_ev]
        out["answer"] = {"quantity": "lightest passing W-shape", "value": pick, "unit": ""}
    else:
        evs = [evaluate_section(case, lab) for lab in labels]
        out["n_lighter_rejected"] = len(evs)
        out["n_lighter_evaluated"] = len(evs)
        out["candidates"] = sorted(evs, key=lambda e: e["utilization"])[:6]
        out["answer"] = {"quantity": "lightest passing W-shape", "value": None, "unit": ""}
        out["notes"].append("no W-shape in the allowed set passes every required check")
    return out
