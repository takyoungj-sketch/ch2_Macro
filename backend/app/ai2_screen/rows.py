"""AI2 거래 표본 조회·비식별화."""

from __future__ import annotations

import hashlib
import math
import numbers
import random
from decimal import Decimal
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from app.built.transaction_scope import build_transaction_where
from app.regression_missing import _BLANK

from .fit import regression_rows

TRANSACTION_LIMIT = 2_000
# 거래별 예측·오차 열과 오차 순위표가 붙는 회귀 요청은 입력 토큰 상한 안에 들도록 덜 보낸다.
REGRESSION_TRANSACTION_LIMIT = 1_800

_SELECT = """
    SELECT id, asset_type, deal_type, trade_year_label, contract_year, contract_month,
           contract_date, zone_type, building_use, building_scale, land_scale,
           age_bucket, price, gross_area, land_area, building_age, road_code,
           road_width_label, is_partial_ownership, partial_ownership_label,
           addr1, addr2, addr3, addr4, addr5, lot_number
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


def _none_if_nonfinite(value: Any) -> Any:
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, numbers.Real) and not isinstance(value, numbers.Integral):
        return value if math.isfinite(value) else None
    return value


def _partial_ownership(value: Any) -> str | None:
    if value is not None and _none_if_nonfinite(value) is None:
        return None
    return "예" if bool(value) else "아니오"


def _finite(value: Any) -> Any:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal, str)):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if math.isfinite(number):
            return value if isinstance(value, int) else number
    return None


def _label(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _known_label(value: Any) -> str | None:
    """문자열 범주. 회귀가 미상으로 보는 빈칸 표식('NaN' 등)은 값으로 넘기지 않는다."""
    label = _label(value)
    return None if label is None or label.strip().lower() in _BLANK else label


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _price_text(price: int | float | None) -> str | None:
    if price is None:
        return None
    sign = "-" if price < 0 else ""
    eok, man = divmod(Decimal(str(abs(price))), 10_000)
    if not eok:
        return f"{sign}{man.normalize():,f}만원"
    return f"{sign}{eok:,f}억" + (f" {man.normalize():,f}만원" if man else "")


def whole_manwon(predicted: float | None) -> int | None:
    """모델에 보이는 예측금액은 만원 단위 정수다."""
    return None if predicted is None else round(predicted)


def _unit_price(price: float | None, area: float | None) -> float | None:
    if price is None or area in (None, 0):
        return None
    return _none_if_nonfinite(round(price / area, 6))


def sanitize_row(row: dict[str, Any], row_no: int) -> dict[str, Any]:
    """허용된 분석 필드만 골라 모델용 공통 행으로 바꾼다."""
    data = {key: _none_if_nonfinite(value) for key, value in row.items() if key not in _FORBIDDEN_KEYS}
    price = _finite(data.get("price"))
    gross_area = _finite(data.get("gross_area"))
    land_area = _finite(data.get("land_area"))
    errors = {}
    if "predicted" in row:  # 거래별 예측이 있는 회귀에만 있는 칸. 적합에서 빠진 행은 None이다.
        errors = {"predicted": _finite(data.get("predicted")), "error_pct": _finite(data.get("error_pct"))}
    return {
        "row_no": row_no,
        "period": _iso(data.get("contract_date"))
        or (
            f"{data.get('contract_year')}-{int(data['contract_month']):02d}"
            if data.get("contract_year") and data.get("contract_month")
            else data.get("trade_year_label")
        ),
        "asset_type": data.get("asset_type"),
        "price": price,
        "price_text": _price_text(price),
        "price_unit": "만원",
        "area_sqm": gross_area,
        "land_area": land_area,
        "unit_price": _unit_price(price, gross_area),
        "unit_price_land": _unit_price(price, land_area),
        "zone_type": _label(data.get("zone_type")),
        "assessed_land_price": _finite(data.get("assessed_land_price")),
        "fit": data.get("fit"),
        **errors,
        "unit_price_unit": "만원/㎡",
        "transaction_type": data.get("deal_type"),
        "partial_ownership": _partial_ownership(row.get("is_partial_ownership")),
        "features": {
            key: value
            for key, value in {
                "building_use": _label(data.get("building_use")),
                "structure_group": _known_label(data.get("structure_group")),
                "building_scale": _finite(data.get("building_scale")),
                "land_scale": _finite(data.get("land_scale")),
                "building_age": _finite(data.get("building_age")),
                "road_code": _finite(data.get("road_code")),
                "road_width": _label(data.get("road_width_label")),
                "partial_ownership_label": _label(data.get("partial_ownership_label")),
            }.items()
            if value is not None
        },
    }


def _iqr_filter(rows: list[dict[str, Any]], multiplier: float) -> list[dict[str, Any]]:
    # 회귀 엔진과 같은 price 기준 pandas quantile·경계·적용 순서를 사용한다.
    import pandas as pd

    from app.built.regression.engine import _iqr_filter as engine_iqr_filter

    frame = pd.DataFrame(rows)
    if "price" not in frame.columns:
        return rows
    filtered = engine_iqr_filter(frame, "price", multiplier)
    return filtered.to_dict(orient="records")


def _sample(
    rows: list[dict[str, Any]], seed_text: str, limit: int = TRANSACTION_LIMIT
) -> tuple[list[dict[str, Any]], int]:
    total = len(rows)
    if total <= limit:
        return rows, total
    seed = int(hashlib.sha256(seed_text.encode("utf-8")).hexdigest()[:16], 16)
    indices = sorted(random.Random(seed).sample(range(total), limit))
    return [rows[index] for index in indices], total


def _row_lookup(row: dict[str, Any]) -> dict[str, Any]:
    partial_ownership = _partial_ownership(row.get("is_partial_ownership"))
    row = {key: _none_if_nonfinite(value) for key, value in row.items()}
    region = " ".join(
        str(row.get(key)).strip()
        for key in ("addr2", "addr3", "addr4")
        if row.get(key) not in (None, "")
    )
    return {
        "contract_date": _iso(row.get("contract_date")),
        "price": _finite(row.get("price")),
        "gross_area": _finite(row.get("gross_area")),
        "land_area": _finite(row.get("land_area")),
        "building_age": _finite(row.get("building_age")),
        "assessed_land_price": _finite(row.get("assessed_land_price")),
        "unit_price_gross": _unit_price(_finite(row.get("price")), _finite(row.get("gross_area"))),
        "unit_price_land": _unit_price(_finite(row.get("price")), _finite(row.get("land_area"))),
        "building_use": _label(row.get("building_use")),
        "transaction_type": row.get("deal_type"),
        "region": region or None,
        "lot_number": str(row.get("lot_number")).strip() if row.get("lot_number") not in (None, "") else None,
        "partial_ownership": partial_ownership,
    }


def model_row_lookup(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Verification reads the same transaction values and precision as the model CSV."""
    return {
        row["row_no"]: {
            "contract_date": row.get("period"),
            "price": row.get("price"),
            "gross_area": row.get("area_sqm"),
            "land_area": row.get("land_area"),
            "unit_price_gross": row.get("unit_price"),
            "unit_price_land": row.get("unit_price_land"),
            "assessed_land_price": row.get("assessed_land_price"),
            "building_age": (row.get("features") or {}).get("building_age"),
            **{key: row[key] for key in ("predicted", "error_pct") if key in row},
        }
        for row in rows
    }


