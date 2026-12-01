"""Report node: a deterministic template. No LLM writes a number.

Every number in the report body is formatted here from the DesignCase, the code-computed effective lengths, the Calculate output (steelagent) or the
Verify output; agent.verify.check_report_numbers re-reads the finished text and confirms each number traces to one of them. An optional two-sentence
plain-language summary from the LLM is appended only if every number in it already appears in the report body (agent.verify.check_summary_numbers).
"""
from agent.checks import LIMIT_STATES, SOURCE, citations, question_for

FIELD_LABELS = [
    ("member_type", "Member type", ""), ("task", "Task", ""), ("section", "Section", ""), ("design_method", "Design method", ""),
    ("material.grade", "Steel", ""), ("material.Fy_ksi", "Fy", "ksi"), ("material.Fu_ksi", "Fu", "ksi"), ("material.E_ksi", "E", "ksi"),
    ("demands.Pu_kip", "Pu (factored axial load)", "kip"), ("demands.Mu_kipft", "Mu (factored moment)", "kip-ft"), ("demands.Vu_kip", "Vu (factored shear)", "kip"),
    ("geometry.L_ft", "L (member length)", "ft"), ("geometry.Lx_ft", "Lx", "ft"), ("geometry.Ly_ft", "Ly", "ft"), ("geometry.Kx", "Kx", ""), ("geometry.Ky", "Ky", ""),
    ("geometry.Lcx_ft", "Lcx (stated effective length)", "ft"), ("geometry.Lcy_ft", "Lcy (stated effective length)", "ft"),
    ("geometry.Lb_ft", "Lb (unbraced length, LTB)", "ft"), ("geometry.Cb", "Cb", ""),
    ("net_section.An_in2", "An (net area)", "in^2"), ("net_section.U", "U (shear lag factor)", ""),
    ("constraints.nominal_depth_in", "Nominal depth", "in."), ("constraints.max_depth_in", "Maximum nominal depth", "in."), ("constraints.Ix_min_in4", "Minimum Ix", "in^4"),
]


def _get(d, path):
    for p in path.split("."):
        d = d[p]
    return d


def _g(v):
    return f"{v:g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)


def inputs_table(case):
    dump = case.model_dump(mode="json")
    rows = ["| Input | Value | Unit |", "|---|---|---|"]
    for path, label, unit in FIELD_LABELS:
        v = _get(dump, path)
        if v is None or v == []:
            continue
        rows.append(f"| {label} | {_g(v)} | {unit} |")
    if dump["requested_limit_states"]:
        rows.append(f"| Limit states asked | {', '.join(dump['requested_limit_states'])} | |")
    lc = case.effective_lengths()
    for ax in ("x", "y"):
        if case.member_type == "compression" and lc[f"Lc{ax}_ft"] is not None:
            rows.append(f"| Effective length Lc{ax} used | {lc['derivation'][ax].split('= ', 1)[1]} | |")
    out = rows
    if case.assumptions:
        out += ["", "Assumptions confirmed by the user: " + "; ".join(case.assumptions)]
    return "\n".join(out)


def checks_table(plan):
    rows = ["| Limit state | AISC 360-22 | Inputs needed | Note |", "|---|---|---|---|"]
    for p in plan:
        rows.append(f"| {p['name']}{' (conditional)' if p['conditional'] else ''} | {p['aisc']} | {', '.join(p['inputs'])} | {p['note']} |")
    return "\n".join(rows)


def candidate_table(calc, case):
    unit = {"compression": "kip", "flexure": "kip-ft", "tension": "kip", "shear": "kip"}[case.member_type]
    rows = ["| Section | Weight (lb/ft) | Governing check | Capacity | Demand | Utilization | Result |", "|---|---|---|---|---|---|---|"]
    for e in calc["candidates"]:
        ch = e["checks"].get(e["controls"]) if e["controls"] else None
        cap = e["main"]["value"] if e["controls"] in (None, "compression", "flexure", "tension") or ch is None else ch["capacity"]
        if ch is not None:
            cap = ch["capacity"]
        mark = " (recommended)" if e["section"] == calc.get("recommended") else ""
        if ch is not None:
            rows.append(f"| {e['section']}{mark} | {e['W']:g} | {e['controls']} | {cap:.1f} {'in^4' if e['controls'] == 'deflection' else ('kip' if e['controls'] == 'shear' else unit)} | {ch['demand']:g} | {e['utilization']:.3f} | {'PASS' if e['passes'] else 'FAIL'} |")
        else:
            rows.append(f"| {e['section']} | {e['W']:g} | {e['main']['quantity']} | {e['main']['value']:.1f} {e['main']['unit']} | n/a | n/a | strength only |")
    return "\n".join(rows)


def limit_state_table(ev):
    rows = ["| Limit state | Capacity | Governs |", "|---|---|---|"]
    for k, v in ev["limit_states"].items():
        cap = "see note" if v["capacity"] is None else f"{v['capacity']:.1f} {v['unit']}"
        note = v.get("note") or ""
        if k == "E7":
            cap = f"Ae = {v['Ae_in2']:.2f} in^2 of Ag = {v['Ag_in2']:.2f} in^2" if v["applies"] else "no slender elements (Ae = Ag)"
        if k == "F3_flb":
            note = f"flange {v['flange']}"
        rows.append(f"| {k}{(' (' + note + ')') if note else ''} | {cap} | {'yes' if v.get('governs') else ''} |")
    return "\n".join(rows)


