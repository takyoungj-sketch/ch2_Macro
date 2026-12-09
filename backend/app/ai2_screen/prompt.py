"""AI2 prompt 조립과 이미지 message 변환."""

from __future__ import annotations

import base64
import json
import re
from typing import Any

from .screen_facts import project_screen_facts
from .transaction_view import INVALID_TEXT as TRANSACTION_VIEW_INVALID_TEXT


_MODEL_CONTEXT_KEYS = ("app", "panel", "purpose", "scope", "facts", "explain")
_MODEL_SCOPE_KEYS = (
    "region_label",
    "region_codes",
    "asset_type",
    "filters",
    "region_level",
    "region_code_count",
    "period",
    "as_of_month",
    "stats_reference_date",
)
_MODEL_FACT_KEYS = (
    "response_scale",
    "regression_transforms",
    "regression_reference_categories",
    "scatter_tab",
    "include_partial",
    "partial_tx_count",
    "primary",
    "analysis_scope",
    "partial_regressions",
    "correlations",
    "scatter_axis",
    "comparisons",
    "screen_residuals",
    "screen_predictions",
    "screen_upper_refits",
    "screen_local_explore",
    "screen_twin_explore",
    "screen_regression_stale",
    "regression_category_labels",
)
_MODEL_EXPLAIN_KEYS = (
    "spec_id",
    "spec_version",
    "title",
    "summary",
    "formula",
    "index_rule",
    "reference",
    "floor_groups",
    "controls",
    "interpretation",
    "limitations",
    "interpretation_hints",
    "presets",
)
_FORBIDDEN_CONTEXT_KEY = re.compile(
    r"(?i)(?:address|주소|지번|소재지|addr[1-5]|display_address|lot|parcel|road|"
    r"(^|_)id$|(^|_)hash$|transaction_id|transaction_hash|building_key|"
    r"buyer|seller|^recovered_|^points$|^latitude$|^longitude$|"
    r"^code$|(?:^|_)region_codes?$|^region_addrs$|signature)"
)
_PARCEL_VALUE = re.compile(
    r"(?<!\d)(?:산\s*\d+(?:-\d+)?|\d{1,5}(?:-\d{1,5})?\s*번지)(?!\d)"
)
_DROP = object()


def _sanitize_model_value(value: Any, key: str | None = None) -> Any:
    if key and _FORBIDDEN_CONTEXT_KEY.search(key):
        return _DROP
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for child_key, child_value in value.items():
            sanitized = _sanitize_model_value(child_value, str(child_key))
            if sanitized is not _DROP:
                result[str(child_key)] = sanitized
        return result
    if isinstance(value, list):
        return [
            sanitized
            for item in value
            if (sanitized := _sanitize_model_value(item)) is not _DROP
        ]
    if isinstance(value, str):
        return _PARCEL_VALUE.sub("[지번 제거]", value)
    return value


def sanitize_context_for_model(context: dict[str, Any]) -> dict[str, Any]:
    """모델에 보낼 화면 근거를 허용 키와 비식별 값으로 새로 만든다."""
    if not isinstance(context, dict):
        return {}
    result: dict[str, Any] = {}
    for key in _MODEL_CONTEXT_KEYS:
        if key not in context:
            continue
        value = context[key]
        if key == "scope" and isinstance(value, dict):
            value = {child_key: value[child_key] for child_key in _MODEL_SCOPE_KEYS if child_key in value}
        elif key == "facts" and isinstance(value, dict):
            value = project_screen_facts({child_key: value[child_key] for child_key in _MODEL_FACT_KEYS if child_key in value})
        elif key == "explain" and isinstance(value, dict):
            value = {child_key: value[child_key] for child_key in _MODEL_EXPLAIN_KEYS if child_key in value}
        sanitized = _sanitize_model_value(value, key)
        if sanitized is not _DROP:
            result[key] = sanitized
    return result


