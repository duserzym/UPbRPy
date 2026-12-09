"""Uncertainty names at portable writer boundaries; engine keys stay stable."""
from __future__ import annotations

import re


def _selected_terms(attrs):
    settings = attrs.get("uncertainty_settings", {})
    terms = "selected_ref"
    if settings.get("propagate_decay_constants"):
        terms += "_decay"
    if settings.get("propagate_u238_u235"):
        terms += "_u_ratio"
    if settings.get("long_term_reproducibility_mode", "none") != "none":
        terms += "_long_term"
    return terms


def _preferred_budget(attrs):
    """Describe the chosen preferred-date budget, including enabled systematics."""
    decision = attrs.get("reduction_decision", {})
    budget = "incl_session" if decision.get("include_calibration_uncertainty", True) else "internal"
    if attrs.get("preferred_uses_selected_systematics", False):
        budget += "_" + _selected_terms(attrs)
    return budget


def _human_budget(budget):
    """Readable version of a portable budget token."""
    return (budget.replace("incl_session", "incl. session")
            .replace("selected_ref", "reference").replace("u_ratio", "U isotope")
            .replace("long_term", "long-term").replace("_", " + "))


def _raw_depth_quantity(base):
    """Exclude every calibrated/common-Pb branch from raw sweep budgets."""
    return not any(token in base for token in ("corrected", "_age", "_date"))


def _formatted_uncertainty_label(column):
    """State analytical/full budgets on formatted headings, preserving keys."""
    label = column.label
    if column.key != "disc_2s_pct" and not re.search(r"_(?:2e|1s)(?:_|%|$)", column.key):
        return label
    if column.key.endswith(("_2e_with_calibration_downhole", "_2e_with_calibration_downhole%")):
        units = "%" if column.unit == "%" else "abs"
        return label.replace("±2s", "±2s " + units + " incl. session + downhole")
    if "±2s-sys" in label:
        return label.replace("±2s-sys", "±2s-sys abs full systematic")
    if "±2s" in label:
        units = "%" if column.unit == "%" and column.key != "disc_2s_pct" else "abs"
        return label.replace("±2s", "±2s " + units + " internal")
    if "±1s" in label:
        return label.replace("±1s", "±1s abs internal")
    return label


def uncertainty_export_name(column, *, context="spot", attrs=None):
    """Return an explicit sigma/units/budget header without changing values.

    ``incl_session_downhole`` adds the optional joint downhole/session fit term;
    ``incl_session`` always excludes it.
    ``context`` is ``spot`` or ``depth``. ``legacy`` marks duplicate engine
    aliases, keeping every column and its position without duplicate headers.
    """
    attrs = attrs or {}
    name = str(column)
    if name == "U 2SD (µg g-1)":
        return "U 2s abs internal (µg g-1)"
    if name == "U 95% CI (µg g-1)":
        return "U 95% CI abs internal (µg g-1)"
    if "2σ" in name:
        if "2σ analytical" in name:
            return name.replace("2σ analytical", "2σ abs internal")
        if "2σ incl. session + downhole" in name:
            return name.replace("2σ incl. session + downhole", "2σ abs incl. session + downhole")
        if "2σ incl. calibration" in name:
            return name.replace("2σ incl. calibration", "2σ abs incl. session")
        if "2σ selected total" in name:
            budget = "incl_session"
            if attrs.get("preferred_uses_selected_systematics"):
                budget += "_" + _selected_terms(attrs)
            return name.replace("2σ selected total", "2σ abs selected total " + _human_budget(budget))
        if name == "Preferred date 2σ (Ma)":
            return name.replace("2σ", "2σ abs " + _human_budget(_preferred_budget(attrs)))
    if name == "2s":
        return "preferred_date_2s_abs_internal"
    if name == "2s_sys":
        return "preferred_date_2s_abs_full_systematic"
    if name.endswith("_session_correction_1s"):
        return name + "_abs_session_scatter"
    match = re.fullmatch(r"(.+)_2e(.*)", name)
    if match:
        base, suffix = match.groups()
        units = "pct" if suffix.endswith("%") else "abs"
        suffix = suffix.removesuffix("%")
        branch = {"_no_calibration": "internal", "_with_calibration": "incl_session",
                  "_with_calibration_downhole": "incl_session_downhole"}
        if suffix in branch:
            budget = branch[suffix]
        elif suffix.endswith("_selected_systematic"):
            mode = suffix.removesuffix("_selected_systematic")
            budget = branch.get(mode, "incl_session") + "_" + _selected_terms(attrs)
            if not mode:
                budget += "_legacy"
        elif suffix in {"_calibration_fit", "_session_fit", "_downhole_fit"}:
            budget = suffix[1:]
        elif suffix in {"_decay_constants", "_u238_u235", "_decay_and_u238_u235", "_long_term_reproducibility"}:
            budget = {"_decay_constants": "decay", "_u238_u235": "u_ratio",
                      "_decay_and_u238_u235": "decay_u_ratio",
                      "_long_term_reproducibility": "long_term"}[suffix] + "_only"
        elif suffix:
            raise ValueError(f"Unrecognized uncertainty suffix: {name}")
        elif base.startswith("preferred_"):
            budget = _preferred_budget(attrs)
        elif base in {"accepted_age", "accepted_date"}:
            budget = "reference"
        elif base == "weighted_mean":
            budget = _preferred_budget(attrs)
        elif base == "disc":
            budget = "incl_session"
        elif base.endswith("_baseline"):
            budget = "baseline_only"
        elif base.endswith("_counting"):
            budget = "counting_only"
        elif base in {"206Pb/204Pb", "206Pb/208Pb", "204Pb"}:
            budget = "internal"
        elif context == "depth" and _raw_depth_quantity(base):
            budget = "internal"
        else:
            budget = "incl_session_legacy"
        return f"{base}_2s_{units}_{budget}"
    match = re.fullmatch(r"([A-Z][a-z]?)_(1s|2s|95CI)(%?)", name)
    if match:
        base, coverage, pct = match.groups()
        return f"{base}_{coverage.lower()}_{'pct' if pct else 'abs'}_internal"
    return column


