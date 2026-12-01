"""DesignCase: typed description of one steel-member design problem (CLAUDE.md section 7, restricted to what the 13 Dataset C problems need).

Two layers of checking, kept separate on purpose:
  1. Pydantic validation (hard errors, raise ValidationError; the extraction step may retry once with the message shown to the model):
     types, units-in-the-name, plausible ranges, unknown keys, and consistency of `missing_fields` with the required-inputs map.
  2. Domain flags (`DesignCase.flags()`, never raised, never corrected): section label not in the AISC Shapes Database, unsupported
     material / method / member-task combination, An > Ag. A flagged case is not computed (agent/route.py); nothing is silently fixed.

Required inputs are NEVER filled with defaults: a null stays null and is listed in `missing_fields`.
Units: U.S. customary; lengths in ft at the interface (kips, in., ksi, kip-ft).
The only formatting normalization is on the section label: whitespace removed, upper-cased, the multiplication sign mapped to X
("w14x132" -> "W14X132"); the characters of the label itself are never changed, so "W14X133" stays "W14X133" and is flagged.
"""
import re
import sys
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "steelagent") not in sys.path:
    sys.path.insert(0, str(ROOT / "steelagent"))

MemberType = Literal["tension", "compression", "flexure", "shear"]
Task = Literal["check_given_section", "select_lightest"]
LimitState = Literal["tension_yield", "tension_rupture"]

A992 = {"grade": "ASTM A992", "Fy_ksi": 50.0, "Fu_ksi": 65.0, "E_ksi": 29000.0}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class Material(_Strict):
    grade: str = A992["grade"]
    Fy_ksi: float = Field(A992["Fy_ksi"], gt=0, le=200)
    Fu_ksi: float = Field(A992["Fu_ksi"], gt=0, le=250)
    E_ksi: float = Field(A992["E_ksi"], gt=1000, le=40000)


class Demands(_Strict):
    Pu_kip: Optional[float] = Field(None, gt=0, le=10000)
    Mu_kipft: Optional[float] = Field(None, gt=0, le=50000)
    Vu_kip: Optional[float] = Field(None, gt=0, le=2000)


# Plausible ranges (v2): anything outside is a validation error, never clipped or "corrected".
L_MIN_FT, L_MAX_FT = 1.0, 100.0          # physical lengths L, Lx, Ly, Lb (Lb = 0 is also allowed: continuously braced)
K_MIN, K_MAX = 0.5, 2.1                  # effective length factor K
LC_MAX_FT = L_MAX_FT * K_MAX             # an effective length K*L cannot exceed this


class Geometry(_Strict):
    # v2: the problem gives either the physical length and K (L_ft or Lx_ft/Ly_ft, Kx, Ky) or the effective length directly (Lcx_ft, Lcy_ft).
    # The CODE computes Lcx = Kx*Lx and Lcy = Ky*Ly (DesignCase.effective_lengths); the LLM never multiplies.
    L_ft: Optional[float] = Field(None, ge=L_MIN_FT, le=L_MAX_FT)    # member length, used for both axes when Lx_ft / Ly_ft are not given
    Lx_ft: Optional[float] = Field(None, ge=L_MIN_FT, le=L_MAX_FT)   # unbraced length for buckling about the x axis
    Ly_ft: Optional[float] = Field(None, ge=L_MIN_FT, le=L_MAX_FT)   # unbraced length for buckling about the y axis
    Kx: Optional[float] = Field(None, ge=K_MIN, le=K_MAX)
    Ky: Optional[float] = Field(None, ge=K_MIN, le=K_MAX)
    Lcx_ft: Optional[float] = Field(None, ge=L_MIN_FT, le=LC_MAX_FT)  # effective length K*L about x, when the problem states it directly
    Lcy_ft: Optional[float] = Field(None, ge=L_MIN_FT, le=LC_MAX_FT)  # effective length K*L about y, when the problem states it directly
    Lb_ft: Optional[float] = Field(None, ge=0, le=L_MAX_FT)          # unbraced length for lateral-torsional buckling (flexure)
    Cb: Optional[float] = Field(None, ge=1.0, le=3.0)                # lateral-torsional buckling modification factor

    @field_validator("Lb_ft")
    @classmethod
    def _lb_zero_or_in_range(cls, v):
        if v is not None and 0 < v < L_MIN_FT:
            raise ValueError(f"Lb_ft must be 0 (continuously braced) or between {L_MIN_FT:g} and {L_MAX_FT:g} ft")
        return v


