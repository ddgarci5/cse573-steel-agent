"""Root-cause analysis of every NOT-correct run of System C (LLM only, no tools) and of the agent slice, from EXISTING saved outputs only.

No LLM or network call is made. Inputs (all under results/):
  System C   system_c_pilot_voyager_<model>_<ts>            1,500-token cap   (qwen38-27b, gemma4-31b-it)
             system_c_pilot_voyager_<model>_cap4000_<ts>    4,000-token cap   (newest timestamp of each is used)
             system_c_pilot_<ts>                            local qwen3.5:9b snapshot, 1,500 cap (17 runs)
             each: raw/*.json (full response), scores.csv (frozen scorer, sha256 prefix c8e7959deb92), summary.json
  Agent      first_slice_20261113T045951Z/<model>/ (v1: scores.csv, error_trace.csv, summary.json)
             newest first_slice_v2_*/<model>/ (scores_v2_leaves.csv, only if present; skipped otherwise)
             newest pipeline_eval_*/ (only if the expected files exist; skipped otherwise)
  Problems   datasets/C_benchmark/design_examples_strength.json and design_examples_selection.json; section properties from the AISC Shapes
             Database through steelagent/steelagent/shapes.py (shapes.get, shapes.FIELDS).

A run is NOT correct when: strength = not within 1% of the published AISC value (a run with no final answer counts); selection = not the
published section (a run with no final answer counts). Agent runs: the saved `correct` column.

RULES (each not-correct run gets exactly ONE root cause; the FIRST rule that fires wins; the order is fixed here, before the counts were looked at):
  R1 truncation_or_no_answer   no parsed final answer (finish_reason "length", or the scorer's no_answer / refusal flags). Sub-label kept:
                               truncated (finish_reason length) / refusal flagged by the scorer / stopped without a FINAL ANSWER line.
                               Agent runs: extraction invalid or truncated.
  R2 nonexistent_section       selection only: the final-answer section is not in the AISC Shapes Database (scorer `exists` False).
  R3 section_property_recall   the working states a section property (A, d, bf, tw, tf, rx, ry, Zx, Sx, Ix, Zy, Sy, Iy, J, Cw, rts, ho, h/tw, bf/2tf)
                               that disagrees with the AISC Shapes Database. Detection: "symbol = number" pairs are parsed from the raw text (LaTeX
                               stripped; pairs inside an expression such as "Fy Zx = 50 x 111" are skipped); each pair is attributed to the most
                               recent W-shape label in the text (strength problems: the problem's own section until another label appears). A value
                               is WRONG when |stated - database| exceeds max(1% of the database value, half of the last stated digit; trailing
                               zeros of integers are not significant).
                               Strength problems: the wrong values are fed back into the validated solver (steelagent/) in place of the database
                               values ("what would correct formulas give with the model's own inputs"). The wrong properties are MATERIAL when that
                               substituted result differs from the published value by more than 1% (a wrong rx that does not govern is immaterial).
                               R3 fires when they are material AND the substituted result reproduces the model's own number within 1%.
                               Selection problems: a wrong stated property is causal when it belongs to (i) the published (correct) section, (ii) the
                               model's answer when that answer fails a System A check, or (iii) a section that passes every System A check and is
                               lighter than the model's answer (the model wrongly rejected it).
  R4 wrong_limit_state         strength only: the model's governing limit state is wrong: the frozen scorer's value-based flag `wrong_limit_state`
                               (its answer equals the value of another limit state), or its text flag `wrong_limit_state_stated` (beams: plastic
                               yielding / inelastic LTB / elastic LTB / flange local buckling), or, columns only, our own text detection of
                               "<x|y|weak|strong>-axis ... governs/controls" (last statement) compared with the solver's governing axis.
  R3b section_property_recall  (partial) a material wrong property is present, no limit-state evidence, but the model's number is not reproduced by
                               the wrong properties alone (the model also applied a wrong formula or limit length). Reported separately in 2.4.
  R5 incomplete_search         selection only: the answer exists, no causal wrong property was found, and the published section is never mentioned in
                               the working (the lightest section was never a candidate).
  R6 arithmetic                everything else with a final answer: properties right or immaterial, limit state not flagged, number wrong.
                               Selection: the published section was considered but rejected, or the pick fails a System A check, with right properties.
  R7 extraction_field_error    agent runs only: the saved error_class is "extraction error" (extracted DesignCase differs from gold).
  R8 other                     anything the rules cannot place. Agent runs: saved error_class solver / routing / unexplained.
Runs whose class was set after reading the raw response are in MANUAL below (reason per run) and carry decided_by = "manual (override)" when the class
differs from the automatic one, "manual (confirmed)" when it equals it. The script also reruns the classification with a 2% property tolerance
(section 2.7 of the .md) and asserts that every group total equals the count derived from its saved summary.json.

Usage (repo root):  .venv/Scripts/python.exe eval/error_analysis.py
Outputs: results/error_analysis.md, results/error_analysis_runs.csv
"""
import json
import re
import sys
from collections import Counter, OrderedDict
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "results"
sys.path.insert(0, str(ROOT / "steelagent"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import system_c_pilot as S  # noqa: E402  (parsing helpers only; no network call is made)
from steelagent import shapes  # noqa: E402
from steelagent.compression import compression_strength as C_STR  # noqa: E402
from steelagent.flexure import flexure_strength as F_STR, shear_strength as V_STR  # noqa: E402
from steelagent.tension import tension_strength as T_STR  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # pragma: no cover
    pass

CAUSES = ["truncation_or_no_answer", "nonexistent_section", "section_property_recall", "wrong_limit_state",
          "incomplete_search", "arithmetic", "extraction_field_error", "other"]
TOL_REL, TOL_REL_SENS = 0.01, 0.02

# Manual decisions after reading the raw response: key = "<model>|<cap>|<problem id>|r<repeat>" -> (cause, one-line reason).
# If the cause equals the automatic one the run is a manual CONFIRMATION, otherwise a manual OVERRIDE. Every key is asserted to be a not-correct run.
MANUAL = {
    "qwen3.5:9b|1500|D.1-yield|r1": ("section_property_recall", "states 'Standard A_g for W8x21 = 5.46 in^2' (database 6.16); 0.9*50*5.46 = 246 = its answer. The sentence form was not caught by the symbol parser."),
    "qwen3.5:9b|1500|D.1-yield|r2": ("section_property_recall", "same: A_g = 5.46 in^2 (database 6.16), then 0.9*50*5.46 = 246."),
    "qwen38-27b|4000|F.1-2B|r1": ("section_property_recall", "r_y = 1.99 (database 1.65) and J = 0.36 (database 1.24) are used directly in Lp and Lr (r_y used where Lr needs r_ts); the substitution test is uninformative because the errors partly cancel (solver with these values 302 vs published 304)."),
    "qwen38-27b|4000|D.1-yield|r1": ("section_property_recall", "confirmed by reading: 'Gross Area (A_g) = 6.26' (database 6.16), arithmetic after that is right."),
    "qwen38-27b|4000|E.1C|r1": ("arithmetic", "confirmed by reading: ry = 3.74 and A = 38.8 are within tolerance; 0.658^1.6186 is written as 0.5236 (true 0.508), the wrong rx (6.12) does not govern."),
    "qwen38-27b|4000|E.1D|r3": ("arithmetic", "confirmed by reading: 0.658^0.6064 is written as 0.7636 (true 0.776); x axis governs, rx and A are right."),
    "qwen38-27b|1500|E.1D|r3": ("arithmetic", "confirmed by reading: same slip, 0.658^0.6064 = 0.7636 (true 0.776)."),
    "qwen38-27b|4000|E.1A|r2": ("section_property_recall", "confirmed by reading: r_y of W14x120/145/170/193/213/233 stated as about 2.45 to 2.52 in (database 3.7 to 4.1), so every lighter section is rejected."),
    "qwen38-27b|4000|F.1-3B|r2": ("wrong_limit_state", "confirmed by reading: its own L_r (19.99 ft, from a wrong formula) puts L_b = 17.5 ft in the inelastic zone; the real zone is elastic LTB."),
    "qwen38-27b|4000|F.3A|r1": ("incomplete_search", "confirmed by reading: candidate list never contains W21x48; W21x50 passes."),
    "qwen38-27b|4000|F.4|r3": ("incomplete_search", "confirmed by reading: candidate list never contains W24x55; it states 'Let's re-verify if there are any lighter beams ... that might have been missed' and still does not add it."),
    "qwen38-27b|1500|F.1-3B|r3": ("section_property_recall", "partial, confirmed by reading: rts, J wrong (material) but it also states Lp = 5.02 ft, Lr = 13.4 ft without derivation and uses an invented elastic-LTB equation; the number (153.7) is not reproduced by the wrong properties alone."),
    "qwen38-27b|4000|F.1-1B|r1": ("section_property_recall", "partial, confirmed by reading: Zx = 98.3 (database 101), h/tw = 16.97 and then treats the web as slender with an invented limit; the number (325.9) is not reproduced by the wrong properties alone."),
    "gemma4-31b-it|1500|F.3A|r1": ("incomplete_search", "confirmed by reading: candidates listed are W18x50/53, W16x57, W21x44/50, W24x55; W21x48 is never listed."),
    "gemma4-31b-it|1500|G.1B|r1": ("section_property_recall", "confirmed by reading: 'Web thickness (t_w) approx 0.350 in' (database 0.430); Aw = d*tw is then computed correctly."),
    "gemma4-31b-it|1500|E.1C|r3": ("section_property_recall", "confirmed by reading: r_y = 3.70 (database 3.76, 1.6% low) drives KL/r; borderline, it flips to arithmetic at a 2% tolerance."),
    "gemma4-31b-it|1500|F.1-2B|r1": ("section_property_recall", "partial, confirmed by reading: Ix, Sx, Zx, J wrong (Zx = 111 vs 101) and Lr recalled as '17.4 ft (Standard value for W18x50)'; number not reproduced by the properties alone."),
    "gemma4-31b-it|4000|F.3A|r1": ("nonexistent_section", "confirmed by reading: it lists 'W24x45' (not in the database) as the lightest candidate."),
    "gemma4-31b-it|4000|F.4|r1": ("section_property_recall", "confirmed by reading: W21x55 stated with Ix = 1,280 in^4 (database 1,140), so it passes the 1,260 deflection limit on paper only."),
}

# Verbatim quotes shown in the .md: (model, cap, problem id, repeat, exact substring of the raw response or None for the last words, cause).
# Every substring is asserted to occur in the raw response and to be at most 25 words.
QUOTES = [
    ("gemma4-31b-it", 1500, "G.1B", 1, r"Web thickness ($t_w$) $\approx 0.350$ in.", "section_property_recall"),
    ("qwen38-27b", 4000, "D.1-yield", 1, "Gross Area ($A_g$) = 6.26", "section_property_recall"),
    ("gemma4-31b-it", 1500, "F.3B", 1, r"$Z_x \approx 114 \text{ in}^3$ (Plastic Section Modulus)", "section_property_recall"),
    ("qwen38-27b", 4000, "E.1A", 2, r"$r_y = 2.46 \text{ in}$", "section_property_recall"),
    ("gemma4-31b-it", 4000, "F.3A", 1, r"W24x45: $Z_x \approx 107 \text{ in}^3$ (Satisfies $Z_x$, weight = 45 plf)", "nonexistent_section"),
    ("qwen38-27b", 4000, "F.1-3B", 2, "the beam is in the **inelastic lateral-torsional buckling** range", "wrong_limit_state"),
    ("qwen38-27b", 4000, "E.1C", 1, r"0.658^{1.6186} \approx 0.5236", "arithmetic"),
    ("qwen38-27b", 1500, "E.1D", 3, r"0.658^{0.6064} \approx 0.7636", "arithmetic"),
    ("gemma4-31b-it", 1500, "F.3A", 1, "Comparing W21x50 (50 plf) to W18x53 (53 plf), the W21x50 is the lighter section.", "incomplete_search"),
    ("qwen38-27b", 4000, "F.4", 3, "Let's re-verify if there are any lighter beams between 55 and 62 lb/ft that might have been missed", "incomplete_search"),
    ("qwen3.5:9b", 1500, "E.1C", 1, None, "truncation_or_no_answer"),
    ("qwen38-27b", 1500, "F.1-2B", 1, None, "truncation_or_no_answer"),
]

# ---------------------------------------------------------------- inputs
SYSTEM_C_DIR_RE = re.compile(r"^system_c_pilot_voyager_(?P<model>.+?)(?P<cap>_cap4000)?_(?P<ts>\d{8}T\d{6}Z)$")
MODELS = ["qwen38-27b", "gemma4-31b-it"]


def find_system_c_runs():
    runs, best = OrderedDict(), {}
    for d in sorted(RES.iterdir()):
        m = SYSTEM_C_DIR_RE.match(d.name)
        if m and d.is_dir():
            key = (m["model"], 4000 if m["cap"] else 1500)
            if key not in best or d.name > best[key].name:
                best[key] = d
    for cap in (1500, 4000):
        for model in MODELS:
            if (model, cap) in best:
                runs[f"System C / {cap:,}-token cap / {model}"] = dict(dir=best[(model, cap)], model=model, cap=cap, system="C")
    local = RES / "system_c_pilot_20261112T004145Z"
    if local.is_dir():
        runs["System C / 1,500-token cap / qwen3.5:9b (local snapshot)"] = dict(dir=local, model="qwen3.5:9b", cap=1500, system="C")
    return runs


# ---------------------------------------------------------------- property parsing
SYMS = OrderedDict([  # database column -> regex of the symbol (applied to the per-line normalised text)
    ("A", r"A(?:_?g)?"), ("d", r"d"), ("bf", r"b_?f"), ("tw", r"t_?w"), ("tf", r"t_?f"),
    ("rx", r"r_?x"), ("ry", r"r_?y"), ("Zx", r"Z_?x"), ("Zy", r"Z_?y"), ("Sx", r"S_?x"), ("Sy", r"S_?y"),
    ("Ix", r"I_?x"), ("Iy", r"I_?y"), ("J", r"J"), ("Cw", r"C_?w"), ("rts", r"r_?ts"), ("ho", r"h_?o"),
    ("h/tw", r"h\s*/\s*t_?w"), ("bf/2tf", r"b_?f\s*/\s*\(?2\s*\*?\s*t_?f\)?"),
])
WORDS = {"A": r"(?:gross\s+)?area", "d": r"depth", "tw": r"web\s+thickness", "tf": r"flange\s+thickness", "bf": r"flange\s+width"}
NUM = r"(\d+(?:\.\d+)?)"
PROP_RES = []
for col, sym in SYMS.items():
    PROP_RES.append((col, re.compile(rf"(?<![A-Za-z0-9_\\/]){sym}\)?\s*(?:=|≈|:|~)\s*{NUM}")))
    if col in WORDS:
        PROP_RES.append((col, re.compile(rf"(?i)\b{WORDS[col]}\b\s*(?:\([^)]*\))?\s*(?:=|≈|:|~)\s*{NUM}")))
LABEL_RE = re.compile(r"\bW\s?(\d{1,2})\s*[xX×*]\s*(\d{1,3})\b")


def norm_line(t):
    t = t.replace("$", "")
    t = re.sub(r"\\(?:text|mathrm|mathbf|textbf|mathit)\{([^}]*)\}", r"\1", t)
    t = re.sub(r"\\(?:left|right|,|;|!|quad)", " ", t)
    t = t.replace("\\approx", "≈").replace("\\simeq", "≈").replace("\\times", "*").replace("\\cdot", "*")
    t = re.sub(r"_\{([^}]*)\}", r"_\1", t)
    t = t.replace("**", "").replace("\\", "")
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    return t


def decimals(s):
    return len(s.split(".")[1]) if "." in s else 0


def half_unit(s):
    if "." in s:
        return 0.5 * 10 ** (-decimals(s))
    stripped = s.rstrip("0")
    return 0.5 * 10 ** (len(s) - len(stripped)) if stripped else 0.5


def parse_properties(raw, default_label):
    """Yield dicts {line, label, col, stated, text, db, wrong(rel tol function)} for every 'symbol = number' pair found in the raw response."""
    out, label = [], default_label
    for i, raw_line in enumerate(raw.splitlines()):
        line = re.sub(r"^\s*(?:[*\-•]|\d+\.)\s+", "", norm_line(raw_line))
        ev = []
        for m in LABEL_RE.finditer(line):
            ev.append((m.start(), "label", f"W{m.group(1)}X{m.group(2)}"))
        for col, rx in PROP_RES:
            for m in rx.finditer(line):
                before = line[max(0, m.start() - 14): m.start()].lower()
                if re.search(r"req|min|need", before):
                    continue
                # the symbol must start a statement, not sit inside an expression such as "F_y Z_x = 50 * 111" or "2t_f = 18.0 - ..."
                if re.search(r"(?:[*/+^=<>]|\s-|[A-Za-z]_[A-Za-z0-9]+|\d)\s*$", line[:m.start()]):
                    continue
                if re.match(r"\s*[*/^+]", line[m.end():]):
                    continue
                ev.append((m.start(), "prop", (col, m.group(1))))
        for pos, kind, val in sorted(ev, key=lambda e: (e[0], e[1] != "label")):
            if kind == "label":
                label = val
            else:
                col, txt = val
                out.append(dict(line=i, raw_line=raw_line, label=label, col=col, text=txt, stated=float(txt)))
    return out


def db_value(label, col):
    try:
        v = shapes.get(label)[col]
    except KeyError:
        return None
    return float(v) if pd.notna(v) else None


def is_wrong(p, tol):
    db = db_value(p["label"], p["col"]) if p["label"] else None
    if db is None:
        return None  # unknown section or column: cannot judge
    return abs(p["stated"] - db) > max(tol * abs(db), half_unit(p["text"]) + 1e-9)


# ---------------------------------------------------------------- strength / selection helpers
def load_cases():
    st = json.loads((S.C_DIR / "design_examples_strength.json").read_text(encoding="utf-8"))["cases"]
    se = json.loads((S.C_DIR / "design_examples_selection.json").read_text(encoding="utf-8"))["cases"]
    return {c["id"]: c for c in st}, {c["id"]: c for c in se}


def solver_value(case, s):
    i, chk = case["inputs"], case["check"]
    if chk == "tension_yield":
        return T_STR(s)["phiPn_yield"]
    if chk == "tension_rupture":
        return T_STR(s, i["An_in2"], i["U"])["phiPn_rupture"]
    if chk == "compression":
        return C_STR(s, i["Lcx_ft"], i["Lcy_ft"])["phiPn"]
    if chk == "flexure":
        return F_STR(s, i["Lb_ft"], i["Cb"])["phiMn"]
    return V_STR(s)["phiVn"]


AXIS_RE = [
    re.compile(r"\b([xy])\s*-?\s*axis\b[^.\n]{0,60}\b(?:governs|controls|governing|controlling|is critical)", re.I),
    re.compile(r"\b(?:governs|controls)\b[^.\n]{0,30}\b([xy])\s*-?\s*axis\b", re.I),
    re.compile(r"\b(weak|minor)\s*-?\s*axis\b[^.\n]{0,60}\b(?:governs|controls|governing|controlling)", re.I),
    re.compile(r"\b(strong|major)\s*-?\s*axis\b[^.\n]{0,60}\b(?:governs|controls|governing|controlling)", re.I)]


def stated_axis(raw):
    """Last governing buckling axis the working states ('x' or 'y'), or None."""
    best = None
    for line in raw.splitlines():
        t = norm_line(line)
        for k, rx in enumerate(AXIS_RE):
            for m in rx.finditer(t):
                g = m.group(1).lower()
                ax = g if g in "xy" and len(g) == 1 else ("y" if g in ("weak", "minor") else "x")
                best = ax
    return best


def classify_strength(rec, row, case, tol):
    """Return (cause, detail dict) for a not-correct strength run with a final answer."""
    raw = rec["response"] or ""
    det = {}
    props = parse_properties(raw, case["shape"])
    wrong = [p for p in props if is_wrong(p, tol)]
    last_wrong = OrderedDict()
    for p in wrong:
        if p["label"] == case["shape"]:
            last_wrong[p["col"]] = p
    det["wrong_props"] = "; ".join(f"{p['col']}={p['text']} (db {db_value(p['label'], p['col']):g})" for p in last_wrong.values())
    det["n_props_parsed"] = len(props)
    det["wrong_prop_lines"] = " || ".join(p["raw_line"].strip() for p in last_wrong.values())
    s = shapes.get(case["shape"]).copy()
    material, explained = False, False
    if last_wrong:
        for col, p in last_wrong.items():
            s[col] = p["stated"]
        p_sub = solver_value(case, s)
        pub = row["published"]
        det["solver_with_stated_props"] = round(p_sub, 3)
        det["final_vs_substituted_pct"] = round(100 * (row["parsed"] - p_sub) / p_sub, 2)
        material = abs(p_sub - pub) / pub > 0.01
        explained = abs(row["parsed"] - p_sub) / p_sub <= 0.01
    det["wrong_props_material"] = bool(material)
    det["property_explains_final"] = bool(material and explained)
    ls_val = row.get("wrong_limit_state")
    ls_txt = row.get("wrong_limit_state_stated")
    ls_axis = None
    if case["check"] == "compression":
        exp_axis = C_STR(shapes.get(case["shape"]), case["inputs"]["Lcx_ft"], case["inputs"]["Lcy_ft"])["governing_axis"]
        got = stated_axis(raw)
        det["stated_axis"], det["expected_axis"] = got, exp_axis
        ls_axis = (got is not None and got != exp_axis)
    ls_wrong = (isinstance(ls_val, str) and bool(ls_val)) or ls_txt is True or ls_axis is True
    det["limit_state_evidence"] = "; ".join(x for x in [ls_val if isinstance(ls_val, str) else "",
                                                          "stated beam limit state differs from System A" if ls_txt is True else "",
                                                          "stated governing axis differs from System A" if ls_axis else ""] if x)
    det["also_wrong_limit_state"] = bool(ls_wrong)
    det["also_wrong_property_any"] = bool(last_wrong)
    if material and explained:       # R3: the stated wrong values, run through the validated solver, reproduce the model's number
        return "section_property_recall", det
    if ls_wrong:                     # R4
        return "wrong_limit_state", det
    if material:                     # R3 (partial): wrong material property, number not fully reproduced by it (the model made a second error)
        return "section_property_recall", det
    return "arithmetic", det


def classify_selection(rec, row, case, tol):
    raw = rec["response"] or ""
    det = {}
    ans, pub = row["parsed"], row["published"]
    props = parse_properties(raw, None)
    # A wrong stated property counts as causal only if it can have changed the pick: the property belongs to (i) the published (correct) section,
    # (ii) the model's own answer when that answer fails a System A check, or (iii) a section that passes every System A check and is lighter than
    # the model's answer (the model wrongly rejected a valid lighter section). A wrong property of an answer that passes anyway (W21X50 for F.3A) is not causal.
    answer_fails = row.get("system_a_pass") == False  # noqa: E712
    ans_w = db_value(ans, "W") if ans else None

    def causal(label):
        if label == pub or (label == ans and answer_fails):
            return True
        c = S._system_a_check(label, case)
        w = c.get("weight")
        return bool(c["exists"] and c["passes"] and w is not None and ans_w is not None and w < ans_w)
    wrong = [p for p in props if p["label"] and is_wrong(p, tol) and causal(p["label"])]
    relevant = {p["label"] for p in wrong}
    det["wrong_props"] = "; ".join(f"{p['label']} {p['col']}={p['text']} (db {db_value(p['label'], p['col']):g})" for p in wrong)
    det["wrong_prop_lines"] = " || ".join(p["raw_line"].strip() for p in wrong)
    det["wrong_props_other_sections"] = "; ".join(f"{p['label']} {p['col']}={p['text']}" for p in props if p["label"] not in relevant and is_wrong(p, tol))
    nrm = "\n".join(norm_line(l) for l in raw.splitlines())
    pub_seen = any(f"W{m.group(1)}X{m.group(2)}" == pub for m in LABEL_RE.finditer(nrm))
    det["published_section_mentioned"] = pub_seen
    det["answer_system_a_pass"] = row.get("system_a_pass")
    if wrong:
        return "section_property_recall", det
    if not pub_seen:
        return "incomplete_search", det
    return "arithmetic", det


def classify_system_c(info, tol):
    d = info["dir"]
    df = pd.read_csv(d / "scores.csv")
    summ = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    strength, selection = load_cases()
    out = []
    for r in df.to_dict("records"):
        kind = r["kind"]
        rec = json.loads((d / "raw" / f"{r['id']}_r{r['repeat']}.json").read_text(encoding="utf-8"))
        correct = (r.get("within_1pct") is True or r.get("within_1pct") == True) if kind == "strength" else (r.get("exact_match") == True)  # noqa: E712
        if kind == "strength":
            r["published"] = float(r["published"])
            r["parsed"] = float(r["parsed"]) if pd.notna(r["parsed"]) else None
        base = dict(run_tag=d.name, model=info["model"], cap=info["cap"], id=r["id"], kind=kind, repeat=int(r["repeat"]), published=r["published"], final=r["parsed"],
                    err_pct=r.get("err_pct"), finish_reason=rec["done_reason"], eval_tokens=r["eval_tokens"], correct=bool(correct))
        if correct:
            out.append(base)
            continue
        det = {}
        no_answer = bool(r["no_answer"])
        if no_answer:
            cause = "truncation_or_no_answer"
            det["no_answer_kind"] = ("truncated (finish_reason length)" if rec["done_reason"] == "length" else
                                     ("refusal flagged by scorer" if r.get("refusal") is True else "stopped without a FINAL ANSWER line"))
            det["refusal_flag"] = bool(r.get("refusal") is True)
            # secondary: did the cut-off working already contain a wrong property?
            if kind == "strength":
                props = parse_properties(rec["response"] or "", strength[r["id"]]["shape"])
                det["also_wrong_property_any"] = any(p["label"] == strength[r["id"]]["shape"] and is_wrong(p, tol) for p in props)
        elif kind == "selection" and r.get("exists") == False:  # noqa: E712
            cause = "nonexistent_section"
        elif kind == "strength":
            cause, det = classify_strength(rec, r, strength[r["id"]], tol)
        else:
            cause, det = classify_selection(rec, r, selection[r["id"]], tol)
        base.update(auto_cause=cause, cause=cause, decided_by="auto", detail=det)
        out.append(base)
    return df, summ, out


def agent_rows(model_dir, scores_name, label):
    df = pd.read_csv(model_dir / scores_name)
    out = []
    for r in df.to_dict("records"):
        base = dict(run_tag=label, id=r["id"], kind=r["kind"], repeat=int(r["repeat"]), published=r.get("published"), final=r.get("final"),
                    err_pct=r.get("err_pct"), finish_reason="length" if r.get("truncated") is True else "stop",
                    eval_tokens=r.get("completion_tokens"), correct=bool(r["correct"]))
        if base["correct"]:
            out.append(base)
            continue
        det = {"extraction_status": r.get("extraction_status"), "wrong_fields": r.get("wrong_fields"), "route_status": r.get("route_status"),
               "missing": r.get("missing"), "saved_error_class": r.get("error_class")}
        ec = r.get("error_class")
        if r.get("extraction_status") == "invalid" or r.get("truncated") is True:
            cause = "truncation_or_no_answer"
        elif ec == "extraction error":
            cause = "extraction_field_error"
        else:
            cause = "other"
            det["other_reason"] = f"saved error_class = {ec}"
        base.update(auto_cause=cause, cause=cause, decided_by="auto", detail=det)
        out.append(base)
    return df, out


def newest(pattern):
    ds = sorted(p for p in RES.glob(pattern) if p.is_dir() and "ABORTED" not in p.name)
    return ds[-1] if ds else None


def main():
    used, skipped = [], []
    groups = OrderedDict()   # group label -> list of row dicts
    expected_failed = {}     # group label -> expected number of not-correct runs from the SAVED summary.json
    expected_runs = {}
    sens = {}

    # ---- System C
    runs = find_system_c_runs()
    for label, info in runs.items():
        df, summ, rows = classify_system_c(info, TOL_REL)
        _, _, rows2 = classify_system_c(info, TOL_REL_SENS)
        for a, b in zip(rows, rows2):
            if not a["correct"]:
                sens.setdefault(label, []).append((a["run_tag"], a["id"], a["repeat"], a["cause"], b["cause"]))
        groups[label] = rows
        expected_runs[label] = summ["runs"]
        expected_failed[label] = (summ["strength"]["runs"] - summ["strength"]["within_1pct"]) + (summ["selection"]["runs"] - summ["selection"]["exact_match_published"])
        used.append(str(info["dir"].relative_to(ROOT)))

    # ---- Agent slice v1
    v1 = RES / "first_slice_20261113T045951Z"
    for model in MODELS:
        md = v1 / model
        if (md / "scores.csv").exists():
            summ = json.loads((md / "summary.json").read_text(encoding="utf-8"))
            _, rows = agent_rows(md, "scores.csv", f"{v1.name}/{model}")
            label = f"Agent slice v1 / {model}"
            groups[label] = rows
            expected_runs[label] = summ["runs"]
            expected_failed[label] = summ["runs"] - summ["final_correct_total"]
            used.append(str(md.relative_to(ROOT)))
        else:
            skipped.append(f"{md.relative_to(ROOT)} (scores.csv missing)")
    # ---- Agent slice v2 (only when scored)
    v2 = newest("first_slice_v2_*")
    if v2 is not None:
        for model in MODELS:
            md = v2 / model
            f = md / "scores_v2_leaves.csv"
            if f.exists() and (v2 / "SCORES.md").exists():
                summ = json.loads((md / "summary_v2_leaves.json").read_text(encoding="utf-8"))
                _, rows = agent_rows(md, "scores_v2_leaves.csv", f"{v2.name}/{model}")
                label = f"Agent slice v2 (27 leaves) / {model}"
                groups[label] = rows
                expected_runs[label] = summ["runs"]
                expected_failed[label] = summ["runs"] - summ["final_correct_total"]
                used.append(str(md.relative_to(ROOT)))
            else:
                skipped.append(f"{md.relative_to(ROOT)} (scores_v2_leaves.csv or SCORES.md absent: not scored yet)")
    else:
        skipped.append("results/first_slice_v2_* (no directory)")
    # ---- pipeline_eval (structure not final)
    pe = newest("pipeline_eval_*")
    if pe is not None:
        for model in MODELS:
            md = pe / model
            f = md / "scores.csv"
            if f.exists():
                try:
                    cols = pd.read_csv(f, nrows=1).columns
                    if {"id", "repeat", "kind", "correct"} <= set(cols):
                        _, rows = agent_rows(md, "scores.csv", f"{pe.name}/{model}")
                        label = f"Pipeline eval / {model}"
                        groups[label] = rows
                        expected_runs[label] = len(rows)
                        expected_failed[label] = sum(1 for r in rows if not r["correct"])
                        used.append(str(md.relative_to(ROOT)))
                        continue
                except Exception as e:  # noqa: BLE001
                    skipped.append(f"{md.relative_to(ROOT)} ({e})")
                    continue
            skipped.append(f"{md.relative_to(ROOT)} (not scored yet: scores.csv with id, repeat, kind, correct columns not found)")
    else:
        skipped.append("results/pipeline_eval_* (no directory)")

    # ---- manual decisions (after reading the raw responses; see MANUAL at the top)
    seen = set()
    for rows in groups.values():
        for r in rows:
            if r["correct"] or "model" not in r:
                continue
            key = f"{r['model']}|{r['cap']}|{r['id']}|r{r['repeat']}"
            if key in MANUAL:
                cause, why = MANUAL[key]
                seen.add(key)
                r["decided_by"] = "manual (confirmed)" if cause == r["auto_cause"] else "manual (override)"
                r["cause"] = cause
                r["detail"]["manual_reason"] = why
    missing_keys = sorted(set(MANUAL) - seen)
    assert not missing_keys, f"MANUAL keys that are not a not-correct run: {missing_keys}"

    # ---- totals must match the saved summaries
    mismatches = []
    for label, rows in groups.items():
        n_runs, n_bad = len(rows), sum(1 for r in rows if not r["correct"])
        if n_runs != expected_runs[label] or n_bad != expected_failed[label]:
            mismatches.append(f"{label}: script {n_bad} not-correct of {n_runs}; saved summary.json {expected_failed[label]} of {expected_runs[label]}")
    for m in mismatches:
        print("MISMATCH", m)

    write_outputs(groups, expected_runs, expected_failed, mismatches, used, skipped, sens)
    assert not mismatches, "group totals differ from the saved summaries: " + "; ".join(mismatches)

# ---------------------------------------------------------------- output
AGENT_QUOTES = [("gemma4-31b-it", "E.1A", 1, '"section": null,', "extraction_field_error")]


def raw_text(row):
    f = RES / row["run_tag"] / "raw" / f"{row['id']}_r{row['repeat']}.json"
    rec = json.loads(f.read_text(encoding="utf-8"))
    if "response" in rec:
        return rec["response"] or ""
    reply = rec["attempts"][-1]["reply"]
    if isinstance(reply, dict):
        reply = reply.get("response")
    return reply or ""


def collapse(s):
    return re.sub(r"\s+", " ", s).strip()


def get_quote(row, sub):
    text = collapse(raw_text(row))
    if sub is None:
        toks = list(re.finditer(r"\S+", text))
        q = text[toks[-18].start():]
    else:
        q = collapse(sub)
        assert q in text, f"quote not found verbatim: {row['id']} r{row['repeat']}: {q!r}"
    assert len(q.split()) <= 25, f"quote longer than 25 words: {q!r}"
    return q


def md_table(header, rows):
    return ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)] + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]


