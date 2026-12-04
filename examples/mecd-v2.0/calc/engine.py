"""MECD v2.0 emission reduction calculation, in Python.

The authoritative implementation. Any engineer can read this; the Guardian
customLogicBlock is checked against it rather than trusted, because
customLogicBlock swallows exceptions and will sign a NaN without complaint.

Two implementations of the baseline emission factor live here on purpose:

    ef_b_useful_from_code       what the deployed JavaScript computes
    ef_b_useful_from_formula    what the policy's own audit mathBlock declares

They are not the same function. The declared formula divides each fuel's
emission factor by that fuel's efficiency and weights by proportion alone. The
code weights by daily fuel usage and net calorific value as well. On a realistic
fuel mix the two differ by a few percent of the baseline, so the parity report
carries both and names the gap.

Equation references are to GS4GG PAA M400-09 (MECD v2.0), published 5 May 2026.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def num(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or isinstance(value, bool):
            return default
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if out == out and out not in (float("inf"), float("-inf")) else default


def first_number(*values: Any) -> Optional[float]:
    """First value that reads as a finite number. Mirrors the block's helper."""
    for v in values:
        if v is None or isinstance(v, bool):
            continue
        try:
            out = float(v)
        except (TypeError, ValueError):
            continue
        if out == out and out not in (float("inf"), float("-inf")):
            return out
    return None


def first_bool(*values: Any) -> Optional[bool]:
    for v in values:
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and v.lower() in ("true", "false"):
            return v.lower() == "true"
    return None


def normalize_efficiency(value: Any) -> float:
    """Efficiencies arrive as either a fraction or a percentage."""
    eta = num(value)
    return eta / 100.0 if eta > 1.0 else eta


def sum_product(*arrays: List[float]) -> float:
    if not arrays:
        return 0.0
    n = min(len(a) for a in arrays)
    total = 0.0
    for i in range(n):
        term = 1.0
        for a in arrays:
            term *= num(a[i])
        total += term
    return total


def uses_fnrb(row: Dict[str, Any]) -> bool:
    flag = first_bool(row.get("apply_fNRB"), row.get("is_non_renewable_biomass"))
    if flag is not None:
        return flag
    return str(row.get("fuel_group", "")).lower().startswith("non-renewable")


# ---------------------------------------------------------------------------
# baseline arrays
# ---------------------------------------------------------------------------


def baseline_arrays(rows: List[Dict[str, Any]]) -> Dict[str, List[float]]:
    """Per-fuel arrays, in the units the methodology's tables use."""
    daily, co2, nonco2, upstream, ncv, eff, eff90, prop, spec = ([] for _ in range(9))
    for r in rows:
        r = r or {}
        u = num(first_number(r.get("dailyfuelUsageKg"), r.get("daily_fuel_usage_kg"), r.get("fuel_usage_kg_per_day"), 0))
        n = num(first_number(r.get("ncv_b_i"), r.get("netCalorificValueTJPerTonne_NCVb_fuel"), 1), 1.0)
        ef_co2 = num(first_number(r.get("ef_b_i_co2"), r.get("co2EmissionFactorTco2PerTJ_EFb_fuel"), 0))
        fnrb = num(first_number(r.get("fnrb_i_y"), r.get("nonRenewabilityStatusWoodyBiomass_fNRBi_y"), 1), 1.0)
        ef_non = num(first_number(r.get("ef_b_i_non_co2"), r.get("Nonco2EmissionFactorTco2PerTJ_EFb_fuel"), 0))
        uef = num(first_number(r.get("uef_b_i"), 0))
        e_mean = num(first_number(r.get("eta_b_i_j_mean"), r.get("efficiency_of_fuel_eta_b_i_j"), 0))
        e_ub90 = num(first_number(r.get("eta_b_i_j_ub90"), r.get("eta_b_i_j_mean"), r.get("efficiency_of_fuel_eta_b_i_j"), 0))

        daily.append(u)
        ncv.append(num(first_number(r.get("ncv_b_i"), r.get("netCalorificValueTJPerTonne_NCVb_fuel"), 0)))
        co2.append(ef_co2 * fnrb * n if uses_fnrb(r) else ef_co2 * n)
        nonco2.append(ef_non * n)
        upstream.append(uef * n)
        eff.append(e_mean)
        eff90.append(e_ub90)
        prop.append(num(first_number(r.get("prop_i_j"), r.get("proportion_of_cooking_fuel"), 0)))
        spec.append(num(first_number(r.get("sc_b_j_mean"), r.get("specific_energy_consumption_for_device"), 0)))

    return {
        "daily": daily, "co2": co2, "nonco2": nonco2, "upstream": upstream,
        "ncv": ncv, "eff": eff, "eff90": eff90, "prop": prop, "spec": spec,
    }