class NetSection(_Strict):
    An_in2: Optional[float] = Field(None, gt=0, le=500)
    U: Optional[float] = Field(None, gt=0, le=1.0)


class Constraints(_Strict):
    nominal_depth_in: Optional[int] = Field(None, gt=0, le=44)   # "W14" -> 14: only sections with this nominal depth
    max_depth_in: Optional[int] = Field(None, gt=0, le=44)       # only sections with nominal depth <= this
    Ix_min_in4: Optional[float] = Field(None, gt=0, le=100000)   # minimum Ix for a deflection limit


# flat names used in missing_fields (all unique across groups)
_PATHS = {
    "section": ("section",),
    "Pu_kip": ("demands", "Pu_kip"), "Mu_kipft": ("demands", "Mu_kipft"), "Vu_kip": ("demands", "Vu_kip"),
    "Lcx_ft": ("geometry", "Lcx_ft"), "Lcy_ft": ("geometry", "Lcy_ft"), "Lb_ft": ("geometry", "Lb_ft"), "Cb": ("geometry", "Cb"),
    "Lx_ft": ("geometry", "Lx_ft"), "Ly_ft": ("geometry", "Ly_ft"), "Kx": ("geometry", "Kx"), "Ky": ("geometry", "Ky"),
    "An_in2": ("net_section", "An_in2"), "U": ("net_section", "U"),
}
MISSING_FIELD_NAMES = sorted(_PATHS)


def required_inputs(member_type, task, requested_limit_states=(), Lb_ft="unknown"):
    """Executable 'required checks' map: the inputs a (member_type, task) needs before it may be computed.
    Returns None for a combination the MVP does not support. Cb is needed unless Lb is known to be 0 (then LTB cannot reduce Mn)."""
    cb = [] if Lb_ft == 0 else ["Cb"]
    if task == "check_given_section":
        if member_type == "tension":
            rupture = (not requested_limit_states) or ("tension_rupture" in requested_limit_states)
            return ["section"] + (["An_in2", "U"] if rupture else [])
        if member_type == "compression":
            return ["section", "Lcx_ft", "Lcy_ft"]
        if member_type == "flexure":
            return ["section", "Lb_ft"] + cb
        if member_type == "shear":
            return ["section"]
    if task == "select_lightest":
        if member_type == "compression":
            return ["Pu_kip", "Lcx_ft", "Lcy_ft"]
        if member_type == "flexure":
            return ["Mu_kipft", "Lb_ft"] + cb
    return None


def normalize_section(label):
    """Formatting only: strip whitespace, upper-case, map the multiplication sign to X. Never changes the digits."""
    if label is None:
        return None
    return re.sub(r"\s+", "", str(label)).upper().replace("×", "X") or None


