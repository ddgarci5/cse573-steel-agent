"""Required-checks map: member type -> limit states -> ANSI/AISC 360-22 provision -> required inputs.

This executable map drives (1) the Plan node (which checks a case needs), (2) the Verify node (completeness: every required limit state must have
been evaluated) and (3) the provision citations in the report. It is also the small provision / limit-state knowledge graph for the slides.
Only section numbers and our own one-line names are stored here; no AISC text (references/ is gitignored and never quoted).
"""
from agent.design_case import required_inputs

# limit-state id -> display name, AISC 360-22 section, inputs it needs, steelagent function that evaluates it
LIMIT_STATES = {
    "tension_yield": {"name": "Tensile yielding on the gross section", "aisc": "D2(a)", "inputs": ["section"], "solver": "steelagent.tension.tension_strength"},
    "tension_rupture": {"name": "Tensile rupture on the effective net area", "aisc": "D2(b), D3", "inputs": ["section", "An_in2", "U"], "solver": "steelagent.tension.tension_strength"},
    "E3_x": {"name": "Flexural buckling about the x axis", "aisc": "E3", "inputs": ["section", "Lcx_ft"], "solver": "steelagent.compression.compression_strength"},
    "E3_y": {"name": "Flexural buckling about the y axis", "aisc": "E3", "inputs": ["section", "Lcy_ft"], "solver": "steelagent.compression.compression_strength"},
    "E7": {"name": "Slender elements in compression (effective area), where the section has them", "aisc": "E7", "inputs": ["section"], "solver": "steelagent.compression.compression_strength", "conditional": True},
    "F2_yield": {"name": "Flexural yielding (plastic moment)", "aisc": "F2.1", "inputs": ["section"], "solver": "steelagent.flexure.flexure_strength"},
    "F2_ltb": {"name": "Lateral-torsional buckling", "aisc": "F2.2", "inputs": ["section", "Lb_ft", "Cb"], "solver": "steelagent.flexure.flexure_strength"},
    "F3_flb": {"name": "Compression flange local buckling", "aisc": "F3.2", "inputs": ["section"], "solver": "steelagent.flexure.flexure_strength", "conditional": True},
    "G2_shear": {"name": "Shear yielding of the web", "aisc": "G2.1", "inputs": ["section"], "solver": "steelagent.flexure.shear_strength"},
    "deflection": {"name": "Deflection (minimum moment of inertia from the stated limit)", "aisc": "Chapter L (serviceability)", "inputs": ["Ix_min_in4"], "solver": "steelagent.search (Ix_min filter)", "conditional": True},
}

SOURCE = "ANSI/AISC 360-22 (Specification for Structural Steel Buildings), LRFD"

INPUT_QUESTIONS = {
    "section": "Which W-shape should be checked (for example W14x90)?",
    "Pu_kip": "What is the factored axial load Pu, in kips?",
    "Mu_kipft": "What is the factored moment Mu, in kip-ft?",
    "Vu_kip": "What is the factored shear Vu, in kips?",
    "Lcx_ft": "What is the effective length about the x axis? Give it directly, or give the length Lx (ft) and the effective length factor Kx.",
    "Lcy_ft": "What is the effective length about the y axis? Give it directly, or give the length Ly (ft) and the effective length factor Ky.",
    "Lx_ft": "What is the unbraced length Lx about the x axis, in ft?",
    "Ly_ft": "What is the unbraced length Ly about the y axis, in ft?",
    "Kx": "What is the effective length factor Kx for buckling about the x axis? (Not assumed. 1.0 applies to pinned-pinned ends; confirm it if that is what you intend.)",
    "Ky": "What is the effective length factor Ky for buckling about the y axis? (Not assumed. 1.0 applies to pinned-pinned ends; confirm it if that is what you intend.)",
    "Lb_ft": "What is the unbraced length Lb for lateral-torsional buckling, in ft (0 if continuously braced)?",
    "Cb": "What is the moment-gradient factor Cb (1.0 for a uniform moment; Cb is not assumed)?",
    "An_in2": "What is the net area An, in in^2? (Needed for tensile rupture; not assumed.)",
    "U": "What is the shear lag factor U? (Needed for tensile rupture; not assumed.)",
}
# fields for which the app may offer a one-click default that the user must confirm (recorded in DesignCase.assumptions)
CONFIRMABLE_DEFAULTS = {"Kx": 1.0, "Ky": 1.0}


def question_for(name):
    return INPUT_QUESTIONS.get(name, f"Please provide {name}.")


def plan_checks(case):
    """Required limit states for a DesignCase, from the map above. Returns a list of dicts:
    {id, name, aisc, inputs, conditional, required (bool), inputs_available (bool), note}. Pure lookup, no calculation."""
    mt, task = case.member_type, case.task
    ids = []
    if mt == "tension":
        want = case.requested_limit_states or ["tension_yield", "tension_rupture"]
        ids = [i for i in ("tension_yield", "tension_rupture") if i in want]
    elif mt == "compression":
        ids = ["E3_x", "E3_y", "E7"]
    elif mt == "flexure":
        ids = ["F2_yield", "F2_ltb", "F3_flb"]
        if case.demands.Vu_kip is not None:
            ids.append("G2_shear")
        if case.constraints.Ix_min_in4 is not None:
            ids.append("deflection")
    elif mt == "shear":
        ids = ["G2_shear"]
    req = required_inputs(mt, task, case.requested_limit_states, case.geometry.Lb_ft if case.geometry.Lb_ft is not None else "unknown") or []
    out = []
    for i in ids:
        ls = LIMIT_STATES[i]
        needs = [n for n in ls["inputs"] if (n != "Cb" or case.geometry.Lb_ft != 0) and not (n == "section" and task == "select_lightest")]   # Cb cannot matter when Lb = 0; the section is what a selection looks for
        avail = all(case.value_of(n) is not None if n != "Ix_min_in4" else case.constraints.Ix_min_in4 is not None for n in needs)
        note = ""
        if i == "tension_rupture" and (case.net_section.An_in2 is None or case.net_section.U is None):
            note = "An and U are required for rupture and are not assumed"
        if i == "F2_ltb" and case.geometry.Lb_ft == 0:
            note = "Lb = 0: continuously braced, LTB cannot reduce Mn"
        out.append({"id": i, "name": ls["name"], "aisc": ls["aisc"], "inputs": needs, "conditional": bool(ls.get("conditional")),
                    "required": True, "inputs_available": avail, "note": note})
    return out


def citations(plan):
    """Provision citations for the report, in plan order, without duplicates: (section, one-line name)."""
    seen, out = set(), []
    for p in plan:
        for sec in p["aisc"].split(", "):
            key = (sec, p["name"])
            if key not in seen:
                seen.add(key)
                out.append({"section": sec, "limit_state": p["name"]})
    return out
