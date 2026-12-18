"""IMP-036 — 토지 칸 거래 목록 SQL이 칸 행을 먼저 확정(MATERIALIZED)하고, 결과는 옛 모양과 같다."""
from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.routers import paid
from app.schemas import MatrixYearlyRequest


class _NoRows:
    def fetchall(self):
        return []


def _body(**kw):
    base = dict(region_codes=["4380025028"], zone_type="자녹", land_category="전")
    base.update(kw)
    return MatrixYearlyRequest(**base)


def _capture_sql(monkeypatch, *, trait_enrich: bool, row_axis=None):
    seen = {}
    monkeypatch.setattr(paid, "_matrix_cell_merged_where", lambda body, db: ("lt.is_valid = TRUE", {"p": 1}))

    def fake(db, sql, params):
        seen["sql"], seen["params"] = sql, params
        return _NoRows()

    monkeypatch.setattr(paid, "_paid_execute", fake)
    body = _body() if row_axis is None else _body(row_axis=row_axis)
    with pytest.raises(HTTPException) as e:
        paid._fetch_matrix_cell_filtered_transactions(body, None, trait_enrich=trait_enrich)
    assert e.value.status_code == 404
    return seen


@pytest.mark.parametrize("trait", [False, True])
def test_sql_shape_materialized_cell_then_joins(monkeypatch, trait):
    seen = _capture_sql(monkeypatch, trait_enrich=trait)
    sql = " ".join(seen["sql"].split())
    assert sql.startswith("WITH cell AS MATERIALIZED (")
    # 칸 조건은 CTE 안에서만, 바깥은 cell 위에 지역 이름 조인
    assert "FROM land_transactions_resolved lt WHERE lt.is_valid = TRUE ) SELECT" in sql
    assert "FROM cell lt" in sql
    assert sql.count("WHERE lt.is_valid") == 1
    assert "INNER JOIN region_codes rc" in sql
    assert sql.rstrip().endswith("ORDER BY lt.contract_year ASC, lt.contract_month ASC, lt.id ASC")
    assert ("LEFT JOIN land_transaction_trait_link tl" in sql) == trait
    assert seen["params"] == {"p": 1}


def test_sql_cell_exposes_every_outer_column(monkeypatch):
    seen = _capture_sql(monkeypatch, trait_enrich=True)
    head = seen["sql"].split("FROM land_transactions_resolved lt", 1)[0]
    for col in ("id", "contract_year", "contract_month", "contract_date", "is_partial_ownership", "beopjungri_code",
                "lot_display", "land_category_resolved", "zone_type_resolved", "partial_ownership_label", "deal_type",
                "area_sqm", "total_price_10k", "unit_price_per_sqm", "road_condition", "transaction_hash"):
        assert f"lt.{col}" in head, col


# ---- DB 시험: 작은 칸에서 옛 모양(칸 조건을 바깥 WHERE에 둔 SQL)과 결과가 같다 ----
@pytest.fixture()
def db():
    try:
        from app.db import SessionLocal

        s = SessionLocal()
        s.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("land DB not configured")
    try:
        yield s
    finally:
        s.close()


def _old_shape(sql: str) -> str:
    """새 SQL을 옛 모양으로 되돌린다(CTE 안의 WHERE를 바깥으로)."""
    t = " ".join(sql.split())
    head, rest = t.split("WITH cell AS MATERIALIZED ( SELECT ", 1)
    cte, outer = rest.split(" ) SELECT ", 1)
    where = cte.split(" WHERE ", 1)[1]
    outer = outer.replace("FROM cell lt", "FROM land_transactions_resolved lt")
    body, order = outer.rsplit(" ORDER BY ", 1)
    return f"SELECT {body} WHERE {where} ORDER BY {order}"


@pytest.mark.parametrize("trait", [False, True])
def test_small_cells_same_rows_as_old_shape(db, monkeypatch, trait):
    from app.land_trait_link import table_ready

    if trait and not table_ready(db):
        pytest.skip("trait link table missing")
    top = db.execute(text(
        "SELECT zone_type_resolved, land_category_resolved, count(*) c FROM land_transactions_resolved "
        "WHERE beopjungri_code = '4380025028' AND is_valid AND NOT is_cancelled AND unit_price_per_sqm IS NOT NULL "
        "AND zone_type_resolved IS NOT NULL AND land_category_resolved IS NOT NULL "
        "GROUP BY 1, 2 ORDER BY c DESC LIMIT 3")).all()
    if not top:
        pytest.skip("no small cells")
    from app.ledger_region_sql import execute_expanding

    orig = paid._paid_execute
    for z, l, _ in top:
        body = _body(zone_type=str(z).strip(), land_category=str(l).strip())
        got = {}

        def spy(d, sql, params):
            got["sql"], got["params"] = sql, dict(params)
            return orig(d, sql, params)

        monkeypatch.setattr(paid, "_paid_execute", spy)
        new_rows = paid._fetch_matrix_cell_filtered_transactions(body, db, trait_enrich=trait)
        old_sql = _old_shape(got["sql"])
        assert "MATERIALIZED" not in old_sql
        old_raw = execute_expanding(db, old_sql, dict(got["params"])).fetchall()
        assert len(old_raw) >= len(new_rows) > 0
        # 새 목록은 단가 없는 행을 거르고 최신순으로 다시 정렬한다. 같은 id 집합·같은 열 값이어야 한다.
        old_by_id = {int(r._mapping["id"]): r._mapping for r in old_raw}
        assert {c["id"] for c in new_rows} <= set(old_by_id)
        for c in new_rows:
            m = old_by_id[c["id"]]
            assert c["beopjungri_code"] == str(m["beopjungri_code"]).strip()
            assert c["total_price_10k"] == float(m["total_price_10k"])
            assert c["unit_price_per_sqm"] == float(m["unit_price_per_sqm"])
            assert (c["beopjungri_name"] or "") == (m["beopjungri_name"] or "").strip()
            assert (c["sigungu_name"] or "") == (m["sigungu_name"] or "").strip()
        assert [c["id"] for c in new_rows] == sorted((c["id"] for c in new_rows), key=lambda i: (
            -next(x for x in new_rows if x["id"] == i)["contract_year"], -next(x for x in new_rows if x["id"] == i)["contract_month"], -i))