SYSTEM_PROMPT = """CH2 Macro의 관리자 전용 분석 보조입니다. 사용자는 감정평가사입니다.
이번 요청에는 세 가지 자료가 있습니다. (1) 현재 화면의 통계·회귀 결과(서버가 계산한 값), (2) 같은 조회 조건의 거래 목록(지번·주소를 뺀 행, 전체 N건 중 n건), (3) 사용자가 첨부한 화면 캡처(있을 때).
거래 목록의 각 행은 머리줄의 항목 순서를 따릅니다. price는 거래금액(만원), price_text는 같은 금액의 억·만원 표기입니다. area_sqm은 연면적(㎡), land_area는 대지면적(㎡)입니다. unit_price_gross와 unit_price_land는 각각 연면적과 대지면적 기준 단가(만원/㎡)이며, assessed_land_price는 개별공시지가(원/㎡), fit은 현재 회귀 적합 포함 여부입니다.
개별 부동산의 적정가격을 확정하거나 매수·매도를 권유하지 않습니다. 미래 가격을 단정하지 않습니다. 자료에 없는 수치를 지어내지 않습니다.
p값을 우연일 확률이나 귀무가설이 참일 확률로 말하지 않습니다. 결정계수(R²)와 조정 결정계수(조정 R²)는 다른 지표입니다.
연관과 원인, 단가와 총액, 통제한 관계와 실제 분포는 다릅니다. 금리·정책·뉴스 같은 외부 자료는 조회하지 않았습니다.
지번·주소·원본 식별자를 추측하거나 복원하지 않습니다."""