def ef_b_useful_from_code(rows: List[Dict[str, Any]], precision_met: bool = True) -> float:
    """Eq. 1 as the deployed policy computes it.

    Energy-weighted: every term carries daily fuel usage and net calorific
    value, so the result is a true weighted average across the fuel mix.
    """
    ba = baseline_arrays(rows)
    eff = ba["eff"] if precision_met else ba["eff90"]
    combined = [ba["co2"][i] + ba["nonco2"][i] + ba["upstream"][i] for i in range(len(ba["co2"]))]
    numerator = sum_product(ba["daily"], combined, ba["prop"])
    denominator = sum_product(ba["daily"], ba["ncv"], eff, ba["prop"])
    if denominator == 0:
        raise ZeroDivisionError(
            "Method 1 baseline denominator is zero; check NCV, efficiency, proportion and daily fuel usage"
        )
    return numerator / denominator


def ef_b_useful_from_formula(rows: List[Dict[str, Any]], precision_met: bool = True) -> float:
    """Eq. 1 as the policy's audit mathBlock writes it.

        sum_ij ( Prop_ij * ( fNRB_iy * EF_b,i,CO2 + EF_b,i,nonCO2 + UEF_b,i ) ) / eta_b,i,j

    Proportion-weighted only, each term divided by its own efficiency. This is
    the version a reviewer reads. It is not the version that runs.
    """
    total = 0.0
    for r in rows:
        r = r or {}
        ef_co2 = num(first_number(r.get("ef_b_i_co2"), r.get("co2EmissionFactorTco2PerTJ_EFb_fuel"), 0))
        fnrb = num(first_number(r.get("fnrb_i_y"), 1), 1.0) if uses_fnrb(r) else 1.0
        ef_non = num(first_number(r.get("ef_b_i_non_co2"), 0))
        uef = num(first_number(r.get("uef_b_i"), 0))
        prop = num(first_number(r.get("prop_i_j"), r.get("proportion_of_cooking_fuel"), 0))
        eta = num(first_number(
            r.get("eta_b_i_j_mean") if precision_met else r.get("eta_b_i_j_ub90"),
            r.get("eta_b_i_j_mean"), 0,
        ))
        if eta == 0:
            continue
        total += prop * (fnrb * ef_co2 + ef_non + uef) / eta
    return total


# ---------------------------------------------------------------------------
# project energy
# ---------------------------------------------------------------------------


def apply_mpe(raw: float, mpe_pct: Any) -> float:
    """Meter maximum permissible error, applied only past the 2.5 percent floor.

    Below the floor the methodology treats the meter as exact. Above it the
    reading is inflated, which is conservative on the baseline side.
    """
    mpe = num(mpe_pct)
    return raw * (1 + mpe / 100.0) if mpe > 2.5 else raw


def metered_energy(el: Dict[str, Any]) -> float:
    """EG_p,d,y, summed over devices when the field carries a device array."""
    raw = el.get("EGp_d_y")
    if isinstance(raw, dict) and isinstance(raw.get("field0"), list):
        return sum(num(d.get("eg_p_d_y")) for d in raw["field0"])
    return num(raw)


