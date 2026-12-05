"""대상물건 특성과 유효 후보 값의 가중 Gower 거리."""

from collections import Counter
from math import floor, isfinite, log

from app.built.enrichment_join import canonical_zone_label
from app.built.regression.age_backfill import APPROVE_YEAR_MAX, APPROVE_YEAR_MIN
from app.built.similarity.constants import (
    AREA_RATIO,
    CAPS,
    COVERAGE_MIN,
    DEFAULT_WEIGHTS,
    ENGINE_VERSION,
    ROAD_GRADES,
    STRUCTURE_CODES,
    STRUCTURE_GROUPS,
    SUBJECT_FIELDS,
    USE_GROUPS,
    WEIGHT_LEVELS,
    ZONE_CATEGORIES,
)
from app.built.similarity.schemas import (
    SimilarityFilterResult,
    SimilarityItem,
    SimilarityRequest,
    SimilarityResponse,
    SimilarityRow,
    clean_label,
)

_GROUP_ORDER = {"normal": 0, "low_coverage": 1, "excluded": 2}
_FILTER_VARIABLES = {"same_zone": "zone", "land_ratio": "land_area", "gross_ratio": "gross_area"}
_LOG_CAPS = {key: log(CAPS[key]) for key in ("land_area", "gross_area", "land_price")}
_ROAD_SPAN = max(ROAD_GRADES.values()) - min(ROAD_GRADES.values())
_USE_GROUP_BY_LABEL = {label: i for i, group in enumerate(USE_GROUPS) for label in group}
_STRUCTURE_GROUP_BY_LABEL = {
    label: i for i, group in enumerate(STRUCTURE_GROUPS) for label in group
}


def candidate_age(row: SimilarityRow) -> tuple[float | None, bool]:
    if row.building_age is not None and isfinite(row.building_age):
        return row.building_age, False
    approve, contract = row.approve_year, row.contract_year
    if approve is not None and contract is not None and (
        APPROVE_YEAR_MIN <= approve <= APPROVE_YEAR_MAX and approve <= contract
    ):
        return float(contract - approve), True
    return None, False


def _positive(value: float | None) -> float | None:
    return value if value is not None and isfinite(value) and value > 0 else None


def _candidate_values(row: SimilarityRow, age: float | None) -> dict:
    zone = clean_label(row.zone_type)
    structure = clean_label(row.structure_group)
    return {
        "land_area": _positive(row.land_area),
        "gross_area": _positive(row.gross_area),
        "land_price": _positive(row.assessed_land_price),
        "age": age,
        "zone": canonical_zone_label([zone]) if zone is not None else None,
        "road_grade": ROAD_GRADES.get(clean_label(row.road_width_label)),
        "use": clean_label(row.building_use),
        "structure": structure if structure in STRUCTURE_CODES else None,
        "road_name": clean_label(row.road_name),
    }


def _zone_group(label: str) -> str | None:
    return next((group for group, keyword in ZONE_CATEGORIES.items() if keyword in label), None)


def _same_group(first, second) -> float:
    return 0.5 if first is not None and first == second else 1.0


def _distance(key: str, subject, candidate) -> float:
    if subject == candidate:
        return 0.0
    if key in _LOG_CAPS:
        ratio = subject / candidate
        # An unrepresentable ratio is beyond the distance cap.
        return min(abs(log(ratio)) / _LOG_CAPS[key], 1.0) if ratio > 0 else 1.0
    if key == "age":
        return min(abs(subject - candidate) / CAPS["age_years"], 1.0)
    if key == "road_grade":
        return abs(subject - candidate) / _ROAD_SPAN
    if key == "zone":
        return _same_group(_zone_group(subject), _zone_group(candidate))
    if key == "use":
        return _same_group(_USE_GROUP_BY_LABEL.get(subject), _USE_GROUP_BY_LABEL.get(candidate))
    if key == "structure":
        return _same_group(
            _STRUCTURE_GROUP_BY_LABEL.get(subject), _STRUCTURE_GROUP_BY_LABEL.get(candidate)
        )
    return 1.0


def _filter_results(request: SimilarityRequest, subject: dict) -> dict[str, SimilarityFilterResult]:
    results = {}
    for key, enabled in request.filters:
        if not enabled:
            results[key] = SimilarityFilterResult(requested=False, applied=False, reason="user_off")
        elif key in _FILTER_VARIABLES and _FILTER_VARIABLES[key] not in subject:
            results[key] = SimilarityFilterResult(requested=True, applied=False, reason="not_input")
        else:
            results[key] = SimilarityFilterResult(requested=True, applied=True, reason=None)
    return results


