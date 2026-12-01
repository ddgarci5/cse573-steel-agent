"""Verify node: an independent check of the Calculate output.

INDEPENDENCE. This module does NOT import steelagent.compression / flexure / tension / search / route / calc. It re-implements the AISC 360-22
equations (D2, E3, E7, F2, F3, G2.1) from scratch and reads only the raw section properties (data) from the Shapes Database. A bug in the
Calculate path therefore cannot hide here, unless the same mistake was made twice. Where the equations are the same, agreement to 0.5% is expected
(AISC's own tables are rounded to three figures; steelagent agrees with them to 0.93% at worst).

Checks (each recorded with passed / detail):
  V1 completeness       every limit state required by the checks map has an evaluated entry in the Calculate output
  V2 recompute          the governing strength (check task) or every utilization of the recommended section (selection) recomputed here, within 0.5%
  V3 section & pass     the recommended / checked section exists in the shapes database and passes every required check (recomputed here)
  V4 optimality         selection only: no strictly lighter admissible section passes (exhaustive independent scan)
  V5 report numbers     every number in the report body appears in the tool outputs or the inputs (see check_report_numbers)
  V6 summary numbers    every number in the optional LLM summary appears in the report body
"""
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "steelagent") not in sys.path:
    sys.path.insert(0, str(ROOT / "steelagent"))

from steelagent import shapes  # noqa: E402  (data access only: section properties)

REL_TOL = 0.005
FY, FU, E = 50.0, 65.0, 29000.0            # ASTM A992 (the only material in the MVP; the case is flagged otherwise)


# ------------------------------------------------------------------------------------------------ independent AISC 360-22 equations
def _sqrt_E_Fy():
    return math.sqrt(E / FY)


def indep_fcr(KL_r):
    """E3: critical stress."""
    if KL_r <= 0:
        return FY
    Fe = math.pi ** 2 * E / KL_r ** 2
    return FY * 0.658 ** (FY / Fe) if KL_r <= 4.71 * _sqrt_E_Fy() else 0.877 * Fe


def _effective_width(b, lam, lam_r, Fcr, c1, c2):
    """E7.1: effective width of a slender element."""
    if lam <= lam_r * math.sqrt(FY / Fcr):
        return b
    Fel = (c2 * lam_r / lam) ** 2 * FY
    ratio = math.sqrt(Fel / Fcr)
    return b * (1.0 - c1 * ratio) * ratio


def indep_phi_Pn(s, Lcx_ft, Lcy_ft):
    """phi_c Pn (kips) for flexural buckling about the stronger-slenderness axis, with E7 reduction if flange or web is slender."""
    sl = max(Lcx_ft * 12 / s["rx"], Lcy_ft * 12 / s["ry"])
    Fcr = indep_fcr(sl)
    Ag = s["A"]
    Ae = Ag
    lam_f, lam_w = s["bf/2tf"], s["h/tw"]
    r_f, r_w = 0.56 * _sqrt_E_Fy(), 1.49 * _sqrt_E_Fy()
    if lam_w > r_w:
        h = lam_w * s["tw"]
        Ae -= (h - _effective_width(h, lam_w, r_w, Fcr, 0.18, 1.31)) * s["tw"]
    if lam_f > r_f:
        b = s["bf"] / 2.0
        Ae -= 4.0 * (b - _effective_width(b, lam_f, r_f, Fcr, 0.22, 1.49)) * s["tf"]
    return 0.90 * Fcr * Ae, {"KL_r": sl, "Ae": Ae, "slender": bool(lam_f > r_f or lam_w > r_w)}


def indep_phi_Mn(s, Lb_ft, Cb):
    """phi_b Mn (kip-ft): F2 yielding and LTB, F3 flange local buckling; minimum governs."""
    Zx, Sx, ry, rts, J, ho = s["Zx"], s["Sx"], s["ry"], s["rts"], s["J"], s["ho"]
    Mp, Mr = FY * Zx, 0.7 * FY * Sx
    Lb = Lb_ft * 12.0
    Lp = 1.76 * ry * _sqrt_E_Fy()
    x = J / (Sx * ho)                                                   # J c / (Sx ho), c = 1 for doubly symmetric I-shapes
    Lr = 1.95 * rts * (E / (0.7 * FY)) * math.sqrt(x + math.sqrt(x * x + 6.76 * (0.7 * FY / E) ** 2))
    if Lb <= Lp:
        m_ltb = Mp
    elif Lb <= Lr:
        m_ltb = min(Cb * (Mp - (Mp - Mr) * (Lb - Lp) / (Lr - Lp)), Mp)
    else:
        ratio = Lb / rts
        m_ltb = min(Cb * math.pi ** 2 * E / ratio ** 2 * math.sqrt(1 + 0.078 * x * ratio ** 2) * Sx, Mp)
    lam, lam_p, lam_r = s["bf/2tf"], 0.38 * _sqrt_E_Fy(), 1.0 * _sqrt_E_Fy()
    if lam <= lam_p:
        m_flb = Mp
    elif lam <= lam_r:
        m_flb = Mp - (Mp - Mr) * (lam - lam_p) / (lam_r - lam_p)
    else:
        kc = min(max(4.0 / math.sqrt(s["h/tw"]), 0.35), 0.76)
        m_flb = 0.9 * E * kc * Sx / lam ** 2
    return 0.90 * min(Mp, m_ltb, m_flb) / 12.0, {"Mp_kipft": Mp / 12.0, "ltb_kipft": m_ltb / 12.0, "flb_kipft": m_flb / 12.0}


