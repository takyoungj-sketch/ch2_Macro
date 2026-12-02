"""회귀 통계적 추정값 — 내러티브 해석 (PI · CI · 표본). D-069."""

from __future__ import annotations

import math
from typing import Any, Literal, Optional

from app.ai.built_narrative import NarrativeResult, _dedupe, _section


def screen_round_manwon(value: Any) -> Any:
    """화면 Math.round 와 같은 만원 정수. 0.5는 양수 방향으로 올린다."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return value
    return int(math.floor(float(value) + 0.5))


def _whole_number(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    if float(value) != int(value):
        return None
    return int(value)


def prediction_amounts_hidden(raw: dict) -> bool:
    """화면이 추정금액을 숨기는 조건. 채팅 근거와 설명 경로가 이 함수만 쓴다."""
    if raw.get("y_hat_suppressed") is True:
        return True
    level = _whole_number(raw.get("extrapolation_level"))
    return level is not None and level >= 4 and raw.get("response_scale") == "log"


def prediction_hide_note(raw: dict) -> str | None:
    if not prediction_amounts_hidden(raw):
        return None
    level = _whole_number(raw.get("extrapolation_level"))
    reason = f", 사유: 외삽 수준 {level}" if level is not None else ""
    return f"화면 표시: 추정금액 숨김{reason}"


def interval_percent(level: Any) -> int | None:
    """응답의 interval_level만 숫자로 읽는다. 없거나 알 수 없으면 수준을 말하지 않는다."""
    if isinstance(level, (int, float)) and not isinstance(level, bool):
        value = float(level)
        if abs(value - 0.70) < 1e-6:
            return 70
        if abs(value - 0.80) < 1e-6:
            return 80
        if abs(value - 0.95) < 1e-6:
            return 95
    return None


def _outside_phrase(percent: int) -> str:
    if percent == 70:
        return "10건 중 약 3건은 범위 밖일 수 있습니다"
    if percent == 80:
        return "10건 중 약 2건은 범위 밖일 수 있습니다"
    return "20건 중 약 1건은 범위 밖일 수 있습니다"


def _fmt_won(v: Optional[float]) -> str:
    if v is None:
        return "—"
    return f"{float(v):,.0f}"


def build_prediction_narrative(
    *,
    diagnostics: dict[str, Any],
    scope_label: str,
    message: str = "",
) -> NarrativeResult:
    note = diagnostics.get("amount_hide_note")
    if isinstance(note, str) and note.strip():
        return NarrativeResult(
            answer=note.strip(),
            followups=[],
            trust_level="low",
            trust_sources=[],
        )

    n = diagnostics.get("n") or diagnostics.get("regression_n")
    y_hat = diagnostics.get("y_hat")
    pi_lo = diagnostics.get("pi_lower")
    pi_hi = diagnostics.get("pi_upper")
    ci_lo = diagnostics.get("ci_lower")
    ci_hi = diagnostics.get("ci_upper")
    warnings = diagnostics.get("warnings") or []
    adj = diagnostics.get("adj_r_squared")

    if y_hat is None:
        summary = "통계적 추정값이 아직 없습니다. 입력 조건을 채운 뒤 **예측**을 실행해 주세요."
        return NarrativeResult(
            answer=_section("요약", summary),
            followups=["평균 추정범위와 개별 거래 예측범위 차이는?"],
            trust_level="low",
            trust_sources=[],
        )

    pi_width = float(pi_hi) - float(pi_lo) if pi_hi is not None and pi_lo is not None else None
    rel_width = (pi_width / float(y_hat) * 100) if pi_width and y_hat else None

    if float(y_hat) <= 0:
        # B-01: 음수·0 추정은 금액으로 단정하지 않는다.
        summary = (
            f"선형식 계산값이 **{_fmt_won(float(y_hat))}만원**으로 0 이하입니다 ({scope_label}). "
            "선형식 계산 결과이며 실제 거래금액을 의미하지 않습니다. "
            "선형식이 이 입력 조건에 맞지 않을 수 있으니(표본 범위 안에서도 나올 수 있습니다) "
            "Macro 모형 탐색에서 다른 척도·변수 조합을 확인해 보세요."
        )
    else:
        summary = (
            f"입력 조건에서 선택한 거래자료와 회귀모형으로 추정하면 "
            f"**약 {_fmt_won(float(y_hat))}만원** 수준의 가격관계가 관찰됩니다 "
            f"({scope_label}). 개별 물건의 가격으로 읽지 마세요."
        )

    percent = interval_percent(diagnostics.get("interval_level"))
    insight: list[str] = []
    if percent is None:
        insight.append(
            "- 표시된 범위의 수준 정보를 확인할 수 없습니다. "
            "범위의 금액은 화면에 있는 값을 그대로 말합니다."
        )
    else:
        insight.append(
            f"- **{percent}% 평균 추정범위**는 이 조건 거래들의 평균 가격 수준입니다. "
            f"**{percent}% 개별 예측범위**는 거래 한 건의 가격대입니다. "
            f"모형의 가정이 맞다면, 비슷한 거래를 반복해서 예측할 때 약 {percent}%는 "
            f"개별 예측범위 안에 들어옵니다({_outside_phrase(percent)}). "
            "이 수준은 모형의 이론적 포함 비율이며 실제 적중률을 보증하지 않습니다."
        )
    if rel_width is not None:
        if rel_width >= 80:
            label = f"{percent}% " if percent is not None else ""
            insight.append(
                f"- **{label}개별 예측범위(PI)** 가 넓습니다(약 ±{rel_width/2:.0f}%). "
                "같은 조건에서도 거래 당사자 사정, 입지 미세차, 관리상태, 거래 동기로 가격이 달라질 수 있습니다. "
                "구간이 넓다고 나쁜 모형은 아닙니다. "
                "수준을 낮춰도 추정값과 모형 정확도는 오르지 않습니다."
            )
        elif rel_width >= 40:
            insight.append(
                "- 개별 거래 예측범위 폭이 **중간** 수준입니다. 개별 거래 변동을 일부 반영합니다."
            )
        else:
            insight.append("- 개별 거래 예측범위가 **상대적으로 좁은** 편입니다(모형·표본 기준).")

    insight.append(
        "- **개별 거래 예측범위(PI)** 는 이 조건의 개별 거래 변동까지 포함한 통계적 범위, "
        "**평균 추정범위(CI)** 는 평균 가격수준의 불확실성입니다. "
        "실제 대상물건이 반드시 그 안에 있다는 뜻이 아닙니다."
    )

    if n is not None:
        ni = int(n)
        if ni < 50:
            insight.append(
                f"- 회귀 표본 **{ni}건**으로, 범위·계수 불안정성에 **주의**가 필요합니다."
            )
        elif ni >= 200:
            insight.append(f"- 회귀 표본 **{ni}건**으로 추정의 **통계적 기반**은 무난한 편입니다.")

    if adj is not None:
        a = float(adj)
        if a >= 0.7:
            insight.append("- 회귀 **설명력이 높은** 편이어도, 추정값 ≠ 적정가입니다.")
        elif a < 0.4:
            insight.append("- 회귀 **설명력이 낮아**, 추정 범위가 넓어질 수 있습니다.")

    if percent is None:
        pi_name = "개별 예측범위"
        ci_name = "평균 추정범위"
    else:
        pi_name = f"{percent}% 개별 예측범위"
        ci_name = f"{percent}% 평균 추정범위"
    reasons = [
        f"scope **{scope_label}** · OLS 적합 후 입력값으로 산출한 **통계적 추정**입니다.",
        f"통계적 추정값 **{_fmt_won(float(y_hat))}만원**, "
        f"{pi_name} **{_fmt_won(float(pi_lo) if pi_lo else None)}~{_fmt_won(float(pi_hi) if pi_hi else None)}만원**.",
        f"{ci_name} **{_fmt_won(float(ci_lo) if ci_lo else None)}~{_fmt_won(float(ci_hi) if ci_hi else None)}만원**.",
    ]
    for w in warnings[:3]:
        reasons.append(f"⚠ {w}")
    # 앞 3줄 경고에 밀려 빠지지 않게, 외삽·선형 한계·평균 보정은 따로 붙인다.
    extrap = diagnostics.get("extrapolation_level")
    if isinstance(extrap, (int, float)) and not isinstance(extrap, bool) and float(extrap) >= 2:
        reasons.append("입력이 학습 범위를 벗어난 외삽입니다. 이 경우 범위의 신뢰도가 떨어집니다.")
    if diagnostics.get("response_scale") == "linear":
        reasons.append(
            "선형 모형은 금액이 높은 물건에서 예측범위가 실제 가격 변동성을 충분히 반영하지 못할 수 있습니다. "
            "로그 모형도 함께 확인하세요."
        )
    if diagnostics.get("duan_factor") is not None:
        reasons.append("log 모형은 평균 보정 때문에 추정값이 예측범위의 가운데가 아닐 수 있습니다.")

    if "넓" in message:
        reasons.insert(
            1,
            "같은 물리적 조건의 부동산도 거래 당사자 사정, 입지 미세차, 관리상태, 거래 동기로 가격이 달라집니다. "
            "예측범위에는 이 설명되지 않는 변동이 담깁니다. 구간이 넓다고 나쁜 모형이 아니고, 좁다고 좋은 모형도 아닙니다. "
            "수준을 낮추면 범위가 좁아 보이지만 추정값과 모형 정확도는 오르지 않습니다. 폭과 실제 적중률을 함께 보세요.",
        )
    elif "신뢰" in message or "pi" in message.lower() or "구간" in message or "범위" in message:
        reasons.insert(
            1,
            "범위가 넓으면 비슷한 조건의 거래도 금액 편차가 클 수 있습니다. "
            "수준을 낮추는 것은 정확도를 올리는 일이 아닙니다.",
        )

    caveat = (
        "이 값은 AVM이나 감정평가액이 아닙니다. "
        "실제 대상물건의 가액은 모형에 포함되지 않은 개별 특성·거래조건에 따라 달라질 수 있습니다."
    )

    followups = _dedupe(
        [
            "개별 거래 예측범위가 넓은 이유는?",
            "평균 추정범위와 개별 거래 예측범위 차이는?",
            "표본수가 적으면 어떤 문제가 생기나요?" if n and int(n) < 100 else "회귀 변수는 무엇을 썼나요?",
            "이 결과를 어떻게 해석하나요?",
        ]
    )

    trust: Literal["high", "medium", "low"] = "medium"
    if n is not None and int(n) >= 200:
        trust = "high"
    elif n is not None and int(n) < 50:
        trust = "low"

    answer = "\n".join(
        [
            _section("요약", summary),
            _section("💡 AI Insight", "\n\n".join(insight)),
            _section("이유", "\n\n".join(f"- {x}" for x in reasons)),
            _section(
                "사용한 데이터",
                "✓ CH2 회귀모형\n✓ 통계적 추정·CI/PI 산출",
            ),
            _section("주의", caveat),
        ]
    )
    return NarrativeResult(
        answer=answer,
        followups=followups,
        trust_level=trust,
        trust_sources=["회귀모형", "평균 추정범위(CI)", "개별 거래 예측범위(PI)"],
    )


def prediction_diagnostics_from_facts(facts: dict[str, Any], *, scope_label: str) -> dict[str, Any]:
    from app.ai.structured_context import accepted_bundle, display_facts

    used_bundle = accepted_bundle(facts) is not None
    if used_bundle:
        facts = display_facts(accepted_bundle(facts))
    note = prediction_hide_note(facts) or facts.get("amount_hide_note")
    diagnostics = {
        "n": facts.get("n"),
        "regression_n": facts.get("regression_n"),
        "adj_r_squared": facts.get("adj_r_squared"),
        "y_hat": None if note else facts.get("y_hat"),
        "pi_lower": None if note else facts.get("pi_lower"),
        "pi_upper": None if note else facts.get("pi_upper"),
        "ci_lower": None if note else facts.get("ci_lower"),
        "ci_upper": None if note else facts.get("ci_upper"),
        "warnings": facts.get("warnings") or [],
        "interval_level": facts.get("interval_level"),
        "response_scale": facts.get("response_scale"),
        "extrapolation_level": facts.get("extrapolation_level"),
        "duan_factor": facts.get("duan_factor"),
        "scope_label": scope_label,
        "admin_level": facts.get("admin_level"),
    }
    if note:
        diagnostics["amount_hide_note"] = note
    elif used_bundle and facts.get("unit_estimates"):
        diagnostics["unit_estimates"] = facts.get("unit_estimates")
    return diagnostics