def _exclusion_reasons(row, candidate, subject, filters) -> list[str]:
    reasons = []
    if filters["same_zone"].applied and candidate["zone"] != subject["zone"]:
        reasons.append("용도지역 없음" if candidate["zone"] is None else "용도지역 불일치")
    for condition, label in (("land_ratio", "대지"), ("gross_ratio", "연면적")):
        if not filters[condition].applied:
            continue
        field = _FILTER_VARIABLES[condition]
        value = candidate[field]
        if value is None:
            reasons.append(f"{label} 없음")
        elif not AREA_RATIO[0] <= value / subject[field] <= AREA_RATIO[1]:
            reasons.append(f"{label} 면적비 범위 밖")
    if filters["exclude_partial"].applied and row.is_partial_ownership is True:
        reasons.append("지분거래")
    return reasons


def _display_weights(weights: dict) -> dict[str, float]:
    # Allocate rounding remainders in order so the displayed units total 10,000.
    half_units = {key: int(weight * 2) for key, weight in weights.items()}
    total = sum(half_units.values())
    displayed = {key: divmod(units * 10_000, total) for key, units in half_units.items()}
    missing = 10_000 - sum(units for units, _ in displayed.values())
    rounded_up = set(sorted(displayed, key=lambda key: -displayed[key][1])[:missing])
    return {key: (units + (key in rounded_up)) / 10_000 for key, (units, _) in displayed.items()}


def rank_similarity(request: SimilarityRequest) -> SimilarityResponse:
    subject = {
        key: value
        for key, field in SUBJECT_FIELDS.items()
        if (value := getattr(request.subject, field)) is not None
    }
    if "road_grade" in subject:
        subject["road_grade"] = ROAD_GRADES[subject["road_grade"]]
    weights = {key: getattr(request.weights, key) for key in subject}
    total_weight = sum(weights.values())
    filters = _filter_results(request, subject)
    counts = Counter()
    items = []
    for row in request.rows:
        age, from_ledger = candidate_age(row)
        candidate = _candidate_values(row, age)
        distances = {
            key: _distance(key, value, candidate[key])
            for key, value in subject.items()
            if candidate[key] is not None
        }
        comparable_weight = sum(weights[key] for key in distances)
        coverage = comparable_weight / total_weight
        score = None
        if comparable_weight:
            distance = sum(weights[key] * value for key, value in distances.items())
            score = floor(100 * (1 - distance / comparable_weight) + 0.5)

        reasons = _exclusion_reasons(row, candidate, subject, filters)
        if reasons:
            group = "excluded"
        elif coverage < COVERAGE_MIN:
            group = "low_coverage"
            reasons = ["정보 부족"]
        else:
            group = "normal"
        counts[group] += 1
        counts["unlinked_candidates"] += not (row.match_tier or "").strip()
        items.append(SimilarityItem(
            id=row.id, group=group, similarity=score, coverage=coverage, reasons=reasons,
            age=age, age_from_ledger=from_ledger, distances=distances,
        ))

    items.sort(key=lambda item: (
        _GROUP_ORDER[item.group],
        -item.similarity if item.similarity is not None else 1,
        -item.coverage,
    ))
    return SimilarityResponse(
        engine_version=ENGINE_VERSION,
        params={
            "caps": CAPS, "area_ratio": AREA_RATIO, "coverage_min": COVERAGE_MIN,
            "default_weights": DEFAULT_WEIGHTS, "weight_levels": WEIGHT_LEVELS,
            "road_grades": ROAD_GRADES, "use_groups": USE_GROUPS,
            "structure_codes": STRUCTURE_CODES, "structure_groups": STRUCTURE_GROUPS,
            "zone_categories": ZONE_CATEGORIES,
        },
        variables_used=list(subject),
        weights_requested=weights,
        weights_applied=_display_weights(weights),
        weights_customized=any(weights[key] != DEFAULT_WEIGHTS[key] for key in weights),
        weights_ignored=[key for key in SUBJECT_FIELDS
                         if key in request.weights.model_fields_set and key not in subject],
        filters_applied=filters,
        counts={key: counts[key] for key in (*_GROUP_ORDER, "unlinked_candidates")},
        items=items,
    )