def indep_phi_Vn(s):
    """G2.1 web shear of a rolled I-shape (unstiffened)."""
    Aw, htw = s["d"] * s["tw"], s["h/tw"]
    if htw <= 2.24 * _sqrt_E_Fy():
        return 1.00 * 0.6 * FY * Aw
    kv = 5.34
    lim = 1.10 * math.sqrt(kv * E / FY)
    cv1 = 1.0 if htw <= lim else lim / htw
    return 0.90 * 0.6 * FY * Aw * cv1


def indep_phi_Tn(s, An=None, U=None):
    """D2: yielding on the gross area, rupture on the effective net area."""
    out = {"tension_yield": 0.90 * FY * s["A"]}
    if An is not None and U is not None:
        out["tension_rupture"] = 0.75 * FU * An * U
    return out


# ------------------------------------------------------------------------------------------------ independent section filter + utilization
def _admissible(case):
    c = case.constraints
    labels = []
    for lab in shapes.w_shapes().index:
        depth = int(re.match(r"W(\d+)X", lab).group(1))
        if c.nominal_depth_in is not None and depth != c.nominal_depth_in:
            continue
        if c.nominal_depth_in is None and c.max_depth_in is not None and depth > c.max_depth_in:
            continue
        labels.append(lab)
    return labels


def indep_checks(case, label):
    """{check name: (demand, capacity, utilization)} for one section, computed here. Only the checks the case has demands for."""
    s = shapes.get(label)
    d, out = case.demands, {}
    mt = case.member_type
    if mt == "compression" and d.Pu_kip is not None:
        lc = case.effective_lengths()
        cap = indep_phi_Pn(s, lc["Lcx_ft"], lc["Lcy_ft"])[0]
        out["compression"] = (d.Pu_kip, cap, d.Pu_kip / cap)
    if mt == "flexure":
        if d.Mu_kipft is not None:
            Cb = case.geometry.Cb if case.geometry.Cb is not None else 1.0
            cap = indep_phi_Mn(s, case.geometry.Lb_ft, Cb)[0]
            out["flexure"] = (d.Mu_kipft, cap, d.Mu_kipft / cap)
        if d.Vu_kip is not None:
            cap = indep_phi_Vn(s)
            out["shear"] = (d.Vu_kip, cap, d.Vu_kip / cap)
        if case.constraints.Ix_min_in4 is not None:
            out["deflection"] = (case.constraints.Ix_min_in4, float(s["Ix"]), case.constraints.Ix_min_in4 / float(s["Ix"]))
    if mt == "shear" and d.Vu_kip is not None:
        cap = indep_phi_Vn(s)
        out["shear"] = (d.Vu_kip, cap, d.Vu_kip / cap)
    if mt == "tension" and d.Pu_kip is not None:
        want = case.requested_limit_states or ["tension_yield", "tension_rupture"]
        caps = indep_phi_Tn(s, case.net_section.An_in2, case.net_section.U)
        cap = min(caps[k] for k in want if k in caps)
        out["tension"] = (d.Pu_kip, cap, d.Pu_kip / cap)
    return out


def indep_strength(case, label):
    """The one strength a check_given_section question asks for: (quantity name, value, unit)."""
    s = shapes.get(label)
    g = case.geometry
    if case.member_type == "tension":
        want = case.requested_limit_states or ["tension_yield", "tension_rupture"]
        caps = indep_phi_Tn(s, case.net_section.An_in2, case.net_section.U)
        k = min((k for k in want if k in caps), key=lambda k: caps[k])
        return f"phiPn ({k})", caps[k], "kip"
    if case.member_type == "compression":
        lc = case.effective_lengths()
        return "phiPn", indep_phi_Pn(s, lc["Lcx_ft"], lc["Lcy_ft"])[0], "kip"
    if case.member_type == "flexure":
        return "phiMn", indep_phi_Mn(s, g.Lb_ft, g.Cb if g.Cb is not None else 1.0)[0], "kip-ft"
    return "phiVn", indep_phi_Vn(s), "kip"


