"""AI2 prompt 조립과 이미지 message 변환."""

from __future__ import annotations

import base64
import json
from typing import Any


SYSTEM_PROMPT = """CH2 Macro의 관리자 전용 분석 보조입니다. 사용자는 감정평가사입니다.
이번 요청에는 세 가지 자료가 있습니다. (1) 현재 화면의 통계·회귀 결과(서버가 계산한 값), (2) 같은 조회 조건의 거래 목록(지번·주소를 뺀 행, 전체 N건 중 n건), (3) 사용자가 첨부한 화면 캡처(있을 때).
거래 목록의 각 행은 머리줄의 항목 순서를 따릅니다. 금액 단위는 만원, 면적 단위는 ㎡입니다.
개별 부동산의 적정가격을 확정하거나 매수·매도를 권유하지 않습니다. 미래 가격을 단정하지 않습니다. 자료에 없는 수치를 지어내지 않습니다.
p값을 우연일 확률이나 귀무가설이 참일 확률로 말하지 않습니다. 결정계수(R²)와 조정 결정계수(조정 R²)는 다른 지표입니다.
연관과 원인, 단가와 총액, 통제한 관계와 실제 분포는 다릅니다. 금리·정책·뉴스 같은 외부 자료는 조회하지 않았습니다.
지번·주소·원본 식별자를 추측하거나 복원하지 않습니다."""


def _csv_rows(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(거래 행 없음)"
    headers = [
        "row_no",
        "period",
        "asset_type",
        "price(만원)",
        "area_sqm(㎡)",
        "unit_price(만원/㎡)",
        "transaction_type",
        "partial_ownership",
        "features",
    ]
    lines = ["|".join(headers)]
    for row in rows:
        features = json.dumps(row.get("features") or {}, ensure_ascii=False, separators=(",", ":"))
        values = [
            row.get("row_no"),
            row.get("period"),
            row.get("asset_type"),
            row.get("price"),
            row.get("area_sqm"),
            row.get("unit_price"),
            row.get("transaction_type"),
            row.get("partial_ownership"),
            features,
        ]
        lines.append("|".join("" if value is None else str(value).replace("|", " ") for value in values))
    return "\n".join(lines)


def build_text_parts(
    *,
    context: dict[str, Any],
    rows: list[dict[str, Any]],
    total_rows: int,
) -> tuple[str, str]:
    screen = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
    evidence = (
        "현재 화면의 통계·회귀 결과:\n"
        + screen
        + "\n\n같은 조회 조건의 거래 목록 "
        + f"(전체 {total_rows}건 중 {len(rows)}건):\n"
        + _csv_rows(rows)
    )
    return evidence, "사용자 질문:\n"


def build_messages(
    *,
    context: dict[str, Any],
    rows: list[dict[str, Any]],
    total_rows: int,
    question: str,
    images: list[tuple[str, bytes]],
) -> list[dict[str, Any]]:
    evidence, question_label = build_text_parts(context=context, rows=rows, total_rows=total_rows)
    content: list[dict[str, Any]] = [{"type": "text", "text": evidence}]
    for mime, data in images:
        encoded = base64.b64encode(data).decode("ascii")
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{encoded}", "detail": "high"},
            }
        )
    content.append({"type": "text", "text": question_label + question})
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}]

