"""AI2-013 토지 셀 모달 거래 행. DB 없이 셀 행 조회를 합성해 확인한다(실제 DB 대조는 환경값이 있을 때만)."""

from __future__ import annotations

import json
import os
import re
from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import OperationalError

from app.ai2_screen import land_cell, land_matrix, land_query
from app.ai2_screen.final_check import identifier_rules
from app.routers import paid
from app.schemas import PaidAnalysisRequest
from test_ai2_land_matrix import (  # noqa: F401  (pytest 보조물)
    _basic, _basic_scope, _browser, _cells, _filter_scope, _filtered, _stats, ai2, basic, filtered,
)

LOTS = ("9**", "산9*", "9*", "99*")


def _row(index, *, zone="2주", land="대", year=2026, month=11, price=1000.0, area=100.0, **extra):
    """`paid._fetch_matrix_cell_filtered_transactions`가 돌려주는 행의 모양."""
    row = {
        "id": 900_000 + index, "contract_year": year, "contract_month": month,
        "contract_date": date(year, month, 1 + index % 27), "beopjungri_code": "4311010100",
        "sigungu_name": "청주시 상당구", "eupmyeondong_name": "영동", "beopjungri_name": f"가상{index % 3}리",
        "lot_display": LOTS[index % len(LOTS)], "land_category": land,
        "partial_ownership_label": "지분" if index % 7 == 0 else None, "is_partial_ownership": index % 7 == 0,
        "deal_type": "직거래" if index % 2 else "중개거래", "area_sqm": area, "total_price_10k": price,
        "unit_price_per_sqm": round(price / area, 4), "road_condition": "8미만" if index % 5 else None,
    }
    return {**row, **extra}


