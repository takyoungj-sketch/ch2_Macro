"""IMP-016 용도군 행 축 — 묶음 표·요청 인자·칸 조건 단위 시험 (DB 없음)."""

from __future__ import annotations

import hashlib
import json
from datetime import date

import pytest
from pydantic import ValidationError

from app.routers.paid import _make_cache_key, _matrix_dimension_sql, _request_stable_payload
from app.schemas import (
    FreeStatsV2BulkRequest,
    FreeStatsV2Response,
    MatrixCell,
    MatrixCellTransactionItem,
    MatrixYearlyRequest,
    PaidAnalysisRequest,
    PaidAnalysisResponse,
    StatsResult,
)
from app.zone_group import (
    OTHER_KEY,
    ZONE_GROUPS,
    is_zone_group,
    normalize_zone_group_key,
    zone_group_key,
    zone_group_label,
    zone_group_sql,
    zone_groups_payload,
)

# 원장 zone_type_resolved 에 실제로 있는 약칭 22개(RESULT_SURVEY C-1).
LEDGER_ZONES = [
    "계관", "농림", "자녹", "생관", "보관", "2주", "1주", "개제", "기타", "생녹", "일상",
    "보녹", "3주", "일공", "준주", "준공", "1전", "2전", "중상", "근상", "전공", "유상",
]

EXPECTED = {
    "residential": {"1전", "2전", "1주", "2주", "3주", "준주"},
    "commercial": {"중상", "일상", "근상", "유상"},
    "industrial": {"전공", "일공", "준공"},
    "dev_mgmt": {"자녹", "계관"},
    "production": {"생녹", "생관"},
    "agri_conserve": {"보녹", "보관", "농림", "개제"},
    "other": {"기타"},
}


def test_ledger_zones_each_in_exactly_one_group():
    assert len(LEDGER_ZONES) == 22
    for z in LEDGER_ZONES:
        holders = [k for k, _, zones in ZONE_GROUPS if z in zones]
        assert len(holders) == 1, (z, holders)
        assert zone_group_key(z) == holders[0]
    for key, zones in EXPECTED.items():
        assert {z for z in LEDGER_ZONES if zone_group_key(z) == key} == zones


def test_jabo_listed_in_agri_conserve():
    # 지금 0건이지만 정제가 고쳐지면 들어올 값.
    assert zone_group_key("자보") == "agri_conserve"


@pytest.mark.parametrize("raw", ["", "  ", None, "자연환경보전", "관리지역", "미지정", "UNKNOWN", "xx"])
def test_unknown_and_empty_go_to_other(raw):
    assert zone_group_key(raw) == OTHER_KEY


def test_group_order_and_labels():
    assert [(k, lab) for k, lab, _ in ZONE_GROUPS] == [
        ("residential", "주거"),
        ("commercial", "상업"),
        ("industrial", "공업"),
        ("dev_mgmt", "개발관리"),
        ("production", "생산"),
        ("agri_conserve", "농림·보전"),
        ("other", "기타"),
    ]
    payload = zone_groups_payload()
    assert [g["label"] for g in payload] == ["주거", "상업", "공업", "개발관리", "생산", "농림·보전", "기타"]
    assert payload[5]["zones"] == ["보녹", "보관", "자보", "농림", "개제"]


def test_label_key_normalization():
    for key, label, _ in ZONE_GROUPS:
        assert zone_group_label(key) == label
        assert normalize_zone_group_key(label) == key
        assert normalize_zone_group_key(key) == key
    assert normalize_zone_group_key("") == OTHER_KEY
    assert normalize_zone_group_key("모르는값") == OTHER_KEY


def test_zone_group_sql_covers_every_non_other_zone_once():
    sql = zone_group_sql("lt.zone_type_resolved")
    assert sql.startswith("(CASE ") and sql.endswith(" ELSE 'other' END)")
    for z in LEDGER_ZONES + ["자보"]:
        if zone_group_key(z) == OTHER_KEY:
            continue
        assert sql.count(f"'{z}'") == 1, z
    assert "'기타'" not in sql  # 기타는 ELSE 로 간다


def test_is_zone_group():
    assert is_zone_group("zone_group")
    assert not is_zone_group(None)
    assert not is_zone_group("zone")


