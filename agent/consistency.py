"""Source-text consistency check (Validate node): the extracted DesignCase must not contradict what the ORIGINAL problem text says about the design method
and about whether the loads are factored.

Why: the model can read "Use ASD ... Ma, Va under service loads" and still write design_method = LRFD with Mu and Vu, and then everything downstream
(solver, verifier) correctly verifies a check the user did not ask for. The verifier checks the calculation of the extracted case, not the extraction, so
this guard works on the text itself, in code, with fixed patterns (no LLM).

scan_text(text) -> list of cues {kind: "asd" | "service_level" | "unfactored", match, span}. Patterns are case-insensitive except the load symbols.
needs_confirmation(text, design_method, assumptions) -> (bool, cues): True when the text carries any cue while the case says LRFD and the user has not
already confirmed "LRFD with factored loads" (recorded in DesignCase.assumptions by confirm_lrfd_factored). A case already extracted as ASD is left to the
existing unsupported_design_method flag. The check can only ask; it never changes the case.
"""
import re

CONFIRMED = "design method LRFD and factored demands confirmed by the user"

_PATTERNS = [
    ("asd", re.compile(r"\bASD\b|\ballowable\b|Ω|\bomega\b", re.I)),
    # load symbols for allowable-strength (service) demands: Ma, Va, Pa (case-sensitive), followed by an assignment or a number
    ("asd", re.compile(r"\b(?:Ma|Va|Pa|Mxa|Mya)\b(?=\s*(?:=|:|is\b|\d))")),
    ("service_level", re.compile(r"\bservice[- ]?(?:level\s+)?(?:loads?|loading|demands?|moments?|shears?|forces?|axial)\b|\bunder\s+service\b|\bworking\s+loads?\b|\bnominal\s+loads?\b", re.I)),
    ("unfactored", re.compile(r"\bun[- ]?factored\b|\bnot\s+factored\b|\bwithout\s+(?:load\s+)?factors?\b|\bno\s+load\s+factors?\b", re.I)),
]


def scan_text(text):
    cues = []
    for kind, rx in _PATTERNS:
        for m in rx.finditer(text or ""):
            cues.append({"kind": kind, "match": m.group(0), "span": [m.start(), m.end()]})
    return sorted(cues, key=lambda c: c["span"][0])


def needs_confirmation(text, design_method, assumptions=()):
    if CONFIRMED in (assumptions or []):
        return False, []
    cues = scan_text(text)
    if design_method == "LRFD" and cues:
        return True, cues
    return False, cues


def questions_for(cues):
    """Two specific questions, as validation entries (the report and the app list them like any missing input)."""
    found = ", ".join(sorted({f"'{c['match']}'" for c in cues}))
    ev = f"The problem text contains {found}, which suggests allowable-strength (ASD) design or service-level (unfactored) loads, but the interpreted case says LRFD with factored demands."
    return [
        {"field": "design_method", "kind": "consistency", "evidence": cues, "confirmable_default": None,
         "question": ev + " Which design method do you want: LRFD or ASD? (Only LRFD is supported; an ASD request is reported as out of scope.)"},
        {"field": "loads_factored", "kind": "consistency", "evidence": cues, "confirmable_default": None,
         "question": "Are the stated loads already factored LRFD demands (Pu, Mu, Vu)? Service-level or unfactored loads must be combined and factored before they are used; load combinations are outside the MVP."},
    ]


def confirm_lrfd_factored(case_json):
    """The case dict with the user's confirmation recorded (so the check does not ask again)."""
    c = dict(case_json)
    c["assumptions"] = list(c.get("assumptions", [])) + ([CONFIRMED] if CONFIRMED not in c.get("assumptions", []) else [])
    return c
