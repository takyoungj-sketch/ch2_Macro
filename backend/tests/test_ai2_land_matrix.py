"""AI2-012 토지 기본통계 매트릭스 어댑터. DB 없이 서버 응답을 합성해 확인한다."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

import app.ai2_screen.router as ai2_router
from app.ai2_screen import land_matrix, land_query, land_text
from app.ai2_screen.final_check import identifier_rules
from app.ai2_screen.provider import ProviderResult
from app.ai2_screen.schemas import AnswerEvidence
from app.ai2_screen.usage import UsageRecord
from app.ai2_screen.verify import verify_answer
from app.config import settings
from app.built.db import get_built_db
from app.db import get_db
from app.jimok_group import JIMOK_GROUP_ORDER
from app.routers import free_v2, paid, upper_stats
from app.schemas import FreeStatsV2Response, PaidAnalysisRequest, PaidAnalysisResponse, UpperStatsV2Response
from app.zone_group import zone_groups_payload

ROOT = Path(__file__).resolve().parents[2]
MARKER = 98765.4
TOKEN = "test-ai2-land-token"
HEADERS = {"X-Qa-Audit-Token": TOKEN}
REAL_RECORD = ai2_router.log.record
PRIVATE = ("가상시 가상동 987-654", "가상로 987", "산 12-3")


def _region(code, *names, active=True):
    sido, sigungu, eupmyeondong, beopjungri = names
    return SimpleNamespace(code=code, sido_name=sido, sigungu_name=sigungu, eupmyeondong_name=eupmyeondong,
                           beopjungri_name=beopjungri, active=active)


# region_codes의 실제 모양: 리 없는 법정동은 읍면동 이름이 되풀이되고, 세종은 시군구 자리에 읍면동이 온다.
REGIONS = [
    *(_region(f"11680{n}00", "서울특별시", "강남구", name, name) for n, name in ((101, "역삼동"), (103, "개포동"))),
    _region("3611011000", "세종특별자치시", "어진동", "", ""),
    _region("3611025021", "세종특별자치시", "조치원읍", "원리", "원리"),
    _region("3611025022", "세종특별자치시", "조치원읍", "상리", "상리"),
    _region("4311010100", "충청북도", "청주시 상당구", "영동", "영동"),
    _region("4311010200", "충청북도", "청주시 상당구", "북문로1가", "북문로1가"),
    _region("4311010300", "충청북도", "청주시 상당구", "옛동", "옛동", active=False),
    _region("4311210100", "충청북도", "청주시 서원구", "사직동", "사직동"),
    _region("4311310100", "충청북도", "청주시 흥덕구", "운천동", "운천동"),
    _region("4311325021", "충청북도", "청주시 흥덕구", "오송읍", "만수리"),
    _region("4380025021", "충청북도", "단양군", "단양읍", "별곡리"),
    _region("4380025022", "충청북도", "단양군", "단양읍", "상진리"),
    _region("4380025321", "충청북도", "단양군", "매포읍", "평동리"),
    *(_region(f"43800330{n}", "충청북도", "단양군", "영춘면", f"가상{chr(0xAC00 + n)}리") for n in range(21, 34)),
]


def _stats(count, mean=50.0, **extra):
    values = dict(count=count, mean=mean, std=12.3, ci_lower=40.0, ci_upper=60.0, min=1.0, p25=30.0,
                  median=None if mean is None else mean - 1, p75=70.0, max=99.0, is_reliable=count >= 15)
    if count == 1:
        values.update(std=None, ci_lower=None, ci_upper=None)
    return {**values, **extra}


def _years():
    return [{"year": 2019, "count": 7, "total_price_10k_sum": 123_456.0, "area_sqm_sum": 45_678.0, "unit_price_per_sqm": 2.7},
            {"year": 2025, "count": 41, "total_price_10k_sum": 0.0, "area_sqm_sum": 0.0, "unit_price_per_sqm": None}]


def _cells(grouped):
    if not grouped:
        return [
            {"zone_type": "2주", "land_category": "대", "stats": _stats(1200, 250.04)},
            {"zone_type": "2주", "land_category": "전", "stats": _stats(14, 80.0)},
            {"zone_type": "계관", "land_category": "대", "stats": _stats(1, 33.3)},
            {"zone_type": "계관", "land_category": "전", "stats": _stats(0, None)},
        ]
    return [
        {"zone_type": "개발관리", "land_category": "전", "stats": _stats(1042, 20.0), "zone_composition": {"계관": 1030, "자녹": 12}},
        {"zone_type": "주거", "land_category": "대", "stats": _stats(30, 90.0), "zone_composition": {"2주": 30}},
    ]


def _basic(row_axis="zone", matrix_mode="category", cells=None):
    grouped = row_axis == "zone_group"
    cells = _cells(grouped) if cells is None else cells
    by_zone, by_category, composition = {}, {}, {}
    for cell in cells:
        for totals, label in ((by_zone, cell["zone_type"]), (by_category, cell["land_category"])):
            totals[label] = _stats(totals.get(label, {"count": 0})["count"] + cell["stats"]["count"], 77.7)
        if grouped:
            composition.setdefault(cell["zone_type"], {}).update(cell["zone_composition"])
    data = dict(
        region_level="city", region_code="43110", region_name="청주시", as_of_month="2026-11-01",
        stats_reference_date="2026-12-01", period_start="2021-12-01", period_end="2026-11-30", window_years=5,
        total=_stats(sum(cell["stats"]["count"] for cell in cells), 60.6), by_year=[],
        by_year_calendar_reference=_years(), by_zone=by_zone, by_land_category=by_category, matrix=cells,
        matrix_mode=matrix_mode,
    )
    if grouped:
        data.update(row_axis="zone_group", zone_groups=zone_groups_payload(), zone_group_composition=composition)
    return UpperStatsV2Response.model_validate(data)


def _filtered(request, cells=None):
    grouped = request.row_axis == "zone_group"
    cells = _cells(grouped) if cells is None else cells
    extra = {}
    if grouped:
        extra = dict(row_axis="zone_group", zone_groups=zone_groups_payload(),
                     zone_group_composition={cell["zone_type"]: cell["zone_composition"] for cell in cells})
    return PaidAnalysisResponse.model_validate(dict(
        request=request.model_dump(), total=_stats(1200, 61.0), by_year=_years(), matrix=cells, **extra))


def _browser(response, *, changed=False, label="청주시", **overrides):
    """aiContext.ts buildLandMatrixContext와 같은 모양."""
    data = response.model_dump(mode="json")
    cells = sorted((c for c in data["matrix"] if c["stats"]["count"] >= 1), key=lambda c: -c["stats"]["count"])[:120]

    def stats(values):
        return {key: overrides.get(key, values[key]) for key in ("count", "mean", "median", "p25", "max")}

    return {
        "app": "land", "panel": "LandMatrix", "purpose": "statistics",
        "scope": {"region_label": label, "region_codes": ["4311010100"], "filters": {"matrix_mode": "category"}},
        "facts": {
            "result_kind": "basic", "total": stats(data["total"]), "filters_changed": changed,
            "cells": [{"zone_type": c["zone_type"], "land_category": c["land_category"], **stats(c["stats"])} for c in cells],
            "by_year": [{"year": 2025, "count": overrides.get("count", 3), "unit_price_per_sqm": overrides.get("mean", 1)}],
            "by_zone": [{"label": "2주", **stats(data["total"])}],
        },
    }


def _basic_scope(**changes):
    return {"kind": "basic", "route": "upper", "level": "city", "region_codes": ["43110"], "window_years": 5,
            "as_of_month": "2026-11-01", "matrix_mode": "category", "row_axis": "zone", **changes}


def _filter_scope(**changes):
    request = PaidAnalysisRequest(region_codes=["4311010100", "4311010200"]).model_dump(mode="json")
    request.pop("region_selections")
    return {"kind": "filtered", "request": {**request, **changes}}


class Harness:
    def __init__(self, client, app):
        self.client, self.app = client, app
        self.sent, self.logged = [], []
        self.answer = "답"

    def ask(self, context, scope, question="단가가 높은 곳은?", headers=HEADERS):
        return self.client.post("/api/lab/ai2/ask", headers=headers, data={
            "question": question, "context_json": json.dumps(context, ensure_ascii=False),
            "query_scope_json": json.dumps(scope, ensure_ascii=False)})

    @property
    def evidence(self):
        return self.sent[-1][1]["content"][0]["text"]

    def section(self, title):
        block = next(part for part in self.evidence.split("\n\n") if part.startswith(title))
        return block.split("\n")[2:]


@pytest.fixture
def ai2(monkeypatch):
    monkeypatch.setenv("FEATURE_AI2_SCREEN", "admin")
    monkeypatch.setattr(settings, "openai_api_key", "test-key")
    monkeypatch.setattr(settings, "qa_audit_token", TOKEN)
    app = FastAPI()
    app.include_router(ai2_router.router, prefix="/api")
    engine = create_engine("sqlite://")
    app.dependency_overrides[get_db] = lambda: Session(engine)
    app.dependency_overrides[get_built_db] = lambda: Session(engine)
    harness = Harness(TestClient(app), app)

    def call(**kwargs):
        harness.sent.append(kwargs["messages"])
        return ProviderResult(usage=UsageRecord(prompt_tokens=10, completion_tokens=5), elapsed_ms=1, text=harness.answer)

    monkeypatch.setattr(land_query, "_region_rows", lambda db, sidos: [row for row in REGIONS if row.code[:2] in sidos])
    monkeypatch.setattr(ai2_router, "call", call)
    monkeypatch.setattr(ai2_router.log, "monthly_spend", lambda: 0.0)
    monkeypatch.setattr(ai2_router.log, "record", lambda **kwargs: harness.logged.append(kwargs))
    return harness


@pytest.fixture
def basic(monkeypatch):
    def use(response):
        calls = []
        monkeypatch.setattr(upper_stats, "get_upper_stats", lambda **kwargs: calls.append(kwargs) or response)
        return calls
    return use


@pytest.fixture
def filtered(monkeypatch):
    def use(cells=None):
        monkeypatch.setattr(paid, "expand_region_units", lambda units, db: sorted(unit.code for unit in units))
        monkeypatch.setattr(paid, "_paid_v2_snapshot", lambda db: (date(2026, 11, 1), None))
        monkeypatch.setattr(land_query, "_read_cache", lambda db, key: None)
        monkeypatch.setattr(paid, "_analyze_core", lambda request, **_: _filtered(request, cells))
    return use


def test_system_prompt_is_the_agreed_text():
    # 작업지시서 v3 §4-1 문안의 해시.
    assert hashlib.sha256(land_matrix.SYSTEM_PROMPT.encode()).hexdigest()[:12] == "7c4f9c55003b"


@pytest.mark.parametrize("row_axis", ["zone", "zone_group"])
@pytest.mark.parametrize("matrix_mode", ["category", "group"])
def test_basic_text_has_every_server_cell(ai2, basic, row_axis, matrix_mode):
    response = _basic(row_axis, matrix_mode)
    calls = basic(response)
    result = ai2.ask(_browser(response), _basic_scope(row_axis=row_axis, matrix_mode=matrix_mode))
    assert result.status_code == 200, result.text
    assert calls[0] | {"db": None} == {
        "level": "city", "code": "43110", "window_years": 5, "as_of_month": date(2026, 11, 1),
        "matrix_mode": matrix_mode, "row_axis": None if row_axis == "zone" else "zone_group", "db": None}
    filled = [cell for cell in response.matrix if cell.stats.count]
    lines = ai2.section("매트릭스 셀")
    assert len(lines) == len(filled)
    assert {tuple(line.split("|")[:2]) for line in lines} == {(c.zone_type, c.land_category) for c in filled}
    mode = f"{'용도군' if row_axis == 'zone_group' else '용도지역'}×{'지목군' if matrix_mode == 'group' else '지목'}"
    assert f'"모드":"{mode}"' in ai2.evidence
    assert ("용도군 구성:" in ai2.evidence) is (row_axis == "zone_group")
    assert ("지목군 구성:" in ai2.evidence) is (matrix_mode == "group")
    assert ("구성(용도지역별 건수)" in ai2.evidence) is (row_axis == "zone_group")
    assert "달력연도 전체, 셀 표본과 기간이 다름" in ai2.evidence
    assert "화면 대조: 일치" in ai2.evidence
    blocks = {block["name"]: block for block in result.json()["evidence"]["blocks"]}
    assert blocks["matrix_cells"] == {
        "name": "matrix_cells", "count": len(filled), "row_axis": row_axis, "matrix_mode": matrix_mode}
    assert blocks["comparison"]["status"] == "match"
    assert result.json()["verification"]["items"] == []


def test_missing_zero_and_unreliable_stay_distinct(ai2, basic):
    response = _basic()
    basic(response)
    assert ai2.ask(_browser(response), _basic_scope()).status_code == 200
    assert ai2.section("매트릭스 셀") == [
        "2주|대|1,200|250.0|12.3|40.0|60.0|1.0|30.0|249.0|70.0|99.0|충족",
        "2주|전|14|80.0|12.3|40.0|60.0|1.0|30.0|79.0|70.0|99.0|미달",
        "계관|대|1|33.3||||1.0|30.0|32.3|70.0|99.0|미달",
    ]
    assert ai2.section("연도표") == ["2019|7|12.3|4.6|2.7", "2025|41|0.0|0.0|"]
    assert "범위 안 조합 중 줄이 없는 셀은 거래 0건" in ai2.evidence


def test_composition_matches_screen_notation(ai2, basic):
    response = _basic("zone_group")
    basic(response)
    assert ai2.ask(_browser(response), _basic_scope(row_axis="zone_group")).status_code == 200
    lines = ai2.section("매트릭스 셀")
    # 군 정의 순서: 주거가 먼저, 개발관리 안에서는 자녹이 계관보다 먼저.
    assert [line.split("|")[0] for line in lines] == ["주거", "개발관리"]
    assert lines[1].endswith("|충족|자녹 12 · 계관 1,030")
    assert ai2.section("용도군별 합계")[1].endswith("|자녹 12 · 계관 1,030")
    assert "농림·보전=보녹·보관·자보·농림·개제 / 기타=그 밖" in ai2.evidence


def test_browser_numbers_never_reach_the_model(ai2, basic):
    response = _basic()
    basic(response)
    result = ai2.ask(_browser(response, count=MARKER, mean=MARKER, median=MARKER, p25=MARKER, max=MARKER), _basic_scope())
    assert result.status_code == 200
    sent = json.dumps(ai2.sent, ensure_ascii=False)
    assert "98765" not in sent and "98,765" not in sent
    line = next(line for line in ai2.evidence.split("\n") if line.startswith("화면 대조:"))
    assert line.startswith("화면 대조: 불일치: 전체 건수(서버 1,215)")
    verification = result.json()["verification"]
    assert verification["status"] == "warning"
    assert verification["items"][0]["message"] == "전체 건수: 화면 98,765.4 / 서버 1,215"
    assert all(item["status"] == "warning" for item in verification["items"])


def test_comparison_uses_screen_digits_and_reports_unknown_or_missing(ai2, basic):
    response = _basic()
    basic(response)
    context = _browser(response)
    context["facts"]["cells"][0]["mean"] = 250.01  # 화면 표시는 같은 250.0
    assert ai2.ask(context, _basic_scope()).json()["verification"]["items"] == []
    context["facts"]["cells"][0]["zone_type"] = "없는 분류 777"
    result = ai2.ask(context, _basic_scope())
    assert "서버 결과에 없는 화면 셀 1개" in ai2.evidence and "777" not in ai2.evidence
    assert result.json()["verification"]["status"] == "warning"
    del context["facts"]["total"]
    result = ai2.ask(context, _basic_scope())
    assert "화면 대조: 화면이 보낸 통계가 없어 대조하지 못함" in ai2.evidence
    assert result.json()["evidence"]["blocks"][-2]["status"] == "unavailable"


@pytest.mark.parametrize("field, shown, status", [
    ("mean", 250.1, "match"), ("mean", 249.9, "match"), ("mean", 250.2, "mismatch"), ("mean", 249.8, "mismatch"),
    ("median", 249.1, "match"), ("median", 249.2, "mismatch"), ("mean", None, "mismatch"),
    ("count", 1201, "mismatch"), ("count", 1199, "mismatch"),
])
def test_comparison_allows_one_display_step_for_prices_only(ai2, basic, field, shown, status):
    response = _basic()
    basic(response)
    context = _browser(response)
    cell = context["facts"]["cells"][0]
    assert (cell["count"], cell["mean"], round(cell["median"], 1)) == (1200, 250.04, 249.0)
    cell[field] = shown
    result = ai2.ask(context, _basic_scope()).json()
    assert {block["name"]: block for block in result["evidence"]["blocks"]}["comparison"]["status"] == status
    assert ("화면 대조: 일치" in ai2.evidence) is (status == "match")
    assert len(result["verification"]["items"]) == (status == "mismatch")


def test_one_sided_price_is_a_difference():
    found = []
    land_matrix._check_price(found, "평균", 0.1, None)
    land_matrix._check_price(found, "평균", None, 0.0)
    assert [(item.screen, item.server) for item in found] == [("0.1", "없음"), ("없음", "0.0")]


def _state(evidence):
    return json.loads(evidence.split("\n")[0].split(": ", 1)[1])


@pytest.mark.parametrize("row_axis", ["zone", "zone_group"])
def test_basic_state_names_the_fixed_conditions(ai2, basic, row_axis):
    response = _basic(row_axis)
    basic(response)
    assert ai2.ask(_browser(response), _basic_scope(row_axis=row_axis)).status_code == 200
    assert _state(ai2.evidence)["필터 조건"] == ["지분거래 포함", "이상치 제외 안 함", "해제 거래 제외"]


@pytest.mark.parametrize("options, partial, outlier", [
    ({}, "지분거래 포함", "이상치 제외 안 함"),
    ({"exclude_partial": True}, "지분거래 제외", "이상치 제외 안 함"),
    ({"exclude_outlier": True}, "지분거래 포함", "이상치 제외(IQR 3배)"),
])
def test_filter_state_names_conditions_that_are_off(ai2, filtered, options, partial, outlier):
    filtered()
    scope = _filter_scope(**options)
    response = _filtered(PaidAnalysisRequest.model_validate(scope["request"]))
    assert ai2.ask(_browser(response), scope).status_code == 200
    assert _state(ai2.evidence)["필터 조건"] == [
        "용도지역 전체", "지목 전체", "도로조건 전체", "면적구분 전체", "거래유형 전체", "계약면적 전체",
        partial, outlier, "해제 거래 제외"]


def test_answer_numbers_match_cells_beyond_the_screen_limit_and_years(ai2, basic):
    cells = [{"zone_type": "2주", "land_category": f"분류{chr(0xAC00 + i)}", "stats": _stats(1000 - i, 1000.5 + i)}
             for i in range(130)]
    response = _basic(cells=cells)
    basic(response)
    ai2.answer = "2주에서 건수가 적은 분류의 평균은 1,124.5만원/㎡이고 2019년 총거래액은 12.3억입니다. 근거 밖 값은 4,321.9만원/㎡입니다."
    result = ai2.ask(_browser(response), _basic_scope())
    assert result.status_code == 200, result.text
    verification = result.json()["verification"]
    assert "1,124.5만원/㎡" not in verification["unsupported_numbers"]
    assert not any("2019" in value or "12.3" in value for value in verification["unsupported_numbers"])
    assert any("4,321.9" in value for value in verification["unsupported_numbers"])
    assert len(ai2.section("매트릭스 셀")) == 130


_DATED = "2021년 12월 1일~2026년 11월 30일 계약분"


@pytest.mark.parametrize("answer, unsupported", [
    (f"전체 합계 1,215건: {_DATED}을 대상으로 한 롤링 5년 매트릭스의 합계입니다.", []),
    (f"{_DATED}의 2주 대 평균은 250.0만원/㎡, 중위는 249.0만원/㎡입니다.", []),
    ("2026-11-30까지의 계약에서 계관 대는 1건, 33.3만원/㎡입니다.", []),
    (f"{_DATED}의 2주 대 평균은 777.7만원/㎡이고 4,444건, 롤링 9년입니다.", ["777.7만원/㎡", "4,444", "9년"]),
    (f"{_DATED}은 1,215건이고 평균은 250.0만원/㎡, 최대는 888.8만원/㎡입니다.", ["888.8만원/㎡"]),
])
def test_numbers_next_to_a_date_are_checked_against_the_matrix(ai2, basic, answer, unsupported):
    response = _basic()
    basic(response)
    ai2.answer = answer
    verification = ai2.ask(_browser(response), _basic_scope()).json()["verification"]
    assert verification["unsupported_numbers"] == unsupported
    kinds = {span["kind"] for span in verification["number_spans"]}
    assert kinds <= {"evidence_match", "unsupported"}
    assert verification["status"] == ("warning" if unsupported else "pass")


def test_dated_numbers_still_need_a_row_when_the_screen_has_transactions():
    """거래 행이 있는 화면은 조회 결과가 0행이어도 날짜 옆 단가를 화면 숫자로 맞추지 않는다."""
    answer = "2026-11-30 거래의 단가는 250.0만원/㎡입니다."
    for evidence, unsupported in (
        (AnswerEvidence(numbers=[250.0], years=[]), ["250.0만원/㎡"]),
        (AnswerEvidence(numbers=[250.0], years=[], has_transactions=False), []),
    ):
        assert verify_answer(answer, evidence, rows={})[0].unsupported_numbers == unsupported


def test_filtered_text_follows_the_executed_request(ai2, filtered):
    filtered()
    scope = _filter_scope(
        years=[2025, 2023], year_from=2001, zone_types=["2주"], land_categories=["대", "전"], road_conditions=["8미만"],
        area_categories=["정상"], area_sqm_min=100, area_sqm_max=2000.5, deal_types=["중개거래"],
        exclude_partial=True, exclude_outlier=True, outlier_iqr_multiplier=1.5)
    request = PaidAnalysisRequest.model_validate(scope["request"])
    result = ai2.ask(_browser(_filtered(request), changed=True, label="흥덕구"), scope)
    assert result.status_code == 200, result.text
    state = json.loads(ai2.evidence.split("\n")[0].split(": ", 1)[1])
    assert state == {
        "결과 종류": "필터 결과", "지역": "충청북도 청주시 상당구", "지역 수": 2, "기간": {"계약연도": "2023·2025"}, "모드": "용도지역×지목",
        # 면적을 직접 적으면 서버는 면적구분을 쓰지 않는다.
        "필터 조건": ["용도지역 2주", "지목 대·전", "도로조건 8미만", "면적구분 전체", "거래유형 중개거래", "계약면적 100㎡ 이상 2,000.5㎡ 이하",
                   "지분거래 제외", "이상치 제외(IQR 1.5배)", "해제 거래 제외"],
        "필터 입력 변경 후 미실행": True,
    }
    assert "이상치 제외: 전체·연도·셀마다 따로 제외해 건수 합이 서로 다를 수 있음." in ai2.evidence
    assert "필터 결과 표본, 화면 위쪽 연도표와 다름" in ai2.evidence
    assert ai2.section("용도지역별 합계") == ["2주|1,214||||||||||", "계관|1||||||||||"]
    assert ai2.section("지목별 합계") == ["대|1,201||||||||||", "전|14||||||||||"]


def test_filter_reads_the_cache_with_the_analyze_key(ai2, filtered, monkeypatch):
    filtered()
    scope = _filter_scope(years=[2025])
    request = paid._effective_paid_request(PaidAnalysisRequest.model_validate(scope["request"]))
    units = paid._normalize_region_units(request)
    expected = paid._make_cache_key(
        PaidAnalysisRequest(**request.model_dump() | {"region_selections": units, "region_codes": sorted(request.region_codes)}),
        as_of=date(2026, 11, 1), published_at=None, gate="ai2_screen")
    keys = []
    monkeypatch.setattr(ai2_router, "gate_profile", lambda request: "ai2_screen")
    monkeypatch.setattr(land_query, "_read_cache", lambda db, key: keys.append(key) or _filtered(request))
    monkeypatch.setattr(paid, "_analyze_core", lambda *a, **k: pytest.fail("캐시가 있으면 다시 계산하지 않는다"))
    assert ai2.ask(_browser(_filtered(request)), scope).status_code == 200
    assert keys == [expected]


def test_cache_read_is_select_only_and_ignores_broken_rows():
    class Recorder:
        def __init__(self, value):
            self.value, self.statements = value, []

        def execute(self, statement, params):
            self.statements.append(str(statement))
            return self

        def fetchone(self):
            return (self.value,) if self.value is not None else None

    good = _filtered(PaidAnalysisRequest(region_codes=["4311010100"])).model_dump(mode="json")
    for value, found in ((good, True), (json.dumps(good), True), ("{broken", False), ({"total": 1}, False), (None, False)):
        db = Recorder(value)
        assert (land_query._read_cache(db, "key") is not None) is found
        assert [statement.split()[0] for statement in db.statements] == ["SELECT"]


def test_identifiers_do_not_reach_model_log_or_response(ai2, filtered):
    filtered()
    secrets = ("산 12-3", "123-4번지", "lot_number", "transaction_id", "777-7")
    scope = _filter_scope(zone_types=["산 12-3", "123-4번지", "transaction_id 55"])
    request = PaidAnalysisRequest.model_validate(scope["request"])
    context = _browser(_filtered(request), label="가상동 산 12-3 123-4번지")
    context["scope"]["lot_number"] = "777-7"
    context["facts"].update(lot_number="777-7", transaction_id="777-7", address="가상동 123-4번지")
    result = ai2.ask(context, scope)
    assert result.status_code == 200, result.text
    from app.ai2_screen.log import redact

    logged = redact(json.dumps([{**row, "context": row["context"]["scope"]["region_label"]} for row in ai2.logged],
                               ensure_ascii=False, default=str))
    for text in (json.dumps(ai2.sent, ensure_ascii=False), result.text, logged):
        assert not [secret for secret in secrets if secret in text]


FILTERS = {
    "zone_types": ("용도지역", ["1주", "계관", "기타"]), "land_categories": ("지목", ["대", "사적지"]),
    "road_conditions": ("도로조건", ["25미만", "-"]), "area_categories": ("면적구분", ["광소", "정상"]),
    "deal_types": ("거래유형", ["중개거래", "직거래"]),
}


def _written(ai2, monkeypatch, tmp_path):
    """받은 근거를 그대로 되돌려주는 공급자와 실제 JSONL 파일."""
    def call(**kwargs):
        ai2.sent.append(kwargs["messages"])
        return ProviderResult(usage=UsageRecord(prompt_tokens=10, completion_tokens=5), elapsed_ms=1, text=ai2.evidence)

    monkeypatch.setattr(ai2_router, "call", call)
    monkeypatch.setattr(ai2_router.log, "usage_dir", lambda: tmp_path)
    monkeypatch.setattr(ai2_router.log, "record", REAL_RECORD)
    return lambda: "".join(path.read_text(encoding="utf-8") for path in tmp_path.glob("*.jsonl"))


@pytest.mark.parametrize("text", PRIVATE)
@pytest.mark.parametrize("kind", ["basic", "filtered"])
def test_browser_region_label_is_never_used(ai2, basic, filtered, monkeypatch, tmp_path, kind, text):
    jsonl = _written(ai2, monkeypatch, tmp_path)
    basic(_basic())
    filtered()
    context = _browser(_basic(), label=text)
    context["scope"].update(region_codes=[text], filters={"matrix_mode": text})
    result = ai2.ask(context, _basic_scope() if kind == "basic" else _filter_scope(),
                     headers={**HEADERS, "X-Request-Id": "987-654"})
    assert result.status_code == 200, result.text
    for where in (json.dumps(ai2.sent, ensure_ascii=False), result.text, jsonl()):
        assert text not in where and "987-654" not in where
    name = {"basic": "충청북도 청주시", "filtered": "충청북도 청주시 상당구"}[kind]
    assert _state(ai2.evidence)["지역"] == name
    assert json.loads(jsonl())["scope"] == {
        "app": "land", "panel": "LandMatrix", "purpose": "statistics", "region": name}


@pytest.mark.parametrize("field", FILTERS)
def test_unlisted_filter_values_are_counted_not_named(ai2, filtered, monkeypatch, tmp_path, field):
    jsonl = _written(ai2, monkeypatch, tmp_path)
    filtered()
    label, normal = FILTERS[field]
    scope = _filter_scope(**{field: [*normal, *PRIVATE]})
    result = ai2.ask(_browser(_basic()), scope)
    assert result.status_code == 200, result.text
    for where in (json.dumps(ai2.sent, ensure_ascii=False), result.text, jsonl()):
        assert not [text for text in PRIVATE if text in where]
    assert f"{label} {'·'.join(normal)}·목록 밖 값 3개" in _state(ai2.evidence)["필터 조건"]
    assert ai2.ask(_browser(_basic()), _filter_scope(**{field: list(PRIVATE)})).status_code == 200
    assert f"{label} 목록 밖 값 3개" in _state(ai2.evidence)["필터 조건"]


def test_unlisted_filter_values_still_reach_the_query(ai2, filtered, monkeypatch):
    filtered()
    seen = []
    monkeypatch.setattr(paid, "_analyze_core", lambda request, **_: seen.append(request) or _filtered(request))
    assert ai2.ask(_browser(_basic()), _filter_scope(zone_types=["1주", PRIVATE[1]])).status_code == 200
    assert seen[0].zone_types == ["1주", PRIVATE[1]]


def test_classes_in_the_server_result_are_listed(ai2, filtered):
    filtered([{"zone_type": "새지역", "land_category": "새지목", "stats": _stats(20)}])
    assert ai2.ask(_browser(_basic()), _filter_scope(zone_types=["새지역"], land_categories=["새지목"])).status_code == 200
    assert _state(ai2.evidence)["필터 조건"][:2] == ["용도지역 새지역", "지목 새지목"]


def test_filter_lists_match_the_screen_and_the_pipeline():
    screen = (ROOT / "frontend/src/constants/paidFilters.ts").read_text(encoding="utf-8")
    pipeline = (ROOT / "pipeline/constants.py").read_text(encoding="utf-8")
    for name in ("ROAD_CONDITIONS", "AREA_CATEGORIES", "DEAL_TYPES"):
        block = screen.split(f"export const {name} = [", 1)[1].split("]", 1)[0]
        assert getattr(land_text, name) == tuple(re.findall(r'"([^"]+)"', block))

    def compact(name):
        return set(re.findall(r': "([^"]+)"', pipeline.split(f"{name} = {{", 1)[1].split("\n}", 1)[0]))

    assert compact("ROAD_CONDITION_COMPACT_MAP") | {"-"} == set(land_text.ROAD_CONDITIONS)
    assert compact("ZONE_TYPE_COMPACT_MAP") <= land_text._ZONES
    assert compact("LAND_CATEGORY_COMPACT_MAP") <= land_text._JIMOKS


_DANYANG = [row.code for row in REGIONS if row.code.startswith("43800")]


@pytest.mark.parametrize("codes, name, counts", [
    (["4380025021"], "충청북도 단양군 단양읍 별곡리", ()),
    (["4311010200"], "충청북도 청주시 상당구 북문로1가", ()),
    (_DANYANG, "충청북도 단양군", ()),
    (["1168010100", "1168010300"], "서울특별시 강남구", ()),
    (["4380025021", "4380025022", "4380025321"], "충청북도 단양군 단양읍, 매포읍", ()),
    (["4380025021", "4380025321"], "충청북도 단양군 단양읍 일부, 매포읍", ()),
    (["4311310100", "4311325021", "4311210100"], "충청북도 청주시 흥덕구, 청주시 서원구", ()),
    (["1168010100", "4311210100"], "서울특별시 일부, 충청북도 일부", ()),
    (["3611011000", "3611025021", "3611025022"], "세종특별자치시", ()),
    (_DANYANG[3:15], "충청북도 단양군 영춘면 " + ", ".join(f"가상{chr(0xAC00 + n)}리" for n in range(21, 31)) + " 외 2곳", (2,)),
    (["9911010100"], "이름 확인 안 됨", ()),
    (["4311210100", "4399910100", "4399910200"], "충청북도 청주시 서원구 사직동, 이름 확인 안 됨 2곳", (2,)),
])
def test_region_name_comes_from_the_query_codes(ai2, codes, name, counts):
    query = land_query.parse_query(_filter_scope(region_codes=codes))
    assert land_query._region_name(None, query) == land_query.RegionName(name, counts)


@pytest.mark.parametrize("level, code, name", [
    ("sido", "43", "충청북도"), ("city", "43110", "충청북도 청주시"), ("sigungu", "43113", "충청북도 청주시 흥덕구"),
    ("sigungu", "43800", "충청북도 단양군"), ("eupmyeondong", "43800250", "충청북도 단양군 단양읍"),
    ("eupmyeondong", "43113101", "충청북도 청주시 흥덕구 운천동"), ("sigungu", "36110", "세종특별자치시"),
    ("eupmyeondong", "36110250", "세종특별자치시 조치원읍"), ("sigungu", "43999", "이름 확인 안 됨"),
])
def test_upper_region_name(ai2, level, code, name):
    query = land_query.parse_query(_basic_scope(level=level, region_codes=[code]))
    assert land_query._region_name(None, query).label == name


def test_numbers_written_in_the_region_and_filter_names_are_evidence(ai2, filtered):
    filtered()
    ai2.answer = "북문로1가 등 12곳 조건이고 목록 밖 값은 3개입니다. 근거 밖 값은 17개입니다."
    scope = _filter_scope(region_codes=["4311010200"], zone_types=["1주", *PRIVATE])
    unsupported = ai2.ask(_browser(_basic()), scope).json()["verification"]["unsupported_numbers"]
    assert not [value for value in unsupported if value.startswith(("1가", "3"))] and "1" not in unsupported
    assert any(value.startswith("17") for value in unsupported)


def test_region_lookup_is_one_select_inside_the_time_limit(ai2, basic, monkeypatch, tmp_path):
    jsonl = _written(ai2, monkeypatch, tmp_path)
    basic(_basic())

    def cancelled(db, sidos):
        raise OperationalError("SELECT secret_sql", {}, _Cancelled("canceling"))

    monkeypatch.setattr(land_query, "_region_rows", cancelled)
    assert ai2.ask(_browser(_basic(), label=PRIVATE[1]), _basic_scope()).status_code == 504
    row = json.loads(jsonl())
    assert ai2.sent == [] and (row["error"], row["scope"]["region"]) == ("screen_data_timeout", "")


def test_request_id_keeps_only_an_id_shape(ai2, basic):
    basic(_basic())
    given = "0123456789abcdef0123456789abcdef"
    for header, kept in ((given, True), ("987-654", False), ("12345678-1234-1234-1234-123456789abc", True)):
        result = ai2.ask(_browser(_basic()), _basic_scope(), headers={**HEADERS, "X-Request-Id": header}).json()
        assert (result["request_id"] == header) is kept
        assert ai2.logged[-1]["request_id"] == result["request_id"]


@pytest.mark.parametrize("leak, rule", [
    ("가상동 123-4번지", "parcel_beonji"), ("가상리 산 12-3", "parcel_san"), ("번호 4311010100100120003", "parcel_pnu"),
    ("중앙로12번길 34", "road_beongil"), ('{"lot_number":"1"}', "identifier_key"),
])
def test_final_check_blocks_a_leaking_adapter(ai2, basic, monkeypatch, leak, rule):
    response = _basic()
    basic(response)
    original = land_matrix.evidence_text
    monkeypatch.setattr(land_matrix, "evidence_text",
                        lambda context, data: (leak + "\n" + original(context, data)[0], "질문:\n", []))
    result = ai2.ask(_browser(response), _basic_scope())
    assert result.status_code == 500
    assert result.json() == {"detail": "AI2 근거의 비식별 검사에 걸려 모델을 호출하지 않았습니다."}
    assert ai2.sent == [] and len(ai2.logged) == 1
    assert ai2.logged[0]["error"] == "sanitize_blocked" and list(ai2.logged[0]["blocked_rules"]) == [rule]
    assert leak not in json.dumps(ai2.logged, ensure_ascii=False, default=str)


@pytest.mark.parametrize("text", [
    "부산 2021", "합산 5년", "산 2,021건", "기준으로 3", "개발관리|대|30", "산림지 12건", "롤링 5년", "2026-11-30", "1주·2주",
    "적산 100", "로 12", "도로조건 8m미만",
])
def test_final_check_passes_ordinary_text(text):
    assert identifier_rules(text) == []


def test_cross_screen_requests_do_not_call_the_model(ai2):
    land = {"app": "land", "panel": "LandMatrix", "facts": {}}
    built = {"app": "built", "panel": "RegressionCard", "facts": {}}
    assert ai2.ask(land, {"asset_type": "commercial", "addr1": "충청북도"}).status_code == 422
    assert ai2.ask(land, {**_basic_scope(), "asset_type": "commercial"}).status_code == 422
    assert ai2.ask(built, _basic_scope()).status_code == 422
    assert ai2.ask(built, _filter_scope()).status_code == 422
    assert ai2.ask({"app": "land", "panel": "PaidMatrixCell", "facts": {}}, _basic_scope()).status_code == 400
    assert ai2.ask({"app": "built", "panel": "LandMatrix", "facts": {}}, _basic_scope()).status_code == 400
    assert ai2.sent == [] and ai2.logged == []


@pytest.mark.parametrize("scope", [
    {}, {"kind": ["basic"]}, {"kind": "비밀값"},
    _basic_scope(region_codes=["43110", "43111"]), _basic_scope(region_codes=["4311"]), _basic_scope(level=None),
    _basic_scope(as_of_month=None), _basic_scope(as_of_month="2026-11-02"), _basic_scope(window_years=4),
    _basic_scope(route="bulk"), _basic_scope(route="bulk", level=None, region_codes=["4311010100"] * 201),
    _basic_scope(row_axis="비밀값"),
    _filter_scope(region_codes=[]), _filter_scope(region_codes=None), _filter_scope(region_codes=["43110"]),
    _filter_scope(region_codes=["4311010100"] * (land_query.MAX_FILTER_CODES + 1)),
    _filter_scope(region_selections=[{"scope_type": "sigungu", "code": "43111"}]),
    _filter_scope(unknown="비밀값"), _filter_scope(zone_types=["비밀값"] * 201), _filter_scope(zone_types=["비밀값" * 30]),
    _filter_scope(rolling_matrix_period_start="2025-01-01"),
])
def test_bad_query_scope_is_422_without_echo(ai2, scope):
    result = ai2.ask({"app": "land", "panel": "LandMatrix", "facts": {}}, scope)
    assert result.status_code == 422
    assert "비밀값" not in result.text
    assert ai2.sent == [] and ai2.logged == []


def test_general_account_is_rejected(ai2, basic):
    response = _basic()
    basic(response)
    assert ai2.ask(_browser(response), _basic_scope(), headers={}).status_code in (401, 403)
    assert ai2.client.get("/api/lab/ai2/status").status_code in (401, 403)
    assert ai2.sent == []


class _Cancelled(Exception):
    pgcode = "57014"


@pytest.mark.parametrize("error, status, name", [
    (OperationalError("SELECT secret_sql", {"code": "4311010100"}, _Cancelled("canceling")), 504, "screen_data_timeout"),
    (land_query._DeadlineExceeded(), 504, "screen_data_timeout"),
    (OperationalError("SELECT secret_sql", {"code": "4311010100"}, Exception("down")), 500, "screen_data_failed"),
    (HTTPException(404, "secret_sql"), 500, "screen_data_failed"),
    (ValueError("secret_sql"), 500, "screen_data_failed"),
])
def test_recalculation_failure_records_one_line_without_the_model(ai2, monkeypatch, caplog, error, status, name):
    def fail(**_):
        raise error

    monkeypatch.setattr(upper_stats, "get_upper_stats", fail)
    result = ai2.ask(_browser(_basic()), _basic_scope())
    assert result.status_code == status
    assert ai2.sent == []
    assert [row["error"] for row in ai2.logged] == [name]
    assert "secret_sql" not in result.text + caplog.text + json.dumps(ai2.logged, default=str)


def test_total_time_over_the_limit_is_a_timeout(ai2, basic, monkeypatch):
    response = _basic()
    basic(response)
    monkeypatch.setattr(land_query, "RECALC_SECONDS", 0.0)
    assert ai2.ask(_browser(response), _basic_scope()).status_code == 504
    assert ai2.sent == [] and ai2.logged[0]["error"] == "screen_data_timeout"


def test_text_failure_is_recorded(ai2, basic, monkeypatch):
    response = _basic()
    basic(response)
    monkeypatch.setattr(land_matrix, "build_text", lambda *a: 1 / 0)
    assert ai2.ask(_browser(response), _basic_scope()).status_code == 500
    assert ai2.sent == [] and [row["error"] for row in ai2.logged] == ["screen_data_failed"]


def test_single_and_bulk_call_the_screen_functions_with_every_argument(ai2, monkeypatch):
    source = _basic().model_dump(mode="json")
    calls = {}

    def response(codes):
        return FreeStatsV2Response.model_validate({**source, "beopjungri_code": codes, "beopjungri_name": "가상"})

    monkeypatch.setattr(free_v2, "get_basic_stats_v2",
                        lambda **kwargs: calls.update(single=kwargs) or response("4311010100"))
    monkeypatch.setattr(free_v2, "get_basic_stats_v2_bulk",
                        lambda **kwargs: calls.update(bulk=kwargs) or response("4311010100,4311010200"))
    context = _browser(_basic())
    assert ai2.ask(context, _basic_scope(route="single", level=None, region_codes=["4311010100"])).status_code == 200
    assert calls["single"] | {"db": None} == {
        "beopjungri_code": "4311010100", "db": None, "window_years": 5, "as_of_month": date(2026, 11, 1),
        "matrix_mode": "category", "row_axis": None}
    codes = ["4311010100", "4311010200", "4311010300"]
    assert ai2.ask(context, _basic_scope(route="bulk", level=None, region_codes=codes)).status_code == 200
    payload = calls["bulk"]["payload"]
    assert (payload.region_codes, payload.as_of_month, payload.row_axis) == (codes, date(2026, 11, 1), None)
    # 집계에 실제로 들어간 지역 수를 적는다(사전집계가 없는 코드는 빠진다).
    assert '"지역 수":2' in ai2.evidence


def test_slow_request_does_not_block_other_requests(ai2, basic, monkeypatch):
    httpx = pytest.importorskip("httpx")
    response = _basic()
    release, started = threading.Event(), threading.Event()

    def slow(**_):
        started.set()
        assert release.wait(10)
        return response

    monkeypatch.setattr(upper_stats, "get_upper_stats", slow)

    async def run():
        transport = httpx.ASGITransport(app=ai2.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=HEADERS) as client:
            ask = asyncio.create_task(client.post("/api/lab/ai2/ask", data={
                "question": "질문", "context_json": json.dumps(_browser(response)), "query_scope_json": json.dumps(_basic_scope())}))
            while not started.is_set():
                await asyncio.sleep(0.01)
            began = time.perf_counter()
            status = await asyncio.wait_for(client.get("/api/lab/ai2/status"), 5)
            elapsed, pending = time.perf_counter() - began, not ask.done()
            release.set()
            return status.status_code, elapsed, pending, (await ask).status_code

    status, elapsed, pending, asked = asyncio.run(run())
    assert (status, pending, asked) == (200, True, 200) and elapsed < 5


def test_jimok_group_members_match_the_screen_legend_and_the_db_map():
    source = (ROOT / "frontend/src/constants/jimokGroup.ts").read_text(encoding="utf-8")
    block = source.split("JIMOK_GROUP_MEMBERS", 1)[1].split("};", 1)[0]
    screen = {code: tuple(re.findall(r'"([^"]+)"', members)) for code, members in re.findall(r"(\w+): \[([^\]]*)\]", block)}
    assert land_text.JIMOK_GROUP_MEMBERS == screen
    sql = (ROOT / "db/037_land_jimok_group_map.sql").read_text(encoding="utf-8")
    mapped = {key: code for key, code in re.findall(r"\('([^']+)', '[^']+', '(\w+)',", sql)}
    for code, members in land_text.JIMOK_GROUP_MEMBERS.items():
        assert {mapped[member] for member in members} == {code}
    assert set(mapped.values()) - {"other"} == set(land_text.JIMOK_GROUP_MEMBERS)
    assert {code for code, _ in JIMOK_GROUP_ORDER} == {*land_text.JIMOK_GROUP_MEMBERS, "other"}