def verification_block(verification, retries):
    if verification is None or not verification.get("checks"):
        return "No verification was run (nothing was computed)."
    lines = [f"**Verification status: {verification['status'].upper()}**" + (f" (after {retries} retr{'y' if retries == 1 else 'ies'})" if retries else ""), ""]
    for c in verification["checks"]:
        lines.append(f"- {'PASS' if c['passed'] else 'FAIL'} {c['id']}: {c['description']}. {c['detail']}")
    return "\n".join(lines)


def build_report(state):
    """Deterministic Markdown from the pipeline state. Returns {"markdown": str, "kind": status}."""
    status = state.get("status")
    case = state.get("case")
    L = ["# Steel member design check", "", f"*{SOURCE}. Decision support only: a licensed engineer must review every result.*", ""]
    if status == "invalid_input":
        L += ["## Could not interpret the problem", "", "The problem could not be turned into a valid DesignCase after one retry. Nothing was computed.", "",
              "```", state.get("parse_error") or "no valid JSON object", "```", "", "Please rephrase the problem, giving numbers with units."]
        return {"markdown": "\n".join(L), "kind": status}
    L += ["## Interpreted inputs", "", inputs_table(case), ""]
    if status == "flagged":
        L += ["## Out of scope: not computed", ""] + [f"- {f['message']}" for f in state["validation"]["flags"]]
        return {"markdown": "\n".join(L), "kind": status}
    if status == "ask_user":
        qs = state["validation"]["questions"]
        miss = [q for q in qs if q.get("kind") != "consistency"]
        cons = [q for q in qs if q.get("kind") == "consistency"]
        L += ["## More information needed: not computed", ""]
        if cons:
            L += ["**The problem text and the interpreted case disagree about the design method or the load level.** Nothing was computed. Please confirm:", ""]
            L += [f"- **{q['field']}**: {q['question']}" for q in cons] + [""]
        if miss:
            L += ["These inputs are required and the problem does not state them. They are never assumed.", ""]
            L += [f"- **{q['field']}**: {q['question']}" for q in miss]
        return {"markdown": "\n".join(L), "kind": status}

    plan, calc, ver = state["plan"], state["calc"], state.get("verification")
    L += ["## Required checks", "", checks_table(plan), ""]
    if status == "abstained":
        L += ["## Abstained", "", state.get("abstain_reason", "verification failed"), "", "## Verification", "", verification_block(ver, state.get("retries", 0)), ""]
        L += ["No recommendation is given because it could not be verified."]
        return {"markdown": "\n".join(L), "kind": status}

    r = calc["route"]
    if case.task == "select_lightest":
        L += ["## Candidate sections", "", f"Evaluated sections lighter than the recommendation: {calc['n_lighter_evaluated']}; rejected: {calc['n_lighter_rejected']}.", "",
              candidate_table(calc, case), ""]
        if calc["recommended"]:
            ev = calc["evaluated"][0]
            L += ["## Recommendation", "", f"**{calc['recommended']}** is the lightest W-shape that passes every required check "
                  f"(weight {ev['W']:g} lb/ft, largest utilization {ev['utilization']:.3f}).", ""]
        else:
            L += ["## Recommendation", "", "**No W-shape in the allowed set passes every required check.** No section is recommended.", ""]
            ev = None
    else:
        ev = calc["evaluated"][0]
        a = calc["answer"]
        L += ["## Result", "", f"**{a['quantity']} = {a['value']:.1f} {a['unit']}** for {case.section}.", ""]
        if ev["utilization"] is not None:
            L += [f"Demand check: utilization {ev['utilization']:.3f}, {'PASS' if ev['passes'] else 'FAIL'}.", ""]
        L += ["## Candidate table", "", candidate_table(calc, case), ""]
    if ev is not None:
        gov = [k for k, v in ev["limit_states"].items() if v.get("governs")]
        names = [f"{LIMIT_STATES[k]['name']} ({LIMIT_STATES[k]['aisc']})" for k in gov]
        L += ["## Controlling limit state", "", "Strength limit state that governs: " + (", ".join(names) if names else "n/a"),
              "", f"Check with the largest utilization: {ev['controls']}." if ev["controls"] else "", "", "## Calculation summary", "", limit_state_table(ev), ""]
        for w in ev["warnings"]:
            L += [f"**Warning:** {w}", ""]
    L += ["## Verification", "", verification_block(ver, state.get("retries", 0)), ""]
    cites = citations(plan)
    L += ["## Provisions cited", ""] + [f"- AISC 360-22 §{c['section']}: {c['limit_state']}" for c in cites]
    md = "\n".join(L)
    return {"markdown": md, "kind": status}


def add_summary(markdown, summary):
    return markdown + "\n\n## Plain-language summary (LLM-written; numbers verified against this report)\n\n" + summary.strip() + "\n"


SUMMARY_PROMPT = ("You are given a verified steel design report. Write exactly two sentences summarizing the result for an engineer. "
                  "Use only numbers that appear in the report text below, copied exactly. Do not calculate anything, do not add any number, "
                  "do not cite provisions, and do not give advice beyond what the report says.\n\nREPORT:\n")


def summary_messages(report_markdown):
    return [{"role": "user", "content": SUMMARY_PROMPT + report_markdown}]