def project_useful_energy(cs: Dict[str, Any], project_fuel: str) -> float:
    """EG_p,useful,y in TJ, on the meter-adjusted reading."""
    if project_fuel == "Electricity":
        el = cs.get("project_emission_electricity") or {}
        conv = num(el.get("mwhToTjConversionFactor_electricity"), 0.0036)
        eta = normalize_efficiency(el.get("energy_efficiency_pd_ηp_d_y") or el.get("energy_efficiency_pd"))
        return apply_mpe(metered_energy(el), el.get("meter_mpe_pct")) * conv * eta
    src = cs.get("project_emission_renewable_fuel") if project_fuel == "Renewable fuel" else cs.get("project_emission_fossil_fuel")
    src = src or {}
    usage = num(first_number(src.get("annual_fuel_usage"), src.get("fuel_usage_y"), 0))
    ncv = num(first_number(src.get("ncv_p_j"), src.get("netCalorificValue"), 0))
    eta = normalize_efficiency(first_number(src.get("eta_p_j"), src.get("efficiency"), 1))
    return usage * ncv * eta


# ---------------------------------------------------------------------------
# cap, DAF, BAU
# ---------------------------------------------------------------------------


def apply_cap_daf_bau(be_unadj_y: float, case_data: Dict[str, Any], efb_for_back_calc: Optional[float]) -> Dict[str, Any]:
    """Eq. 14 to Eq. 17: consumption cap, downward adjustment, BAU comparison."""
    cap_applied = False
    daf_applied = False

    p_cap = first_number(case_data.get("p_cap"), case_data.get("consumption_cap_per_person_per_year"))
    n_users = first_number(case_data.get("n_users_y"))
    if n_users is None:
        hs = first_number(case_data.get("household_size_project"), case_data.get("hs_p"))
        hh = first_number(case_data.get("household_count"), case_data.get("number_of_households"))
        if hs is not None and hh is not None:
            n_users = hs * hh

    egb_back_calc = be_unadj_y / efb_for_back_calc if efb_for_back_calc else 0.0

    be_unc = be_unadj_y
    egb_adj = egb_back_calc
    if p_cap is not None and n_users is not None and n_users > 0 and p_cap > 0:
        threshold = p_cap * n_users
        if egb_back_calc > threshold:
            egb_adj = threshold
            cap_applied = True
            be_unc = egb_adj * efb_for_back_calc if efb_for_back_calc else be_unadj_y * (threshold / egb_back_calc)

    daf = num(first_number(case_data.get("daf_net_zero"), case_data.get("discount_aggregate_factor"), 0))
    be_adj = be_unc
    if daf > 0:
        be_adj = be_unc * (1 - daf)
        daf_applied = True

    bau = first_number(case_data.get("bau_y"), case_data.get("business_as_usual_emissions"))
    be_y = be_adj
    if bau is not None and bau >= 0:
        be_y = min(be_adj, bau)
    else:
        bau = be_adj

    return {
        "be_unadj_y": be_unadj_y,
        "egb_back_calc_y": egb_back_calc,
        "egb_adj": egb_adj,
        "be_unc_y": be_unc,
        "be_adj_y": be_adj,
        "bau_y": bau,
        "be_y": be_y,
        "cap_applied": cap_applied,
        "daf_applied": daf_applied,
    }


# ---------------------------------------------------------------------------
# baselines by method
# ---------------------------------------------------------------------------


def _case_rows(case: Dict[str, Any]) -> List[Dict[str, Any]]:
    return case.get("baseline_emission_case_common_values") or []


def baseline_method_1(cs: Dict[str, Any], project_fuel: str) -> Dict[str, Any]:
    """Method 1, Water Boiling Test, useful-energy basis. Eq. 1 and Eq. 3."""
    case = cs.get("case1") or {}
    rows = _case_rows(case)
    precision_met = first_bool(case.get("baseline_precision_met"), case.get("nine_zero_ten_precision_met"))
    precision_met = True if precision_met is None else precision_met

    efb = ef_b_useful_from_code(rows, precision_met)
    egp = project_useful_energy(cs, project_fuel)
    out = apply_cap_daf_bau(efb * egp, case, efb)
    out.update({
        "efb_useful": efb,
        "efb_useful_declared": ef_b_useful_from_formula(rows, precision_met),
        "egp_useful_y": egp,
        "method": "method_1_wbt",
    })
    return out


