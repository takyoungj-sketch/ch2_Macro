"""D-051 속성 보강 노출 — 동의 문장 · 표시=필터.

원장 zone_type 은 UPDATE 하지 않는다. 조인은 wrap_tx_enrichment(enrich=True).
"""

from __future__ import annotations

NOTICE: tuple[str, ...] = (
    "실거래 원장과 건축물대장을 가능한 거래에 상시 결합합니다. 구조·사용승인연도·용도지역·공시지가 등은 원장 값이 있으면 원장을 우선하고, 없으면 계약연도 기준 대장 값을 사용합니다.",
    "용도지역·연식 등 비어 있던 항목을 건축물대장으로 채우므로, 같은 조건이라도 표본 수와 결과가 일부 달라질 수 있습니다.",
    "모든 거래를 완벽하게 맞추기는 어려울 수 있습니다. 연결되지 않은 건은 실거래 원장 값을 그대로 보여 주고, 없는 값은 임의로 채우지 않고 결측으로 보여 줍니다.",
)
MATCH_RATE = "선택한 범위의 변수별 충족률을 표시합니다."

LIST_BADGE = "건축물대장 확인"
MATCH_TIERS_CONFIRMED = frozenset({"A1", "A2"})
MATCH_RULE_LABELS: dict[str, str] = {
    "gross_exact": "법정동·연면적 일치",
    "gross_exact_land_tiebreak": "법정동·연면적 일치, 대지면적으로 동률 해소",
}


def split_zone_filter(
    *,
    enrich: bool,
    zone_types: list[str] | None,
) -> tuple[list[str] | None, list[str] | None]:
    """표시=필터: enrich 켜면 용도지역은 조인 뒤 표시값으로 거른다."""
    zones = [z for z in (zone_types or []) if str(z).strip()] or None
    if enrich:
        return None, zones
    return zones, None


def is_confirmed_match(tier: str | None) -> bool:
    t = (tier or "").strip()
    return t in MATCH_TIERS_CONFIRMED


def match_rule_label(rule: str | None) -> str | None:
    raw = (rule or "").strip()
    if not raw:
        return None
    return MATCH_RULE_LABELS.get(raw, raw)
