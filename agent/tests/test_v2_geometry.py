"""DesignCase v2: L and K inputs, code-computed effective lengths, plausible-range validation (errors, never clipped)."""
import pytest
from pydantic import ValidationError

from agent.design_case import DesignCase, format_validation_error
from agent.route import route


def col(geometry, **kw):
    return DesignCase.model_validate({"member_type": "compression", "task": "select_lightest", "demands": {"Pu_kip": 420},
                                      "geometry": geometry, **kw})


def test_code_computes_effective_length_from_k_and_l():
    c = col({"Lx_ft": 14, "Ly_ft": 10, "Kx": 1.0, "Ky": 0.8})
    lc = c.effective_lengths()
    assert (lc["Lcx_ft"], lc["Lcy_ft"]) == (14.0, 8.0) and "computed in code" in lc["derivation"]["y"]
    assert c.effective_missing_fields() == []


def test_single_l_applies_to_both_axes_and_a_stated_effective_length_wins_when_consistent():
    c = col({"L_ft": 12, "Kx": 2.0, "Ky": 1.0})
    assert c.effective_lengths()["Lcx_ft"] == 24.0 and c.effective_lengths()["Lcy_ft"] == 12.0
    ok = col({"Lcx_ft": 24, "Lx_ft": 12, "Kx": 2.0, "Lcy_ft": 12})
    assert ok.effective_lengths()["Lcx_ft"] == 24
    with pytest.raises(ValidationError) as e:
        col({"Lcx_ft": 20, "Lx_ft": 12, "Kx": 2.0, "Lcy_ft": 12})
    assert "inconsistent" in format_validation_error(e.value)


def test_missing_k_is_never_defaulted_and_is_reported():
    with pytest.raises(ValidationError):
        col({"Lx_ft": 14, "Ly_ft": 10})                                    # K missing, not declared
    c = col({"Lx_ft": 14, "Ly_ft": 10}, missing_fields=["Kx", "Ky"])
    assert c.geometry.Kx is None and c.effective_missing_fields() == ["Kx", "Ky"]
    assert route(c)["status"] == "would_ask_user"
    both = col({}, missing_fields=["Lcx_ft", "Lcy_ft"])                    # nothing known: the effective lengths are what is missing
    assert both.effective_missing_fields() == ["Lcx_ft", "Lcy_ft"]
    parts = col({}, missing_fields=["Lx_ft", "Kx", "Ly_ft", "Ky"])        # the same thing declared through its parts
    assert parts.effective_missing_fields() == ["Lcx_ft", "Lcy_ft"]


def test_route_uses_the_computed_lengths():
    a = route(col({"Lx_ft": 14, "Ly_ft": 10, "Kx": 1.0, "Ky": 1.0}))
    b = route(col({"Lcx_ft": 14, "Lcy_ft": 10}))
    assert a["status"] == "computed" and a["section"] == b["section"] and a["utilization"] == b["utilization"]
    longer = route(col({"Lx_ft": 14, "Ly_ft": 10, "Kx": 2.0, "Ky": 2.0}))
    assert float(longer["utilization"]) <= 1.0 and longer["section"] != a["section"]      # K = 2 needs a heavier column


@pytest.mark.parametrize("geometry", [
    {"Lx_ft": 0.5, "Ly_ft": 10, "Kx": 1, "Ky": 1},      # too short
    {"Lx_ft": 150, "Ly_ft": 10, "Kx": 1, "Ky": 1},      # too long
    {"Lx_ft": 14, "Ly_ft": 10, "Kx": 0.3, "Ky": 1},     # K below 0.5
    {"Lx_ft": 14, "Ly_ft": 10, "Kx": 1, "Ky": 2.5},     # K above 2.1
    {"Lx_ft": -14, "Ly_ft": 10, "Kx": 1, "Ky": 1},
    {"L_ft": 0, "Kx": 1, "Ky": 1},
    {"Lcx_ft": 0.2, "Lcy_ft": 10},
])
def test_out_of_range_geometry_is_a_validation_error_not_clipped(geometry):
    with pytest.raises(ValidationError):
        col(geometry)


def test_lb_zero_is_allowed_but_a_tiny_lb_is_not():
    ok = DesignCase.model_validate({"member_type": "flexure", "task": "select_lightest", "demands": {"Mu_kipft": 100}, "geometry": {"Lb_ft": 0}})
    assert ok.effective_missing_fields() == []
    with pytest.raises(ValidationError):
        DesignCase.model_validate({"member_type": "flexure", "task": "select_lightest", "demands": {"Mu_kipft": 100}, "geometry": {"Lb_ft": 0.4, "Cb": 1.0}})


@pytest.mark.parametrize("demands", [{"Pu_kip": 0}, {"Pu_kip": -5}, {"Mu_kipft": 0}, {"Vu_kip": -1}, {"Pu_kip": 1e6}])
def test_loads_must_be_positive_and_plausible(demands):
    with pytest.raises(ValidationError):
        DesignCase.model_validate({"member_type": "compression", "task": "select_lightest", "demands": demands,
                                   "geometry": {"Lcx_ft": 10, "Lcy_ft": 10}})


def test_areas_must_be_positive():
    for an in (0, -3):
        with pytest.raises(ValidationError):
            DesignCase.model_validate({"member_type": "tension", "task": "check_given_section", "section": "W8X21",
                                       "net_section": {"An_in2": an, "U": 0.9}})


def test_non_w_shape_is_flagged_as_unsupported_shape_type_and_not_computed():
    c = DesignCase.model_validate({"member_type": "compression", "task": "check_given_section", "section": "HSS8x8x1/4",
                                   "geometry": {"Lcx_ft": 12, "Lcy_ft": 12}})
    assert [f["code"] for f in c.flags()] == ["unsupported_shape_type"] and route(c)["status"] == "flagged_not_computed"


def test_axial_load_and_moment_together_is_flagged_as_combined_forces_and_not_computed():
    case = {"member_type": "compression", "task": "check_given_section", "section": "W14X90", "demands": {"Pu_kip": 400, "Mu_kipft": 120}, "geometry": {"Lcx_ft": 14, "Lcy_ft": 14}}
    c = DesignCase.model_validate(case)
    assert [f["code"] for f in c.flags()] == ["unsupported_combined_forces"] and route(c)["status"] == "flagged_not_computed"
    from agent.pipeline import run_pipeline
    st = run_pipeline(case_input=case)
    assert st["status"] == "flagged" and "calc" not in st and "Chapter H" in st["report"]["markdown"]
    # one demand at a time is still fine
    only = {**case, "demands": {"Pu_kip": 400}}
    assert DesignCase.model_validate(only).flags() == []
