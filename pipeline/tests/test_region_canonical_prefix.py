"""IMP-028: 이력으로 앞자리를 옮기는 SQL 과 집합상가 시도 묶음.

WITH 절의 가짜 표가 실제 표 이름을 가리므로 DB 에는 아무것도 쓰지 않는다. DB 가 없으면 건너뛴다.
접속: CH2_TEST_RO_URL (기본 pg_service 의 ch2_ro).
"""
from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from region_canonical import canonical_prefix_coalesce_sql  # noqa: E402

_DEFAULT_URL = "postgresql+psycopg2://localhost/collective_stats?service=ch2_ro&hostaddr=127.0.0.1"


@pytest.fixture(scope="module")
def conn():
    engine = create_engine(
        os.environ.get("CH2_TEST_RO_URL", _DEFAULT_URL),
        connect_args={"options": "-c default_transaction_read_only=on", "connect_timeout": 3},
    )
    try:
        connection = engine.connect()
    except Exception as exc:  # DB 없는 환경
        pytest.skip(f"DB 없음: {type(exc).__name__}")
    with connection:
        yield connection
    engine.dispose()


# 이력: (from, to). 앞자리는 모두 지어낸 번호다.
HISTORY = [
    # 시군구 90590 이 90591·90593 으로 나뉨
    ("9059025001", "9059125001"),
    ("9059025301", "9059325301"),
    # 읍면 90595310 이 통째로 90597250 으로
    ("9059531001", "9059725001"),
    # 읍면 91110250 의 리 하나만 옮김(읍은 남음)
    ("9111025001", "9111225001"),
    # 시도 92 → 93 (한 곳)
    ("9211025001", "9311025001"),
]
ACTIVE = [
    "9059125001",
    "9059325301",
    "9059525001",
    "9059725001",
    "9111025002",
    "9111225001",
    "9311025001",
]


def _fake_tables() -> str:
    hist = ",".join(
        f"('{f}','{t}','code_reissue',DATE '2026-01-01',{i})" for i, (f, t) in enumerate(HISTORY)
    )
    codes = ",".join(f"('{c}',TRUE)" for c in ACTIVE)
    # 폐지 코드는 비활성 행으로 남아 있다
    codes += "," + ",".join(f"('{f}',FALSE)" for f, _ in HISTORY)
    return (
        "region_code_history(from_code,to_code,change_type,effective_from,id) AS "
        f"(VALUES {hist}), "
        f"region_codes(beopjungri_code,is_active) AS (VALUES {codes})"
    )


def _calc(conn, n, beop=None, eup=None, sigungu=None, sido=None):
    expr = canonical_prefix_coalesce_sql("v.b", "v.e", "v.g", "v.s", n)
    sql = (
        f"WITH {_fake_tables()} SELECT {expr} FROM (VALUES (CAST(:b AS text), CAST(:e AS text), "
        "CAST(:g AS text), CAST(:s AS text))) v(b,e,g,s)"
    )
    return conn.execute(text(sql), {"b": beop, "e": eup, "g": sigungu, "s": sido}).scalar()


@pytest.mark.parametrize(
    "n,codes,expected",
    [
        # 규칙 1: 법정동 10자리 — 나뉜 시군구는 각자 간 곳으로
        (5, {"beop": "9059025301"}, "90593"),
        (5, {"beop": "9059025001"}, "90591"),
        (8, {"beop": "9059025301"}, "90593253"),
        (2, {"beop": "9059025301"}, "90"),
        (5, {"beop": "9111025001"}, "91112"),
        # 규칙 2: 폐지된 앞 8자리(법정동·읍면동)
        (5, {"beop": "9059025399"}, "90593"),
        (5, {"eup": "90590253", "sigungu": "90590", "sido": "90"}, "90593"),
        (8, {"eup": "90590253"}, "90593253"),
        (8, {"eup": "90595310"}, "90597250"),
        (2, {"eup": "92110250", "sido": "92"}, "93"),
        # 규칙 3: 앞 n자리가 폐지, 간 곳 한 곳
        (5, {"sigungu": "92110"}, "93110"),
        (2, {"sido": "92"}, "93"),
        (2, {"beop": "9211099999"}, "93"),
        # 규칙 4: 나뉜 시군구 번호만 있으면 어느 구에도 넣지 않는다
        (5, {"sigungu": "90590", "sido": "90"}, None),
        (5, {"eup": "90590999", "sigungu": "90590"}, None),
        (8, {"beop": "9059099999"}, "90590999"),  # 8자리는 이력에 없어 자기 것
        # 규칙 5: 활성이 남은 앞자리 · 이력에 없는 코드
        (8, {"eup": "91110250"}, "91110250"),
        (5, {"beop": "9111025099"}, "91110"),
        (5, {"sigungu": "91110"}, "91110"),
        (2, {"sido": "90"}, "90"),
        (8, {"beop": "9999925001"}, "99999250"),
        (5, {"sigungu": "99999"}, "99999"),
        (2, {"sido": "99"}, "99"),
        # 모르는 것
        (8, {"sigungu": "90590"}, None),
        (5, {}, None),
    ],
)
def test_prefix_rules(conn, n, codes, expected):
    assert _calc(conn, n, **codes) == expected


def test_commercial_empty_sido_joins_its_sido_group(conn):
    """원장 시도 코드가 빈 거래는 주소로 찾은 시도 묶음에만 들어간다."""
    import build_collective_commercial_market_stats as cc

    fake = """
    region_code_history(from_code,to_code,change_type,effective_from,id) AS
      (VALUES ('0000000000','0000000000','code_reissue',DATE '2026-01-01',1)),
    region_codes(beopjungri_code,sido_code,sigungu_code,eupmyeondong_code,
                 sido_name,sigungu_name,eupmyeondong_name,is_active) AS
      (VALUES ('9011025001','90','90110','90110250','가도','나시','다읍',TRUE)),
    collective_commercial_transactions(
        beopjungri_code,eupmyeondong_code,sigungu_code,sido_code,addr1,addr2,addr3,addr4,
        asset_type,contract_date,contract_year,unit_price,price,is_valid) AS
      (VALUES (NULL::text,NULL::text,NULL::text,NULL::text,'가도','나시','다읍','',
               'collective_shop',DATE '2025-05-01',2025,100.0,1000.0,TRUE))
    """

    def run(template, sido):
        sql = f"WITH {fake} " + template.format(sido_clause=cc._SIDO_FILTER)
        params = {"sido": sido, "p_start": date(2025, 1, 1), "p_end": date(2025, 12, 31)}
        return conn.execute(text(sql), params).mappings().all()

    for template in (cc.ROLLING_SQL, cc.ANNUAL_SQL):
        rows = run(template, "90")
        assert [(r["bcode8"], r["sigungu"], r["sido"]) for r in rows] == [("90110250", "90110", "90")]
        assert run(template, "91") == []
