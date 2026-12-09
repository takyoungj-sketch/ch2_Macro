"""용도군(7분류) 유일 정의 — IMP-016.

토지 매트릭스 행 축을 용도지역 대신 용도군으로 묶을 때 쓴다.
- 원장 `land_transactions_resolved.zone_type_resolved` 의 약칭을 군으로 바꾼다.
- 표에 없는 값·빈 값·NULL 은 전부 `other`(기타)로 간다.
- 프런트는 이 표를 복제하지 않는다. 순서·라벨·구성은 응답 `zone_groups` 로 내려 준다.

기존 묶음(`land_lab`, `built/similarity` 등)과는 무관하다.
"""

from __future__ import annotations

from typing import Literal, Optional

RowAxis = Literal["zone", "zone_group"]

OTHER_KEY = "other"

# (키, 라벨, 포함 약칭). 순서 = 화면 행 순서.
# `자보`는 지금 원장에 0건이다(원천 '자연환경보전'이 정제 때 '기타'로 들어가는 기존 문제).
# 정제가 고쳐지면 자동으로 농림·보전에 들어오도록 표에 둔다.
ZONE_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("residential", "주거", ("1전", "2전", "1주", "2주", "3주", "준주")),
    ("commercial", "상업", ("중상", "일상", "근상", "유상")),
    ("industrial", "공업", ("전공", "일공", "준공")),
    ("dev_mgmt", "개발관리", ("자녹", "계관")),
    ("production", "생산", ("생녹", "생관")),
    ("agri_conserve", "농림·보전", ("보녹", "보관", "자보", "농림", "개제")),
    (OTHER_KEY, "기타", ("기타",)),
)

ZONE_GROUP_LABEL_BY_KEY: dict[str, str] = {k: lab for k, lab, _ in ZONE_GROUPS}
ZONE_GROUP_KEY_BY_LABEL: dict[str, str] = {lab: k for k, lab, _ in ZONE_GROUPS}
ZONE_GROUP_ORDER: tuple[str, ...] = tuple(k for k, _, _ in ZONE_GROUPS)

# 약칭 → 군 키. `기타`는 표에 적어 두되 ELSE 로도 같은 군에 간다.
_KEY_BY_ZONE: dict[str, str] = {
    z: k for k, _, zones in ZONE_GROUPS for z in zones if k != OTHER_KEY
}


def is_zone_group(row_axis: Optional[str]) -> bool:
    return (row_axis or "zone").strip().lower() == "zone_group"


def normalize_row_axis(row_axis: Optional[str]) -> Optional[str]:
    """요청 값 → None(용도지역, 기본) 또는 'zone_group'. 기본값은 응답·캐시 키에 남기지 않는다."""
    return "zone_group" if is_zone_group(row_axis) else None


def zone_group_key(zone: Optional[str]) -> str:
    """원장 약칭 하나 → 군 키."""
    return _KEY_BY_ZONE.get((zone or "").strip(), OTHER_KEY)


def zone_group_label(key: str) -> str:
    return ZONE_GROUP_LABEL_BY_KEY.get(key, key)


def normalize_zone_group_key(raw: Optional[str]) -> str:
    """매트릭스 칸 요청의 행 값(라벨 또는 키) → 군 키. 모르는 값·빈 값은 기타."""
    t = (raw or "").strip()
    if t in ZONE_GROUP_LABEL_BY_KEY:
        return t
    return ZONE_GROUP_KEY_BY_LABEL.get(t, OTHER_KEY)


def zone_group_sql(column: str) -> str:
    """원장 약칭 열 → 군 키 SQL 식. 상수만 넣으므로 바인딩이 필요 없다."""
    whens = []
    for key, _, zones in ZONE_GROUPS:
        if key == OTHER_KEY:
            continue
        in_list = ", ".join("'" + z.replace("'", "''") + "'" for z in zones)
        whens.append(f"WHEN BTRIM({column}::text) IN ({in_list}) THEN '{key}'")
    return "(CASE " + " ".join(whens) + f" ELSE '{OTHER_KEY}' END)"


def zone_groups_payload() -> list[dict]:
    """응답 `zone_groups`: 순서·라벨·포함 약칭."""
    return [
        {"key": k, "label": lab, "zones": list(zones)} for k, lab, zones in ZONE_GROUPS
    ]


def composition_label(zone: Optional[str]) -> str:
    """구성 건수의 용도지역 키. 빈 값은 '미지정'."""
    return (zone or "").strip() or "미지정"
