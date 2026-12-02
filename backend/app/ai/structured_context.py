"""예측 카드 구조화 묶음. 허용된 그룹만 근거로 남긴다.

묶음이 없거나 서명이 맞지 않으면 이 모듈은 아무것도 등록하지 않는다.
서명 값은 비교에만 쓰고 근거에는 넣지 않는다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

SCALE_LABELS = {
    "linear": "선형",
    "log": "로그(semi-log)",
    "loglog": "로그-로그(log-log)",
}
_AMOUNT_KEYS = (
    ("y_hat", "모형 추정값"),
    ("pi_lower", "예측구간 하한"),
    ("pi_upper", "예측구간 상한"),
    ("ci_lower", "신뢰구간 하한"),
    ("ci_upper", "신뢰구간 상한"),
)
_FORBIDDEN_INPUTS = frozenset({
    "y_hat", "pi_lower", "pi_upper", "ci_lower", "ci_upper", "price",
    "unit_price", "unit_estimates", "estimate", "dependent",
})
# engine.CONTINUOUS_VARS 와 같은 연속 설명변수. 여기 없는 이름은 적용 범위에 넣지 않는다.
CONTINUOUS_INPUTS = frozenset({
    "gross_area", "land_area", "building_age", "region_population",
    "region_land_p50", "region_apt_p50", "region_apt_n", "region_comm_p50",
    "region_comm_n", "assessed_land_price",
})
INPUT_UNITS = {
    "gross_area": "㎡", "land_area": "㎡", "building_age": "년",
    "assessed_land_price": "원/㎡",
}
_AREA_STATUS = frozenset({"ok", "missing", "non_positive", "non_finite", "non_representable"})
_KIND_KO = {
    "zone_type": "용도지역",
    "building_use": "건축물용도",
    "structure_group": "구조",
    "road_width_label": "도로조건",
    "predict_asset_type": "유형",
    "region_leaf": "지역",
}
_BASIS_KO = {"land_area": "대지면적", "gross_area": "연면적"}
_PER_KO = {"m2": "㎡당", "pyeong": "평당"}
_PER_UNIT = {"m2": "만원/㎡", "pyeong": "만원/평"}
_STAT_KO = {
    "estimate": "환산단가(일체)",
    "pi_lower": "환산단가(일체) 예측구간 하한",
    "pi_upper": "환산단가(일체) 예측구간 상한",
    "ci_lower": "환산단가(일체) 평균 추정범위 하한",
    "ci_upper": "환산단가(일체) 평균 추정범위 상한",
}
COEFFICIENT_LIMIT = 40


def structured_bundle(facts: dict | None) -> dict | None:
    if not isinstance(facts, dict):
        return None
    bundle = facts.get("structured")
    return bundle if isinstance(bundle, dict) else None


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)):
        return None
    return float(value)


def _whole(value: Any) -> int | None:
    number = _number(value)
    if number is None or float(number) != int(number):
        return None
    return int(number)


def signatures_match(bundle: dict) -> bool:
    model = bundle.get("model") if isinstance(bundle.get("model"), dict) else {}
    estimate = bundle.get("estimate") if isinstance(bundle.get("estimate"), dict) else {}
    left = _text(model.get("signature"))
    right = _text(estimate.get("verified_model_signature"))
    return left is not None and left == right


def accepted_bundle(facts: dict | None) -> dict | None:
    bundle = structured_bundle(facts)
    if bundle is None or not signatures_match(bundle):
        return None
    return bundle


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _items(value: Any) -> list:
    return value if isinstance(value, list) else []


def _known_scale(value: Any) -> str | None:
    return value if isinstance(value, str) and value in SCALE_LABELS else None


def _member(value: Any, allowed: frozenset | dict) -> bool:
    return isinstance(value, str) and value in allowed


@dataclass
class PredictionView:
    """복합 예측 문맥을 한 번 정규화한 공개 결과."""

    hidden: bool = False
    hide_note: str | None = None
    amounts: dict[str, float] = field(default_factory=dict)
    interval_level: Any = None
    unit_estimates: dict | None = None
    bundle: dict | None = None
    rejected_bundle: bool = False
    source: str = "none"
    n: Any = None
    regression_n: Any = None
    adj_r_squared: Any = None
    warnings: list = field(default_factory=list)
    response_scale: Any = None
    extrapolation_level: Any = None
    duan_factor: Any = None
    admin_level: Any = None


def _amount_map(raw: dict) -> dict[str, float]:
    amounts: dict[str, float] = {}
    for key, _label in _AMOUNT_KEYS:
        number = _number(raw.get(key))
        if number is not None:
            amounts[key] = number
    return amounts


def _has_amount(raw: dict) -> bool:
    return any(_number(raw.get(key)) is not None for key, _label in _AMOUNT_KEYS)


def normalize_prediction(facts: dict | None) -> PredictionView:
    """facts 전체에서 공개 금액·단가·묶음·숨김을 한 번만 고른다.

    우선순위는 유효 묶음, 평면, 중첩이다. 어느 표현이든 숨김 신호가 있으면 금액과 단가는 없다.
    묶음이 거부되면 단가는 평면·중첩 어디에서도 가져오지 않는다.
    """
    from app.ai.prediction_narrative import prediction_amounts_hidden, prediction_hide_note

    raw = facts if isinstance(facts, dict) else {}
    bundle = structured_bundle(raw)
    accepted = accepted_bundle(raw)
    nested = raw.get("prediction") if isinstance(raw.get("prediction"), dict) else None
    estimate = _dict(bundle.get("estimate")) if bundle else {}
    signals = [item for item in (estimate, raw, nested) if item and prediction_amounts_hidden(item)]
    hidden = bool(signals)
    note = next((prediction_hide_note(item) for item in signals if prediction_hide_note(item)), None)
    view = PredictionView(hidden=hidden, hide_note=note, rejected_bundle=bundle is not None and accepted is None)
    if accepted is not None:
        sample = _dict(accepted.get("sample"))
        fit = _dict(accepted.get("fit"))
        view.source = "bundle"
        view.bundle = accepted
        view.amounts = {} if hidden else _amount_map(estimate)
        view.unit_estimates = None if hidden else _safe_units(accepted.get("unit_estimates"))
        view.interval_level = _number(estimate.get("interval_level"))
        view.n = _whole(sample.get("n"))
        view.adj_r_squared = _number(fit.get("adj_r_squared"))
        view.response_scale = _known_scale(estimate.get("response_scale")) or _known_scale(_dict(accepted.get("model")).get("response_scale"))
        view.extrapolation_level = _whole(estimate.get("extrapolation_level"))
        view.duan_factor = _number(estimate.get("duan_factor"))
        view.warnings = estimate.get("warnings") if isinstance(estimate.get("warnings"), list) else []
        return view
    if _has_amount(raw):
        origin = raw
        view.source = "flat"
    elif nested is not None:
        origin = nested
        view.source = "nested"
    else:
        origin = raw
        view.source = "none"
    view.amounts = {} if hidden else _amount_map(origin)
    view.interval_level = origin.get("interval_level")
    view.n = origin.get("n")
    view.regression_n = origin.get("regression_n")
    view.adj_r_squared = origin.get("adj_r_squared")
    view.warnings = origin.get("warnings") if isinstance(origin.get("warnings"), list) else []
    view.response_scale = origin.get("response_scale") if isinstance(origin.get("response_scale"), str) else None
    view.extrapolation_level = origin.get("extrapolation_level")
    view.duan_factor = origin.get("duan_factor")
    view.admin_level = origin.get("admin_level")
    return view


def _hidden(estimate: dict) -> bool:
    from app.ai.prediction_narrative import prediction_amounts_hidden

    return prediction_amounts_hidden(estimate)


def _hide_note(estimate: dict) -> str | None:
    from app.ai.prediction_narrative import prediction_hide_note

    return prediction_hide_note(estimate)


def display_facts(bundle: dict) -> dict:
    """설명·스냅샷이 쓰는 공개 추정. 숨김이면 금액과 환산단가가 없다."""
    estimate = bundle.get("estimate") if isinstance(bundle.get("estimate"), dict) else {}
    sample = bundle.get("sample") if isinstance(bundle.get("sample"), dict) else {}
    fit = bundle.get("fit") if isinstance(bundle.get("fit"), dict) else {}
    hidden = _hidden(estimate)
    view: dict[str, Any] = {
        "response_scale": _known_scale(estimate.get("response_scale")),
        "extrapolation_level": _whole(estimate.get("extrapolation_level")),
        "y_hat_suppressed": estimate.get("y_hat_suppressed") is True,
        "interval_level": _number(estimate.get("interval_level")),
        "nonpositive_estimate": estimate.get("nonpositive_estimate") is True,
        "negative_lower_bound": estimate.get("negative_lower_bound") is True,
        "warnings": estimate.get("warnings") if isinstance(estimate.get("warnings"), list) else [],
        "n": _whole(sample.get("n")),
        "adj_r_squared": _number(fit.get("adj_r_squared")),
        "duan_factor": _number(estimate.get("duan_factor")),
    }
    if hidden:
        view["amount_hide_note"] = _hide_note(estimate)
        return view
    for key, _label in _AMOUNT_KEYS:
        view[key] = _number(estimate.get(key))
    view["unit_estimates"] = _public_units(bundle.get("unit_estimates"))
    return view


def _safe_units(raw: Any) -> dict | None:
    try:
        return _public_units(raw)
    except (TypeError, ValueError):
        return None


def _public_units(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    areas = []
    for row in _items(raw.get("areas")):
        if not isinstance(row, dict) or not _member(row.get("basis"), _BASIS_KO) or not _member(row.get("status"), _AREA_STATUS):
            continue
        areas.append({"basis": row["basis"], "status": row["status"], "area_m2": _number(row.get("area_m2"))})
    ok = {row["basis"] for row in areas if row["status"] == "ok"}
    values = []
    for row in _items(raw.get("values")):
        try:
            if not isinstance(row, dict):
                continue
            basis, per, stat = row.get("basis"), row.get("per"), row.get("stat")
            value = _number(row.get("value"))
            if not _member(basis, _BASIS_KO) or basis not in ok or not _member(per, _PER_KO) or not _member(stat, _STAT_KO) or value is None:
                continue
            if "unit" in row and row.get("unit") != _PER_UNIT[per]:
                continue
            values.append({
                "basis": basis, "per": per, "stat": stat, "value": value,
                "unit": _PER_UNIT[per],
                "area_m2": _number(row.get("area_m2")),
            })
        except TypeError:
            continue
    if not areas and not values:
        return None
    return {"areas": areas, "values": values}


def format_coefficient(value: float) -> str:
    if value != 0 and abs(value) < 0.00005:
        return f"{value:.2e}"
    if abs(value) >= 100:
        return str(int(math.floor(value + 0.5)))
    if abs(value) >= 1:
        tenths = math.floor(value * 10 + 0.5) / 10
        text = f"{tenths:.1f}"
        return text[:-2] if text.endswith(".0") else text
    return f"{value:.4f}".rstrip("0").rstrip(".")


def format_statistic(value: float, digits: int = 2) -> str:
    if value != 0 and abs(value) < 0.5 * 10 ** (-digits):
        return f"{value:.2e}"
    scale = 10 ** digits
    rounded = math.floor(value * scale + 0.5) / scale
    return f"{rounded:.{digits}f}".rstrip("0").rstrip(".")


def select_coefficients(rows: list[dict], design: dict, limit: int = COEFFICIENT_LIMIT) -> tuple[list[dict], int]:
    design = design if isinstance(design, dict) else {}
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    continuous = set()
    for item in _items(design.get("continuous_columns")):
        if not isinstance(item, dict) or not isinstance(item.get("column"), str):
            continue
        if _member(item.get("input_name"), _FORBIDDEN_INPUTS):
            continue
        continuous.add(item["column"])
    selected = set()
    for item in _items(design.get("categories")):
        if not isinstance(item, dict) or not _member(item.get("kind"), _KIND_KO):
            continue
        if item.get("coefficient_row") is True and isinstance(item.get("column"), str):
            selected.add(item["column"])
    intercept = design.get("intercept") if isinstance(design.get("intercept"), str) else "const"

    def priority(row: dict) -> int:
        name = row.get("name")
        if name == intercept or name == "const":
            return 0
        if isinstance(name, str) and name in continuous:
            return 1
        if isinstance(name, str) and name in selected:
            return 2
        if row.get("identifiable") is False:
            return 3
        return 4

    ordered = sorted(enumerate(rows), key=lambda item: (priority(item[1]), item[0]))
    kept = [row for _index, row in ordered[:limit]]
    return kept, len(rows) - len(kept)


def register_prediction_bundle(result: Any, bundle: dict, *, hidden: bool | None = None, hide_note: str | None = None) -> None:
    """서명이 맞는 묶음만 호출한다. 근거에는 화면 라벨과 사실만 넣는다."""
    model = _dict(bundle.get("model"))
    estimate = _dict(bundle.get("estimate"))
    scale = _known_scale(model.get("response_scale")) or _known_scale(estimate.get("response_scale"))
    if scale is not None:
        result.notes.append(f"반응 척도: {SCALE_LABELS[scale]}")
    dependent = _text(model.get("dependent"))
    if dependent:
        result.notes.append(f"종속변수: {dependent}")
    transforms = model.get("transforms") if isinstance(model.get("transforms"), list) else []
    for item in transforms[:12]:
        text = _text(item)
        if text:
            result.notes.append(f"변수 변환: {text[:200]}")
    result.notes.append("개별공시지가는 반응 척도와 관계없이 로그다.")
    _sample(result, _dict(bundle.get("sample")))
    _fit(result, _dict(bundle.get("fit")))
    _validation(result, _dict(bundle.get("validation")))
    ranges = bundle.get("applicability") if isinstance(bundle.get("applicability"), list) else bundle.get("inputs")
    _applicability(result, ranges)
    design = _dict(bundle.get("design"))
    _references(result, design)
    _coefficients(result, bundle.get("coefficients"), design)
    _diagnostics(result, _dict(bundle.get("diagnostics")))
    forced_hidden = _hidden(estimate) if hidden is None else hidden
    if forced_hidden:
        from app.ai.prediction_narrative import interval_percent

        result.notes.append(hide_note or _hide_note(estimate) or "화면 표시: 추정금액 숨김")
        percent = interval_percent(estimate.get("interval_level"))
        if percent is not None:
            result.number("범위 수준", percent, "%")
        return
    _estimate(result, estimate)
    _units(result, bundle.get("unit_estimates"))


def _sample(result: Any, sample: dict) -> None:
    result.number("적합 거래", _whole(sample.get("n")), "건")
    result.number("변수 수", _whole(sample.get("n_vars")), "개")
    region = _text(sample.get("region"))
    if region:
        result.notes.append(f"지역: {region[:120]}")
    period = _text(sample.get("period"))
    if period:
        result.notes.append(f"자료 기간: {period[:80]}")
    year = _whole(sample.get("price_base_year"))
    if year is not None:
        result.number("가격 기준 연도", year, "년")


def _mark_fact(result: Any) -> None:
    ids = getattr(result, "computed_fact_ids", None)
    if ids is not None and result.facts:
        ids.add(len(result.facts) - 1)


def _computed_number(result: Any, *args: Any, **kwargs: Any) -> None:
    before = len(result.facts)
    result.number(*args, **kwargs)
    if len(result.facts) > before:
        _mark_fact(result)


def _mark_note(result: Any, text: str) -> None:
    ids = getattr(result, "computed_note_ids", None)
    if ids is not None:
        ids.add(len(result.notes))
    result.notes.append(text)


def _fit(result: Any, fit: dict) -> None:
    _computed_number(result, "결정계수 R²", _number(fit.get("r_squared")), digits=3)
    _computed_number(result, "조정 R²", _number(fit.get("adj_r_squared")), digits=3)
    _probability(result, "F 검정 p", _number(fit.get("f_p_value")))


def _validation(result: Any, validation: dict) -> None:
    _percent(result, "학습 MAPE", validation, "train_mape")
    _percent(result, "탐색 CV-MAPE", validation, "search_cv_mape")
    _percent(result, "확인 CV-MAPE", validation, "confirm_cv_mape")
    for key, label in (("search", "탐색"), ("confirm", "확인")):
        phase = validation.get(key) if isinstance(validation.get(key), dict) else {}
        _computed_number(result, f"{label} 요청 폴드", _whole(phase.get("requested_folds")), "개")
        _computed_number(result, f"{label} 완료 폴드", _whole(phase.get("completed_folds")), "개")
        _computed_number(result, f"{label} 평가 건수", _whole(phase.get("evaluated_n")), "건")
        _year_facts(result, f"{label} 요청 평가 연도", phase.get("requested_years"))
        _year_facts(result, f"{label} 완료 평가 연도", phase.get("completed_years"))
        reason = _text(phase.get("reason"))
        if reason:
            _mark_note(result, f"{label} 검증 사유: {reason[:400]}")


def _year_facts(result: Any, label: str, raw: Any) -> None:
    if isinstance(raw, list):
        for year in [_whole(item) for item in raw]:
            if year is not None:
                _computed_number(result, label, year, "년")
        return
    year = _whole(raw)
    if year is not None:
        _computed_number(result, label, year, "년")


def _percent(result: Any, label: str, payload: dict, key: str) -> None:
    if key not in payload:
        return
    value = _number(payload.get(key))
    if value is None:
        _mark_note(result, f"{label}는 없다")
        return
    _computed_number(result, label, value, "%", digits=2)


def _applicability(result: Any, raw: Any) -> None:
    if not isinstance(raw, list):
        return
    for row in raw[:24]:
        if not isinstance(row, dict) or not _member(row.get("name"), CONTINUOUS_INPUTS):
            continue
        name = row["name"]
        label = _text(row.get("label")) or name
        unit = INPUT_UNITS.get(name, "")
        result.number(f"{label} 입력값", _number(row.get("value")), unit)
        result.number(f"{label} 학습 최소", _number(row.get("min")), unit)
        result.number(f"{label} 학습 최대", _number(row.get("max")), unit)
        level = _whole(row.get("level"))
        if level is not None:
            result.number(f"{label} 외삽 수준", level)
        if isinstance(row.get("inside"), bool):
            result.notes.append(f"{label} 범위 {'안' if row['inside'] else '밖'}")


def _references(result: Any, design: dict) -> None:
    for row in _items(design.get("categories")):
        if not isinstance(row, dict) or not _member(row.get("kind"), _KIND_KO):
            continue
        kind = _KIND_KO[row["kind"]]
        reference = _text(row.get("reference"))
        if row.get("entered") is False:
            result.notes.append(f"{kind} 입력 없음")
        if reference:
            result.notes.append(f"{kind} 기준 범주: {reference}")


def _coefficients(result: Any, raw: Any, design: dict) -> None:
    rows = [row for row in _items(raw) if isinstance(row, dict) and _text(row.get("name")) and _number(row.get("estimate")) is not None]
    kept, omitted = select_coefficients(rows, design)
    for row in kept:
        name = str(row.get("name"))
        label = _text(row.get("label")) or name
        _shown_number(result, f"{label} 계수", _number(row.get("estimate")), format_coefficient)
        if _number(row.get("std_err")) is not None:
            _shown_number(result, f"{label} 표준오차", _number(row.get("std_err")), format_statistic)
        if _number(row.get("t_value")) is not None:
            _shown_number(result, f"{label} t", _number(row.get("t_value")), format_statistic)
        _probability(result, f"{label} p", _number(row.get("p_value")))
        if row.get("identifiable") is False:
            _mark_note(result, f"{label} 식별 불가")
    if omitted:
        _mark_note(result, f"계수 전체 {len(rows)}행 중 {omitted}행 생략")


def _shown_number(result: Any, label: str, value: float | None, formatter) -> None:
    if value is None:
        return
    shown = formatter(value)
    if "e" in shown.lower():
        _computed_number(result, label, float(shown))
        return
    _computed_number(result, label, float(shown), digits=len(shown.split(".")[1]) if "." in shown else 0)


def _probability(result: Any, label: str, value: float | None) -> None:
    if value is None or value < 0 or value > 1:
        return
    if value < 0.001:
        before = len(result.facts)
        result.text(label, "0.001 미만")
        if len(result.facts) > before:
            _mark_fact(result)
        return
    _computed_number(result, label, value, digits=3)


def _diagnostics(result: Any, diagnostics: dict) -> None:
    result.number("중위 오차", _number(diagnostics.get("bias_pct")), "%", digits=1)
    result.number("VIF 10 이상 변수", _whole(diagnostics.get("vif_ge_10")), "개")
    warning = _text(diagnostics.get("identification_warning"))
    if warning:
        result.notes.append(f"식별 경고: {warning[:400]}")


def _estimate(result: Any, estimate: dict) -> None:
    from app.ai.prediction_narrative import interval_percent, screen_round_manwon

    if _hidden(estimate):
        note = _hide_note(estimate)
        if note:
            result.notes.append(note)
    else:
        for key, label in _AMOUNT_KEYS:
            result.number(label, screen_round_manwon(estimate.get(key)), "만원")
        if estimate.get("nonpositive_estimate") is True:
            result.notes.append("모형 추정값이 0 이하다. 선형식 계산 결과이며 실제 거래금액이 아니다.")
        elif estimate.get("negative_lower_bound") is True:
            result.notes.append("구간 하한이 0 미만이다. 금액의 하한이 아니라 선형식 구간 계산의 값이다.")
    percent = interval_percent(estimate.get("interval_level"))
    if percent is not None:
        result.number("범위 수준", percent, "%")


def _units(result: Any, raw: Any) -> None:
    public = _safe_units(raw)
    if public is None:
        return
    for area in public["areas"]:
        status = area.get("status")
        if status == "ok":
            continue
        basis = _BASIS_KO.get(area.get("basis"), "면적")
        reason = {
            "missing": f"{basis} 입력이 없어 {basis} 기준 환산단가(일체)는 없다",
            "non_positive": f"{basis}이 0 이하라 {basis} 기준 환산단가(일체)는 없다",
            "non_finite": f"{basis}이 유한한 수가 아니라 {basis} 기준 환산단가(일체)는 없다",
            "non_representable": f"{basis} 기준 환산단가(일체)는 표현할 수 있는 범위를 넘는다",
        }.get(status)
        if reason:
            _mark_note(result, reason)
    for row in public["values"]:
        basis = _BASIS_KO[row["basis"]]
        label = f"{basis} 기준 {_PER_KO[row['per']]} {_STAT_KO[row['stat']]}"
        _computed_number(result, label, _number(row.get("value")), row.get("unit") or "", digits=1)