# ---------------------------------------------------------------------------
# 요청 인자: 기본값이면 직렬화·캐시 키에 남지 않는다
# ---------------------------------------------------------------------------
def _legacy_cache_key(req: PaidAnalysisRequest, as_of: date) -> str:
    """기준 커밋의 키 계산(row_axis 필드 없음)을 그대로 흉내 낸다."""
    d = req.model_dump(mode="json")
    d.pop("row_axis", None)
    body = {
        "request": _request_stable_payload(d),
        "as_of_month": as_of.isoformat(),
        "published_at": None,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def test_paid_request_default_row_axis_is_omitted():
    base = PaidAnalysisRequest(region_codes=["4311313400"])
    assert "row_axis" not in base.model_dump()
    assert "row_axis" not in base.model_dump(mode="json")
    assert "row_axis" not in base.model_dump_json()
    explicit = PaidAnalysisRequest(region_codes=["4311313400"], row_axis="zone")
    assert explicit.row_axis is None
    assert explicit.model_dump() == base.model_dump()


def test_cache_key_unchanged_for_default_and_split_for_zone_group():
    as_of = date(2026, 10, 1)
    base = PaidAnalysisRequest(region_codes=["4311313400"])
    explicit_zone = PaidAnalysisRequest(region_codes=["4311313400"], row_axis="zone")
    grouped = PaidAnalysisRequest(region_codes=["4311313400"], row_axis="zone_group")
    k0 = _make_cache_key(base, as_of=as_of)
    assert k0 == _legacy_cache_key(base, as_of)
    assert _make_cache_key(explicit_zone, as_of=as_of) == k0
    assert _make_cache_key(grouped, as_of=as_of) != k0


def test_row_axis_rejects_unknown_value():
    with pytest.raises(ValidationError):
        PaidAnalysisRequest(region_codes=["1"], row_axis="group")
    with pytest.raises(ValidationError):
        FreeStatsV2BulkRequest(region_codes=["1"], row_axis="x")


def test_matrix_yearly_request_row_axis():
    req = MatrixYearlyRequest(zone_type="주거", land_category="전")
    assert "row_axis" not in req.model_dump_json()
    grouped = MatrixYearlyRequest(zone_type="주거", land_category="전", row_axis="zone_group")
    assert grouped.model_dump()["row_axis"] == "zone_group"


# ---------------------------------------------------------------------------
# 응답: 새 필드는 용도군일 때만 키가 생긴다
# ---------------------------------------------------------------------------
def test_response_extras_omitted_by_default():
    cell = MatrixCell(zone_type="자녹", land_category="전", stats=StatsResult(count=1))
    resp = PaidAnalysisResponse(
        request=PaidAnalysisRequest(region_codes=["1"]),
        total=StatsResult(count=1),
        matrix=[cell],
    )
    dumped = json.loads(resp.model_dump_json())
    for key in ("row_axis", "zone_groups", "zone_group_composition"):
        assert key not in dumped
    assert "zone_composition" not in dumped["matrix"][0]
    assert "zone_type" not in MatrixCellTransactionItem(
        id=1, contract_year=2026, contract_month=1, beopjungri_code="1", total_price_10k=1.0
    ).model_dump()


def test_response_extras_present_for_zone_group():
    cell = MatrixCell(
        zone_type="농림·보전", land_category="답", stats=StatsResult(count=3),
        zone_composition={"농림": 2, "보관": 1},
    )
    resp = FreeStatsV2Response(
        beopjungri_code="1", beopjungri_name="x", as_of_month=date(2026, 10, 1),
        stats_reference_date=date(2026, 11, 1), period_start=date(2021, 11, 1),
        period_end=date(2026, 10, 31), window_years=5, total=StatsResult(count=3),
        matrix=[cell], row_axis="zone_group", zone_groups=zone_groups_payload(),
        zone_group_composition={"농림·보전": {"농림": 2, "보관": 1}},
    )
    dumped = json.loads(resp.model_dump_json())
    assert dumped["row_axis"] == "zone_group"
    assert dumped["matrix"][0]["zone_composition"] == {"농림": 2, "보관": 1}
    assert [g["key"] for g in dumped["zone_groups"]][0] == "residential"


# ---------------------------------------------------------------------------
# 칸 조건
# ---------------------------------------------------------------------------
def test_matrix_dimension_sql_default_is_legacy():
    sql, params = _matrix_dimension_sql("lt", "자녹", "전")
    assert sql == (
        "BTRIM(lt.zone_type_resolved::text) = :mtx_zone AND "
        "BTRIM(lt.land_category_resolved::text) = :mtx_land"
    )
    assert params == {"mtx_zone": "자녹", "mtx_land": "전"}


@pytest.mark.parametrize(
    "label,key", [("주거", "residential"), ("농림·보전", "agri_conserve"), ("기타", "other"), ("", "other")]
)
def test_matrix_dimension_sql_zone_group(label, key):
    sql, params = _matrix_dimension_sql("lt", label, "농경지", matrix_mode="group", row_axis="zone_group")
    assert sql.startswith(zone_group_sql("lt.zone_type_resolved") + " = :mtx_zone AND ")
    assert params["mtx_zone"] == key
    assert params["mtx_land"] == "agri"


def test_matrix_dimension_sql_zone_group_ignores_basic_stats_missing_label():
    sql, params = _matrix_dimension_sql(
        "lt", "기타", "UNKNOWN", basic_stats_cell=True, row_axis="zone_group"
    )
    assert params["mtx_zone"] == "other"
    assert "COALESCE(NULLIF(BTRIM(lt.land_category_resolved::text), ''), 'UNKNOWN')" in sql