def _rows(count, **kwargs):
    """최근 계약 순(연·월 내림차순, 같은 달은 id 내림차순)으로 만든 셀 전체 행."""
    rows = []
    for index in range(count):
        month = 11 - (index // 40) % 11
        rows.append(_row(
            index, month=month, year=2026 - (index // 440), price=500.0 + (index * 37) % 9000,
            area=30.0 + (index * 13) % 2000, **kwargs))
    rows.sort(key=lambda row: (-row["contract_year"], -row["contract_month"], -row["id"]))
    return rows


class Fetch:
    def __init__(self, monkeypatch, rows=None, error=None):
        self.rows, self.error, self.calls = rows, error, []
        monkeypatch.setattr(paid, "_fetch_matrix_cell_filtered_transactions", self)
        monkeypatch.setattr(land_cell, "_codes_upper", lambda db, level, code: ["4311010100", "4311010200"])

    def __call__(self, body, db, *, trait_enrich=False):
        self.calls.append((body, trait_enrich))
        if self.error is not None:
            raise self.error
        return list(self.rows)


def _cell_scope(zone="2주", land="대", **changes):
    return {**_basic_scope(**changes), "cell": {"zone_type": zone, "land_category": land}}


def _cells_for(count, zone="2주", land="대"):
    return [{"zone_type": zone, "land_category": land, "stats": _stats(count, 250.04)},
            {"zone_type": "계관", "land_category": "전", "stats": _stats(30, 20.0)}]


def _big_response(count, zone="2주", land="대"):
    return _basic(cells=_cells_for(count, zone, land))


def _cell_part(evidence):
    return evidence[evidence.index("열린 셀 모달의 거래 자료"):]


def test_without_cell_nothing_is_added(ai2, basic, monkeypatch):
    response = _basic()
    basic(response)
    fetch = Fetch(monkeypatch, _rows(5))
    result = ai2.ask(_browser(response), _basic_scope())
    assert result.status_code == 200
    assert "열린 셀 모달" not in ai2.evidence and not fetch.calls
    assert not any(block["name"] == "cell" for block in result.json()["evidence"]["blocks"])
    assert "transactions" not in {key: value for key, value in result.json()["evidence"].items() if value}


def test_cell_text_is_appended_after_the_unchanged_matrix_text(ai2, basic, monkeypatch):
    response = _basic(cells=_cells_for(1200))
    basic(response)
    Fetch(monkeypatch, _rows(1200))
    assert ai2.ask(_browser(response), _basic_scope()).status_code == 200
    plain = ai2.evidence
    assert ai2.ask(_browser(response), _cell_scope()).status_code == 200
    assert ai2.evidence.startswith(plain)
    assert ai2.evidence[len(plain):].startswith("\n\n열린 셀 모달의 거래 자료")


def test_server_body_basic_and_filtered(ai2, basic, filtered, monkeypatch):
    response = _basic(cells=_cells_for(30))
    basic(response)
    fetch = Fetch(monkeypatch, _rows(30))
    # 시(city): 서버가 region_codes 표에서 만든 코드, 기간은 재계산 응답의 값
    assert ai2.ask(_browser(response), _cell_scope()).status_code == 200
    body = fetch.calls[-1][0]
    assert fetch.calls[-1][1] is False
    assert body.basic_stats_cell is True and body.region_selections is None
    assert body.region_codes == ["4311010100", "4311010200"]
    assert (body.zone_type, body.land_category, body.matrix_mode) == ("2주", "대", "category")
    assert (body.rolling_matrix_period_start, body.rolling_matrix_period_end) == (date(2021, 12, 1), date(2026, 11, 30))
    assert body.rolling_bucket_count == 5 and body.rolling_stats_reference_date == date(2026, 12, 1)
    assert body.exclude_outlier is False and body.exclude_partial is False and body.base_cache_key is None
    # 시군구: region_selections 한 개
    assert ai2.ask(_browser(response), _cell_scope(level="sigungu", region_codes=["43800"])).status_code == 200
    body = fetch.calls[-1][0]
    assert body.region_codes is None
    assert [(unit.scope_type, unit.code) for unit in body.region_selections] == [("sigungu", "43800")]
    # 용도군 행 축
    grouped = _basic("zone_group", cells=[
        {"zone_type": "개발관리", "land_category": "전", "stats": _stats(30, 20.0), "zone_composition": {"계관": 30}}])
    basic(grouped)
    assert ai2.ask(_browser(grouped), _cell_scope("개발관리", "전", row_axis="zone_group")).status_code == 200
    assert fetch.calls[-1][0].row_axis == "zone_group"
    # 필터: 검증된 요청 + 셀 키. 브라우저가 보낸 분석 캐시 키는 쓰지 않는다.
    filtered(_cells_for(30))
    monkeypatch.setattr(land_query, "_valid_base_key", lambda db, key: key)
    scope = _filter_scope(exclude_outlier=True, outlier_iqr_multiplier=1.5, base_cache_key="브라우저가보낸키")
    scope["cell"] = {"zone_type": "2주", "land_category": "대"}
    request = PaidAnalysisRequest.model_validate(scope["request"])
    assert ai2.ask(_browser(_filtered(request, _cells_for(30))), scope).status_code == 200
    body = fetch.calls[-1][0]
    assert body.basic_stats_cell is False and body.region_selections is None and body.base_cache_key is None
    assert body.exclude_outlier is True and body.outlier_iqr_multiplier == 1.5
    assert body.region_codes == ["4311010100", "4311010200"]
    assert "이상치 제외 켬(IQR 1.5배, 셀 안에서 따로 제외해 전체·연도표 합과 다를 수 있음)" in ai2.evidence


def test_rows_are_numbered_without_lots_or_ids(ai2, basic, monkeypatch):
    response = _basic(cells=_cells_for(120))
    basic(response)
    rows = _rows(120)
    Fetch(monkeypatch, rows)
    result = ai2.ask(_browser(response), _cell_scope())
    assert result.status_code == 200, result.text
    text = ai2.evidence
    lines = text.split("\n")
    head = lines.index("행|계약일|시군구|읍면동|리|면적㎡|금액만원|단가만원/㎡|도로조건|지분|거래유형")
    csv = lines[head + 1:head + 121]
    assert [line.split("|")[0] for line in csv] == [str(n) for n in range(1, 121)]
    first = csv[0].split("|")
    assert first[1] == rows[0]["contract_date"].isoformat() and first[4] == rows[0]["beopjungri_name"]
    assert first[5] == land_cell.shown(rows[0]["area_sqm"], "area") and first[6] == land_cell.shown(rows[0]["total_price_10k"], "price")
    for lot in LOTS:
        assert lot not in text
    assert not any(str(row["id"]) in text for row in rows) and identifier_rules(text) == []
    assert "지목" not in lines[head] and "용도지역" not in lines[head]
    blocks = {block["name"]: block for block in result.json()["evidence"]["blocks"]}
    assert blocks["cell"] == {"name": "cell", "status": "rows", "total": 120, "sent": 120, "count": 120}
    assert result.json()["evidence"]["transactions"] == {"total": 120, "sent": 120}
    assert "셀 거래 120건 — 매트릭스 count = 거래 목록 = 연도(구간) 탭 합." in text
    # 로그에 넘기는 민감 값에는 지번 문자열이 있고 원장 id는 없다.
    sensitive = ai2.logged[-1]["sensitive_values"]
    assert set(sensitive) == set(LOTS) and ai2.logged[-1]["row_total"] == 120 and ai2.logged[-1]["row_sent"] == 120


def test_group_modes_add_columns_only_when_values_split(ai2, basic, monkeypatch):
    cells = [{"zone_type": "개발관리", "land_category": "전", "stats": _stats(30, 20.0), "zone_composition": {"계관": 20, "자녹": 10}}]
    response = _basic("zone_group", "group", cells=cells)
    basic(response)
    rows = _rows(30)
    for index, row in enumerate(rows):
        row["zone_type"] = "계관" if index % 3 else "자녹"
        row["land_category"] = "전" if index % 2 else "답"
    Fetch(monkeypatch, rows)
    scope = _cell_scope("개발관리", "전", row_axis="zone_group", matrix_mode="group")
    assert ai2.ask(_browser(response), scope).status_code == 200
    assert "|거래유형|지목|용도지역" in ai2.evidence
    for row in rows:
        row["zone_type"], row["land_category"] = "계관", "전"
    assert ai2.ask(_browser(response), scope).status_code == 200
    assert "|거래유형\n" in ai2.evidence and "|지목|" not in ai2.evidence
    assert "지목 칸은 셀 안에서 모두 같아 행에서 뺌." in ai2.evidence


def test_sorted_tables_match_python_sort_and_are_in_the_rows(ai2, basic, monkeypatch):
    count = 3000
    response = _basic(cells=_cells_for(count))
    basic(response)
    rows = _rows(count)
    Fetch(monkeypatch, rows)
    result = ai2.ask(_browser(response), _cell_scope())
    assert result.status_code == 200, result.text
    cell = land_cell.build_cell(land_query.CellKey(zone_type="2주", land_category="대"), count, rows)
    assert cell.sent == land_cell.CELL_ROW_LIMIT and cell.total == count
    numbered = {row["row_no"]: row for row in cell.rows}
    by_key = {"unit_price": "unit_price_per_sqm", "area": "area_sqm", "price": "total_price_10k"}
    for (name, kind, descending), (title, entries) in zip(land_cell.SORT_TABLES, cell.tables):
        assert name == title and len(entries) == land_cell.SORT_TOP
        ordered = sorted(rows, key=lambda row: -row[by_key[kind]] if descending else row[by_key[kind]])
        expected = [land_cell.rounded(row[by_key[kind]], kind) for row in ordered[:land_cell.SORT_TOP]]
        assert [value for _, value in entries] == expected
        # 표의 행 번호가 가리키는 받은 행의 값이 같은 거래(셀 전체 기준)의 값이다.
        for number, value in entries:
            assert number in numbered and numbered[number][{"unit_price": "unit_price", "area": "area", "price": "price"}[kind]] == value
    # 서버 정렬 표는 글에도 있다.
    assert "단가 높은 순(만원/㎡):\n순위|행|값\n1|" in ai2.evidence
    assert f"받은 행 {land_cell.CELL_ROW_LIMIT:,}건(셀 거래 {count:,}건 중)" in ai2.evidence
    # 받은 행은 늘 상한이고, 표에만 나온 거래를 더한 만큼 최근 구간이 줄었다.
    assert cell.recent <= land_cell.CELL_ROW_LIMIT and cell.recent >= land_cell.CELL_ROW_LIMIT - 5 * land_cell.SORT_TOP
    assert len(numbered) == land_cell.CELL_ROW_LIMIT


def test_cell_larger_than_the_limit_never_calls_the_row_query(ai2, basic, monkeypatch):
    response = _big_response(land_cell.CELL_BIG + 1)
    basic(response)
    fetch = Fetch(monkeypatch, _rows(5))
    result = ai2.ask(_browser(response), _cell_scope())
    assert result.status_code == 200 and not fetch.calls
    assert land_cell.CELL_BIG == 3_000
    assert "이 셀은 거래 3,001건이라 거래 행을 붙이지 않음(매트릭스 통계는 그대로)." in ai2.evidence
    assert "셀 거래 행" not in ai2.evidence
    assert {b["name"]: b for b in result.json()["evidence"]["blocks"]}["cell"]["status"] == "big"
    # 정확히 3,000건은 가져온다.
    response = _big_response(land_cell.CELL_BIG)
    basic(response)
    fetch = Fetch(monkeypatch, _rows(40))
    assert ai2.ask(_browser(response), _cell_scope()).status_code == 200
    assert len(fetch.calls) == 1 and "이 셀은 거래" not in ai2.evidence


@pytest.mark.parametrize("error, status, line", [
    (land_query._DeadlineExceeded(), "timeout", "셀 거래 조회가 시간 안에 끝나지 않아 행을 붙이지 않음"),
    (OperationalError("s", {}, type("E", (Exception,), {"pgcode": "57014"})()), "timeout", "셀 거래 조회가 시간 안에 끝나지 않아 행을 붙이지 않음"),
    (HTTPException(404, "해당 상세 칸에는 거래가 없습니다."), "empty", "셀 거래 0건"),
    (RuntimeError("boom"), "failed", "셀 거래 조회에 실패해 행을 붙이지 않음"),
])
def test_row_query_trouble_never_fails_the_answer(ai2, basic, monkeypatch, error, status, line):
    response = _big_response(500)
    basic(response)
    Fetch(monkeypatch, error=error)
    result = ai2.ask(_browser(response), _cell_scope())
    assert result.status_code == 200, result.text
    assert line in ai2.evidence and "셀 거래 행(" not in ai2.evidence
    assert {b["name"]: b for b in result.json()["evidence"]["blocks"]}["cell"]["status"] == status
    assert result.json()["answer"] == "답"
    # 매트릭스 근거는 그대로 있다.
    assert len(ai2.section("매트릭스 셀")) == 2


def test_cell_deadline_is_all_the_time_left_of_the_recalculation(monkeypatch):
    seen = []

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(land_query, "_deadline_session", lambda db, deadline: seen.append(deadline) or _Session())
    monkeypatch.setattr(land_cell, "server_body", lambda *args: None)
    monkeypatch.setattr(paid, "_fetch_matrix_cell_filtered_transactions", lambda *args, **kwargs: _rows(3))
    key = land_query.CellKey(zone_type="2주", land_category="대")
    now = land_cell.time.monotonic()
    # 남은 시간이 40초면 40초를 그대로 쓴다(30초로 자르지 않는다).
    result = land_query.LandResult(None, None, 1, deadline=now + 40)
    assert land_cell.load_cell(None, result, key, 3).status == land_cell.ROWS
    assert 39.0 < seen[-1] - now <= 40.5
    result = land_query.LandResult(None, None, 1, deadline=now + 12)
    land_cell.load_cell(None, result, key, 3)
    assert 10.5 < seen[-1] - now <= 12.5
    result = land_query.LandResult(None, None, 1, deadline=now - 1)
    assert land_cell.load_cell(None, result, key, 3).status == land_cell.TIMEOUT
    assert len(seen) == 2
    # 마감이 없는 경로는 30초를 대신 쓴다.
    assert land_cell.load_cell(None, land_query.LandResult(None, None, 1), key, 3).status == land_cell.ROWS
    assert 29.0 < seen[-1] - now <= 30.5


def test_cell_missing_from_the_server_matrix_is_a_fact_not_an_error(ai2, basic, monkeypatch):
    response = _basic()
    basic(response)
    fetch = Fetch(monkeypatch, _rows(5))
    for zone, land in (("없는 용도 777", "없는 지목"), ("계관", "전")):  # 둘째는 거래 0건 셀
        result = ai2.ask(_browser(response), _cell_scope(zone, land))
        assert result.status_code == 200, result.text
        assert "선택한 셀이 서버가 다시 계산한 매트릭스에 없거나 거래 0건이라 거래 행을 붙이지 않음" in ai2.evidence
        assert "777" not in ai2.evidence and "없는 지목" not in ai2.evidence
        assert {b["name"]: b for b in result.json()["evidence"]["blocks"]}["cell"]["status"] == "absent"
    assert not fetch.calls


@pytest.mark.parametrize("cell", [
    {"zone_type": "2주"}, {"zone_type": "", "land_category": "대"}, {"zone_type": "가" * 61, "land_category": "대"},
    {"zone_type": "2주", "land_category": "대", "id": 7}, "2주×대", [],
])
def test_cell_key_is_validated(ai2, basic, cell):
    response = _basic()
    basic(response)
    assert ai2.ask(_browser(response), {**_basic_scope(), "cell": cell}).status_code == 422
    assert ai2.ask(_browser(response), {**_basic_scope(), "cell": None}).status_code == 200


def test_answer_numbers_are_checked_against_the_cell_rows(ai2, basic, monkeypatch):
    response = _basic(cells=_cells_for(120))
    basic(response)
    rows = _rows(120)
    Fetch(monkeypatch, rows)
    target = rows[3]
    price = land_cell.shown(target["total_price_10k"], "price")
    unit = land_cell.shown(target["unit_price_per_sqm"], "unit_price")
    ai2.answer = f"4번 거래는 {target['contract_date'].isoformat()}에 {int(float(price)):,}만원, 단가 {unit}만원/㎡입니다. 4번 거래의 금액은 99,999만원입니다."
    result = ai2.ask(_browser(response), _cell_scope())
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["verification"]["transaction_matches"] >= 1
    assert "4" in body["row_lookup"]
    lookup = body["row_lookup"]["4"]
    assert lookup["contract_date"] == target["contract_date"].isoformat() and lookup["price"] == float(price)
    assert lookup["unit_price_land"] == float(unit) and lookup["lot_number"] == target["lot_display"]
    assert "id" not in lookup and str(target["id"]) not in json.dumps(body, ensure_ascii=False)
    assert any(item["kind"] == "row_mismatch" for item in body["verification"]["items"])


def test_cell_text_has_no_imperative_sentences(ai2, basic, monkeypatch):
    response = _basic(cells=_cells_for(80))
    basic(response)
    Fetch(monkeypatch, _rows(80))
    assert ai2.ask(_browser(response), _cell_scope()).status_code == 200
    head = _cell_part(ai2.evidence).split("셀 거래 행(")[0]
    assert not re.search(r"(하라|하십시오|하세요|답하|쓰시오)", head)


# ---- 실제 DB(로컬 읽기 전용)가 있을 때만: 서버 본문 = 화면 본문 ----

REAL = os.environ.get("AI2_CELL_REAL_DB") == "1"


def _screen_body(db, result, key, codes):
    """화면(FreeStatsPanel)이 셀 모달에 보내는 본문: 법정동·리 코드 목록을 직접 싣는다."""
    from app.schemas import MatrixYearlyRequest

    query, response = result.query, result.response
    return MatrixYearlyRequest(
        basic_stats_cell=True, region_codes=codes, region_selections=None,
        rolling_matrix_period_start=response.period_start, rolling_matrix_period_end=response.period_end,
        rolling_bucket_count=response.window_years, rolling_stats_reference_date=response.stats_reference_date,
        exclude_partial=False, exclude_outlier=False, outlier_iqr_multiplier=3.0,
        zone_type=key.zone_type, land_category=key.land_category, matrix_mode=query.matrix_mode,
        **({"row_axis": "zone_group"} if query.row_axis == "zone_group" else {}))


_BASIC_REAL = [  # (이름, route, level, 코드(None이면 단양읍 17곳), 행 축, 모드)
    ("시", "upper", "city", ["43110"], "zone", "category"),
    ("시군구", "upper", "sigungu", ["43800"], "zone", "category"),
    ("읍면동", "upper", "eupmyeondong", ["43800250"], "zone", "category"),
    ("리 하나", "single", None, ["4380025028"], "zone", "category"),
    ("리 묶음", "bulk", None, None, "zone", "category"),
    ("시군구 용도군×지목군", "upper", "sigungu", ["43800"], "zone_group", "group"),
]


@pytest.mark.skipif(not REAL, reason="AI2_CELL_REAL_DB=1 과 로컬 DB 주소가 있을 때만")
@pytest.mark.parametrize("name, route, level, region, axis, mode", _BASIC_REAL, ids=[case[0] for case in _BASIC_REAL])
def test_server_body_rows_equal_screen_body_rows_on_the_local_db(name, route, level, region, axis, mode):
    """실측 AI2-013 B: 서버가 만든 본문과 화면이 보내는 본문(법정동·리 코드 목록)의 거래 id·순서가 같다."""
    from sqlalchemy import text

    from app.db import SessionLocal

    db = SessionLocal()
    try:
        if region is None:
            region = [row[0] for row in db.execute(text(
                "select btrim(beopjungri_code::text) from region_codes where eupmyeondong_code::text='43800250' "
                "and coalesce(is_active,true) order by 1"))]
        scope = {"kind": "basic", "route": route, "region_codes": region, "window_years": 5, "as_of_month": "2026-11-01",
                 "matrix_mode": mode, "row_axis": axis, **({"level": level} if level else {})}
        result = land_query.recalculate(db, land_query.parse_query(scope), gate="")
        cell = next(cell for cell in sorted(result.response.matrix, key=lambda cell: -cell.stats.count)
                    if 20 <= cell.stats.count <= 400)
        key = land_query.CellKey(zone_type=cell.zone_type, land_category=cell.land_category)
        server = paid._fetch_matrix_cell_filtered_transactions(land_cell.server_body(db, result, key), db)
        codes = land_cell._codes_upper(db, level, region[0]) if level else region
        screen = paid._fetch_matrix_cell_filtered_transactions(_screen_body(db, result, key, codes), db)
        assert [row["id"] for row in server] == [row["id"] for row in screen]
        assert len(server) == cell.stats.count
    finally:
        db.close()


@pytest.mark.skipif(not REAL, reason="AI2_CELL_REAL_DB=1 과 로컬 DB 주소가 있을 때만")
def test_filtered_server_body_rows_equal_the_screen_request_rows_on_the_local_db():
    """필터: 서버 본문(검증한 요청 + 셀 키)의 행은 화면이 보내는 요청(응답의 request + 셀 키)의 행과 같다."""
    from sqlalchemy import text

    from app.db import SessionLocal
    from app.schemas import MatrixYearlyRequest

    db = SessionLocal()
    try:
        codes = [row[0] for row in db.execute(text(
            "select btrim(beopjungri_code::text) from region_codes where eupmyeondong_code::text='43800250' "
            "and coalesce(is_active,true) order by 1"))]
        request = PaidAnalysisRequest(region_codes=codes, exclude_outlier=True, outlier_iqr_multiplier=1.5, exclude_partial=True)
        scope = {"kind": "filtered", "request": request.model_dump(mode="json", exclude={"region_selections"})}
        result = land_query.recalculate(db, land_query.parse_query(scope), gate="")
        cell = next(cell for cell in sorted(result.response.matrix, key=lambda cell: -cell.stats.count)
                    if 20 <= cell.stats.count <= 400)
        key = land_query.CellKey(zone_type=cell.zone_type, land_category=cell.land_category)
        server = paid._fetch_matrix_cell_filtered_transactions(land_cell.server_body(db, result, key), db)
        screen_request = result.response.request.model_dump()
        screen_request.update(region_selections=None, zone_type=key.zone_type, land_category=key.land_category)
        screen = paid._fetch_matrix_cell_filtered_transactions(MatrixYearlyRequest(**screen_request), db)
        assert [row["id"] for row in server] == [row["id"] for row in screen]
        assert len(server) == cell.stats.count
    finally:
        db.close()


def _mixed_rows(count, zones=None, lands=None):
    """하위 분류가 섞인 셀 행. 마지막 값은 3건뿐이다(5건 미만)."""
    rows = _rows(count)
    for position, row in enumerate(rows):
        if zones:
            row["zone_type"] = zones[-1] if position % (count // 3) == 7 else zones[position % (len(zones) - 1)]
        if lands:
            row["land_category"] = lands[position % len(lands)]
    return rows


@pytest.mark.parametrize("field_name, label, kwargs", [
    ("zone_type", "용도지역", {"zones": ("2주", "1주", "준주", "3주")}),
    ("land_category", "지목", {"lands": ("전", "답", "과수원", "목장용지")}),
])
def test_sub_group_tables_match_an_independent_sort_and_stay_inside_the_received_rows(field_name, label, kwargs):
    rows = _mixed_rows(3000, **kwargs)
    cell = land_cell.build_cell(land_query.CellKey(zone_type="주거", land_category="전"), 3000, rows)
    assert cell.sent == land_cell.CELL_ROW_LIMIT == 1_800 and len({row["row_no"] for row in cell.rows}) == 1_800
    (name, values), = cell.groups
    counts = {}
    for row in rows:
        counts[row[field_name]] = counts.get(row[field_name], 0) + 1
    assert name == label and values == sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    numbered = {row["row_no"]: row for row in cell.rows}
    tables = dict(cell.sub_tables)
    assert len(tables) == 2 * len(counts)
    for value, count in counts.items():
        for title, sign in (("높은", -1), ("낮은", 1)):
            entries = tables[f"{value} 단가 {title} 순(만원/㎡)"]
            # 같은 단가는 최근 계약이 먼저(입력 순서가 최근 순이다).
            expected = sorted((row for row in rows if row[field_name] == value),
                              key=lambda row: sign * row["unit_price_per_sqm"])[:5]
            assert len(entries) == min(5, count)
            for (number, price), row in zip(entries, expected):
                got = numbered[number]
                assert price == got["unit_price"] == land_cell.rounded(row["unit_price_per_sqm"], "unit_price")
                assert got[field_name] == value and got["date"] == row["contract_date"].isoformat()
                assert got["area"] == land_cell.rounded(row["area_sqm"], "area")
    for count in counts.values():
        assert count in land_cell.cell_numbers(cell)


def test_sub_group_lines_appear_in_the_text_only_when_values_differ(ai2, basic, monkeypatch):
    response = _basic(cells=_cells_for(60))
    basic(response)
    rows = _rows(60)
    Fetch(monkeypatch, rows)
    assert ai2.ask(_browser(response), _cell_scope()).status_code == 200
    single = ai2.evidence
    assert "셀 안 " not in _cell_part(single)
    for position, row in enumerate(rows):
        row["zone_type"] = "준주" if position % 4 == 0 else "2주"
    Fetch(monkeypatch, rows)
    assert ai2.ask(_browser(response), _cell_scope()).status_code == 200
    mixed = _cell_part(ai2.evidence)
    assert "셀 안 용도지역별 건수: 2주 45, 준주 15" in mixed and "셀 안 지목별" not in mixed
    # 하위 표는 셀 전체 표 5개 바로 뒤에 온다.
    assert mixed.index("금액 큰 순(만원):") < mixed.index("2주 단가 높은 순(만원/㎡):\n순위|행|값\n1|")
    assert "준주 단가 낮은 순(만원/㎡):" in mixed