# (제목, 큰 값이 먼저 오는 정렬 값, 건수)
_ERROR_TABLES = (
    ("절대오차 큰 순", lambda error: error.abs(), 20),
    ("과소평가(오차율 양수) 큰 순", lambda error: error[error > 0], 10),
    ("과대평가(오차율 음수) 큰 순", lambda error: -error[error < 0], 10),
    ("절대오차 작은 순", lambda error: -error.abs(), 10),
)


# 「절대오차 작은 순」 표에 실린 거래 중 이 값 이상이면 회귀식이 그 거래에 맞춰진 거래(레버리지 1)로 적는다.
EXACT_LEVERAGE = 0.999


def error_tables(
    fitted: Any, id_to_row_no: dict[int, int]
) -> tuple[str, dict[int, dict[str, Any]], list[float]]:
    """추출 전 적합 표본 전체에서 정렬한 오차 표, 표에는 있지만 거래 행에는 없는 거래의 대조 값,
    그리고 표 글에만 있는 숫자(레버리지 1 건수). 대조 값의 번호는 거래 행 번호와 겹치지 않게 음수로 매긴다.
    """
    lines = [
        f"거래별 오차 표(기본 회귀 적합 표본 {len(fitted)}건 전체에서 정렬). "
        "오차율(%) = (거래금액 - 예측금액) / 거래금액 × 100. 양수 = 과소평가, 음수 = 과대평가."
    ]
    outside: dict[int, dict[str, Any]] = {}
    numbers: list[float] = []
    for title, sort_key, limit in _ERROR_TABLES:
        # 같은 값이면 같은 순위, 놓는 순서는 거래 목록 순서. 행렬 계산의 끝자리 잡음으로 동점이 갈리지 않게 맞춘다.
        size = sort_key(fitted["error_raw"].dropna().round(9))
        ranks = size.rank(method="min", ascending=False).sort_values(kind="stable").head(limit)
        lines.append(f"[{title}, {limit}건까지]")
        if ranks.empty:
            lines.append("없음")
            continue
        lines.append("순위|row_no|계약일|거래금액|예측금액|오차율(%)|연면적(㎡)|건축물용도")
        for index, rank in ranks.items():
            row = fitted.loc[index]
            identifier = int(row["transaction_id"])
            date = row["diag_contract_date"]
            date = _iso(date) if date == date and date is not None else str(row["contract_year"])
            price, gross_area = _finite(float(row["price"])), _finite(float(row["gross_area"]))
            predicted = _finite(float(row["predicted"]))
            error = float(row["error_pct"])
            row_no = id_to_row_no.get(identifier)
            if row_no is None:
                outside[identifier] = {
                    "contract_date": date, "price": price, "gross_area": gross_area,
                    "predicted": predicted, "error_pct": error,
                }
            values = (
                int(rank), "추출 밖" if row_no is None else row_no, date, _price_text(price),
                _price_text(whole_manwon(predicted)), error, gross_area, _label(row.get("building_use")),
            )
            lines.append("|".join("" if value is None else str(value).replace("|", " ") for value in values))
        if title == "절대오차 작은 순" and "leverage" in fitted:
            exact = [index for index in ranks.index if fitted.at[index, "leverage"] >= EXACT_LEVERAGE]
            if exact:
                labels = [
                    str(id_to_row_no.get(int(fitted.at[index, "transaction_id"]), "추출 밖")) for index in exact
                ]
                lines.append(
                    f"이 표에서 레버리지 1(0.999 이상)인 거래 {len(exact)}건(row_no {', '.join(labels)}): "
                    "그 거래를 빼면 추정할 수 없는 계수가 있어 회귀식이 그 거래에 맞춰짐"
                )
                numbers.append(float(len(exact)))
    return "\n".join(lines), {-number: row for number, row in enumerate(outside.values(), start=1)}, numbers