class DesignCase(_Strict):
    problem_id: str = ""
    member_type: MemberType
    task: Task
    design_method: Literal["LRFD", "ASD"] = "LRFD"
    section: Optional[str] = None
    requested_limit_states: list[LimitState] = Field(default_factory=list)   # tension only; empty = every limit state of the member
    material: Material = Field(default_factory=Material)
    demands: Demands = Field(default_factory=Demands)
    geometry: Geometry = Field(default_factory=Geometry)
    net_section: NetSection = Field(default_factory=NetSection)
    constraints: Constraints = Field(default_factory=Constraints)
    missing_fields: list[str] = Field(default_factory=list)                  # as declared by the producer (LLM or gold)
    assumptions: list[str] = Field(default_factory=list)                     # defaults the USER confirmed (e.g. "Kx = Ky = 1.0"); never set by the LLM

    @field_validator("section", mode="before")
    @classmethod
    def _norm_section(cls, v):
        return normalize_section(v)

    @field_validator("missing_fields")
    @classmethod
    def _known_missing(cls, v):
        bad = [x for x in v if x not in _PATHS]
        if bad:
            raise ValueError(f"unknown missing_fields entries {bad}; allowed names: {MISSING_FIELD_NAMES}")
        return sorted(set(v))

    # ---- helpers
    def effective_lengths(self):
        """Code-computed effective lengths (v2). Lcx = Lcx_ft if the problem states it, else Kx * Lx (Lx = Lx_ft, or L_ft when Lx_ft is null);
        same for y. Returns {"Lcx_ft", "Lcy_ft", "derivation": {"x": text, "y": text}}; an unresolved axis is None. The LLM never multiplies."""
        g, out, how = self.geometry, {}, {}
        for ax in ("x", "y"):
            direct, L, K = getattr(g, f"Lc{ax}_ft"), getattr(g, f"L{ax}_ft"), getattr(g, f"K{ax}")
            if L is None:
                L = g.L_ft
            if direct is not None:
                out[f"Lc{ax}_ft"], how[ax] = direct, f"Lc{ax} = {direct:g} ft (stated as an effective length)"
            elif L is not None and K is not None:
                out[f"Lc{ax}_ft"], how[ax] = K * L, f"Lc{ax} = K{ax} x L{ax} = {K:g} x {L:g} = {K * L:g} ft (computed in code)"
            else:
                out[f"Lc{ax}_ft"], how[ax] = None, f"Lc{ax} unresolved (needs L{ax}_ft and K{ax}, or Lc{ax}_ft)"
        return {**out, "derivation": how}

    def value_of(self, flat_name):
        if flat_name in ("Lcx_ft", "Lcy_ft"):
            return self.effective_lengths()[flat_name]
        if flat_name in ("Lx_ft", "Ly_ft"):
            v = getattr(self.geometry, flat_name)
            return v if v is not None else self.geometry.L_ft
        cur = self
        for part in _PATHS[flat_name]:
            cur = getattr(cur, part)
        return cur

    def required_inputs(self):
        return required_inputs(self.member_type, self.task, self.requested_limit_states, self.geometry.Lb_ft if self.geometry.Lb_ft is not None else "unknown")

    def _axis_missing(self, ax):
        """Canonical missing names for one buckling axis: [] when its effective length resolves; ["Lc<ax>_ft"] when neither the length nor K is known;
        otherwise the single part that is null ("L<ax>_ft" or "K<ax>")."""
        if self.value_of(f"Lc{ax}_ft") is not None:
            return []
        parts = [p for p in (f"L{ax}_ft", f"K{ax}") if self.value_of(p) is None]
        return [f"Lc{ax}_ft"] if len(parts) == 2 else parts

    def required_missing(self):
        """Required inputs that are null, computed in code from the required-inputs map (authoritative)."""
        out = []
        for n in self.required_inputs() or []:
            if n in ("Lcx_ft", "Lcy_ft"):
                out += self._axis_missing(n[2])
            elif self.value_of(n) is None:
                out.append(n)
        return out

    def effective_missing_fields(self):
        """Union of the producer's declaration and the code's computation: non-empty means the agent would ask the user.
        For an unresolved required axis the L/K/Lc names are replaced by the canonical state-derived names (see _axis_missing)."""
        axis_names = {n for ax in ("x", "y") for n in (f"Lc{ax}_ft", f"L{ax}_ft", f"K{ax}")}
        req = self.required_inputs() or []
        replaced = {n for ax in ("x", "y") if f"Lc{ax}_ft" in req and self._axis_missing(ax) for n in (f"Lc{ax}_ft", f"L{ax}_ft", f"K{ax}")}
        declared = {n for n in self.missing_fields if n not in replaced or n not in axis_names}
        return sorted(declared | set(self.required_missing()))

    @model_validator(mode="after")
    def _missing_consistent(self):
        g = self.geometry
        for ax in ("x", "y"):   # a stated effective length must agree with K*L when K and L are stated too (never silently resolved)
            direct, K, L = getattr(g, f"Lc{ax}_ft"), getattr(g, f"K{ax}"), (getattr(g, f"L{ax}_ft") or g.L_ft)
            if direct is not None and K is not None and L is not None and abs(direct - K * L) > 0.005 * direct:
                raise ValueError(f"Lc{ax}_ft = {direct:g} ft is inconsistent with K{ax} x L{ax} = {K:g} x {L:g} = {K * L:g} ft")
        wrongly_declared = [n for n in self.missing_fields if self.value_of(n) is not None]
        if wrongly_declared:
            raise ValueError(f"missing_fields lists {wrongly_declared}, but those inputs have a value")
        decl = set(self.missing_fields)
        def covered(n):   # the effective length and its two parts stand for each other: Lcx_ft == (Lx_ft and Kx)
            if n in decl:
                return True
            if n in ("Lcx_ft", "Lcy_ft"):
                return {f"L{n[2]}_ft", f"K{n[2]}"} <= decl
            return n[0] in ("L", "K") and f"Lc{n[1] if n[0] == 'L' else n[1]}_ft" in decl
        undeclared = [n for n in self.required_missing() if not covered(n)]
        if undeclared:
            raise ValueError(f"required input(s) {undeclared} are null for member_type={self.member_type}, task={self.task} but are not "
                             f"listed in missing_fields; list them (never invent values for missing inputs)")
        return self

    def flags(self):
        """Domain flags (list of {code, message}); computed in code, never fixed silently. A flagged case is not routed to the solver."""
        out = []
        if self.required_inputs() is None:
            out.append({"code": "unsupported_combination", "message": f"{self.member_type} with {self.task} is outside the MVP scope"})
        if self.demands.Pu_kip is not None and self.demands.Mu_kipft is not None and self.member_type in ("compression", "flexure", "tension"):
            out.append({"code": "unsupported_combined_forces", "message": "axial load and bending moment given together need a combined-forces (AISC 360-22 Chapter H) interaction check, which is outside the MVP scope; the single-member checks would ignore one of the two demands"})
        if self.design_method != "LRFD":
            out.append({"code": "unsupported_design_method", "message": f"{self.design_method} is outside the MVP scope (LRFD only)"})
        m = self.material
        if (m.grade, m.Fy_ksi, m.Fu_ksi, m.E_ksi) != (A992["grade"], A992["Fy_ksi"], A992["Fu_ksi"], A992["E_ksi"]):
            out.append({"code": "unsupported_material", "message": f"material {m.grade} (Fy={m.Fy_ksi}, Fu={m.Fu_ksi}, E={m.E_ksi}) is outside the MVP scope (ASTM A992 only)"})
        if self.section is not None:
            from steelagent import shapes
            if re.match(r"^(HSS|PIPE|P|L|C|MC|WT|MT|ST|S|M|HP|2L)\d", self.section) or self.section.startswith("HSS"):
                out.append({"code": "unsupported_shape_type", "message": f"section {self.section!r} is not a rolled W-shape; HSS, pipes, angles, channels, tees and built-up shapes are outside the MVP scope (W-shapes only)"})
            elif self.section not in shapes.w_shapes().index:
                out.append({"code": "section_not_in_database", "message": f"section label {self.section!r} is not in the AISC Shapes Database v16.0 (W-shapes)"})
            elif self.net_section.An_in2 is not None and self.net_section.An_in2 > float(shapes.get(self.section)["A"]) + 1e-9:
                out.append({"code": "An_exceeds_Ag", "message": f"An = {self.net_section.An_in2} in^2 exceeds Ag = {float(shapes.get(self.section)['A'])} in^2"})
        return out


def validate_case(data: dict) -> DesignCase:
    """Pydantic validation of a dict. Raises pydantic.ValidationError on a hard error."""
    return DesignCase.model_validate(data)


def format_validation_error(err) -> str:
    """Compact, model-readable error text (location: message), used in the one retry prompt."""
    lines = []
    for e in err.errors():
        loc = ".".join(str(x) for x in e["loc"]) or "(root)"
        lines.append(f"- {loc}: {e['msg']}")
    return "\n".join(lines)