def write_outputs(groups, expected_runs, expected_failed, mismatches, used, skipped, sens):
    flat = []
    for label, rows in groups.items():
        for r in rows:
            d = {k: v for k, v in r.items() if k != "detail"}
            d["group"] = label
            d.update(r.get("detail", {}))
            flat.append(d)
    df = pd.DataFrame(flat)
    front = ["group", "run_tag", "id", "kind", "repeat", "published", "final", "err_pct", "finish_reason", "eval_tokens", "correct", "cause", "auto_cause", "decided_by"]
    df = df[front + [c for c in df.columns if c not in front]]
    df.to_csv(RES / "error_analysis_runs.csv", index=False, encoding="utf-8")

    bad = {g: [r for r in rows if not r["correct"]] for g, rows in groups.items()}
    sysc = [g for g in groups if g.startswith("System C")]
    agent = [g for g in groups if not g.startswith("System C")]
    md = ["# Root-cause analysis of failed runs (System C and the agent slice)", "",
          "Generated by `eval/error_analysis.py` from saved outputs only (no model or network call); re-run with `.venv/Scripts/python.exe eval/error_analysis.py`. "
          "Per-run detail: `results/error_analysis_runs.csv` (one row per run, correct and not correct; columns `cause`, `auto_cause`, `decided_by`, the stated-versus-database properties, "
          "the solver value obtained with the stated wrong properties, and the limit-state evidence).", "",
          "Inputs used: " + "; ".join(f"`{u}`" for u in used) + ".", "",
          "Inputs skipped: " + ("; ".join(f"`{s}`" for s in skipped) if skipped else "none") + ".", "",
          "## 1. Rules", "", "```", "RULES" + __doc__.split("RULES", 1)[1].split("Usage (repo root)")[0].rstrip(), "```", "",
          "Notes on the rules. (a) The solver is only used to ask what the model's own wrong inputs would give; it never produces a number for the model. "
          "(b) `incomplete_search` is an addition to the required list: a selection run whose pick passes every check but is not the lightest because the lightest section was never considered. "
          "(c) The tolerance for a stated property is 1% (the pass criterion of the benchmark) or the rounding of the last stated digit, whichever is larger; the 2% variant is reported in section 2.7.", ""]

    md += ["## 2. Counts", "", "### 2.1 Not-correct runs per system / cap / model and root cause", ""]
    rows_t = []
    for g, rows in groups.items():
        c = Counter(r["cause"] for r in bad[g])
        ok = "yes" if len(bad[g]) == expected_failed[g] and len(rows) == expected_runs[g] else "NO"
        rows_t.append([g, len(rows), len(bad[g])] + [c.get(k, 0) for k in CAUSES] + [expected_failed[g], ok])
    tot = ["**Total**", sum(r[1] for r in rows_t), sum(r[2] for r in rows_t)] + [sum(r[3 + i] for r in rows_t) for i in range(len(CAUSES))] + [sum(r[-2] for r in rows_t), ""]
    md += md_table(["Group", "Runs", "Not correct"] + CAUSES + ["Not correct per saved summary", "Match"], rows_t + [tot])
    md += ["", "Not correct = strength: not within 1% of the published AISC value (no final answer counts); selection: not the published section (no final answer counts); "
           "agent: the saved `correct` column. The column `Not correct per saved summary` is derived from the saved `summary.json` of each run directory "
           "(System C: strength runs - within_1pct + selection runs - exact_match_published; agent: runs - final_correct_total). The script asserts equality: "
           + ("**no mismatch**; every group total equals the saved summary." if not mismatches else "**MISMATCH: " + "; ".join(mismatches) + "**"), ""]

    md += ["### 2.2 Strength versus selection (not-correct runs per kind)", ""]
    md += md_table(["Group", "Strength not correct", "Selection not correct"],
                   [[g, sum(1 for r in bad[g] if r["kind"] == "strength"), sum(1 for r in bad[g] if r["kind"] == "selection")] for g in groups])
    md += [""]

    md += ["### 2.3 Truncation / no answer: sub-labels (System C)", ""]
    rows_t = []
    for g in sysc:
        t = [r for r in bad[g] if r["cause"] == "truncation_or_no_answer"]
        k = Counter(r["detail"].get("no_answer_kind", "") for r in t)
        n_st = sum(1 for r in t if r["kind"] == "strength")
        wp = f'{sum(1 for r in t if r["detail"].get("also_wrong_property_any"))} of {n_st}'
        rows_t.append([g, len(t), k.get("truncated (finish_reason length)", 0), k.get("refusal flagged by scorer", 0), k.get("stopped without a FINAL ANSWER line", 0),
                       sum(1 for r in t if r["detail"].get("refusal_flag")), wp])
    md += md_table(["Group", "Runs", "finish_reason length", "refusal flag, not truncated", "stopped, no FINAL ANSWER line", "refusal flag (any)",
                    "strength runs that had stated a wrong property before the cut (of the strength runs cut)"], rows_t)
    md += ["", "The scorer's refusal flag is a regex heuristic; a refusal-flagged run that is also truncated is counted under finish_reason length.", ""]

    md += ["### 2.4 Property-recall runs: fully explained or partial (System C, strength)", ""]
    rows_t = []
    for g in sysc:
        s = [r for r in bad[g] if r["cause"] == "section_property_recall" and r["kind"] == "strength"]
        man_ov = [r for r in s if r["decided_by"] == "manual (override)"]
        auto = [r for r in s if r["decided_by"] != "manual (override)"]
        ex = [r for r in auto if r["detail"].get("property_explains_final")]
        part = [r for r in auto if not r["detail"].get("property_explains_final")]
        rows_t.append([g, len(s), len(ex), len(part), len(man_ov), ", ".join(f"{r['id']} r{r['repeat']}" for r in part) or "none"])
    md += md_table(["Group", "Property-recall strength runs", "number reproduced by the wrong properties alone (within 1%)", "partial (second error as well)", "set by manual reading (parser could not test)", "partial runs"], rows_t)
    md += ["", "Partial runs marked `manual (confirmed)` in the CSV were read by hand: the second error was a recalled or invented formula or limit length (Lp, Lr, a web-slenderness limit), "
           "not arithmetic. The other partial runs were not individually read.", ""]

    md += ["### 2.5 Secondary evidence in the runs that produced a final answer (System C)", ""]
    rows_t = []
    for g in sysc:
        a = [r for r in bad[g] if r["cause"] != "truncation_or_no_answer"]
        rows_t.append([g, len(a), sum(1 for r in a if r["detail"].get("also_wrong_property_any")), sum(1 for r in a if r["detail"].get("also_wrong_limit_state")),
                       sum(1 for r in a if r["kind"] == "selection" and r["detail"].get("wrong_props_other_sections"))])
    md += md_table(["Group", "Not-correct runs with an answer", "state a property that disagrees with the database (strength runs only)",
                    "have limit-state evidence of an error (value-based, beam text, or column axis; strength runs only)",
                    "selection runs stating a wrong property of a non-causal section"], rows_t)
    md += [""]

    md += ["### 2.6 Not-correct runs per problem", ""]
    rows_t = []
    for g in groups:
        c = Counter(r["id"] for r in bad[g])
        rows_t.append([g, ", ".join(f"{k} x{v}" for k, v in sorted(c.items())) or "none"])
    md += md_table(["Group", "Problem x runs not correct"], rows_t) + [""]

    md += ["### 2.7 Sensitivity to the property tolerance (1% reported, 2% tried)", ""]
    ch = [(g, x) for g, lst in sens.items() for x in lst if x[3] != x[4]]
    if ch:
        md += md_table(["Group", "Run", "Cause at 1% (reported)", "Cause at 2%"], [[g, f"{x[1]} r{x[2]}", x[3], x[4]] for g, x in ch])
        md += ["", "These runs change class with the tolerance: they are borderline recalls (a property off by 1% to 2%). All other runs keep their class."]
    else:
        md += ["No run changes class at a 2% tolerance."]
    md += [""]

    man = [(g, r) for g in groups for r in bad[g] if str(r.get("decided_by", "")).startswith("manual")]
    over = [(g, r) for g, r in man if r["decided_by"] == "manual (override)"]
    n_other = sum(1 for g in groups for r in bad[g] if r["cause"] == "other")
    md += ["### 2.8 Runs decided by manual reading", "",
           f"{len(man)} runs were read by hand: {len(over)} overrides of the automatic class and {len(man) - len(over)} confirmations. "
           "The reasons are in the `manual_reason` column of the CSV and in the dictionary `MANUAL` at the top of the script. "
           "Overrides: " + ("; ".join(f"{r['model']} {r['cap']:,}-cap {r['id']} r{r['repeat']} ({r['auto_cause']} -> {r['cause']})" for g, r in over) or "none") + ". "
           "Confirmations: " + "; ".join(f"{r['model']} {r['cap']:,}-cap {r['id']} r{r['repeat']}" for g, r in man if r["decided_by"] != "manual (override)") + ". "
           "All other runs were classified by the rules alone (truncation and nonexistent-section rows need no judgement; property, limit-state, search and arithmetic rows were not individually read unless listed above). "
           "Runs that could not be classified: " + (f"{n_other} (`other`)." if n_other else "none (the `other` column is 0 everywhere)."), ""]

    md += ["## 3. Verbatim examples from the raw outputs", ""]
    by_key = {(r.get("model"), r.get("cap"), r["id"], r["repeat"]): r for g in sysc for r in groups[g]}
    for cause in CAUSES:
        qs = [q for q in QUOTES if q[5] == cause]
        aq = [q for q in AGENT_QUOTES if q[4] == cause]
        if not qs and not aq:
            continue
        md += [f"**{cause}**", ""]
        for model, cap, pid, rep, sub, _ in qs:
            row = by_key[(model, cap, pid, rep)]
            q = get_quote(row, sub)
            prefix = "(last words before the cap) " if sub is None else ""
            md += [f"- `{pid} r{rep}`, {model}, {cap:,}-token cap: {prefix}\"{q}\""]
        for model, pid, rep, sub, _ in aq:
            row = next(r for g in agent for r in groups[g] if r["id"] == pid and r["repeat"] == rep and model in r["run_tag"] and "v2" not in r["run_tag"])
            md += [f"- `{pid} r{rep}`, {model}, agent slice v1 (extraction reply): `{get_quote(row, sub)}` "
                   "(the gold DesignCase has an empty `missing_fields`; the router therefore asked the user instead of computing)"]
        md += [""]

    md += ["## 4. Reading", "",
           "Plain-language summary (patterns seen in the tables and in the runs read by hand; the counts are in section 2 and in the computed lines below):", "",
           "- **qwen38-27b** mostly fails by not finishing: at the 1,500-token cap most not-correct runs are cut off in long working. At the 4,000-token cap many of those runs finish, "
           "but they end with remembered section properties that are wrong, a pick that is not the lightest, or a section that does not exist. "
           "It repeats the same wrong value in every repeat (for example A = 6.26 in^2 for W8x21, D.1-yield, at both caps).",
           "- **gemma4-31b-it** is almost never cut off. It fails by stating wrong properties for W18x50, W21x48 and W24x62 and by never listing the lightest candidate in a selection (F.3A); "
           "the same wrong values come back in every repeat and at both caps (for example Z_x = 114 in^3 for W21x48 in F.3B and t_w = 0.350 in for W24x62 in G.1B).",
           "- For both models a wrong governing limit state or a plain arithmetic slip is the smaller part (columns `wrong_limit_state` and `arithmetic` of table 2.1); wrong remembered properties and incomplete or invalid candidate searches dominate. "
           "Raising the cap changes how many runs reach an answer, not how many answers are right.",
           "- **Agent slice**: the properties, the search and the arithmetic come from the shapes database and the validated solver, so none of the System C failure causes above appears. "
           "What remains is the extraction step: the LLM-filled DesignCase differs from gold (v1: a selection problem declared to be missing its section, so the router asked the user instead of answering), and the failure is visible and never a wrong number. "
           "Caveat: the agent texts are templated and the prompt was written knowing them (CLAUDE.md 5d).", "",
           "Computed lines (every count below is computed by the script from the tables above):", ""]
    for g in sysc:
        c = Counter(r["cause"] for r in bad[g])
        md += [f"- **{g}**: {len(bad[g])} of {len(groups[g])} runs not correct ({', '.join(f'{k} {v}' for k, v in c.most_common())})."]
    md += [""]
    for model in MODELS:
        g1, g4 = f"System C / 1,500-token cap / {model}", f"System C / 4,000-token cap / {model}"
        if g1 in groups and g4 in groups:
            c1, c4 = Counter(r["cause"] for r in bad[g1]), Counter(r["cause"] for r in bad[g4])
            deltas = ", ".join(f"{k} {c1.get(k, 0)} -> {c4.get(k, 0)}" for k in CAUSES if c1.get(k, 0) or c4.get(k, 0))
            md += [f"- **{model}, 1,500 -> 4,000 cap**: not correct {len(bad[g1])} -> {len(bad[g4])}; by cause: {deltas}. "
                   "A larger cap removes truncation, but the runs it releases end as answers with a wrong property, a nonexistent or non-lightest section, or an arithmetic slip, not as correct answers."]
    md += [""]
    for g in sysc:
        a = [r for r in bad[g] if r["cause"] != "truncation_or_no_answer"]
        rep = [r for r in a if r["cause"] in ("section_property_recall", "nonexistent_section", "incomplete_search", "arithmetic")]
        md += [f"- {g}: {len(rep)} of the {len(a)} wrong answers (plus {len(bad[g]) - len(a)} runs with no answer) have a root cause that the agent's deterministic tools replace "
               f"(shape-database lookup, search over the database, calculation); wrong-limit-state runs, which the required-checks map and the verifier target: {sum(1 for r in a if r['cause'] == 'wrong_limit_state')}."]
    md += [""]
    for g in agent:
        c = Counter(r["cause"] for r in bad[g])
        wrong_num = sum(1 for r in bad[g] if r.get("final") is not None and not pd.isna(r.get("final")))
        md += [f"- **{g}**: {len(bad[g])} of {len(groups[g])} runs not correct ({', '.join(f'{k} {v}' for k, v in c.most_common()) or 'none'}); {wrong_num} of them reported a number."]
    sc_wrong = sum(1 for g in sysc for r in bad[g] if r["cause"] != "truncation_or_no_answer")
    sc_total = sum(len(bad[g]) for g in sysc)
    md += ["", f"- Across the five System C groups, {sc_wrong} of {sc_total} not-correct runs ended with a wrong answer (the rest had no answer). "
           "The agent failures are of a different kind: they come from the first step (the LLM filling the DesignCase), they are visible (the router asks the user instead of answering), "
           "and every number is computed by the validated solver.", ""]
    md += ["Caveats: the tests are the 13 Dataset C problems; the agent slice reads templated problem texts and its prompt was written knowing them (CLAUDE.md 5d), so the contrast with System C is not a like-for-like difficulty comparison; "
           "the property check compares with the AISC Shapes Database v16.0, the same source the solver uses; `arithmetic` and `wrong_limit_state` are residual classes defined by the rules above; "
           "the partial group in 2.4 mixes a wrong property with a second error.", ""]
    (RES / "error_analysis.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md[md.index("## 2. Counts"):md.index("### 2.2 Strength versus selection (not-correct runs per kind)")]))


if __name__ == "__main__":
    main()
