"""회귀 응답에 이미 있는 분석 설정·검증·표본 단계를 근거 줄로 읽는다.

항목이 없거나 타입이 다르면 그 항목만 건너뛴다. 없는 값은 만들지 않는다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SettingNumber:
    label: str
    value: int | float
    unit: str = ""
    digits: int | None = None


@dataclass(frozen=True)
class RegressionSettings:
    numbers: tuple[SettingNumber, ...]
    notes: tuple[str, ...]


_STATUS_KO = {
    "available": "완료",
    "partial": "일부 제공",
    "unavailable": "미제공",
    "not_run": "미실행",
}
_ROLE_KO = {
    "selection_validation": "탐색",
    "independent_confirmation": "확인",
}
_RANGE_UNITS = {
    "gross_area": "㎡",
    "land_area": "㎡",
    "building_age": "년",
    "road_code": "m",
    "assessed_land_price": "원/㎡",
}


def format_number_fact(item: SettingNumber) -> str | None:
    """ScreenEvidence.number 와 같은 한 줄. 채팅 근거와 스냅샷이 이 문자열을 같이 쓴다."""
    value = item.value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if item.digits is not None and isinstance(value, float):
        number = f"{value:.{item.digits}f}"
    else:
        number = str(value) if isinstance(value, int) else f"{value:.8g}"
    return f"{item.label} {number}{item.unit}"


def read_regression_settings(raw: Any) -> RegressionSettings:
    numbers: list[SettingNumber] = []
    notes: list[str] = []
    try:
        if isinstance(raw, dict):
            _read(raw, numbers, notes)
    except Exception:
        return RegressionSettings(tuple(numbers), tuple(notes))
    return RegressionSettings(tuple(numbers), tuple(notes))


def _dict(value: Any) -> dict | None:
    return value if isinstance(value, dict) else None


def _text(value: Any, limit: int = 240) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:limit]


def _real(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _whole(value: Any) -> int | None:
    number = _real(value)
    if number is None:
        return None
    try:
        whole = int(number)
    except (OverflowError, ValueError):
        return None
    if number != whole:
        return None
    return whole


def _known(table: dict[str, str], value: Any) -> str | None:
    """화면 문구가 있는 문자열만 매핑한다. 배열·dict는 조회하지 않는다."""
    if not isinstance(value, str):
        return None
    return table.get(value)


def _keep(call) -> None:
    """한 읽기가 예외를 내도 이미 모은 항목과 다음 읽기는 남긴다."""
    try:
        call()
    except Exception:
        return


def _flag(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    return None


def _body(raw: dict) -> dict:
    primary = _dict(raw.get("primary"))
    return primary if primary is not None else raw


def _add_count(numbers: list[SettingNumber], label: str, value: Any, unit: str) -> None:
    number = _whole(value)
    if number is None:
        return
    numbers.append(SettingNumber(label, number, unit))


def _add_real(numbers: list[SettingNumber], label: str, value: Any, unit: str = "", digits: int | None = None) -> None:
    number = _real(value)
    if number is None:
        return
    numbers.append(SettingNumber(label, number, unit, digits))


def _read(raw: dict, numbers: list[SettingNumber], notes: list[str]) -> None:
    body = _body(raw)
    _keep(lambda: _iqr(raw, numbers, notes))
    _keep(lambda: _missing(body, numbers, notes))
    _keep(lambda: _excluded(raw, notes))
    if body is not raw:
        _keep(lambda: _excluded(body, notes))
    _keep(lambda: _dropped(body, notes))
    _keep(lambda: _validation(body, numbers, notes))
    _keep(lambda: _confirm_mape(body, numbers))
    _keep(lambda: _ranges(body, numbers))
    _keep(lambda: _steps(body, numbers))
    _keep(lambda: _funnel(body, numbers))
    _keep(lambda: _partial(raw, numbers, notes))
    _keep(lambda: _direct(raw, notes, numbers))


def _iqr(raw: dict, numbers: list[SettingNumber], notes: list[str]) -> None:
    scope = _dict(raw.get("analysis_scope"))
    filters = _dict(scope.get("sample_filters")) if scope else None
    source = filters
    if source is None or ("exclude_outliers_iqr" not in source and "outlier_iqr_multiplier" not in source):
        analysis = _dict(raw.get("analysis"))
        source = _dict(analysis.get("conditions")) if analysis else None
    if source is None:
        return
    flag = _flag(source.get("exclude_outliers_iqr")) if "exclude_outliers_iqr" in source else None
    if flag is not None:
        notes.append("IQR 금액 이상치 제외: " + ("켬" if flag else "끔"))
    if "outlier_iqr_multiplier" in source:
        _add_real(numbers, "IQR 배수", source.get("outlier_iqr_multiplier"))


def _missing(body: dict, numbers: list[SettingNumber], notes: list[str]) -> None:
    label = _text(body.get("missing_treatment_label")) if "missing_treatment_label" in body else None
    if label:
        notes.append(f"범주 결측 처리: {label}")
    if "n_excluded_missing" in body:
        _add_count(numbers, "범주 결측으로 제외된 거래", body.get("n_excluded_missing"), "건")


def _excluded(source: dict, notes: list[str]) -> None:
    rows = source.get("excluded_variables")
    if not isinstance(rows, list):
        return
    seen = {note for note in notes if note.startswith("자동 제외 변수: ")}
    for row in rows[:40]:
        item = _dict(row)
        if item is None:
            continue
        label = _text(item.get("label"), 80)
        message = _text(item.get("message"))
        if not label or not message:
            continue
        line = f"자동 제외 변수: {label} — {message}"
        if line not in seen:
            notes.append(line)
            seen.add(line)


def _dropped(body: dict, notes: list[str]) -> None:
    rows = body.get("dropped_design_columns")
    if not isinstance(rows, list):
        return
    for row in rows[:40]:
        item = _dict(row)
        if item is None:
            continue
        detail = _text(item.get("detail"))
        if detail:
            notes.append(f"제외된 설계 열: {detail}")


def _validation(body: dict, numbers: list[SettingNumber], notes: list[str]) -> None:
    analysis = _dict(body.get("analysis"))
    metrics = analysis.get("metrics") if analysis else None
    if not isinstance(metrics, list):
        return
    for metric in metrics[:12]:
        try:
            _one_validation(metric, numbers, notes)
        except Exception:
            continue


def _one_validation(metric: Any, numbers: list[SettingNumber], notes: list[str]) -> None:
    item = _dict(metric)
    if item is None:
        return
    role = _known(_ROLE_KO, item.get("role"))
    report = _dict(item.get("validation"))
    if report is None:
        return
    status = _known(_STATUS_KO, report.get("status"))
    if role and status:
        notes.append(f"{role} 검증 전체 CV-MAPE: {status}")
    fold = f"{role} " if role else ""
    if "requested_folds" in report:
        _add_count(numbers, f"{fold}요청 폴드", report.get("requested_folds"), "개")
    if "completed_folds" in report:
        _add_count(numbers, f"{fold}완료 폴드", report.get("completed_folds"), "개")
    failures = report.get("failures")
    if not isinstance(failures, list):
        return
    for failure in failures[:40]:
        row = _dict(failure)
        reason = _text(row.get("reason")) if row else None
        if reason:
            notes.append(f"실패 폴드 사유: {reason}")


def _confirm_mape(body: dict, numbers: list[SettingNumber]) -> None:
    if "confirm_cv_mape" not in body:
        return
    _add_real(numbers, "확인 CV-MAPE", body.get("confirm_cv_mape"), "%", digits=2)


def _ranges(body: dict, numbers: list[SettingNumber]) -> None:
    options = _dict(body.get("predict_options"))
    if options is None:
        return
    area = _dict(options.get("exclusive_area"))
    if area is not None:
        if "min" in area:
            _add_real(numbers, "전용면적 적합 범위 최소", area.get("min"), "㎡")
        if "max" in area:
            _add_real(numbers, "전용면적 적합 범위 최대", area.get("max"), "㎡")
    rows = options.get("continuous")
    if not isinstance(rows, list):
        return
    for row in rows[:12]:
        item = _dict(row)
        if item is None:
            continue
        label = _text(item.get("label"), 40)
        if not label:
            continue
        unit = _RANGE_UNITS.get(item.get("name"), "") if isinstance(item.get("name"), str) else ""
        if "min" in item:
            _add_real(numbers, f"{label} 적합 범위 최소", item.get("min"), unit)
        if "max" in item:
            _add_real(numbers, f"{label} 적합 범위 최대", item.get("max"), unit)


def _steps(body: dict, numbers: list[SettingNumber]) -> None:
    analysis = _dict(body.get("analysis"))
    rows = analysis.get("sample_steps") if analysis else None
    if not isinstance(rows, list):
        return
    for row in rows[:12]:
        item = _dict(row)
        if item is None:
            continue
        label = _text(item.get("label"), 80)
        if not label or "n" not in item:
            continue
        _add_count(numbers, f"표본 단계: {label}", item.get("n"), "건")


def _funnel(body: dict, numbers: list[SettingNumber]) -> None:
    sample = _dict(body.get("sample"))
    rows = sample.get("funnel") if sample else None
    if not isinstance(rows, list):
        return
    for row in rows[:20]:
        item = _dict(row)
        if item is None:
            continue
        label = _text(item.get("label"), 80)
        if label and "n" in item:
            _add_count(numbers, f"표본 단계: {label}", item.get("n"), "건")
        reasons = item.get("reasons")
        if not isinstance(reasons, list):
            continue
        for reason in reasons[:40]:
            entry = _dict(reason)
            if entry is None:
                continue
            reason_label = _text(entry.get("label"), 80)
            if reason_label and "n" in entry:
                _add_count(numbers, f"제외 사유: {reason_label}", entry.get("n"), "건")


def _partial(raw: dict, numbers: list[SettingNumber], notes: list[str]) -> None:
    scope = _dict(raw.get("analysis_scope"))
    if "include_partial" in raw:
        flag = _flag(raw.get("include_partial"))
    elif scope is not None and "include_partial" in scope:
        flag = _flag(scope.get("include_partial"))
    else:
        flag = None
    if "partial_tx_count" in raw:
        count = raw.get("partial_tx_count")
    elif scope is not None and "partial_tx_count" in scope:
        count = scope.get("partial_tx_count")
    else:
        count = None
    if flag is not None:
        notes.append("지분거래: " + ("포함" if flag else "제외"))
    if count is not None:
        _add_count(numbers, "지분거래", count, "건")


def _direct(raw: dict, notes: list[str], numbers: list[SettingNumber]) -> None:
    scope = _dict(raw.get("analysis_scope"))
    if scope is None:
        return
    if "exclude_direct_trades" in scope:
        flag = _flag(scope.get("exclude_direct_trades"))
        if flag is not None:
            notes.append("직거래 제외: " + ("켬" if flag else "끔"))
        if flag is True and "direct_tx_excluded" in scope:
            _add_count(numbers, "직거래 제외", scope.get("direct_tx_excluded"), "건")
