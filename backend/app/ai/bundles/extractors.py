"""Reasoning Bundle — facts JSON → AiDiagnosticPack."""

from __future__ import annotations

from typing import Any

from app.ai.bundles.registry import resolve_bundle_id
from app.ai.knowledge.caveats import fire_caveats
from app.ai.prediction_narrative import prediction_diagnostics_from_facts
from app.ai.schemas import AiContext, AiDiagnosticPack, AnalysisExplain
from app.ai.trend_narrative import trend_diagnostics_from_facts


def _primary_level(facts: dict[str, Any]) -> dict[str, Any]:
    primary = facts.get("primary")
    if isinstance(primary, dict):
        return primary
    return facts


def _coef_display(c: dict[str, Any]) -> tuple[str, Any, Any]:
    name = str(c.get("name") or c.get("label") or "?")
    est = c.get("estimate", c.get("coef"))
    p = c.get("p_value", c.get("p"))
    return name, est, p


def _fmt_p(p: Any) -> str:
    if p is None:
        return "—"
    try:
        fp = float(p)
        return "<0.001" if fp < 0.001 else f"{fp:.4f}"
    except (TypeError, ValueError):
        return str(p)


def _fmt_num(x: Any, digits: int = 3) -> str:
    if x is None:
        return "—"
    try:
        return f"{float(x):.{digits}f}"
    except (TypeError, ValueError):
        return str(x)


def _normalize_coeff(c: dict[str, Any]) -> dict[str, Any]:
    out = dict(c)
    if out.get("estimate") is None and out.get("coef") is not None:
        out["estimate"] = out["coef"]
    if out.get("p_value") is None and out.get("p") is not None:
        out["p_value"] = out["p"]
    name = str(out.get("name") or out.get("label") or "?")
    out["name"] = name
    return out


def _normalize_coefficients(coeffs: list[Any]) -> list[dict[str, Any]]:
    return [_normalize_coeff(c) for c in coeffs if isinstance(c, dict)]