def baseline_method_2(cs: Dict[str, Any], project_fuel: str) -> Dict[str, Any]:
    """Method 2, Controlled Cooking Test, specific-consumption ratio. Eq. 2 and Eq. 44.

    EF_b,input is energy-weighted with no proportion term: the daily usage
    already carries the mix.
    """
    case = cs.get("case2") or {}
    rows = _case_rows(case)
    ba = baseline_arrays(rows)
    combined = [ba["co2"][i] + ba["nonco2"][i] + ba["upstream"][i] for i in range(len(ba["co2"]))]
    numerator = sum_product(ba["daily"], combined)
    denominator = sum_product(ba["daily"], ba["ncv"])
    if denominator == 0:
        raise ZeroDivisionError("Method 2 baseline: EF_b,input denominator is zero")
    ef_input = numerator / denominator

    sc_b = first_number(case.get("sc_b_mean"), case.get("SC_b_mean"))
    if sc_b is None:
        if any(v > 0 for v in ba["spec"]):
            sc_b = sum_product(ba["prop"], ba["spec"]) / 1000.0
        else:
            sc_b = 0.0
    sc_p = first_number(case.get("sc_p_mean"), case.get("specificEnergyConsumptionPerPerson_case2"), case.get("SCp"))
    if not sc_p:
        raise ValueError("Method 2: project specific consumption is required and must be non-zero")

    precision_met = first_bool(case.get("sc_ratio_precision_met"), case.get("nine_zero_ten_precision_met"))
    precision_met = True if precision_met is None else precision_met
    lb90 = first_number(case.get("sc_ratio_lb90"))
    ratio = (sc_b / sc_p) if (precision_met or lb90 is None) else lb90

    conv = num(first_number(case.get("mwhToTjConversionFactor_case2"), 1), 1.0)
    if project_fuel == "Electricity":
        el = cs.get("project_emission_electricity") or {}
        eg_d_y = metered_energy(el)
        if el.get("no_of_days_per_year"):
            eg_d_y = (eg_d_y / 1000.0) * num(el.get("no_of_days_per_year"))
    else:
        n_hh = num(first_number(case.get("no_of_people_hh_case2"), 1), 1.0)
        eg_d_y = (sc_p * n_hh * 3 * 365) / 3.6

    be_unadj = eg_d_y * ratio * conv * ef_input
    out = apply_cap_daf_bau(be_unadj, case, ef_input or None)
    out.update({
        "efb_input": ef_input, "sc_ratio": ratio, "sc_b_mean": sc_b,
        "eg_input_y": eg_d_y, "method": "method_2_cct",
    })
    return out


