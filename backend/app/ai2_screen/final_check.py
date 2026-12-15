"""모델에 보내기 직전의 비식별 검사. 글을 바꾸지 않고 걸린 규칙 이름만 돌려준다.

정상 근거를 막지 않는 규칙만 둔다. 공통 비식별화의 `산+숫자`는 "부산 2021"·"합산 5년"도 잡으므로,
여기서는 앞 글자가 한글이 아닌 `산`만 본다. `로·길+숫자`(도로명)는 "기준으로 3"과 갈리지 않아
`번길+숫자`만 본다. 식별 키 이름 중 `road_name`은 복합 유사물건의 계산 변수 이름이라 뺀다.
"""

from __future__ import annotations

import re

_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("parcel_beonji", re.compile(r"\d{1,5}(?:-\d{1,5})?\s*번지")),
    ("parcel_san", re.compile(r"(?<![가-힣])산\s*\d{1,5}(?:-\d{1,5})?(?![\d.,])")),
    ("road_beongil", re.compile(r"\d+번길\s*\d+")),
    ("parcel_pnu", re.compile(r"(?<![\d.])\d{19}(?!\d)")),
    (
        "identifier_key",
        re.compile(
            r"(?i)(?<![a-z0-9])(?:lot_?(?:number|no)|transaction_(?:id|hash)|building_key|display_address|"
            r"pnu|buyer|seller|recovered_[a-z0-9_]+)(?![a-z0-9])"
        ),
    ),
)


def identifier_rules(text: str) -> list[str]:
    """지번·주소·원본 식별자로 보이는 표기가 있으면 걸린 규칙 이름을 돌려준다."""
    return [name for name, pattern in _RULES if pattern.search(text)]