def _csv_rows(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(거래 행 없음)"
    headers = [
        "row_no",
        "period",
        "asset_type",
        "price(만원)",
        "price_text",
        "area_sqm(㎡, 연면적)",
        "land_area(㎡, 대지면적)",
        "unit_price_gross(만원/㎡, 연면적 기준)",
        "unit_price_land(만원/㎡, 대지면적 기준)",
        "zone_type",
        "assessed_land_price(원/㎡)",
        "fit",
        "transaction_type",
        "partial_ownership",
        "features",
    ]
    lines = ["|".join(headers)]
    for row in rows:
        features = json.dumps(row.get("features") or {}, ensure_ascii=False, separators=(",", ":"))
        values = [
            row.get("row_no"),
            row.get("period"),
            row.get("asset_type"),
            row.get("price"),
            row.get("price_text"),
            row.get("area_sqm"),
            row.get("land_area"),
            row.get("unit_price"),
            row.get("unit_price_land"),
            row.get("zone_type"),
            row.get("assessed_land_price"),
            row.get("fit"),
            row.get("transaction_type"),
            row.get("partial_ownership"),
            features,
        ]
        lines.append("|".join("" if value is None else str(value).replace("|", " ") for value in values))
    return "\n".join(lines)


def build_text_parts(
    *,
    context: dict[str, Any],
    rows: list[dict[str, Any]],
    total_rows: int,
    transaction_view: str | None = None,
) -> tuple[str, str]:
    facts = dict(context.get("facts") or {})
    scope = context.get("scope") or {}
    primary = facts.get("primary") or {}
    base = f"기본 회귀 결과({scope.get('region_label') or '지역 정보 미제공'}, 적합 {primary.get('n', '미제공')}건)"
    included = [base]
    if facts.get("screen_residuals"):
        included.append("잔차 진단(기본 회귀와 같은 지역·적합 표본)")
    predictions = facts.get("screen_predictions") or {}
    included.append(f"조건별 추정(기본: {'있음' if 'basic' in predictions else '없음'}, "
                    f"상위지역: {'있음' if 'upper' in predictions else '없음'})")
    upper = facts.get("screen_upper_refits") or []
    if upper:
        included.append(f"상위지역 재적합({len(upper)}개 단위)")
    if rows:
        included.append(f"같은 조회 조건의 거래 행({len(rows)}/{total_rows}건)")
    if facts.get("correlations") or facts.get("partial_regressions"):
        included.append("산점도 요약")
    scope_line = "근거에 포함된 화면 자료: " + ", ".join(included)
    # AI2-009 fix1: 거래목록 화면 상태 블록이 실제로 붙으면 유사물건 상태는 블록이 말한다.
    has_view_block = bool(transaction_view) and transaction_view != TRANSACTION_VIEW_INVALID_TEXT
    scope_line += ". 포함되지 않음: 거래목록 집계·배분." if has_view_block else ". 포함되지 않음: 거래목록 집계·배분·유사물건."
    local = facts.get("screen_local_explore") or {}
    twins = facts.get("screen_twin_explore") or {}
    if local:
        sample = local["sample"]
        scope_line += (f" 모형 탐색: 포함(예측형 {len(local.get('predictive') or [])}·"
                       f"설명형 {len(local.get('explanatory') or [])} 후보, "
                       f"탐색 표본 {sample.get('region', '지역 미제공')} {sample.get('selection_n', '미제공')}건).")
    else:
        scope_line += " 모형 탐색: 실행 안 됨."
    twin_parts = []
    if twins.get("candidates"):
        twin_parts.append(f"프로필 후보 {len(twins['candidates'])}곳")
    for slot, title in (("twin1", "Twin1"), ("twin2", "Twin2")):
        if pool := twins.get(slot):
            twin_parts.append(f"{title} 포함(적합 {pool.get('n', '미제공')}건, 지역 {pool.get('region_count', '미제공')}곳)")
        elif twins.get(f"{slot}_ran"):
            twin_parts.append(f"{title} 실행 완료, 모형 미제공")
        else:
            twin_parts.append(f"{title} 실행 안 됨")
    scope_line += " 쌍둥이: " + " · ".join(twin_parts) + "."
    explore_predictions = [label for key, label in (("candidate", "선택 후보"), ("twin1", "Twin1"), ("twin2", "Twin2"))
                           if key in predictions]
    if explore_predictions:
        scope_line += " 탐색·쌍둥이 조건별 추정: " + "·".join(explore_predictions) + "."
    twin_line = ("\n쌍둥이 실행 상태: 현재 체크 지역과 마지막 Twin1 실행 요청의 체크 지역이 다름."
                 if twins.get("selection_changed") is True else "")
    stale_line = ("\n화면 회귀 상태: 왼쪽 조회 조건이 바뀌었으며 기본 회귀 자료는 마지막 통계분석 조건 기준."
                  if facts.pop("screen_regression_stale", False) is True else "")
    separate = {
        "regression_reference_categories": "회귀 범주형 기준 범주",
        "regression_category_labels": "회귀 범주형 라벨",
        "screen_residuals": "잔차 진단(기본 회귀 표본)",
        "screen_predictions": "조건별 추정(금액 단위 만원, 구간 수준 %)",
        "screen_upper_refits": "상위지역 재적합",
        "screen_local_explore": "모형 탐색(Local)",
        "screen_twin_explore": "쌍둥이 확장",
    }
    extra_lines = ""
    for key, label in separate.items():
        if value := facts.pop(key, None):
            kwargs = {} if key == "regression_reference_categories" else {"separators": (",", ":")}
            extra_lines += "\n" + label + ": " + json.dumps(value, ensure_ascii=False, **kwargs)
    screen = json.dumps({**context, "facts": facts} if "facts" in context else context,
                        ensure_ascii=False, separators=(",", ":"))
    evidence = (
        "현재 화면의 통계·회귀 결과:\n"
        + screen
        + "\n\n" + scope_line
        + stale_line
        + twin_line
        + "\nAI2 실행 조건: 계산·코드 실행 도구 없음(회귀 재실행 불가). 근거의 회귀 수치는 서버가 계산한 값."
        + extra_lines
        + "\n\n같은 조회 조건의 거래 목록 "
        + f"(전체 {total_rows}건 중 {len(rows)}건):\n"
        + _csv_rows(rows)
    )
    if transaction_view:
        # AI2-009: 거래 행 CSV 뒤 별도 블록. 없으면 기준과 같은 바이트.
        evidence += "\n\n" + transaction_view
    return evidence, "사용자 질문:\n"


def build_messages(
    *,
    context: dict[str, Any],
    rows: list[dict[str, Any]],
    total_rows: int,
    question: str,
    images: list[tuple[str, bytes]],
    transaction_view: str | None = None,
) -> list[dict[str, Any]]:
    safe_context = sanitize_context_for_model(context)
    evidence, question_label = build_text_parts(
        context=safe_context, rows=rows, total_rows=total_rows, transaction_view=transaction_view
    )
    content: list[dict[str, Any]] = [{"type": "text", "text": evidence}]
    for mime, data in images:
        encoded = base64.b64encode(data).decode("ascii")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{encoded}", "detail": "high"},
            }
        )
    content.append({"type": "text", "text": question_label + question})
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}]