def export_uncertainty_frame(frame, *, context="spot"):
    """Rename a copy for CSV/XLSX; retain order, dtypes and numeric bit patterns."""
    names = [uncertainty_export_name(c, context=context, attrs=frame.attrs) for c in frame]
    if len(set(names)) != len(names):
        raise ValueError("Uncertainty export would produce duplicate headers")
    result = frame.copy(deep=False)
    result.columns = names
    return result


def restore_uncertainty_names(frame, *, context="spot"):
    """Accept both portable explicit names and historical engine/export names.

    If both spellings occur, retain the historical column as authoritative.
    This helper does not infer a budget for historical bare ``_2e`` values.
    """
    mapping = {}
    for column in frame:
        name = str(column)
        if name == "U 2s abs internal (µg g-1)":
            mapping[column] = "U 2SD (µg g-1)"
            continue
        if name == "U 95% CI abs internal (µg g-1)":
            mapping[column] = "U 95% CI (µg g-1)"
            continue
        if name.startswith("Preferred date 2σ abs ") and name.endswith(" (Ma)"):
            mapping[column] = "Preferred date 2σ (Ma)"
            continue
        if "2σ abs selected total " in name:
            mapping[column] = re.sub(r"2σ abs selected total .+?(?= \(Ma\)$)",
                                     "2σ selected total", name)
            continue
        if "2σ abs internal" in name:
            mapping[column] = name.replace("2σ abs internal", "2σ analytical")
            continue
        if "2σ abs incl. session + downhole" in name:
            mapping[column] = name.replace("2σ abs incl. session + downhole", "2σ incl. session + downhole")
            continue
        if "2σ abs incl. session" in name:
            mapping[column] = name.replace("2σ abs incl. session", "2σ incl. calibration")
            continue
        if name.endswith("_session_correction_1s_abs_session_scatter"):
            mapping[column] = name.removesuffix("_abs_session_scatter")
            continue
        match = re.fullmatch(r"(.+)_(2s|1s|95ci)_(abs|pct)_(.+)", name)
        if not match:
            continue
        base, coverage, units, budget = match.groups()
        pct = "%" if units == "pct" else ""
        if coverage != "2s" or re.fullmatch(r"[A-Z][a-z]?", base):
            mapping[column] = f"{base}_{'95CI' if coverage == '95ci' else coverage}{pct}"
            continue
        if base.startswith("preferred_") or base in {"weighted_mean", "accepted_age", "accepted_date", "disc"}:
            suffix = ""
        elif "selected_ref" in budget:
            suffix = ("" if budget.endswith("_legacy") else
                      "_no_calibration" if budget.startswith("internal_") else "_with_calibration") + "_selected_systematic"
        elif budget.endswith("_legacy") or budget in {"internal", "baseline_only", "counting_only"}:
            # Raw depth errors and auxiliary ratios have no calibration
            # branch; other internal columns restore the explicit branch.
            suffix = "" if budget != "internal" else "_no_calibration"
            if budget == "internal" and (base in {"206Pb/204Pb", "206Pb/208Pb", "204Pb"} or (context == "depth" and _raw_depth_quantity(base))):
                suffix = ""
        else:
            suffix = {"calibration_fit": "_calibration_fit", "session_fit": "_session_fit",
                      "downhole_fit": "_downhole_fit", "incl_session": "_with_calibration",
                      "incl_session_downhole": "_with_calibration_downhole", "decay_only": "_decay_constants",
                      "u_ratio_only": "_u238_u235", "decay_u_ratio_only": "_decay_and_u238_u235",
                      "long_term_only": "_long_term_reproducibility"}.get(budget)
            if suffix is None:
                continue
        mapping[column] = base + "_2e" + suffix + pct
    result = frame.copy(deep=False)
    for source, target in mapping.items():
        if target in result and target != source:
            result = result.drop(columns=source)
        else:
            result = result.rename(columns={source: target})
    return result