def baseline_method_3(cs: Dict[str, Any], project_fuel: str) -> Dict[str, Any]:
    """Method 3, Kitchen Performance Test, measured consumption. Eq. 5 and Eq. 6.

    The baseline is the measured difference in per-person energy between the
    baseline and project kitchens, priced at the baseline emission factor and
    scaled by users. A negative difference credits nothing.
    """
    case = cs.get("case3") or {}
    kpt_rows = case.get("baseline_kpt_rows") or _case_rows(case)
    project_kpt = case.get("project_kpt_summary") or {}

    precision_met = first_bool(case.get("ec_b_kpt_precision_met"), case.get("nine_zero_ten_precision_met"))
    precision_met = True if precision_met is None else precision_met

    ec_mean = 0.0
    ec_lb90 = 0.0
    ef_num = 0.0
    ef_den = 0.0
    for row in kpt_rows:
        row = row or {}
        prop = num(first_number(row.get("prop_i"), row.get("prop_i_j"), row.get("proportion"), 1), 1.0)
        mean_v = num(first_number(row.get("ec_b_kpt_i_mean"), row.get("baseline_kpt_consumption_mean"), 0))
        lb90_v = num(first_number(row.get("ec_b_kpt_i_lb90"), row.get("baseline_kpt_consumption_lb90"), mean_v))
        ncv = num(first_number(
            row.get("ncv_b_i"), row.get("netCalorificValueTJPerTonne_NCVb_fuel"), row.get("ncv_b"), 1
        ), 1.0)
        ec_mean += prop * mean_v * ncv
        ec_lb90 += prop * lb90_v * ncv

        weight = num(first_number(
            row.get("prop_i"), row.get("prop_i_j"), row.get("dailyfuelUsageKg"), row.get("fuel_usage_kg"), 1
        ), 1.0)
        fnrb = num(first_number(row.get("fnrb_i_y"), 1), 1.0) if uses_fnrb(row) else 1.0
        ef_co2 = num(first_number(row.get("ef_b_i_co2"), row.get("co2EmissionFactorTco2PerTJ_EFb_fuel"), 0))
        ef_non = num(first_number(row.get("ef_b_i_non_co2"), row.get("Nonco2EmissionFactorTco2PerTJ_EFb_fuel"), 0))
        uef = num(first_number(row.get("uef_b_i"), 0))
        ef_num += weight * (ef_co2 * fnrb * ncv + ef_non * ncv + uef * ncv)
        ef_den += weight * ncv

    ec_b_kpt = ec_mean if precision_met else ec_lb90
    efb_kpt = (ef_num / ef_den) if ef_den > 0 else 0.0

    project_precision = first_bool(
        project_kpt.get("project_kpt_precision_met"), case.get("project_kpt_precision_met")
    )
    project_precision = True if project_precision is None else project_precision
    if project_precision:
        ec_p_kpt = first_number(
            project_kpt.get("ec_p_kpt_mean"), project_kpt.get("ec_p_kpt"),
            project_kpt.get("project_kpt_consumption"), case.get("project_kpt_consumption"),
        )
    else:
        ec_p_kpt = first_number(
            project_kpt.get("ec_p_kpt_ub90"), project_kpt.get("ec_p_kpt_mean"),
            project_kpt.get("ec_p_kpt"), project_kpt.get("project_kpt_consumption"),
        )
    ec_p_kpt = 0.0 if ec_p_kpt is None else ec_p_kpt

    er_b_unadj = max(0.0, (ec_b_kpt - ec_p_kpt) * efb_kpt)
    n_users = first_number(case.get("n_users_y"), case.get("number_of_users"))
    if n_users is not None and n_users > 0:
        er_b_unadj *= n_users

    out = apply_cap_daf_bau(er_b_unadj, case, efb_kpt or None)
    out.update({
        "efb_kpt": efb_kpt, "ec_b_kpt": ec_b_kpt, "ec_p_kpt": ec_p_kpt,
        "er_b_unadj": er_b_unadj, "method": "method_3_kpt",
    })
    return out


# ---------------------------------------------------------------------------
# activity emissions and leakage
# ---------------------------------------------------------------------------


EMBODIED_PER_DEVICE = 0.017  # tCO2e per disseminated device
MARKET_LEAKAGE_RATE = 0.02  # fraction of net emission reductions


def activity_emissions(cs: Dict[str, Any], project_fuel: str, baseline: Dict[str, Any]) -> float:
    """AE_y. Recomputed from components rather than read off a declared field.

    A declared PE_y in the submitted document is a claim; the components are
    the evidence. Method 3 prices project consumption at the project emission
    factor over the user population instead.
    """
    if str(baseline.get("method")) == "method_3_kpt":
        case = cs.get("case3") or {}
        project_kpt = case.get("project_kpt_summary") or {}
        ec_p = num(baseline.get("ec_p_kpt"))
        ef_p = num(first_number(
            project_kpt.get("ef_p_kpt"), project_kpt.get("project_emission_factor"),
            case.get("ef_p_kpt"), (cs.get("project_emission_electricity") or {}).get("EFel_y"), 0,
        ))
        n_users = num(first_number(case.get("n_users_y"), case.get("number_of_users"), 1), 1.0)
        return ec_p * ef_p * n_users

    if project_fuel == "Electricity":
        el = cs.get("project_emission_electricity") or {}
        eg = apply_mpe(metered_energy(el), el.get("meter_mpe_pct"))
        return eg * num(el.get("EFel_y")) * (1 + num(el.get("TDL_j_y")))

    src = (cs.get("project_emission_renewable_fuel") if project_fuel == "Renewable fuel" else cs.get("project_emission_fossil_fuel")) or {}
    usage = num(first_number(src.get("annual_fuel_usage"), src.get("fuel_usage_y"), 0))
    ncv = num(first_number(src.get("ncv_p_j"), src.get("netCalorificValue"), 0))
    ef = num(first_number(src.get("ef_p_j_co2"), src.get("EFp_i"), 0))
    return usage * ncv * ef