def build_regression_diagnostic(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    primary = _primary_level(facts)
    n = primary.get("n")
    adj = primary.get("adj_r_squared") or primary.get("adj_r2")
    mape = primary.get("mape") or facts.get("mape")
    cv_mape = primary.get("cv_mape") or facts.get("cv_mape")
    cv_fitness = primary.get("cv_fitness") or facts.get("cv_fitness")
    if cv_fitness is None and (cv_mape is not None or mape is not None):
        from app.recommendation.cv_fitness import lookup_cv_fitness

        tier = lookup_cv_fitness(float(cv_mape if cv_mape is not None else mape))
        cv_fitness = tier.model_dump()
    raw_coeffs = primary.get("coefficients") or []
    coeffs = _normalize_coefficients(raw_coeffs)
    vif = primary.get("vif") or facts.get("vif") or []
    vif_warn = primary.get("vif_warning") or facts.get("vif_warning")
    corrs = facts.get("correlations") or []
    warnings = list(facts.get("warnings") or primary.get("warnings") or [])
    if vif_warn and vif_warn not in warnings:
        warnings.append(vif_warn)

    coeff_lines = []
    for c in coeffs[:12]:
        if not isinstance(c, dict):
            continue
        name, est, p = _coef_display(c)
        coeff_lines.append(f"{name}: estimate={_fmt_num(est)}, p={_fmt_p(p)}")

    summary = []
    if n is not None:
        summary.append(f"표본 n={n}")
    if adj is not None:
        summary.append(f"Adj R²={_fmt_num(adj)}")
    if mape is not None:
        summary.append(f"MAPE={_fmt_num(mape, 1)}%")
        if isinstance(cv_fitness, dict) and cv_fitness.get("label_ko"):
            summary.append(f"오차해석={cv_fitness['label_ko']}")
    if cv_mape is not None:
        summary.append(f"CV-MAPE={_fmt_num(cv_mape, 1)}%")
    macro = primary.get("macro_diagnosis") or facts.get("macro_diagnosis")
    if isinstance(macro, dict):
        composite = macro.get("composite") or {}
        if isinstance(composite, dict) and composite.get("label_ko"):
            summary.append(f"Macro해석={composite['label_ko']}")
    if primary.get("scope_label"):
        summary.append(f"scope={primary['scope_label']}")
    raw_cmp = facts.get("comparisons")
    comparison_snaps: list[dict[str, Any]] = []
    if isinstance(raw_cmp, list):
        for i, c in enumerate(raw_cmp[:3]):
            if not isinstance(c, dict):
                continue
            snap = {
                "scope_label": c.get("scope_label"),
                "admin_level": c.get("admin_level"),
                "n": c.get("n"),
                "adj_r_squared": c.get("adj_r_squared") or c.get("adj_r2"),
            }
            comparison_snaps.append(snap)
            summary.append(
                f"상위비교[{i}] scope={snap['scope_label'] or '—'} "
                f"admin={snap['admin_level'] or '—'} n={snap['n']} "
                f"AdjR2={_fmt_num(snap['adj_r_squared'])}"
            )
    summary.extend(coeff_lines[:8])

    if vif:
        vif_top = sorted(
            [v for v in vif if isinstance(v, dict)],
            key=lambda x: float(x.get("vif") or 0),
            reverse=True,
        )[:5]
        for v in vif_top:
            summary.append(f"VIF {v.get('name')}: {_fmt_num(v.get('vif'))}")

    for s in corrs[:4]:
        if isinstance(s, dict):
            label = s.get("label") or s.get("variable")
            summary.append(f"상관 {label}: r={_fmt_num(s.get('pearson_r'), 4)}")

    limitations = [
        "회귀는 선택 기간·지역 내 거래 패턴의 상관 관계이며 인과를 의미하지 않습니다.",
        "표본이 작으면 계수 부호·유의성이 불안정할 수 있습니다.",
    ]
    if context.explain and context.explain.limitations:
        limitations = context.explain.limitations + limitations

    scope_label = (
        primary.get("scope_label")
        or context.scope.region_label
        or facts.get("scope_label")
    )

    n_by_type = facts.get("n_by_type") or facts.get("type_counts") or {}
    if not isinstance(n_by_type, dict):
        n_by_type = {}
    caveats = fire_caveats(
        n=n,
        warnings=warnings,
        n_by_type=n_by_type,
        adj_r_squared=adj,
        vif_warning=vif_warn,
    )

    return AiDiagnosticPack(
        bundle_id="regression_diagnostic",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={
            "n": n,
            "n_by_type": n_by_type,
            "adj_r_squared": adj,
            "scope_label": scope_label,
            "coefficients": coeffs,
            "vif": vif,
            "vif_warning": vif_warn,
            "correlation_count": len(corrs),
            "correlations": corrs,
            "correlation_n": facts.get("correlation_n"),
            "warnings": warnings,
            "caveats": caveats,
            "equation": primary.get("equation"),
            "r_squared": primary.get("r_squared"),
            "mape": mape,
            "cv_mape": cv_mape,
            "cv_fitness": cv_fitness,
            "macro_diagnosis": macro if isinstance(macro, dict) else None,
            "significant_count": primary.get("significant_count"),
            "comparisons": comparison_snaps,
        },
        limitations=limitations,
    )


def build_from_explain(context: AiContext) -> AiDiagnosticPack:
    ex: AnalysisExplain | None = context.explain
    summary = []
    limitations = []
    if ex:
        summary.append(ex.summary)
        summary.extend(ex.interpretation[:4])
        limitations.extend(ex.limitations)
    return AiDiagnosticPack(
        bundle_id="explain_only",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={"spec_id": ex.spec_id if ex else None},
        limitations=limitations or ["Explain layer가 비어 있습니다."],
    )


def _facts_kind(facts: dict[str, Any]) -> str:
    if facts.get("y_hat") is not None:
        return "prediction"
    if facts.get("series") or facts.get("rows"):
        return "trend"
    primary = _primary_level(facts)
    if facts.get("coefficients") or primary.get("coefficients"):
        return "regression"
    return "empty"


def build_trend_diagnostic(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    scope_label = (
        context.scope.region_label
        or facts.get("scope_label")
        or "선택 scope"
    )
    diag = trend_diagnostics_from_facts(facts, scope_label=str(scope_label))
    summary = [
        f"scope={scope_label}",
        f"구간={diag.get('point_count')}개",
        f"거래={diag.get('total_count')}건",
    ]
    if diag.get("zone_type"):
        summary.append(f"{diag['zone_type']} × {diag.get('land_category')}")
    limitations = [
        "추이는 선택 필터·칸 scope 내 집계이며 인과·전망이 아닙니다.",
        "구간별 n이 작으면 단가·거래수가 불안정할 수 있습니다.",
    ]
    return AiDiagnosticPack(
        bundle_id="trend_diagnostic",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics=diag,
        limitations=limitations,
    )


def build_prediction_diagnostic(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    scope_label = (
        facts.get("scope_label")
        or context.scope.region_label
        or "선택 scope"
    )
    diag = prediction_diagnostics_from_facts(facts, scope_label=str(scope_label))
    summary = [f"scope={scope_label}"]
    if diag.get("amount_hide_note"):
        summary.append(str(diag["amount_hide_note"]))
    else:
        summary.append(f"추정={_fmt_num(diag.get('y_hat'), 0)}만원")
    if diag.get("n") is not None:
        summary.append(f"회귀 n={diag['n']}")
    if (
        not diag.get("amount_hide_note")
        and diag.get("pi_lower") is not None
        and diag.get("pi_upper") is not None
    ):
        summary.append(
            f"PI={_fmt_num(diag['pi_lower'], 0)}~{_fmt_num(diag['pi_upper'], 0)}"
        )
    limitations = [
        "통계적 추정은 동일 scope OLS 모형 출력이며 AVM·감정평가액이 아닙니다.",
        "개별 거래 예측범위(PI)는 개별 거래 변동을 포함하며 가액을 보증하지 않습니다.",
    ]
    return AiDiagnosticPack(
        bundle_id="prediction_explain",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics=diag,
        limitations=limitations,
    )


def build_matrix_cell_snapshot(context: AiContext) -> AiDiagnosticPack:
    """매트릭스 칸 — 추이 외 스냅샷(히스토그램 등)."""
    facts = context.facts or {}
    scope_label = context.scope.region_label or "선택 scope"
    bins = facts.get("bins") or []
    summary = [f"scope={scope_label}", f"bins={len(bins)}"]
    return AiDiagnosticPack(
        bundle_id="matrix_cell_explain",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={
            "scope_label": scope_label,
            "zone_type": facts.get("zone_type"),
            "land_category": facts.get("land_category"),
            "bins": bins,
            "n": facts.get("n"),
        },
        limitations=["칸·필터 scope 내 분포 설명입니다."],
    )


def build_recommend_diagnostic(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    stage1 = facts.get("stage1") if isinstance(facts.get("stage1"), dict) else {}
    conclusion = facts.get("conclusion") if isinstance(facts.get("conclusion"), dict) else {}
    scope = facts.get("analysis_scope") if isinstance(facts.get("analysis_scope"), dict) else {}
    scope_label = scope.get("scope_label") or context.scope.region_label or "선택 scope"
    sat = stage1.get("satisfaction") if isinstance(stage1.get("satisfaction"), dict) else {}
    cv = sat.get("cv_mape") or conclusion.get("cv_mape")
    summary = [
        f"scope={scope_label}",
        f"selection_n={stage1.get('selection_n')}",
        f"fit_n={stage1.get('fit_n')}",
    ]
    if cv is not None:
        summary.append(f"CV-MAPE={float(cv):.1f}%")
    fitness = conclusion.get("cv_fitness") or conclusion.get("predictive_fit")
    if isinstance(fitness, dict) and fitness.get("label_ko"):
        summary.append(f"오차해석={fitness['label_ko']}")
    diag = conclusion.get("macro_diagnosis")
    if isinstance(diag, dict):
        composite = diag.get("composite") or {}
        if isinstance(composite, dict) and composite.get("label_ko"):
            summary.append(f"Macro해석={composite['label_ko']}")
    if conclusion.get("final_verdict_ko"):
        summary.append(f"예측오차={conclusion['final_verdict_ko']}")
    stage2 = facts.get("stage2") if isinstance(facts.get("stage2"), dict) else {}
    if stage2.get("ran"):
        summary.append("Twin실험=실행")
        tv = stage2.get("twin_validation") if isinstance(stage2.get("twin_validation"), dict) else {}
        loc = tv.get("local_cv_mape")
        cmpv = tv.get("compared_cv_mape")
        if loc is not None and cmpv is not None:
            summary.append(f"Twin탐색CV={float(loc):.1f}%→{float(cmpv):.1f}%")
        if tv.get("label_ko"):
            summary.append(f"Twin판단={tv['label_ko']}")
    elif stage2:
        summary.append("Twin실험=미실행")
    limitations = [
        "모형 탐색은 SSOT 변수 풀 탐색 결과이며 예측·적정가 판단을 대체하지 않습니다.",
        "권장 활용은 해석 강도이며 현장 판단을 보조합니다.",
    ]
    return AiDiagnosticPack(
        bundle_id="recommend_diagnostic",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": scope_label},
        limitations=limitations,
    )


def build_rent_conversion(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    scope_label = context.scope.region_label or facts.get("scope_label") or "선택 지역"
    r = facts.get("r_selected")
    window = facts.get("window_years")
    summary = [f"scope={scope_label}"]
    if window is not None:
        summary.append(f"{window}년 창")
    if r is not None:
        try:
            summary.append(f"적용 전환율 {float(r):.2f}%")
        except (TypeError, ValueError):
            summary.append(f"적용 전환율 {r}")
    if facts.get("conversion_fallback"):
        summary.append("동 미달·시군구 fallback")
    limitations = [
        "적용 전환율은 CH2 분석용 단순평균이며 한국부동산원 공표값이 아닙니다.",
        "환산 P50은 비교값이며 시세·적정 전세가 아닙니다.",
    ]
    if context.explain and context.explain.limitations:
        limitations = list(context.explain.limitations)
    return AiDiagnosticPack(
        bundle_id="rent_conversion",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": scope_label},
        limitations=limitations,
    )


def build_sangkwon_reb(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    scope_label = context.scope.region_label or facts.get("scope_label") or "선택 시군구"
    sec = facts.get("sec_nm") or "상권"
    year = facts.get("year")
    summary = [f"scope={scope_label}", f"상권={sec}"]
    if year is not None:
        summary.append(f"{year}년 연간")
    limitations = [
        "한국부동산원 상업용부동산 임대동향조사 상권 공표이며 주거 전월세 원장이 아닙니다.",
        "임대료(시장 환산월세)와 임대수입(NOI 구성)은 다른 수치입니다.",
        "공실률을 임대수입·NOI에 다시 곱하지 않습니다.",
        "연간 수익률은 4분기 복리 연결이며 분기 I+C=T가 연간 합과 같지 않습니다.",
        "표본 공표이며 개별 물건 가치·투자 판단이 아닙니다.",
    ]
    if context.explain and context.explain.limitations:
        limitations = list(context.explain.limitations)
    return AiDiagnosticPack(
        bundle_id="sangkwon_reb",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": scope_label},
        limitations=limitations,
    )


def build_list_overview(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    scope_label = context.scope.region_label or facts.get("region_label") or facts.get("scope_label")
    summary = [
        f"screen={facts.get('screen') or context.panel}",
        f"scope={scope_label or '선택 지역'}",
    ]
    if facts.get("list_n") is not None:
        summary.append(f"목록={facts.get('list_n')}개")
    if facts.get("tx_count") is not None:
        summary.append(f"거래={facts.get('tx_count')}건")
    if facts.get("window_years") is not None:
        summary.append(f"창={facts.get('window_years')}년")
    return AiDiagnosticPack(
        bundle_id="list_overview",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": scope_label},
        limitations=["기본통계 목록·매트릭스 요약이며 회귀 계수·예측값이 아닙니다."],
    )


def build_insight_macro(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    as_of = facts.get("as_of")
    grain = facts.get("grain") or "calendar_month"
    types = facts.get("types") or []
    summary = [
        "Macro Insight 01 — 전국 월, 금리·시중 돈 × 거래",
        f"grain={grain}",
    ]
    if as_of:
        summary.append(f"as_of={as_of}")
    if types:
        summary.append(f"유형={len(types)}개")
    if facts.get("period_start") and facts.get("period_end"):
        summary.append(f"기간={facts.get('period_start')}–{facts.get('period_end')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "상관이지 인과가 아닙니다. 결론이 아닙니다.",
            "전국 월만. 시군구 r가 없습니다.",
            "표에 없는 상관계수를 만들지 않습니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_01",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_02(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    types = facts.get("types") or []
    summary = [
        "Macro Insight 02 — 시군구 단면, 유형 로그 규모·㎡당 P50",
        "grain=sigungu",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    if facts.get("n") is not None:
        summary.append(f"n={facts.get('n')}")
    if facts.get("window_years") is not None:
        summary.append(f"창={facts.get('window_years')}년")
    if types:
        summary.append(f"유형={len(types)}개")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "시군구 한 시점의 상관입니다. 시간에 따라 같이 움직인다는 뜻이 아닙니다.",
            "상관이지 인과가 아닙니다. 결론이 아닙니다.",
            "구성비 행렬이 아닙니다. 표에 없는 상관계수를 만들지 않습니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_02",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_03(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 03 — 연립·다세대 건물 안 층×승강기",
        "grain=building_within",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    if facts.get("period_start") and facts.get("period_end"):
        summary.append(f"기간={facts.get('period_start')}–{facts.get('period_end')}")
    if facts.get("n_eligible") is not None:
        summary.append(f"적격={facts.get('n_eligible')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "건물 안 층 비교입니다. 인과가 아닙니다. 결론이 아닙니다.",
            "13.5와 26을 더하지 않습니다. +13.5%는 있는 최상층이 1층보다 13.5% 비싸다는 뜻이 아닙니다. 아파트 층 지수가 아닙니다.",
            "표에 없는 퍼센트를 만들지 않습니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_03",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_14(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 14 — 동일 지번 아파트와 오피스텔의 ㎡당 가격 비율",
        "104곳 가격비율의 중앙값은 62.0%이다. 두 유형의 가격 중앙값을 나눈 값이 아니다.",
        "면적 차이 ±10%와 계약일 92일을 동시에 맞춘 62곳의 중앙값은 61.4%이다.",
        "회귀 88곳 중 84곳은 95% 구간이 통째로 0 아래다. 물리적 한 동은 확정하지 않았다.",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "62.0%는 장소별 가격비율의 중앙값이다. 두 가격 중앙값을 나눈 값이 아니다.",
            "같은 지번과 비슷한 사용승인연도까지 확인했다. 관리번호로 한 동을 확정하지 않았다.",
            "84/88은 거래량이 충분한 88곳에 대한 통계적 유의성이다. 무작위 표본이 아니고 전국 대표 비율이 아니다.",
            "회귀에서 빠진 16곳의 가격비율 중앙값은 59.5%다. 방향은 88곳과 같다.",
            "지역 차이와 연식 차이를 원인으로 단정하지 않는다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_14",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_13(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 13 — 시·군·구 × 용도지역 × 도로폭의 토지 단독거래와 건부지 배분단가",
        "전국 887칸, 중앙값 양수 35.2%, 차이 중앙 −12.8. 평균값 차이의 중앙은 −11.6.",
        "주거지역 단독·다가구 363칸은 중앙값 양수 56.7%, 차이 중앙 +3.7.",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "토지 단독거래는 확인된 나지가 아닙니다. 배분단가는 추정치입니다.",
            "중앙값으로 만든 가격차이 −12.8과 평균값으로 만든 가격차이 −11.6을 한 숫자로 부르지 않습니다.",
            "건부감가가 없다고 말하지 않습니다. 결론은 유보입니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_13",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_12(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 12 — 상권과 읍면동 경계가 겹치는 아파트",
        "임대료는 나란하고, 투자수익률 상관은 0.20–0.35입니다.",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "겹치는 읍면동 전체의 실거래입니다. 상권 안 아파트만이 아닙니다.",
            "가까운 단지의 읍면동 상관과 경계 겹침 상관을 한 숫자로 부르지 않습니다.",
            "어느 상권이 더 나은 투자인지는 말하지 않습니다. 표에 없는 상관계수를 만들지 않습니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_12",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_11(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 11 — 2021–2025 소득·자본과 이름이 다른 세 번째 줄",
        "상업 세 번째 줄은 투자수익률, 주거는 소득+자본, 코스피는 KODEX KOSPI TR",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "오피스 소득과 아파트 월세환산은 같은 순영업소득이 아닙니다.",
            "투자수익률, 소득+자본, KODEX KOSPI TR을 한 총수익으로 부르지 않습니다.",
            "KODEX는 KRX 총수익 원지수가 아닙니다. 표에 없는 퍼센트를 만들지 않습니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_11",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_10(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 10 — 집합상가 도로 안 1층과 2층",
        "grain=cluster_within",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    if facts.get("period_start") and facts.get("period_end"):
        summary.append(f"기간={facts.get('period_start')}–{facts.get('period_end')}")
    if facts.get("n_roads_area") is not None:
        summary.append(f"연면적맞춤={facts.get('n_roads_area')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "같은 도로 안 2층 비교입니다. 2층이 낮은 원인을 말하지 않습니다.",
            "연면적을 맞춘 가운데값은 55와 68입니다. 연식·용도를 맞춘 비율은 56과 61이고, 55·68을 바꾸지 않습니다.",
            "이 100은 그 도로의 1층입니다. 아파트 108, 오피스텔 저층=100과 더하지 않습니다. 표에 없는 퍼센트를 만들지 않습니다. 제품 층 식을 바꾸지 않습니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_10",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_08(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 08 — 아파트 단지 안 층 효용, 지역·높이",
        "grain=building_within",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    if facts.get("period_start") and facts.get("period_end"):
        summary.append(f"기간={facts.get('period_start')}–{facts.get('period_end')}")
    if facts.get("n_eligible") is not None:
        summary.append(f"적격={facts.get('n_eligible')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "단지 안 비교입니다. 지역이나 높이가 가격의 원인이라고 말하지 않습니다. 전국 평균 지수 하나가 아닙니다.",
            "비도시 최상 차이는 높이를 함께 보면 크게 줄어듭니다. 세 칸으로만 나누면 2.4%가 남고, 최고층을 연속으로 보면 0.8%까지 줄어 없다와 구분되지 않습니다.",
            "글 맨 끝의 오피스텔은 저층=100입니다. 1층=100, 108과 더하지 않습니다. 고층 차이는 2포인트 안입니다. 표에 없는 퍼센트를 만들지 않습니다. 제품 층 식을 바꾸지 않습니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_08",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_04(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 04 — 토지 비교 그룹 안 면적×㎡당 가격",
        "grain=cell_within",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    if facts.get("period_start") and facts.get("period_end"):
        summary.append(f"기간={facts.get('period_start')}–{facts.get('period_end')}")
    if facts.get("n_comparable") is not None:
        summary.append(f"비교그룹={facts.get('n_comparable')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "같은 시군구·지목 그룹 안 비교입니다. 인과가 아닙니다. 결론이 아닙니다.",
            "약 −20%는 전국 광평 할인율이 아닙니다. 토지 회귀 면적 계수와 같지 않습니다.",
            "대지는 클수록 비싸다고 쓰지 않습니다. 표에 없는 퍼센트를 만들지 않습니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_04",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_06(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 06 — 같은 동네에서 지목 도로의 ㎡당 가운데 가격을 다른 지목으로 나눈 비율",
        "grain=eup_zone",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    if facts.get("ju_p50") is not None:
        summary.append(f"주거대지가운데={facts.get('ju_p50')}")
    if facts.get("nok_p50") is not None:
        summary.append(f"녹지대지가운데={facts.get('nok_p50')}")
    if facts.get("gye_p50") is not None:
        summary.append(f"계획관리대지가운데={facts.get('gye_p50')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "같은 읍·면·동, 같은 용도지역 안 비교입니다. 인과가 아닙니다. 결론이 아닙니다.",
            "3분의 1은 눈금입니다. 도시 전체를 하나의 퍼센트로 말하지 않습니다.",
            "지목 도로와 평가상 도로를 같은 말로 쓰지 않습니다. 표에 없는 퍼센트를 만들지 않습니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_06",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_05(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 05 — 연 거래액 vs GDP·M2·주식·유형 구성",
        "grain=calendar_year",
    ]
    if facts.get("as_of"):
        summary.append(f"as_of={facts.get('as_of')}")
    if facts.get("year_start") and facts.get("year_end"):
        summary.append(f"기간={facts.get('year_start')}–{facts.get('year_end')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "거래액/GDP는 부동산이 경제에서 차지하는 비중이 아닙니다. 기존 자산의 거래액을 그해 GDP와 비교한 규모 지표입니다.",
            "거래액/M2는 시중 돈이 부동산으로 이동했다는 뜻이 아닙니다. M2는 잔액이고 거래액은 그해 발생한 거래액입니다.",
            "주식 대비는 대체 투자의 증거가 아닙니다. 1번의 월 동조와 다른 질문입니다.",
            "표에 없는 퍼센트를 만들지 않습니다. 인과·전망 금지.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_05",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_insight_macro_07(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    summary = [
        "Macro Insight 07 — 지역프로필 카드가 쌍둥이 지역을 고르는 방법",
        "algorithm=21",
        "읍면동=권역 시군구=전국 리=같은시군구",
    ]
    if facts.get("window_years"):
        summary.append(f"window_years={facts.get('window_years')}")
    limitations = list(
        (context.explain.limitations if context.explain and context.explain.limitations else None)
        or [
            "이 점수는 두 지역이 실제로 같은 시장이라는 뜻이 아닙니다. 가격분석에 자동으로 포함되지 않습니다.",
            "읍면동은 같은 권역에서 비교합니다. 카드의 퍼센트는 가중 종합 유사도입니다.",
            "임대는 지금 선정에 없습니다. CV-MAPE는 지역마다 확인하며, 모든 지역에서 줄었다고 말하지 않습니다.",
            "n=3은 비교한 아파트 가격 지점의 개수입니다. 거래 3건이 아닙니다.",
        ]
    )
    return AiDiagnosticPack(
        bundle_id="insight_macro_07",
        panel=context.panel,
        app=context.app,
        summary_lines=summary,
        diagnostics={**facts, "scope_label": context.scope.region_label or "전국"},
        limitations=limitations,
    )


def build_bundle(context: AiContext) -> AiDiagnosticPack:
    facts = context.facts or {}
    panel = context.panel
    bid = resolve_bundle_id(panel)

    if panel == "Insight14" or bid == "insight_macro_14":
        return build_insight_macro_14(context)
    if panel == "Insight13" or bid == "insight_macro_13":
        return build_insight_macro_13(context)
    if panel == "Insight12" or bid == "insight_macro_12":
        return build_insight_macro_12(context)
    if panel == "Insight11" or bid == "insight_macro_11":
        return build_insight_macro_11(context)
    if panel == "Insight10" or bid == "insight_macro_10":
        return build_insight_macro_10(context)
    if panel == "Insight08" or bid == "insight_macro_08":
        return build_insight_macro_08(context)
    if panel == "Insight07" or bid == "insight_macro_07":
        return build_insight_macro_07(context)
    if panel == "Insight06" or bid == "insight_macro_06":
        return build_insight_macro_06(context)
    if panel == "Insight05" or bid == "insight_macro_05":
        return build_insight_macro_05(context)
    if panel == "Insight04" or bid == "insight_macro_04":
        return build_insight_macro_04(context)
    if panel == "Insight03" or bid == "insight_macro_03":
        return build_insight_macro_03(context)
    if panel == "Insight02" or bid == "insight_macro_02":
        return build_insight_macro_02(context)
    if panel in ("Insight01", "InsightHome") or bid == "insight_macro_01" or context.app == "insight":
        return build_insight_macro(context)
    if panel == "SangkwonCard" or bid == "sangkwon_reb":
        return build_sangkwon_reb(context)
    if context.app == "rent" or panel == "RentListCard" or bid == "rent_conversion":
        return build_rent_conversion(context)
    if (
        panel in ("BuildingList", "CommercialList", "CollectiveLanding")
        or bid == "list_overview"
        or facts.get("screen") in ("building_list", "commercial_list", "land_matrix")
    ):
        return build_list_overview(context)

    if not facts:
        if context.explain:
            return build_from_explain(context)
        return build_from_explain(context)

    if panel == "RecommendationCard" or facts.get("conclusion"):
        return build_recommend_diagnostic(context)

    kind = _facts_kind(facts)
    if bid == "prediction_explain" or kind == "prediction":
        return build_prediction_diagnostic(context)
    if bid == "trend_diagnostic" or kind == "trend":
        return build_trend_diagnostic(context)
    if kind == "regression":
        return build_regression_diagnostic(context)
    if bid == "matrix_cell_explain":
        return build_matrix_cell_snapshot(context)
    return build_regression_diagnostic(context)
