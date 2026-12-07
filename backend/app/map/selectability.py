"""법정동 경계가 조건 분석에 추가될 수 있는지 판정한다."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session


@dataclass(frozen=True)
class BeopjungriCodeInfo:
    active_codes: frozenset[str]
    active_ri_parent_prefixes: frozenset[str]


def _clean_codes(codes: Iterable[str]) -> list[str]:
    return sorted({str(code).strip() for code in codes if str(code).strip()})


def load_active_beopjungri_codes(db: Session, codes: Iterable[str]) -> set[str]:
    """paid.py의 법정동 활성 코드 검증과 같은 표·조건으로 조회한다."""
    normalized = _clean_codes(codes)
    if not normalized:
        return set()
    rows = db.execute(
        text(
            """
            SELECT btrim(cast(beopjungri_code AS text)) AS code
            FROM region_codes
            WHERE btrim(cast(beopjungri_code AS text)) = ANY(:codes)
              AND COALESCE(is_active, TRUE)
            """
        ),
        {"codes": normalized},
    ).fetchall()
    return {str(row._mapping["code"]).strip() for row in rows}


def load_beopjungri_code_info(
    db: Session,
    codes: Iterable[str],
) -> BeopjungriCodeInfo:
    """정확한 활성 코드와 활성 리 자식이 있는 8자리 부모를 한 번에 조회한다."""
    normalized = _clean_codes(codes)
    parent_prefixes = sorted(
        {code[:8] for code in normalized if len(code) == 10 and code.endswith("00")}
    )
    if not normalized:
        return BeopjungriCodeInfo(frozenset(), frozenset())

    rows = db.execute(
        text(
            """
            SELECT
                btrim(cast(beopjungri_code AS text)) AS code,
                LEFT(btrim(cast(beopjungri_code AS text)), 8) AS parent_prefix
            FROM region_codes
            WHERE COALESCE(is_active, TRUE)
              AND (
                btrim(cast(beopjungri_code AS text)) = ANY(:codes)
                OR (
                  length(btrim(cast(beopjungri_code AS text))) = 10
                  AND RIGHT(btrim(cast(beopjungri_code AS text)), 2) <> '00'
                  AND LEFT(btrim(cast(beopjungri_code AS text)), 8) = ANY(:parents)
                )
              )
            """
        ),
        {"codes": normalized, "parents": parent_prefixes or ["__none__"]},
    ).fetchall()
    exact = {str(row._mapping["code"]).strip() for row in rows if str(row._mapping["code"]).strip() in normalized}
    ri_parents = {
        str(row._mapping["parent_prefix"]).strip()
        for row in rows
        if str(row._mapping["parent_prefix"]).strip() in parent_prefixes
        and not str(row._mapping["code"]).strip().endswith("00")
    }
    return BeopjungriCodeInfo(frozenset(exact), frozenset(ri_parents))


def annotate_beopjungri_features(db: Session, feature_collection: dict) -> dict:
    """beopjungri 응답 feature에 선택 가능 여부와 유형을 붙인다."""
    features = feature_collection.get("features") or []
    codes = [
        str((feature.get("properties") or {}).get("ch2_code") or "").strip()
        for feature in features
    ]
    info = load_beopjungri_code_info(db, codes)
    for feature, code in zip(features, codes):
        props = feature.setdefault("properties", {})
        if len(code) == 10 and not code.endswith("00"):
            kind = "ri"
        elif len(code) == 10 and code.endswith("00") and code in info.active_codes:
            kind = "dong"
        elif len(code) == 10 and code.endswith("00") and code[:8] in info.active_ri_parent_prefixes:
            kind = "eupmyeon"
        else:
            kind = "unknown"
        props["ch2_selectable"] = code in info.active_codes
        props["ch2_kind"] = kind
    return feature_collection