def leakage(cs: Dict[str, Any], be_y: float, ae_y: float) -> Dict[str, float]:
    """LE_y = LE_embodied,y + LE_market,y. Eq. 24 to Eq. 26.

    Market leakage is a fraction of the net reduction, not of the baseline.
    Charging it on the gross baseline overstates leakage by the size of the
    project's own emissions.
    """
    le = cs.get("leakage_emission") or {}
    option = str(cs.get("leakage_option") or le.get("leakage_option") or "").lower()

    n_dis = num(first_number(le.get("n_disseminated_y"), le.get("devices_disseminated"), 0))
    embodied = n_dis * EMBODIED_PER_DEVICE

    if option == "de_minimis":
        market = 0.0
    else:
        net = be_y - ae_y
        market = net * MARKET_LEAKAGE_RATE if net > 0 else 0.0

    return {"le_embodied_y": embodied, "le_market_y": market, "le_y": embodied + market}


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

BASELINE_BY_METHOD = {
    "method_1_wbt": baseline_method_1,
    "method_2_cct": baseline_method_2,
    "method_3_kpt": baseline_method_3,
}


def calculate(cs: Dict[str, Any]) -> Dict[str, Any]:
    """Run the full ER pipeline over one credentialSubject.

    Returns the document with `emission_reduction` populated, matching the
    shape the Guardian block writes so the two can be compared field by field.
    """
    cs = cs.get("credentialSubject") if isinstance(cs.get("credentialSubject"), dict) else cs
    method = str(cs.get("methodology_method") or "method_1_wbt")
    project_fuel = str(cs.get("project_fuel") or "Electricity")

    fn = BASELINE_BY_METHOD.get(method)
    if fn is None:
        raise ValueError(f"Unknown methodology_method: {method}")

    baseline = fn(cs, project_fuel)
    ae_y = activity_emissions(cs, project_fuel, baseline)
    lk = leakage(cs, baseline["be_y"], ae_y)
    er_y = baseline["be_y"] - ae_y - lk["le_y"]

    result = dict(cs)
    result["emission_reduction"] = {
        "be_unadj_y": baseline["be_unadj_y"],
        "be_unc_y": baseline["be_unc_y"],
        "be_adj_y": baseline["be_adj_y"],
        "bau_y": baseline["bau_y"],
        "be_y": baseline["be_y"],
        "ae_y": ae_y,
        "le_embodied_y": lk["le_embodied_y"],
        "le_market_y": lk["le_market_y"],
        "le_y": lk["le_y"],
        "er_y": er_y,
        "ER_y": er_y,
        "cap_applied": baseline["cap_applied"],
        "daf_applied": baseline["daf_applied"],
    }
    result["_diagnostics"] = {
        "method": baseline.get("method"),
        "efb_useful": baseline.get("efb_useful"),
        "efb_useful_declared": baseline.get("efb_useful_declared"),
        "efb_input": baseline.get("efb_input"),
        "egp_useful_y": baseline.get("egp_useful_y"),
    }
    return result


def declared_vs_code(cs: Dict[str, Any]) -> Optional[Dict[str, float]]:
    """Difference between Eq. 1 as declared and Eq. 1 as executed.

    Returns None for methods where the audit block declares no competing form.
    """
    if str(cs.get("methodology_method") or "") != "method_1_wbt":
        return None
    case = cs.get("case1") or {}
    rows = _case_rows(case)
    if not rows:
        return None
    precision_met = first_bool(case.get("baseline_precision_met")) or True
    code = ef_b_useful_from_code(rows, precision_met)
    declared = ef_b_useful_from_formula(rows, precision_met)
    egp = project_useful_energy(cs, str(cs.get("project_fuel") or "Electricity"))
    return {
        "ef_code": code,
        "ef_declared": declared,
        "ef_delta_pct": ((declared - code) / code * 100.0) if code else 0.0,
        "be_code": code * egp,
        "be_declared": declared * egp,
        "be_delta_tco2e": (declared - code) * egp,
    }
