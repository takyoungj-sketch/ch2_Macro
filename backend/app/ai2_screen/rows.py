"""AI2 거래 표본 조회·비식별화."""

from __future__ import annotations

import hashlib
import math
import random
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.built.transaction_scope import build_transaction_where

TRANSACTION_LIMIT = 2_000

_SELECT = """
    SELECT asset_type, deal_type, trade_year_label, contract_year, contract_month,
           contract_date, zone_type, building_use, building_scale, land_scale,
           age_bucket, price, gross_area, land_area, building_age, road_code,
           road_width_label, is_partial_ownership, partial_ownership_label
      FROM built_transactions
     WHERE {where}
     ORDER BY contract_date DESC NULLS LAST
"""

_FORBIDDEN_KEYS = frozenset(
    {
        "id",
        "addr1",
        "addr2",
        "addr3",
        "addr4",
        "addr5",
        "lot_number",
        "display_address",
        "road_name",
        "transaction_hash",
        "buyer_type",
        "seller_type",
        "recovered_lot",
        "building_key",
    }
)


def _finite(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return value
    return None


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def sanitize_row(row: dict[str, Any], row_no: int) -> dict[str, Any]:
    """허용된 분석 필드만 골라 모델용 공통 행으로 바꾼다."""
    data = {key: value for key, value in row.items() if key not in _FORBIDDEN_KEYS}
    out: dict[str, Any] = {
        "row_no": row_no,
        "period": _iso(data.get("contract_date"))
        or (
            f"{data.get('contract_year')}-{int(data['contract_month']):02d}"
            if data.get("contract_year") and data.get("contract_month")
            else data.get("trade_year_label")
        ),
        "asset_type": data.get("asset_type"),
        "price": _finite(data.get("price")),
        "price_unit": "만원",
        "area_sqm": _finite(data.get("gross_area")),
        "unit_price": None,
        "unit_price_unit": "만원/㎡",
        "transaction_type": data.get("deal_type"),
        "partial_ownership": bool(data.get("is_partial_ownership")),
        "features": {
            key: value
            for key, value in {
                "building_use": data.get("building_use"),
                "building_scale": _finite(data.get("building_scale")),
                "land_scale": _finite(data.get("land_scale")),
                "building_age": _finite(data.get("building_age")),
                "road_code": _finite(data.get("road_code")),
                "road_width": data.get("road_width_label"),
                "partial_ownership_label": data.get("partial_ownership_label"),
            }.items()
            if value is not None
        },
    }
    if out["price"] is not None and out["area_sqm"] not in (None, 0):
        out["unit_price"] = round(float(out["price"]) / float(out["area_sqm"]), 6)
    return out


def _iqr_filter(rows: list[dict[str, Any]], multiplier: float) -> list[dict[str, Any]]:
    values = sorted(
        float(row["price"]) / float(row["gross_area"])
        for row in rows
        if row.get("price") is not None
        and row.get("gross_area") not in (None, 0)
        and math.isfinite(float(row["price"]))
        and math.isfinite(float(row["gross_area"]))
    )
    if len(values) < 4:
        return rows
    q1 = values[(len(values) - 1) // 4]
    q3 = values[(3 * (len(values) - 1)) // 4]
    iqr = q3 - q1
    low, high = q1 - multiplier * iqr, q3 + multiplier * iqr
    return [
        row
        for row in rows
        if row.get("price") is None
        or row.get("gross_area") in (None, 0)
        or low <= float(row["price"]) / float(row["gross_area"]) <= high
    ]


def _sample(rows: list[dict[str, Any]], seed_text: str) -> tuple[list[dict[str, Any]], int]:
    total = len(rows)
    if total <= TRANSACTION_LIMIT:
        return rows, total
    seed = int(hashlib.sha256(seed_text.encode("utf-8")).hexdigest()[:16], 16)
    indices = sorted(random.Random(seed).sample(range(total), TRANSACTION_LIMIT))
    return [rows[index] for index in indices], total


def fetch_built_rows(
    db: Session,
    *,
    query_scope: dict[str, Any],
    seed_text: str,
) -> tuple[list[dict[str, Any]], int]:
    """화면 조회 조건의 built 행을 읽는다. 원본 식별자는 SELECT하지 않는다."""
    if not isinstance(query_scope, dict):
        return [], 0
    region_codes = [str(value) for value in query_scope.get("region_codes", []) if str(value).strip()]
    region_addrs = [str(value) for value in query_scope.get("region_addrs", []) if str(value).strip()]
    where, params = build_transaction_where(
        conn=db.connection(),
        asset_type=str(query_scope.get("asset_type") or "") or None,
        region_codes=region_codes,
        region_code_level=str(query_scope.get("region_code_level") or "") or None,
        region_addrs=region_addrs,
        contract_year_from=query_scope.get("contract_year_from"),
        contract_year_to=query_scope.get("contract_year_to"),
        as_of_month=str(query_scope.get("as_of_month") or "") or None,
        window_years=query_scope.get("window_years"),
        zone_types=[str(value) for value in query_scope.get("zone_types", [])],
        building_uses=[str(value) for value in query_scope.get("building_uses", [])],
        road_width_labels=[str(value) for value in query_scope.get("road_width_labels", [])],
        gross_area_min=query_scope.get("gross_area_min"),
        gross_area_max=query_scope.get("gross_area_max"),
        land_area_min=query_scope.get("land_area_min"),
        land_area_max=query_scope.get("land_area_max"),
        building_age_min=query_scope.get("building_age_min"),
        building_age_max=query_scope.get("building_age_max"),
        road_code_min=query_scope.get("road_code_min"),
        road_code_max=query_scope.get("road_code_max"),
    )
    rows = [dict(row) for row in db.execute(text(_SELECT.format(where=where)), params).mappings().all()]
    if bool(query_scope.get("exclude_outliers_iqr")):
        rows = _iqr_filter(rows, float(query_scope.get("outlier_iqr_multiplier") or 1.5))
    sampled, total = _sample(rows, seed_text)
    return [sanitize_row(row, index + 1) for index, row in enumerate(sampled)], total