def _close(a, b):
    return abs(a - b) <= REL_TOL * max(abs(b), 1e-12)


# ------------------------------------------------------------------------------------------------ the checks
def _rec(checks, cid, desc, passed, detail):
    checks.append({"id": cid, "description": desc, "passed": bool(passed), "detail": detail})


def verify_calculation(case, plan, calc):
    """V1-V4. Returns {"status": "verified" | "failed" | "not_applicable", "checks": [...], "failed": [ids]}."""
    checks = []
    if calc.get("status") != "computed":
        return {"status": "not_applicable", "checks": [], "failed": []}
    ev = (calc.get("evaluated") or [None])[0]

    # V1 completeness
    missing_ls = [p["id"] for p in plan if p["required"] and not (ev and p["id"] in ev["limit_states"] and ev["limit_states"][p["id"]].get("evaluated"))]
    unavailable = [p["id"] for p in plan if not p["inputs_available"]]
    if calc.get("answer_section") is None:
        _rec(checks, "V1", "every required limit state was evaluated", True, "no section was recommended; nothing to complete (see V4)")
    else:
        _rec(checks, "V1", "every required limit state was evaluated", not missing_ls and not unavailable,
             f"required: {[p['id'] for p in plan]}; missing from the Calculate output: {missing_ls}; inputs unavailable: {unavailable}")

    label = calc.get("answer_section")
    if label is None:
        # selection without a result: V4 still applies (an exhaustive independent scan must also find nothing)
        passers = [lab for lab in _admissible(case) if indep_checks(case, lab) and max(v[2] for v in indep_checks(case, lab).values()) <= 1.0]
        _rec(checks, "V4", "independent exhaustive scan agrees that no admissible section passes", not passers,
             f"{len(passers)} admissible section(s) pass in the independent scan" + (f", lightest {min(passers, key=lambda l: float(shapes.get(l)['W']))}" if passers else ""))
        return _finish(checks)

    # V3 (existence) first: the other recomputations need the row
    exists = label in shapes.w_shapes().index
    _rec(checks, "V3a", "the section exists in the AISC Shapes Database (W-shapes)", exists, f"{label}: {'found' if exists else 'NOT in the database'}")
    if not exists:
        return _finish(checks)

    if case.task == "check_given_section":
        qty, val, unit = indep_strength(case, label)
        got = calc["answer"]["value"]
        _rec(checks, "V2", "governing strength recomputed independently matches", _close(got, val),
             f"Calculate {got:.4f} {unit} vs independent {val:.4f} {unit} ({qty}); relative difference {abs(got - val) / val * 100:.3f}% (tolerance {REL_TOL * 100:g}%)")
        ic = indep_checks(case, label)
        if ic:
            util = max(v[2] for v in ic.values())
            same = calc["evaluated"][0]["utilization"] is not None and _close(calc["evaluated"][0]["utilization"], util)
            _rec(checks, "V3b", "utilization recomputed independently matches", same,
                 f"Calculate {calc['evaluated'][0]['utilization']:.4f} vs independent {util:.4f}")
        else:
            _rec(checks, "V3b", "pass/fail against a demand", True, "no demand was given, so there is nothing to pass or fail; the strength alone is reported")
        return _finish(checks)

    # selection
    ic = indep_checks(case, label)
    bad = {}
    for name, (dem, cap, util) in ic.items():
        c_calc = ev["checks"].get(name)
        if c_calc is None or not _close(c_calc["capacity"], cap):
            bad[name] = {"calculate": None if c_calc is None else c_calc["capacity"], "independent": cap}
    _rec(checks, "V2", "every capacity of the recommended section recomputed independently matches", ic and not bad,
         "; ".join(f"{n}: independent capacity {cap:.3f}, utilization {util:.4f}" for n, (dem, cap, util) in ic.items()) + (f"; MISMATCH {bad}" if bad else ""))
    worst = max((v[2] for v in ic.values()), default=None)
    _rec(checks, "V3b", "the recommended section passes every required check (independent recompute, utilization <= 1)", worst is not None and worst <= 1.0,
         f"largest utilization {worst:.4f}" if worst is not None else "no check could be evaluated")
    # V4: no strictly lighter admissible section passes
    pw = float(shapes.get(label)["W"])
    lighter_pass = []
    for lab in _admissible(case):
        if float(shapes.get(lab)["W"]) < pw:
            c = indep_checks(case, lab)
            if c and max(v[2] for v in c.values()) <= 1.0:
                lighter_pass.append(lab)
    _rec(checks, "V4", "no lighter admissible section passes (independent exhaustive scan)", not lighter_pass,
         f"scanned {sum(1 for lab in _admissible(case) if float(shapes.get(lab)['W']) < pw)} lighter admissible sections; passing: {lighter_pass or 'none'}")
    return _finish(checks)