def fetch_built_rows_with_lookup(
    db: Session,
    *,
    query_scope: dict[str, Any],
    seed_text: str,
) -> tuple[list[dict[str, Any]], int, dict[int, dict[str, Any]]]:
    """화면 조회 조건의 built 행을 읽는다. 원장 id는 모델 행에 넣지 않는다."""
    rows, total, lookup, _ = fetch_built_rows_with_ids(db, query_scope=query_scope, seed_text=seed_text)
    return rows, total, lookup


def fetch_built_rows_with_ids(
    db: Session,
    *,
    query_scope: dict[str, Any],
    seed_text: str,
    notes: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], int, dict[int, dict[str, Any]], dict[int, int]]:
    """위와 같고, 서버 안에서만 쓰는 원장 id -> row_no 대응을 함께 돌려준다. `notes`는 fit.regression_rows 참고."""
    if not isinstance(query_scope, dict):
        return [], 0, {}, {}
    if query_scope.get("regression") is not None:
        connection = db.connection() if callable(getattr(db, "connection", None)) else db
        rows = regression_rows(connection, query_scope["regression"], notes)
        sampled, total = _sample(rows, seed_text, REGRESSION_TRANSACTION_LIMIT)
        extras = {}
        if sampled:
            statement = text(
                "SELECT id, contract_year, contract_month, building_scale, land_scale,"
                " age_bucket, partial_ownership_label, lot_number FROM built_transactions WHERE id IN :ids"
            ).bindparams(bindparam("ids", expanding=True))
            ids = [row["transaction_id"] for row in sampled]
            extras = {row["id"]: row for row in connection.execute(statement, {"ids": ids}).mappings()}
        for row in sampled:
            row.update(extras.get(row["transaction_id"], {}))
            row["contract_date"] = row.get("diag_contract_date")
            row["deal_type"] = row.get("diag_deal_type")
        return _with_lookup(sampled, total)
    region_codes = [str(value) for value in query_scope.get("region_codes", []) if str(value).strip()]
    region_addrs = [str(value) for value in query_scope.get("region_addrs", []) if str(value).strip()]
    connection = db.connection() if callable(getattr(db, "connection", None)) else db
    where, params = build_transaction_where(
        conn=connection,
        asset_type=str(query_scope.get("asset_type") or "") or None,
        addr1=str(query_scope.get("addr1") or "") or None,
        addr2=str(query_scope.get("addr2") or "") or None,
        addr3=str(query_scope.get("addr3") or "") or None,
        addr3_list=[str(value) for value in query_scope.get("addr3_list", [])],
        addr4_list=[str(value) for value in query_scope.get("addr4_list", [])],
        ri_pick=[str(value) for value in query_scope.get("ri_pick", [])],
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
    from app.built.filters import apply_direct_trade_filter
    from app.built.partial_ownership import apply_partial_ownership_filter

    # 회귀 화면의 기본 지분 제외·선택적 직거래 제외를 같은 WHERE에 적용한다.
    clauses = [where]
    apply_partial_ownership_filter(
        clauses,
        include_partial=bool(query_scope.get("include_partial", False)),
    )
    apply_direct_trade_filter(
        clauses,
        exclude=bool(query_scope.get("exclude_direct_trades", False)),
    )
    where = " AND ".join(clauses)
    rows = [dict(row) for row in db.execute(text(_SELECT.format(where=where)), params).mappings().all()]
    if bool(query_scope.get("exclude_outliers_iqr")):
        rows = _iqr_filter(rows, float(query_scope.get("outlier_iqr_multiplier") or 1.5))
    sampled, total = _sample(rows, seed_text, TRANSACTION_LIMIT)
    return _with_lookup(sampled, total)


def _with_lookup(sampled: list[dict[str, Any]], total: int):
    sanitized: list[dict[str, Any]] = []
    lookup: dict[int, dict[str, Any]] = {}
    ids: dict[int, int] = {}
    for index, row in enumerate(sampled, start=1):
        sanitized.append(sanitize_row(row, index))
        lookup[index] = _row_lookup(row)
        identifier = row.get("transaction_id", row.get("id"))
        if isinstance(identifier, numbers.Integral) and not isinstance(identifier, bool):
            ids[int(identifier)] = index
    return sanitized, total, lookup, ids


def fetch_built_rows(
    db: Session,
    *,
    query_scope: dict[str, Any],
    seed_text: str,
) -> tuple[list[dict[str, Any]], int]:
    rows, total, _ = fetch_built_rows_with_lookup(db, query_scope=query_scope, seed_text=seed_text)
    return rows, total