def _finish(checks):
    failed = [c["id"] for c in checks if not c["passed"]]
    return {"status": "failed" if failed else "verified", "checks": checks, "failed": failed}


# ------------------------------------------------------------------------------------------------ numbers in the report
_NUM = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d[\d,]*(?:\.\d+)?")


SKIPPED_SECTIONS = ("Provisions cited", "Verification")


def split_report(report_md):
    """(body, excluded): the 'Provisions cited' block (section numbers from the checks map, checked separately by check_citations) and the
    'Verification' block (the verifier's own output) are excluded from the numeric scan. Everything else must trace to the inputs or Calculate output."""
    excluded, body = [], report_md
    for title in SKIPPED_SECTIONS:
        m = re.search(rf"^## {title}.*?(?=^## |\Z)", body, flags=re.S | re.M)
        if m:
            excluded.append(m.group(0))
            body = body.replace(m.group(0), "")
    return body, "\n".join(excluded)


def numbers_in(text):
    t = re.sub(r"\bW\d+[Xx]\d+(?:\.\d+)?\b", " ", text)           # section labels
    t = re.sub(r"\bA992\b|\bAISC 360-22\b|\bANSI/AISC 360-22\b|\bL/\d+\b", " ", t)
    t = re.sub(r"\^\d+", " ", t)                                    # exponents in units (in^2, in^4)
    out = []
    for m in _NUM.finditer(t):
        tok = m.group(0).replace(",", "")
        decimals = len(tok.split(".")[1]) if "." in tok else 0
        try:
            out.append((tok, float(tok), decimals))
        except ValueError:
            pass
    return out


def collect_numbers(obj, acc=None):
    acc = [] if acc is None else acc
    if isinstance(obj, bool) or obj is None:
        return acc
    if isinstance(obj, (int, float)):
        if not (isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj))):
            acc.append(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            collect_numbers(v, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            collect_numbers(v, acc)
    return acc


def _matches(value, decimals, allowed):
    tol = 0.5 * 10 ** (-decimals) + 1e-9
    return any(abs(v - value) <= tol for v in allowed) or any(abs(abs(v) - abs(value)) <= tol for v in allowed)


def check_report_numbers(report_md, source_objects):
    """V5. Every number in the report body (outside the citations block) must equal, to the precision shown, a number in the inputs or the tool outputs."""
    allowed = []
    for o in source_objects:
        collect_numbers(o, allowed)
    body, cites = split_report(report_md)
    unmatched = [tok for tok, val, dec in numbers_in(body) if not _matches(val, dec, allowed)]
    return unmatched, len(numbers_in(body))


def check_citations(report_md, allowed_sections):
    """The only section numbers cited are those in the checks map for this case."""
    m = re.search(r"^## Provisions cited.*?(?=^## |\Z)", report_md, flags=re.S | re.M)
    cited = set(re.findall(r"§\s*([A-Z]\d+(?:\.\d+)?(?:\([a-z]\))?)", m.group(0) if m else ""))
    allowed = {a for a in allowed_sections}
    return sorted(cited - allowed)


def check_summary_numbers(summary, report_md):
    """V6. Every number in the optional LLM summary must already appear in the report body."""
    body, _ = split_report(report_md)
    allowed = [v for _, v, _ in numbers_in(body)]
    return [tok for tok, val, dec in numbers_in(summary) if not _matches(val, dec, allowed)]


def verify_report(report_md, summary, source_objects, plan):
    checks = []
    unmatched, n = check_report_numbers(report_md, source_objects)
    _rec(checks, "V5", "every number in the report comes from a tool output or a stated input", not unmatched, f"all report numbers checked; not traced: {unmatched or 'none'}")
    secs = {sec.strip() for p in plan for sec in p["aisc"].split(", ")}
    extra = check_citations(report_md, secs)
    _rec(checks, "V5b", "every cited AISC section is in the required-checks map for this case", not extra, f"cited outside the map: {extra or 'none'}")
    if summary:
        bad = check_summary_numbers(summary, report_md)
        _rec(checks, "V6", "every number in the plain-language summary already appears in the report", not bad, f"not in the report: {bad or 'none'}")
    return checks
